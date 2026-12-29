"""Hilfen für kleine Bildschirme (z. B. 1280×720): Fenster an den Bildschirm anpassen und Inhalte bei
Bedarf scrollbar machen, damit wichtige Knöpfe nie außerhalb des Bildschirms liegen."""
import tkinter as tk
from tkinter import ttk

from . import theme as TH


def work_area(win):
    """Nutzbare Bildschirmgröße (Taskleiste grob abgezogen)."""
    try:
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    except tk.TclError:
        return 1920, 1040
    return sw, max(400, sh - 60)


def fit_window(win, w, h, minw, minh):
    """Startgröße und Mindestgröße höchstens so groß wie der Bildschirm; zu große Fenster oben links."""
    sw, sh = work_area(win)
    w2, h2 = min(w, sw - 20), min(h, sh - 40)
    win.minsize(min(minw, sw - 40), min(minh, sh - 60))
    if w2 < w or h2 < h:
        win.geometry(f"{w2}x{h2}+0+0")
    else:
        win.geometry(f"{w}x{h}")
    return w2 < w or h2 < h          # True = kleiner Bildschirm


class ScrollFrame(ttk.Frame):
    """Rahmen mit senkrechter Bildlaufleiste, die nur erscheint, wenn der Inhalt nicht hineinpasst.
    Inhalte kommen in .inner. Passt alles, füllt .inner die ganze Höhe (Zeilen mit weight dehnen sich wie
    gewohnt)."""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self.cv = tk.Canvas(self, highlightthickness=0, bd=0)
        TH.register(self.cv, bg="win")
        self.sb = ttk.Scrollbar(self, orient="vertical", command=self.cv.yview)
        self.cv.configure(yscrollcommand=self.sb.set)
        self.inner = ttk.Frame(self.cv)
        self._win = self.cv.create_window(0, 0, window=self.inner, anchor="nw")
        self.cv.pack(side="left", fill="both", expand=True)
        self._sb_shown = False
        self.inner.bind("<Configure>", lambda e: self._layout())
        self.cv.bind("<Configure>", lambda e: self._layout())
        # Mausrad überall im Fenster – außer über Elementen, die es selbst brauchen (Listen, Textfelder,
        # Zeitleiste, Auswahllisten)
        self.after_idle(lambda: self.winfo_toplevel().bind("<MouseWheel>", self._on_wheel, add="+"))

    def _layout(self):
        try:
            cw, ch = self.cv.winfo_width(), self.cv.winfo_height()
            need = self.inner.winfo_reqheight()
        except tk.TclError:
            return
        if cw < 2 or ch < 2:
            return
        h = max(ch, need)
        self.cv.itemconfigure(self._win, width=cw, height=h)
        self.cv.configure(scrollregion=(0, 0, cw, h))
        show = need > ch + 1
        if show != self._sb_shown:
            self._sb_shown = show
            if show:
                self.sb.pack(side="right", fill="y", before=self.cv)
            else:
                self.sb.pack_forget()
                self.cv.yview_moveto(0)

    OWN_WHEEL = ("Treeview", "Text", "Listbox", "TCombobox", "Canvas", "TScrollbar", "Scrollbar", "Spinbox",
                 "TSpinbox")

    def _on_wheel(self, e):
        if not self._sb_shown:
            return
        w = e.widget
        try:
            if isinstance(w, str) or (w is not self.cv and w.winfo_class() in self.OWN_WHEEL):
                return
            p = w
            while p is not None and p is not self:      # nur, wenn die Maus über diesem Bereich ist
                p = p.master
            if p is None:
                return
        except (tk.TclError, AttributeError):
            return
        self.cv.yview_scroll(-1 if e.delta > 0 else 1, "units")
