"""Prüfrunde: Die fertige Schnittliste wird vor dem Schreiben mit Ton und Bild gegengeprüft.

Alles, was nicht eindeutig ist, wird zu einem *Prüfpunkt*: ein Zeitbereich (Zeit der Referenz-Spur) mit
mehreren Möglichkeiten (z. B. „Deutsch behalten“ / „Referenz-Ton nehmen“) und einer vorgeschlagenen Wahl.
Ohne Prüf-Fenster gilt der Vorschlag; im Prüf-Fenster kann jede Wahl geändert werden.

Arten von Prüfpunkten:
  head      Filmanfang passt nicht (z. B. Studio-Logo fehlt oder klingt anders)
  tail      Filmende passt nicht
  silent    anzupassende Spur ist stumm, die Referenz hat Ton (z. B. Abspann ohne Musik)
  found     fehlendes Stück wurde in einem unbenutzten Teil der anzupassenden Spur doch noch gefunden
  uncertain übernommener Abschnitt passt im Bild (und Ton) nicht – evtl. bessere Stelle gefunden
  far       Abschnitt sehr weit von seiner Umgebung entfernt zugeordnet und nicht eindeutig
  dup       derselbe Teil der anzupassenden Spur wird zweimal verwendet
Nie wird stillschweigend Stille eingesetzt.
"""
import numpy as np

from . import ff, analysis as A, video as VID

ENV_HZ = 10
SILENT_DB = -60.0       # anzupassende Spur gilt als stumm
REF_LOUD_DB = -45.0     # Referenz hat hörbaren Ton
SILENT_MIN_S = 2.0
FAR_S = 300.0           # „weiter Sprung“: mehr als 5 Minuten von den Nachbarn entfernt
GAP_MIN_S = 2.5         # kürzere Lücken werden nicht nachgesucht
LEVEL_JUMP_DB = 8.0

KIND_TITLES = {
    "head": "Filmanfang passt nicht",
    "tail": "Filmende passt nicht",
    "silent": "Anzupassende Spur ist stumm",
    "found": "Fehlendes Stück nachgefunden",
    "uncertain": "Abschnitt passt nicht sicher",
    "far": "Sehr weit entfernt zugeordnet",
    "dup": "Doppelt verwendet",
}


# ---------------------------------------------------------------------------
# Hilfen
# ---------------------------------------------------------------------------
def fr(t):
    return int(round((t - A.FRAME_T0) * A.FPS))


