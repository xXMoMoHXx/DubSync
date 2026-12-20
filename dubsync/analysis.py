"""Ausrichtung zweier Tonspuren desselben Films (unterschiedliche Sprache, evtl. andere Schnittfassung).

Ablauf:
 1. Beide Spuren als Mono 8 kHz lesen, Mel-Band-Merkmale (100 pro Sekunde) berechnen.
 2. Tempo-Verhältnis (PAL-Beschleunigung u. ä.) aus einer Liste typischer Werte bestimmen.
 3. Englische Spur in Stücke teilen, jedes Stück per normierter Kreuzkorrelation in der
    deutschen Spur suchen -> Versatzkurve.
 4. Stücke mit gleichem Versatz zu "Läufen" zusammenfassen; zwischen Läufen mit anderem
    Versatz die Schnittstellen auf 10 ms genau bestimmen.
 5. (im Feindurchgang) Versatz je Lauf per GCC-PHAT auf Bruchteile eines Samples bestimmen.
"""
from fractions import Fraction

import os

import numpy as np

from . import ff

AN_SR = 8000
HOP = 80
NFFT = 256
FPS = AN_SR // HOP          # 100 Merkmale pro Sekunde
FRAME_T0 = NFFT / 2 / AN_SR  # Zeitpunkt der Mitte von Frame 0
CHUNK = 1000                 # 10 s
STEP = 500                   # 5 s
THR = 0.33                   # Mindest-Korrelation für einen Treffer
TOL = 4                      # Frames (40 ms) Toleranz für "gleicher Versatz"

TEMPO_CANDIDATES = [
    (Fraction(1), "keine"),
    (Fraction(25025, 24000), "PAL-Beschleunigung (23,976 → 25 fps)"),
    (Fraction(24000, 25025), "PAL-Verlangsamung (25 → 23,976 fps)"),
    (Fraction(25, 24), "24 → 25 fps"),
    (Fraction(24, 25), "25 → 24 fps"),
    (Fraction(1001, 1000), "23,976 ↔ 24 fps"),
    (Fraction(1000, 1001), "24 ↔ 23,976 fps"),
]


# ---------------------------------------------------------------------------
# Tempo-Filter
# ---------------------------------------------------------------------------
def tempo_filters(r, sr_in, keep_pitch):
    """Filter, die die deutsche Spur um den Faktor r verlängern (r>1 = langsamer)."""
    r = Fraction(r)
    if r == 1:
        return []
    if keep_pitch:
        return [f"atempo={float(1 / r):.12f}"]
    # Exakt über zwei ganzzahlige Raten: aresample=B (gleiche Dauer) + asetrate=C (Dauer * B/C)
    p, q = r.numerator, r.denominator
    k = max(1, round(sr_in / max(p, q)))
    return [ff.resample_filter(p * k), f"asetrate={q * k}"]


# ---------------------------------------------------------------------------
# Merkmale
# ---------------------------------------------------------------------------
def _mel_fb(nb=24):
    freqs = np.fft.rfftfreq(NFFT, 1 / AN_SR)
    mel = lambda f: 2595 * np.log10(1 + f / 700)
    imel = lambda m: 700 * (10 ** (m / 2595) - 1)
    pts = imel(np.linspace(mel(80), mel(3800), nb + 2))
    fb = np.zeros((len(freqs), nb), np.float32)
    for i in range(nb):
        l, c, r = pts[i:i + 3]
        fb[:, i] = np.maximum(0, np.minimum((freqs - l) / (c - l), (r - freqs) / (r - c)))
    return fb


