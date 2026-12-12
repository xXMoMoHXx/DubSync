"""Spracherkennung (faster-whisper) und Sprechpausen-Erkennung.

Wird genutzt, um Übergänge Deutsch ↔ Englisch in Sprechpausen zu legen und um Untertitel für die
englischen Stellen zu erzeugen. Alles optional: ohne faster-whisper wird auf eine einfache
Pausenerkennung zurückgegriffen."""
import os

import numpy as np

from . import ff

SR16 = 16000

MODELS = {
    "Schnell (small)": "small",
    "Ausgewogen (medium)": "medium",
    "Sehr gut + schnell (large-v3-turbo)": "large-v3-turbo",
    "Beste Qualität (large-v3)": "large-v3",
}

_model_cache = {}


def whisper_available():
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        return False


def models_dir():
    return os.path.join(ff.app_dir(), "modelle")


def resample_to_16k(x, sr):
    """x: 1-D float32. Einfaches FFT-Resampling (für kurze Ausschnitte)."""
    if sr == SR16:
        return x.astype(np.float32)
    n_out = int(round(len(x) * SR16 / sr))
    if n_out <= 0:
        return np.zeros(0, np.float32)
    X = np.fft.rfft(x.astype(np.float64))
    keep = n_out // 2 + 1
    Y = np.zeros(keep, complex)
    m = min(keep, len(X))
    Y[:m] = X[:m]
    # sanfter Tiefpass kurz vor der neuen Nyquist-Frequenz
    f = np.linspace(0, 1, keep)
    Y *= np.clip((0.98 - f) / 0.06, 0, 1)
    return (np.fft.irfft(Y, n_out) * (n_out / len(x))).astype(np.float32)


DEVICES = {
    "Automatisch (beste verfügbare Grafikkarte)": "auto",
    "Grafikkarte NVIDIA (CUDA)": "cuda",
    "Grafikkarte AMD / Intel / NVIDIA (Vulkan, whisper.cpp)": "vulkan",
    "Prozessor (CPU)": "cpu",
}

# whisper.cpp mit Vulkan (läuft auf AMD, Intel und NVIDIA); fertig gebaute Windows-Version
WCPP_URL = ("https://github.com/lemonade-sdk/whisper.cpp-rocm/releases/download/v1.8.4/"
            "whisper-v1.8.4-windows-vulkan-x64.zip")
WCPP_MODELS = {"small": "ggml-small.bin", "medium": "ggml-medium.bin",
               "large-v3-turbo": "ggml-large-v3-turbo.bin", "large-v3": "ggml-large-v3.bin"}
FW_REPOS = {"small": "Systran/faster-whisper-small", "medium": "Systran/faster-whisper-medium",
            "large-v3": "Systran/faster-whisper-large-v3",
            "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo"}


def _cuda_dirs():
    import site
    import sys
    dirs = []
    roots = []
    try:
        roots += list(site.getsitepackages()) + [site.getusersitepackages()]
    except Exception:
        pass
    app = ff.app_dir()
    if getattr(sys, "frozen", False):
        roots.append(getattr(sys, "_MEIPASS", app))
    # EXE in dist\<Name>\ – die Python-Umgebung liegt zwei Ebenen höher
    for up in (app, os.path.dirname(app), os.path.dirname(os.path.dirname(app)),
               os.path.dirname(os.path.dirname(os.path.dirname(app)))):
        roots.append(os.path.join(up, ".venv", "Lib", "site-packages"))
    for r in roots:
        nv = os.path.join(r, "nvidia")
        if os.path.isdir(nv):
            for sub in os.listdir(nv):
                b = os.path.join(nv, sub, "bin")
                if os.path.isdir(b):
                    dirs.append(b)
    dirs.append(os.path.join(app, "cuda"))
    if os.environ.get("CUDA_PATH"):
        dirs.append(os.path.join(os.environ["CUDA_PATH"], "bin"))
    return [d for d in dirs if os.path.isdir(d)]


_cuda_done = False


def setup_cuda_dlls():
    """Unter Windows die CUDA-Bibliotheken (cuBLAS/cuDNN) auffindbar machen."""
    global _cuda_done
    if os.name != "nt" or _cuda_done:
        return
    _cuda_done = True
    for b in _cuda_dirs():
        try:
            os.add_dll_directory(b)
        except Exception:
            pass
        os.environ["PATH"] = b + os.pathsep + os.environ.get("PATH", "")
        ff.dbg(f"[CUDA] Bibliotheksordner: {b}")


