"""Zeitverzerrung der anzupassenden Spur bei schwankendem Tempo.

Die Tempo-Kurve wird als Zeitkarte gespeichert: Stützstellen x0 (Zeit der anzupassenden Spur, so wie sie
gelesen wird) und xw (entzerrte Zeit). Dazwischen linear; davor und danach mit dem Tempo am Rand weiter.

Zwei Arten der Umrechnung (je Abschnitt):
- "resample": wie schneller/langsamer abspielen – Tempo UND Tonhöhe ändern sich gemeinsam. Richtig, wenn die
  Aufnahme selbst schneller abgespielt wurde (Tonhöhe ging mit). Zeitlich exakt (Sinc-Interpolation).
- "stretch": Tempo ändern, Tonhöhe bleibt (WSOLA). Richtig, wenn die Aufnahme ohne Tonhöhenänderung
  beschleunigt wurde. Zeitlich bis auf wenige Millisekunden genau (je Teilstück), im Mittel exakt.
"""
import subprocess
import threading

import numpy as np

from . import ff

MODES = ("resample", "stretch")
MODE_NAMES = {"resample": "Tempo und Tonhöhe zurückgerechnet", "stretch": "nur Tempo angepasst, Tonhöhe bleibt"}


# ---------------------------------------------------------------------------
# Zeitkarte
# ---------------------------------------------------------------------------
class TimeMap:
    def __init__(self, x0, xw, regions=None):
        x0 = np.asarray(x0, np.float64)
        xw = np.asarray(xw, np.float64)
        o = np.argsort(x0, kind="stable")
        x0, xw = x0[o], xw[o]
        keep = np.concatenate([[True], (np.diff(x0) > 1e-9) & (np.diff(xw) > 1e-9)])
        self.x0, self.xw = x0[keep], xw[keep]
        if len(self.x0) < 2:
            raise ValueError("Zeitkarte braucht mindestens zwei Stützstellen")
        # Bereiche (entzerrte Zeit) mit Art der Umrechnung: [(ab_xw, art)], sortiert
        self.regions = sorted(regions or [(-1e18, "resample")], key=lambda r: r[0])

    def _ext(self, t, xa, xb):
        t = np.asarray(t, np.float64)
        y = np.interp(t, xa, xb)
        s0 = (xb[1] - xb[0]) / (xa[1] - xa[0])
        s1 = (xb[-1] - xb[-2]) / (xa[-1] - xa[-2])
        y = np.where(t < xa[0], xb[0] + (t - xa[0]) * s0, y)
        y = np.where(t > xa[-1], xb[-1] + (t - xa[-1]) * s1, y)
        return y

    def x2w(self, t):
        """Zeit der anzupassenden Spur -> entzerrte Zeit."""
        return self._ext(t, self.x0, self.xw)

    def w2x(self, t):
        """Entzerrte Zeit -> Zeit der anzupassenden Spur."""
        return self._ext(t, self.xw, self.x0)

    def speed_w(self, t):
        """Tempo der Quelle an der entzerrten Stelle t (Sekunden Quelle je Sekunde Ausgabe)."""
        t = np.asarray(t, np.float64)
        return (self.w2x(t + 0.05) - self.w2x(t - 0.05)) / 0.1

    def mode_at(self, tw):
        m = self.regions[0][1]
        for a, md in self.regions:
            if a <= tw:
                m = md
        return m

    def mode_spans(self, w0, w1):
        """[(a, b, art)] im Bereich w0..w1 (entzerrte Zeit), benachbarte gleiche Arten zusammengefasst."""
        cuts = [a for a, _ in self.regions if w0 < a < w1]
        pts = [w0] + cuts + [w1]
        out = []
        for a, b in zip(pts, pts[1:]):
            md = self.mode_at(a + 1e-9)
            if out and out[-1][2] == md:
                out[-1] = (out[-1][0], b, md)
            else:
                out.append((a, b, md))
        return out

    def to_json(self):
        return dict(x0=[round(float(v), 6) for v in self.x0], xw=[round(float(v), 6) for v in self.xw],
                    regions=[[float(a) if a > -1e17 else -1e18, m] for a, m in self.regions])

    @classmethod
    def from_json(cls, d):
        return cls(d["x0"], d["xw"], [(float(a), m) for a, m in d.get("regions", [[-1e18, "resample"]])])


