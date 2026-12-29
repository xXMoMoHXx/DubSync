"""Kontrollfenster mit Player und Timeline (DubSync 2.0).

- Player: Bild der Referenz, Ton = Vorschau der zusammengesetzten Spur (eigener Player, siehe player.py)
- Timeline: Zoom mit dem Mausrad, Vorschaubilder, Farbbänder (Blau = anzupassende Fassung, Hellblau = gedehnt/
  verschoben, Rot = Referenz, Gelb = Stille), Übergänge, Prüfpunkte, Sicherheit, Übersicht über den ganzen Film
- Bearbeiten: Kanten ziehen (Nachbar passt sich an, rastet an leisen Stellen ein, Alt = frei, Strg = fein),
  Umschalt + ziehen =
  Ton im Stück verschieben, Rechtsklick = Quelle wählen / teilen, Strg+Z / Strg+Y
"""
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

from . import ff, branding as B, scrollframe as SF, theme as TH, warp as WP
from .player import MediaPlayer
from .preview import Preview

COL = dict(de="#2f6fd6", de2="#8fb6f0", en="#d63a3a", sil="#f2c230", skip="#8a8a8a")
CONF = dict(g="#4caf50", y="#f2c230", r="#d63a3a")
TEMPO_CLR = "#9c4dcc"
SNAP_S = 0.25          # Einrasten: leiseste Stelle in ±0,25 s
MIN_S = 0.04           # kürzestes Stück
WAVE_SPAN = 90.0       # Wellenformen im Detail und Bearbeiten der ganzen Spuren ab dieser Zoomstufe (Sekunden)
F8 = "DSSmall"          # benannte Schriften (theme.py) – wachsen mit Strg +
F9 = "DSNormal"
ALT_MASK = 0x20000 if sys.platform == "win32" else 0x0008
SHIFT_MASK = 0x0001
CTRL_MASK = 0x0004
FINE_MS_PER_PX = 0.001  # Feinziehen (Strg): 1 Bildpunkt Mausweg = 1 ms, egal wie weit gezoomt ist


def _wave(cv, x0, step, pk, mid, hh, color):
    """Wellenform als ein einziges Polygon (statt hunderter Striche – viel schneller)."""
    if len(pk) < 2:
        return
    top = []
    bot = []
    for j, p in enumerate(pk):
        x = x0 + j * step
        h = max(0.6, float(p) * hh)
        top += (x, mid - h)
        bot += (x, mid + h)
    pts = top
    for k in range(len(bot) - 2, -1, -2):
        pts += (bot[k], bot[k + 1])
    cv.create_polygon(pts, fill=color, outline="")


def fmt(t, ms=True):
    return ff.fmt_time(max(0.0, t), ms=ms)


# ---------------------------------------------------------------------------
# Vorschaubilder
# ---------------------------------------------------------------------------
class Thumbs:
    """Holt kleine Standbilder im Hintergrund (ffmpeg, neueste Anfragen zuerst)."""

    def __init__(self, video, off, tmpdir, width=96, tmap=None, sub="bilder"):
        self.video, self.off, self.w = video, off, width
        self.tmap = tmap                # Zeit der Zeitleiste -> Zeit dieser Datei (None = Bild fehlt)
        self.dir = os.path.join(tmpdir, sub)
        os.makedirs(self.dir, exist_ok=True)
        self.files = {}
        self.imgs = {}
        self.pending = []
        self.lock = threading.Lock()
        self.ev = threading.Event()
        self.done = queue.Queue()
        self.stop = False
        if video:
            threading.Thread(target=self._run, daemon=True).start()

    def get(self, key):
        """key = Zeit (gerundet). Liefert PhotoImage oder None (dann wird es geholt)."""
        if not self.video:
            return None
        if self.tmap is not None:
            t = self.tmap(key)
            if t is None:
                return None
            key = (key, round(t, 2))
        im = self.imgs.get(key)
        if im is not None:
            return im
        f = self.files.get(key)
        if f:
            try:
                im = tk.PhotoImage(file=f)
            except tk.TclError:
                im = None
            self.imgs[key] = im
            if len(self.imgs) > 600:
                for k in list(self.imgs)[:200]:
                    self.imgs.pop(k, None)
            return im
        with self.lock:
            if key not in self.pending and key not in self.files:
                self.pending.append(key)
                self.pending = self.pending[-40:]
        self.ev.set()
        return None

    def _run(self):
        n = 0
        while not self.stop:
            self.ev.wait(0.5)
            with self.lock:
                key = self.pending.pop() if self.pending else None
                if not self.pending:
                    self.ev.clear()
            if key is None:
                continue
            n += 1
            out = os.path.join(self.dir, f"b{self.w}_{n}.png")
            t = key[1] if isinstance(key, tuple) else key
            try:
                ff.run([ff.FFMPEG, "-v", "error", "-nostdin", "-y", "-ss", f"{max(0.0, t + self.off):.3f}",
                        "-i", self.video, "-map", "0:V:0", "-frames:v", "1", "-vf", f"scale={self.w}:-2", out],
                       check=False)
                ok = os.path.exists(out) and os.path.getsize(out) > 0
            except Exception:
                ok = False
            self.files[key] = out if ok else ""
            self.done.put(key)


# ---------------------------------------------------------------------------
# Schnittliste bearbeiten (ohne Fenster – testbar)
# ---------------------------------------------------------------------------
def boundaries(segs):
    return [segs[i]["a"] for i in range(1, len(segs))]


def _same(x, y):
    return (x["src"] == y["src"] and abs(x["a"] - y["a"]) < 1e-9 and abs(x["b"] - y["b"]) < 1e-9 and
            abs(x.get("d", 0.0) - y.get("d", 0.0)) < 1e-9 and abs(x.get("gain", 0.0) - y.get("gain", 0.0)) < 1e-9
            and abs(x.get("xf", 0.0) - y.get("xf", 0.0)) < 1e-9)


def diff_range(old, new):
    """Zeitbereich, in dem sich zwei Schnittlisten unterscheiden (None = gleich)."""
    n = min(len(old), len(new))
    i = 0
    while i < n and _same(old[i], new[i]):
        i += 1
    if i == len(old) == len(new):
        return None
    j = 0
    while j < n - i and _same(old[-1 - j], new[-1 - j]):
        j += 1
    ts = []
    for L in (old, new):
        mid = L[i:len(L) - j]
        if mid:
            ts += [mid[0]["a"], mid[-1]["b"]]
        if i > 0:
            ts.append(L[i - 1]["b"])
        if j > 0:
            ts.append(L[len(L) - j]["a"])
    return (min(ts), max(ts)) if ts else None


def merge_same(segs):
    """Gleiche Nachbarn zusammenfassen (gleiche Quelle und – bei Deutsch – gleicher Versatz)."""
    out = []
    for s in segs:
        if out and out[-1]["src"] == s["src"] and (s["src"] != "de" or abs(out[-1]["d"] - s["d"]) < 1e-6) \
                and not s.get("check") and not out[-1].get("check") and not s.get("split_in") \
                and out[-1].get("fc_skip") == s.get("fc_skip") and bool(out[-1].get("glitch")) == bool(s.get("glitch")) \
                and abs(out[-1].get("gain", 0.0) - s.get("gain", 0.0)) < 0.05:
            out[-1]["b"] = s["b"]
            continue
        out.append(s)
    return out


def neighbour_de(segs, i):
    """Nächstes deutsches Stück (zuerst links, dann rechts)."""
    for j in list(range(i - 1, -1, -1)) + list(range(i + 1, len(segs))):
        if segs[j]["src"] == "de":
            return segs[j]
    return None


def neighbour_d(segs, i):
    nb = neighbour_de(segs, i)
    return nb["d"] if nb else 0.0


def _make_de(s, segs, i):
    nb = neighbour_de(segs, i)
    s["d"] = s.get("orig_d", nb["d"] if nb else 0.0)
    if nb is not None:
        s.setdefault("run", nb.get("run"))
        s.setdefault("pid", nb.get("pid"))
    s.setdefault("bid", None)


def set_source(segs, i, src):
    s = dict(segs[i])
    if s["src"] == src:
        return segs
    if src == "de":
        _make_de(s, segs, i)
    if s["src"] == "de":
        s["orig_d"] = s["d"]
    s["src"] = src
    s["edited_src"] = True
    s["manual"] = True
    s.pop("check", None)
    s["xf"] = max(s.get("xf", 0.02), 0.03)
    out = list(segs)
    out[i] = s
    return merge_same(out)


def split_at(segs, t):
    for i, s in enumerate(segs):
        if s["a"] + MIN_S < t < s["b"] - MIN_S:
            l, r = dict(s, b=t), dict(s, a=t)
            r["xf"] = 0.02
            r["split_in"] = True       # von Hand geteilt: nicht gleich wieder zusammenfassen
            r.pop("moved_in", None)
            return segs[:i] + [l, r] + segs[i + 1:], i + 1
    return segs, None


def roll(segs, k, t):
    """Kante k (zwischen Stück k-1 und k) auf t legen; zu kurze Stücke verschwinden."""
    out = [dict(s) for s in segs]
    lo, hi = 0.0, out[-1]["b"]
    t = max(lo, min(hi, t))
    # nach links über mehrere Stücke hinweg
    while k - 1 >= 0 and t <= out[k - 1]["a"] + MIN_S and k - 1 > 0:
        out.pop(k - 1)
        k -= 1
    while k < len(out) and t >= out[k]["b"] - MIN_S and k < len(out) - 1:
        out.pop(k)
    if k <= 0 or k >= len(out):
        return out, None
    t = max(out[k - 1]["a"] + MIN_S, min(out[k]["b"] - MIN_S, t))
    out[k - 1]["b"] = out[k]["a"] = t
    out[k - 1]["manual"] = out[k]["manual"] = True
    out[k].pop("moved_in", None)
    return out, k


def small_refs_to_de(segs, limit=3.0):
    out, n = [dict(s) for s in segs], 0
    for i in range(len(out)):
        s = out[i]
        if s["src"] == "en" and s["b"] - s["a"] < limit and any(x["src"] == "de" for x in out):
            _make_de(s, out, i)
            s["src"] = "de"
            s["edited_src"] = s["manual"] = True
            s.pop("check", None)
            n += 1
    return merge_same(out), n