def cuda_libs_ok():
    if os.name != "nt":
        return True, ""
    import ctypes
    setup_cuda_dlls()
    missing = []
    for dll in ("cublas64_12.dll", "cublasLt64_12.dll", "cudnn64_9.dll"):
        try:
            ctypes.WinDLL(dll)
        except OSError:
            missing.append(dll)
    return not missing, ", ".join(missing)


def list_gpus():
    """Namen der Grafikkarten (Windows)."""
    if os.name != "nt":
        return []
    import subprocess
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "(Get-CimInstance Win32_VideoController).Name"],
                             capture_output=True, text=True, timeout=20, check=False, **ff._POPEN_KW).stdout
        return [l.strip() for l in out.splitlines() if l.strip()]
    except Exception:
        return []


def gpu_info():
    """(hat_beschleunigung, Text) für die Anzeige im Fenster."""
    names = list_gpus()
    parts = []
    if names:
        parts.append("Grafikkarte(n): " + ", ".join(names))
    n = 0
    try:
        setup_cuda_dlls()
        import ctranslate2
        n = ctranslate2.get_cuda_device_count()
    except Exception as e:      # noqa: BLE001
        ff.dbg(f"[Hinweis] speech:157 ignoriert: {e}")
    if n:
        ok, miss = cuda_libs_ok()
        parts.append("CUDA bereit" if ok else f"CUDA-Bibliotheken fehlen ({miss}) → "
                                               "GPU_Unterstuetzung_installieren.bat")
    if any(("AMD" in x or "Radeon" in x or "Intel" in x and "Arc" in x) for x in names):
        parts.append("AMD/Intel: Vulkan wählen")
    return bool(names), " · ".join(parts) or "keine Grafikkarte erkannt"


class WhisperCpp:
    """whisper.cpp (Vulkan) als externes Programm."""

    def __init__(self, exe, model, threads):
        self.exe, self.model, self.threads = exe, model, threads

    def words(self, audio16, lang, progress=None):
        import json
        import subprocess
        import tempfile
        import wave
        with tempfile.TemporaryDirectory() as td:
            wav = os.path.join(td, "a.wav")
            with wave.open(wav, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(SR16)
                w.writeframes((np.clip(audio16, -1, 1) * 32767).astype("<i2").tobytes())
            outp = os.path.join(td, "out")
            cmd = [self.exe, "-m", self.model, "-f", wav, "-l", lang, "-ml", "1", "-sow", "-oj", "-of", outp,
                   "-t", str(self.threads), "-pp"]
            ff.dbg(f"[whisper.cpp] {ff.cmd_str(cmd)}")
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **ff._POPEN_KW)
            log = []
            for line in p.stdout:
                if ff.CANCEL.is_set():
                    p.kill()
                    raise ff.Cancelled()
                t = line.decode("utf-8", "replace").rstrip()
                log.append(t)
                if "progress =" in t and progress:
                    try:
                        progress(int(t.split("progress =")[1].strip().rstrip("%")) / 100)
                    except ValueError:
                        pass
                elif "vulkan" in t.lower() or "error" in t.lower():
                    ff.dbg(f"[whisper.cpp] {t}")
            p.wait()
            if p.returncode != 0 or not os.path.exists(outp + ".json"):
                raise RuntimeError("whisper.cpp fehlgeschlagen:\n" + "\n".join(log[-15:]))
            with open(outp + ".json", encoding="utf-8", errors="replace") as f:
                data = json.load(f)
        words = []
        for seg in data.get("transcription", []):
            txt = seg.get("text", "")
            if not txt.strip() or txt.strip().startswith("["):
                continue
            o = seg.get("offsets", {})
            words.append((o.get("from", 0) / 1000, o.get("to", 0) / 1000, txt, 1.0))
        return words


def _dl_progress(progress, label):
    from .download import status_text
    if not progress:
        return None
    return lambda done, total, speed, eta: progress(done / total if total else 0.0,
                                                    status_text(label, done, total, speed, eta))


def _load_wcpp(name, log, progress):
    import zipfile
    from .download import fetch
    base = os.path.join(models_dir(), "whisper.cpp-vulkan")
    exe = os.path.join(base, "bin", "whisper-cli.exe")
    if not os.path.exists(exe):
        z = fetch(WCPP_URL, os.path.join(base, "vulkan.zip"), "whisper.cpp (Vulkan)",
                  _dl_progress(progress, "whisper.cpp (Vulkan)"))
        with zipfile.ZipFile(z) as zf:
            zf.extractall(os.path.join(base, "bin"))
        os.remove(z)
        if not os.path.exists(exe):
            found = [os.path.join(d, "whisper-cli.exe") for d, _, f in os.walk(base) if "whisper-cli.exe" in f]
            if not found:
                raise RuntimeError("whisper-cli.exe nicht im Download gefunden")
            exe = found[0]
    mfile = WCPP_MODELS.get(name, "ggml-small.bin")
    mpath = os.path.join(models_dir(), "whisper-ggml", mfile)
    if not os.path.exists(mpath):
        fetch(f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{mfile}", mpath, mfile,
              _dl_progress(progress, f"Modell {mfile}"))
    m = WhisperCpp(exe, mpath, max(1, os.cpu_count() or 4))
    if progress:
        progress(1.0, "Grafikkarte wird getestet (Vulkan)")
    m.words(np.zeros(SR16, np.float32) + 1e-4 * np.random.default_rng(0).standard_normal(SR16).astype(np.float32),
            "en")
    log("Spracherkennung läuft mit whisper.cpp über Vulkan (AMD/Intel/NVIDIA-Grafikkarte).")
    return m