class Ctx:
    """Vorbereitete Merkmale für die Prüfrunde."""

    def __init__(self, res):
        self.res = res
        FE, FG = res.get("FE16"), res.get("FG16")
        self.ok = FE is not None and FG is not None and len(FE) > 100 and len(FG) > 100
        self.vE, self.vG = res.get("vE"), res.get("vG")
        self.envE, self.envG = res.get("envE"), res.get("envG")
        self.E_dur, self.G_dur = res["E_dur"], res["G_dur"]
        if not self.ok:
            return
        FE = FE.astype(np.float32)
        FG = FG.astype(np.float32)
        self.FEf, self.FGf = A.fine_feat(FE), A.fine_feat(FG)
        CE, CG = A.coarse_feat(FE), A.coarse_feat(FG)
        if self.vE is not None:
            try:
                CE = np.vstack([CE, A.norm_rows(self.vE.coarse(CE.shape[1], A.FPS, A.FRAME_T0))])
                CG = np.vstack([CG, A.norm_rows(self.vG.coarse(CG.shape[1], A.FPS, A.FRAME_T0))])
            except Exception as e:      # Bildmerkmale sind eine Zugabe
                ff.dbg(f"[Prüfrunde] Bildmerkmale nicht nutzbar: {e}")
        self.CE, self.CG = CE, CG

    @property
    def video(self):
        return self.vE is not None and self.vG is not None

    def vsim(self, x0, x1, d):
        tE = np.arange(x0, x1) / A.FPS + A.FRAME_T0
        return self.vE.sim(self.vG, tE, tE + d / A.FPS)

    def audio_sim(self, a, b, d):
        """Mittlere Ton-Ähnlichkeit (−0,5 … 1) zwischen Referenz a..b und anzupassender Spur bei t+d."""
        if not self.ok or b - a < 0.3:
            return None
        x0, x1 = max(0, fr(a)), min(self.FEf.shape[1], fr(b))
        if x1 - x0 < 20:
            return None
        return float(np.mean(A._sim(self.FEf, self.FGf, x0, x1, int(round(d * A.FPS)))))

    def video_sim(self, a, b, d):
        if not self.video:
            return None
        return VID.verify_segment(self.vE, self.vG, a, b, d)

    def refine_d(self, a, b, d, span=3):
        """Versatz auf Bruchteile eines Frames verfeinern (Ton-Merkmale, ±span Frames)."""
        x0, x1 = max(0, fr(a)), min(self.FEf.shape[1], fr(b))
        dd = int(round(d * A.FPS))
        xs = np.arange(x0, x1)
        vals = []
        for k in range(-span, span + 1):
            gs = xs + dd + k
            ok = (gs >= 0) & (gs < self.FGf.shape[1])
            vals.append(float((self.FEf[:, xs[ok]] * self.FGf[:, gs[ok]]).sum(0).mean()) if ok.sum() > 20 else -1)
        vals = np.array(vals)
        i = int(np.argmax(vals))
        frac = 0.0
        if 0 < i < len(vals) - 1:
            den = vals[i - 1] - 2 * vals[i] + vals[i + 1]
            if den < 0:
                frac = 0.5 * (vals[i - 1] - vals[i + 1]) / den
        return (dd + (i - span) + frac) / A.FPS, float(vals[i])

    def concat(self, pieces, W):
        return _concat_impl(self, pieces, W)

    def search_concat(self, cat, a, b):
        """Referenz a..b in den zusammengefügten unbenutzten Teilen suchen -> (d, ncc) oder None."""
        if cat is None:
            return None
        G, starts = cat
        x0, x1 = max(0, fr(a)), min(self.CE.shape[1], fr(b))
        W = x1 - x0
        if W < 150 or G.shape[1] < W:
            return None
        Ec = self.CE[:, x0:x1].astype(np.float64)
        Ec = Ec - Ec.mean(1, keepdims=True)
        if (Ec ** 2).mean() < 0.05:
            return None
        r = A.ncc_search(Ec, G, 0, G.shape[1] - W)
        if r is None:
            return None
        k, v = r
        for p0, g0, n in starts:              # Treffer muss ganz in einem Teil liegen
            if p0 <= k and k + W <= p0 + n:
                return (g0 + (k - p0) - x0) / A.FPS, v
        return None

    def search(self, a, b, lo_t, hi_t):
        """Referenz a..b in der anzupassenden Spur zwischen lo_t und hi_t suchen -> (d, ncc) oder None."""
        if not self.ok:
            return None
        x0, x1 = max(0, fr(a)), min(self.CE.shape[1], fr(b))
        W = x1 - x0
        if W < 150:
            return None
        Ec = self.CE[:, x0:x1].astype(np.float64)
        Ec = Ec - Ec.mean(1, keepdims=True)
        if (Ec ** 2).mean() < 0.05:
            return None
        lo, hi = max(0, fr(lo_t)), min(self.CG.shape[1] - W, fr(hi_t) - W)
        if hi < lo:
            return None
        r = A.ncc_search(Ec, self.CG, lo, hi)
        if r is None:
            return None
        return (r[0] - x0) / A.FPS, r[1]


def _concat_impl(ctx, pieces, W):
    """Unbenutzte Teile zu einer Merkmalsfolge zusammenfügen (mit Abstand), für schnelle Suche."""
    Wf = int(W * A.FPS) + 2
    cols, starts = [], []
    pos = 0
    for ua, ub in pieces:
        g0, g1 = max(0, fr(ua)), min(ctx.CG.shape[1], fr(ub))
        if g1 - g0 < Wf:
            continue
        starts.append((pos, g0, g1 - g0))
        cols.append(ctx.CG[:, g0:g1])
        cols.append(np.zeros((ctx.CG.shape[0], Wf), np.float32))
        pos += (g1 - g0) + Wf
    if not cols:
        return None
    return np.hstack(cols), starts


def _runs(mask, min_len):
    out, i, n = [], 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            if j - i >= min_len:
                out.append((i, j))
            i = j
        else:
            i += 1
    return out


def _kadane(s):
    """Bester zusammenhängender Bereich (größte Summe) -> (i0, i1, Summe)."""
    best, cur, start, bi = -np.inf, 0.0, 0, (0, 0)
    for i, v in enumerate(s):
        if cur <= 0:
            cur, start = v, i
        else:
            cur += v
        if cur > best:
            best, bi = cur, (start, i + 1)
    return bi[0], bi[1], best


