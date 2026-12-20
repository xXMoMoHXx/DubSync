"""Fan-Cut: Ausschnitt der eingesetzten Szenen prüfen und einstellen (Vorschau Hauptfassung / Ergänzung)."""
import os
import queue
import threading
import tkinter as tk
from tkinter import ttk

from . import ff, branding as B, scrollframe as SF, theme as TH

PREV_W = 560


class FramingDialog(tk.Toplevel):
    def __init__(self, master, data):
        super().__init__(master)
        TH.init_fonts(self)
        self.title(B.title("Fan-Cut – Ausschnitt der eingesetzten Szenen"))
        B.set_icon(self)
        self.after(60, lambda: TH.title_bar(self))
        self.data = data
        self.render = data["render"]
        self.samples = list(data.get("samples") or [])
        p0 = dict(data["params"])
        self.auto = dict(p0)
        self.result = None
        self.idx = 0
        self.dir = os.path.join(data.get("tmp") or os.path.expanduser("~"), "ausschnitt")
        os.makedirs(self.dir, exist_ok=True)
        self.v_zoom = tk.DoubleVar(value=round(p0["zoom"] * 100, 1))
        self.v_dx = tk.DoubleVar(value=round(p0["cx"] * 100, 1))
        self.v_dy = tk.DoubleVar(value=round(p0["cy"] * 100, 1))
        self.v_asp = tk.DoubleVar(value=round(p0["aspect"] * 100, 1))
        self.v_color = tk.BooleanVar(value=bool(p0.get("color")))
        self.v_bars = tk.BooleanVar(value=bool(p0.get("bars")))
        self.q, self.done = queue.Queue(), queue.Queue()
        self.n = 0
        self.imgs = {}
        threading.Thread(target=self._worker, daemon=True).start()
        self._build()
        SF.fit_window(self, 1220, 760, 1000, 640)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.after(80, self._poll)
        self._request()

    # ---------------------------------------------------------------- Aufbau
    def _build(self):
        f = ttk.Frame(self, padding=8)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text=self.data["params"].get("auto_txt") or "Ausschnitt von Hand eingestellt.",
                  style="Hint.TLabel", wraplength=1150, justify="left").grid(row=0, column=0, columnspan=2,
                                                                              sticky="w")
        self.cap_m = ttk.Label(f, text="Hauptfassung")
        self.cap_m.grid(row=1, column=0, sticky="w", pady=(6, 2))
        self.cap_e = ttk.Label(f, text="Ergänzung mit diesen Einstellungen")
        self.cap_e.grid(row=1, column=1, sticky="w", pady=(6, 2), padx=(8, 0))
        self.blank = tk.PhotoImage(width=PREV_W, height=PREV_W * 9 // 16)
        self.lm = tk.Label(f, bg="black", fg="white", image=self.blank, compound="center")
        self.lm.grid(row=2, column=0, sticky="nw")
        self.le = tk.Label(f, bg="black", fg="white", image=self.blank, compound="center")
        self.le.grid(row=2, column=1, sticky="nw", padx=(8, 0))
        nav = ttk.Frame(f)
        nav.grid(row=3, column=0, columnspan=2, sticky="w", pady=6)
        ttk.Button(nav, text="< vorheriges Bild", command=lambda: self._step(-1)).pack(side="left")
        ttk.Button(nav, text="nächstes Bild >", command=lambda: self._step(1)).pack(side="left", padx=4)
        self.pos = ttk.Label(nav, text="")
        self.pos.pack(side="left", padx=8)
        ctl = ttk.LabelFrame(f, text=" Ausschnitt ", padding=6)
        ctl.grid(row=4, column=0, columnspan=2, sticky="ew")
        for col, (txt, var, lo, hi, inc) in enumerate((("Zoom %", self.v_zoom, 50, 400, 0.5),
                                                       ("Versatz waagrecht %", self.v_dx, -50, 50, 0.2),
                                                       ("Versatz senkrecht %", self.v_dy, -50, 50, 0.2),
                                                       ("Seitenverhältnis %", self.v_asp, 50, 200, 0.2))):
            ttk.Label(ctl, text=txt).grid(row=0, column=2 * col, sticky="e", padx=(10 if col else 0, 2))
            sb = ttk.Spinbox(ctl, from_=lo, to=hi, increment=inc, textvariable=var, width=7,
                             command=self._request)
            sb.grid(row=0, column=2 * col + 1, sticky="w")
            sb.bind("<Return>", lambda e: self._request())
            sb.bind("<FocusOut>", lambda e: self._request())
        ttk.Checkbutton(ctl, text="Farbe automatisch angleichen", variable=self.v_color, command=self._request) \
            .grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))
        ttk.Checkbutton(ctl, text="Balken der Hauptfassung darüberlegen", variable=self.v_bars,
                        command=self._request).grid(row=1, column=4, columnspan=4, sticky="w", pady=(6, 0))
        btn = ttk.Frame(f)
        btn.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btn, text="Automatischen Wert wiederherstellen", command=self._reset).pack(side="left")
        ttk.Button(btn, text="Abbrechen", command=self.cancel).pack(side="right")
        ttk.Button(btn, text="Übernehmen und schreiben", command=self.ok).pack(side="right", padx=6)
        self.status = ttk.Label(f, text="", style="Hint.TLabel")
        self.status.grid(row=6, column=0, columnspan=2, sticky="w", pady=(4, 0))

    # ---------------------------------------------------------------- Werte
    def params(self):
        def g(v, d):
            try:
                return float(v.get())
            except (tk.TclError, ValueError):
                return d
        return dict(zoom=max(0.1, g(self.v_zoom, 100) / 100), cx=g(self.v_dx, 0) / 100, cy=g(self.v_dy, 0) / 100,
                    aspect=max(0.2, g(self.v_asp, 100) / 100), color=self.v_color.get(), bars=self.v_bars.get())

    def _reset(self):
        p = self.auto
        self.v_zoom.set(round(p["zoom"] * 100, 1))
        self.v_dx.set(round(p["cx"] * 100, 1))
        self.v_dy.set(round(p["cy"] * 100, 1))
        self.v_asp.set(round(p["aspect"] * 100, 1))
        self.v_color.set(bool(p.get("color")))
        self.v_bars.set(bool(p.get("bars")))
        self._request()

    def _step(self, d):
        if self.samples:
            self.idx = (self.idx + d) % len(self.samples)
            self._request()

    # ---------------------------------------------------------------- Vorschau
    def _request(self):
        if not self.samples:
            return
        t = self.samples[self.idx]
        self.n += 1
        self.q.put((self.n, t, self.params()))
        self.pos.config(text=f"Bild {self.idx + 1} von {len(self.samples)} – {ff.fmt_time(t)} (Ergänzung)")
        self.status.config(text="Vorschau wird erstellt …")

    def _worker(self):
        while True:
            job = self.q.get()
            if job is None:
                return
            while not self.q.empty():            # nur die neueste Anfrage
                nx = self.q.get()
                if nx is None:
                    return
                job = nx
            n, t, prm = job
            pm = os.path.join(self.dir, f"m_{n}.png")
            pe = os.path.join(self.dir, f"e_{n}.png")
            try:
                okm = self.render("m", t, pm, prm, PREV_W)
                oke = self.render("e", t, pe, prm, PREV_W)
            except Exception as e:      # noqa: BLE001
                ff.dbg(f"[Ausschnitt] Vorschau fehlgeschlagen: {e}")
                okm = oke = False
            self.done.put((n, pm if okm else None, pe if oke else None))

    def _poll(self):
        try:
            while True:
                n, pm, pe = self.done.get_nowait()
                if n != self.n:
                    continue
                for lbl, path, key in ((self.lm, pm, "m"), (self.le, pe, "e")):
                    if path:
                        try:
                            im = tk.PhotoImage(file=path)
                        except tk.TclError:
                            im = None
                    else:
                        im = None
                    self.imgs[key] = im
                    if im is not None:
                        lbl.config(image=im, text="")
                    else:
                        lbl.config(image=self.blank, text="Diese Szene fehlt in der Hauptfassung –\n"
                                   "sie wird aus der Ergänzung eingesetzt." if key == "m" else "(kein Bild)")
                self.status.config(text="")
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(80, self._poll)

    # ---------------------------------------------------------------- Ende
    def ok(self):
        self.result = self.params()
        self._close()

    def cancel(self):
        self.result = None
        self._close()

    def _close(self):
        self.q.put(None)
        self.destroy()


def run_framing(master, data):
    d = FramingDialog(master, data)
    d.grab_set()
    master.wait_window(d)
    return d.result
