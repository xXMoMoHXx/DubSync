"""Schwankendes Tempo der anzupassenden Spur erkennen und als Tempo-Kurve (Zeitkarte) beschreiben.

Ablauf:
 1. Verfolgen: kurze Fenster der Referenz werden in der anzupassenden Spur gesucht – je Fenster mit
    eigenem Tempo (Dehnung) und eigener Lage (Merkmale 100/s, bei vorhandenem Bild mit Bildvergleich).
 2. Ketten: zusammenhängende Treffer; Schnitte und Werbung trennen Ketten. Nur eine Kette mit steigender
    Lage in beiden Spuren wird verwendet.
 3. Glätten: lokale quadratische Ausgleichsrechnung -> Stützstellen alle 0,25 s.
 4. Tonhöhe: ging die Tonhöhe mit dem Tempo mit (schneller abgespielt) oder blieb sie gleich (Zeitdehnung)?
    Gemessen an Musik und Geräuschen (in beiden Fassungen gleich) über ein Spektrum mit 96 Stufen je Oktave.
 5. Nachmessen: entzerrte Spur gegen die Referenz per GCC-PHAT (8 kHz, Bruchteile einer Millisekunde);
    Abweichungen fließen in die Stützstellen zurück, bis sie unter etwa 1 ms liegen.
"""
import numpy as np

from . import analysis as A
from . import ff
from . import warp as WP

FPS = A.FPS
T0 = A.FRAME_T0

PARAMS = {
    False: dict(W=800, STEP=300, grid=0.024, gstep=0.003, fgrid=0.003, fstep=0.0005, R=200, sigma=6.0,
                rstep=1.0, rsig=3.0, iters=6, pstep=5.0, stop=0.4),
    True: dict(W=600, STEP=100, grid=0.024, gstep=0.002, fgrid=0.002, fstep=0.00025, R=150, sigma=4.0,
               rstep=0.5, rsig=2.5, iters=8, pstep=2.0, stop=0.2),
}
S_MIN, S_MAX = 0.84, 1.18        # mögliches Tempo (Dauer anzupassen / Dauer Referenz)
THR_TRACK = 0.40
THR_ACQ = 0.45
GRID = 0.25                      # s Abstand der Stützstellen


# ---------------------------------------------------------------------------
# Hilfen
# ---------------------------------------------------------------------------
def _ncc_curve(Ec, G, lo, hi):
    """Wie analysis.ncc_search, liefert aber die ganze Kurve: (lo, ncc[])."""
    B, W = Ec.shape
    lo = max(0, lo)
    hi = min(G.shape[1] - W, hi)
    if hi < lo:
        return lo, None
    seg = G[:, lo:hi + W].astype(np.float64)
    L = hi - lo + 1
    n = A._np2(seg.shape[1] + W)
    num = np.fft.irfft(np.fft.rfft(seg, n, axis=1) * np.conj(np.fft.rfft(Ec, n, axis=1)), n, axis=1).sum(0)[:L]
    c1 = np.cumsum(np.pad(seg, ((0, 0), (1, 0))), axis=1)
    c2 = np.cumsum(np.pad(seg * seg, ((0, 0), (1, 0))), axis=1)
    s1 = c1[:, W:W + L] - c1[:, :L]
    s2 = c2[:, W:W + L] - c2[:, :L]
    den = (s2 - s1 * s1 / W).sum(0)
    nE = np.sqrt((Ec ** 2).sum())
    return lo, num / (nE * np.sqrt(np.maximum(den, 1e-6)) + 1e-9)


def _peak(curve):
    k = int(np.argmax(curve))
    fr = 0.0
    if 0 < k < len(curve) - 1:
        a, b, c = curve[k - 1], curve[k], curve[k + 1]
        den = a - 2 * b + c
        if den < 0:
            fr = float(np.clip(0.5 * (a - c) / den, -0.5, 0.5))
    return k, fr, float(curve[k])


class _Win:
    def __init__(self, CE, e, W):
        Ec = CE[:, e:e + W].astype(np.float64)
        self.ok = Ec.shape[1] == W
        Ec = Ec - Ec.mean(1, keepdims=True)
        self.ok = self.ok and (Ec ** 2).mean() >= 0.05
        self.Ec = Ec
        self.cache = {}

    def scaled(self, s):
        key = round(s, 6)
        if key not in self.cache:
            Es = A._resample_feat(self.Ec, s).astype(np.float64)
            self.cache[key] = Es - Es.mean(1, keepdims=True)
        return self.cache[key]


def _search(win, CG, scales, lo, hi):
    """Beste (Lage g mit Bruchteil, Tempo s, Güte) über alle Tempi."""
    best = None
    for s in scales:
        Es = win.scaled(s)
        lo_, cv = _ncc_curve(Es, CG, int(lo), int(hi))
        if cv is None or not len(cv):
            continue
        k, fr, v = _peak(cv)
        if best is None or v > best[2]:
            best = (lo_ + k + fr, float(s), v, lo_, cv)
    return best


def _second(cv, k, excl):
    m = cv.copy()
    m[max(0, k - excl):k + excl + 1] = -1
    return float(m.max()) if len(m) else -1.0


