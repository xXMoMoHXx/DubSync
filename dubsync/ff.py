"""Hilfsfunktionen rund um ffmpeg/ffprobe: Programme finden, Dateien untersuchen,
Ton sequentiell als float32-PCM lesen."""
import json
import os
import shutil
import subprocess
import sys
import threading

import numpy as np


class Cancelled(Exception):
    pass


CANCEL = threading.Event()

# Debug-Ausgabe: wird von run_job gesetzt (Funktion msg -> None)
_DBG = None


def set_debug(fn):
    global _DBG
    _DBG = fn


def dbg(msg):
    if _DBG:
        try:
            _DBG(msg)
        except Exception:
            pass


def anon(text):
    """Benutzerordner und Benutzernamen aus Texten entfernen (für Logs/Berichte zum Weitergeben)."""
    if not text:
        return text
    home = os.path.expanduser("~")
    user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    for h in {home, home.replace("\\", "/"), home.replace("/", "\\")}:
        if len(h) > 3:
            text = text.replace(h, "%USERPROFILE%")
    if len(user) >= 3:
        import re
        text = re.sub(r"(?i)(?<![A-Za-z0-9])" + re.escape(user) + r"(?![A-Za-z0-9])", "<Benutzer>", text)
    return text


def cmd_str(cmd):
    return " ".join(f'"{c}"' if (" " in str(c) or not str(c)) else str(c) for c in cmd)


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _find_tool(name):
    exe = name + (".exe" if os.name == "nt" else "")
    base = app_dir()
    for cand in (os.path.join(base, "ffmpeg", "bin", exe), os.path.join(base, "ffmpeg", exe),
                 os.path.join(base, exe)):
        if os.path.isfile(cand):
            return cand
    return shutil.which(name)


FFMPEG = _find_tool("ffmpeg")
FFPROBE = _find_tool("ffprobe")

_POPEN_KW = {}
if os.name == "nt":
    _POPEN_KW["creationflags"] = 0x08000000  # CREATE_NO_WINDOW


def check_tools():
    if not FFMPEG or not FFPROBE:
        raise RuntimeError("ffmpeg/ffprobe wurde nicht gefunden. Bitte DubSync_starten.bat ausführen "
                           "(lädt ffmpeg automatisch) oder ffmpeg in den Ordner 'ffmpeg' legen.")


_SOXR = None


def has_soxr():
    global _SOXR
    if _SOXR is None:
        try:
            out = subprocess.run([FFMPEG, "-hide_banner", "-buildconf"], capture_output=True,
                                 text=True, check=False, **_POPEN_KW).stdout
            _SOXR = "libsoxr" in out
        except Exception:
            _SOXR = False
    return _SOXR


def resample_filter(sr):
    if has_soxr():
        return f"aresample={sr}:resampler=soxr:precision=28"
    return f"aresample={sr}:filter_size=64:phase_shift=10:cutoff=0.97"


def run(cmd, check=True):
    import time as _t
    t0 = _t.time()
    dbg(f"[ffmpeg] {cmd_str(cmd)}")
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       check=False, **_POPEN_KW)
    dbg(f"[ffmpeg] fertig, Rückgabe {p.returncode}, {_t.time() - t0:.2f} s"
        + (f"\n{p.stderr.strip()[-800:]}" if p.stderr.strip() else ""))
    if check and p.returncode != 0:
        raise RuntimeError("ffmpeg-Fehler:\n" + " ".join(cmd) + "\n" + p.stderr[-3000:])
    return p


def run_progress(cmd, duration, progress):
    """ffmpeg mit Fortschrittsanzeige (-progress) ausführen."""
    import time as _t
    full = cmd[:1] + ["-progress", "pipe:1", "-nostats"] + cmd[1:]
    dbg(f"[ffmpeg] {cmd_str(full)}")
    t0 = _t.time()
    p = subprocess.Popen(full, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_POPEN_KW)
    err = []
    threading.Thread(target=lambda: err.extend(l.decode("utf-8", "replace") for l in p.stderr),
                     daemon=True).start()
    for line in p.stdout:
        if CANCEL.is_set():
            p.kill()
            raise Cancelled()
        line = line.decode("utf-8", "replace").strip()
        if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
            try:
                t = int(line.split("=")[1]) / 1e6
                if duration:
                    progress(min(1.0, t / duration))
            except ValueError:
                pass
    p.wait()
    dbg(f"[ffmpeg] fertig, Rückgabe {p.returncode}, {_t.time() - t0:.2f} s")
    if p.returncode != 0:
        raise RuntimeError("ffmpeg-Fehler:\n" + cmd_str(full) + "\n" + "".join(err)[-3000:])