def _fw_path(name, progress):
    """Faster-Whisper-Modell mit sichtbarem Download holen; Rückgabe: lokaler Ordner oder Name."""
    from .download import hf_snapshot
    repo = FW_REPOS.get(name)
    if not repo:
        return name
    dest = os.path.join(models_dir(), "whisper", repo.replace("/", "--"))
    try:
        return hf_snapshot(repo, dest, _dl_progress(progress, f"Modell {name}"), f"Modell {name}")
    except ff.Cancelled:
        raise
    except Exception as e:
        ff.dbg(f"[Whisper] eigener Download nicht möglich ({e}) – faster-whisper lädt selbst")
        return name


def get_model(name, log, device="auto", progress=None):
    """progress(anteil, text) – zeigt Downloads mit Geschwindigkeit und Restzeit."""
    key = (name, device)
    if key in _model_cache:
        return _model_cache[key]
    ff.dbg(f"[Whisper] Modell {name}, gewünschtes Gerät: {device}, Ordner {models_dir()}")
    model = None
    if device == "vulkan" or (device == "auto" and os.name == "nt" and _prefer_vulkan()):
        try:
            model = _load_wcpp(name, log, progress)
        except ff.Cancelled:
            raise
        except Exception as e:
            ff.dbg(f"[Whisper] Vulkan nicht nutzbar: {e}")
            (log if device == "vulkan" else ff.dbg)(f"Hinweis: Vulkan-Grafikkarte nicht nutzbar ({e}) – "
                                                    "es wird der Prozessor verwendet.")
            model = None
    if model is None:
        setup_cuda_dlls()
        from faster_whisper import WhisperModel
        path = _fw_path(name, progress)
        root = os.path.join(models_dir(), "whisper")
        if progress:
            progress(1.0, "Modell wird in den Speicher geladen")
        if device in ("auto", "cuda"):
            try:
                import ctranslate2
                n = ctranslate2.get_cuda_device_count()
                ff.dbg(f"[Whisper] CUDA-Geräte: {n}")
                if n == 0:
                    raise RuntimeError("keine NVIDIA-Grafikkarte/CUDA gefunden")
                ok, miss = cuda_libs_ok()
                if not ok:
                    raise RuntimeError(f"CUDA-Bibliotheken fehlen: {miss}")
                last = None
                for ct in ("float16", "int8_float16"):
                    try:
                        model = WhisperModel(path, device="cuda", compute_type=ct, download_root=root)
                        list(model.transcribe(np.zeros(SR16, np.float32), language="en")[0])  # Test
                        log(f"Spracherkennung läuft auf der NVIDIA-Grafikkarte ({ct}).")
                        break
                    except Exception as e:
                        ff.dbg(f"[Whisper] CUDA mit {ct} fehlgeschlagen: {e}")
                        model, last = None, e
                if model is None:
                    raise last
            except Exception as e:
                model = None
                msg = (f"NVIDIA-Grafikkarte nicht nutzbar ({e}). Abhilfe: GPU_Unterstuetzung_installieren.bat "
                       "ausführen. Es wird der Prozessor verwendet.")
                (log if device == "cuda" else ff.dbg)("Hinweis: " + msg)
        if model is None:
            model = WhisperModel(path, device="cpu", compute_type="int8", download_root=root,
                                 cpu_threads=max(1, (os.cpu_count() or 4)))
            log(f"Spracherkennung läuft auf dem Prozessor ({os.cpu_count()} Threads).")
    _model_cache[key] = model
    return model


def _prefer_vulkan():
    """Automatik: Vulkan nur, wenn keine nutzbare NVIDIA-CUDA da ist, aber eine AMD/Intel-Karte."""
    try:
        setup_cuda_dlls()
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0 and cuda_libs_ok()[0]:
            return False
    except Exception as e:      # noqa: BLE001
        ff.dbg(f"[Hinweis] speech:340 ignoriert: {e}")
    names = " ".join(list_gpus())
    return any(k in names for k in ("AMD", "Radeon", "Arc"))


