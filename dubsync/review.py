"""Prüf-Fenster: Übergänge vor dem Schreiben anhören, verschieben, Empfangsfehler behandeln."""
import copy
import os
import subprocess
import tempfile

import tkinter as tk
from tkinter import ttk

from . import ff
from .pipeline import render_preview, set_error_action

ERR_NAMES = {"loss": "Zeitverlust", "gain": "Zusatzdaten", "dropout": "Aussetzer", "click": "Knackser"}


def play_wav(path):
    """WAV abspielen (Windows: winsound, sonst ffplay/aplay)."""
    if os.name == "nt":
        import winsound
        winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
        return True
    for cmd in (["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", path], ["aplay", "-q", path]):
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            continue
    return False


def stop_wav():
    if os.name == "nt":
        import winsound
        winsound.PlaySound(None, winsound.SND_PURGE)


class ReviewDialog(tk.Toplevel):
    def __init__(self, master, data):
        super().__init__(master)
        self.data = data
        self.res = data["res"]
        self.rn, self.an = data["rn"], data["an"]
        self.segs = copy.deepcopy(data["segs"])
        for s in self.segs:
            s["orig_a"] = s["a"]
        self.result = None
        self.tmpdir = tempfile.mkdtemp(prefix="dubsync_pruefen_")
        self.W = self.res.get("bw_W", 5.0) - 3.5
        self.title("Kontrolle vor dem Schreiben")
        self.geometry("1000x660")
        self.transient(master)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self._build()
        self._refresh()

    # ------------------------------------------------------------------ UI
    def _build(self):
        top = ttk.Frame(self, padding=8)
        top.pack(fill="both", expand=True)
        ins = [s for s in self.segs if s["src"] == "en" and not s.get("glitch")]
        errs = self.res.get("errors", [])
        ttk.Label(top, text=f"{os.path.basename(self.data['job'].en_path)}", font=("Segoe UI", 10, "bold")) \
            .pack(anchor="w")
        ttk.Label(top, text=f"{len(self.segs) - 1} Übergänge · {len(ins)} Stellen mit {self.rn} "
                            f"({sum(s['b'] - s['a'] for s in ins):.1f} s) · {len(errs)} Empfangsfehler.  "
                            "Übergang auswählen, anhören und bei Bedarf verschieben. Erst danach wird geschrieben.",
                  foreground="#555", wraplength=960).pack(anchor="w", pady=(0, 6))
        cols = ("nr", "zeit", "art", "hinweis", "versch")
        self.tree = ttk.Treeview(top, columns=cols, show="headings", height=12)
        for c, t, w in (("nr", "#", 40), ("zeit", "Zeit", 110), ("art", "Übergang", 260),
                        ("hinweis", "Hinweis", 420), ("versch", "Verschoben", 100)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, stretch=c == "hinweis")
        self.tree.tag_configure("warn", foreground="#b35900")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._sel_changed())
        self.tree.bind("<Double-1>", lambda e: self.play())

        ctl = ttk.Frame(top, padding=(0, 6))
        ctl.pack(fill="x")
        ttk.Button(ctl, text="▶ Anhören", command=self.play).pack(side="left")
        ttk.Button(ctl, text="■ Stopp", command=stop_wav).pack(side="left", padx=4)
        ttk.Label(ctl, text="   Verschieben:").pack(side="left")
        for ms in (-500, -100, -10, 10, 100, 500):
            ttk.Button(ctl, text=f"{ms:+d} ms", width=8, command=lambda m=ms: self.shift(m / 1000)) \
                .pack(side="left", padx=1)
        ttk.Button(ctl, text="Zurücksetzen", command=self.reset).pack(side="left", padx=6)
        self.info = ttk.Label(top, text="", foreground="#555")
        self.info.pack(anchor="w")

        ef = ttk.LabelFrame(top, text=" Empfangsfehler ", padding=6)
        ef.pack(fill="x", pady=(6, 0))
        self.etree = ttk.Treeview(ef, columns=("nr", "art", "zeit", "laenge", "aktion"), show="headings", height=5)
        for c, t, w in (("nr", "#", 40), ("art", "Art", 120), ("zeit", "Zeit", 110), ("laenge", "Länge", 90),
                        ("aktion", "Behandlung", 380)):
            self.etree.heading(c, text=t)
            self.etree.column(c, width=w, stretch=c == "aktion")
        self.etree.pack(side="left", fill="x", expand=True)
        eb = ttk.Frame(ef)
        eb.pack(side="left", padx=6)
        ttk.Button(eb, text="Übernehmen", command=lambda: self.err_action("keep"), width=20).pack(pady=1)
        ttk.Button(eb, text=f"{self.rn} einsetzen", command=lambda: self.err_action("bridge"), width=20).pack(pady=1)
        ttk.Button(eb, text="Zur Stelle springen", command=self.goto_err, width=20).pack(pady=1)

        bot = ttk.Frame(self, padding=8)
        bot.pack(fill="x")
        ttk.Button(bot, text="✔ Alles in Ordnung – Spur erstellen", command=self.ok).pack(side="right")
        ttk.Button(bot, text="Abbrechen", command=self.cancel).pack(side="right", padx=6)

    def _kind(self, i):
        L, R = self.segs[i - 1], self.segs[i]
        name = {"de": self.an, "en": self.rn, "sil": "Stille"}
        k = f"{name[L['src']]} → {name[R['src']]}"
        if L["src"] == "de" and R["src"] == "de":
            k += " (umgestellt)" if R.get("reorder") or L.get("reorder") else " (Szene entfernt)"
        return k

    def _hint(self, i):
        L, R = self.segs[i - 1], self.segs[i]
        e = R.get("err") or L.get("err")
        if e:
            return f"Empfangsfehler: {ERR_NAMES.get(e['type'], '')} {e['ms']:.1f} ms"
        if R.get("bridge"):
            return f"Brücke ({self.rn}) über einen Schnitt mitten in Sprache"
        if L.get("bridge"):
            return "Ende der Brücke"
        m = R.get("moved_in") or L.get("moved_out")
        if m:
            t = f"mitten in Sprache ({self.an}) – bitte anhören" if m["de_speech"] else "in Sprechpause"
            if abs(m["moved"]) > 0.005:
                t += f", automatisch um {abs(m['moved']) * 1000:.0f} ms verschoben"
            return t
        if R.get("err") is None and R["src"] == "de" and R.get("xf", 0) >= 0.15:
            return "weiche Überblendung"
        return ""

    def _refresh(self, keep_sel=None):
        self.tree.delete(*self.tree.get_children())
        for i in range(1, len(self.segs)):
            mv = (self.segs[i]["a"] - self.segs[i].get("orig_a", self.segs[i]["a"])) * 1000
            hint = self._hint(i)
            if self.segs[i].get("video_bad") or self.segs[i - 1].get("video_bad"):
                hint = ("Bild passt nicht zur Referenz – bitte prüfen; " + hint).rstrip("; ")
            tag = ("warn",) if "mitten in Sprache" in hint or "Empfangsfehler" in hint or "Bild passt" in hint else ()
            self.tree.insert("", "end", iid=str(i), values=(i, ff.fmt_time(self.segs[i]["a"]), self._kind(i), hint,
                                                            f"{mv:+.0f} ms" if abs(mv) >= 0.5 else ""), tags=tag)
        self.etree.delete(*self.etree.get_children())
        for n, e in enumerate(self.res.get("errors", [])):
            self.etree.insert("", "end", iid=f"e{n}", values=(n + 1, ERR_NAMES.get(e["type"], e["type"]),
                                                               ff.fmt_time(e["at"]), f"{e['ms']:.1f} ms",
                                                               e.get("action", "")))
        if keep_sel and self.tree.exists(keep_sel):
            self.tree.selection_set(keep_sel)
            self.tree.see(keep_sel)

    def _cur(self):
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def _sel_changed(self):
        i = self._cur()
        if i is None:
            return
        L, R = self.segs[i - 1], self.segs[i]
        self.info.config(text=f"Übergang {i}: {ff.fmt_time(R['a'])} · Überblendung {R.get('xf', 0) * 1000:.0f} ms · "
                              f"verschiebbar zwischen {ff.fmt_time(max(L['a'] + 0.05, R.get('orig_a', R['a']) - self.W))} "
                              f"und {ff.fmt_time(min(R['b'] - 0.05, R.get('orig_a', R['a']) + self.W))}")

    # ------------------------------------------------------------- Aktionen
    def play(self):
        i = self._cur()
        if i is None:
            return
        p = os.path.join(self.tmpdir, f"uebergang_{i}.wav")
        try:
            render_preview(self.res, self.segs, i, p)
            if not play_wav(p):
                self.info.config(text=f"Kein Abspielprogramm gefunden – Datei: {p}")
        except Exception as e:
            self.info.config(text=f"Hörprobe nicht möglich: {e}")

    def shift(self, dt):
        i = self._cur()
        if i is None:
            return
        L, R = self.segs[i - 1], self.segs[i]
        o = R.get("orig_a", R["a"])
        t = R["a"] + dt
        t = max(L["a"] + 0.05, o - self.W, min(t, R["b"] - 0.05, o + self.W))
        L["b"] = R["a"] = t
        self._refresh(str(i))
        self._sel_changed()

    def reset(self):
        i = self._cur()
        if i is None:
            return
        self.segs[i - 1]["b"] = self.segs[i]["a"] = self.segs[i].get("orig_a", self.segs[i]["a"])
        self._refresh(str(i))

    def _err(self):
        sel = self.etree.selection()
        if not sel:
            return None
        return self.res["errors"][int(sel[0][1:])]

    def err_action(self, action):
        e = self._err()
        if e is None:
            return
        if e["type"] == "gain":
            self.info.config(text="Zusatzdaten werden immer entfernt (sonst wäre die Spur asynchron).")
            return
        self.segs = set_error_action(self.segs, e, action, self.res)
        for s in self.segs:
            s.setdefault("orig_a", s["a"])
        self._refresh()

    def goto_err(self):
        e = self._err()
        if e is None:
            return
        best = min(range(1, len(self.segs)), key=lambda i: abs(self.segs[i]["a"] - e["at"]))
        self.tree.selection_set(str(best))
        self.tree.see(str(best))

    def ok(self):
        stop_wav()
        self.result = self.segs
        self.destroy()

    def cancel(self):
        stop_wav()
        self.result = None
        self.destroy()


def run_review(master, data):
    d = ReviewDialog(master, data)
    master.wait_window(d)
    return d.result