# ---------------------------------------------------------------------------
# Untersuchen
# ---------------------------------------------------------------------------
TEXT_SUBS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}


def _dur_from_tags(tags):
    for k, v in (tags or {}).items():
        if k.upper().startswith("DURATION"):
            try:
                h, m, s = v.split(":")
                return int(h) * 3600 + int(m) * 60 + float(s)
            except Exception:
                pass
    return None


def fmt_time(t, ms=True):
    if t is None:
        return "?"
    neg = t < 0
    t = abs(t)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    txt = f"{h}:{m:02d}:{s:06.3f}" if ms else f"{h}:{m:02d}:{int(s):02d}"
    return ("-" if neg else "") + txt


def _ratio(txt):
    """„16:9“ -> 1.777…; ungültig/„0:1“ -> None."""
    try:
        a, b = (float(x) for x in str(txt).split(":"))
        return a / b if a > 0 and b > 0 else None
    except (ValueError, TypeError):
        return None


def probe(path):
    p = run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
             "-show_chapters", path])
    data = json.loads(p.stdout)
    fmt = data.get("format", {})
    fdur = float(fmt.get("duration", 0) or 0)
    fstart = float(fmt.get("start_time", 0) or 0)
    info = {"path": path, "duration": fdur, "start_time": fstart, "audio": [], "subs": [],
            "format_name": fmt.get("format_name", ""), "size": int(fmt.get("size", 0) or 0),
            "video": [], "chapters": [], "covers": 0}
    for s in data.get("streams", []):
        tags = s.get("tags", {}) or {}
        lang = tags.get("language", "und")
        title = tags.get("title", "")
        dur = s.get("duration")
        dur = float(dur) if dur not in (None, "N/A") else (_dur_from_tags(tags) or fdur)
        st = s.get("start_time")
        st = float(st) if st not in (None, "N/A") else fstart
        kind = s.get("codec_type")
        base = {"index": s["index"], "codec": s.get("codec_name", "?"), "lang": lang, "title": title,
                "duration": dur, "start_time": st, "default": bool((s.get("disposition") or {}).get("default"))}
        if kind == "audio":
            base.update(channels=int(s.get("channels", 2) or 2),
                        layout=s.get("channel_layout", ""),
                        sample_rate=int(s.get("sample_rate", 48000) or 48000),
                        bit_rate=int(s["bit_rate"]) if str(s.get("bit_rate", "")).isdigit() else None,
                        profile=s.get("profile", ""),
                        rel=len(info["audio"]))
            info["audio"].append(base)
        elif kind == "subtitle":
            base.update(rel=len(info["subs"]), text=s.get("codec_name") in TEXT_SUBS,
                        forced=bool((s.get("disposition") or {}).get("forced")))
            info["subs"].append(base)
        elif kind == "video" and (s.get("disposition") or {}).get("attached_pic"):
            info["covers"] += 1          # Coverbild (kein echtes Video)
        elif kind == "video":
            base.update(rel=len(info["video"]), width=s.get("width"), height=s.get("height"),
                        fps=s.get("r_frame_rate"), dar=_ratio(s.get("display_aspect_ratio")))
            if not base["dar"] and s.get("width") and s.get("height"):
                sar = _ratio(s.get("sample_aspect_ratio")) or 1.0
                base["dar"] = s["width"] / s["height"] * sar
            info["video"].append(base)
    for c in data.get("chapters", []):
        info["chapters"].append({"start": float(c["start_time"]), "end": float(c["end_time"]),
                                 "title": (c.get("tags") or {}).get("title", "")})
    return info


def describe_audio(a):
    ch = {1: "Mono", 2: "Stereo", 6: "5.1", 8: "7.1"}.get(a["channels"], f"{a['channels']} Kan.")
    name = a["codec"].upper()
    if a.get("profile") and a["codec"] in ("dts", "truehd", "eac3", "aac"):
        name += f" ({a['profile']})"
    t = f"#{a['rel']}: {a['lang']} – {name} {ch}, {a['sample_rate']} Hz"
    if a.get("title"):
        t += f" – „{a['title']}“"
    return t + (f" – {fmt_time(a['duration'], ms=False)}" if a["duration"] else " – Länge unbekannt")


def describe_sub(s):
    t = f"#{s['rel']}: {s['lang']} – {s['codec']}"
    if s.get("title"):
        t += f" – „{s['title']}“"
    if s.get("forced"):
        t += " (forced)"
    if not s["text"]:
        t += " [Bild-Untertitel, nicht nutzbar]"
    return t