def stretch_only(segs, G_dur=None):
    """Notlösung „nur gedehnt“: die ganze Spur mit EINEM Versatz durchlaufen lassen (keine Schnitte).
    Versatz = der Wert, der zeitlich am meisten vorkommt. Nur wo die anzupassende Spur gar keinen Ton hat
    (Anfang/Ende), bleibt die Referenz."""
    des = [s for s in segs if s["src"] == "de"]
    if not des:
        return segs, None
    w = {}
    for s in des:
        k = round(s["d"], 3)
        w[k] = w.get(k, 0.0) + s["b"] - s["a"]
    d = max(w, key=w.get)
    E = segs[-1]["b"]
    base = max(des, key=lambda s: s["b"] - s["a"])
    a0 = max(0.0, -d)
    b0 = E if G_dur is None else max(a0, min(E, G_dur - d))
    out = []
    if a0 > MIN_S:
        out.append(dict(src="en", a=0.0, b=a0, d=0.0, xf=0.03, manual=True, edited_src=True))
    de = dict(src="de", a=a0 if a0 > MIN_S else 0.0, b=b0 if E - b0 > MIN_S else E, d=d, xf=0.03,
              run=base.get("run"), pid=base.get("pid"), bid=base.get("bid"), gain=base.get("gain", 0.0),
              manual=True, edited_src=True)
    out.append(de)
    if E - b0 > MIN_S:
        out.append(dict(src="en", a=b0, b=E, d=0.0, xf=0.03, manual=True, edited_src=True))
    return out, d


