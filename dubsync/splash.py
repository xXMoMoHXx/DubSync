"""Ladefenster beim Start: Logo, Version, laufender Balken und was gerade geladen wird.

Die schweren Module (NumPy, Analyse, Oberfläche) werden in einem Hintergrund-Thread importiert, damit der
Balken dabei flüssig weiterläuft. Bei der EXE zeigt PyInstaller schon vor Python ein Startbild; das wird
hier nahtlos übernommen und geschlossen.
"""
import importlib
import os
import sys
import threading
import time
import tkinter as tk

from . import branding as B

W, H = 520, 300
STEPS = [
    ("numpy", "Rechenmodule werden geladen …"),
    ("dubsync.ff", "Werkzeuge werden gesucht …"),
    ("dubsync.analysis", "Analyse wird vorbereitet …"),
    ("dubsync.pipeline", "Daten werden geladen …"),
    ("dubsync.editor", "Kontrollfenster wird vorbereitet …"),
    ("dubsync.gui", "Oberfläche wird vorbereitet …"),
]
FONT = "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"


def _close_pyi_splash():
    try:
        import pyi_splash          # nur in der EXE vorhanden
        pyi_splash.close()
    except Exception:              # noqa: BLE001
        pass


class Splash:
    """Das Logo selbst ist die Ladeanzeige: Linien und Haken sind erst grau und füllen sich von links nach
    rechts mit Farbe (mit Lichtschimmer an der Kante). Am Zusammenlauf leuchtet der Punkt auf, zum Schluss
    ploppt der Haken. Alles aus fertigen Bildern zusammengesetzt – braucht kaum Rechenzeit."""
    S, LX, LY = 150, 40, 57

    def __init__(self):
        self.root = tk.Tk()
        # Das Ladefenster darf NICHT das Standard-Fenster von tkinter werden: sonst hängen sich später alle
        # Variablen und Stile des Hauptfensters an dieses (kurzlebige) Fenster und sind danach leer.
        if getattr(tk, "_default_root", None) is self.root:
            tk._default_root = None
        r = self.root
        r.withdraw()
        r.overrideredirect(True)
        r.title(B.APP)
        B.set_icon(r)
        S = self.S
        self.cv = tk.Canvas(r, width=W, height=H, highlightthickness=0, bd=0, bg="#1b1f52")
        self.cv.pack()
        img = lambda f: tk.PhotoImage(master=r, file=B.res(f))      # noqa: E731
        self.bg = img("splash_bg.png")
        self.gray, self.color = img("logo_grau.png"), img("logo_farbe.png")
        self.shine = [img(f"schimmer_{k}.png") for k in (1, 2, 3)]
        self.dots = [img(f"punkt_{k}.png") for k in range(1, 6)]
        self.check = img("haken_gross.png")
        self.cv.create_image(0, 0, image=self.bg, anchor="nw")
        self.disp = tk.PhotoImage(master=r, width=S, height=S)
        self.cv.create_image(self.LX, self.LY, image=self.disp, anchor="nw")
        self.dot = self.cv.create_image(self.LX, self.LY, anchor="nw")
        self.chk = self.cv.create_image(self.LX, self.LY, anchor="nw")
        self.cv.create_text(217, 162, text=f"Version {B.VERSION}", anchor="sw", fill="#c9bfff", font=(FONT, 14))
        self.txt = self.cv.create_text(40, H - 30, text="DubSync wird gestartet …", anchor="w", fill="#d9d4ff",
                                       font=(FONT, 9))
        self._paint(0.0)
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        r.geometry(f"{W}x{H}+{(sw - W) // 2}+{(sh - H) // 2}")
        r.deiconify()
        r.attributes("-topmost", True)
        r.update()
        _close_pyi_splash()
        self.frac = 0.0          # Ziel-Fortschritt 0..1 (vom Laden)
        self.shown = 0.0         # angezeigter Fortschritt (weich nachgeführt)
        self.status = "DubSync wird gestartet …"
        self.t0 = time.perf_counter()
        self.done = False
        self.error = None
        self._pop = None         # Zeitpunkt, an dem der Haken ploppt

    def _copy(self, src, x0, x1):
        x0, x1 = max(0, int(x0)), min(self.S, int(x1))
        if x1 > x0:
            self.disp.tk.call(self.disp, "copy", src, "-from", x0, 0, x1, self.S, "-to", x0, 0)

    def _paint(self, p):
        S = self.S
        edge = S * (0.08 + 0.92 * p)
        self.disp.blank()
        self._copy(self.gray, 0, S)
        self._copy(self.color, 0, edge)
        if 0.0 < p < 1.0:                                    # weicher Lichtschimmer an der Farbkante
            for img, w in zip(self.shine, (10, 6, 2)):
                self._copy(img, edge - w, edge + w)
        k = int(max(0.0, min(1.0, (edge / S - 0.48) / 0.12)) * 5 + 0.5)
        self.cv.itemconfigure(self.dot, image=self.dots[k - 1] if k > 0 else "")

    def _animate(self):
        if self.done:
            return
        now = time.perf_counter()
        target = min(self.frac, (now - self.t0) / 1.3)      # Füllen dauert mindestens ~1,3 s
        self.shown += (target - self.shown) * 0.12
        if target >= 1.0 and self.shown > 0.995:
            self.shown = 1.0
        self._paint(self.shown)
        if self.shown >= 1.0 and self._pop is None:
            self._pop = now
        if self._pop is not None:
            self.cv.itemconfigure(self.chk, image=self.check if now - self._pop < 0.18 else "")
        if self.status == "Fertig":
            self.cv.itemconfigure(self.txt, text="Fertig")
        else:
            dots = "." * (1 + int((now - self.t0) * 3) % 3)
            self.cv.itemconfigure(self.txt, text=self.status.rstrip(" …").rstrip(".") + " " + dots)
        self._aid = self.root.after(16, self._animate)

    def _load(self):
        try:
            n = len(STEPS)
            for i, (mod, msg) in enumerate(STEPS):
                self.status = msg
                importlib.import_module(mod)
                self.frac = (i + 1) / (n + 1) * 0.95
        except Exception as e:     # noqa: BLE001 – Fehler zeigt danach das Hauptfenster bzw. Python selbst
            self.error = e
        self._loaded = True

    def _wait(self, cond, limit=30.0):
        t_end = time.perf_counter() + limit
        while not cond() and time.perf_counter() < t_end:
            self.root.update()
            time.sleep(0.01)

    def run(self, make_app):
        """Module laden (Hintergrund), dann make_app() im Hauptthread aufrufen und das Fenster zeigen."""
        self._loaded = False
        threading.Thread(target=self._load, daemon=True).start()
        self._animate()
        self._wait(lambda: self._loaded, limit=3600)
        if self.error is not None:
            self.close()
            raise self.error
        self.status = "Fenster wird aufgebaut …"
        self._wait(lambda: False, limit=0.05)
        app = make_app()
        self.frac = 1.0
        self.status = "Fertig"
        self._wait(lambda: self._pop is not None and time.perf_counter() - self._pop > 0.45, limit=4.0)
        self.close()
        return app

    def close(self):
        self.done = True
        try:
            if getattr(self, "_aid", None):
                self.root.after_cancel(self._aid)
        except tk.TclError:
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

def start(make_app):
    """Ladefenster zeigen, Programm laden, Hauptfenster zurückgeben. Ohne Bildschirm einfach direkt."""
    if os.environ.get("DUBSYNC_NO_SPLASH"):
        _close_pyi_splash()
        return make_app()
    try:
        sp = Splash()
    except Exception:              # noqa: BLE001
        _close_pyi_splash()
        return make_app()
    return sp.run(make_app)