# ---------------------------------------------------------------------------
# 1. Verfolgen
# ---------------------------------------------------------------------------
def track(CE, CG, maxshift, max_mode, progress=None, s_hint=1.0):
    P = PARAMS[bool(max_mode)]
    W, STEP = P["W"], P["STEP"]
    nE = CE.shape[1]
    starts = list(range(0, max(1, nE - W), STEP))
    pts = []
    last = None                  # (e, g, s)
    lost = 0
    n_acq = 0
    coarse = np.arange(S_MIN, S_MAX + 1e-9, 0.01)
    for wi, e in enumerate(starts):
        if ff.CANCEL.is_set():
            raise ff.Cancelled()
        if progress and wi % 20 == 0:
            progress(wi / len(starts))
        win = _Win(CE, e, W)
        if not win.ok:
            continue
        found = None
        if last is not None:
            e0, g0, s0 = last
            pred = g0 + (e - e0) * s0
            R = min(3000, P["R"] + int(0.03 * (e - e0)))
            sc = np.arange(s0 - P["grid"], s0 + P["grid"] + 1e-9, P["gstep"])
            sc = sc[(sc >= S_MIN) & (sc <= S_MAX)]
            b = _search(win, CG, sc, pred - R, pred + R)
            if b and b[2] >= THR_TRACK:
                found = b
            elif lost >= 1:
                # nach einer Lücke (Schnitt, Werbung): weiter um die erwartete Lage suchen (±60 s)
                b = _search(win, CG, [s0 - 0.01, s0, s0 + 0.01], pred - 6000, pred + 6000)
                if b and b[2] >= THR_ACQ:
                    k = int(round(b[0] - b[3]))
                    if b[2] - _second(b[4], k, 100) >= 0.06:
                        found = b
        if found is None and (last is None or lost % 15 == 14) and n_acq < 400:
            n_acq += 1
            b = _search(win, CG, coarse, e * s_hint - maxshift, e * s_hint + maxshift)
            if b and b[2] >= THR_ACQ:
                k = int(round(b[0] - b[3]))
                if b[2] - _second(b[4], k, 100) >= 0.06:
                    found = b
        if found is None:
            lost += 1
            continue
        # Tempo verfeinern
        g, s, v = found[0], found[1], found[2]
        sc = np.arange(s - P["fgrid"], s + P["fgrid"] + 1e-9, P["fstep"])
        b = _search(win, CG, sc, g - 20, g + 20)
        if b and b[2] >= v:
            g, s, v = b[0], b[1], b[2]
        lost = 0
        last = (e, g, s)
        tE = (e + W / 2) / FPS + T0
        tG = (g + W * s / 2) / FPS + T0
        pts.append((tE, tG, s, v))
    if progress:
        progress(1.0)
    return pts


# ---------------------------------------------------------------------------
# 2. Ketten
# ---------------------------------------------------------------------------
def chains(pts, max_mode):
    pts = sorted(pts)
    out = []
    for p in pts:
        if out:
            q = out[-1][-1]
            dt = p[0] - q[0]
            pred = q[1] + dt * (p[2] + q[2]) / 2
            if dt > 0 and abs(p[1] - pred) <= 0.25 + 0.01 * dt and p[1] > q[1]:
                out[-1].append(p)
                continue
        out.append([p])
    out = [c for c in out if len(c) >= 3 or (len(c) >= 1 and np.mean([x[3] for x in c]) >= 0.65)]
    # Ausreißer in der Kette (Abstand zur Ausgleichsgeraden der Nachbarn)
    clean = []
    for c in out:
        if len(c) >= 5:
            t = np.array([x[0] for x in c])
            g = np.array([x[1] for x in c])
            keep = np.ones(len(c), bool)
            for i in range(len(c)):
                j = np.abs(t - t[i]) <= 15
                j[i] = False
                if j.sum() >= 4:
                    pf = np.polyfit(t[j] - t[i], g[j], 2)
                    if abs(pf[-1] - g[i]) > 0.12:
                        keep[i] = False
            c = [x for x, k in zip(c, keep) if k]
        if c:
            clean.append(c)
    out = clean
    # monotone Auswahl (größtes Gewicht), wie bei den Bereichen der Grobsuche
    n = len(out)
    if not n:
        return []
    w = [sum(x[3] for x in c) for c in out]
    best = list(w)
    prev = [-1] * n
    for j in range(n):
        for i in range(j):
            ok = out[i][-1][0] <= out[j][0][0] + 1.0 and out[i][-1][1] <= out[j][0][1] + 1.0
            if ok and best[i] + w[j] > best[j]:
                best[j] = best[i] + w[j]
                prev[j] = i
    j = int(np.argmax(best))
    sel = []
    while j >= 0:
        sel.append(out[j])
        j = prev[j]
    sel.reverse()
    return sel