def _overlap(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def _subtract(pieces, x0, x1, min_len):
    out = []
    for a, b in pieces:
        for p0, p1 in ((a, min(b, x0)), (max(a, x1), b)):
            if p1 - p0 >= min_len:
                out.append((p0, p1))
    return sorted(out)


def _used_de(segs):
    return sorted((s["a"] + s["d"], s["b"] + s["d"]) for s in segs if s["src"] == "de")


def unused_de(segs, G_dur, min_len=0.0):
    """Teile der anzupassenden Spur (Zeit der anzupassenden Spur), die nirgends verwendet werden."""
    out, t = [], 0.0
    for a, b in _used_de(segs):
        if a > t + min_len:
            out.append((t, a))
        t = max(t, b)
    if G_dur > t + min_len:
        out.append((t, G_dur))
    return [(a, b) for a, b in out if b - a >= max(min_len, 0.01)]


# ---------------------------------------------------------------------------
# Prüfpunkte finden
# ---------------------------------------------------------------------------
def _new_run(res, a, b, d, score, kind):
    """Zusätzlicher Bereich im Plan (für nachgefundene oder neu zugeordnete Stücke)."""
    plan = res["plan"]
    plan.append(dict(start=a, end=b, d=d, d_fine=d, ncc=float(score), n_anchor=0, d_spread_ms=None, cut_in=None,
                     cut_out=None, reorder=True, kind_in=kind, chunks=[], pid=len(plan), bid_out=None, extra=True))
    return len(plan) - 1


def _opt_de(res, a, b, d, score, label, kind):
    k = _new_run(res, a, b, d, score, kind)
    return dict(key="alt", label=label, src="de", d=float(d), run=k, pid=res["plan"][k]["pid"])


def _base_label(an):
    return f"{an} behalten"


def find_checks(job, res, base, log, an="Deutsch", rn="Englisch"):
    """Alle Prüfpunkte zur Grund-Schnittliste base bestimmen. Gibt die Liste zurück."""
    ctx = Ctx(res)
    checks = []

    def add(kind, a, b, detail, opts, choice, sev="gelb"):
        if b - a < 0.05:
            return None
        for c in checks:      # nichts doppelt prüfen
            if _overlap(a, b, c["a"], c["b"]) > 0.5 * min(b - a, c["b"] - c["a"]):
                return None
        c = dict(id=len(checks) + 1, kind=kind, title=KIND_TITLES[kind], a=float(a), b=float(b), detail=detail,
                 opts=opts, choice=choice, default=choice, sev=sev)
        checks.append(c)
        ff.dbg(f"[Prüfrunde] Prüfpunkt {c['id']} {kind} {ff.fmt_time(a)}–{ff.fmt_time(b)}: {detail} "
               f"→ Vorschlag: {next(o['label'] for o in opts if o['key'] == choice)}")
        return c
    keep = dict(key="base", label=_base_label(an), src="base")
    take_en = dict(key="en", label=f"{rn}-Ton nehmen", src="en")
    de_segs = [s for s in base if s["src"] == "de"]

    # --- 1. Filmanfang / -ende -------------------------------------------
    edge = res.get("edge") or {}
    if de_segs and edge.get("head") is not None:
        s0 = de_segs[0]
        h = min(edge["head"], s0["b"])
        if h - s0["a"] >= 0.5:
            vm = ctx.video_sim(s0["a"], h, s0["d"])
            det = (f"Die ersten {h - s0['a']:.1f} s passen nicht zur Fassung ({an}) – z. B. Studio-Logo fehlt "
                   "oder klingt anders" + (f"; Bild-Übereinstimmung {max(0.0, vm) * 100:.0f} %" if vm is not None else ""))
            add("head", s0["a"], h, det, [take_en, keep], "en")
    if de_segs and edge.get("tail") is not None:
        s1 = de_segs[-1]
        e = max(edge["tail"], s1["a"])
        if s1["b"] - e >= 0.5:
            vm = ctx.video_sim(e, s1["b"], s1["d"])
            det = (f"Die letzten {s1['b'] - e:.1f} s passen nicht zur Fassung ({an})"
                   + (f"; Bild-Übereinstimmung {max(0.0, vm) * 100:.0f} %" if vm is not None else ""))
            add("tail", e, s1["b"], det, [take_en, keep], "en")

    # --- 2. stumme Stellen -----------------------------------------------
    eE, eG = ctx.envE, ctx.envG
    if eE is not None and eG is not None and len(eE) and len(eG):
        for sg in de_segs:
            if sg["b"] - sg["a"] < SILENT_MIN_S:
                continue
            ts = np.arange(sg["a"], sg["b"], 1 / ENV_HZ)
            iE = np.clip((ts * ENV_HZ).astype(int), 0, len(eE) - 1)
            iG = ((ts + sg["d"]) * ENV_HZ).astype(int)
            okG = (iG >= 0) & (iG < len(eG))
            g = np.where(okG, eG[np.clip(iG, 0, len(eG) - 1)], -120.0)
            sil = g < SILENT_DB
            loud = eE[iE] > REF_LOUD_DB
            # stumm in der anzupassenden Spur, und die Referenz hat in diesem Bereich überwiegend Ton
            for i0, i1 in _runs(sil, int(SILENT_MIN_S * ENV_HZ)):
                if loud[i0:i1].mean() < 0.5:
                    continue
                a, b = float(ts[i0]), float(min(sg["b"], ts[i1 - 1] + 1 / ENV_HZ))
                add("silent", a, b, f"{an} ist hier {b - a:.1f} s lang stumm, {rn} hat Ton "
                                    "(z. B. Abspann ohne Musik)", [take_en, keep], "en")

    if not ctx.ok:
        res["unused_de"] = unused_de(base, res["G_dur"], 5.0)
        return checks

    # --- 3. übernommene Abschnitte gegenprüfen ------------------------------
    info = []
    for i, sg in enumerate(base):
        if sg["src"] != "de" or sg["b"] - sg["a"] < 1.5:
            continue
        am = ctx.audio_sim(sg["a"], sg["b"], sg["d"])
        vm = ctx.video_sim(sg["a"], sg["b"], sg["d"])
        info.append((i, sg, am, vm))
        ff.dbg(f"[Prüfrunde] Abschnitt {ff.fmt_time(sg['a'])}–{ff.fmt_time(sg['b'])} (Versatz {sg['d']:+.3f} s): "
               f"Ton {am if am is None else round(am, 3)}, Bild {vm if vm is None else round(vm, 3)}")
    de_list = [x for x in info]

    def neighbours(i):
        prv = next((s for s in reversed(base[:i]) if s["src"] == "de"), None)
        nxt = next((s for s in base[i + 1:] if s["src"] == "de"), None)
        return prv, nxt

    for i, sg, am, vm in de_list:
        a, b, d = sg["a"], sg["b"], sg["d"]
        bad_video = vm is not None and vm < 0.4
        prv, nxt = neighbours(i)
        dists = [abs(d - x["d"]) for x in (prv, nxt) if x is not None]
        far = bool(dists) and min(dists) > FAR_S
        weak_audio = am is not None and am < 0.05
        if not (bad_video or far or (not ctx.video and weak_audio and b - a >= 5)):
            continue
        # bessere Stelle suchen (mittlere 10 s des Abschnitts im ganzen Film)
        m = (a + b) / 2
        qa, qb = max(a, m - 5), min(b, m + 5)
        alt = ctx.search(qa, qb, 0.0, ctx.G_dur)
        alt_opt = None
        if alt is not None and abs(alt[0] - d) > 0.5 and alt[1] >= 0.6:
            d2, _ = ctx.refine_d(qa, qb, alt[0])
            am2 = ctx.audio_sim(a, b, d2)
            vm2 = ctx.video_sim(a, b, d2)
            better = (vm2 is not None and vm2 >= 0.6 and (vm is None or vm2 > vm + 0.2)
                      and (am2 is None or am is None or am2 >= am - 0.05)) or \
                     (vm2 is None and am2 is not None and am is not None and am2 > am + 0.15 and alt[1] >= 0.7)
            ff.dbg(f"[Prüfrunde]   andere Stelle {d2:+.3f} s: Ton {am2}, Bild {vm2}, NCC {alt[1]:.2f} → "
                   f"{'besser' if better else 'nicht besser'}")
            if better:
                alt_opt = _opt_de(res, a, b, d2, alt[1], f"{an} von anderer Stelle ({ff.fmt_time(a + d2)})",
                                  "moved")
        q = (f"Ton-Übereinstimmung {max(0.0, am) * 100:.0f} %" if am is not None else "") + \
            (f", Bild {max(0.0, vm) * 100:.0f} %" if vm is not None else "")
        if alt_opt is not None:
            add("uncertain", a, b, f"Passt an der gefundenen Stelle nicht ({q}); an anderer Stelle passt es besser",
                [alt_opt, keep, take_en], "alt")
        elif far:
            clear = (vm is not None and vm >= 0.6 and (am is None or am >= 0.1)) or \
                    (vm is None and (am or 0) >= 0.2)
            if not clear:
                add("far", a, b, f"Zuordnung {min(dists) / 60:.0f} min von der Umgebung entfernt und nicht "
                                 f"eindeutig ({q})", [keep, take_en], "en" if bad_video else "base")
        elif bad_video:
            both_bad = vm < 0.3 and (am is None or am < 0.15)
            add("uncertain", a, b, f"Bild passt nicht ({q})" + ("; Ton passt auch nicht" if both_bad else
                                                                "; Ton passt – evtl. andere Bildfassung"),
                [keep, take_en], "en" if both_bad else "base")

    # --- 4. doppelt verwendet -------------------------------------------
    q_of = {id(sg): (vm if vm is not None else (am if am is not None else 0.0)) for _, sg, am, vm in de_list}
    pos_of = {id(sg): i for i, sg, _, _ in de_list}

    def isolation(sg):
        """Abstand des Versatzes zu den Nachbarn (groß = passt nicht in die Umgebung)."""
        prv, nxt = neighbours(pos_of[id(sg)])
        ds = [abs(sg["d"] - x["d"]) for x in (prv, nxt) if x is not None]
        return min(ds) if ds else 0.0
    for x in range(len(de_list)):
        for y in range(x + 1, len(de_list)):
            sa, sb = de_list[x][1], de_list[y][1]
            ov = _overlap(sa["a"] + sa["d"], sa["b"] + sa["d"], sb["a"] + sb["d"], sb["b"] + sb["d"])
            if ov < 0.5:
                continue
            ia, ib = isolation(sa), isolation(sb)
            if max(ia, ib) > 120 and max(ia, ib) > 3 * min(ia, ib):
                # einer passt in seine Umgebung, der andere ist weit weg zugeordnet -> der weite ist verdächtig
                w, s = (sa, sb) if ia > ib else (sb, sa)
                clearly, why = True, "; diese Stelle liegt weit entfernt von ihrer Umgebung"
            else:
                w, s = (sa, sb) if q_of[id(sa)] < q_of[id(sb)] else (sb, sa)
                clearly = q_of[id(w)] < q_of[id(s)] - 0.2 or (ctx.video and q_of[id(w)] < 0.4)
                why = "; hier passt er schlechter" if clearly else ""
            add("dup", w["a"], w["b"], f"Derselbe Teil von {an} ({ov:.1f} s) wird auch bei {ff.fmt_time(s['a'])} "
                                       "verwendet" + why, [keep, take_en], "en" if clearly else "base")

    # --- 5. Lücken in unbenutzten Teilen nachsuchen ---------------------------
    unused = unused_de(base, ctx.G_dur, GAP_MIN_S)
    gaps = [(s["a"], s["b"]) for s in base if s["src"] == "en" and not s.get("glitch") and
            s["b"] - s["a"] >= GAP_MIN_S]
    found_total = 0.0
    for ga, gb in gaps:
        if not unused:
            break
        W = min(4.0, gb - ga)
        cands = []
        cat = ctx.concat(unused, W)
        for wa in np.arange(ga, gb - W + 1e-6, 2.0):
            r = ctx.search_concat(cat, wa, wa + W)
            if r is not None and r[1] >= 0.5:
                cands.append((float(wa), r[0], r[1]))
        if not cands:
            continue
        # gleiche Versätze bündeln
        cands.sort(key=lambda c: c[1])
        groups, cur = [], [cands[0]]
        for c in cands[1:]:
            if abs(c[1] - cur[-1][1]) <= 0.05:
                cur.append(c)
            else:
                groups.append(cur)
                cur = [c]
        groups.append(cur)
        groups.sort(key=lambda g: (len(g), np.mean([c[2] for c in g])), reverse=True)
        g = groups[0]
        score = float(np.mean([c[2] for c in g]))
        if ctx.video:
            strong = (len(g) >= 2 and score >= 0.55) or (len(g) == 1 and score >= 0.8)
        else:       # ohne Bild strenger: zufällige Treffer in Dialogszenen vermeiden
            strong = (len(g) >= 3 and score >= 0.6) or (len(g) >= 2 and score >= 0.7)
        if not strong:
            continue
        d0 = float(np.median([c[1] for c in g]))
        d, _ = ctx.refine_d(min(c[0] for c in g), max(c[0] for c in g) + W, d0)
        # Bereich, in dem es wirklich passt (nur innerhalb des unbenutzten Teils)
        x0, x1 = fr(ga), fr(gb)
        dd = int(round(d * A.FPS))
        s = A._sim(ctx.FEf, ctx.FGf, x0, x1, dd)
        if ctx.video:
            s = A._blend_video(s, ctx.vsim, x0, x1, dd)
        tG = np.arange(x0, x1) / A.FPS + A.FRAME_T0 + d
        inside = np.zeros(len(s), bool)
        for ua, ub in unused:
            inside |= (tG >= ua) & (tG <= ub)
        sc = np.where(inside, s - 0.15, -1.0)
        i0, i1, tot = _kadane(sc)
        a = (x0 + i0) / A.FPS + A.FRAME_T0
        b = (x0 + i1) / A.FPS + A.FRAME_T0
        if b - a < 2.0:
            continue
        a, b = max(ga, a), min(gb, b)
        am = ctx.audio_sim(a, b, d)
        vm = ctx.video_sim(a, b, d)
        ok = am is not None and ((vm is not None and am >= 0.3 and vm >= 0.6) or (vm is None and am >= 0.5))
        ff.dbg(f"[Prüfrunde] Lücke {ff.fmt_time(ga)}–{ff.fmt_time(gb)}: Kandidat {ff.fmt_time(a)}–{ff.fmt_time(b)} "
               f"aus {an} ab {ff.fmt_time(a + d)} (NCC {score:.2f}, {len(g)} Fenster, Ton {am}, Bild {vm}) → "
               f"{'übernehmen' if ok else 'verworfen'}")
        if not ok:
            continue
        opt = _opt_de(res, a, b, d, score, f"Gefundenes Stück aus {an} einsetzen", "found")
        c = add("found", a, b, f"Fehlendes Stück ({b - a:.1f} s) wurde in einem unbenutzten Teil von {an} gefunden "
                                f"(ab {ff.fmt_time(a + d)}; Ton {max(0.0, am) * 100:.0f} %"
                                + (f", Bild {max(0.0, vm) * 100:.0f} %" if vm is not None else "") + ")",
                [opt, dict(key="en", label=f"{rn}-Ton behalten", src="en")], "alt")
        if c is not None:
            found_total += b - a
            unused = _subtract(unused, a + d, b + d, GAP_MIN_S)
    if found_total:
        log(f"Nachsuche: {found_total:.1f} s, die zunächst fehlten, wurden in {an} doch noch gefunden.")
    return checks


# ---------------------------------------------------------------------------
# Prüfpunkte anwenden
# ---------------------------------------------------------------------------
def _override(segs, a, b, new):
    out, placed = [], False
    for sg in segs:
        if sg["b"] <= a + 1e-9:
            out.append(sg)
            continue
        if sg["a"] >= b - 1e-9:
            if not placed:
                out.append(new)
                placed = True
            out.append(sg)
            continue
        if sg["a"] < a - 1e-6:
            out.append(dict(sg, b=a))
        if not placed:
            out.append(new)
            placed = True
        if sg["b"] > b + 1e-6:
            r = dict(sg, a=b)
            r["xf"] = max(r.get("xf", 0.0), 0.05)
            r.pop("moved_in", None)
            out.append(r)
    if not placed:
        out.append(new)
    return out


def apply_checks(base, checks):
    """Grund-Schnittliste + gewählte Möglichkeiten der Prüfpunkte -> neue Schnittliste (Kopie)."""
    segs = [dict(s) for s in base]
    for c in sorted(checks, key=lambda c: c["a"]):
        opt = next((o for o in c["opts"] if o["key"] == c["choice"]), None)
        if opt is None or opt["src"] == "base":
            continue
        if opt["src"] == "en":
            new = dict(src="en", a=c["a"], b=c["b"], key=f"pp{c['id']}", xf=0.05, check=c["id"])
        else:
            new = dict(src="de", a=c["a"], b=c["b"], d=opt["d"], run=opt["run"], pid=opt["pid"], bid=None,
                       reorder=True, xf=0.05, check=c["id"])
        segs = _override(segs, c["a"], c["b"], new)
    return [s for s in segs if s["b"] - s["a"] > 1e-4]


# ---------------------------------------------------------------------------
# Nach dem Zusammenstellen: Pegelsprünge, unbenutzte Teile
# ---------------------------------------------------------------------------
def _lev(env, t0, t1):
    if env is None or not len(env):
        return None
    i0, i1 = max(0, int(t0 * ENV_HZ)), min(len(env), int(np.ceil(t1 * ENV_HZ)))
    if i1 <= i0:
        return None
    return float(10 * np.log10(np.mean(10 ** (env[i0:i1] / 10)) + 1e-12))


LEVEL_FIX_MIN = 2.0      # ab diesem Sprung wird nachkorrigiert
LEVEL_FIX_MAX = 12.0     # höchstens so weit


def _jump_at(res, segs, k):
    """Pegelsprung (dB) am Übergang vor Stück k, verglichen mit der Referenz an derselben Stelle."""
    eE, eG = res.get("envE"), res.get("envG")
    L, R = segs[k - 1], segs[k]
    t = R["a"]
    if t - L["a"] < 0.6 or R["b"] - t < 0.6:
        return None

    def side(sg, t0, t1):
        if sg["src"] == "sil":
            return None
        if sg["src"] == "de":
            v = _lev(eG, t0 + sg["d"], t1 + sg["d"])
            return None if v is None else v + sg.get("gain", 0.0)
        v = _lev(eE, t0, t1)
        return None if v is None else v + sg.get("gain", 0.0)
    lb, la = side(L, t - 1.0, t - 0.15), side(R, t + 0.15, t + 1.0)
    rb, ra = _lev(eE, t - 1.0, t - 0.15), _lev(eE, t + 0.15, t + 1.0)
    if None in (lb, la, rb, ra) or max(lb, la) < -50:
        return None
    return (la - lb) - (ra - rb)


def level_fix(res, segs, log=None):
    """Eingefügte Referenz-Stücke so nachregeln, dass an beiden Kanten kein Pegelsprung bleibt, den die Referenz
    an der Stelle nicht hat (Ausgleich zwischen Anfangs- und Endkante, höchstens ±12 dB). -> Anzahl geändert"""
    if res.get("envE") is None or res.get("envG") is None:
        return 0
    n = 0
    for i, s in enumerate(segs):
        if s["src"] != "en" or s.get("gain_manual"):
            continue
        j1 = _jump_at(res, segs, i) if i > 0 else None
        j2 = _jump_at(res, segs, i + 1) if i + 1 < len(segs) else None
        # Nur wenn beide Kanten übereinstimmend sagen „Stück zu laut“ (+/−) bzw. „zu leise“ (−/+), ist der Pegel des
        # Stücks falsch. Ein Sprung nur an einer Kante gehört meist zur Szene (andere Abmischung) – nur warnen.
        if j1 is None or j2 is None or j1 * j2 >= 0:
            continue
        if abs(j1 + j2) > max(4.0, 0.5 * max(abs(j1), abs(j2))):
            continue
        x = (j2 - j1) / 2
        if abs(x) < LEVEL_FIX_MIN:
            continue
        x = max(-24.0, min(24.0, x))
        s["gain"] = s.get("gain", 0.0) + x
        s["gain_fix"] = round(x, 1)
        n += 1
        ff.dbg(f"[Lautheit] Übergang {ff.fmt_time(s['a'])}: eingefügtes Stück um {x:+.1f} dB nachgeregelt "
               f"(Sprung vorher {'' if j1 is None else f'{j1:+.1f}'} / {'' if j2 is None else f'{j2:+.1f}'} dB)")
    if n and log:
        log(f"Lautstärke an {n} Übergang/Übergängen automatisch angeglichen.")
    return n


def level_jumps(res, segs, warns):
    """Hörbare Pegelsprünge an den Übergängen (die es in der Referenz an der Stelle nicht gibt)."""
    eE, eG = res.get("envE"), res.get("envG")
    if eE is None or eG is None:
        return 0
    n = 0

    def side(sg, t0, t1):
        if sg["src"] == "sil":
            return -120.0
        if sg["src"] == "de":
            v = _lev(eG, t0 + sg["d"], t1 + sg["d"])
            return None if v is None else v + sg.get("gain", 0.0)
        v = _lev(eE, t0, t1)
        return None if v is None else v + sg.get("gain", 0.0)
    for i in range(1, len(segs)):
        L, R = segs[i - 1], segs[i]
        R.pop("level_jump", None)
        t = R["a"]
        if t - L["a"] < 0.6 or R["b"] - t < 0.6:
            continue
        lb, la = side(L, t - 1.0, t - 0.15), side(R, t + 0.15, t + 1.0)
        rb, ra = _lev(eE, t - 1.0, t - 0.15), _lev(eE, t + 0.15, t + 1.0)
        if None in (lb, la, rb, ra) or max(lb, la) < -50:
            continue
        jump = (la - lb) - (ra - rb)
        if abs(jump) >= LEVEL_JUMP_DB:
            R["level_jump"] = float(jump)
            n += 1
            warns.append(f"Übergang bei {ff.fmt_time(t)}: Pegelsprung von {jump:+.0f} dB – bitte anhören.")
    return n


def unused_report(res, segs, an, warns, min_len=5.0):
    un = unused_de(segs, res["G_dur"], 0.0)
    # bewusst nicht verwendete Teile (Prüfpunkte: z. B. stummer Abspann, anderes Studio-Logo) nicht melden
    for c in res.get("checks", []):
        if c["choice"] == "base":
            continue
        for sg in res.get("base") or []:
            if sg["src"] == "de" and _overlap(sg["a"], sg["b"], c["a"], c["b"]) > 0:
                x0, x1 = max(sg["a"], c["a"]) + sg["d"], min(sg["b"], c["b"]) + sg["d"]
                un = _subtract(un, x0 - 0.5, x1 + 0.5, 0.0)
    un = [(a, b) for a, b in un if b - a >= min_len]
    res["unused_de"] = un
    from .warp import de_raw
    tot = sum(b - a for a, b in un)
    if un:
        warns.append(f"{len(un)} Teil(e) von {an} ({tot:.0f} s) werden nirgends verwendet – meist Szenen, die es nur "
                     f"in dieser Fassung gibt: " + ", ".join(f"{ff.fmt_time(de_raw(res, a))}–"
                                                             f"{ff.fmt_time(de_raw(res, b))}" for a, b in un[:8])
                     + (" …" if len(un) > 8 else ""))
    return tot


# ---------------------------------------------------------------------------
# Sehr verschiedene Fassungen, Ampel
# ---------------------------------------------------------------------------
def _ar(info, crop):
    v = (info or {}).get("video") or []
    if not v or not v[0].get("width") or not v[0].get("height"):
        return None
    w, h = v[0]["width"], v[0]["height"]
    dar = v[0].get("dar") or (w / h)
    if crop and crop[0] > 16 and crop[1] > 16:
        return dar * (crop[0] / w) / (crop[1] / h)
    return dar


def very_different(job, res, segs, en_info, de_info):
    """Gründe, warum die Fassungen sehr verschieden sind (leere Liste = nicht auffällig)."""
    why = []
    fp = getattr(job, "_vfp", None)
    try:
        arE = _ar(en_info, fp[0]["crop"] if fp else None)
        arG = _ar(de_info, fp[1]["crop"] if fp else None)
        if arE and arG and max(arE, arG) / min(arE, arG) > 1.15:
            why.append(f"anderes Bildformat ({arE:.2f}:1 gegen {arG:.2f}:1)")
    except Exception as e:      # noqa: BLE001
        ff.dbg(f"[Hinweis] checks:616 ignoriert: {e}")
    # Längere Fassungen (Extended Cut usw.) sind der Normalfall – auffällig ist erst sehr viel Referenz-Ton
    # oder eine sehr zerstückelte Zuordnung.
    E = res["E_dur"]
    ins = [s for s in segs if s["src"] == "en" and not s.get("glitch")]
    share = sum(s["b"] - s["a"] for s in ins) / max(1.0, E)
    if share > 0.15:
        why.append(f"{share * 100:.0f} % Referenz-Ton nötig")
    if len(ins) > 40:
        why.append(f"{len(ins)} eingefügte Stellen")
    return why


def traffic_light(res, segs, checks, warns_extra=()):
    """(Farbe, Satz) – grün: alles eindeutig, gelb: einige Stellen anhören, rot: grundsätzlich auffällig."""
    red, yellow, notes = [], [], []
    if res.get("plaus"):
        red.append("ungewöhnlich viel Referenz-Ton – evtl. falsche Datei oder Folge")
    diff = res.get("different") or []
    if diff:
        severe = any("Referenz-Ton" in x or "eingefügte" in x for x in diff)
        if severe:
            red.append("Fassungen sehr verschieden (" + ", ".join(diff) + ")")
        else:      # nur anderes Bildformat: kein Grund zum Anhören, nur zur Info
            notes.append("Fassungen verschieden (" + ", ".join(diff) + ")")
    fc = res.get("final_check")
    if fc is not None and not fc.get("ok", True):
        red.append("Kontrolle der fertigen Datei fehlgeschlagen")
    if checks:
        yellow.append(f"{len(checks)} Prüfpunkt(e)")
    nb = sum(1 for s in segs if s.get("video_bad"))
    if nb:
        yellow.append(f"{nb} Abschnitt(e) passen im Bild nicht")
    ms = sum(1 for x in res.get("transitions", []) if x.get("de_speech"))
    if ms:
        yellow.append(f"{ms} Übergang/Übergänge mitten in Sprache")
    lj = sum(1 for s in segs if s.get("level_jump") is not None)
    if lj:
        yellow.append(f"{lj} Pegelsprung/-sprünge")
    nerr = len(res.get("errors", []))
    if nerr and not res.get("edit_mode"):
        yellow.append(f"{nerr} Empfangsfehler")
    if sum(b - a for a, b in res.get("unused_de", [])) >= 30:
        notes.append("Teile der anzupassenden Spur unbenutzt")   # meist Szenen nur in dieser Fassung
    tp = res.get("tempo") or {}
    if tp.get("kind") == "variable":
        notes.append(f"Tempo der anzupassenden Fassung schwankte ({tp.get('kmin', 1):.3f}–{tp.get('kmax', 1):.3f}), "
                     "ausgeglichen")
    elif tp.get("kind") == "constant":
        notes.append(f"ungewöhnliches Tempo frei gemessen (Faktor {tp.get('factor', 1):.4f})")
    yellow += list(warns_extra)
    info = (" Zur Info: " + "; ".join(notes) + ".") if notes else ""
    if red:
        return "rot", "Bitte genau prüfen: " + "; ".join(red) + "." + info
    if yellow:
        return "gelb", "Einige Stellen bitte anhören: " + "; ".join(yellow) + "." + info
    return "grün", "Alles eindeutig zugeordnet." + info
