"""Prüf-Fenster: vor dem Schreiben Prüfpunkte entscheiden, Übergänge anhören und verschieben,
Empfangsfehler behandeln – mit Standbildern beider Fassungen."""
import copy
import os
import queue
import subprocess
import tempfile
import threading

import tkinter as tk
from tkinter import ttk

from . import ff
from .pipeline import render_at, set_error_action

ERR_NAMES = {"loss": "Zeitverlust", "gain": "Zusatzdaten", "dropout": "Aussetzer", "click": "Knackser"}
AMPEL = {"grün": ("#1a7f37", "#e6f4ea"), "gelb": ("#8a6100", "#fff4d6"), "rot": ("#b42318", "#fde7e7")}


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


class FrameGrabber:
    """Holt Standbilder im Hintergrund (ffmpeg) und liefert PNG-Pfade."""

    def __init__(self, tmpdir):
        self.tmpdir = tmpdir
        self.q = queue.Queue()
        self.done = queue.Queue()
        self.cache = {}
        threading.Thread(target=self._run, daemon=True).start()

    def request(self, tag, path, t):
        key = (path, round(max(0.0, t), 2))
        if key in self.cache:
            self.done.put((tag, self.cache[key]))
            return
        self.q.put((tag, key))

    def _run(self):
        n = 0
        while True:
            tag, key = self.q.get()
            path, t = key
            n += 1
            out = os.path.join(self.tmpdir, f"bild_{n}.png")
            try:
                ff.run([ff.FFMPEG, "-v", "error", "-nostdin", "-y", "-ss", f"{t:.3f}", "-i", path, "-map", "0:V:0",
                        "-frames:v", "1", "-vf", "scale=360:-2", out], check=False)
                res = out if os.path.exists(out) and os.path.getsize(out) > 0 else None
            except Exception:
                res = None
            self.cache[key] = res
            self.done.put((tag, res))