# ---------------------------------------------------------------------------
# Fenster
# ---------------------------------------------------------------------------
class EditorDialog(tk.Toplevel):
    def __init__(self, master, data):
        super().__init__(master)
        TH.init_fonts(self)             # benannte Schriften (falls das Fenster ohne Hauptfenster läuft)
        self.title(B.title("Kontrolle vor dem Schreiben"))
        B.set_icon(self)
        self.after(60, lambda: TH.title_bar(self))
        self.data = data
        self.job, self.res = data["job"], data["res"]
        self.rn, self.an = data.get("rn", "Referenz"), data.get("an", "Deutsch")
        self.E = self.res["E_dur"]
        # Tempo-Kurve (schwankendes Tempo) bekommt eine eigene Zeile unter „Sicherheit“
        self.tcurve = self.res.get("tempo_curve") or []
        if self.tcurve:
            self.Y = dict(self.Y, tempo=(268, 290), over=(298, 316), legend=(324, 374))
        # Fan-Cut: zweite Bildzeile mit dem Bild der Hauptfassung an derselben Stelle
        self.vm = data.get("video_m") or None
        if self.vm:
            self.Y = {k: ((a + 60, b + 60) if k not in ("ruler", "thumbs") else (a, b)) for k, (a, b) in
                      self.Y.items()}
            self.Y["mthumbs"] = (82, 136)
        self.segs = [dict(s) for s in data["segs"]]
        for s in self.segs:
            if s["src"] == "de":
                s.setdefault("orig_d", s["d"])
        self.base_d = {}
        self.checks = data.get("checks") or []
        self.undo, self.redo = [], []
        self.result = None
        self.sel = None
        self._shown = [dict(x) for x in self.segs]
        self.v0, self.v1 = 0.0, self.E
        self.drag = None
        self.audio_mode = tk.StringVar(value="dub")
        self._redraw_pending = False
        self._started = False           # Player läuft
        self._tour = None               # Schnelldurchlauf durch alle Übergänge
        self._requested = False         # erste Vorschau angefordert
        self._busy = 0
        self._thumb_new = 0.0
        self._rq, self._rdone = queue.Queue(), queue.Queue()
        threading.Thread(target=self._render_worker, daemon=True).start()
        vid = data.get("video") or {}
        self.video, self.voff = vid.get("path"), vid.get("off", 0.0)
        tmp = data.get("tmp") or os.path.join(os.path.expanduser("~"), "DubSync_tmp")
        self.tmp = tmp
        self.pv = Preview(self.job, data["ea"], data["da"], self.res, tmp)
        self.thumbs = Thumbs(self.video, self.voff, self.pv.dir, 96)
        self.mthumbs = Thumbs(self.vm["path"], self.vm["off"], self.pv.dir, 96, tmap=self._m_time,
                              sub="bilder_m") if self.vm else None
        self._build()
        self._small = SF.fit_window(self, 1420, 980, 1100, 760)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.pv.start()
        self.after(100, self._poll)
        self.after(50, self._first_sel)

    # ------------------------------------------------------------------ Aufbau
    def _build(self):
        col, why = self.data.get("ampel") or ("gelb", "")
        bg = {"grün": "#8bd17c", "gelb": "#f6d55c", "rot": "#ef8a80"}.get(col, "#f6d55c")
        ban = tk.Frame(self, bg=bg)
        ban.pack(fill="x")
        tk.Label(ban, text=f"{col.upper()} – {why}", bg=bg, font="DSBig", anchor="w", padx=10,
                 pady=5, justify="left", wraplength=1380).pack(fill="x")
        if any("Referenz-Ton" in x or "eingefügte" in x for x in self.data.get("different") or []):
            tk.Label(ban, text="Achtung: Die Fassungen sind sehr verschieden (" + ", ".join(self.data["different"]) +
                     ") – bitte besonders genau prüfen.", bg=bg, anchor="w", padx=10).pack(fill="x")

        # oberer Bereich scrollbar: auf kleinen Bildschirmen (z. B. 1280×720) bleiben Zeitleiste und die
        # Knöpfe „Übernehmen und schreiben“/„Abbrechen“ unten immer sichtbar
        self._topsf = SF.ScrollFrame(self)
        top = ttk.Frame(self._topsf.inner, padding=8)
        self._top = top
        pl = ttk.Frame(top)
        pl.pack(side="left", fill="y")
        self.vframe = tk.Frame(pl, width=560, height=315, bg="black")
        self.vframe.pack()
        self.vframe.pack_propagate(False)
        self.player = MediaPlayer(self.vframe, self.video, self.voff)
        top.bind("<Configure>", self._fit_video)
        ctl = ttk.Frame(pl, padding=(0, 6))
        ctl.pack(fill="x")
        for txt, cmd in (("|< Anfang", lambda: self.seek(0)), ("< 5 s", lambda: self.jump(-5)),
                         ("Play / Pause", self.toggle), ("5 s >", lambda: self.jump(5)),
                         ("Ende >|", lambda: self.seek(self.E - 5))):
            ttk.Button(ctl, text=txt, command=cmd).pack(side="left", padx=1)
        self.tlabel = ttk.Label(ctl, text="00:00:00.000", font="DSMono")
        self.tlabel.pack(side="left", padx=8)
        self.hear = ttk.Label(pl, text="", style="Accent.TLabel")
        ab = ttk.Frame(pl)
        ab.pack(fill="x")
        ttk.Label(ab, text="Ton hören:").pack(side="left")
        for v, t in (("dub", "Ergebnis [1]"), ("ref", f"{self.rn} – ganze Spur [2]"),
                     ("de", f"{self.an} – ganze Spur [3]")):
            ttk.Radiobutton(ab, text=t, value=v, variable=self.audio_mode, command=self._audio_changed) \
                .pack(side="left", padx=5)
        self.hear.pack(anchor="w", pady=(4, 0))
        ttk.Label(pl, text="Leertaste = Play/Pause · Pfeiltasten = 5 s · 1/2/3 oder Klick auf eine Zeile der "
                  "Timeline = diese Spur hören · Strg+Z/Y", style="Hint.TLabel", wraplength=560).pack(anchor="w")
        self.status = ttk.Label(pl, text="Vorschau wird erstellt …", style="Warn.TLabel")
        self.status.pack(anchor="w", pady=(6, 0))
        self.pnote = ttk.Label(pl, text="", style="Err.TLabel", wraplength=560)
        self.pnote.pack(anchor="w")

        rt = ttk.LabelFrame(top, text=" Ausgewähltes Stück ", padding=10)
        rt.pack(side="left", fill="both", expand=True, padx=(10, 0))
        self.info = ttk.Label(rt, text="", justify="left", font=F9)
        self.info.pack(anchor="w")
        ttk.Separator(rt).pack(fill="x", pady=8)
        ttk.Label(rt, text="Für dieses Stück verwenden:").pack(anchor="w")
        self.srcvar = tk.StringVar(value="")
        self.src_btns = {}
        for v, t in (("de", f"{self.an}"), ("en", f"{self.rn}-Ton"), ("sil", "Stille")):
            b = ttk.Radiobutton(rt, text=t, value=v, variable=self.srcvar, command=self._src_radio)
            b.pack(anchor="w", padx=10)
            self.src_btns[v] = b
        gf = ttk.Frame(rt)
        gf.pack(anchor="w", pady=(8, 0))
        ttk.Label(gf, text="Lautstärke-Korrektur dieses Stücks:").pack(side="left")
        for txt, dv in (("−3 dB", -3), ("−1 dB", -1), ("+1 dB", 1), ("+3 dB", 3)):
            ttk.Button(gf, text=txt, width=6, command=lambda dv=dv: self.change_gain(dv)).pack(side="left", padx=1)
        self.gainlbl = ttk.Label(gf, text="", width=18)
        self.gainlbl.pack(side="left", padx=6)
        self.chkf = ttk.Frame(rt)
        self.chkf.pack(anchor="w", fill="x", pady=(6, 0))
        bb = ttk.Frame(rt)
        bb.pack(anchor="w", pady=8)
        ttk.Button(bb, text="Stück abspielen", command=self.play_sel).pack(side="left")
        ttk.Button(bb, text="< vorherige Stelle", command=lambda: self.goto_next(-1)).pack(side="left", padx=4)
        ttk.Button(bb, text="nächste Stelle >", command=lambda: self.goto_next(1)).pack(side="left")
        ttk.Separator(rt).pack(fill="x", pady=6)
        ttk.Button(rt, text=f"Alle kleinen {self.rn}-Stücke (unter 3 s) auf {self.an}",
                   command=self.small_refs).pack(anchor="w")
        ttk.Button(rt, text="Pegel an allen Übergängen angleichen", command=self.fix_levels).pack(anchor="w",
                                                                                               pady=(4, 0))
        ttk.Button(rt, text="Ganze Spur nur gedehnt verwenden (keine Schnitte)",
                   command=self.use_stretch_only).pack(anchor="w", pady=(4, 0))
        ttk.Label(rt, text="„Stelle“ = alles, was nicht einfach durchläuft (Referenz, Stille, gedehnt, Prüfpunkt).",
                  style="Hint.TLabel", wraplength=600).pack(anchor="w", pady=(8, 0))

        tlf = ttk.LabelFrame(self, text=" Timeline – Mausrad = zoomen · ziehen = verschieben · Klick = hinspringen · "
                                        "Kante ziehen = Stück länger/kürzer · Umschalt+ziehen = Ton im Stück "
                                        "verschieben · Strg = fein (1 ms) · Alt = ohne Einrasten · Rechtsklick = Quelle / teilen · S = am Zeiger teilen ",
                             padding=4)
        self._tlf = tlf
        self.cv = tk.Canvas(tlf, height=(380 if self.tcurve else 356) + (60 if self.vm else 0),
                            highlightthickness=1)
        TH.register(self.cv, background="bg", highlightbackground="border")
        TH.on_change(self._theme_changed)
        self.cv.pack(fill="x")
        self.cv.bind("<Configure>", lambda e: self.redraw())
        self.cv.bind("<ButtonPress-1>", self._press)
        self.cv.bind("<B1-Motion>", self._motion)
        self.cv.bind("<ButtonRelease-1>", self._release)
        self.cv.bind("<Motion>", self._hover)
        self.cv.bind("<Button-3>", self._menu)
        self.cv.bind("<MouseWheel>", lambda e: self._zoom(e, 1 if e.delta > 0 else -1))
        self.cv.bind("<Button-4>", lambda e: self._zoom(e, 1))
        self.cv.bind("<Button-5>", lambda e: self._zoom(e, -1))

        ft = ttk.Frame(self, padding=8)
        ft.pack(side="bottom", fill="x")
        tlf.pack(side="bottom", fill="x", padx=8)
        top.pack(fill="both", expand=True)
        self._topsf.pack(fill="both", expand=True)
        ttk.Label(ft, text="Zoom:").pack(side="left")
        for txt, span in (("Ganzer Film", None), ("10 Minuten", 600), ("1 Minute", 60), ("10 Sekunden", 10)):
            ttk.Button(ft, text=txt, command=lambda s=span: self.zoom_to(s)).pack(side="left", padx=2)
        self.tour_btn = ttk.Button(ft, text="▶ Alle Übergänge anhören", command=self.tour_toggle)
        self.tour_btn.pack(side="left", padx=(16, 2))
        ttk.Button(ft, text="Rückgängig", command=self.do_undo).pack(side="left", padx=(16, 2))
        ttk.Button(ft, text="Wiederholen", command=self.do_redo).pack(side="left")
        self.chg = ttk.Label(ft, text="", style="Hint.TLabel")
        self.chg.pack(side="left", padx=12)
        ttk.Button(ft, text="Abbrechen", command=self.cancel).pack(side="right")
        ttk.Button(ft, text="Übernehmen und schreiben", command=self.ok).pack(side="right", padx=6)
        ttk.Button(ft, text="Speichern und später weitermachen", command=self.pause).pack(side="right", padx=6)

        for k, f in (("<space>", lambda e: self.toggle()), ("<Left>", lambda e: self.jump(-5)),
                     ("<Right>", lambda e: self.jump(5)), ("1", lambda e: self._set_audio("dub")),
                     ("2", lambda e: self._set_audio("ref")), ("3", lambda e: self._set_audio("de")),
                     ("<Control-z>", lambda e: self.do_undo()), ("<Control-y>", lambda e: self.do_redo()),
                     ("n", lambda e: self.tour_next()), ("m", lambda e: self.tour_mark()),
                     ("s", lambda e: self.split(self._p().time())), ("S", lambda e: self.split(self._p().time())),
                     ("<Escape>", lambda e: self.tour_stop())):
            self.bind(k, f)

    # ------------------------------------------------------------------ Zeit/Koordinaten
    X0 = 96

    def W(self):
        return max(200, self.cv.winfo_width() - 4)

    def t2x(self, t):
        return self.X0 + (t - self.v0) / (self.v1 - self.v0) * (self.W() - self.X0 - 8)

    def x2t(self, x):
        return self.v0 + (x - self.X0) / (self.W() - self.X0 - 8) * (self.v1 - self.v0)

    def _theme_changed(self):
        """Darstellung oder Schriftgröße umgestellt: Timeline neu zeichnen, Titelleiste anpassen."""
        try:
            if self.winfo_exists():
                TH.title_bar(self)
                self.redraw()
        except tk.TclError:
            pass

    def _fit_video(self, e=None):
        """Bild so groß wie möglich (bis 1280 Pixel breit), rechts bleibt Platz für die Stück-Angaben."""
        top = self._top
        W, H = top.winfo_width(), self._topsf.cv.winfo_height()
        if W < 50 or H < 50:
            return
        below = 190                                    # Knöpfe und Hinweise unter dem Bild
        w = min(1280, W - 560, (H - below) * 16 / 9)
        w = int(max(400, w))
        h = int(max(225, min(H - below, w * 9 / 16)))
        if (w, h) != getattr(self, "_vsize", None):
            self._vsize = (w, h)
            self.vframe.config(width=w, height=h)

    def _m_time(self, t):
        """Zeit der Zeitleiste -> Zeit der Hauptfassung (Tonspur), None in Stellen nur aus der Ergänzung."""
        for s in self.segs:
            if s["a"] <= t < s["b"]:
                if s["src"] != "de":
                    tm = s.get("fc_dup_m")
                    if s.get("fc_skip") == "doppelt" and tm is not None:     # schon in der Hauptfassung
                        try:
                            return float(WP.de_raw(self.res, tm + (t - (s["a"] + s["b"]) / 2)))
                        except Exception:      # noqa: BLE001
                            return None
                    return None
                return float(WP.de_raw(self.res, t + s["d"]))
        return None

    # Spuren (y-Bereiche)
    Y = dict(ruler=(0, 18), thumbs=(22, 76), result=(84, 150), de=(162, 198), en=(206, 242), conf=(250, 262),
             over=(274, 292), legend=(300, 350))

    # ------------------------------------------------------------------ Player
    def _audio_path(self):
        return self.pv.path(self.audio_mode.get())

    def _aoff(self):
        """Versatz der Ton-Datei: bei „deutsche ganze Spur“ der Versatz, der in dieser Zeile gezeigt wird."""
        return self._lane_d() if self.audio_mode.get() == "de" else 0.0

    def _set_audio(self, m, t=None):
        self.audio_mode.set(m)
        self._audio_changed(t)

    def _audio_changed(self, t=None):
        if not self._started:
            return
        m = self.audio_mode.get()
        self.hear.config(text={"dub": "Du hörst: Ergebnis", "ref": f"Du hörst: nur {self.rn}",
                               "de": f"Du hörst: nur {self.an} (Versatz {self._aoff():+.3f} s)"}[m])
        p = self._p()
        t = p.time() if t is None else t
        self.player.load(self._audio_path(), t, self.player.playing(), self._aoff())
        self.redraw()

    def _p(self):
        return self.player

    def toggle(self):
        if self.pv.ready:
            self._p().toggle()

    def seek(self, t):
        self._p().seek(max(0.0, min(self.E - 0.1, t)))
        self._update_time(t)

    def jump(self, dt):
        self.seek(self._p().time() + dt)

    def play_sel(self):
        if self.sel is None:
            return
        s = self.segs[self.sel]
        self.seek(max(0.0, s["a"] - 1.0))
        self._p().play()

    # ------------------------------------------------------------------ Hauptschleife
    def _render_worker(self):
        """Setzt die Vorschau im Hintergrund zusammen – das Fenster bleibt bedienbar.
        Mehrere Aufträge hintereinander werden zu einem zusammengefasst."""
        while True:
            job = self._rq.get()
            if job is None:
                return
            segs, r0, r1, pa = job
            n = 1
            while True:
                try:
                    j2 = self._rq.get_nowait()
                except queue.Empty:
                    break
                if j2 is None:
                    return
                segs, r0, r1 = j2[0], min(r0, j2[1]), max(r1, j2[2])
                pa = j2[3] if j2[3] is not None else pa
                n += 1
            try:
                self.pv.render(segs, r0, r1)
                self._rdone.put(("ok", r0, r1, pa, n))
            except Exception as e:      # noqa: BLE001
                self._rdone.put(("err", str(e), 0, None, n))

    def _request_render(self, r0, r1, play_after=None):
        self._rq.put(([dict(x) for x in self.segs], max(0.0, r0), min(self.E, r1), play_after))
        self._busy += 1
        self.status.config(text="Vorschau wird aktualisiert …", style="Warn.TLabel")

    def _poll(self):
        if not self.winfo_exists():
            return
        if not self.pv.ready:
            if self.pv.error:
                self.status.config(text="Vorschau nicht möglich: " + self.pv.error, style="Err.TLabel")
            else:
                self.status.config(text=f"Vorschau wird erstellt … {self.pv.progress() * 100:.0f} %")
        elif not self._requested:
            self._requested = True
            self._request_render(0.0, self.E)
            self.redraw()
        while True:                       # fertige Vorschau-Aufträge
            try:
                kind, r0, r1, pa, n = self._rdone.get_nowait()
            except queue.Empty:
                break
            self._busy = max(0, self._busy - n)
            if kind == "err":
                self.status.config(text="Vorschau-Fehler: " + r0, style="Err.TLabel")
                continue
            if not self._started:
                self._started = True
                self._audio_changed(self.segs[self.sel]["a"] if self.sel is not None else 0.0)
            elif pa is not None:              # nach dem Ziehen: Kante anspielen
                self._set_audio("dub", pa)
                self._p().play()
            if not self._busy:
                self.status.config(text="Vorschau bereit.", style="Ok.TLabel")
        if self._thumb_new is None:
            self._thumb_new = 0.0
        for th in (self.thumbs, self.mthumbs):
            while th is not None:
                try:
                    th.done.get_nowait()
                    if not self._thumb_new:
                        self._thumb_new = time.time()
                except queue.Empty:
                    break
        if self._thumb_new and time.time() - self._thumb_new > 0.3 and self.drag is None:
            self._thumb_new = 0.0             # neue Vorschaubilder gesammelt einbauen
            self.redraw()
        note = self.player.status()
        if note != getattr(self, "_pnote_txt", None):
            self._pnote_txt = note
            self.pnote.config(text=note)
        if self._tour is not None and self._p().playing() and self._p().time() >= self._tour["end"]:
            self.tour_next()
        self._update_time(self._p().time())
        self.after(100, self._poll)

    def _update_time(self, t):
        self.tlabel.config(text=f"{fmt(t)} / {fmt(self.E, ms=False)}")
        x = self.t2x(t)
        self.cv.delete("head")
        if self.v0 <= t <= self.v1:
            self.cv.create_line(x, 18, x, self.Y["conf"][1], fill=TH.c("head"), width=2, tags="head")
            self.cv.create_polygon(x - 6, 18, x + 6, 18, x, 26, fill=TH.c("head"), tags="head")
        prev = getattr(self, "_prev_t", None)
        self._prev_t = t
        # beim Abspielen mitlaufen – nur wenn der Abspielkopf gerade aus dem Bild gelaufen ist
        if self._p().playing() and self.drag is None and prev is not None and \
                self.v0 <= prev <= self.v1 and t > self.v1 and t - prev < 2.0:
            span = self.v1 - self.v0
            self.v0 = max(0.0, min(self.E - span, t - span * 0.1))
            self.v1 = self.v0 + span
            self.redraw()

    # ------------------------------------------------------------------ Zeichnen
    def redraw(self):
        if not self._redraw_pending:            # höchstens ca. 30-mal pro Sekunde
            self._redraw_pending = True
            self.after(30, self._draw)

    def _kind(self, s):
        if s["src"] != "de" and s.get("fc_skip") and getattr(self.job, "fancut", False):
            return "skip"
        if s["src"] == "de":
            moved = s.get("manual") or s.get("check") is not None or \
                abs(s["d"] - s.get("orig_d", s["d"])) > 1e-6 or s.get("reorder")
            return "de2" if moved else "de"
        return s["src"]

    def _conf(self, s):
        if s.get("check") is not None or s.get("video_bad"):
            return "r"
        vm = s.get("vmatch")
        if s["src"] == "de":
            if vm is not None and vm < 0.4:
                return "r"
            if vm is not None and vm < 0.6:
                return "y"
            return "g"
        if s.get("flag"):
            return "r"
        if s["src"] == "sil" or s.get("glitch") or s.get("tc_unsure"):
            return "y"
        return "g"

    def _draw(self):
        self._redraw_pending = False
        cv = self.cv
        cv.delete("all")
        W, X0 = self.W(), self.X0
        v0, v1 = self.v0, self.v1
        span = v1 - v0
        Y = self.Y
        # Lineal
        cv.create_rectangle(0, 0, W + 4, 18, fill=TH.c("ruler"), outline="")
        steps = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600]
        step = next((s for s in steps if span / s <= 14), 3600)
        t = (int(v0 / step) + 1) * step
        while t < v1:
            x = self.t2x(t)
            cv.create_line(x, 12, x, 18, fill=TH.c("tick"))
            cv.create_text(x, 7, text=fmt(t, ms=step < 1)[:-4] if step < 1 else fmt(t, ms=False), font=F8,
                           fill=TH.c("ruler_txt"))
            t += step
        labels = dict(thumbs="Bilder", result="Ergebnis", de=f"{self.an}\n(ganze Spur)",
                      en=f"{self.rn}\n(ganze Spur)", conf="Sicherheit", over="Ganzer Film")
        if self.vm:
            labels["thumbs"] = f"Bild\n{self.rn}"
            labels["mthumbs"] = f"Bild\n{self.an}"
        if self.tcurve:
            labels["tempo"] = "Tempo"
        for k, txt in labels.items():
            a, b = Y[k]
            cv.create_text(6, (a + b) / 2, text=txt, anchor="w", font=F8, fill=TH.c("label"))
        # Vorschaubilder
        a, b = Y["thumbs"]
        n = max(1, int((W - X0) / 96))
        dt = span / n
        q = 10 ** max(-1, int(f"{dt:e}".split("e")[1]))        # Rundung passend zum Zoom
        for k in range(n):
            tc = v0 + (k + 0.5) * dt
            key = round(round(tc / q) * q, 2)
            im = self.thumbs.get(key) if self.video else None
            x = X0 + k * (W - X0 - 8) / n
            if im is not None:
                cv.create_image(x, a, image=im, anchor="nw")
            else:
                cv.create_rectangle(x + 1, a, x + 94, b, fill=TH.c("thumb"), outline="")
            if self.mthumbs is not None:
                ma, mb = Y["mthumbs"]
                imm = self.mthumbs.get(key)
                if imm is not None:
                    cv.create_image(x, ma, image=imm, anchor="nw")
                elif self._m_time(key) is None:
                    sk = next((q.get("fc_skip") for q in self.segs if q["a"] <= key < q["b"]), None)
                    cv.create_rectangle(x + 1, ma, x + 94, mb, fill=TH.c("thumb"), outline="")
                    cv.create_text(x + 47, (ma + mb) / 2, font=F8, fill=TH.c("hint"), justify="center",
                                   text="fehlt –\nwird eingesetzt" if not sk else "wird nicht\neingesetzt")
                else:
                    cv.create_rectangle(x + 1, ma, x + 94, mb, fill=TH.c("thumb"), outline="")
        # Ergebnis
        a, b = Y["result"]
        show_wave = span <= WAVE_SPAN and self.pv.ready
        for i, s in enumerate(self.segs):
            if s["b"] < v0 or s["a"] > v1:
                continue
            x0, x1 = max(X0, self.t2x(s["a"])), min(W - 8, self.t2x(s["b"]))
            k = self._kind(s)
            cv.create_rectangle(x0, a, x1, b, fill=COL[k], outline=TH.c("seg_line"), width=1)
            if show_wave and s["src"] != "sil" and x1 - x0 > 3:
                pk = self.pv.peaks(s["src"], self.x2t(x0), self.x2t(x1), int((x1 - x0) / 2), s.get("d", 0.0))
                mid, hh = (a + b) / 2, (b - a) / 2 - 3
                clr = "#2f6fd6" if k == "de2" else "#ffffff"
                _wave(cv, x0, 2, pk, mid, hh, clr)
            if s.get("check") is not None and x1 - x0 > 50:
                cv.create_text((x0 + x1) / 2, a + 9, text="Prüfpunkt", fill="white", font="DSSmallBold")
            if k == "skip" and x1 - x0 > 70:
                cv.create_text((x0 + x1) / 2, b - 9, fill="white", font="DSSmallBold",
                               text={"doppelt": "doppelt – nicht einsetzen", "kurz": "zu kurz – nicht einsetzen"}
                               .get(s.get("fc_skip"), "nicht einsetzen"))
            if span <= 600 and x1 - x0 > 14:
                for xe in (x0 + 2, x1 - 6):
                    cv.create_rectangle(xe, a + 22, xe + 4, b - 22, fill="white", outline=TH.c("gain_line"))
        for i in range(1, len(self.segs)):
            t = self.segs[i]["a"]
            if v0 <= t <= v1:
                x = self.t2x(t)
                cv.create_polygon(x - 5, a - 6, x + 5, a - 6, x, a, fill=TH.c("mark"))
                if self.segs[i].get("flag"):
                    cv.create_text(x - 8, a - 8, text="⚑", fill="#e07000", anchor="e", font="DSHead")
                j = self._jump(i) if span <= 1800 else None
                if j is not None and abs(j) >= 8:            # hörbarer Pegelsprung
                    cv.create_text(x + 8, a - 8, text=f"Sprung {j:+.0f} dB", fill=TH.c("err"), anchor="w",
                                   font="DSSmallBold")
        if self.sel is not None and self.sel < len(self.segs):
            s = self.segs[self.sel]
            cv.create_rectangle(max(X0 - 2, self.t2x(s["a"])), a - 2, min(W - 6, self.t2x(s["b"])), b + 2,
                                outline=TH.c("frame"), width=3)
        # ganze Spuren: weit draußen eine Übersicht, hineingezoomt zum Bearbeiten
        if not show_wave:
            self._draw_lanes_overview(cv, W, X0, v0, v1)
        else:
            ref_d = self._lane_d()
            for lane, which, clr in (("de", "de", COL["de"]), ("en", "en", COL["en"])):
                a, b = Y[lane]
                cv.create_rectangle(X0, a, W - 8, b, fill=TH.c("lane"), outline=TH.c("lane_line"))
                d = ref_d if which == "de" else 0.0
                npx = int((W - 8 - X0) / 3)
                pk = self.pv.peaks(which, v0, v1, npx, d)
                used = [(s["a"], s["b"]) for s in self.segs if s["src"] == which and
                        (which == "en" or abs(s["d"] - d) < 1e-6)]
                mid, hh = (a + b) / 2, (b - a) / 2 - 2
                _wave(cv, X0, 3, pk, mid, hh, TH.c("wave"))
                for u0, u1 in used:
                    j0 = max(0, int((self.t2x(u0) - X0) / 3))
                    j1 = min(len(pk), int((self.t2x(u1) - X0) / 3) + 1)
                    if j1 - j0 >= 2:
                        _wave(cv, X0 + j0 * 3, 3, pk[j0:j1], mid, hh, clr)
                if self.audio_mode.get() == ("de" if which == "de" else "ref"):
                    cv.create_rectangle(X0 - 2, a - 2, W - 6, b + 2, outline=TH.c("accent"), width=2, dash=(4, 2))
                for u0, u1 in used:
                    if u1 > v0 and u0 < v1:
                        cv.create_rectangle(max(X0, self.t2x(u0)), a, min(W - 8, self.t2x(u1)), b, outline=clr,
                                            width=2)
            if self.drag and self.drag.get("reveal"):
                r0, r1 = self.drag["reveal"]
                a, b = Y["de"]
                cv.create_rectangle(self.t2x(min(r0, r1)), a - 1, self.t2x(max(r0, r1)), b + 1, outline="#e6b800",
                                    width=3)
        # Sicherheit
        a, b = Y["conf"]
        for s in self.segs:
            if s["b"] < v0 or s["a"] > v1:
                continue
            cv.create_rectangle(max(X0, self.t2x(s["a"])), a, min(W - 8, self.t2x(s["b"])), b,
                                fill=CONF[self._conf(s)], outline="")
        # Maximale Genauigkeit: Sicherheit je Sekunde (nachgemessen) in den Stücken der anzupassenden Spur
        fine = self.res.get("confidence")
        if fine:
            lv = {2: "g", 1: "y", 0: "r"}
            for s in self.segs:
                if s["src"] != "de" or s["b"] < v0 or s["a"] > v1 or self._conf(s) == "r":
                    continue
                for c0, c1, l_ in fine:
                    x0_, x1_ = max(c0, s["a"], v0), min(c1, s["b"], v1)
                    if x1_ > x0_ and l_ in lv:
                        cv.create_rectangle(max(X0, self.t2x(x0_)), a, min(W - 8, self.t2x(x1_)), b,
                                            fill=CONF[lv[l_]], outline="")
        # Tempo-Kurve
        if self.tcurve:
            self._draw_tempo(cv, W, X0, v0, v1)
        # Übersicht
        a, b = Y["over"]
        fx = lambda t: X0 + t / self.E * (W - 8 - X0)      # noqa: E731
        for s in self.segs:
            if fx(s["b"]) - fx(s["a"]) >= 0.3 or s["src"] != "de":
                cv.create_rectangle(fx(s["a"]), a, max(fx(s["a"]) + 1, fx(s["b"])), b, fill=COL[self._kind(s)],
                                    outline="")
        cv.create_rectangle(fx(v0), a - 3, max(fx(v0) + 3, fx(v1)), b + 3, outline=TH.c("frame"), width=2)
        # Legende
        lx, ly = X0, Y["legend"][0] + 8
        leg = [("de", self.an), ("de2", f"{self.an}, gedehnt/verschoben/geändert"), ("en", self.rn),
               ("sil", "Stille")]
        if getattr(self.job, "fancut", False):
            leg = [("de", self.an), ("de2", f"{self.an}, verschoben/geändert"), ("en", f"{self.rn} (wird eingesetzt)"),
                   ("skip", "wird nicht eingesetzt")]
        for k, txt in leg:
            cv.create_rectangle(lx, ly - 6, lx + 16, ly + 6, fill=COL[k], outline="")
            cv.create_text(lx + 21, ly, text=txt, anchor="w", font=F8, fill=TH.c("fg"))
            lx += 40 + 7 * len(txt)
        cv.create_polygon(lx, ly - 5, lx + 10, ly - 5, lx + 5, ly + 3, fill=TH.c("mark"))
        cv.create_text(lx + 16, ly, text="Übergang", anchor="w", font=F8, fill=TH.c("fg"))
        lx += 90
        if self.tcurve:
            cv.create_line(lx, ly, lx + 16, ly - 4, fill=TEMPO_CLR, width=2)
            cv.create_text(lx + 21, ly, text="Tempo-Kurve", anchor="w", font=F8, fill=TH.c("fg"))
            lx += 105
        for c, txt in (("g", "sicher"), ("y", "mittel"),
                       ("r", "unsicher / nicht messbar" if self.res.get("confidence") else "unsicher")):
            cv.create_rectangle(lx, ly - 6, lx + 16, ly + 6, fill=CONF[c], outline="")
            cv.create_text(lx + 21, ly, text=txt, anchor="w", font=F8, fill=TH.c("fg"))
            lx += 80
        if self.drag and self.drag.get("tip"):
            x, txt = self.drag["tip"]
            it = cv.create_text(min(W - 300, x + 12), Y["result"][0] - 12, text=txt, anchor="w",
                                font="DSNormalBold", fill=TH.c("fg"))
            bx = cv.bbox(it)
            r = cv.create_rectangle(bx[0] - 4, bx[1] - 2, bx[2] + 4, bx[3] + 2, fill=TH.c("tip"), outline=TH.c("tip_line"))
            cv.tag_lower(r, it)
        self._update_time(self._p().time())

    def _draw_tempo(self, cv, W, X0, v0, v1):
        """Tempo der anzupassenden Fassung (wie viel schneller als die Referenz) als Linie."""
        a, b = self.Y["tempo"]
        cv.create_rectangle(X0, a, W - 8, b, fill=TH.c("lane"), outline=TH.c("lane_line"))
        ks = [k for _, k in self.tcurve]
        lo, hi = min(ks), max(ks)
        if hi - lo < 0.002:
            lo, hi = lo - 0.001, hi + 0.001
        yk = lambda k: b - 3 - (k - lo) / (hi - lo) * (b - a - 6)      # noqa: E731
        if lo < 1.0 < hi:                                             # Normaltempo gestrichelt
            cv.create_line(X0, yk(1.0), W - 8, yk(1.0), fill=TH.c("lane_line"), dash=(3, 3))
        pts = []
        step = max(1, int(len(self.tcurve) / max(1, (W - X0) / 2) * (v1 - v0) / max(1e-9, self.E)))
        for t, k in self.tcurve[::step]:
            if v0 - 2 <= t <= v1 + 2:
                pts += [min(W - 8, max(X0, self.t2x(t))), yk(k)]
        if len(pts) >= 4:
            cv.create_line(*pts, fill=TEMPO_CLR, width=2)
        it = cv.create_text(X0 + 6, (a + b) / 2, text=f"{lo:.3f}–{hi:.3f}".replace(".", ","), anchor="w",
                            font=F8, fill=TH.c("label"))
        bx = cv.bbox(it)
        r = cv.create_rectangle(bx[0] - 2, bx[1], bx[2] + 2, bx[3], fill=TH.c("lane"), outline="")
        cv.tag_lower(r, it)

    def _draw_lanes_overview(self, cv, W, X0, v0, v1):
        """Übersicht der beiden ganzen Spuren bei großem Zoom: Lautstärkeverlauf, farbig wo sie im Ergebnis
        verwendet werden. Die deutsche Spur zeigt jedes Stück dort, wo es im Ergebnis landet."""
        Y = self.Y
        step = 3
        npx = max(2, int((W - 8 - X0) / step))
        for lane in ("de", "en"):
            a, b = Y[lane]
            cv.create_rectangle(X0, a, W - 8, b, fill=TH.c("lane"), outline=TH.c("lane_line"))
            if not self.pv.ready:
                continue
            mid, hh = (a + b) / 2, (b - a) / 2 - 2
            if lane == "en":
                pk = self.pv.peaks("en", v0, v1, npx)
                _wave(cv, X0, step, pk, mid, hh, TH.c("wave"))
                for s in self.segs:
                    if s["src"] != "en" or s["b"] < v0 or s["a"] > v1:
                        continue
                    j0 = max(0, int((self.t2x(s["a"]) - X0) / step))
                    j1 = min(len(pk), int((self.t2x(s["b"]) - X0) / step) + 1)
                    if j1 - j0 >= 2:
                        _wave(cv, X0 + j0 * step, step, pk[j0:j1], mid, hh, COL["en"])
                    else:
                        x = self.t2x(s["a"])
                        cv.create_line(x, a + 2, x, b - 2, fill=COL["en"], width=2)
            else:
                for s in self.segs:
                    if s["b"] < v0 or s["a"] > v1:
                        continue
                    x0, x1 = max(X0, self.t2x(s["a"])), min(W - 8, self.t2x(s["b"]))
                    if s["src"] != "de":
                        cv.create_rectangle(x0, a + 1, x1, b - 1, fill=TH.c("pale_en") if s["src"] == "en" else TH.c("pale_sil"),
                                            outline="")
                        continue
                    n = int((x1 - x0) / step)
                    if n >= 2:
                        pk = self.pv.peaks("de", self.x2t(x0), self.x2t(x1), n, s["d"])
                        _wave(cv, x0, step, pk, mid, hh, COL[self._kind(s)])
                    else:
                        cv.create_line(x0, mid - 2, x0, mid + 2, fill=COL["de"])
        if self.pv.ready:
            cv.create_text(W - 12, Y["de"][0] - 1, anchor="se", font=F8, fill=TH.c("hint"),
                           text="Übersicht – zum Bearbeiten der ganzen Spuren hineinzoomen (Mausrad, unter 1½ Minuten)")
            m = self.audio_mode.get()
            if m in ("de", "ref"):
                a, b = Y["de" if m == "de" else "en"]
                cv.create_rectangle(X0 - 2, a - 2, W - 6, b + 2, outline=TH.c("accent"), width=2, dash=(4, 2))
        else:
            cv.create_text((X0 + W) / 2, (Y["de"][0] + Y["en"][1]) / 2, font=F8, fill=TH.c("hint2"),
                           text="Spuren werden vorbereitet …")

    def _lane_d(self):
        """Welcher Versatz in der Spur „ganze deutsche Spur“ gezeigt wird."""
        if self.drag and self.drag.get("lane_d") is not None:
            return self.drag["lane_d"]
        if self.v1 - self.v0 > WAVE_SPAN:              # Übersicht: Versatz des Stücks an der Abspielstelle
            t = self._ov_t if getattr(self, "_ov_t", None) is not None else self._p().time()
            i = self._seg_at(t)
            return neighbour_d(self.segs, i) if self.segs[i]["src"] != "de" else self.segs[i]["d"]
        if self.sel is not None and self.sel < len(self.segs):
            s = self.segs[self.sel]
            if s["src"] == "de" and s["b"] > self.v0 and s["a"] < self.v1:
                return s["d"]
        mid = (self.v0 + self.v1) / 2
        i = self._seg_at(mid)
        return neighbour_d(self.segs, i) if self.segs[i]["src"] != "de" else self.segs[i]["d"]

    # ------------------------------------------------------------------ Auswahl / Info
    def _seg_at(self, t):
        for i, s in enumerate(self.segs):
            if s["a"] <= t < s["b"]:
                return i
        return len(self.segs) - 1

    def _first_sel(self):
        i = next((i for i, s in enumerate(self.segs) if self._interesting(s)), 0)
        self.select(i, center=False)

    def _interesting(self, s):
        return (s["src"] != "de" or self._kind(s) == "de2" or s.get("tc_moved") is not None or s.get("flag")
                or s.get("tc_unsure"))

    def select(self, i, center=True):
        if not self.segs:
            return
        self.sel = max(0, min(len(self.segs) - 1, i))
        s = self.segs[self.sel]
        if center and not (self.v0 <= s["a"] <= self.v1 and self.v0 <= s["b"] <= self.v1):
            span = max(self.v1 - self.v0, (s["b"] - s["a"]) * 1.6)
            c = (s["a"] + s["b"]) / 2
            self.v0 = max(0.0, min(self.E - span, c - span / 2))
            self.v1 = min(self.E, self.v0 + span)
        self._show_info()
        self.redraw()

    def _show_info(self):
        s = self.segs[self.sel]
        names = dict(de=self.an, en=f"{self.rn} (Referenz)", sil="Stille")
        L = s["b"] - s["a"]
        lines = [f"Zeit im Film:      {fmt(s['a'])} – {fmt(s['b'])}  ({L:.2f} s)",
                 f"Jetzt verwendet:   {names[s['src']]}" + ("  (von Hand geändert)" if s.get("manual") else "")]
        if s["src"] == "de":
            lines.append(f"{self.an}-Quelle:     {fmt(s['a'] + s['d'])} – {fmt(s['b'] + s['d'])}  "
                         f"(Versatz {s['d']:+.3f} s)")
            lines.append("Tempo:             " + self._tempo_txt(s))
            if abs(s["d"] - s.get("orig_d", s["d"])) > 1e-6:
                lines.append(f"Verschoben:        von Hand um {(s.get('orig_d', s['d']) - s['d']) * 1000:+.0f} ms "
                             "(nur verschoben, nicht gedehnt)")
            if self._kind(s) == "de2":
                lines.append("Hellblau, weil:    " + "; ".join(self._light_why(s)))
        for nm, k in (("Übergang Anfang:  ", self.sel), ("Übergang Ende:    ", self.sel + 1)):
            r = self._trans_reason(k)
            if r:
                lines.append(nm + " " + r)
        why = []
        if s.get("check") is not None:
            c = next((c for c in self.checks if c["id"] == s["check"]), None)
            if c:
                why.append(f"Prüfpunkt: {c['title']}")
        if s.get("rescue_at") is not None:
            why.append(f"Übergang bei {fmt(s['rescue_at'])}: {self.an} behalten statt {self.rn} (Szene vorhanden)")
        if s.get("glitch"):
            why.append("hier fehlt ein Stück in der anzupassenden Fassung")
        if s.get("flag"):
            why.append("von dir im Schnelldurchlauf markiert")
        if s.get("tc_unsure"):
            why.append(f"Übergang unklar: {self.an} ist hier hörbar, das Bild ist nicht eindeutig – bitte anhören")
        if s.get("tc_moved") is not None:
            why.append(f"Übergangsprüfung: Wechsel um {s['tc_moved']:+.2f} s verlegt – die Szene läuft in der "
                       f"{self.an}-Fassung weiter")
        if s.get("fc_skip") == "doppelt" and getattr(self.job, "fancut", False):
            tm = s.get("fc_dup_m")
            why.append(f"Stelle kommt laut Bild schon in der {self.an} vor" +
                       (f" (Ton-Zeit {fmt(tm)})" if tm is not None else "") +
                       " – wird NICHT eingesetzt (Rechtsklick: einsetzen)")
        elif s.get("fc_skip") == "kurz" and getattr(self.job, "fancut", False):
            why.append("sehr kurzer Einsatz – wird NICHT eingesetzt (Rechtsklick: einsetzen)")
        elif s.get("fc_skip") and getattr(self.job, "fancut", False):
            why.append("von dir abgewählt – wird NICHT eingesetzt (Rechtsklick: einsetzen)")
        if s["src"] == "en" and not why:
            why.append(f"Szene fehlt in der {self.an}" if getattr(self.job, "fancut", False) else
                       "Szene fehlt in der anzupassenden Fassung")
        if why:
            lines.append("Grund:             " + "; ".join(why))
        vm = s.get("vmatch")
        if vm is not None:
            lines.append(f"Bildvergleich:     {max(0.0, vm) * 100:.0f} % Übereinstimmung")
        lines.append("Sicherheit:        " + dict(g="hoch", y="mittel", r="niedrig – bitte anhören")[self._conf(s)])
        jumps = [(n_, j) for n_, j in (("Anfang", self._jump(self.sel)), ("Ende", self._jump(self.sel + 1)))
                 if j is not None and abs(j) >= 4]
        if jumps:
            lines.append("Pegelsprung:       " + ", ".join(f"{n_} {j:+.0f} dB" for n_, j in jumps) +
                         " (hörbarer Lautstärke-Unterschied am Übergang, nach der Korrektur) → Korrektur-Knöpfe "
                         "oder „Pegel angleichen“")
        self.gainlbl.config(text=f"{s.get('gain', 0.0):+.1f} dB" + (" (von Hand)" if s.get("gain_manual") else
                                                                    " (automatisch)" if s.get("gain") else ""))
        self.info.config(text="\n".join(lines))
        self.srcvar.set(s["src"])
        for w in self.chkf.winfo_children():
            w.destroy()
        c = self._check_of(s)
        if c is not None:
            ttk.Label(self.chkf, text=f"Prüfpunkt „{c['title']}“ – Möglichkeiten:").pack(anchor="w")
            v = tk.StringVar(value=c["choice"])
            for o in c["opts"]:
                ttk.Radiobutton(self.chkf, text=o["label"], value=o["key"], variable=v,
                                command=lambda c=c, v=v: self.set_check(c, v.get())).pack(anchor="w", padx=10)

    def _check_of(self, s):
        for c in self.checks:
            if s.get("check") == c["id"] or (c["a"] < s["b"] - 1e-6 and s["a"] < c["b"] - 1e-6 and
                                              c["a"] >= s["a"] - 1e-6 and c["b"] <= s["b"] + 1e-6):
                return c
        return None

    def goto_next(self, direction):
        idx = [i for i, s in enumerate(self.segs) if self._interesting(s)]
        if not idx:
            return
        cur = self.sel if self.sel is not None else -1
        nxt = [i for i in idx if (i > cur if direction > 0 else i < cur)]
        i = (nxt[0] if direction > 0 else nxt[-1]) if nxt else (idx[0] if direction > 0 else idx[-1])
        self.select(i)
        self.seek(max(0.0, self.segs[i]["a"] - 1.0))

    # ------------------------------------------------------------------ Änderungen
    def _snap_state(self, segs=None):
        return ([dict(s) for s in (segs if segs is not None else self.segs)],
                {c["id"]: c["choice"] for c in self.checks})

    def _restore(self, st):
        self.segs = st[0]
        for c in self.checks:
            c["choice"] = st[1].get(c["id"], c["choice"])

    def _push(self, segs=None):
        self.undo.append(self._snap_state(segs))
        self.undo = self.undo[-200:]
        self.redo.clear()

    def _changed(self, r0=None, r1=None, keep_t=None, play_after=None):
        self.segs = merge_same(self.segs)
        rng = diff_range(self._shown, self.segs)       # nur den wirklich geänderten Bereich neu erzeugen
        self._shown = [dict(x) for x in self.segs]
        if rng is not None and self._requested:
            self._request_render(rng[0], rng[1], play_after)
        if keep_t is not None:
            self.sel = self._seg_at(keep_t)
        self.sel = min(self.sel or 0, len(self.segs) - 1)
        n = len(self.undo)
        self.chg.config(text=f"{n} Änderung(en)" if n else "")
        self._show_info()
        self.redraw()

    def do_undo(self):
        if self.undo:
            self.redo.append(self._snap_state())
            self._restore(self.undo.pop())
            self._changed(0.0, self.E)

    def do_redo(self):
        if self.redo:
            self.undo.append(self._snap_state())
            self._restore(self.redo.pop())
            self._changed(0.0, self.E)

    def _src_radio(self):
        self.set_src(self.sel, self.srcvar.get())

    def set_src(self, i, src):
        if i is None or self.segs[i]["src"] == src:
            return
        if src == "de" and not any(s["src"] == "de" for s in self.segs):
            return
        s = self.segs[i]
        self._push()
        mid = (s["a"] + s["b"]) / 2
        self.segs = set_source(self.segs, i, src)
        self._changed(s["a"], s["b"], keep_t=mid)

    def split(self, t):
        segs, i = split_at(self.segs, t)
        if i is None:
            self.bell()          # zu nah an einer Kante oder am Ende
            return
        self._push()
        self.segs = segs
        self.sel = i
        self._changed(t, t)

    def small_refs(self):
        segs, n = small_refs_to_de(self.segs)
        if not n:
            messagebox.showinfo("DubSync", f"Keine {self.rn}-Stücke unter 3 s.", parent=self)
            return
        self._push()
        self.segs = segs
        self._changed(0.0, self.E)
        messagebox.showinfo("DubSync", f"{n} kleine Stück(e) auf {self.an} gestellt. Mit „Rückgängig“ "
                            "lässt sich das zurücknehmen.", parent=self)

    def use_stretch_only(self):
        if not messagebox.askyesno(
                "DubSync", f"Die ganze {self.an}-Spur ohne Schnitte verwenden – nur gedehnt und mit einem "
                "festen Versatz?\n\nDas ist richtig, wenn beide Fassungen denselben Schnitt haben (z. B. nur "
                f"anderes Tempo). Fehlt in einer Fassung eine Szene, läuft {self.an} danach versetzt.\n\n"
                "Mit „Rückgängig“ lässt sich das zurücknehmen.", parent=self):
            return
        segs, d = stretch_only(self.segs, self.res.get("G_dur"))
        if d is None:
            messagebox.showinfo("DubSync", f"Keine {self.an}-Stücke vorhanden.", parent=self)
            return
        self._push()
        self.segs = segs
        self._changed(0.0, self.E)
        messagebox.showinfo("DubSync", f"Ganze Spur mit festem Versatz {d * 1000:+.0f} ms gesetzt.", parent=self)

    # ------------------------------------------------------------------ Schnelldurchlauf
    def tour_toggle(self):
        self.tour_stop() if self._tour is not None else self.tour_start()

    def tour_start(self):
        if not self._started or len(self.segs) < 2:
            return
        t_now = self._p().time()
        ks = list(range(1, len(self.segs)))
        start = next((n for n, k in enumerate(ks) if self.segs[k]["a"] >= t_now - 3.5), 0)
        self._tour = dict(ks=ks, n=start - 1, end=0.0)
        self.tour_btn.config(text="■ Schnelldurchlauf beenden")
        self._set_audio("dub")
        self.tour_next()

    def tour_next(self):
        if self._tour is None:
            return
        tr = self._tour
        tr["n"] += 1
        if tr["n"] >= len(tr["ks"]):
            self.tour_stop()
            messagebox.showinfo("DubSync", "Alle Übergänge angehört. Markierte Stellen (⚑) findest du mit "
                                "„nächste Stelle“.", parent=self)
            return
        k = tr["ks"][tr["n"]]
        if k >= len(self.segs):
            self.tour_stop()
            return
        t = self.segs[k]["a"]
        tr["end"] = t + 3.0
        self.select(k)
        span = min(self.v1 - self.v0, 60.0)
        self.v0 = max(0.0, min(self.E - span, t - span / 2))
        self.v1 = self.v0 + span
        self.seek(max(0.0, t - 3.0))
        self._p().play()
        self.status.config(text=f"Schnelldurchlauf: Übergang {tr['n'] + 1} von {len(tr['ks'])} bei {fmt(t)} – "
                                "N = nächster, M = merken, Esc = beenden", style="Accent.TLabel")
        self.redraw()

    def tour_mark(self):
        if self._tour is None or self._tour["n"] < 0:
            return
        k = self._tour["ks"][self._tour["n"]]
        if k < len(self.segs):
            self.segs[k]["flag"] = not self.segs[k].get("flag")
            self._show_info()
            self.redraw()

    def tour_stop(self):
        if self._tour is None:
            return
        self._tour = None
        self._p().pause()
        self.tour_btn.config(text="▶ Alle Übergänge anhören")
        self.status.config(text="Schnelldurchlauf beendet.", style="Ok.TLabel")

    def _jump(self, k):
        """Pegelsprung am Übergang vor Stück k (dB, gegenüber der Referenz), None = nicht messbar."""
        if k is None or k <= 0 or k >= len(self.segs):
            return None
        try:
            from .checks import _jump_at
            return _jump_at(self.res, self.segs, k)
        except Exception:      # noqa: BLE001
            return None

    def change_gain(self, dv):
        if self.sel is None:
            return
        s = self.segs[self.sel]
        if s["src"] == "sil":
            return
        self._push()
        self.segs[self.sel] = dict(s, gain=round(s.get("gain", 0.0) + dv, 2), gain_manual=True, manual=True)
        self._changed(keep_t=(s["a"] + s["b"]) / 2)

    def fix_levels(self):
        from .checks import level_fix
        segs = [dict(x) for x in self.segs]
        n = level_fix(self.res, segs)
        if not n:
            messagebox.showinfo("DubSync", "Keine Pegelsprünge zum Angleichen gefunden.", parent=self)
            return
        self._push()
        self.segs = segs
        self._changed(keep_t=(self.segs[self.sel]["a"] + self.segs[self.sel]["b"]) / 2 if self.sel is not None
                      else None)
        messagebox.showinfo("DubSync", f"Lautstärke an {n} Stück(en) angeglichen. „Rückgängig“ nimmt es zurück.",
                            parent=self)

    def set_check(self, c, key):
        if key == c["choice"]:
            return
        from .checks import _override
        opt = next(o for o in c["opts"] if o["key"] == key)
        self._push()
        c["choice"] = key
        if opt["src"] == "en":
            new = [dict(src="en", a=c["a"], b=c["b"], key=f"pp{c['id']}", xf=0.05, check=c["id"])]
        elif opt["src"] == "base":
            new = [dict(x, a=max(x["a"], c["a"]), b=min(x["b"], c["b"])) for x in self.res["base"]
                   if x["b"] > c["a"] and x["a"] < c["b"]]
            for x in new:
                x.pop("gain", None)
                x["check"] = c["id"]
        else:
            new = [dict(src="de", a=c["a"], b=c["b"], d=opt["d"], run=opt["run"], pid=opt["pid"], bid=None,
                        reorder=True, xf=0.05, check=c["id"])]
        segs = self.segs
        for k, x in enumerate(new):
            x["edited_src"] = True
            if k == 0:
                segs = _override(segs, x["a"], x["b"], x)
            else:
                segs = _override(segs, x["a"], x["b"], x)
        self.segs = [s for s in segs if s["b"] - s["a"] > 1e-4]
        self._changed(c["a"], c["b"], keep_t=(c["a"] + c["b"]) / 2)

    # ------------------------------------------------------------------ Maus
    def _lane(self, y):
        for k, (a, b) in self.Y.items():
            if a - 4 <= y <= b + 4:
                return k
        return None

    def _edge_at(self, x):
        best, bd = None, 7
        for k in range(1, len(self.segs)):
            dx = abs(self.t2x(self.segs[k]["a"]) - x)
            if dx < bd:
                best, bd = k, dx
        return best

    def _hover(self, e):
        lane = self._lane(e.y)
        cur = ""
        if lane == "result" and self._edge_at(e.x) is not None:
            cur = "sb_h_double_arrow"
        elif lane == "result" and e.state & SHIFT_MASK:
            cur = "fleur"
        self.cv.config(cursor=cur)

    def _press(self, e):
        self.focus_set()
        lane = self._lane(e.y)
        t = self.x2t(e.x)
        self.drag = dict(x=e.x, t=t, lane=lane, moved=False, v0=self.v0, v1=self.v1, x_eff=float(e.x),
                         fine=False, ax=e.x, ax_eff=float(e.x), f=1.0)
        if lane == "over":
            self.drag["mode"] = "over"
            self._over_to(e.x)
        elif lane == "result":
            k = self._edge_at(e.x)
            if k is not None:
                self.drag.update(mode="roll", k=k, orig=[dict(s) for s in self.segs],
                                 t0=self.segs[k]["a"])
                L, R = self.segs[k - 1], self.segs[k]
                de_side = L if L["src"] == "de" else (R if R["src"] == "de" else None)
                self.drag["lane_d"] = de_side["d"] if de_side else None
            elif e.state & SHIFT_MASK:
                i = self._seg_at(t)
                if self.segs[i]["src"] == "de":
                    self.drag.update(mode="slip", i=i, d0=self.segs[i]["d"], orig=[dict(s) for s in self.segs],
                                     lane_d=self.segs[i]["d"])
                    self.select(i, center=False)
                else:
                    self.drag["mode"] = "pan"
            else:
                self.drag["mode"] = "click"
        else:
            self.drag["mode"] = "pan"

    def _drag_x(self, e, d):
        """Mausposition für Kante/Ton ziehen. Mit gedrückter Strg-Taste bewegt sich die Stelle langsamer
        (1 Bildpunkt = 1 ms) und rastet nicht ein; beim Drücken/Loslassen von Strg springt nichts."""
        fine = bool(e.state & CTRL_MASK)
        if d.get("fine") != fine:
            d["fine"], d["ax"], d["ax_eff"] = fine, e.x, d.get("x_eff", float(e.x))
            spp = (self.v1 - self.v0) / max(1, self.W() - self.X0 - 8)      # Sekunden pro Bildpunkt
            d["f"] = min(1.0, max(0.002, FINE_MS_PER_PX / max(spp, 1e-9))) if fine else 1.0
        d["x_eff"] = d["ax_eff"] + (e.x - d["ax"]) * d["f"]
        return d["x_eff"]

    def _motion(self, e):
        d = self.drag
        if not d:
            return
        if abs(e.x - d["x"]) > 3:
            d["moved"] = True
        if d["mode"] == "over":
            self._over_to(e.x)
        elif d["mode"] in ("pan", "click") and d["moved"]:
            d["mode"] = "pan"
            span = d["v1"] - d["v0"]
            dt = (e.x - d["x"]) / (self.W() - self.X0 - 8) * span
            self.v0 = max(0.0, min(self.E - span, d["v0"] - dt))
            self.v1 = self.v0 + span
            self.redraw()
        elif d["mode"] == "roll" and d["moved"]:
            t = self.x2t(self._drag_x(e, d))
            free = e.state & (ALT_MASK | CTRL_MASK)
            if not free:
                t = self._snap(d["orig"], d["k"], t)
            segs, k = roll(d["orig"], d["k"], t)
            if k is not None:
                self.segs = segs
                L, R = segs[k - 1], segs[k]
                dt = t - d["t0"]
                nl = {"de": self.an, "en": self.rn, "sil": "Stille"}
                if dt >= 0:
                    tip = f"{nl[L['src']]} +{dt:.3f} s  ·  {nl[R['src']]} −{dt:.3f} s"
                else:
                    tip = f"{nl[L['src']]} −{-dt:.3f} s  ·  {nl[R['src']]} +{-dt:.3f} s"
                tip += ("  ·  fein, 1 ms je Bildpunkt (Strg)" if e.state & CTRL_MASK else
                        "  ·  frei (Alt)" if e.state & ALT_MASK else
                        "  ·  eingerastet an leiser Stelle – Strg = fein")
                d["tip"] = (self.t2x(t), tip)
                d["reveal"] = (d["t0"], t) if d.get("lane_d") is not None else None
                d["last_k"], d["last_t"] = k, t
            self.redraw()
        elif d["mode"] == "slip" and d["moved"]:
            dt = self.x2t(self._drag_x(e, d)) - d["t"]
            segs = [dict(s) for s in d["orig"]]
            s = segs[d["i"]]
            s["d"] = d["d0"] - dt
            s["manual"] = True
            self.segs = segs
            d["lane_d"] = s["d"]
            d["tip"] = (e.x, f"Ton im Stück {'später' if dt > 0 else 'früher'} um {abs(dt) * 1000:.0f} ms"
                        + ("  ·  fein (Strg)" if e.state & CTRL_MASK else "  ·  Strg = fein"))
            self.redraw()

    def _release(self, e):
        d = self.drag
        if not d:
            return
        if d["mode"] == "click" and not d["moved"]:
            t = self.x2t(e.x)
            i = self._seg_at(t)
            self.select(i, center=False)
            if self.audio_mode.get() != "dub":       # Klick aufs Ergebnis = nur das Ergebnis hören
                self._set_audio("dub", t)
            else:
                self.seek(t)
        elif d["mode"] == "pan" and not d["moved"] and d["lane"] is not None and d["lane"] != "legend":
            t = max(0.0, min(self.E, self.x2t(e.x)))
            if d["lane"] in ("de", "en"):
                self._ov_t = t
                self._set_audio("de" if d["lane"] == "de" else "ref", t)     # nur diese Spur hören
                self._ov_t = None
            else:
                self.seek(t)
        elif d["mode"] in ("roll", "slip") and d["moved"]:
            self._push(d["orig"])
            if d["mode"] == "roll" and d.get("last_t") is not None:
                t = d["last_t"]
                self.drag = None
                self._changed(keep_t=t - 0.01, play_after=max(0.0, t - 2.0))     # Kante kurz anspielen
            else:
                s = self.segs[d["i"]]
                self.drag = None
                self._changed(s["a"], s["b"], keep_t=(s["a"] + s["b"]) / 2)
        self.drag = None
        self.redraw()

    def _snap(self, segs, k, t):
        """Kante an die leiseste Stelle in ±0,25 s legen (beide angrenzenden Quellen zählen)."""
        if not self.pv.ready:
            return t
        L, R = segs[k - 1], segs[k]
        a, b = t - SNAP_S, t + SNAP_S
        import numpy as np
        e = []
        for s in (L, R):
            if s["src"] == "sil":
                continue
            e.append(self.pv.energy(s["src"], a, b, s.get("d", 0.0)))
        if not e:
            return t
        n = min(len(x) for x in e)
        cost = np.max(np.stack([x[:n] for x in e]), axis=0)
        ts = a + (np.arange(n) + 0.5) * 0.02
        cost = cost + np.abs(ts - t) * 8          # nah am Mauszeiger bleiben
        return float(ts[int(np.argmin(cost))])

    def _over_to(self, x):
        span = self.v1 - self.v0
        c = (x - self.X0) / (self.W() - 8 - self.X0) * self.E
        self.v0 = max(0.0, min(self.E - span, c - span / 2))
        self.v1 = self.v0 + span
        self.redraw()

    def _zoom(self, e, direction):
        t = self.x2t(e.x) if e.x > self.X0 else (self.v0 + self.v1) / 2
        span = self.v1 - self.v0
        ns = max(2.0, min(self.E, span * (0.7 if direction > 0 else 1 / 0.7)))
        f = (t - self.v0) / span
        self.v0 = max(0.0, min(self.E - ns, t - f * ns))
        self.v1 = self.v0 + ns
        self.redraw()

    def zoom_to(self, span):
        if span is None or span >= self.E:
            self.v0, self.v1 = 0.0, self.E
        else:
            c = self._p().time() if self._p().playing() else (
                (self.segs[self.sel]["a"] + self.segs[self.sel]["b"]) / 2 if self.sel is not None else span / 2)
            self.v0 = max(0.0, min(self.E - span, c - span / 2))
            self.v1 = self.v0 + span
        self.redraw()

    def _menu(self, e):
        if self._lane(e.y) != "result":
            return
        t = self.x2t(e.x)
        i = self._seg_at(t)
        self.select(i, center=False)
        m = tk.Menu(self, tearoff=0)
        s = self.segs[i]
        for v, txt in (("de", self.an), ("en", f"{self.rn}-Ton"), ("sil", "Stille")):
            m.add_radiobutton(label=txt, value=v, variable=tk.StringVar(value=s["src"]),
                              command=lambda v=v: self.set_src(i, v))
        m.add_separator()
        if getattr(self.job, "fancut", False) and s["src"] != "de":
            if s.get("fc_skip"):
                m.add_command(label="Diese Stelle einsetzen", command=lambda: self._set_skip(i, None))
            else:
                m.add_command(label="Diese Stelle NICHT einsetzen", command=lambda: self._set_skip(i, "hand"))
            m.add_separator()
        m.add_command(label=f"Hier teilen ({fmt(t)})", command=lambda: self.split(t))
        tp = self._p().time()
        m.add_command(label=f"Am Abspiel-Zeiger teilen ({fmt(tp)})   [S]", command=lambda: self.split(tp))
        if s["src"] == "de" and abs(s["d"] - s.get("orig_d", s["d"])) > 1e-6:
            m.add_command(label="Verschiebung zurücksetzen", command=lambda: self._reset_slip(i))
        m.add_separator()
        if i > 0:
            m.add_command(label="Übergang am Anfang entfernen (mit vorigem Stück verbinden – dieses Stück gilt)",
                          command=lambda: self._join(i, False))
        if i < len(self.segs) - 1:
            m.add_command(label="Übergang am Ende entfernen (mit nächstem Stück verbinden – dieses Stück gilt)",
                          command=lambda: self._join(i, True))
        m.tk_popup(e.x_root, e.y_root)

    def _set_skip(self, i, why):
        self._push()
        s = dict(self.segs[i], manual=True)
        if why:
            s["fc_skip"] = why
        else:
            s.pop("fc_skip", None)
        self.segs[i] = s
        self._changed(s["a"], s["b"])
        self._show_info()

    def _tempo_txt(self, s):
        """Tempo dieses Stücks: fest für die ganze Spur oder (bei schwankendem Tempo) hier gemessen."""
        try:
            r = float(self.res.get("ratio", 1.0))
        except (TypeError, ValueError):
            r = 1.0
        tm = self.res.get("warp")
        if tm is not None:
            try:
                x = (s["a"] + s["b"]) / 2 + s["d"]
                sp = float(WP.de_raw(self.res, x + 0.5) - WP.de_raw(self.res, x - 0.5))
                return f"schwankend – hier ×{1 / sp:.4f} gedehnt/gestaucht (Tempo-Kurve)".replace(".", ",")
            except Exception:      # noqa: BLE001
                return "schwankend (Tempo-Kurve)"
        if abs(r - 1) < 1e-6:
            return "unverändert (×1,0000) – nur verschoben, nicht gedehnt"
        name = self.res.get("tempo_name") or ""
        return f"×{r:.4f}".replace(".", ",") + " für die ganze Spur" + (f" ({name})" if name else "") + \
            " – gedehnt, nicht nur verschoben"

    def _light_why(self, s):
        out = []
        if s.get("manual"):
            out.append("von Hand geändert")
        if abs(s["d"] - s.get("orig_d", s["d"])) > 1e-6:
            out.append("Ton von Hand verschoben")
        if s.get("check") is not None:
            out.append("Prüfpunkt")
        if s.get("reorder"):
            out.append("Szene steht in der Fassung an anderer Stelle (umgestellt)")
        return out or ["geändert"]

    def _trans_reason(self, k):
        """Warum gibt es den Übergang vor Stück k? (Text oder None am Anfang/Ende)"""
        if k is None or k <= 0 or k >= len(self.segs):
            return None
        p, c = self.segs[k - 1], self.segs[k]
        names = dict(de=self.an, en=self.rn, sil="Stille")
        if p["src"] != c["src"]:
            r = f"Quelle wechselt von {names[p['src']]} zu {names[c['src']]}"
            if c.get("glitch") or p.get("glitch"):
                r += " (Empfangsfehler überbrückt)"
            return r
        if c["src"] == "de":
            dd = c["d"] - p["d"]
            if abs(dd) < 0.0005:
                return "keine Änderung – per Rechtsklick „Stücke verbinden“"
            if abs(dd) < 0.05:
                return (f"Versatz ändert sich um {dd * 1000:+.0f} ms (feine Nachführung, hält den Ton synchron – "
                        "nicht gedehnt)")
            if dd > 0:
                return (f"Schnitt: {self.an} – hier werden {dd:.2f} s übersprungen (gibt es in {self.rn} "
                        "nicht)").replace(".", ",", 1)
            return f"Schnitt: {self.an} springt hier {-dd:.2f} s zurück".replace(".", ",", 1)
        if p.get("fc_skip") != c.get("fc_skip"):
            return "Wechsel einsetzen / nicht einsetzen"
        if abs(p.get("gain", 0.0) - c.get("gain", 0.0)) >= 0.05:
            return f"Lautstärke-Korrektur ändert sich ({p.get('gain', 0.0):+.1f} → {c.get('gain', 0.0):+.1f} dB)"
        return "keine Änderung – per Rechtsklick „Stücke verbinden“"

    def _join(self, i, with_next):
        """Übergang entfernen: das gewählte Stück übernimmt den Bereich des Nachbarn (Quelle, Versatz, Lautstärke)."""
        j = i + 1 if with_next else i - 1
        if not (0 <= j < len(self.segs)):
            return
        self._push()
        a, b = min(self.segs[i]["a"], self.segs[j]["a"]), max(self.segs[i]["b"], self.segs[j]["b"])
        keep = dict(self.segs[i], a=a, b=b, manual=True)
        keep.pop("check", None)
        lo = min(i, j)
        self.segs = self.segs[:lo] + [keep] + self.segs[lo + 2:]
        self.sel = lo
        self._changed(a, b, keep_t=(a + b) / 2)

    def _reset_slip(self, i):
        self._push()
        self.segs[i] = dict(self.segs[i], d=self.segs[i]["orig_d"])
        self._changed(self.segs[i]["a"], self.segs[i]["b"])

    # ------------------------------------------------------------------ Ende
    def _close(self):
        try:
            self.thumbs.stop = True
            if self.mthumbs is not None:
                self.mthumbs.stop = True
            self._p().close()
            self.pv.close()
        except Exception as e:      # noqa: BLE001
            ff.dbg(f"[Hinweis] editor:1359 ignoriert: {e}")

    def ok(self):
        self.result = [{k: v for k, v in s.items() if k not in ("orig_a",)} for s in self.segs]
        self._close()
        self.destroy()

    def pause(self):
        """Bearbeitungsstand als Projekt speichern und den Auftrag beenden (später „Projekt laden“)."""
        self.result = dict(pause=True, segs=[{k: v for k, v in s.items() if k not in ("orig_a",)}
                                             for s in self.segs])
        self._close()
        self.destroy()

    def cancel(self):
        if self.undo and not messagebox.askyesno("DubSync", "Änderungen verwerfen und abbrechen?", parent=self):
            return
        self.result = None
        self._close()
        self.destroy()


def run_editor(master, data):
    dlg = EditorDialog(master, data)
    # ohne transient(): unter Windows bekommt das Fenster so Minimieren/Maximieren-Knöpfe
    dlg.grab_set()
    master.wait_window(dlg)
    return dlg.result
