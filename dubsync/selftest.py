"""Selbsttest: erzeugt einen kurzen Testfilm mit bekannten Fehlern und prüft, ob DubSync sie richtig findet."""
import os
import shutil
import subprocess
import tempfile
import time

import numpy as np

from . import ff, analysis as A
from .pipeline import Job, run_job

SR = 48000


def _film(rng, dur):
    n = dur * SR
    me = rng.standard_normal((n, 6)).astype(np.float32) * 0.002
    t = 0.0
    while t < dur:                              # Musik
        d = rng.uniform(1.5, 4)
        a, b = int(t * SR), min(n, int((t + d) * SR))
        tt = np.arange(b - a) / SR
        ch = sum(np.sin(2 * np.pi * f * tt) for f in rng.choice([110, 147, 165, 196, 220, 262, 330], 3))
        me[a:b, 0] += 0.08 * ch * np.exp(-tt)
        me[a:b, 1] += 0.06 * ch * np.exp(-tt)
        t += d
    for _ in range(dur):                        # Geräusche
        a = int(rng.uniform(0, dur - 1) * SR)
        m = int(rng.uniform(0.05, 0.5) * SR)
        me[a:a + m, rng.integers(0, 6)] += rng.standard_normal(m).astype(np.float32) * \
            np.exp(-np.arange(m) / (m / 4)).astype(np.float32) * 0.2

    def dialog(seed):
        r, tim = np.random.default_rng(seed), np.random.default_rng(7)
        d = np.zeros(n, np.float32)
        t = 1.0
        while t < dur - 2:
            ln = tim.uniform(0.15, 0.5)
            m = int(ln * SR)
            tt = np.arange(m) / SR
            f0 = r.uniform(100, 230)
            d[int(t * SR):int(t * SR) + m] += 0.2 * sum(np.sin(2 * np.pi * f0 * k * tt) / k for k in range(1, 6)) * \
                np.minimum(1, np.minimum(tt / 0.02, (ln - tt) / 0.05))
            t += ln + tim.uniform(0.1, 1.2)
        return d
    en, de = me.copy(), me.copy()
    en[:, 2] += dialog(1)
    de[:, 2] += dialog(2)
    return en, de * 0.7


def _enc(arr, ch, path, args):
    p = subprocess.Popen([ff.FFMPEG, "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", str(ch), "-i",
                          "pipe:0", *args, path], stdin=subprocess.PIPE, **ff._POPEN_KW)
    p.stdin.write(np.clip(arr, -1, 1).astype(np.float32).tobytes())
    p.stdin.close()
    p.wait()