def transcribe_words(model, audio16, lang, progress=None):
    """Liefert [(start, ende, wort, wahrscheinlichkeit)] in Sekunden relativ zum Ausschnitt."""
    if len(audio16) < SR16 // 4 or float(np.abs(audio16).max()) < 1e-4:
        return []
    peak = float(np.abs(audio16).max())
    a = (audio16 / peak * 0.9).astype(np.float32) if peak > 0 else audio16
    if isinstance(model, WhisperCpp):
        words = model.words(a, lang, progress)
        ff.dbg(f"[whisper.cpp {lang}] " + "".join(w[2] for w in words).strip()[:400])
        return words
    segs, _ = model.transcribe(a, language=lang, word_timestamps=True, vad_filter=True,
                               beam_size=5, condition_on_previous_text=False)
    words = []
    dur = len(audio16) / SR16
    for s in segs:
        if ff.CANCEL.is_set():
            raise ff.Cancelled()
        ff.dbg(f"[Whisper {lang}] {s.start:7.2f}–{s.end:7.2f}: {s.text.strip()}")
        for w in (s.words or []):
            words.append((float(w.start), float(w.end), w.word, float(getattr(w, "probability", 1.0))))
        if progress:
            progress(min(1.0, s.end / dur))
    return words


def vad_intervals(audio16):
    """Sprachbereiche ohne Whisper: Silero-VAD (in faster-whisper enthalten) oder Energie."""
    if len(audio16) < SR16 // 4:
        return []
    try:
        from faster_whisper.vad import get_speech_timestamps, VadOptions
        ts = get_speech_timestamps(audio16.astype(np.float32),
                                   VadOptions(min_silence_duration_ms=120, speech_pad_ms=40))
        return [(t["start"] / SR16, t["end"] / SR16) for t in ts]
    except Exception:
        return _energy_vad(audio16)


def has_speech(audio16):
    """Ist in diesem Ausschnitt überhaupt Sprache? (Silero-VAD; im Zweifel ja)."""
    if len(audio16) < SR16 // 4:
        return False
    if float(np.sqrt(np.mean(np.square(audio16, dtype=np.float64)))) < 10 ** (-60 / 20):
        return False                                   # praktisch digitale Stille
    try:
        from faster_whisper.vad import get_speech_timestamps, VadOptions
        ts = get_speech_timestamps(audio16.astype(np.float32),
                                   VadOptions(threshold=0.35, min_speech_duration_ms=150, speech_pad_ms=40))
        return bool(ts)
    except Exception as e:      # noqa: BLE001
        ff.dbg(f"[Sprache] VAD nicht verfügbar ({e}) – Whisper prüft selbst")
        return True


def _energy_vad(x):
    hop = SR16 // 100
    n = len(x) // hop
    if n < 5:
        return []
    F = np.abs(np.fft.rfft(x[:n * hop].reshape(n, hop) * np.hanning(hop), axis=1)) ** 2
    f = np.fft.rfftfreq(hop, 1 / SR16)
    speech = F[:, (f > 250) & (f < 3500)].sum(1)
    rest = F.sum(1) + 1e-12
    e = 10 * np.log10(speech + 1e-12)
    thr = np.percentile(e, 30) + 8
    act = (e > thr) & (speech / rest > 0.5)
    out, start = [], None
    for i, a in enumerate(act):
        if a and start is None:
            start = i
        if not a and start is not None:
            if i - start >= 8:
                out.append((start / 100, i / 100))
            start = None
    if start is not None:
        out.append((start / 100, n / 100))
    return out


def speech_mask(audio16, lang, model, pad=0.04):
    """(Liste der Sprachintervalle, Liste der Wörter). Wörter nur mit Whisper."""
    words = []
    if model is not None:
        try:
            words = transcribe_words(model, audio16, lang)
        except ff.Cancelled:
            raise
        except Exception:
            words = []
    if words:
        iv = [(max(0.0, s - pad), e + pad) for s, e, w, p in words if e > s]
        src = "Whisper-Wörter"
    else:
        iv = [(s - pad, e + pad) for s, e in vad_intervals(audio16)]
        src = "Pausenerkennung (VAD)"
    ff.dbg(f"[Sprache {lang}] {len(iv)} Sprachbereiche aus {src}: "
           + ", ".join(f"{a:.2f}–{b:.2f}" for a, b in iv[:30]) + (" …" if len(iv) > 30 else ""))
    return _merge(iv), words


def _merge(iv):
    iv = sorted(iv)
    out = []
    for s, e in iv:
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out
