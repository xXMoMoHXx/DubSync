"""Fan-Cut: Crop-Fenster für die eingesetzten Szenen.

- großes Bild der Ergänzung, Mausrad = Zoom (um den Mauszeiger), rechte/mittlere Maustaste ziehen = verschieben
- Zuschnitt als Rahmen: Kanten und Ecken mit der linken Maustaste ziehen, innen ziehen = ganzen Rahmen verschieben,
  außerhalb ziehen = neuen Rahmen aufziehen
- Felder Oben/Unten/Links/Rechts (Bildpunkte der Ergänzung wie gespeichert) hängen in beide Richtungen am Rahmen;
  negative Werte = schwarzer Rand wird angefügt
- „Seitenverhältnis der Hauptfassung halten“: der Rahmen bleibt unverzerrt
- Vergleich: nur Ergebnis / nebeneinander mit der Hauptfassung / Hauptfassung halbdurchsichtig darüber
- Szenen blättern (Vergleichsbilder und jede eingesetzte Szene), Ausschnitt für alle oder eigener je Szene
- Pfeiltasten: zuletzt gezogene Kante (oder ganzer Rahmen) um 1 Bildpunkt, mit Umschalt um 10
"""
import queue
import threading
import tkinter as tk
from tkinter import ttk

import numpy as np

from . import ff, branding as B, scrollframe as SF, theme as TH

try:
    from PIL import Image, ImageTk
except Exception:      # noqa: BLE001
    Image = ImageTk = None

HANDLE = 8           # Fangbereich der Kanten (Bildschirmpunkte)


def _apply_color(rgb, params):
    """Farbangleich wie im fertigen Film (Y, U, V jeweils Faktor/Verschiebung) – für die Vorschau, 8 bit."""
    if not params:
        return rgb
    a = rgb.astype(np.float32)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    y = 0.299 * r + 0.587 * g + 0.114 * b
    u = (b - y) * 0.564 + 128
    v = (r - y) * 0.713 + 128
    out = []
    for ch, (gain, ref_e, ref_m, off) in zip((y, u, v), params):
        out.append((ch - ref_e) * gain + ref_m + off)
    y, u, v = out
    r = y + 1.403 * (v - 128)
    g = y - 0.344 * (u - 128) - 0.714 * (v - 128)
    b = y + 1.773 * (u - 128)
    return np.clip(np.stack([r, g, b], -1), 0, 255).astype(np.uint8)


