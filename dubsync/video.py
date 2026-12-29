"""Bildabgleich: kleine Bild-Fingerabdrücke und Kameraschnitte.

- Bilder werden auf 16×9 Graustufen-Blöcke verkleinert (Auflösung, Kompression und leichte Farbunterschiede
  spielen dann kaum eine Rolle). Schwarze Balken werden vorher erkannt und abgeschnitten.
- Ecken (Senderlogos) werden ausgeblendet.
- Abgetastet wird über die Zeitstempel mit 25 Bildern/s – dadurch passen 23,976 / 25 / 29,97 fps,
  NTSC-Pulldown (doppelte Bilder) und variable Bildraten zusammen. Halbbilder (interlaced) werden
  beim Verkleinern zusammengemittelt.
"""
import collections
import re
from fractions import Fraction
import subprocess

import numpy as np

from . import ff

VFPS = 25           # Abtastrate der Fingerabdrücke
BW, BH = 16, 9      # Blockraster für die Vergleiche
W, H = BW, BH       # ffmpeg verkleinert direkt auf das Blockraster (Mittelwert je Block, spart Speicher)


def _block_mask():
    m = np.ones((BH, BW), bool)
    for ys in (slice(0, 2), slice(BH - 2, BH)):      # Ecken (Logos, Einblendungen)
        for xs in (slice(0, 4), slice(BW - 4, BW)):
            m[ys, xs] = False
    return m


MASK = _block_mask()


def detect_crop(path, v_rel, duration):
    """Schwarze Balken erkennen (cropdetect an mehreren Stellen, häufigster Wert)."""
    found = []
    pts = [duration * f for f in (0.15, 0.3, 0.45, 0.6, 0.75)] if duration and duration > 60 else [0]
    for t in pts:
        p = ff.run([ff.FFMPEG, "-hide_banner", "-nostdin", "-ss", f"{t:.2f}", "-i", path, "-map", f"0:V:{v_rel}",
                    "-t", "4", "-vf", "cropdetect=limit=24:round=4:reset=0", "-f", "null", "-"], check=False)
        m = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", p.stderr)
        if m:
            found.append(m[-1])
    if not found:
        return None
    c = collections.Counter(found).most_common(1)[0][0]
    w, h, x, y = (int(v) for v in c)
    ff.dbg(f"[Bild] Balken-Erkennung: crop={w}:{h}:{x}:{y} (aus {len(found)} Stellen)")
    return w, h, x, y


def native_fps(info):
    """Bildrate der Datei (für „Bild für Bild“), auf 25…60 begrenzt."""
    try:
        f = Fraction(str(info["video"][0]["fps"])).limit_denominator(1001)
        if f <= 0:
            return Fraction(VFPS)
        return min(Fraction(60), max(Fraction(VFPS), f))
    except Exception:       # noqa: BLE001
        return VFPS


def fingerprints(path, info, progress=None, hw=True, fps=None):
    """Liest das erste Video der Datei. Rückgabe dict(times=Sekunden (Dateizeit ab 0), frames=uint8[N,H,W]).
    fps: Abtastrate (Standard 25/s; „maximale Genauigkeit“: volle Bildrate der Datei)."""
    fps_s = str(fps or VFPS)                 # z. B. "25" oder "30000/1001"
    fps = float(Fraction(fps_s))
    v = info["video"][0]
    dur = v.get("duration") or info["duration"]
    crop = detect_crop(path, v["rel"], dur)
    flt = [f"fps={fps_s}"]
    if crop and crop[0] > 16 and crop[1] > 16:
        flt.append(f"crop={crop[0]}:{crop[1]}:{crop[2]}:{crop[3]}")
    flt += [f"scale={W}:{H}:flags=area", "format=gray"]
    # -skip_loop_filter: Glättungsstufe des Dekoders auslassen (schneller; für die winzigen Fingerabdrücke egal)
    cmd = [ff.FFMPEG, "-v", "error", "-nostdin"] + (["-hwaccel", "auto"] if hw else []) + \
          ["-skip_loop_filter", "all", "-i", path, "-map", f"0:V:{v['rel']}", "-an", "-sn", "-dn", "-vf", ",".join(flt),
           "-f", "rawvideo", "pipe:1"]
    ff.dbg(f"[Bild] {ff.cmd_str(cmd)}")
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **ff._POPEN_KW)
    err = []
    import threading
    threading.Thread(target=lambda: err.extend(l.decode("utf-8", "replace") for l in p.stderr), daemon=True).start()
    fs = W * H
    chunks, n = [], 0
    expect = int((dur or 0) * fps) or None
    while True:
        if ff.CANCEL.is_set():
            p.kill()
            raise ff.Cancelled()
        b = p.stdout.read(fs * 500)
        if not b:
            break
        k = len(b) // fs
        chunks.append(np.frombuffer(b[:k * fs], np.uint8).reshape(k, H, W))
        n += k
        if progress and expect:
            progress(min(1.0, n / expect))
    p.wait()
    if n == 0:
        if hw:   # ohne Hardware-Dekodierung erneut versuchen
            ff.dbg("[Bild] Hardware-Dekodierung lieferte nichts – erneut per Prozessor")
            return fingerprints(path, info, progress, hw=False, fps=fps)
        raise RuntimeError("Video konnte nicht gelesen werden:\n" + "".join(err)[-800:])
    frames = np.concatenate(chunks)
    # Zeit des ersten Bildes relativ zum Dateianfang
    t0 = max(0.0, (v.get("start_time") or info["start_time"]) - info["start_time"])
    times = t0 + np.arange(n) / fps
    ff.dbg(f"[Bild] {n} Bilder ({n / fps:.1f} s, {fps:g}/s) aus {path.split('/')[-1].split(chr(92))[-1]}, "
           f"erstes Bild bei {t0:.3f} s")
    return dict(times=times, frames=frames, crop=crop, fps=fps)