def _video_film(tmp):
    """60-s-Film mit Bild: Dialogszene 15–45 s ohne Musik, im Deutschen fehlen 25,0–28,4 s (Kameraschnitte).
    Referenz: NTSC (23,976 fps, 3:2-Pulldown). Anzupassen: PAL (25 fps, 4,2 % schneller), kleiner, mit
    schwarzen Balken und Senderlogo."""
    rng = np.random.default_rng(5)
    dur, dlg, cut = 60.0, (15.0, 45.0), (25.0, 28.4)
    b = {0.0, dur, dlg[0], dlg[1], cut[0], cut[1]}
    t = 0.0
    while t < dur - 3:
        t += rng.uniform(2.0, 5.0)
        b.add(round(t, 2))
    b = sorted(b)
    b = [x for i, x in enumerate(b) if i == 0 or x - b[i - 1] > 0.8]
    shots = []
    for i in range(len(b) - 1):
        alt = 1000 + sum(1 for s in shots if s[2] >= 1000) % 2
        shots.append((b[i], b[i + 1], alt if dlg[0] <= b[i] < dlg[1] else i))
    yy, xx = np.mgrid[0:90, 0:160].astype(np.float32)

    def frame(tc):
        a, _, setup = next((s for s in shots if s[0] <= tc < s[1]), shots[-1])
        r = np.random.default_rng(setup)
        img = np.full((90, 160), r.uniform(80, 170), np.float32)
        for _ in range(4):
            fx, fy, ph = r.uniform(0.02, 0.12), r.uniform(0.02, 0.12), r.uniform(0, 6.3)
            v, amp = r.uniform(-1, 1) * (0.2 if setup >= 1000 else 1.5), r.uniform(20, 50)
            img += amp * np.sin(fx * xx + fy * yy + ph + v * (tc - a))
        if setup >= 1000:
            img[50:60, 75:85] += 25 * np.sin(tc * 9)
        g = np.clip(img, 0, 255).astype(np.uint8)
        return np.stack([g, g, 255 - g], 2)
    n = int(dur * SR)
    me = np.zeros((n, 2), np.float32)
    t = 0.0
    while t < dur:
        d = rng.uniform(1.5, 4)
        a_, b_ = int(t * SR), min(n, int((t + d) * SR))
        tt = np.arange(b_ - a_) / SR
        if not (dlg[0] - 0.5 < t < dlg[1]):
            ch = sum(np.sin(2 * np.pi * f * tt) for f in rng.choice([110, 147, 165, 196, 220, 262, 330], 3))
            me[a_:b_] += (0.08 * ch * np.exp(-tt))[:, None]
        t += d

    def dialog(seed, own):
        r, tim, o = np.random.default_rng(seed), np.random.default_rng(9), np.random.default_rng(seed + 1)
        d = np.zeros(n, np.float32)
        t = 1.0
        while t < dur - 2:
            ln, gap = tim.uniform(0.15, 0.5), tim.uniform(0.1, 1.2)
            if own and dlg[0] <= t < dlg[1]:
                ln, gap = o.uniform(0.15, 0.5), o.uniform(0.1, 1.2)
            m = int(ln * SR)
            tt = np.arange(m) / SR
            f0 = r.uniform(100, 230)
            d[int(t * SR):int(t * SR) + m] += 0.2 * sum(np.sin(2 * np.pi * f0 * k * tt) / k for k in range(1, 6)) * \
                np.minimum(1, np.minimum(tt / 0.02, (ln - tt) / 0.05))
            t += ln + gap
        return d
    i0, i1 = int(dlg[0] * SR), int(dlg[1] * SR)
    en = me + dialog(1, False)[:, None]
    de = me + dialog(2, True)[:, None]
    en[i0:i1] += rng.standard_normal((i1 - i0, 2)).astype(np.float32) * 0.003
    de[i0:i1] += rng.standard_normal((i1 - i0, 2)).astype(np.float32) * 0.003
    de = np.concatenate([np.zeros((int(0.2 * SR), 2), np.float32), de[:int(cut[0] * SR)], de[int(cut[1] * SR):]])
    _enc(en, 2, os.path.join(tmp, "v_en.ac3"), ["-c:a", "ac3", "-b:a", "192k"])
    _enc(de * 0.7, 2, os.path.join(tmp, "v_de.ac3"),
         ["-af", "aresample=48000,asetrate=50050,aresample=48000", "-c:a", "ac3", "-b:a", "192k"])

    def video(path, rate, n_frames, tfun, vf, audio):
        p = subprocess.Popen([ff.FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "160x90",
                              "-r", rate, "-i", "pipe:0", "-i", audio, "-map", "0:v", "-map", "1:a", "-vf", vf,
                              "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p",
                              "-c:a", "copy", path], stdin=subprocess.PIPE, **ff._POPEN_KW)
        for k in range(n_frames):
            tc = tfun(k)
            p.stdin.write((frame(tc) if tc is not None else np.zeros((90, 160, 3), np.uint8)).tobytes())
        p.stdin.close()
        p.wait()
    fn = 24000 / 1001
    video(os.path.join(tmp, "v_en.mkv"), "24000/1001", int(dur * fn), lambda k: k / fn,
          "telecine=pattern=23", os.path.join(tmp, "v_en.ac3"))
    sp, de_dur = 25 / fn, len(de) / SR

    def de_t(k):
        tc = k / 25 * sp - 0.2
        if tc < 0:
            return None
        return tc if tc < cut[0] else tc + (cut[1] - cut[0])
    video(os.path.join(tmp, "v_de.mkv"), "25", int(de_dur / sp * 25), de_t,
          "scale=144:60,pad=144:80:0:10:black,drawbox=x=120:y=12:w=18:h=8:color=white@0.9:t=fill",
          os.path.join(tmp, "v_de.ac3"))
    return cut