# ---------------------------------------------------------------------------
# Sequentielles Lesen
# ---------------------------------------------------------------------------
# Kopien der Tonspuren in kleinen Zwischendateien: (Pfad, Spur) -> Zwischendatei.
# Die großen Videodateien werden so nur einmal gelesen; alle weiteren Durchgänge lesen die kleine Kopie.
AUDIO_CACHE = {}


def _cache_key(path, a_rel):
    return (os.path.normcase(os.path.abspath(path)), int(a_rel))


def cached_audio(path, a_rel):
    """(Pfad, Spur) der kleinen Kopie, falls vorhanden – sonst das Original."""
    c = AUDIO_CACHE.get(_cache_key(path, a_rel))
    if c and os.path.exists(c):
        return c, 0
    return path, a_rel


def decode_cmd(path, a_rel, sr, layout=None, mono=False, pre_filters=(), copy_to=None):
    """ffmpeg-Befehl zum Dekodieren. copy_to: im selben Durchgang die Tonspur unverändert in diese
    (kleine) Datei kopieren – danach liest DubSync nur noch die Kopie."""
    if copy_to is None:
        path, a_rel = cached_audio(path, a_rel)
    filters = list(pre_filters) + [resample_filter(sr)]
    if mono:
        filters.append("aformat=sample_fmts=flt:channel_layouts=mono")
    elif layout:
        filters.append(f"aformat=sample_fmts=flt:channel_layouts={layout}")
    else:
        filters.append("aformat=sample_fmts=flt")
    cmd = [FFMPEG, "-v", "error", "-nostdin", "-i", path]
    if copy_to is not None:
        cmd += ["-y", "-map", f"0:a:{a_rel}", "-vn", "-sn", "-dn", "-c:a", "copy", "-f", "matroska", copy_to]
    return cmd + ["-map", f"0:a:{a_rel}", "-vn", "-sn", "-dn", "-af", ",".join(filters), "-f", "f32le", "pipe:1"]


class PCMStream:
    """Liest einen ffmpeg-PCM-Strom nur vorwärts, mit Ringpuffer für kleine Rücksprünge."""

    def __init__(self, cmd, channels, ring_samples):
        self.C = channels
        self.ring = ring_samples
        dbg(f"[Strom] {channels} Kanäle, Puffer {ring_samples} Samples: {cmd_str(cmd)}")
        self.p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  bufsize=1 << 20, **_POPEN_KW)
        self.buf = np.zeros((0, channels), np.float32)
        self.buf_start = 0
        self.pos = 0
        self.eof = False
        self._err = []
        threading.Thread(target=self._drain_err, daemon=True).start()

    def _drain_err(self):
        for line in self.p.stderr:
            if len(self._err) < 200:
                self._err.append(line.decode("utf-8", "replace"))

    def errors(self):
        return "".join(self._err)

    def _pull(self, n):
        if self.eof or n <= 0:
            return np.zeros((0, self.C), np.float32)
        want = n * self.C * 4
        chunks = []
        got = 0
        while got < want:
            if CANCEL.is_set():
                self.close()
                raise Cancelled()
            b = self.p.stdout.read(min(want - got, 1 << 22))
            if not b:
                self.eof = True
                break
            chunks.append(b)
            got += len(b)
        raw = b"".join(chunks)
        usable = len(raw) // (self.C * 4) * self.C * 4
        arr = np.frombuffer(raw[:usable], np.float32).reshape(-1, self.C)
        self.pos += len(arr)
        return arr

    def _append(self, arr):
        if len(arr) == 0:
            return
        if len(arr) >= self.ring:
            self.buf = arr[-self.ring:].copy()
        else:
            keep = max(0, self.ring - len(arr))
            self.buf = np.concatenate([self.buf[-keep:] if keep else self.buf[:0], arr])
        self.buf_start = self.pos - len(self.buf)

    def read(self, start, n):
        """Liefert n Samples ab Sample-Position start (Nullen außerhalb)."""
        out = np.zeros((n, self.C), np.float32)
        if n <= 0:
            return out
        end = start + n
        # vorwärts springen
        while self.pos < start and not self.eof:
            step = min(start - self.pos, 1 << 18)
            self._append(self._pull(step))
        while self.pos < end and not self.eof:
            self._append(self._pull(min(end - self.pos, 1 << 18)))
        lo = max(start, self.buf_start)
        hi = min(end, self.pos)
        if start < self.buf_start and start >= 0 and self.buf_start > 0:
            raise RuntimeError("Interner Fehler: Rücksprung größer als Puffer")
        if hi > lo:
            out[lo - start:hi - start] = self.buf[lo - self.buf_start:hi - self.buf_start]
        return out

    def read_rest(self):
        """Liest bis zum Ende und gibt die Gesamtlänge zurück."""
        while not self.eof:
            self._append(self._pull(1 << 18))
        return self.pos

    def close(self):
        try:
            self.p.kill()
        except Exception:
            pass
        try:
            self.p.wait(timeout=5)
        except Exception:
            pass