def block_vectors(frames):
    """Je Bild: Mittelwerte der Blöcke (ohne Ecken), mittelwertfrei und normiert -> float32[N, D]."""
    n = len(frames)
    b = frames.reshape(n, BH, H // BH, BW, W // BW).mean((2, 4)).astype(np.float32)
    v = b[:, MASK]
    v = v - v.mean(1, keepdims=True)
    v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-3
    return v


def region_series(frames, vec=None):
    """8 Regionen (4×2, ohne Ecken) + Bildwechsel-Stärke: Zeitreihen für den groben Abgleich."""
    n = len(frames)
    b = frames.reshape(n, BH, H // BH, BW, W // BW).mean((2, 4)).astype(np.float32)
    out = []
    for ry in (slice(0, 5), slice(4, BH)):
        for rx in (slice(0, 4), slice(4, 8), slice(8, 12), slice(12, 16)):
            m = MASK[ry, rx]
            out.append(b[:, ry, rx][:, m].mean(1))
    if vec is None:
        vec = block_vectors(frames)
    diff = np.concatenate([[0.0], 1 - (vec[1:] * vec[:-1]).sum(1)]).astype(np.float32)
    out.append(diff * 100)
    return np.stack(out)          # (9, N)


def shot_cuts(vec, times, fps=VFPS):
    """Kameraschnitte: Zeitpunkte (Dateizeit), an denen sich das Bild sprunghaft ändert."""
    if len(vec) < 3:
        return np.zeros(0)
    d = 1 - (vec[1:] * vec[:-1]).sum(1)
    k = max(5, int(round(fps)))
    pad = np.pad(d, (k, k), mode="edge")
    loc = np.convolve(pad, np.ones(2 * k) / (2 * k), mode="valid")[:len(d)]
    is_cut = (d > 0.25) & (d > 4 * loc + 0.05)
    idx = np.flatnonzero(is_cut)
    # Zeit des Schnitts = Beginn des ersten neuen Bildes
    return times[idx + 1]


class VideoTrack:
    """Fingerabdrücke einer Datei, abgebildet auf die Zeitachse ihrer (ggf. tempo-korrigierten) Tonspur."""

    def __init__(self, fp, audio_start_rel, ratio=1.0, tmap=None):
        self.ratio = float(ratio)
        self.fps = float(fp.get("fps", VFPS))
        # Dateizeit -> Zeit der Tonspur (0 = erstes Ton-Sample), dann Tempo-Korrektur
        self.t = (fp["times"] - audio_start_rel) * self.ratio
        self.vec = block_vectors(fp["frames"])
        self.reg = region_series(fp["frames"], self.vec)
        self.cuts = (shot_cuts(self.vec, fp["times"], self.fps) - audio_start_rel) * self.ratio
        self.step = self.ratio / self.fps
        if tmap is not None:           # schwankendes Tempo: auf die entzerrte Zeitachse
            self.t = tmap.x2w(self.t)
            self.cuts = tmap.x2w(self.cuts)
            self.step = float(np.median(np.diff(self.t))) if len(self.t) > 2 else self.step

    def idx(self, t):
        """Bild-Index zur Zeit t (Tonspur-Zeit), -1 wenn außerhalb."""
        i = np.searchsorted(self.t, np.asarray(t), side="right") - 1
        return np.where((i >= 0) & (np.asarray(t) <= self.t[-1] + self.step), i, -1)

    def coarse(self, n_frames, fps=100, frame_t0=0.0):
        """Regionen-Zeitreihen auf das Raster der Ton-Merkmale (100/s) gebracht: (9, n_frames)."""
        tt = np.arange(n_frames) / fps + frame_t0
        i = self.idx(tt)
        out = np.zeros((self.reg.shape[0], n_frames), np.float32)
        ok = i >= 0
        out[:, ok] = self.reg[:, i[ok]]
        return out

    def sim(self, other, t_self, t_other):
        """Bild-Ähnlichkeit (Kosinus) zwischen self bei t_self und other bei t_other (Arrays)."""
        a, b = self.idx(t_self), other.idx(t_other)
        s = np.full(len(np.atleast_1d(t_self)), np.nan, np.float32)
        ok = (a >= 0) & (b >= 0)
        s[ok] = (self.vec[a[ok]] * other.vec[b[ok]]).sum(1)
        return s


def locate_cut(vE, vG, T, dA, dB, L, srcA="de", srcB="de", win=2.5, thr=0.55):
    """Schnittstelle per Bild suchen.

    Vor T zeigt die Referenz dasselbe wie die anzupassende Datei bei t+dA, ab T+L dasselbe wie bei t+dB
    (L>0: dazwischen fehlt das Stück). Rückgabe (T_neu, Deutlichkeit 0..1, auf_Kameraschnitt) oder None.
    """
    step = 1.0 / getattr(vE, "fps", VFPS)
    ts = np.arange(T - win, T + win, step)
    Lp = max(L, 0.0)

    def side(src, d, tt):
        if src != "de":
            return np.full(len(tt), np.nan, np.float32)
        return vE.sim(vG, tt, tt + d)
    vA = side(srcA, dA, ts)
    vB = side(srcB, dB, ts + Lp)
    okA, okB = np.isfinite(vA), np.isfinite(vB)
    if okA.mean() < 0.6 and okB.mean() < 0.6:
        return None
    gA = np.where(okA, vA - thr, 0.0)
    gB = np.where(okB, vB - thr, 0.0)
    # Punktzahl für Schnitt vor Bild i: Summe gA[:i] + Summe gB[i:]
    score = np.concatenate([[0.0], np.cumsum(gA)]) + np.concatenate([np.cumsum(gB[::-1])[::-1], [0.0]])
    i = int(np.argmax(score))
    if i < 3 or i > len(ts) - 3:
        return None
    # Deutlichkeit: Vorsprung je Bild gegenüber der Ton-Position (bzw. gegenüber dem Rand des Fensters)
    ia = int(np.clip(round((T - ts[0]) / step + 0.5), 0, len(ts)))
    if abs(i - ia) >= 2:
        clarity = (score[i] - score[ia]) / abs(i - ia)
    else:
        clarity = (score[i] - max(score[0], score[-1])) / (len(ts) / 2)
    clarity = float(np.clip(clarity, 0, 1))
    Tn = float(ts[i] - step / 2)
    snapped = False
    # Szenen werden fast immer an Kameraschnitten entfernt/eingefügt: passende Schnitt-Paare bevorzugen
    # (Referenz-Schnitt bei T, ggf. bei T+L, und Schnitt in der anzupassenden Datei an der Nahtstelle).
    tol = 1.6 * step
    near = lambda arr, x: len(arr) > 0 and float(np.min(np.abs(arr - x))) <= tol
    best = None
    for c in vE.cuts[(vE.cuts > ts[0] + 3 * step) & (vE.cuts < ts[-1] - 3 * step)]:
        cnt = 1
        if L > 0.04:
            cnt += near(vE.cuts, c + L)
            cnt += near(vG.cuts, c + dA) or near(vG.cuts, c + L + dB)
        else:
            cnt += near(vG.cuts, c + dA)
            cnt += near(vG.cuts, c + dB) if abs(dB - dA) > 0.04 else 0
        ic = int(np.clip(round((c - ts[0]) / step + 0.5), 0, len(ts)))
        if score[ic] < score[i] - 1.0:      # Bild spricht klar dagegen
            continue
        key = (cnt, -abs(c - Tn))
        if best is None or key > best[0]:
            best = (key, float(c), cnt)
    if best is not None and (best[2] >= 2 or abs(best[1] - Tn) <= tol):
        if best[2] >= 2:
            clarity = max(clarity, 0.5 if best[2] >= 3 else 0.3)
        Tn, snapped = best[1], True
    return Tn, clarity, snapped


def verify_segment(vE, vG, a, b, d, every=2.0):
    """Mittlere Bild-Ähnlichkeit eines Abschnitts (Referenz a..b gegen anzupassende Datei bei t+d)."""
    if b - a < 1.0:
        return None
    ts = np.arange(a + 0.3, b - 0.3, min(every, max(0.2, (b - a) / 10)))
    s = vE.sim(vG, ts, ts + d)
    s = s[np.isfinite(s)]
    if len(s) < 3:
        return None
    return float(np.median(s))