class ReviewDialog(tk.Toplevel):
    def __init__(self, master, data):
        super().__init__(master)
        self.data = data
        self.res = data["res"]
        self.rn, self.an = data["rn"], data["an"]
        self.checks = data.get("checks") or []
        self.rebuild = data.get("rebuild")
        self.frames = data.get("frames") or {}
        self.edit_mode = data.get("edit_mode", False)
        self._set_segs(data["segs"])
        self.result = None
        self.tmpdir = tempfile.mkdtemp(prefix="dubsync_pruefen_")
        self.W = self.res.get("bw_W", 5.0) - 3.5
        self.grabber = FrameGrabber(self.tmpdir)
        self.imgs = {}
        self.img_tag = {}
        self.title("Kontrolle vor dem Schreiben")
        self.geometry("1180x860")
        self.minsize(980, 700)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self._build()
        self._refresh()
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass
        self.after(150, self._poll_frames)
        if self.checks:
            first = next((c for c in self.checks if c["choice"] != "base"), self.checks[0])
            self.ctree.selection_set(str(first["id"]))
            self.ctree.see(str(first["id"]))

    def _set_segs(self, segs):
        self.segs = copy.deepcopy(segs)
        for s in self.segs:
            s["orig_a"] = s["a"]

    # ------------------------------------------------------------------ UI
    def _build(self):
        top = ttk.Frame(self, padding=8)
        top.pack(fill="both", expand=True)
        ttk.Label(top, text=os.path.basename(self.data["job"].en_path), font=("Segoe UI", 10, "bold")).pack(anchor="w")
        col, why = self.data.get("ampel") or ("gelb", "")
        fg, bg = AMPEL.get(col, AMPEL["gelb"])
        self.ampel = tk.Label(top, text=f"● {col.upper()}:  {why}", fg=fg, bg=bg, anchor="w", justify="left",
                              font=("Segoe UI", 10, "bold"), padx=8, pady=5, wraplength=1120)
        self.ampel.pack(fill="x", pady=(4, 2))
        diff = self.data.get("different") or []
        if diff:
            tk.Label(top, text="Achtung – die Fassungen sind sehr verschieden: " + ", ".join(diff) +
                               ". Bitte die Prüfpunkte und markierten Übergänge besonders genau prüfen.",
                     fg="#b42318", bg="#fde7e7", anchor="w", justify="left", padx=8, pady=4,
                     wraplength=1120).pack(fill="x", pady=(0, 2))
        self.summary = ttk.Label(top, text="", foreground="#555", wraplength=1120)
        self.summary.pack(anchor="w", pady=(2, 4))

        mid = ttk.Frame(top)
        mid.pack(fill="both", expand=True)
        left = ttk.Frame(mid)
        left.pack(side="left", fill="both", expand=True)
        right = ttk.LabelFrame(mid, text=" Standbilder ", padding=6)
        right.pack(side="left", fill="y", padx=(8, 0))

        # Prüfpunkte
        cf = ttk.LabelFrame(left, text=" Prüfpunkte – hier ist DubSync nicht sicher, bitte entscheiden ", padding=6)
        cf.pack(fill="x")
        self.ctree = ttk.Treeview(cf, columns=("nr", "art", "zeit", "befund", "wahl"), show="headings", height=5)
        for c, t, w in (("nr", "#", 34), ("art", "Art", 190), ("zeit", "Zeit", 170), ("befund", "Befund", 320),
                        ("wahl", "Entscheidung", 200)):
            self.ctree.heading(c, text=t)
            self.ctree.column(c, width=w, stretch=c == "befund")
        self.ctree.tag_configure("changed", foreground="#0b5cad")
        self.ctree.pack(fill="x")
        self.ctree.bind("<<TreeviewSelect>>", lambda e: self._check_sel())
        self.cdetail = ttk.Label(cf, text="", foreground="#333", wraplength=760, justify="left")
        self.cdetail.pack(anchor="w", pady=(4, 0))
        self.copts = ttk.Frame(cf)
        self.copts.pack(fill="x", pady=(4, 0))
        if not self.checks:
            ttk.Label(cf, text="Keine – alles eindeutig.", foreground="#1a7f37").pack(anchor="w")

        # Übergänge
        tf = ttk.LabelFrame(left, text=" Übergänge ", padding=6)
        tf.pack(fill="both", expand=True, pady=(6, 0))
        cols = ("nr", "zeit", "art", "hinweis", "versch")
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", height=9)
        for c, t, w in (("nr", "#", 40), ("zeit", "Zeit", 110), ("art", "Übergang", 230),
                        ("hinweis", "Hinweis", 380), ("versch", "Verschoben", 90)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, stretch=c == "hinweis")
        self.tree.tag_configure("warn", foreground="#b35900")
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._sel_changed())
        self.tree.bind("<Double-1>", lambda e: self.play())

        ctl = ttk.Frame(left, padding=(0, 6))
        ctl.pack(fill="x")
        ttk.Button(ctl, text="▶ Anhören", command=self.play).pack(side="left")
        ttk.Button(ctl, text="■ Stopp", command=stop_wav).pack(side="left", padx=4)
        ttk.Label(ctl, text="   Verschieben:").pack(side="left")
        for ms in (-500, -100, -10, 10, 100, 500):
            ttk.Button(ctl, text=f"{ms:+d} ms", width=8, command=lambda m=ms: self.shift(m / 1000)) \
                .pack(side="left", padx=1)
        ttk.Button(ctl, text="Zurücksetzen", command=self.reset).pack(side="left", padx=6)
        self.info = ttk.Label(left, text="", foreground="#555", wraplength=760)
        self.info.pack(anchor="w")

        title = " Kleine Schnittunterschiede (keine TV-Aufnahme) " if self.edit_mode else " Empfangsfehler "
        ef = ttk.LabelFrame(left, text=title, padding=6)
        ef.pack(fill="x", pady=(6, 0))
        self.etree = ttk.Treeview(ef, columns=("nr", "art", "zeit", "laenge", "aktion"), show="headings", height=4)
        for c, t, w in (("nr", "#", 40), ("art", "Art", 120), ("zeit", "Zeit", 110), ("laenge", "Länge", 90),
                        ("aktion", "Behandlung", 340)):
            self.etree.heading(c, text=t)
            self.etree.column(c, width=w, stretch=c == "aktion")
        self.etree.pack(side="left", fill="x", expand=True)
        eb = ttk.Frame(ef)
        eb.pack(side="left", padx=6)
        if not self.edit_mode:
            ttk.Button(eb, text="Übernehmen", command=lambda: self.err_action("keep"), width=20).pack(pady=1)
            ttk.Button(eb, text=f"{self.rn} einsetzen", command=lambda: self.err_action("bridge"),
                       width=20).pack(pady=1)
        ttk.Button(eb, text="Zur Stelle springen", command=self.goto_err, width=20).pack(pady=1)

        # Standbilder
        self.cap_e = ttk.Label(right, text=f"Referenz ({self.rn})", font=("Segoe UI", 9, "bold"))
        self.cap_e.pack(anchor="w")
        self.img_e = tk.Label(right, text="—", width=46, height=12, bg="#222", fg="#ddd")
        self.img_e.pack(pady=(2, 8))
        self.cap_g = ttk.Label(right, text=f"Anzupassen ({self.an})", font=("Segoe UI", 9, "bold"))
        self.cap_g.pack(anchor="w")
        self.img_g = tk.Label(right, text="—", width=46, height=12, bg="#222", fg="#ddd")
        self.img_g.pack(pady=(2, 4))
        self.img_info = ttk.Label(right, text="Prüfpunkt oder Übergang auswählen.", foreground="#555",
                                  wraplength=330, justify="left")
        self.img_info.pack(anchor="w")

        bot = ttk.Frame(self, padding=8)
        bot.pack(fill="x")
        ttk.Button(bot, text="✔ Alles in Ordnung – Spur erstellen", command=self.ok).pack(side="right")
        ttk.Button(bot, text="Abbrechen", command=self.cancel).pack(side="right", padx=6)

    # ------------------------------------------------------------ Anzeige
    def _summary(self):
        ins = [s for s in self.segs if s["src"] == "en" and not s.get("glitch")]
        errs = self.res.get("errors", [])
        changed = sum(1 for c in self.checks if c["choice"] != c["default"])
        txt = (f"{len(self.checks)} Prüfpunkt(e)" + (f" ({changed} geändert)" if changed else "") +
               f" · {len(self.segs) - 1} Übergänge · {len(ins)} Stellen mit {self.rn} "
               f"({sum(s['b'] - s['a'] for s in ins):.1f} s) · {len(errs)} "
               + ("Schnittunterschied(e)" if self.edit_mode else "Empfangsfehler") +
               ".  Erst mit „Alles in Ordnung“ wird geschrieben.")
        self.summary.config(text=txt)

    def _kind(self, i):
        L, R = self.segs[i - 1], self.segs[i]
        name = {"de": self.an, "en": self.rn, "sil": "Stille"}
        k = f"{name[L['src']]} → {name[R['src']]}"
        if L["src"] == "de" and R["src"] == "de":
            k += " (umgestellt)" if R.get("reorder") or L.get("reorder") else " (Szene entfernt)"
        return k

    def _hint(self, i):
        L, R = self.segs[i - 1], self.segs[i]
        parts = []
        cid = R.get("check") or L.get("check")
        if cid:
            parts.append(f"Prüfpunkt {cid}")
        e = R.get("err") or L.get("err")
        if e:
            parts.append(("Schnittunterschied" if e.get("edit") else "Empfangsfehler") +
                         f": {ERR_NAMES.get(e['type'], '')} {e['ms']:.1f} ms")
        if R.get("bridge"):
            parts.append(f"Brücke ({self.rn}) über einen Schnitt mitten in Sprache")
        m = R.get("moved_in") or L.get("moved_out")
        if m:
            t = f"mitten in Sprache ({self.an}) – bitte anhören" if m["de_speech"] else "in Sprechpause"
            if abs(m["moved"]) > 0.005:
                t += f", automatisch um {abs(m['moved']) * 1000:.0f} ms verschoben"
            parts.append(t)
        if R.get("level_jump") is not None:
            parts.append(f"Pegelsprung {R['level_jump']:+.0f} dB – bitte anhören")
        if R.get("video_bad") or L.get("video_bad"):
            parts.append("Bild passt nicht zur Referenz – bitte prüfen")
        return "; ".join(parts)

    def _refresh(self, keep_sel=None):
        self._summary()
        self.tree.delete(*self.tree.get_children())
        for i in range(1, len(self.segs)):
            mv = (self.segs[i]["a"] - self.segs[i].get("orig_a", self.segs[i]["a"])) * 1000
            hint = self._hint(i)
            warn = any(x in hint for x in ("mitten in Sprache", "Empfangsfehler", "Bild passt", "Pegelsprung",
                                           "Prüfpunkt"))
            self.tree.insert("", "end", iid=str(i), values=(i, ff.fmt_time(self.segs[i]["a"]), self._kind(i), hint,
                                                            f"{mv:+.0f} ms" if abs(mv) >= 0.5 else ""),
                             tags=("warn",) if warn else ())
        self.etree.delete(*self.etree.get_children())
        for n, e in enumerate(self.res.get("errors", [])):
            art = ("fehlt" if e["type"] == "loss" else "zu viel") if e.get("edit") else \
                ERR_NAMES.get(e["type"], e["type"])
            self.etree.insert("", "end", iid=f"e{n}", values=(n + 1, art, ff.fmt_time(e["at"]), f"{e['ms']:.1f} ms",
                                                               e.get("action", "")))
        sel_c = self.ctree.selection()
        self.ctree.delete(*self.ctree.get_children())
        for c in self.checks:
            lab = next((o["label"] for o in c["opts"] if o["key"] == c["choice"]), c["choice"])
            if c["choice"] != c["default"]:
                lab += " (geändert)"
            self.ctree.insert("", "end", iid=str(c["id"]),
                              values=(c["id"], c["title"], f"{ff.fmt_time(c['a'])} – {ff.fmt_time(c['b'])}",
                                      c["detail"], lab), tags=("changed",) if c["choice"] != c["default"] else ())
        if sel_c and self.ctree.exists(sel_c[0]):
            self.ctree.selection_set(sel_c[0])
        if keep_sel and self.tree.exists(keep_sel):
            self.tree.selection_set(keep_sel)
            self.tree.see(keep_sel)

    # ------------------------------------------------------------ Prüfpunkte
    def _cur_check(self):
        sel = self.ctree.selection()
        if not sel:
            return None
        return next((c for c in self.checks if str(c["id"]) == sel[0]), None)

    def _check_sel(self):
        c = self._cur_check()
        for w in self.copts.winfo_children():
            w.destroy()
        if c is None:
            self.cdetail.config(text="")
            return
        ttk.Label(self.copts, text="Entscheidung:").pack(side="left")
        self._cvar = tk.StringVar(value=c["choice"])
        for o in c["opts"]:
            rb = ttk.Radiobutton(self.copts, text=o["label"] + (" (Vorschlag)" if o["key"] == c["default"] else ""),
                                 value=o["key"], variable=self._cvar,
                                 command=lambda c=c: self._set_choice(c, self._cvar.get()))
            rb.pack(side="left", padx=6)
            if self.rebuild is None:
                rb.state(["disabled"])
        ttk.Button(self.copts, text="▶ Ende", width=10, command=lambda: self.play_at(c["b"])).pack(side="right")
        ttk.Button(self.copts, text="▶ Mitte", width=10,
                   command=lambda: self.play_at((c["a"] + c["b"]) / 2)).pack(side="right", padx=2)
        ttk.Button(self.copts, text="▶ Anfang", width=10, command=lambda: self.play_at(c["a"])).pack(side="right")
        self.cdetail.config(text=f"Prüfpunkt {c['id']} – {c['title']} ({ff.fmt_time(c['a'])} – {ff.fmt_time(c['b'])}, "
                                 f"{c['b'] - c['a']:.1f} s): {c['detail']}")
        if self.rebuild is None:
            self.info.config(text="Bei einem geladenen Projekt ohne Prüfdaten lassen sich Prüfpunkte nicht ändern.")
        self._show_frames_check(c)

    def _set_choice(self, c, key):
        if key == c["choice"]:
            return
        moved = any(abs(s["a"] - s.get("orig_a", s["a"])) > 1e-6 for s in self.segs)
        old = c["choice"]
        c["choice"] = key
        try:
            self.config(cursor="watch")
            self.update_idletasks()
            segs = self.rebuild()
        except Exception as e:
            c["choice"] = old
            self.info.config(text=f"Änderung nicht möglich: {e}")
            return
        finally:
            self.config(cursor="")
        self._set_segs(segs)
        self._refresh()
        self.info.config(text=f"Prüfpunkt {c['id']}: „{next(o['label'] for o in c['opts'] if o['key'] == key)}“ "
                              "übernommen." + (" Manuelle Verschiebungen wurden zurückgesetzt." if moved else ""))
        self._show_frames_check(c)

    def _seg_at(self, t, segs=None):
        for s in (segs or self.segs):
            if s["a"] <= t < s["b"]:
                return s
        return None

    def _show_frames_check(self, c):
        t = (c["a"] + c["b"]) / 2
        opt = next((o for o in c["opts"] if o["key"] == c["choice"]), {})
        d = opt.get("d")
        if d is None:     # „behalten“ oder Referenz-Ton: zeigen, was die anzupassende Fassung dort hätte
            alt = next((o for o in c["opts"] if o.get("d") is not None), None)
            base = self._seg_at(t, self.res.get("base") or [])
            d = alt["d"] if alt is not None and opt.get("src") != "base" else (
                base["d"] if base is not None and base["src"] == "de" else None)
        self._show_frames(t, d, f"Mitte von Prüfpunkt {c['id']} ({ff.fmt_time(t)})")

    # ------------------------------------------------------------ Standbilder
    def _show_frames(self, t, d, txt):
        fi = self.frames
        self.img_info.config(text=txt)
        if fi.get("en_video"):
            self._req("e", fi["en_video"], t + fi.get("en_off", 0.0))
        else:
            self._set_img("e", None, "kein Video")
        if fi.get("de_video") and d is not None:
            ratio = fi.get("ratio", 1.0) or 1.0
            x = t + d
            if fi.get("de_map") is not None:        # schwankendes Tempo: entzerrte Zeit -> Zeit der Datei
                x = float(fi["de_map"].w2x(x))
            self._req("g", fi["de_video"], x / ratio + fi.get("de_off", 0.0))
        else:
            self._set_img("g", None, "kein Video" if not fi.get("de_video") else f"an dieser Stelle {self.rn}-Ton")

    def _req(self, which, path, t):
        tag = f"{which}{id(path)}{t:.2f}"
        self.img_tag[which] = tag
        lbl = self.img_e if which == "e" else self.img_g
        lbl.config(text="Bild wird geladen …", image="")
        self.grabber.request(tag, path, t)

    def _set_img(self, which, png, txt=""):
        lbl = self.img_e if which == "e" else self.img_g
        if png:
            try:
                img = tk.PhotoImage(file=png)
                self.imgs[which] = img
                lbl.config(image=img, text="", width=img.width(), height=img.height())
                return
            except tk.TclError:
                txt = "Bild nicht lesbar"
        self.imgs.pop(which, None)
        lbl.config(image="", text=txt or "kein Bild", width=46, height=12)

    def _poll_frames(self):
        try:
            while True:
                tag, png = self.grabber.done.get_nowait()
                for which in ("e", "g"):
                    if self.img_tag.get(which) == tag:
                        self._set_img(which, png, "" if png else "Bild nicht verfügbar")
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(150, self._poll_frames)

    # ------------------------------------------------------------- Übergänge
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
        t = min(R["b"] - 0.05, R["a"] + 0.5)
        src = R if R["src"] == "de" else (L if L["src"] == "de" else None)
        d = src["d"] if src is not None else None
        side = "nach" if R["src"] == "de" else ("vor" if L["src"] == "de" else "")
        if src is L:
            t = max(L["a"] + 0.05, R["a"] - 0.5)
        self._show_frames(t, d, f"Übergang {i}: Bild {side} dem Übergang ({ff.fmt_time(t)})")

    def play_at(self, t):
        p = os.path.join(self.tmpdir, f"stelle_{int(t * 1000)}.wav")
        try:
            _, missing = render_at(self.res, self.segs, t, p)
            if missing:
                self.info.config(text="Hinweis: Für einen Teil dieser Stelle liegt keine Hörprobe vor.")
            if not play_wav(p):
                self.info.config(text=f"Kein Abspielprogramm gefunden – Datei: {p}")
        except Exception as e:
            self.info.config(text=f"Hörprobe nicht möglich: {e}")

    def play(self):
        i = self._cur()
        if i is None:
            return
        self.play_at(self.segs[i]["a"])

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
        if self.res.get("base") is not None:      # auch in der Grundliste merken (bleibt bei Prüfpunkt-Änderungen)
            self.res["base"] = set_error_action(self.res["base"], e, action, self.res)
        for s in self.segs:
            s.setdefault("orig_a", s["a"])
        self._refresh()

    def goto_err(self):
        e = self._err()
        if e is None or len(self.segs) < 2:
            return
        best = min(range(1, len(self.segs)), key=lambda i: abs(self.segs[i]["a"] - e["at"]))
        self.tree.selection_set(str(best))
        self.tree.see(str(best))

    def ok(self):
        stop_wav()
        self.result = [{k: v for k, v in s.items() if k != "orig_a"} for s in self.segs]
        self.destroy()

    def cancel(self):
        stop_wav()
        self.result = None
        self.destroy()


def run_review(master, data):
    d = ReviewDialog(master, data)
    master.wait_window(d)
    return d.result