class CropDialog(tk.Toplevel):
    def __init__(self, master, ctx):
        super().__init__(master)
        TH.init_fonts(self)
        self.title(B.title("Fan-Cut – Crop-Fenster (Ausschnitt der eingesetzten Szenen)"))
        B.set_icon(self)
        self.after(60, lambda: TH.title_bar(self))
        self.ctx = ctx
        self.EW, self.EH = ctx["e_size"]                 # gespeicherte Bildpunkte der Ergänzung
        self.sar = float(ctx.get("sar") or 1.0)
        self.MW, self.MH = ctx["m_disp"]                 # Anzeigegröße der Hauptfassung
        self.samples = list(ctx.get("samples") or [])
        self.result = None
        self.idx = 0
        self.crop_all = list(ctx["crop"])                # L, T, R, B
        self.per = {}                                    # Szenen-Nr -> eigener Zuschnitt
        self.frames, self.mframes = {}, {}
        self.q, self.done = queue.Queue(), queue.Queue()
        self.view = None                                 # (x0, y0, scale): Bildpunkte der Anzeige je Bildschirmpunkt
        self.drag = None
        self.last_edge = "all"
        self._lock_busy = False
        self.v_l, self.v_t, self.v_r, self.v_b = (tk.IntVar(value=int(c)) for c in self.crop_all)
        c0 = self.crop_all
        a0 = (self.EW - c0[0] - c0[2]) * self.sar / max(1, self.EH - c0[1] - c0[3])
        # gehalten wird nur, wenn der Vorschlag schon unverzerrt ist (sonst ginge eine Seitenverhältnis-Korrektur
        # der Automatik beim ersten Ziehen verloren)
        self.v_keep = tk.BooleanVar(value=abs(a0 / (self.MW / self.MH) - 1) < 0.02)
        self.v_own = tk.BooleanVar(value=False)
        self.v_cmp = tk.StringVar(value="side")
        self.v_alpha = tk.DoubleVar(value=50.0)
        self.v_color = tk.BooleanVar(value=bool(ctx.get("color")))
        self.v_bars = tk.BooleanVar(value=bool(ctx.get("bars")))
        self.v_pos = tk.IntVar(value=0)
        self._imgs = []
        threading.Thread(target=self._worker, daemon=True).start()
        self._build()
        SF.fit_window(self, 1400, 900, 1050, 700)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        for v in (self.v_l, self.v_t, self.v_r, self.v_b):
            v.trace_add("write", lambda *a: self._fields_changed())
        self.after(80, self._poll)
        self._load_sample()

    # ------------------------------------------------------------------ Aufbau
    def _build(self):
        f = ttk.Frame(self, padding=8)
        f.pack(fill="both", expand=True)
        f.columnconfigure(0, weight=3)
        f.columnconfigure(1, weight=2)
        f.rowconfigure(1, weight=1)
        ttk.Label(f, text=self.ctx.get("txt") or "", style="Hint.TLabel", wraplength=1300, justify="left") \
            .grid(row=0, column=0, columnspan=2, sticky="w")
        # links: Bild der Ergänzung mit Rahmen
        lf = ttk.LabelFrame(f, text=" Ergänzung – Rahmen ziehen; Mausrad = Zoom, rechte Maustaste = verschieben ",
                            padding=4)
        lf.grid(row=1, column=0, sticky="nsew")
        lf.rowconfigure(0, weight=1)
        lf.columnconfigure(0, weight=1)
        self.cv = tk.Canvas(lf, bg="#202020", highlightthickness=1, cursor="crosshair", takefocus=1)
        self.cv.grid(row=0, column=0, sticky="nsew")
        zb = ttk.Frame(lf)
        zb.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        ttk.Button(zb, text="Ganzes Bild", command=self._fit_view).pack(side="left")
        ttk.Button(zb, text="Zoom +", command=lambda: self._zoom_at(None, 1.25)).pack(side="left", padx=4)
        ttk.Button(zb, text="Zoom −", command=lambda: self._zoom_at(None, 0.8)).pack(side="left")
        self.zoom_lbl = ttk.Label(zb, text="")
        self.zoom_lbl.pack(side="left", padx=8)
        # rechts: Ergebnis / Vergleich
        rf = ttk.LabelFrame(f, text=" Ergebnis im Fan-Cut ", padding=4)
        rf.grid(row=1, column=1, sticky="nsew", padx=(8, 0))
        rf.rowconfigure(1, weight=1)
        rf.columnconfigure(0, weight=1)
        cf = ttk.Frame(rf)
        cf.grid(row=0, column=0, sticky="w")
        for v, txt in (("result", "nur Ergebnis"), ("side", "nebeneinander"), ("over", "überlagert")):
            ttk.Radiobutton(cf, text=txt, value=v, variable=self.v_cmp, command=self._render_result) \
                .pack(side="left", padx=(0, 8))
        ttk.Scale(cf, from_=0, to=100, variable=self.v_alpha, orient="horizontal", length=80,
                  command=lambda e: self._render_result()).pack(side="left")
        self.cv2 = tk.Canvas(rf, bg="#202020", highlightthickness=1)
        self.cv2.grid(row=1, column=0, sticky="nsew")
        # Zuschnitt-Werte
        ef = ttk.LabelFrame(f, text=" Zuschnitt der Ergänzung (Bildpunkte, negativ = schwarzer Rand) ", padding=6)
        ef.grid(row=2, column=0, sticky="ew", pady=(6, 0))
        self.spins = {}
        for n, (txt, var, key) in enumerate((("Oben", self.v_t, "t"), ("Unten", self.v_b, "b"),
                                             ("Links", self.v_l, "l"), ("Rechts", self.v_r, "r"))):
            col = n % 2
            ttk.Label(ef, text=txt, width=7, anchor="e").grid(row=n // 2, column=2 * col, sticky="e",
                                                              padx=(12 if col else 0, 3), pady=1)
            sb = ttk.Spinbox(ef, from_=-4000, to=8000, increment=1, textvariable=var, width=7)
            sb.grid(row=n // 2, column=2 * col + 1, sticky="w")
            sb.bind("<FocusIn>", lambda e, k=key: setattr(self, "last_edge", k))
            sb.bind("<Shift-Up>", lambda e, k=key: self._nudge_field(k, 10) or "break")
            sb.bind("<Shift-Down>", lambda e, k=key: self._nudge_field(k, -10) or "break")
            self.spins[key] = sb
        ttk.Checkbutton(ef, text="Seitenverhältnis der Hauptfassung halten (nicht verzerren)", variable=self.v_keep,
                        command=self._keep_changed).grid(row=2, column=0, columnspan=8, sticky="w", pady=(4, 0))
        self.size_lbl = ttk.Label(ef, text="", wraplength=800, justify="left")
        self.size_lbl.grid(row=3, column=0, columnspan=8, sticky="w", pady=(2, 0))
        bf = ttk.Frame(ef)
        bf.grid(row=4, column=0, columnspan=8, sticky="w", pady=(4, 0))
        ttk.Button(bf, text="Kein Zuschnitt", command=self._no_crop).pack(side="left")
        short = dict(fill="Automatik: Bild füllen", scale="Automatik: Maßstab wie Hauptfassung",
                     full="Ganzes Bild mit Rändern")
        for key, (name, crop) in (self.ctx.get("auto") or {}).items():
            ttk.Button(bf, text=short.get(key, name), command=lambda c=crop: self._set_crop(c)) \
                .pack(side="left", padx=(6, 0))
        # Szenen, Farbe, Balken
        sf = ttk.LabelFrame(f, text=" Szenen ", padding=6)
        sf.grid(row=2, column=1, sticky="ew", padx=(8, 0), pady=(6, 0))
        sf.columnconfigure(1, weight=1)
        ttk.Button(sf, text="<", width=3, command=lambda: self._step(-1)).grid(row=0, column=0)
        self.pos_scale = ttk.Scale(sf, from_=0, to=max(0, len(self.samples) - 1), orient="horizontal",
                                   command=self._pos_moved)
        self.pos_scale.grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(sf, text=">", width=3, command=lambda: self._step(1)).grid(row=0, column=2)
        self.pos_lbl = ttk.Label(sf, text="")
        self.pos_lbl.grid(row=1, column=0, columnspan=3, sticky="w")
        self.own_cb = ttk.Checkbutton(sf, text="Eigener Ausschnitt nur für diese Szene", variable=self.v_own,
                                      command=self._own_changed)
        self.own_cb.grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Checkbutton(sf, text="Farbe automatisch angleichen", variable=self.v_color,
                        command=self._render_result,
                        state="normal" if self.ctx.get("color_params") else "disabled") \
            .grid(row=3, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(sf, text="Schwarze Balken der Hauptfassung darüberlegen", variable=self.v_bars,
                        command=self._render_result).grid(row=4, column=0, columnspan=3, sticky="w")
        btn = ttk.Frame(f)
        btn.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.status = ttk.Label(btn, text="", style="Hint.TLabel")
        self.status.pack(side="left")
        ttk.Button(btn, text="Abbrechen", command=self.cancel).pack(side="right")
        ttk.Button(btn, text="Übernehmen" if self.ctx.get("prestart") else "Übernehmen und schreiben",
                   command=self.ok).pack(side="right", padx=6)
        cv = self.cv
        cv.bind("<Configure>", lambda e: self._render())
        self.cv2.bind("<Configure>", lambda e: self._render_result())
        cv.bind("<ButtonPress-1>", self._press)
        cv.bind("<B1-Motion>", self._motion)
        cv.bind("<ButtonRelease-1>", self._release)
        cv.bind("<Motion>", self._hover)
        for b in ("<ButtonPress-2>", "<ButtonPress-3>"):
            cv.bind(b, self._pan_start)
        for b in ("<B2-Motion>", "<B3-Motion>"):
            cv.bind(b, self._pan_move)
        cv.bind("<MouseWheel>", lambda e: self._zoom_at(e, 1.2 if e.delta > 0 else 1 / 1.2))
        cv.bind("<Button-4>", lambda e: self._zoom_at(e, 1.2))
        cv.bind("<Button-5>", lambda e: self._zoom_at(e, 1 / 1.2))
        for key, d in (("<Left>", (-1, 0)), ("<Right>", (1, 0)), ("<Up>", (0, -1)), ("<Down>", (0, 1))):
            cv.bind(key, lambda e, d=d: self._arrow(d, 1))
            cv.bind("<Shift-" + key[1:], lambda e, d=d: self._arrow(d, 10))

    # ------------------------------------------------------------------ Zuschnitt
    def crop(self):
        def g(v):
            try:
                return int(v.get())
            except (tk.TclError, ValueError):
                return 0
        return [g(self.v_l), g(self.v_t), g(self.v_r), g(self.v_b)]

    def _set_crop(self, c, keep_edge=None):
        L, T, R, B_ = (int(round(x)) for x in c)
        # Mindestgröße
        if self.EW - L - R < 16:
            R = self.EW - L - 16
        if self.EH - T - B_ < 16:
            B_ = self.EH - T - 16
        self._lock_busy = True
        try:
            self.v_l.set(L)
            self.v_t.set(T)
            self.v_r.set(R)
            self.v_b.set(B_)
        finally:
            self._lock_busy = False
        self._store()
        self._render()

    def _store(self):
        c = self.crop()
        s = self._sample()
        if s and s.get("kind") == "insert" and self.v_own.get():
            self.per[s["part"]] = c
        else:
            self.crop_all = c

    def _aspect_m(self):
        return self.MW / self.MH

    def _rect_disp(self, c=None):
        """Rahmen in Anzeige-Bildpunkten der Ergänzung: x, y, w, h."""
        L, T, R, B_ = c or self.crop()
        return L * self.sar, T, (self.EW - L - R) * self.sar, self.EH - T - B_

    def _fix_aspect(self, c, edge):
        """Seitenverhältnis halten: die jeweils andere Richtung symmetrisch nachführen."""
        L, T, R, B_ = c
        w = (self.EW - L - R) * self.sar
        h = self.EH - T - B_
        am = self._aspect_m()
        if edge in ("l", "r"):                     # Breite gezogen -> Höhe anpassen
            nh = w / am
            d = (h - nh) / 2
            T, B_ = T + d, B_ + d
        elif edge in ("t", "b"):
            nw = h * am
            d = (w - nw) / 2 / self.sar
            L, R = L + d, R + d
        elif edge in ("tl", "tr", "bl", "br"):    # Ecke: Höhe folgt der Breite, gegenüberliegende Ecke bleibt
            nh = w / am
            if "t" in edge:
                T = self.EH - B_ - nh
            else:
                B_ = self.EH - T - nh
        return [L, T, R, B_]

    def _keep_changed(self):
        if self.v_keep.get():
            self._set_crop(self._fix_aspect(self.crop(), "t" if self.last_edge in ("t", "b") else "l"))

    def _fields_changed(self):
        if self._lock_busy:
            return
        c = self.crop()
        if self.v_keep.get() and self.last_edge in ("l", "r", "t", "b"):
            c = self._fix_aspect(c, self.last_edge)
            self._lock_busy = True
            try:
                for v, x in zip((self.v_l, self.v_t, self.v_r, self.v_b), c):
                    if int(v.get() if str(v.get()).lstrip("-").isdigit() else 0) != int(round(x)):
                        v.set(int(round(x)))
            except tk.TclError:
                pass
            finally:
                self._lock_busy = False
        self._store()
        self._render()

    def _nudge_field(self, key, d):
        var = dict(l=self.v_l, t=self.v_t, r=self.v_r, b=self.v_b)[key]
        try:
            var.set(int(var.get()) + d)
        except (tk.TclError, ValueError):
            var.set(d)
        return None

    def _no_crop(self):
        if self.v_keep.get():          # ganzes Bild, fehlender Platz wird schwarz aufgefüllt
            w, h = self.EW * self.sar, self.EH
            am = self._aspect_m()
            if w / h > am:
                d = (w / am - h) / 2
                self._set_crop([0, -d, 0, -d])
            else:
                d = (h * am - w) / 2 / self.sar
                self._set_crop([-d, 0, -d, 0])
        else:
            self._set_crop([0, 0, 0, 0])

    # ------------------------------------------------------------------ Szenen
    def _sample(self):
        return self.samples[self.idx] if self.samples else None

    def _load_sample(self):
        s = self._sample()
        if not s:
            self.status.config(text="Keine Bilder zum Anzeigen.")
            return
        own = s.get("kind") == "insert" and s["part"] in self.per
        self.v_own.set(own)
        self.own_cb.config(state="normal" if s.get("kind") == "insert" else "disabled")
        self._set_crop(self.per[s["part"]] if own else self.crop_all)
        self.pos_lbl.config(text=f"{self.idx + 1} von {len(self.samples)}: {s.get('label', '')}")
        self.v_pos.set(self.idx)
        try:
            self.pos_scale.set(self.idx)
        except tk.TclError:
            pass
        if self.idx not in self.frames:
            self.status.config(text="Bild wird geladen …")
            self.q.put(self.idx)
        self._render()
        self._render_result()

    def _step(self, d):
        if self.samples:
            self.idx = (self.idx + d) % len(self.samples)
            self._load_sample()

    def _pos_moved(self, val):
        try:
            i = int(round(float(val)))
        except ValueError:
            return
        if i != self.idx and 0 <= i < len(self.samples):
            self.idx = i
            self._load_sample()

    def _own_changed(self):
        s = self._sample()
        if not s or s.get("kind") != "insert":
            return
        if self.v_own.get():
            self.per[s["part"]] = self.crop()
        else:
            self.per.pop(s["part"], None)
            self._set_crop(self.crop_all)
        self._render_result()

    def _worker(self):
        while True:
            i = self.q.get()
            if i is None:
                return
            s = self.samples[i]
            try:
                e = self.ctx["e_frame"](s["t"])
                m = self.ctx["m_frame"](s["t"]) if s.get("kind") == "pair" else None
            except Exception as ex:      # noqa: BLE001
                ff.dbg(f"[Crop] Bild nicht lesbar: {ex}")
                e = m = None
            self.done.put((i, e, m))

    def _poll(self):
        try:
            while True:
                i, e, m = self.done.get_nowait()
                self.frames[i] = e
                self.mframes[i] = m
                if i == self.idx:
                    self.status.config(text="" if e is not None else "Bild konnte nicht gelesen werden.")
                    if self.view is None:
                        self._fit_view()
                    self._render()
                    self._render_result()
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(80, self._poll)

    # ------------------------------------------------------------------ Ansicht links
    def _disp_img(self):
        """Aktuelles Bild der Ergänzung in Anzeige-Seitenverhältnis (PIL)."""
        e = self.frames.get(self.idx)
        if e is None or Image is None:
            return None
        key = ("disp", self.idx)
        if getattr(self, "_disp_key", None) != key:
            im = Image.fromarray(e)
            dw = int(round(self.EW * self.sar))
            if dw != self.EW:
                im = im.resize((dw, self.EH), Image.BILINEAR)
            self._disp_cache, self._disp_key = im, key
        return self._disp_cache

    def _fit_view(self):
        cw, ch = max(50, self.cv.winfo_width()), max(50, self.cv.winfo_height())
        dw, dh = self.EW * self.sar, self.EH
        # etwas Platz um das Bild (für Rahmen mit Rand)
        sc = min(cw / (dw * 1.1), ch / (dh * 1.1))
        self.view = ((dw - cw / sc) / 2, (dh - ch / sc) / 2, sc)
        self._render()

    def d2s(self, x, y):
        x0, y0, sc = self.view
        return (x - x0) * sc, (y - y0) * sc

    def s2d(self, x, y):
        x0, y0, sc = self.view
        return x / sc + x0, y / sc + y0

    def _zoom_at(self, e, f):
        if self.view is None:
            return
        cw, ch = self.cv.winfo_width(), self.cv.winfo_height()
        px, py = (e.x, e.y) if e is not None else (cw / 2, ch / 2)
        dx, dy = self.s2d(px, py)
        x0, y0, sc = self.view
        sc = min(40.0, max(0.05, sc * f))
        self.view = (dx - px / sc, dy - py / sc, sc)
        self._render()

    def _pan_start(self, e):
        self._pan = (e.x, e.y, self.view)

    def _pan_move(self, e):
        if not getattr(self, "_pan", None) or self.view is None:
            return
        x, y, (x0, y0, sc) = self._pan
        self.view = (x0 - (e.x - x) / sc, y0 - (e.y - y) / sc, sc)
        self._render()

    def _render(self):
        cv = self.cv
        cv.delete("all")
        if self.view is None:
            return
        cw, ch = cv.winfo_width(), cv.winfo_height()
        im = self._disp_img()
        x0, y0, sc = self.view
        if im is not None:
            # sichtbaren Ausschnitt des Bildes holen und skalieren
            ax0, ay0 = max(0.0, x0), max(0.0, y0)
            ax1, ay1 = min(im.width, x0 + cw / sc), min(im.height, y0 + ch / sc)
            if ax1 > ax0 + 1 and ay1 > ay0 + 1:
                part = im.crop((int(ax0), int(ay0), int(np.ceil(ax1)), int(np.ceil(ay1))))
                tw, th = max(1, int(round((int(np.ceil(ax1)) - int(ax0)) * sc))), \
                    max(1, int(round((int(np.ceil(ay1)) - int(ay0)) * sc)))
                part = part.resize((tw, th), Image.NEAREST if sc > 3 else Image.BILINEAR)
                # außerhalb des Rahmens abdunkeln
                rx, ry, rw, rh = self._rect_disp()
                arr = np.asarray(part).copy()
                sx0, sy0 = self.d2s(int(ax0), int(ay0))
                X = (np.arange(tw) + sx0)
                Y = (np.arange(th) + sy0)
                fx0, fy0 = self.d2s(rx, ry)
                fx1, fy1 = self.d2s(rx + rw, ry + rh)
                inx = (X >= fx0) & (X < fx1)
                iny = (Y >= fy0) & (Y < fy1)
                mask = ~(iny[:, None] & inx[None, :])
                arr[mask] = (arr[mask] * 0.35).astype(np.uint8)
                tkim = ImageTk.PhotoImage(Image.fromarray(arr))
                self._imgs = [tkim]
                cv.create_image(sx0, sy0, image=tkim, anchor="nw")
            bx0, by0 = self.d2s(0, 0)
            bx1, by1 = self.d2s(im.width, im.height)
            cv.create_rectangle(bx0, by0, bx1, by1, outline="#606060")
        elif Image is None:
            cv.create_text(cw / 2, ch / 2, text="Vorschau braucht das Paket „pillow“.", fill="white")
        # Rahmen mit Griffen
        rx, ry, rw, rh = self._rect_disp()
        a0, b0 = self.d2s(rx, ry)
        a1, b1 = self.d2s(rx + rw, ry + rh)
        cv.create_rectangle(a0, b0, a1, b1, outline="#ffd54a", width=2)
        for gx in (a0, (a0 + a1) / 2, a1):
            for gy in (b0, (b0 + b1) / 2, b1):
                if gx == (a0 + a1) / 2 and gy == (b0 + b1) / 2:
                    continue
                cv.create_rectangle(gx - 4, gy - 4, gx + 4, gy + 4, fill="#ffd54a", outline="#202020")
        self.zoom_lbl.config(text=f"Zoom {sc * 100:.0f} %")
        self._update_size_lbl()
        self._render_result()

    def _update_size_lbl(self):
        L, T, R, B_ = self.crop()
        w, h = self.EW - L - R, self.EH - T - B_
        dw = w * self.sar
        a = dw / max(1, h)
        am = self._aspect_m()
        ok = abs(a / am - 1) < 0.01
        self.size_lbl.config(text=f"Ausschnitt {w} × {h} Bildpunkte (Anzeige {a:.3f}:1)  →  Hauptfassung "
                                  f"{self.MW} × {self.MH} ({am:.3f}:1)" +
                                  ("  ✓ unverzerrt" if ok else
                                   f"  – wird in der Breite um {abs(am / a - 1) * 100:.1f} % "
                                   f"{'gestreckt' if am > a else 'gestaucht'}"))

    # ------------------------------------------------------------------ Maus
    def _hit(self, x, y):
        rx, ry, rw, rh = self._rect_disp()
        a0, b0 = self.d2s(rx, ry)
        a1, b1 = self.d2s(rx + rw, ry + rh)
        nl, nr = abs(x - a0) <= HANDLE, abs(x - a1) <= HANDLE
        nt, nb = abs(y - b0) <= HANDLE, abs(y - b1) <= HANDLE
        iny = b0 - HANDLE <= y <= b1 + HANDLE
        inx = a0 - HANDLE <= x <= a1 + HANDLE
        if nt and nl:
            return "tl"
        if nt and nr:
            return "tr"
        if nb and nl:
            return "bl"
        if nb and nr:
            return "br"
        if nl and iny:
            return "l"
        if nr and iny:
            return "r"
        if nt and inx:
            return "t"
        if nb and inx:
            return "b"
        if a0 < x < a1 and b0 < y < b1:
            return "move"
        return "new"

    def _hover(self, e):
        if self.view is None:
            return
        cur = {"l": "sb_h_double_arrow", "r": "sb_h_double_arrow", "t": "sb_v_double_arrow",
               "b": "sb_v_double_arrow", "tl": "sizing", "tr": "sizing", "bl": "sizing", "br": "sizing",
               "move": "fleur", "new": "crosshair"}[self._hit(e.x, e.y)]
        try:
            self.cv.config(cursor=cur)
        except tk.TclError:
            self.cv.config(cursor="crosshair")

    def _press(self, e):
        self.cv.focus_set()
        if self.view is None:
            return
        kind = self._hit(e.x, e.y)
        self.drag = dict(kind=kind, start=self.s2d(e.x, e.y), crop=self.crop())
        self.last_edge = "all" if kind in ("move", "new") else kind

    def _motion(self, e):
        if not self.drag:
            return
        dx, dy = self.s2d(e.x, e.y)
        sx, sy = self.drag["start"]
        L, T, R, B_ = self.drag["crop"]
        k = self.drag["kind"]
        ddx, ddy = (dx - sx) / self.sar, dy - sy           # in gespeicherten Bildpunkten
        if k == "move":
            c = [L + ddx, T + ddy, R - ddx, B_ - ddy]
        elif k == "new":
            x0, x1 = sorted((sx / self.sar, dx / self.sar))
            y0, y1 = sorted((sy, dy))
            if x1 - x0 < 4 or y1 - y0 < 4:
                return
            c = [x0, y0, self.EW - x1, self.EH - y1]
            if self.v_keep.get():
                c = self._fix_aspect(c, "br" if dy >= sy else "tr")
        else:
            c = [L, T, R, B_]
            if "l" in k:
                c[0] = L + ddx
            if "r" in k:
                c[2] = R - ddx
            if "t" in k:
                c[1] = T + ddy
            if "b" in k:
                c[3] = B_ - ddy
            if self.v_keep.get():
                c = self._fix_aspect(c, k)
        self._set_crop(c)

    def _release(self, e):
        self.drag = None

    def _arrow(self, d, step):
        c = self.crop()
        e = self.last_edge
        dx, dy = d[0] * step, d[1] * step
        if e in ("all", "move", "new"):
            c = [c[0] + dx, c[1] + dy, c[2] - dx, c[3] - dy]
        else:
            if "l" in e:
                c[0] += dx
            if "r" in e:
                c[2] -= dx
            if "t" in e:
                c[1] += dy
            if "b" in e:
                c[3] -= dy
            if self.v_keep.get():
                c = self._fix_aspect(c, e)
        self._set_crop(c)
        return "break"

    # ------------------------------------------------------------------ Ergebnis rechts
    def _result_img(self, w, h):
        """Ergebnis im Format der Hauptfassung (w×h): Zuschnitt, Skalierung, Farbe, Balken."""
        im = self._disp_img()
        if im is None:
            return None
        rx, ry, rw, rh = self._rect_disp()
        src = np.asarray(im)
        H_, W_ = src.shape[:2]
        # Zielraster -> Quellpunkte (nächster Nachbar reicht für die Vorschau; außerhalb = schwarz)
        xs = rx + (np.arange(w) + 0.5) * rw / w
        ys = ry + (np.arange(h) + 0.5) * rh / h
        xi, yi = np.floor(xs).astype(int), np.floor(ys).astype(int)
        okx, oky = (xi >= 0) & (xi < W_), (yi >= 0) & (yi < H_)
        out = np.zeros((h, w, 3), np.uint8)
        sub = src[np.clip(yi, 0, H_ - 1)][:, np.clip(xi, 0, W_ - 1)]
        m = oky[:, None] & okx[None, :]
        out[m] = sub[m]
        if self.v_color.get() and self.ctx.get("color_params"):
            out = _apply_color(out, self.ctx["color_params"])
            out[~m] = 0
        if self.v_bars.get():
            t, b, l_, r = self.ctx.get("m_bars") or (0, 0, 0, 0)
            ky, kx = h / self.MH, w / self.MW
            if t > 1:
                out[:int(round(t * ky))] = 0
            if b > 1:
                out[h - int(round(b * ky)):] = 0
            if l_ > 1:
                out[:, :int(round(l_ * kx))] = 0
            if r > 1:
                out[:, w - int(round(r * kx)):] = 0
        return out

    def _render_result(self):
        cv = self.cv2
        cv.delete("all")
        if Image is None:
            return
        cw, ch = max(50, cv.winfo_width()), max(50, cv.winfo_height())
        mode = self.v_cmp.get()
        mfr = self.mframes.get(self.idx)
        side = mode == "side"
        n = 2 if side else 1
        avail_h = (ch - 30 * n) / n
        w = int(min(cw - 10, avail_h * self.MW / self.MH))
        h = int(w * self.MH / self.MW)
        if w < 20 or h < 20:
            return
        res = self._result_img(w, h)
        imgs = []
        y = 4

        def put(arr, title):
            nonlocal y
            cv.create_text(6, y, text=title, anchor="nw", fill="white", font="DSSmall")
            y += 18
            if arr is not None:
                tkim = ImageTk.PhotoImage(Image.fromarray(arr))
                imgs.append(tkim)
                cv.create_image(5, y, image=tkim, anchor="nw")
            else:
                cv.create_rectangle(5, y, 5 + w, y + h, outline="#606060")
                cv.create_text(5 + w / 2, y + h / 2, fill="#c0c0c0", justify="center",
                               text="Diese Szene fehlt in der Hauptfassung –\nsie wird aus der Ergänzung eingesetzt.")
            y += h + 8
        m_small = None
        if mfr is not None:
            mi = Image.fromarray(mfr)
            m_small = np.asarray(mi.resize((w, h), Image.BILINEAR))
        if mode == "result" or res is None:
            put(res, "Ergebnis")
        elif side:
            put(res, "Ergebnis (Ergänzung im Fan-Cut)")
            put(m_small, "Hauptfassung an ungefähr derselben Stelle" if self.ctx.get("prestart") else
                "Hauptfassung an derselben Stelle")
        else:
            if m_small is not None:
                al = float(self.v_alpha.get()) / 100
                mix = (res.astype(np.float32) * (1 - al) + m_small.astype(np.float32) * al).astype(np.uint8)
                put(mix, f"Ergebnis mit Hauptfassung darüber ({al * 100:.0f} %)")
            else:
                put(res, "Ergebnis (keine Hauptfassung an dieser Stelle)")
        self._imgs2 = imgs

    # ------------------------------------------------------------------ Ende
    def ok(self):
        self._store()
        self.result = dict(crop=[int(round(x)) for x in self.crop_all],
                           per={k: [int(round(x)) for x in v] for k, v in self.per.items()},
                           color=bool(self.v_color.get() and self.ctx.get("color_params")),
                           bars=bool(self.v_bars.get()))
        self._close()

    def cancel(self):
        self.result = None
        self._close()

    def _close(self):
        self.q.put(None)
        self.destroy()


def run_framing(master, data):
    d = CropDialog(master, data["ctx"])
    d.grab_set()
    master.wait_window(d)
    return d.result