def features(x):
    nfr = max(0, 1 + (len(x) - NFFT) // HOP)
    out = np.empty((nfr, 24), np.float32)
    if nfr == 0:
        return out
    win = np.hanning(NFFT).astype(np.float32)
    fb = _mel_fb()
    view = np.lib.stride_tricks.sliding_window_view(x, NFFT)[::HOP]
    for s in range(0, nfr, 40000):
        blk = view[s:s + 40000] * win
        P = np.abs(np.fft.rfft(blk, axis=1)) ** 2
        out[s:s + len(blk)] = np.log10(P @ fb + 1e-9)
    return out


def _movavg(a, w):
    """Gleitender Mittelwert entlang Achse 1 (gleiche Länge)."""
    c = np.cumsum(np.pad(a, ((0, 0), (w // 2 + 1, w // 2)), mode="edge"), axis=1, dtype=np.float64)
    return ((c[:, w:] - c[:, :-w]) / w).astype(np.float32)


def coarse_feat(F):
    return norm_rows(F.reshape(len(F), 8, 3).mean(2).T)


def norm_rows(G):
    """Zeitreihen (B, n): Hochpass (1 s), auf Streuung 1 normiert, Ausreißer begrenzt."""
    G = G.astype(np.float32)
    hp = G - _movavg(G, 101)
    sd = hp.std(axis=1, keepdims=True)
    hp /= sd + 1e-6
    hp[(sd[:, 0] < 1e-4)] = 0
    return np.clip(hp, -4, 4).astype(np.float32)


def fine_feat(F):
    hp = F.T - _movavg(F.T, 51)
    hp = hp - hp.mean(0, keepdims=True)
    hp /= np.linalg.norm(hp, axis=0, keepdims=True) + 1e-3
    return hp.astype(np.float32)


def _resample_feat(C, r):
    """Merkmalsfolge zeitlich um Faktor r strecken."""
    n = C.shape[1]
    m = int(n * r)
    src = np.arange(m) / r
    i0 = np.clip(np.floor(src).astype(int), 0, n - 1)
    i1 = np.clip(i0 + 1, 0, n - 1)
    f = (src - i0).astype(np.float32)
    return C[:, i0] * (1 - f) + C[:, i1] * f


# ---------------------------------------------------------------------------
# Kreuzkorrelation
# ---------------------------------------------------------------------------
def _np2(n):
    return 1 << int(np.ceil(np.log2(max(2, n))))


def ncc_search(Ec, G, lo, hi):
    B, W = Ec.shape
    lo = max(0, lo)
    hi = min(G.shape[1] - W, hi)
    if hi < lo:
        return None
    seg = G[:, lo:hi + W].astype(np.float64)
    L = hi - lo + 1
    n = _np2(seg.shape[1] + W)
    num = np.fft.irfft(np.fft.rfft(seg, n, axis=1) * np.conj(np.fft.rfft(Ec, n, axis=1)), n,
                       axis=1).sum(0)[:L]
    c1 = np.cumsum(np.pad(seg, ((0, 0), (1, 0))), axis=1)
    c2 = np.cumsum(np.pad(seg * seg, ((0, 0), (1, 0))), axis=1)
    s1 = c1[:, W:W + L] - c1[:, :L]
    s2 = c2[:, W:W + L] - c2[:, :L]
    den = (s2 - s1 * s1 / W).sum(0)
    nE = np.sqrt((Ec.astype(np.float64) ** 2).sum())
    ncc = num / (nE * np.sqrt(np.maximum(den, 1e-6)) + 1e-9)
    k = int(np.argmax(ncc))
    return lo + k, float(ncc[k])


def _chunk(CE, e):
    Ec = CE[:, e:e + CHUNK].astype(np.float64)
    Ec = Ec - Ec.mean(1, keepdims=True)
    if (Ec ** 2).mean() < 0.05:
        return None
    return Ec


def _workers():
    return max(1, min(16, (os.cpu_count() or 2) - 1))


def detect_tempo(CE, CG, maxshift, log, hint=None, n_pos=40):
    """Tempo-Unterschied finden. hint: Verhältnis der Bildraten (anzupassend / Referenz) aus den Dateien –
    dieser Kandidat und seine nahen Nachbarn werden zuerst geprüft; liegt er klar vorn, entfallen die übrigen.
    Die 40 Messstellen je Kandidat laufen parallel auf allen Prozessorkernen."""
    from concurrent.futures import ThreadPoolExecutor
    nE = CE.shape[1]
    positions = np.linspace(CHUNK, max(CHUNK, nE - 2 * CHUNK), n_pos).astype(int)
    cands = list(TEMPO_CANDIDATES)
    hint_r = None
    if hint:
        best = min(cands, key=lambda c: abs(float(c[0]) / float(hint) - 1))
        if abs(float(best[0]) / float(hint) - 1) < 0.0005 and best[0] != 1:
            hint_r = best[0]
            near = [c for c in cands if c[0] != 1 and abs(float(c[0]) / float(hint_r) - 1) < 0.005]
            cands = [c for c in cands if c[0] == 1] + sorted(near, key=lambda c: c[0] != hint_r) + \
                [c for c in cands if c[0] != 1 and c not in near]
            ff.dbg(f"[Tempo] Bildraten deuten auf {float(hint_r):.6f} – wird zuerst geprüft")
    scores = []

    def one(G, e):
        Ec = _chunk(CE, e)
        if Ec is None or ff.CANCEL.is_set():
            return None
        res = ncc_search(Ec, G, e - maxshift, e + maxshift)
        return res[1] if res else None

    with ThreadPoolExecutor(_workers()) as ex:
        for r, name in cands:
            G = CG if r == 1 else _resample_feat(CG, float(r))
            vals = [v for v in ex.map(lambda e: one(G, e), positions) if v is not None]
            if ff.CANCEL.is_set():
                raise ff.Cancelled()
            sc = float(np.mean(sorted(vals)[len(vals) // 4:])) if vals else 0
            scores.append((sc, r, name))
            ff.dbg(f"[Tempo] Kandidat {float(r):.6f} ({name}): Wert {sc:.3f} aus {len(vals)} Proben")
            if r == 1 and sc > 0.6:  # eindeutig kein Tempounterschied
                break
            if hint_r is not None and r != 1:
                base = next(s_ for s_ in scores if s_[1] == 1)[0]
                done_near = all(any(x[1] == c[0] for x in scores) for c in cands
                                if c[0] != 1 and abs(float(c[0]) / float(hint_r) - 1) < 0.005)
                top = max(scores, key=lambda s_: s_[0])
                if done_near and top[1] != 1 and top[0] >= 0.4 and top[0] >= base + 0.12:
                    ff.dbg("[Tempo] Kandidat aus den Bildraten liegt klar vorn – übrige Kandidaten entfallen")
                    break
    scores.sort(key=lambda s: -s[0])
    sc, r, name = scores[0]
    base = next(s for s in scores if s[1] == 1)[0]
    if r != 1 and sc < base + 0.05:
        r, name = Fraction(1), "keine"
    log(f"Tempo-Erkennung: {name} (Faktor {float(r):.6f})")
    return r, name


# ---------------------------------------------------------------------------
# Versatzkurve und Läufe
# ---------------------------------------------------------------------------
class GlobalSearch:
    """Suche eines Abschnitts im GANZEN Film (für umgestellte Szenen): erst grob mit 25 Merkmalen/s
    über vorberechnete Spektren, dann fein mit 100/s in der Umgebung des besten Treffers."""
    DS = 4

    def __init__(self, CG):
        self.CG = CG
        B, N = CG.shape
        n4 = N // self.DS
        G4 = CG[:, :n4 * self.DS].reshape(B, n4, self.DS).mean(2).astype(np.float64)
        self.W4 = CHUNK // self.DS
        self.n = _np2(n4 + self.W4)
        self.F = np.fft.rfft(G4, self.n, axis=1)
        c1 = np.cumsum(np.pad(G4, ((0, 0), (1, 0))), axis=1)
        c2 = np.cumsum(np.pad(G4 * G4, ((0, 0), (1, 0))), axis=1)
        L = n4 - self.W4 + 1
        self.L = L
        if L > 0:
            s1 = c1[:, self.W4:self.W4 + L] - c1[:, :L]
            s2 = c2[:, self.W4:self.W4 + L] - c2[:, :L]
            self.den = np.sqrt(np.maximum((s2 - s1 * s1 / self.W4).sum(0), 1e-6))

    def search(self, Ec):
        if self.L <= 0:
            return None
        B = Ec.shape[0]
        E4 = Ec[:, :self.W4 * self.DS].reshape(B, self.W4, self.DS).mean(2)
        E4 = E4 - E4.mean(1, keepdims=True)
        num = np.fft.irfft((self.F * np.conj(np.fft.rfft(E4, self.n, axis=1))).sum(0), self.n)[:self.L]
        ncc = num / (np.sqrt((E4 ** 2).sum()) * self.den + 1e-9)
        k = int(np.argmax(ncc)) * self.DS
        return ncc_search(Ec, self.CG, k - 3 * self.DS, k + 3 * self.DS)


def coarse_offsets(CE, CG, maxshift, progress, reorder=False):
    """Versatzkurve: jeder Abschnitt der Referenz wird in der anzupassenden Spur gesucht.
    Die Abschnitte werden in Blöcken parallel auf allen Prozessorkernen gerechnet; innerhalb eines Blocks
    wird zuerst nahe beim vorigen Treffer gesucht (schnell), sonst im ganzen Suchbereich."""
    from concurrent.futures import ThreadPoolExecutor
    import threading
    nE = CE.shape[1]
    gsearch = GlobalSearch(CG) if reorder else None
    starts = list(range(0, max(1, nE - CHUNK + 1), STEP))
    blk = 25
    blocks = [starts[i:i + blk] for i in range(0, len(starts), blk)]
    done = [0]
    lock = threading.Lock()

    def run_block(bl):
        out, prev = [], None
        for e in bl:
            if ff.CANCEL.is_set():
                return out
            Ec = _chunk(CE, e)
            if Ec is None:
                out.append((e, None, 0.0, None))
                continue
            found, note = None, None
            if prev is not None:
                r = ncc_search(Ec, CG, e + prev - 1500, e + prev + 1500)
                if r and r[1] >= THR + 0.1:
                    found = r
            if found is None:
                found = ncc_search(Ec, CG, e - maxshift, e + maxshift)
                if gsearch is not None and (found is None or found[1] < THR + 0.1):
                    g = gsearch.search(Ec)
                    if g and (found is None or g[1] > found[1] + 0.05):
                        note = (f"[Versatz] EN {e / FPS:.1f} s: Treffer außerhalb des Suchbereichs (ganzer Film): "
                                f"DE {g[0] / FPS:.1f} s, Korrelation {g[1]:.3f}")
                        found = g
            if found:
                d = found[0] - e
                out.append((e, d, found[1], note, found[0]))
                if found[1] >= THR + 0.1:
                    prev = d
            else:
                out.append((e, None, 0.0, note))
        with lock:
            done[0] += len(bl)
        return out

    res = []
    with ThreadPoolExecutor(_workers()) as ex:
        futs = [ex.submit(run_block, bl) for bl in blocks]
        for f in futs:
            part = f.result()
            if ff.CANCEL.is_set():
                raise ff.Cancelled()
            for item in part:
                e, d, c, note = item[:4]
                if note:
                    ff.dbg(note)
                if d is not None:
                    ff.dbg(f"[Versatz] EN {e / FPS:8.1f} s → DE {item[4] / FPS:8.1f} s  Versatz {d / FPS:+9.2f} s  "
                           f"Korrelation {c:.3f}{'' if c >= THR else '  (verworfen)'}")
                res.append((e, d, c))
            progress(done[0] / max(1, len(starts)))
    return res


def estimate_drift(chunks):
    """Robuste Schätzung einer linearen Drift d(e) aus der Versatzkurve (Frames pro Frame).
    Paare innerhalb eines zusammenhängenden Bereichs liefern alle dieselbe Steigung, Paare über
    einen Schnitt oder Versatzsprung hinweg streuen – deshalb wird der häufigste Wert genommen."""
    good = {e: d for e, d, c in chunks if d is not None and c >= THR}
    sl = []
    for e, d in good.items():
        for k in range(10, 61, 2):          # nur Paare mit 50–300 s Abstand (genau genug)
            e2 = e + k * STEP
            if e2 in good:
                sl.append((good[e2] - d) / (e2 - e))
    if len(sl) < 20:
        return 0.0, len(sl)
    sl = np.array(sl)
    sl_c = sl[np.abs(sl) < 0.01]
    if len(sl_c) < 10:
        return 0.0, len(sl)
    hist, edges = np.histogram(sl_c, bins=np.arange(-0.01, 0.01 + 1e-9, 5e-5))
    i = int(np.argmax(hist))
    peak = (edges[i] + edges[i + 1]) / 2
    m = np.abs(sl - peak) < 1e-4
    return float(np.median(sl[m])), int(m.sum())


class Run:
    def __init__(self, e, d, c):
        self.chunks = [(e, d, c)]
        self._d = None          # fest gesetzter Versatz (nach dem Abgleich Bild/Ton), sonst Median

    @property
    def d(self):
        if self._d is not None:
            return self._d
        return int(np.median([c[1] for c in self.chunks]))

    @property
    def e0(self):
        return self.chunks[0][0]

    @property
    def e1(self):
        return self.chunks[-1][0] + CHUNK

    @property
    def weight(self):
        return sum(c[2] for c in self.chunks)

    def __repr__(self):
        return f"Run(e={self.e0}-{self.e1}, d={self.d}, n={len(self.chunks)})"


def build_runs(chunks, reorder=False):
    good = [c for c in chunks if c[1] is not None and c[2] >= THR]
    runs = []
    for e, d, c in good:
        if runs and abs(d - runs[-1].d) <= TOL:
            runs[-1].chunks.append((e, d, c))
        else:
            runs.append(Run(e, d, c))
    runs = [r for r in runs if len(r.chunks) >= 2 or r.chunks[0][2] >= 0.55]
    # monoton steigende Kette mit maximalem Gewicht (keine vertauschten Szenen)
    n = len(runs)
    if n == 0:
        return []
    best = [r.weight for r in runs]
    prev = [-1] * n
    for j in range(n):
        for i in range(j):
            ok = runs[i].e0 < runs[j].e0 and runs[i].e0 + runs[i].d < runs[j].e0 + runs[j].d \
                and runs[i].e1 + runs[i].d <= runs[j].e0 + runs[j].d + CHUNK
            if ok and best[i] + runs[j].weight > best[j]:
                best[j] = best[i] + runs[j].weight
                prev[j] = i
    for r in runs:
        ff.dbg(f"[Bereiche] Kandidat EN {r.e0 / FPS:.1f}–{r.e1 / FPS:.1f} s, Versatz {r.d / FPS:+.2f} s, "
               f"{len(r.chunks)} Abschnitte, Gewicht {r.weight:.2f}")
    j = int(np.argmax(best))
    chain = []
    while j >= 0:
        chain.append(runs[j])
        j = prev[j]
    chain.reverse()
    if reorder:
        # starke Bereiche außerhalb der monotonen Kette = umgestellte Szenen
        inchain = set(id(r) for r in chain)
        for r in runs:
            if id(r) in inchain:
                continue
            mean = r.weight / len(r.chunks)
            if (len(r.chunks) >= 3 and mean >= 0.45) or (len(r.chunks) == 2 and mean >= 0.55) or \
                    (len(r.chunks) == 1 and mean >= 0.75):
                r.reorder = True
                chain.append(r)
                ff.dbg(f"[Bereiche] umgestellte Szene: EN {r.e0 / FPS:.1f}–{r.e1 / FPS:.1f} s ↔ DE "
                       f"{(r.e0 + r.d) / FPS:.1f}–{(r.e1 + r.d) / FPS:.1f} s")
        chain.sort(key=lambda r: r.e0)
    merged = []
    for r in chain:
        if merged and abs(r.d - merged[-1].d) <= TOL:
            merged[-1].chunks.extend(r.chunks)
            merged[-1].reorder = getattr(merged[-1], "reorder", False) and getattr(r, "reorder", False)
        else:
            merged.append(r)
    return merged


def _sim(FE, FG, x0, x1, d):
    """Ähnlichkeit je Frame zwischen Englisch(x) und Deutsch(x+d), geglättet."""
    xs = np.arange(x0, x1)
    gs = xs + d
    ok = (gs >= 0) & (gs < FG.shape[1]) & (xs < FE.shape[1])
    s = np.full(len(xs), -0.5, np.float32)
    s[ok] = (FE[:, xs[ok]] * FG[:, gs[ok]]).sum(0)
    k = 31
    c = np.cumsum(np.pad(s, (k // 2 + 1, k // 2), mode="edge"))
    return (c[k:] - c[:-k]) / k


def _blend_video(arr, vsim, z0, z1, d):
    if vsim is None:
        return arr
    v = vsim(z0, z1, d)
    ok = np.isfinite(v)
    if ok.mean() > 0.5:
        k = 31
        vv = np.where(ok, v, 0.0)
        c = np.cumsum(np.pad(vv, (k // 2 + 1, k // 2), mode="edge"))
        vv = (c[k:] - c[:-k]) / k
        arr[ok] = 0.5 * arr[ok] + 0.5 * vv[ok]
    return arr


def edge_trim(FE, FG, run, head, tau=0.15, vsim=None):
    """Anfang (head=True) bzw. Ende des ersten/letzten Bereichs prüfen: Ab welchem Frame passt die
    anzupassende Spur wirklich? Vorher (bzw. danach) wird Referenz-Ton genommen – z. B. ein Studio-Logo
    (MGM-Löwe), das in der anzupassenden Fassung fehlt oder anders klingt. Rückgabe: Frame."""
    d = run.d
    if head:
        z0, z1 = 0, min(FE.shape[1], run.chunks[0][0] + CHUNK)
    else:
        z0, z1 = max(0, run.chunks[-1][0]), FE.shape[1]
    if z1 - z0 < 50:
        return z0 if head else z1
    s = _blend_video(_sim(FE, FG, z0, z1, d), vsim, z0, z1, d) - tau
    if head:
        suf = np.cumsum(s[::-1])[::-1]          # suf[i] = Summe s[i:]
        return z0 + int(np.argmax(suf))
    pre = np.cumsum(s)                          # pre[i] = Summe s[:i+1]
    return z0 + int(np.argmax(pre)) + 1


def find_cut(FE, FG, A, B, tau=0.15, L0=None, vsim=None):
    """Schnittstellen zwischen Lauf A und B.
    Ergebnis (c1, c2) in Frames: bis c1 Deutsch mit Versatz A.d, ab c2 Deutsch mit Versatz B.d,
    dazwischen englischer Ton. L0 = Mindestlänge der Lücke (None = aus den Versätzen)."""
    dA, dB = A.d, B.d
    if L0 is None:
        L0 = max(0, dA - dB)
    z0 = A.chunks[-1][0]
    z1 = B.chunks[0][0] + CHUNK
    if z1 - z0 < L0 + 200:
        extra = (L0 + 200 - (z1 - z0)) // 2 + 1
        z0 -= extra
        z1 += extra
    z0 = max(0, z0)
    z1 = min(FE.shape[1], z1)
    # Bildabgleich mitverwenden (vor allem bei Dialogen ohne Musik)
    sA = _blend_video(_sim(FE, FG, z0, z1, dA), vsim, z0, z1, dA)
    sB = _blend_video(_sim(FE, FG, z0, z1, dB), vsim, z0, z1, dB)
    sA -= tau
    sB -= tau
    n = z1 - z0
    pre = np.concatenate([[0.0], np.cumsum(sA)])            # pre[c] = Summe x<c
    suf = np.concatenate([np.cumsum(sB[::-1])[::-1], [0.0]])  # suf[c] = Summe x>=c
    msuf = np.maximum.accumulate(suf[::-1])[::-1]
    arg = np.zeros(n + 1, int)
    best_i = n
    for i in range(n, -1, -1):
        if suf[i] >= suf[best_i]:
            best_i = i
        arg[i] = best_i
    best, bc1, bc2 = -1e18, 0, L0
    for c1 in range(0, n + 1 - L0):
        v = pre[c1] + msuf[c1 + L0]
        if v > best:
            best, bc1, bc2 = v, c1, arg[c1 + L0]
    ff.dbg(f"[Schnitt] zwischen Versatz {dA / FPS:+.2f} s und {dB / FPS:+.2f} s: Zone {z0 / FPS:.2f}–{z1 / FPS:.2f} s, "
           f"Mindestlücke {L0 / FPS:.2f} s → c1 {(z0 + bc1) / FPS:.2f} s, c2 {(z0 + bc2) / FPS:.2f} s")
    conf_a = float(np.mean(sA[max(0, bc1 - 100):bc1] + tau)) if bc1 > 0 else 0.0
    conf_b = float(np.mean(sB[bc2:bc2 + 100] + tau)) if bc2 < n else 0.0
    return z0 + bc1, z0 + bc2, min(conf_a, conf_b)


# ---------------------------------------------------------------------------
# GCC-PHAT (Feinabgleich)
# ---------------------------------------------------------------------------
def gcc_lag(e, g):
    """Findet k, so dass g[k:k+len(e)] ≈ e. Liefert (k mit Nachkommastellen, Güte)."""
    n = _np2(len(e) + len(g))
    X = np.fft.rfft(g.astype(np.float64), n) * np.conj(np.fft.rfft(e.astype(np.float64), n))
    X /= np.abs(X) + 1e-12
    cc = np.fft.irfft(X, n)[:len(g) - len(e) + 1]
    k = int(np.argmax(cc))
    frac = 0.0
    if 0 < k < len(cc) - 1:
        a, b, c = cc[k - 1], cc[k], cc[k + 1]
        den = a - 2 * b + c
        if den != 0:
            frac = 0.5 * (a - c) / den
    q = float(cc[k] / (np.std(cc) + 1e-12))
    return k + frac, q


def _views(sig, sr, use_side):
    """Verschiedene Ansichten eines Mehrkanal-Ausschnitts, in denen Musik/Effekte gegenüber
    Dialog überwiegen: Mono, Höhen (> 4,5 kHz), Tiefen (< 150 Hz), ggf. Kanäle ohne Center."""
    mono = sig.mean(1).astype(np.float64)
    n = len(mono)
    F = np.fft.rfft(mono)
    f = np.fft.rfftfreq(n, 1 / sr)
    views = [mono, np.fft.irfft(F * (f > 4500), n), np.fft.irfft(F * (f < 150), n)]
    if use_side and sig.shape[1] >= 6:
        idx = [i for i in range(sig.shape[1]) if i not in (2, 3)]
        views.append(sig[:, idx].mean(1).astype(np.float64))
    return views


def refine_cut(x, a, b, sr, use_side=False, win_ms=10):
    """x läuft durch; a passt vor dem Schnitt, b danach (gleich lang, zeitgleich, Mehrkanal).
    Liefert (Sample-Position des Schnitts in x, Stärke)."""
    win = max(8, int(sr * win_ms / 1000))

    def lncc(u, v):
        c = lambda z: np.concatenate([[0.0], np.cumsum(z)])
        sxy, sxx, syy = c(u * v), c(u * u), c(v * v)
        num = sxy[win:] - sxy[:-win]
        e = np.maximum((sxx[win:] - sxx[:-win]) * (syy[win:] - syy[:-win]), 0)
        den = np.sqrt(e) + 1e-12
        r = num / den
        r[e < 1e-14 * win * win] = 0  # Stille ignorieren
        return r

    D = 0
    for vx, va, vb in zip(_views(x, sr, use_side), _views(a, sr, use_side), _views(b, sr, use_side)):
        D = D + lncc(vx, va) - lncc(vx, vb)
    P = np.cumsum(D)
    i = int(np.argmax(P))
    strength = float(P[i] - max(0.0, P[-1]))
    return i + win // 2, strength