def de_raw(res, x):
    """Zeit der anzupassenden Spur in der Analyse (nach Tempo-Korrektur und ggf. Entzerrung) -> Zeit in der
    Original-Tonspur (Sekunden ab erstem Sample)."""
    r = float(res["ratio"])
    tm = res.get("warp")
    x = np.asarray(x, np.float64)
    if tm is not None:
        x = tm.w2x(x)
    out = x / r
    return float(out) if out.ndim == 0 else out


def de_from_raw(res, t):
    """Umkehrung von de_raw."""
    r = float(res["ratio"])
    x = np.asarray(t, np.float64) * r
    tm = res.get("warp")
    if tm is not None:
        x = tm.x2w(x)
    return float(x) if x.ndim == 0 else x


# ---------------------------------------------------------------------------
# Sinc-Interpolation (zeitlich exakt)
# ---------------------------------------------------------------------------
TAPS = 32
PHASES = 512
_TABLE = {}


def _table(fc=0.85, beta=8.6):
    key = (fc, beta)
    if key not in _TABLE:
        m = np.arange(TAPS) - (TAPS // 2 - 1)
        frac = np.arange(PHASES) / PHASES
        t = m[None, :] - frac[:, None]
        half = TAPS / 2
        z = np.clip(1 - (t / half) ** 2, 0, None)
        win = np.i0(beta * np.sqrt(z)) / np.i0(beta)
        h = fc * np.sinc(fc * t) * win
        h /= h.sum(1, keepdims=True)
        _TABLE[key] = h.astype(np.float32)
    return _TABLE[key]


def resample_at(X, base, pos, fc=0.97):
    """X: Eingang (L, C) ab Sample base; pos: gewünschte (Bruchteil-)Positionen -> (n, C).
    fc: Grenzfrequenz (Anteil der halben Abtastrate) – beim Verdichten kleiner (gegen Aliasing)."""
    W = _table(round(fc, 2))
    i0 = np.floor(pos).astype(np.int64)
    ph = np.rint((pos - i0) * PHASES).astype(np.int64)
    carry = ph >= PHASES
    i0[carry] += 1
    ph[carry] = 0
    idx = i0 - base - (TAPS // 2 - 1)
    L = len(X)
    acc = np.zeros((len(pos), X.shape[1]), np.float32)
    for j in range(TAPS):
        k = idx + j
        ok = (k >= 0) & (k < L)
        if ok.all():
            acc += X[k] * W[ph, j][:, None]
        else:
            kk = np.clip(k, 0, max(0, L - 1))
            acc += np.where(ok[:, None], X[kk], 0.0) * W[ph, j][:, None]
    return acc


def _gen_resample(read, pos_of, n_from, n_to, block):
    """Ausgabe n_from..n_to; pos_of(n) = Eingangsposition (Samples, Bruchteil) für Ausgabe-Sample n."""
    n = n_from
    while n < n_to:
        m = min(block, n_to - n)
        pos = pos_of(np.arange(n, n + m, dtype=np.float64))
        lo = int(np.floor(pos.min())) - TAPS
        hi = int(np.ceil(pos.max())) + TAPS + 1
        X = read(lo, hi - lo)
        sp = float(np.max(np.diff(pos))) if m > 1 else 1.0      # Quell-Samples je Ausgabe-Sample
        yield resample_at(X, lo, pos, fc=min(0.97, 0.97 / max(sp, 1e-6)))
        n += m


# ---------------------------------------------------------------------------
# WSOLA (Tempo ändern, Tonhöhe bleibt)
# ---------------------------------------------------------------------------
def _wsola_params(sr):
    N = 1 << int(round(np.log2(0.046 * sr)))     # ca. 43 ms
    H = N // 2
    D = int(0.003 * sr)                          # Suchbereich ±3 ms (maximaler Zeitfehler je Teilstück)
    q = max(1, int(round(sr / 12000)))           # Suche auf ca. 12 kHz verkleinert
    win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(N) / N)).astype(np.float32)   # periodisches Hann
    return N, H, D, q, win