def run(log, progress=None, debug=None):
    """Gibt (bestanden, [Zeilen]) zurück."""
    ff.check_tools()
    lines, ok = [], True
    t0 = time.time()
    tmp = tempfile.mkdtemp(prefix="dubsync_selbsttest_")
    try:
        log("Selbsttest: Testfilm wird erzeugt (90 s) …")
        rng = np.random.default_rng(42)
        en, de_full = _film(rng, 90)
        # Anzupassende Fassung: 4,2 s bei 30 s fehlen, Szenen 60–75 s und 75–90 s vertauscht,
        # 12 ms Empfangsausfall bei 50 s
        cut_a, cut_len = 30.0, 4.2
        de = np.concatenate([np.zeros((int(0.3 * SR), 6), np.float32), de_full[:int(cut_a * SR)],
                             de_full[int((cut_a + cut_len) * SR):int(60 * SR)],
                             de_full[int(75 * SR):], de_full[int(60 * SR):int(75 * SR)]])
        i = int((50 - cut_len + 0.3) * SR)
        de = np.concatenate([de[:i], de[i + int(0.012 * SR):]])
        st = de[:, :2] + 0.7 * de[:, 2:3]
        _enc(en, 6, os.path.join(tmp, "en.ac3"), ["-c:a", "ac3", "-b:a", "448k"])
        _enc(st, 2, os.path.join(tmp, "de.ac3"), ["-c:a", "ac3", "-b:a", "192k"])
        ff.run([ff.FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=160x90:r=25:d=90",
                "-i", os.path.join(tmp, "en.ac3"), "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset",
                "ultrafast", "-crf", "45", "-c:a", "copy", os.path.join(tmp, "film_en.mkv")])
        if progress:
            progress(0.15)
        job = Job(en_path=os.path.join(tmp, "film_en.mkv"), en_track=0, de_path=os.path.join(tmp, "de.ac3"),
                  de_track=0, out_dir=os.path.join(tmp, "out"), fmt="FLAC (verlustfrei, empfohlen)",
                  speech_cuts=False, subs_mode="none", review=False, previews=False, save_project=False)
        r = run_job(job, lambda m: None, lambda d: progress and progress(0.15 + 0.75 * d["overall"]), debug=debug)
        segs = r["segments"]
        out = ff.read_all_mono(r["output"], 0, SR)
        ref = ff.read_all_mono(job.en_path, 0, SR)
        # 1) Länge
        dl = abs(len(out) - len(ref)) / SR * 1000
        good = dl < 1
        ok &= good
        lines.append(f"{'✓' if good else '✗'} Länge der neuen Spur exakt (Abweichung {dl:.2f} ms)")
        # 2) fehlende Szene gefunden
        ins = [s for s in segs if s["src"] == "en" and not s.get("glitch")]
        hit = any(abs(s["a"] - cut_a) < 0.6 and abs((s["b"] - s["a"]) - cut_len) < 1.2 for s in ins)
        ok &= hit
        lines.append(f"{'✓' if hit else '✗'} Fehlende Szene (4,2 s bei 0:30) gefunden und mit Referenz gefüllt")
        # 3) umgestellte Szenen
        reo = sum(1 for s in segs if s["src"] == "de" and s.get("reorder"))
        en_late = sum(s["b"] - s["a"] for s in ins if s["a"] > 58)
        good = en_late < 3
        ok &= good
        lines.append(f"{'✓' if good else '✗'} Umgestellte Szenen erkannt ({reo} Bereich(e), "
                     f"{en_late:.1f} s Referenz-Ton nötig)")
        # 4) Empfangsfehler
        errs = r["res"].get("errors", [])
        hit = any(e["type"] == "loss" and abs(e["ms"] - 12) < 1.5 for e in errs)
        ok &= hit
        lines.append(f"{'✓' if hit else '✗'} Empfangsausfall (12 ms) erkannt"
                     + (" – gefunden: " + ", ".join(f"{e['ms']:.1f} ms" for e in errs) if errs else ""))
        # 5) Synchronität
        de_dec = ff.read_all_mono(job.de_path, 0, SR)
        worst = 0.0
        for s in segs:
            if s["src"] != "de" or s["b"] - s["a"] < 4:
                continue
            for t in np.linspace(s["a"] + 0.5, s["b"] - 2, 3):
                o = out[int(t * SR):int((t + 1) * SR)]
                g0 = int((t + s["d"]) * SR) - 480
                g = de_dec[max(0, g0):g0 + SR + 960]
                if len(g) < SR + 960:
                    continue
                lag, q = A.gcc_lag(o, g)
                if q > 8:
                    worst = max(worst, abs(lag - 480) / SR * 1000)
        good = worst < 0.1
        ok &= good
        lines.append(f"{'✓' if good else '✗'} Synchron auf {worst:.3f} ms (Ziel: unter 0,1 ms)")
        # 6) Bildabgleich: NTSC-Referenz gegen PAL-Fassung mit Balken und Logo, Schnitt in einer Dialogszene
        log("Selbsttest: Testfilm mit Bild wird erzeugt (60 s) …")
        cut = _video_film(tmp)
        if progress:
            progress(0.92)
        job = Job(en_path=os.path.join(tmp, "v_en.mkv"), en_track=0, de_path=os.path.join(tmp, "v_de.mkv"),
                  de_track=0, out_dir=os.path.join(tmp, "out_v"), fmt="FLAC (verlustfrei, empfohlen)",
                  speech_cuts=False, subs_mode="none", review=False, previews=False, save_project=False,
                  mux_mkv=False, detect_errors=False)
        r = run_job(job, lambda m: None, lambda d: progress and progress(0.92 + 0.08 * d["overall"]), debug=debug)
        ins = [s for s in r["segments"] if s["src"] == "en"]
        hit = any(abs(s["a"] - cut[0]) < 0.1 and abs(s["b"] - cut[1]) < 0.1 for s in ins)   # ±2,5 Bilder
        pal = abs(float(r["res"]["ratio"]) - 25 * 1001 / 24000) < 1e-5
        good = hit and pal and r["res"].get("video_used")
        ok &= good
        lines.append(f"{'✓' if good else '✗'} Bildabgleich (NTSC ↔ PAL, Balken, Logo): Schnitt in Dialogszene "
                     + ("bildgenau gefunden" if hit else "nicht genau gefunden: "
                        + ", ".join(f"{s['a']:.2f}–{s['b']:.2f} s" for s in ins)))
        lines.append(f"Dauer: {time.time() - t0:.0f} s")
    except Exception as e:
        ok = False
        lines.append(f"✗ Fehler: {e}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # Komponenten
    try:
        from . import speech
        lines.append(("✓" if speech.whisper_available() else "–") + " Spracherkennung (faster-whisper) "
                     + ("installiert" if speech.whisper_available() else "nicht installiert (optional)"))
        lines.append("ℹ " + speech.gpu_info()[1])
    except Exception as e:      # noqa: BLE001
        ff.dbg(f"[Hinweis] selftest:259 ignoriert: {e}")
    lines.append(f"ℹ Hochwertiges Resampling (soxr): {'ja' if ff.has_soxr() else 'nein'}")
    # Offline-Übersetzung der Untertitel (ohne DeepL-Schlüssel)
    try:
        import importlib.util as iu
        have = all(iu.find_spec(m) is not None for m in ("ctranslate2", "sentencepiece"))
        lines.append(("✓ Offline-Übersetzung der Untertitel installiert" if have else
                      "– Offline-Übersetzung fehlt – Untertitel bleiben in der Originalsprache, außer mit "
                      "DeepL-Schlüssel (meist hilft Python 3.12)"))
    except Exception as e:      # noqa: BLE001
        ff.dbg(f"[Selbsttest] Übersetzung nicht prüfbar: {e}")
    # Player im Kontrollfenster: Tonausgang und Bildanzeige
    try:
        from . import player as PL
        if PL.sd is None:
            lines.append("– Ton im Kontrollfenster fehlt (Paket sounddevice) – DubSync_starten.bat neu starten")
        else:
            dev = PL.sd.query_devices(kind="output")
            lines.append(f"✓ Ton im Kontrollfenster: {dev.get('name', 'Standardausgabe')}")
        if PL.Image is None:
            lines.append("– Bildanzeige im Kontrollfenster ohne Pillow (langsamer) – DubSync_starten.bat neu starten")
    except Exception as e:      # noqa: BLE001 – z. B. keine Soundkarte
        lines.append(f"– Kein Tonausgang für das Kontrollfenster gefunden ({e}) – Bild läuft dann ohne Ton")
    import sys as _sys
    v = _sys.version_info
    pv = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) in ((3, 11), (3, 12), (3, 13)):
        lines.append(f"✓ Python {pv}")
    else:
        lines.append(f"– Python {pv} – empfohlen ist Python 3.12 (dafür gibt es alle Zusatzpakete fertig)")
    return ok, lines