# ---------------------------------------------------------------------------
# 3. Glätten
# ---------------------------------------------------------------------------
def _loess(t, y, w, grid, sigma, deg=2):
    out = np.full(len(grid), np.nan)
    for i, x in enumerate(grid):
        m = np.abs(t - x) <= 3 * sigma
        if m.sum() < 2:
            continue
        dt = t[m] - x
        ww = w[m] * np.exp(-0.5 * (dt / sigma) ** 2)
        d = min(deg, int(m.sum()) - 1)
        X = np.vander(dt, d + 1, increasing=True)
        A_ = X.T @ (X * ww[:, None])
        b = X.T @ (ww * y[m])
        try:
            out[i] = np.linalg.solve(A_ + np.eye(d + 1) * 1e-12, b)[0]
        except np.linalg.LinAlgError:
            out[i] = np.average(y[m], weights=ww)
    return out


def _side_fit(t, y, w, x, half, min_pts=3):
    """Gerade nur links bzw. nur rechts von x (je 2·half s); die mit dem kleineren Rest. Wert bei x oder None."""
    best = None
    for lo_, hi_ in ((x - 2 * half, x + 1e-9), (x - 1e-9, x + 2 * half)):
        a, b = np.searchsorted(t, lo_), np.searchsorted(t, hi_, side="right")
        ww = w[a:b]
        if (ww > 0).sum() < min_pts:
            continue
        dt = t[a:b] - x
        X = np.vstack([np.ones_like(dt), dt]).T
        A_ = X.T @ (X * ww[:, None])
        try:
            coef = np.linalg.solve(A_ + np.eye(2) * 1e-12, X.T @ (ww * y[a:b]))
        except np.linalg.LinAlgError:
            continue
        n_ = float((ww > 0).sum())
        rms = float(np.sqrt(np.average((y[a:b] - X @ coef) ** 2, weights=ww) * n_ / max(1.0, n_ - 2)))
        if best is None or rms < best[0]:
            best = (rms, coef[0])
    return None if best is None else best[1]


def _smooth_kinks(t, y, w, grid, sigma, deg=2, floor=0.0, direct=False):
    """Glätten (lokale Ausgleichskurve, Gauß-gewichtet) – außer an Knicken: Wo einzelne Punkte deutlich neben
    der geglätteten Kurve liegen (plötzlicher Tempowechsel), wird in der Umgebung je Stelle eine Gerade nur
    links oder nur rechts davon genommen. So bleiben sanfte Bögen ruhig und Knicke scharf.
    floor: kleinste Abweichung (Einheit von y), ab der ein Punkt als Knick-Hinweis gilt."""
    o = np.argsort(t)
    t, y, w = t[o], y[o], w[o]
    base = _loess(t, y, w, grid, sigma, deg)
    ok = np.isfinite(base)
    if ok.sum() < 2:
        return base
    fit_t = np.interp(t, grid[ok], base[ok])
    r = y - fit_t
    use = w > 0
    if use.sum() < 5:
        return base
    mad = 1.4826 * float(np.median(np.abs(r[use] - np.median(r[use])))) + 1e-9
    bad = use & (np.abs(r) > max(4 * mad, floor))
    if not bad.any():
        return base
    zone = np.zeros(len(grid), bool)
    for tb in t[bad]:
        zone |= np.abs(grid - tb) <= 2 * sigma
    out = base.copy()
    if direct:     # genaue Einzelmessungen (Nachmessen): im Knick-Bereich direkt durch die Messpunkte
        tu, yu = t[use], y[use]
        out[zone] = np.interp(grid[zone], tu, yu)
        return out
    for i in np.flatnonzero(zone):
        v = _side_fit(t, y, w, grid[i], sigma)
        if v is not None:
            out[i] = v
    return out


def smooth_chain(c, sigma, lo=None, hi=None, ext=4.0):
    """Kette -> Stützstellen (tE, tG) alle GRID s; bis ext s über den ersten/letzten Treffer hinaus
    (linear fortgesetzt, begrenzt auf lo..hi), damit auch die Ränder nachgemessen werden können."""
    t = np.array([x[0] for x in c])
    g = np.array([x[1] for x in c])
    w = np.array([max(0.05, x[3]) for x in c])
    if len(c) == 1:
        return np.array([t[0]]), np.array([g[0]])
    a = t[0] - ext if lo is None else max(lo, t[0] - ext)
    b = t[-1] + ext if hi is None else min(hi, t[-1] + ext)
    grid = np.arange(a, b + 1e-9, GRID)
    if len(grid) < 2:
        grid = np.array([t[0], t[-1]])

    def fit_all(ww):
        return _smooth_kinks(t, g, ww, grid, sigma, 2, floor=0.015)
    # robust: zweimal, Punkte mit großem Rest abwerten
    y = fit_all(w)
    fit = np.interp(t, grid, np.where(np.isfinite(y), y, np.interp(grid, t, g)))
    r = np.abs(g - fit)
    mad = float(np.median(r)) + 1e-4
    w2 = w * (r < 4 * mad + 0.02)
    if w2.sum() > 0 and (w2 > 0).sum() >= 2:
        y = fit_all(w2)
    ok = np.isfinite(y)
    grid, y = grid[ok], y[ok]
    # streng steigend halten
    keep = np.concatenate([[True], np.diff(y) > 1e-6])
    return grid[keep], y[keep]