class SeekStream:
    """Wie PCMStream, darf aber beliebig zurückspringen: dann wird neu dekodiert und vorgespult
    (exakt dieselbe Sample-Zählung wie beim ersten Durchgang)."""

    def __init__(self, cmd, channels, ring_samples, label=""):
        self.cmd, self.C, self.ring, self.label = cmd, channels, ring_samples, label
        self.s = PCMStream(cmd, channels, ring_samples)
        self.reopens = 0

    def read(self, start, n):
        if start < self.s.buf_start and self.s.buf_start > 0:
            self.reopens += 1
            dbg(f"[Strom] {self.label}: Rücksprung zu Sample {start} (Puffer ab {self.s.buf_start}) – "
                f"neu öffnen und vorspulen (#{self.reopens})")
            self.s.close()
            self.s = PCMStream(self.cmd, self.C, self.ring)
        return self.s.read(start, n)

    def close(self):
        self.s.close()


def _copy_is_exact(path, a_rel, copy, secs=10):
    """Liefert die Kopie Sample für Sample denselben Ton wie das Original? (Bei MP3/AAC kann beim Kopieren
    die Encoder-Verzögerung verloren gehen – dann wird die Kopie nicht benutzt.)"""
    def head(p, rel):
        cmd = [FFMPEG, "-v", "error", "-nostdin", "-i", p, "-map", f"0:a:{rel}", "-vn", "-sn", "-dn",
               "-t", str(secs), "-f", "f32le", "pipe:1"]
        r = subprocess.run(cmd, capture_output=True, check=False, **_POPEN_KW)
        return np.frombuffer(r.stdout, np.float32) if r.returncode == 0 else None
    try:
        a, b = head(path, a_rel), head(copy, 0)
        ok = a is not None and b is not None and len(a) > 0 and len(a) == len(b) and np.array_equal(a, b)
    except Exception as e:      # noqa: BLE001
        dbg(f"[Lesen] Vergleich Kopie/Original nicht möglich: {e}")
        ok = False
    if not ok:
        dbg(f"[Lesen] Kopie von {os.path.basename(path)} a:{a_rel} weicht am Anfang ab (z. B. MP3/AAC-Verzögerung) "
            "– weitere Durchgänge lesen das Original")
        try:
            os.remove(copy)
        except OSError:
            pass
    return ok


def read_all_mono(path, a_rel, sr, pre_filters=(), expected_dur=None, progress=None, copy_to=None):
    """Ganze Spur als Mono lesen. copy_to: dabei eine Kopie der Tonspur anlegen (siehe AUDIO_CACHE)."""
    if copy_to is not None and cached_audio(path, a_rel)[0] != path:
        copy_to = None                       # Kopie gibt es schon
    cmd = decode_cmd(path, a_rel, sr, mono=True, pre_filters=pre_filters, copy_to=copy_to)
    st = PCMStream(cmd, 1, 1)
    parts = []
    total = 0
    blk = sr * 60
    try:
        while not st.eof:
            arr = st._pull(blk)
            if len(arr):
                parts.append(arr[:, 0].copy())
                total += len(arr)
            if progress and expected_dur:
                progress(min(1.0, total / sr / expected_dur))
    finally:
        err = st.errors()
        st.close()
    if total == 0:
        raise RuntimeError(f"Konnte keine Tondaten aus {os.path.basename(path)} lesen.\n{err}")
    dbg(f"[Lesen] {os.path.basename(path)} Spur a:{a_rel}: {total} Samples @ {sr} Hz = {total / sr:.3f} s"
        + (f" (Filter: {', '.join(pre_filters)})" if pre_filters else ""))
    if copy_to is not None:
        if os.path.exists(copy_to) and os.path.getsize(copy_to) > 0 and _copy_is_exact(path, a_rel, copy_to):
            AUDIO_CACHE[_cache_key(path, a_rel)] = copy_to
            dbg(f"[Lesen] Kopie der Tonspur für weitere Durchgänge: {os.path.basename(copy_to)} "
                f"({os.path.getsize(copy_to) / 1e6:.0f} MB)")
        else:
            dbg("[Lesen] Kopie der Tonspur fehlt – weitere Durchgänge lesen das Original")
    return np.concatenate(parts)