def _gen_wsola(read, pos_of, n_from, n_to, sr, C):
    """Wie _gen_resample, aber mit WSOLA. Beginnt intern früher (Einschwingen) und gibt ab n_from aus."""
    N, H, D, q, win = _wsola_params(sr)
    start = n_from - N
    acc = np.zeros((N + H, C), np.float32)
    acc_start = start
    prev_s = None
    emitted = n_from
    o = start
    while emitted < n_to:
        p = int(round(float(pos_of(np.array([o + N / 2.0]))[0]) - N / 2.0))
        if prev_s is None:
            s = p
        else:
            nat = prev_s + H
            seg = read(p - D, N + 2 * D)
            tmpl = read(nat, N)
            sm = seg.mean(1)
            tm = tmpl.mean(1)
            if q > 1:
                Ls = len(sm) // q
                sm = sm[:Ls * q].reshape(Ls, q).mean(1)
                tm = tm[:(N // q) * q].reshape(N // q, q).mean(1)
            nt = len(tm)
            if np.abs(tm).max() < 1e-7 or np.abs(sm).max() < 1e-7:
                s = p
            else:
                cc = np.correlate(sm, tm, "valid")
                c2 = np.concatenate([[0.0], np.cumsum(sm.astype(np.float64) ** 2)])
                en = np.sqrt(np.maximum(c2[nt:nt + len(cc)] - c2[:len(cc)], 1e-12))
                rr = cc / (en * (np.linalg.norm(tm) + 1e-12))        # Korrelationskoeffizient
                # Abweichung von der Soll-Position kostet etwas: hält den Zeitfehler klein, wo die
                # Wellenform keine klare Fortsetzung vorgibt (Geräusche, Einsätze)
                dev = (np.arange(len(rr)) * q - D) / max(1, D)
                i = int(np.argmax(rr - 0.25 * dev ** 2))
                s = p - D + i * q
        fr = read(s, N) * win[:, None]
        # Ausgabepuffer: Bereich [acc_start, acc_start + len(acc))
        off = o - acc_start
        if off + N > len(acc):
            # fertige Samples [acc_start, o) ausgeben
            done = o - acc_start
            out = acc[:done]
            a = max(emitted, acc_start)
            b = min(n_to, acc_start + done)
            if b > a:
                yield out[a - acc_start:b - acc_start].copy()
                emitted = b
            acc = np.concatenate([acc[done:], np.zeros((done, C), np.float32)])
            acc_start += done
            off = o - acc_start
        acc[off:off + N] += fr
        prev_s = s
        o += H
        if o - N > n_to + N:
            break
    # Rest
    done = min(len(acc), max(0, n_to - acc_start))
    a = max(emitted, acc_start)
    b = min(n_to, acc_start + done)
    if b > a:
        yield acc[a - acc_start:b - acc_start].copy()


# ---------------------------------------------------------------------------
# Zusammensetzen (mit Überblendung beim Wechsel der Umrechnungsart)
# ---------------------------------------------------------------------------
XF = 0.02      # s Überblendung zwischen den Arten


def _collect(gen, n):
    parts, got = [], 0
    for blk in gen:
        parts.append(blk)
        got += len(blk)
        if got >= n:
            break
    out = np.concatenate(parts) if parts else np.zeros((0, 1), np.float32)
    return out[:n]


def render(read, tmap, sr, C, n_total, write, progress=None, block=None):
    """Entzerrte Spur (n_total Samples) erzeugen. read(start, n) liefert die Quelle (Samples der gelesenen
    Spur), write(arr) nimmt die Ausgabe."""
    block = block or sr * 2
    pos_of = lambda n: tmap.w2x(n / sr) * sr
    spans = tmap.mode_spans(0.0, n_total / sr)
    xf = int(XF * sr)
    done = 0
    tail = None          # Überblend-Stück des vorigen Bereichs (xf Samples nach der Grenze)
    spans = [sp for i, sp in enumerate(spans) if i == len(spans) - 1 or
             int(round(sp[1] * sr)) - int(round(sp[0] * sr)) >= 2 * xf]
    for si, (a, b, md) in enumerate(spans):
        n0 = done
        n1 = int(round(b * sr))
        last = si == len(spans) - 1
        n1 = n_total if last else n1
        e1 = n1 if last else min(n_total, n1 + xf)
        if md == "stretch":
            gen = _gen_wsola(read, pos_of, n0, e1, sr, C)
        else:
            gen = _gen_resample(read, pos_of, n0, e1, block)
        pos = n0
        buf = np.zeros((0, C), np.float32)
        for blk in gen:
            buf = np.concatenate([buf, blk]) if len(buf) else blk
            # Überblendung am Anfang dieses Bereichs
            if tail is not None and len(buf) >= len(tail):
                k = len(tail)
                ramp = (np.arange(k, dtype=np.float32) + 0.5) / k
                buf[:k] = tail * (1 - ramp)[:, None] + buf[:k] * ramp[:, None]
                tail = None
            if tail is not None:
                continue
            limit = n1 - pos if not last else len(buf)
            emit = buf[:max(0, min(len(buf), limit))]
            if len(emit):
                write(emit)
                done += len(emit)
                pos += len(emit)
                buf = buf[len(emit):]
                if progress:
                    progress(done / max(1, n_total))
            if pos >= n1 and not last:
                # Rest (xf Samples nach der Grenze) für die Überblendung aufheben
                rest = _collect(gen, max(0, (e1 - n1) - len(buf)))
                tail = np.concatenate([buf, rest]) if len(rest) else buf
                tail = tail[:e1 - n1]
                break
        if tail is not None and last:
            tail = None
    return done


def warp_array(x, sr, tmap, n_total=None):
    """Mono-Signal (im Speicher) entzerren – für die Analyse."""
    x2 = np.asarray(x, np.float32).reshape(-1, 1)
    L = len(x2)

    def read(start, n):
        out = np.zeros((n, 1), np.float32)
        a, b = max(0, start), min(L, start + n)
        if b > a:
            out[a - start:b - start] = x2[a:b]
        return out
    if n_total is None:
        n_total = int(np.ceil(float(tmap.x2w(L / sr)) * sr))
    parts = []
    render(read, tmap, sr, 1, max(0, n_total), parts.append, block=sr * 30)
    return np.concatenate(parts)[:, 0] if parts else np.zeros(0, np.float32)


# ---------------------------------------------------------------------------
# Datei schreiben (verlustfrei, Fließkomma)
# ---------------------------------------------------------------------------
def render_file(src_cmd, C, sr, layout, tmap, n_total, out_path, progress=None):
    """Quelle (ffmpeg-PCM-Befehl) entzerren und als WavPack (verlustfrei, 32-bit float) speichern."""
    st = ff.PCMStream(src_cmd, C, ring_samples=sr * 20)
    cmd = [ff.FFMPEG, "-v", "error", "-y", "-f", "f32le", "-ar", str(sr), "-ac", str(C)] + \
        (["-channel_layout", layout] if layout else []) + \
        ["-i", "pipe:0", "-c:a", "wavpack", "-compression_level", "0", out_path]
    ff.dbg(f"[Tempo] Entzerrte Spur schreiben: {ff.cmd_str(cmd)}")
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, **ff._POPEN_KW)
    err = []
    threading.Thread(target=lambda: err.extend(l.decode("utf-8", "replace") for l in p.stderr), daemon=True).start()

    def write(arr):
        if ff.CANCEL.is_set():
            raise ff.Cancelled()
        p.stdin.write(np.ascontiguousarray(arr, np.float32).tobytes())
    try:
        n = render(st.read, tmap, sr, C, n_total, write, progress)
    except BaseException:
        try:
            p.kill()
        except Exception:      # noqa: BLE001
            pass
        st.close()
        raise
    st.close()
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError("Entzerrte Spur konnte nicht geschrieben werden:\n" + "".join(err)[-600:])
    return n