# ---------------------------------------------------------------------------
# Karte aus Ketten
# ---------------------------------------------------------------------------
def build_map(pairs, modes=None):
    """pairs: [(tE[], tG[])] je Kette (zeitlich geordnet). Entzerrte Zeit innerhalb einer Kette = tE + Versatz;
    zwischen Ketten läuft sie mit dem Randtempo weiter (keine Sprünge im Ton). Rückgabe (TimeMap, offs)."""
    x0, xw, offs, regions = [], [], [], []
    prev = None          # (tG_end, W_end, slope_end)
    for ci, (tE, tG) in enumerate(pairs):
        if prev is not None:
            ok = tG > prev[0] + 0.05
            tE, tG = tE[ok], tG[ok]
        if len(tE) == 0:
            offs.append(None)
            continue
        sl0 = (tE[1] - tE[0]) / (tG[1] - tG[0]) if len(tE) > 1 else 1.0
        if prev is None:
            off = tG[0] - tE[0]
        else:
            v = 0.5 * (prev[2] + sl0)
            W0 = prev[1] + (tG[0] - prev[0]) * v
            off = W0 - tE[0]
            regions.append(((prev[1] + W0) / 2, ci))
        W = tE + off
        x0 += list(tG)
        xw += list(W)
        offs.append(off)
        sl1 = (tE[-1] - tE[-2]) / (tG[-1] - tG[-2]) if len(tE) > 1 else sl0
        prev = (tG[-1], W[-1], sl1)
        if not regions:
            regions.append((-1e18, ci))
    if len(x0) == 1:
        x0, xw = [x0[0], x0[0] + 1.0], [xw[0], xw[0] + 1.0]
    md = modes or {}
    reg = [(a, md.get(ci, "resample")) for a, ci in regions] or [(-1e18, "resample")]
    return WP.TimeMap(x0, xw, reg), offs


# ---------------------------------------------------------------------------
# 4. Tonhöhe
# ---------------------------------------------------------------------------
NB = 96          # Stufen je Oktave
F_LO, F_HI = 150.0, 3800.0
NSH = 30


def _logspec(x, sr, t, nfft=4096):
    i0 = int(round(t * sr)) - nfft // 2
    if i0 < 0 or i0 + nfft > len(x):
        return None
    seg = x[i0:i0 + nfft].astype(np.float64)
    if np.sqrt(np.mean(seg ** 2)) < 1e-4:
        return None
    mag = np.abs(np.fft.rfft(seg * np.hanning(nfft)))
    f = np.fft.rfftfreq(nfft, 1 / sr)
    nb = int(np.log2(F_HI / F_LO) * NB)
    fl = F_LO * 2 ** (np.arange(nb) / NB)
    L = np.log(np.interp(fl, f, mag) + 1e-7)
    k = 25
    c = np.cumsum(np.pad(L, (k // 2 + 1, k // 2), mode="edge"))
    L = L - (c[k:] - c[:-k]) / k
    sd = L.std()
    return (L - L.mean()) / (sd + 1e-9) if sd > 1e-6 else None


def _shift_corr(LE, LG):
    n = len(LE)
    out = np.zeros(2 * NSH + 1)
    for j, sh in enumerate(range(-NSH, NSH + 1)):
        if sh >= 0:
            a, b = LE[:n - sh], LG[sh:]
        else:
            a, b = LE[-sh:], LG[:n + sh]
        out[j] = float(np.dot(a, b) / len(a))
    return out


def detect_pitch(xe, xg, sr, pairs, max_mode):
    """Je Kette: 'resample' (Tonhöhe ging mit), 'stretch' (Tonhöhe blieb) oder None (nicht entscheidbar).
    Rückgabe (modes{ci: art}, gesamt, Text)."""
    step = PARAMS[bool(max_mode)]["pstep"]
    per = {}
    allf, allk = [], []
    shifts = []
    votes = {}          # je Kette: [mitgehend, gleich] – wo liegt der höchste Gipfel?
    for ci, (tE, tG) in enumerate(pairs):
        if len(tE) < 3:
            continue
        ts = np.arange(tE[0] + 1, tE[-1] - 1, step)
        if len(ts) > 400:
            ts = ts[np.linspace(0, len(ts) - 1, 400).astype(int)]
        fv, kv = [], []
        for t in ts:
            g = float(np.interp(t, tE, tG))
            k = float((np.interp(t + 1, tE, tG) - np.interp(t - 1, tE, tG)) / 2)   # Sekunden DE je s Referenz
            if k <= 0:
                continue
            k = 1.0 / k                                                               # >1: DE schneller
            sh_f = NB * np.log2(k)
            if abs(sh_f) < 2.0 or abs(sh_f) > NSH - 1:
                continue
            LE, LG = _logspec(xe, sr, t), _logspec(xg, sr, g)
            if LE is None or LG is None:
                continue
            cc = _shift_corr(LE, LG)
            j = sh_f + NSH
            j0 = int(np.floor(j))
            f_val = cc[j0] * (1 - (j - j0)) + cc[min(j0 + 1, len(cc) - 1)] * (j - j0)
            fv.append(f_val)
            kv.append(cc[NSH])
            best_sh = float(np.argmax(cc) - NSH)
            shifts.append((best_sh, sh_f))
            if abs(sh_f) >= 3 and cc.max() > 0.2:
                v = votes.setdefault(ci, [0, 0])
                if abs(best_sh - sh_f) <= 2.5:
                    v[0] += 1
                elif abs(best_sh) <= 2.0:
                    v[1] += 1
        if len(fv) >= 5:
            per[ci] = (np.array(fv), np.array(kv))
            allf += fv
            allk += kv

    def decide(f, k):
        if len(f) < 5:
            return None
        dlt = f - k
        m = float(dlt.mean())
        se = float(dlt.std() / np.sqrt(len(dlt))) + 1e-6
        if m > 0.02 and m / se > 3:
            return "resample"
        if m < -0.02 and m / se < -3:
            return "stretch"
        return None
    def by_votes(v):
        n = v[0] + v[1]
        if n >= 4 and v[0] >= 0.7 * n:
            return "resample"
        if n >= 4 and v[1] >= 0.7 * n:
            return "stretch"
        return None
    tot = [sum(v[0] for v in votes.values()), sum(v[1] for v in votes.values())]
    glob = by_votes(tot) or decide(np.array(allf), np.array(allk))
    modes = {}
    for ci in set(per) | set(votes):
        m_ = by_votes(votes.get(ci, [0, 0]))
        if m_ is None and ci in per:
            m_ = decide(*per[ci])
        modes[ci] = m_
    txt = f"{len(allf)} Messstellen, Gipfel bei mitgehender/gleicher Tonhöhe {tot[0]}/{tot[1]}"
    if shifts:
        sb = np.array(shifts)
        txt += f", Tonhöhenversatz im Mittel {np.median(sb[:, 0]):+.1f} Stufen (bei mitgehender Tonhöhe erwartet " \
               f"{np.median(sb[:, 1]):+.1f})"
    return modes, glob, txt


# ---------------------------------------------------------------------------
# 5. Nachmessen (GCC-PHAT auf 8 kHz)
# ---------------------------------------------------------------------------
def _onsets(x, sr):
    """Hüllkurve der Höhen (> 1 kHz), 1 ms geglättet – zeigt kurze Geräusche, nicht lang klingende Töne."""
    n = len(x)
    X = np.fft.rfft(x.astype(np.float64))
    f = np.fft.rfftfreq(n, 1 / sr)
    X[f < 1000] = 0
    h = np.abs(np.fft.irfft(X, n))
    k = max(1, int(0.001 * sr))
    c = np.cumsum(np.concatenate([[0.0], h]))
    h = (c[k:] - c[:-k]) / k
    h = np.concatenate([h, np.full(n - len(h), h[-1] if len(h) else 0.0)])
    return h - h.mean()


def measure(e, g, sr):
    """Lage von e in g (g = e-Länge + 2·Suchrand), robust gegen lang klingende Töne:
    1. grob über die Hüllkurve der kurzen Geräusche (eindeutig, ca. ±0,5 ms),
    2. fein mit GCC-PHAT – der Gipfel nahe der groben Lage (Bruchteile eines Samples).
    Ohne eindeutige Geräusche: GCC-PHAT nur, wenn deren Gipfel selbst eindeutig ist. Rückgabe (Lage, Güte)."""
    n = A._np2(len(e) + len(g))
    X = np.fft.rfft(g.astype(np.float64), n) * np.conj(np.fft.rfft(e.astype(np.float64), n))
    X /= np.abs(X) + 1e-12
    L = len(g) - len(e) + 1
    cc = np.fft.irfft(X, n)[:L]
    he, hg = _onsets(e, sr), _onsets(g, sr)
    oc = np.correlate(hg, he, "valid")[:L]
    c2 = np.concatenate([[0.0], np.cumsum(hg ** 2)])
    den = np.sqrt(np.maximum(c2[len(he):len(he) + len(oc)] - c2[:len(oc)], 1e-18)) * (np.linalg.norm(he) + 1e-12)
    oc = oc / den
    win = max(2, int(0.0015 * sr))
    ko = int(np.argmax(oc))
    m = oc.copy()
    m[max(0, ko - win):ko + win + 1] = -np.inf
    o_ok = oc[ko] >= 0.3 and (not np.isfinite(m).any() or m.max() < 0.85 * oc[ko])
    if o_ok:
        lo, hi = max(0, ko - win), min(L, ko + win + 1)
        k = lo + int(np.argmax(cc[lo:hi]))
        if cc[k] < 0.5 * cc.max():
            return None
    else:
        k = int(np.argmax(cc))
        ex = max(2, int(0.0004 * sr))
        m = cc.copy()
        m[max(0, k - ex):k + ex + 1] = -np.inf
        if np.isfinite(m).any() and m.max() > 0.75 * cc[k]:
            return None
    frac = 0.0
    if 0 < k < L - 1:
        a, b, c = cc[k - 1], cc[k], cc[k + 1]
        dd = a - 2 * b + c
        if dd < 0:
            frac = float(np.clip(0.5 * (a - c) / dd, -0.5, 0.5))
    return k + frac, float(cc[k] / (np.std(cc) + 1e-12))


def gcc_unique(e, g, sr, excl=0.0004):
    """Wie analysis.gcc_lag, aber nur eindeutige Treffer: Bei lang klingenden Tönen hat die Kreuzkorrelation
    mehrere fast gleich hohe Gipfel (eine Schwingung früher/später) – dann None.
    Rückgabe (Lage mit Bruchteil, Güte) oder None."""
    n = A._np2(len(e) + len(g))
    X = np.fft.rfft(g.astype(np.float64), n) * np.conj(np.fft.rfft(e.astype(np.float64), n))
    X /= np.abs(X) + 1e-12
    cc = np.fft.irfft(X, n)[:len(g) - len(e) + 1]
    k = int(np.argmax(cc))
    ex = max(2, int(excl * sr))
    m = cc.copy()
    m[max(0, k - ex):k + ex + 1] = -np.inf
    sec = float(m.max()) if np.isfinite(m).any() else -np.inf
    if sec > 0.75 * cc[k]:
        return None
    frac = 0.0
    if 0 < k < len(cc) - 1:
        a, b, c = cc[k - 1], cc[k], cc[k + 1]
        den = a - 2 * b + c
        if den != 0:
            frac = 0.5 * (a - c) / den
    return k + frac, float(cc[k] / (np.std(cc) + 1e-12))

def residuals(xe, xgw, sr, pairs, offs, step, M=0.03, win=2.0):
    """Je Kette: Messpunkte (tE, Rest in s, Güte). Rest > 0: Inhalt liegt in der entzerrten Spur später."""
    out = []
    m = int(M * sr)
    for ci, (tE, tG) in enumerate(pairs):
        rows = []
        if offs[ci] is None or len(tE) < 2:
            out.append(rows)
            continue
        ts = list(np.arange(tE[0] + win / 2 + 0.2, tE[-1] - win / 2 - 0.2, step))
        # an den Enden der Kette (vor Schnitten/Werbung) zusätzlich mit kurzem Fenster messen
        ts += [x for x in (tE[0] + 0.6, tE[0] + 1.1, tE[-1] - 1.1, tE[-1] - 0.6) if tE[0] + 0.5 <= x <= tE[-1] - 0.5]
        for t in sorted(ts):
            w_ = win if tE[0] + win / 2 + 0.2 <= t <= tE[-1] - win / 2 - 0.2 else 1.0
            nn = int(w_ * sr)
            i0 = int(round((t - w_ / 2) * sr))
            j0 = int(round((t + offs[ci] - w_ / 2) * sr)) - m
            if i0 < 0 or j0 < 0 or i0 + nn > len(xe) or j0 + nn + 2 * m > len(xgw):
                continue
            e = xe[i0:i0 + nn]
            if np.abs(e).max() < 1e-4:
                continue
            g = xgw[j0:j0 + nn + 2 * m]
            got = measure(e, g, sr)
            if got is None:
                continue
            lag, q = got
            if lag < 2 or lag > 2 * m - 2:
                continue
            rows.append((float(t), (lag - m) / sr, float(q)))
        out.append(rows)
    return out


def refine(xe, xg, sr, pairs, modes, max_mode, log, progress=None, iters=None):
    """Stützstellen nachbessern, bis die entzerrte Spur auf etwa 1 ms passt. Rückgabe (pairs, TimeMap, offs,
    Messpunkte, Statistik). Erste Runden glätten breit (sanfte Schwankung), spätere Runden messen mit kürzeren
    Fenstern und glätten kantenerhaltend (plötzliche Tempowechsel)."""
    P = dict(PARAMS[bool(max_mode)])
    if iters is not None:
        P["iters"] = iters
    hist = []
    best = None
    for it in range(P["iters"] + 1):
        if ff.CANCEL.is_set():
            raise ff.Cancelled()
        tmap, offs = build_map(pairs, modes)
        xgw = WP.warp_array(xg, sr, tmap)
        Mx = 0.08 if it == 0 else 0.03
        res = residuals(xe, xgw, sr, pairs, offs, P["rstep"], M=Mx)
        # Treffer am Rand des Suchbereichs sind unsicher
        res = [[r for r in rows if abs(r[1]) < 0.85 * Mx] for rows in res]
        good = []
        for rows in res:       # Abweichung vom Versatz der Kette (ein fester Versatz je Kette ist kein Fehler)
            g_ = [r for r in rows if r[2] > 7]
            if g_:
                med_ = float(np.median([r[1] for r in g_]))
                good += [(r[0], r[1] - med_, r[2]) for r in g_]
        if not good:
            hist.append(None)
            best = (pairs, tmap, offs, res, None)
            break
        ab = np.abs(np.array([r[1] for r in good])) * 1000
        st = dict(n=len(good), med=float(np.median(ab)), p95=float(np.percentile(ab, 95)), max=float(ab.max()))
        hist.append(st)
        ff.dbg(f"[Tempo] Nachmessen Runde {it + 1}: {st['n']} Messpunkte, Abweichung Median {st['med']:.3f} ms, "
               f"95 % {st['p95']:.3f} ms, max {st['max']:.2f} ms")
        if progress:
            progress(min(1.0, (it + 1) / (P["iters"] + 1)))
        if best is None or st["p95"] < best[4]["p95"]:
            best = (pairs, tmap, offs, res, st)
        prev_best = min((h["p95"] for h in hist[:-1] if h), default=None)
        if it == P["iters"] or st["p95"] < P["stop"] or (
                len(hist) > 2 and prev_best is not None and st["p95"] > 0.97 * prev_best and
                hist[-2] and hist[-2]["p95"] > 0.97 * min((h["p95"] for h in hist[:-2] if h), default=1e9)):
            break
        # Korrektur: geglätteter Rest je Kette in die Stützstellen
        new = []
        for ci, (tE, tG) in enumerate(pairs):
            rows = [r for r in res[ci] if r[2] > 7] if ci < len(res) else []
            if offs[ci] is None or len(rows) < 2:
                new.append((tE, tG))
                continue
            t = np.array([r[0] for r in rows])
            y = np.array([r[1] for r in rows])
            w = np.array([min(r[2], 30.0) for r in rows])
            # Ausreißer nur gegen die Nachbarn prüfen (nicht gegen die ganze Kette): eine Stelle, an der die Kurve
            # wirklich daneben liegt, hat große Abweichungen – die sollen ja gerade korrigiert werden
            # (Knick: die Nachbarn links und rechts unterscheiden sich – passt ein Punkt zu einer der beiden
            # Seiten, bleibt er)
            keep = np.ones(len(t), bool)
            for i in range(len(t)):
                verdict = []
                for side in ((t >= t[i] - 4.0) & (t < t[i]), (t > t[i]) & (t <= t[i] + 4.0)):
                    if side.sum() >= 2:
                        lm = np.median(y[side])
                        lmad = np.median(np.abs(y[side] - lm)) + 5e-5
                        verdict.append(abs(y[i] - lm) < 6 * lmad + 2e-3)
                keep[i] = any(verdict) if verdict else True
            w = w * keep
            rs = _smooth_kinks(t, y, w, tE, max(1.0, P["rsig"] * 0.75 ** it), 1, floor=1.5e-3, direct=True)
            near = np.array([np.min(np.abs(t - x)) <= 3 * P["rsig"] for x in tE])
            rs = np.where(np.isfinite(rs) & near, rs, 0.0)
            Wt = tE + offs[ci] + rs
            tG2 = tmap.w2x(Wt)
            keep = np.concatenate([[True], np.diff(tG2) > 1e-6])
            new.append((tE[keep], tG2[keep]))
        pairs = new
    pairs, tmap, offs, res, st = best
    return pairs, tmap, offs, res, st, hist


# ---------------------------------------------------------------------------
# Gesamt
# ---------------------------------------------------------------------------
def gate(chunks, match_frac, max_mode, force=False):
    """Lohnt sich die Tempo-Prüfung? Bei Maximalgenauigkeit immer; sonst, wenn viele Abschnitte nicht passen
    oder der Versatz zwischen benachbarten Abschnitten ständig ein wenig wandert."""
    if force:
        return True, "Versatz der Messpunkte schwankt hin und her"
    if max_mode:
        return True, "Maximale Genauigkeit"
    good = sorted((e, d) for e, d, c in chunks if d is not None and c >= A.THR)
    wob = n = 0
    for (e1, d1), (e2, d2) in zip(good, good[1:]):
        if e2 - e1 == A.STEP:
            n += 1
            if 3 <= abs(d2 - d1) <= 80:
                wob += 1
    wf = wob / n if n else 0.0
    if match_frac < 0.9:
        return True, f"nur {match_frac * 100:.0f} % der Abschnitte gefunden"
    if n >= 10 and wf > 0.08:
        return True, f"Versatz wandert in {wf * 100:.0f} % der Abschnitte"
    return False, ""


def classify(pairs, E_dur, thr=0.04):
    """'variable', 'constant' (mit Faktor) oder 'none' – anhand der geglätteten Ketten.
    thr: so weit (s) muss die Kurve mindestens von einem festen Tempo abweichen."""
    slopes, wts, worst = [], [], 0.0
    cover = 0.0
    sp = []
    for tE, tG in pairs:
        if len(tE) < 8:
            continue
        span = tE[-1] - tE[0]
        cover += span
        pf = np.polyfit(tE, tG, 1)
        res = tG - np.polyval(pf, tE)
        if span >= 30:
            worst = max(worst, float(np.abs(res).max()))
            slopes.append(pf[0])
            wts.append(span)
            for t in np.arange(tE[0] + 5, tE[-1] - 5, 2.0):      # örtliches Tempo über 10 s
                sp.append((np.interp(t + 5, tE, tG) - np.interp(t - 5, tE, tG)) / 10.0)
    if not slopes or cover < 0.25 * E_dur:
        return "none", 1.0, 0.0
    slopes, wts = np.array(slopes), np.array(wts)
    b = float(np.average(slopes, weights=wts))
    spread = float(np.sqrt(np.average((slopes - b) ** 2, weights=wts)))
    sv = float(np.percentile(sp, 95) - np.percentile(sp, 5)) if len(sp) >= 5 else 0.0
    if (worst > thr and sv > 0.0004) or worst > max(thr, 0.04) or (len(slopes) >= 2 and spread > 0.0008):
        return "variable", b, worst
    if abs(b - 1) > 0.006:
        return "constant", b, worst
    return "none", b, worst


def _linear(pairs, slope1=False):
    """Ketten als feste Tempi: Ausgleichsgerade je Kette (bzw. Steigung 1 = gar kein Tempounterschied)."""
    out = []
    for tE, tG in pairs:
        if len(tE) < 2:
            out.append((tE, tG))
            continue
        if slope1:
            out.append((tE, tE + float(np.median(tG - tE))))
        else:
            pf = np.polyfit(tE, tG, 1)
            out.append((tE, np.polyval(pf, tE)))
    return out


def fit_share(xe, xg, sr, pairs, modes, step=2.0):
    """Anteil der Messstellen (mit Ton), an denen die entzerrte Spur auf 2 ms zur Referenz passt – je Kette um
    deren eigenen festen Versatz bereinigt. Gegenprobe zwischen „Tempo-Kurve“ und „festes Tempo“."""
    tmap, offs = build_map(pairs, modes)
    xgw = WP.warp_array(xg, sr, tmap)
    rows = residuals(xe, xgw, sr, pairs, offs, step, M=0.03)
    good = 0
    for rr in rows:
        v = [r[1] for r in rr if r[2] > 7]
        if v:
            med = float(np.median(v))
            good += sum(1 for x in v if abs(x - med) < 2e-3)
    # Stellen ohne eindeutigen Treffer zählen als „passt nicht“: Anteil an allen Fenstern mit Ton
    n_all = 0
    for tE, _ in pairs:
        if len(tE) >= 2:
            n_all += max(0, int((tE[-1] - tE[0] - 2.4) / step))
    return good / max(1, n_all), good, n_all


def verify_constant(xe, xg, sr, pairs, modes):
    """Gegenprobe für ein festes, ungewöhnliches Tempo: Gerade je Kette gegen „kein Tempounterschied“."""
    fl, gl, nl = fit_share(xe, xg, sr, _linear(pairs), modes)
    fi, gi, _ = fit_share(xe, xg, sr, _linear(pairs, True), modes)
    ok = gl >= 20 and fl >= 0.25 and fl >= fi + 0.12 and gl >= 1.5 * max(gi, 1)
    return ok, f"passend auf 2 ms: festes Tempo {fl * 100:.0f} %, ohne Tempounterschied {fi * 100:.0f} % ({nl} Stellen)"


def verify_variable(xe, xg, sr, pairs, modes, log=None):
    """Gegenprobe: Passt die Tempo-Kurve deutlich besser als ein festes Tempo? Sonst ist die „Schwankung“ nur
    Messrauschen (z. B. reine Dialogstellen) und wird verworfen. Rückgabe (ja/nein, Text)."""
    fv, gv, nv = fit_share(xe, xg, sr, pairs, modes)
    fl, gl, _ = fit_share(xe, xg, sr, _linear(pairs), modes)
    fi, gi, _ = fit_share(xe, xg, sr, _linear(pairs, True), modes)
    txt = (f"passend auf 2 ms: Tempo-Kurve {fv * 100:.0f} %, festes Tempo {fl * 100:.0f} %, "
           f"ohne Tempounterschied {fi * 100:.0f} % ({nv} Stellen)")
    ok = gv >= 20 and fv >= 0.25 and fv >= max(fl, fi) + 0.12 and gv >= 1.5 * max(gl, gi, 1)
    return ok, txt, (fv, fl, fi)


def confidence(pairs, offs, res, pts, E_dur, step=1.0):
    """Sicherheit je Sekunde der Referenz: 2 = nachgemessen (GCC), 1 = nur verfolgt (Merkmale/Bild),
    0 = überbrückt (keine Messung in der Nähe). Rückgabe [(a, b, stufe)]."""
    tt = np.arange(0, E_dur, step)
    lvl = np.zeros(len(tt), int)
    pt = np.array([p[0] for p in pts]) if pts else np.zeros(0)
    gc = np.array([r[0] for rows in res for r in rows if r[2] > 7]) if res else np.zeros(0)
    inside = np.zeros(len(tt), bool)
    for tE, _ in pairs:
        if len(tE):
            inside |= (tt >= tE[0]) & (tt <= tE[-1])
    for i, t in enumerate(tt):
        if not inside[i]:
            continue
        if len(gc) and np.sum(np.abs(gc - t) <= 3.0) >= 2:
            lvl[i] = 2
        elif len(pt) and np.min(np.abs(pt - t)) <= 6.0:
            lvl[i] = 1
    out = []
    for i, t in enumerate(tt):
        if out and out[-1][2] == lvl[i]:
            out[-1][1] = float(min(E_dur, t + step))
        else:
            out.append([float(t), float(min(E_dur, t + step)), int(lvl[i])])
    return [tuple(x) for x in out]


def curve(pairs, r0, step=1.0):
    """Tempo-Kurve zur Anzeige: [(tE, Faktor)] – Faktor = wie viel schneller die Original-Datei läuft."""
    out = []
    for tE, tG in pairs:
        if len(tE) < 2:
            continue
        for t in np.arange(tE[0], tE[-1], step):
            lo, hi = max(tE[0], t - 2.0), min(tE[-1], t + 2.0)       # örtliches Tempo über bis zu 4 s
            a, b = np.interp(lo, tE, tG), np.interp(hi, tE, tG)
            if b > a and hi - lo > 0.5:
                out.append((round(float(t), 2), round(float(r0) * (hi - lo) / float(b - a), 5)))
    return out
