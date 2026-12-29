"""Fenster-Oberfläche (tkinter) mit Warteschlange."""
import json
import time
import os
import sys
import queue
import threading
import traceback
import webbrowser

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk, filedialog, messagebox

from . import ff, output as O, speech as SP, translate as TR, branding as B, tray as TRAY, theme as TH, scrollframe as SF, export as EXP
from .pipeline import Job, run_job

from .version import VERSION
APP = B.APP                 # „DubSync“ – überall im Programm
APP_FULL = B.APP_FULL       # „DubSync by MoMoH“ – nur im Über-Fenster
CLOSE_MODES = {"Jedes Mal fragen": "ask", "In die Taskleiste verkleinern": "taskbar",
               "In den Infobereich verkleinern (neben der Uhr)": "tray", "DubSync beenden": "quit"}
MEDIA_TYPES = [
    ("Video- und Audiodateien", "*.mkv *.mp4 *.m4v *.avi *.mov *.ts *.m2ts *.mts *.vob *.mpg *.mpeg *.wmv "
                                "*.webm *.flv *.ogm *.ogv *.3gp *.ac3 *.eac3 *.ec3 *.dts *.dtshd *.thd *.truehd "
                                "*.mlp *.mka *.mp3 *.mp2 *.aac *.m4a *.flac *.wav *.w64 *.opus *.ogg *.wma "
                                "*.aiff *.aif *.ape *.wv *.tta *.mpa"),
    ("Alle Dateien", "*.*"),
]
CHANNEL_CHOICES = {"Automatisch – beste der beiden (Pseudo-Hochrechnung)": "best",
                   "Wie anzupassende Spur (kein Hochrechnen)": "auto", "Stereo (2.0)": "stereo", "5.1": "5.1", "7.1": "7.1",
                   "Mono": "mono"}
SR_CHOICES = {"Automatisch": 0, "48000 Hz": 48000, "44100 Hz": 44100, "96000 Hz": 96000}
PLEASE = "— bitte wählen —"
SENS_MODES = {"Normal": "normal",
              "Tolerant – alte Filme, schwankende Geschwindigkeit, andere Abmischung": "tolerant"}
ERR_MODES = {"übernehmen (zeitlich exakt)": "keep", "durch Referenz-Ton ersetzen": "bridge",
             "glätten (kurze Fehler überblenden)": "smooth"}
AUTO_SUBS = "Automatisch erstellen (Spracherkennung + Übersetzung)"


def settings_path():
    return os.path.join(B.data_dir(), "einstellungen.json")


def _early_setting(key, default):
    """Einstellung schon vor dem Aufbau des Fensters lesen (Darstellung, Schriftgröße)."""
    try:
        with open(settings_path(), encoding="utf-8") as f:
            v = json.load(f).get(key, default)
    except Exception:       # noqa: BLE001
        return default
    if key == "theme_mode":
        return TH.MODES.get(v, v if v in ("light", "dark", "system") else default)
    return v


def open_path(p):
    try:
        if os.name == "nt":
            os.startfile(p)  # noqa
        else:
            webbrowser.open("file://" + os.path.abspath(p))
    except Exception as e:
        messagebox.showerror(APP, str(e))


class FormatDialog(tk.Toplevel):
    """Fragt nach dem Zielformat."""

    def __init__(self, master, current):
        super().__init__(master)
        self.title("Zielformat wählen")
        self.result = None
        self.transient(master)
        self.grab_set()
        ttk.Label(self, text="In welchem Format soll die neue Tonspur gespeichert werden?",
                  padding=10).pack(anchor="w")
        self.var = tk.StringVar(value=current if current in O.FORMAT_NAMES else O.FORMAT_NAMES[1])
        info = {
            O.SAME_AS_GERMAN: "gleicher Codec wie die anzupassende Quelle (TrueHD/DTS-HD → FLAC)",
            "FLAC (verlustfrei, empfohlen)": "keine Qualitätsverluste, bis 7.1 – ideal für MKV",
            "AC3 (Dolby Digital)": "läuft auf praktisch jedem Gerät, bis 5.1",
            "E-AC3 (Dolby Digital Plus)": "bessere Qualität als AC3, bis 5.1",
            "DTS (Kern, experimentell)": "DTS-Kern, Encoder experimentell, bis 5.1",
            "AAC": "klein, gut für MP4/Handy, bis 7.1",
            "Opus": "sehr effizient, bis 7.1",
            "MP3": "nur Stereo",
            "WAV (PCM 24 Bit)": "unkomprimiert, sehr groß",
        }
        for name in O.FORMAT_NAMES:
            f = ttk.Frame(self, padding=(16, 2))
            f.pack(fill="x")
            ttk.Radiobutton(f, text=name, variable=self.var, value=name).pack(side="left")
            ttk.Label(f, text="  " + info.get(name, ""), style="Hint.TLabel").pack(side="left")
        b = ttk.Frame(self, padding=10)
        b.pack(fill="x")
        ttk.Button(b, text="OK", command=self.ok).pack(side="right")
        ttk.Button(b, text="Abbrechen", command=self.destroy).pack(side="right", padx=6)
        self.wait_window(self)

    def ok(self):
        self.result = self.var.get()
        self.destroy()


class UpdateDialog(tk.Toplevel):
    """Fenster „Neue Version verfügbar“ mit der Liste, was neu ist."""

    def __init__(self, app, info):
        super().__init__(app)
        self.app, self.info = app, info
        self.title(f"{APP} – neue Version")
        self.transient(app)
        self.resizable(True, True)
        self.minsize(520, 360)
        fr = ttk.Frame(self, padding=14)
        fr.pack(fill="both", expand=True)
        ttk.Label(fr, text=f"Neue Version {info['version']} ist da!", font="DSTitle") \
            .pack(anchor="w")
        sub = f"Du hast {VERSION}."
        if info.get("date"):
            sub += f"   Veröffentlicht: {info['date']}"
        ttk.Label(fr, text=sub, style="Hint.TLabel").pack(anchor="w", pady=(2, 8))
        ttk.Label(fr, text="Was ist neu?", font="DSHead").pack(anchor="w")
        box = ttk.Frame(fr)
        box.pack(fill="both", expand=True, pady=(4, 10))
        txt = tk.Text(box, wrap="word", height=14, width=70, relief="solid", borderwidth=1, padx=8, pady=6,
                      font="DSNormal", cursor="arrow")
        TH.style_text(txt)
        sb = ttk.Scrollbar(box, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        txt.tag_configure("h", font="DSHead", spacing1=6, spacing3=2)
        txt.tag_configure("li", lmargin1=6, lmargin2=20, spacing1=1)
        for v, items in info.get("changes") or [(info["version"], [info.get("text", "")])]:
            txt.insert("end", f"Version {v}\n", "h")
            for it in items:
                if it.strip():
                    txt.insert("end", f"•  {it.strip()}\n", "li")
        txt.configure(state="disabled")
        bf = ttk.Frame(fr)
        bf.pack(fill="x")
        ttk.Button(bf, text="Zur Download-Seite", command=self._open).pack(side="right")
        ttk.Button(bf, text="Später", command=self.destroy).pack(side="right", padx=6)
        ttk.Button(bf, text="Diese Version überspringen", command=self._skip).pack(side="left")
        self.bind("<Escape>", lambda e: self.destroy())
        self.update_idletasks()
        x = app.winfo_rootx() + max(0, (app.winfo_width() - self.winfo_width()) // 2)
        y = app.winfo_rooty() + max(0, (app.winfo_height() - self.winfo_height()) // 3)
        self.geometry(f"+{x}+{y}")
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass
        self.focus_set()

    def _open(self):
        webbrowser.open(self.info.get("url") or "https://github.com/xXMoMoHXx/DubSync/releases")
        self.destroy()

    def _skip(self):
        self.app.skip_version = self.info["version"]
        self.app._save_settings()
        self.destroy()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(B.title())
        B.set_icon(self)
        SF.fit_window(self, 1100, 700, 860, 480)
        TH.init_fonts(self)
        mode0 = _early_setting("theme_mode", "light")
        self.theme_mode = tk.StringVar(value=next((k for k, v in TH.MODES.items() if v == mode0), "Hell"))
        self.font_step = tk.IntVar(value=int(_early_setting("font_step", 0) or 0))
        try:
            TH.apply(self, mode0)
            TH.set_step(self, self.font_step.get())
        except Exception as e:      # noqa: BLE001
            ff.dbg(f"[Hinweis] Darstellung: {e}")
        TH.on_change(self._fit_tree_rows)
        for seq in ("<Control-plus>", "<Control-KP_Add>", "<Control-equal>"):
            self.bind_all(seq, lambda e: self._font(+1))
        for seq in ("<Control-minus>", "<Control-KP_Subtract>"):
            self.bind_all(seq, lambda e: self._font(-1))
        for seq in ("<Control-0>", "<Control-KP_0>"):
            self.bind_all(seq, lambda e: self._font(0))
        self.msgs = queue.Queue()
        self.jobs = []        # [Job, status, result]
        self.worker = None
        self.en_info = self.de_info = self.vid_info = None
        self.last_dirs = {}      # zuletzt benutzter Ordner je Feld (en, de, video, subs, out)
        self.skip_version = ""   # „Diese Version überspringen“
        self.extra_tracks = []   # weitere Spuren der anzupassenden Datei
        self.project_file = ""   # geladene Analyse
        self.adj_subs_file = ""
        self._auto_name = ""
        self._build_menu()
        self._build()
        self._load_settings()
        self._update_default_choices()
        self.after_idle(self._fit_main)
        # Inhalt ändert seine Höhe (z. B. Zeile eingeblendet): Fenster wachsen lassen, sonst Bildlaufleiste
        for w in (self._sf.inner, self.nb):
            w.bind("<Configure>", lambda e: self.after_idle(self._grow), add="+")
        self._install_context_menu()
        self.tray = TRAY.Tray(self._restore, self._quit)
        self._tray_hint = False
        self.after(100, self._poll)
        self.protocol("WM_DELETE_WINDOW", self._close)
        if not ff.FFMPEG or not ff.FFPROBE:
            messagebox.showwarning(APP, "ffmpeg wurde nicht gefunden.\n\nBitte DubSync_starten.bat verwenden "
                                        "(lädt ffmpeg automatisch) oder ffmpeg.exe und ffprobe.exe in den "
                                        "Unterordner 'ffmpeg\\bin' legen.")

    # ------------------------------------------------------------------ Menü
    def _build_menu(self):
        mb = tk.Menu(self)
        m = tk.Menu(mb, tearoff=0)
        m.add_command(label="Projekt (gespeicherte Analyse) laden …", command=self._load_project)
        m.add_command(label="Staffel / Ordner hinzufügen …", command=self._add_season)
        m.add_separator()
        m.add_command(label="Fertige Datei prüfen und reparieren …", command=self._check_file)
        m.add_separator()
        m.add_command(label="Einstellungen …", command=self._settings_dialog)
        m.add_command(label="Protokoll anzeigen", command=self._show_log)
        m.add_separator()
        m.add_command(label="Beenden", command=self._quit)
        mb.add_cascade(label="Datei", menu=m)
        a = tk.Menu(mb, tearoff=0)
        for k in TH.MODES:
            a.add_radiobutton(label=k, value=k, variable=self.theme_mode, command=self._set_theme)
        a.add_separator()
        a.add_command(label="Schrift größer", accelerator="Strg +", command=lambda: self._font(+1))
        a.add_command(label="Schrift kleiner", accelerator="Strg −", command=lambda: self._font(-1))
        a.add_command(label="Normale Schriftgröße", accelerator="Strg 0", command=lambda: self._font(0))
        mb.add_cascade(label="Ansicht", menu=a)
        h = tk.Menu(mb, tearoff=0)
        h.add_command(label="Anleitung", command=lambda: open_path(os.path.join(ff.app_dir(), "LIESMICH.txt")))
        h.add_command(label="Selbsttest …", command=self._selftest)
        h.add_command(label="Fehlerbericht erstellen …", command=self._bugreport)
        h.add_command(label="Nach neuer Version suchen", command=lambda: self._check_update(manual=True))
        h.add_command(label="Projektseite auf GitHub", command=lambda: webbrowser.open("https://github.com/xXMoMoHXx/DubSync"))
        h.add_command(label="Fehler melden (GitHub)", command=lambda: webbrowser.open("https://github.com/xXMoMoHXx/DubSync/issues"))
        h.add_separator()
        h.add_command(label=f"Über {APP_FULL}", command=self._about)
        mb.add_cascade(label="Hilfe", menu=h)
        for menu in (mb, m, a, h):
            TH.register(menu, background="win", foreground="fg", activebackground="sel", activeforeground="selfg")
        self.config(menu=mb)
        self.after(3000, self._check_update)
        self.after(1200, self._check_python)

    def _check_python(self):
        """Hinweis, wenn eine nicht empfohlene Python-Version läuft (einmal pro Version)."""
        v = sys.version_info
        if (v.major, v.minor) in ((3, 11), (3, 12), (3, 13)):
            return
        pv = f"{v.major}.{v.minor}"
        if getattr(self, "py_warned", "") == pv:
            return
        self.py_warned = pv
        self._save_settings()
        messagebox.showwarning(APP, f"DubSync läuft mit Python {pv}.\n\nEmpfohlen ist Python 3.12 – nur dafür gibt es "
                               "alle Zusatzpakete fertig (Spracherkennung, Offline-Übersetzung der Untertitel). "
                               "Mit anderen Versionen kann z. B. die Übersetzung fehlen.\n\nAbhilfe: DubSync schließen und "
                               "DubSync_starten.bat neu starten – sie richtet die Umgebung dann selbst mit "
                               "Python 3.12 neu ein (wird bei Bedarf automatisch heruntergeladen).",
                               parent=self)

    # ------------------------------------------------------------------ Zusatzfunktionen
    def _check_update(self, manual=False):
        from . import version as V
        if not V.UPDATE_URL:
            if manual:
                messagebox.showinfo(APP, "Für diese Version ist keine Update-Adresse eingetragen.\n"
                                         "Neue Versionen gibt es im Forum-Thema.")
            return

        def work():
            try:
                r = V.check_update()
            except Exception as e:
                r = e
            self.msgs.put(("ui", lambda: self._update_result(r, manual), threading.Event(), {}))
        threading.Thread(target=work, daemon=True).start()

    def _update_result(self, r, manual):
        if isinstance(r, Exception):
            if manual:
                messagebox.showwarning(APP, f"Update-Prüfung nicht möglich: {r}")
        elif r:
            if not manual and r["version"] == self.skip_version:
                return
            UpdateDialog(self, r)
        elif manual:
            messagebox.showinfo(APP, f"Du hast die neueste Version ({VERSION}).")

    def _load_project(self):
        p = filedialog.askopenfilename(title="Projekt laden", initialdir=self._initial_dir("out"),
                                       filetypes=[("DubSync-Projekt", "*.dubsync.json"), ("Alle Dateien", "*.*")])
        if not p:
            return
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            j = data["job"]
            self._loading_project = True
            for which, var, key in (("en", self.en_path, "en_path"), ("de", self.de_path, "de_path")):
                var.set(j[key])
                self._probe(which, j[key])
            self.en_track.current(j["en_track"])
            self.de_track.current(j["de_track"])
            for var, key in ((self.ref_lang, "ref_lang"), (self.adj_lang, "adj_lang")):
                var.set(TR.lang_name(j.get(key, "en" if key == "ref_lang" else "de")))
            self.out_name.set(j.get("out_name") or "")
            self.mkv_title.set(j.get("mkv_title") or "")
            self.mkv_ids = tuple(tuple(x) for x in (j.get("mkv_ids") or ()))
            self._show_mkv_meta()
            self.extra_tracks = list(j.get("extra_tracks") or [])
            self.project_file = p
            self._update_info()
            messagebox.showinfo(APP, "Projekt geladen. Die Analyse wird übernommen – du kannst jetzt z. B. ein "
                                     "anderes Zielformat wählen und auf Start drücken.")
        except Exception as e:
            messagebox.showerror(APP, f"Projekt kann nicht geladen werden:\n{e}")
        finally:
            self._loading_project = False

    def _add_season(self):
        from . import season
        a = filedialog.askdirectory(title="Ordner mit den Folgen der REFERENZ-Fassung", initialdir=self._initial_dir("en"))
        if not a:
            return
        b = filedialog.askdirectory(title="Ordner mit den Folgen der ANZUPASSENDEN Fassung",
                                    initialdir=self._initial_dir("de"))
        if not b:
            return
        self.last_dirs["en"], self.last_dirs["de"] = a, b
        pairs, only_a, only_b = season.pair(a, b)
        if not pairs:
            messagebox.showwarning(APP, "Keine passenden Folgen gefunden. Die Dateinamen brauchen eine Kennung "
                                        "wie S01E02, 1x02 oder Folge 2.")
            return
        if self.fmt.get() not in O.FORMAT_NAMES:
            d = FormatDialog(self, self.fmt.get())
            if not d.result:
                return
            self.fmt.set(d.result)
            self._fmt_changed()
        d = tk.Toplevel(self)
        d.title("Staffel hinzufügen")
        d.transient(self)
        d.grab_set()
        ttk.Label(d, text=f"{len(pairs)} Folgen zugeordnet. Häkchen entfernen, um einzelne Folgen auszulassen.\n"
                          "Es werden die aktuellen Einstellungen verwendet.", padding=8).pack(anchor="w")
        tv = ttk.Treeview(d, columns=("ep", "a", "b"), show="headings", height=min(18, len(pairs)), selectmode="extended")
        for c, t, w in (("ep", "Folge", 80), ("a", "Referenz", 360), ("b", "Anzupassen", 360)):
            tv.heading(c, text=t)
            tv.column(c, width=w)
        for n, (k, pa, pb) in enumerate(pairs):
            tv.insert("", "end", iid=str(n), values=(f"S{k[0]:02d}E{k[1]:02d}", os.path.basename(pa),
                                                    os.path.basename(pb)))
        tv.selection_set([str(n) for n in range(len(pairs))])
        tv.pack(fill="both", expand=True, padx=8)
        if only_a or only_b:
            ttk.Label(d, text=f"Ohne Gegenstück: {len(only_a)} Referenz-, {len(only_b)} anzupassende Datei(en).",
                      style="Warn.TLabel", padding=(8, 4)).pack(anchor="w")

        def ok():
            sel = [int(x) for x in tv.selection()]
            d.destroy()
            self._enqueue_pairs([pairs[i] for i in sel])
        bf = ttk.Frame(d, padding=8)
        bf.pack(fill="x")
        ttk.Button(bf, text="Ausgewählte zur Warteschlange", command=ok).pack(side="right")
        ttk.Button(bf, text="Abbrechen", command=d.destroy).pack(side="right", padx=6)

    def _enqueue_pairs(self, pairs):
        from .pipeline import default_name
        added = 0
        rc, ac = self._code(self.ref_lang), self._code(self.adj_lang)
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            for k, pa, pb in pairs:
                try:
                    ia, ib = ff.probe(pa), ff.probe(pb)
                except Exception as e:
                    self.log_txt.insert("end", f"Übersprungen ({os.path.basename(pa)}): {e}\n")
                    continue
                if not ia["audio"] or not ib["audio"]:
                    continue
                ta = next((x["rel"] for x in ia["audio"] if TR.lang_from_tag(x["lang"]) == rc), 0)
                tb = next((x["rel"] for x in ib["audio"] if TR.lang_from_tag(x["lang"]) == ac), 0)
                job = self._make_job(override=dict(
                    en_path=pa, en_track=ta, de_path=pb, de_track=tb, out_name=default_name(pa, ac, pb),
                    out_dir=self.out_dir.get() or os.path.dirname(pa)))
                if job is None:
                    break
                iid = self.tree.insert("", "end", values=(job.label(), "Fan-Cut (MKV)" if job.fancut else job.fmt, "wartet"))
                self.jobs.append({"job": job, "iid": iid, "status": "wartet", "result": None})
                added += 1
        finally:
            self.config(cursor="")
        if added and self.review_var.get():
            if messagebox.askyesno(APP, f"{added} Folgen eingereiht.\n\n„Vor dem Schreiben prüfen“ ist eingeschaltet – "
                                        "dann wartet jede Folge auf deine Bestätigung.\nFür diese Aufträge abschalten, "
                                        "damit die Staffel ohne Unterbrechung durchläuft?"):
                for j in self.jobs[-added:]:
                    j["job"].review = False
        self._save_settings()

    def _selftest(self):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo(APP, "Bitte warten, bis der laufende Auftrag fertig ist.")
            return
        from . import selftest
        self.log_txt.insert("end", "\n=== Selbsttest ===\n")
        self.start_btn.config(state="disabled")

        def work():
            try:
                ok, lines = selftest.run(lambda m: self.msgs.put(("log", m)),
                                         progress=lambda f: self.msgs.put(("prog", dict(
                                             overall=f, step_no=1, n_steps=1, step="Selbsttest", step_frac=f,
                                             detail="", eta_step=None, eta_total=None), 1, 1)),
                                         debug=lambda m: self.msgs.put(("dbg", m)))
            except Exception as e:
                ok, lines = False, [f"✗ {e}"]
            for l in lines:
                self.msgs.put(("log", l))
            self.msgs.put(("log", "Selbsttest BESTANDEN – alles funktioniert." if ok else
                           "Selbsttest NICHT bestanden – bitte Fehlerbericht erstellen und im Forum melden."))
            self.msgs.put(("ui", lambda: (messagebox.showinfo(APP, ("Selbsttest bestanden ✓\n\n" if ok else
                                                                     "Selbsttest NICHT bestanden ✗\n\n") +
                                                                    "\n".join(lines)),
                                          self.start_btn.config(state="normal")), threading.Event(), {}))
            self.msgs.put(("done",))
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _check_file(self):
        """Eine fertige MKV-Datei prüfen (Verzahnung, Zeitstempel, Coverbilder) und bei Bedarf reparieren."""
        if self.worker and self.worker.is_alive():
            messagebox.showinfo(APP, "Bitte warten, bis der laufende Auftrag fertig ist.")
            return
        p = filedialog.askopenfilename(title="Fertige Datei prüfen", initialdir=self._initial_dir("out"),
                                       filetypes=[("MKV-Videos", "*.mkv"), ("Alle Dateien", "*.*")])
        if not p:
            return
        from . import filecheck
        self.log_txt.insert("end", "\n=== Fertige Datei prüfen ===\n")
        ff.CANCEL.clear()
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")

        def prog(f, txt=""):
            self.msgs.put(("prog", dict(overall=f, step_no=1, n_steps=1, step="Datei prüfen", step_frac=f,
                                        detail=txt, eta_step=None, eta_total=None), 1, 1))

        def work():
            try:
                r = filecheck.check_file(p, lambda m: self.msgs.put(("log", m)), prog,
                                         ask_repair=lambda t: self._ui_call(
                                             lambda: messagebox.askyesno(APP, t, parent=self)))
                if r["ok"]:
                    txt = "Die Datei ist in Ordnung ✓"
                    if r["repaired"]:
                        txt = ("Reparatur erfolgreich ✓\n\nDie reparierte Datei heißt:\n" +
                               os.path.basename(r["repaired"]) + "\n\nDie Original-Datei ist unverändert; "
                               "du kannst sie löschen, wenn die neue Datei gut läuft.")
                else:
                    txt = "Probleme gefunden ✗\n\n• " + "\n• ".join(r["problems"])
                    if r["repaired"]:
                        txt += "\n\nDie Datei „" + os.path.basename(r["repaired"]) + "“ bitte prüfen oder löschen."
                self.msgs.put(("ui", lambda: messagebox.showinfo(APP, txt, parent=self), threading.Event(), {}))
            except ff.Cancelled:
                self.msgs.put(("log", "Prüfung abgebrochen."))
            except Exception as e:
                self.msgs.put(("log", f"FEHLER bei der Prüfung: {e}"))
                self.msgs.put(("ui", lambda e=e: messagebox.showerror(APP, f"Prüfung nicht möglich:\n{e}", parent=self),
                               threading.Event(), {}))
            self.msgs.put(("done",))
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _bugreport(self, job=None):
        from . import bugreport
        j = job or (self._selected() or {}).get("job")
        out_dir = (j.out_dir if j else None) or self._initial_dir("out")
        name = f"DubSync_Fehlerbericht_{time.strftime('%Y%m%d_%H%M')}.zip"
        p = filedialog.asksaveasfilename(title="Fehlerbericht speichern", initialdir=out_dir, initialfile=name,
                                         defaultextension=".zip", filetypes=[("ZIP", "*.zip")])
        if not p:
            return
        files = []
        if j:
            from .pipeline import out_stem
            stem = out_stem(j)
            for suf in ("_Debug.log", "_Bericht.html", ".dubsync.json"):
                files.append(os.path.join(j.out_dir, stem + suf))
        try:
            from . import learn
            files += learn.recent(5)       # Lern-Daten (nur Zahlen) helfen bei der Fehlersuche
            files += B.crash_logs()        # Absturz-Protokoll(e), falls vorhanden
        except Exception as e:      # noqa: BLE001
            ff.dbg(f"[Lernen] Lern-Daten nicht beigelegt: {e}")
        settings = {k: v.get() for k, v in self._settings_vars().items()}
        try:
            bugreport.make_zip(p, self.log_txt.get("1.0", "end"), settings, files)
            messagebox.showinfo(APP, "Fehlerbericht gespeichert. Benutzername und persönliche Ordner wurden "
                                     "entfernt, der DeepL-Schlüssel ist nicht enthalten.\n\nDie ZIP-Datei kannst du "
                                     "im Forum anhängen.")
            open_path(os.path.dirname(p))
        except Exception as e:
            messagebox.showerror(APP, f"Fehlerbericht konnte nicht erstellt werden: {e}")

    # ------------------------------------------------------------------ UI
    def _build(self):
        # Alles passt ab etwa 1366×768 ohne Bildlauf; die Bildlaufleiste erscheint nur noch im Notfall
        # (sehr kleiner Bildschirm oder sehr große Schrift)
        self._sf = SF.ScrollFrame(self)
        self._sf.pack(fill="both", expand=True)
        outer = ttk.Frame(self._sf.inner, padding=(8, 6, 8, 6))
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)

        # Quellen
        src = ttk.LabelFrame(outer, text=" 1. Quellen ", padding=(8, 4, 8, 6))
        src.grid(row=0, column=0, sticky="ew")
        src.columnconfigure(1, weight=1)
        self.en_path = tk.StringVar()
        self.de_path = tk.StringVar()
        lang_names = [l[0] for l in TR.LANGS]
        self.ref_lang = tk.StringVar(value="Englisch")
        self.adj_lang = tk.StringVar(value="Deutsch")
        self.mode = tk.StringVar(value="dub")        # dub | fancut
        mf = ttk.Frame(src)
        mf.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ttk.Label(mf, text="Modus:", font="DSNormalBold").pack(side="left")
        ttk.Radiobutton(mf, text="Dubben (Tonspur anpassen)", value="dub", variable=self.mode,
                        command=self._mode_changed).pack(side="left", padx=(8, 0))
        ttk.Radiobutton(mf, text="Fan-Cut (fehlende Szenen mit Bild einsetzen)", value="fancut",
                        variable=self.mode, command=self._mode_changed).pack(side="left", padx=(12, 0))
        self.lbl_en = ttk.Label(src, text="Referenz-Fassung (bestimmt Länge und Bild):")
        self.lbl_en.grid(row=1, column=0, sticky="w")
        ttk.Entry(src, textvariable=self.en_path).grid(row=1, column=1, sticky="ew", padx=4)
        ttk.Button(src, text="Durchsuchen …", command=lambda: self._pick("en")).grid(row=1, column=2)
        ttk.Label(src, text="  Sprache:").grid(row=1, column=3)
        cb = ttk.Combobox(src, textvariable=self.ref_lang, values=lang_names, state="readonly", width=14)
        cb.grid(row=1, column=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self._langs_sel_changed())
        ttk.Label(src, text="Tonspur:").grid(row=2, column=0, sticky="e")
        self.en_track = ttk.Combobox(src, state="readonly")
        self.en_track.grid(row=2, column=1, columnspan=4, sticky="ew", padx=4, pady=(2, 6))
        self.lbl_de = ttk.Label(src, text="Anzupassende Fassung (kürzer / andere Schnittfassung):")
        self.lbl_de.grid(row=3, column=0, sticky="w")
        ttk.Entry(src, textvariable=self.de_path).grid(row=3, column=1, sticky="ew", padx=4)
        ttk.Button(src, text="Durchsuchen …", command=lambda: self._pick("de")).grid(row=3, column=2)
        ttk.Label(src, text="  Sprache:").grid(row=3, column=3)
        cb = ttk.Combobox(src, textvariable=self.adj_lang, values=lang_names, state="readonly", width=14)
        cb.grid(row=3, column=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self._langs_sel_changed())
        ttk.Label(src, text="Tonspur:").grid(row=4, column=0, sticky="e")
        self.de_track = ttk.Combobox(src, state="readonly")
        self.de_track.grid(row=4, column=1, columnspan=2, sticky="ew", padx=4, pady=2)
        ttk.Button(src, text="Weitere Spuren …", command=self._pick_extra).grid(row=4, column=3, columnspan=2,
                                                                               sticky="ew", padx=(4, 0))
        self.src_info = ttk.Label(src, text="", style="Hint.TLabel", wraplength=480, justify="right")
        self.src_info.grid(row=0, column=1, columnspan=4, sticky="e", pady=(0, 4))

        # Ausgabe
        self.nb = ttk.Notebook(outer)
        self.nb.grid(row=1, column=0, sticky="ew", pady=4)
        out = ttk.Frame(self.nb, padding=(8, 6))
        self.nb.add(out, text="  2. Ausgabe  ")
        for c in (1, 3):
            out.columnconfigure(c, weight=1)
        self.fmt = tk.StringVar(value=PLEASE)
        self.bitrate = tk.StringVar(value="Automatisch")
        self.channels = tk.StringVar(value=list(CHANNEL_CHOICES)[0])
        self.srate = tk.StringVar(value="Automatisch")
        ttk.Label(out, text="Zielformat:").grid(row=0, column=0, sticky="w")
        cb = ttk.Combobox(out, textvariable=self.fmt, values=O.FORMAT_NAMES, state="readonly")
        cb.grid(row=0, column=1, sticky="ew", padx=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self._fmt_changed())
        ttk.Label(out, text="Bitrate:").grid(row=0, column=2, sticky="w", padx=(12, 0))
        self.br_cb = ttk.Combobox(out, textvariable=self.bitrate, values=["Automatisch"], state="readonly")
        self.br_cb.grid(row=0, column=3, sticky="ew", padx=4)
        ttk.Label(out, text="Kanäle:").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Combobox(out, textvariable=self.channels, values=list(CHANNEL_CHOICES), state="readonly") \
            .grid(row=1, column=1, sticky="ew", padx=4)
        ttk.Label(out, text="Abtastrate:").grid(row=1, column=2, sticky="w", padx=(12, 0))
        ttk.Combobox(out, textvariable=self.srate, values=list(SR_CHOICES), state="readonly") \
            .grid(row=1, column=3, sticky="ew", padx=4)

        self.mux = tk.BooleanVar(value=True)          # MKV mit Video (auch bei „Beides“)
        self.out_mode = tk.StringVar(value="mkv")      # mkv | audio | both
        self.keep_orig = tk.BooleanVar(value=True)
        self.default_track = tk.StringVar()
        self.track_title = tk.StringVar(value="")
        self.out_name = tk.StringVar()
        self.video_path = tk.StringVar()
        om = ttk.Frame(out)
        om.grid(row=2, column=0, columnspan=2, sticky="w", pady=(3, 0))
        ttk.Label(om, text="Ausgabe:").pack(side="left")
        for val, txt in (("mkv", "MKV mit Video"), ("audio", "Nur Tonspur"), ("both", "Beides")):
            ttk.Radiobutton(om, text=txt, value=val, variable=self.out_mode,
                            command=lambda: self.mux.set(self.out_mode.get() != "audio")) \
                .pack(side="left", padx=(6, 0))
        ttk.Checkbutton(out, text="Original-Ton und -Untertitel behalten", variable=self.keep_orig,
                        command=self._update_default_choices) \
            .grid(row=2, column=2, columnspan=2, sticky="w", pady=(3, 0))
        ttk.Label(out, text="Video aus:").grid(row=3, column=0, sticky="w", pady=(3, 0))
        vf = ttk.Frame(out)
        vf.grid(row=3, column=1, columnspan=3, sticky="ew", pady=(3, 0))
        vf.columnconfigure(0, weight=1)
        ttk.Entry(vf, textvariable=self.video_path).grid(row=0, column=0, sticky="ew", padx=4)
        ttk.Button(vf, text="Andere Datei …", command=lambda: self._pick("video")).grid(row=0, column=1)
        ttk.Label(vf, text="(leer = Referenz-Fassung)", style="Hint.TLabel").grid(row=0, column=2, padx=4)
        ttk.Label(out, text="Name der neuen Spur:").grid(row=4, column=0, sticky="w", pady=(3, 0))
        te = ttk.Entry(out, textvariable=self.track_title)
        te.grid(row=4, column=1, sticky="ew", padx=4, pady=(3, 0))
        self.track_title.trace_add("write", lambda *a: self._update_default_choices())
        ttk.Label(out, text="Haupt-Tonspur:").grid(row=4, column=2, sticky="w", padx=(12, 0), pady=(3, 0))
        self.default_cb = ttk.Combobox(out, textvariable=self.default_track, state="readonly")
        self.default_cb.grid(row=4, column=3, sticky="ew", padx=4, pady=(3, 0))
        self.out_dir = tk.StringVar()
        ttk.Label(out, text="Zielordner:").grid(row=5, column=0, sticky="w", pady=(3, 0))
        of = ttk.Frame(out)
        of.grid(row=5, column=1, columnspan=3, sticky="ew", pady=(3, 0))
        of.columnconfigure(0, weight=1)
        ttk.Entry(of, textvariable=self.out_dir).grid(row=0, column=0, sticky="ew", padx=4)
        ttk.Button(of, text="Durchsuchen …", command=self._pick_dir).grid(row=0, column=1)
        ttk.Label(out, text="Dateiname:").grid(row=6, column=0, sticky="w", pady=(3, 0))
        nf = ttk.Frame(out)
        nf.grid(row=6, column=1, columnspan=3, sticky="ew", pady=(3, 0))
        nf.columnconfigure(0, weight=1)
        ttk.Entry(nf, textvariable=self.out_name).grid(row=0, column=0, sticky="ew", padx=4)
        ttk.Button(nf, text="Name suchen …", command=self._name_search).grid(row=0, column=1, padx=(0, 4))
        self.mkv_lbl = ttk.Label(nf, text="(ohne Endung)", style="Hint.TLabel")
        self.mkv_lbl.grid(row=0, column=2, padx=4)
        self.mkv_title = tk.StringVar(value="")
        self.mkv_ids = ()
        self.name_settings = {}
        self.name_states = {}      # (Referenz, anzupassende Datei) → Zustand des Namensfensters

        # Optionen
        opt = ttk.Frame(self.nb, padding=(8, 6))
        self.nb.add(opt, text="  3. Optionen  ")
        self._opt_tab = opt
        spf = ttk.Frame(self.nb, padding=(8, 6))
        self.nb.add(spf, text="  4. Sprache & Untertitel  ")
        self._sp_tab = spf
        self._build_speech_tab(spf)
        fcf = ttk.Frame(self.nb, padding=(8, 6))
        self.nb.add(fcf, text="  Fan-Cut  ")
        self._fc_tab = fcf
        opt.columnconfigure(1, weight=1)
        self.loud = tk.BooleanVar(value=True)
        self.extra_db = tk.DoubleVar(value=0.0)
        self.tempo = tk.BooleanVar(value=True)
        self.keep_pitch = tk.BooleanVar(value=False)
        self.chapters = tk.BooleanVar(value=True)
        self.previews = tk.BooleanVar(value=True)     # fest: Hörproben und Bericht immer
        self.review_var = tk.BooleanVar(value=True)
        self.xfade = tk.IntVar(value=20)              # fest
        self.maxshift = tk.IntVar(value=15)           # fest
        self.max_prec = tk.BooleanVar(value=False)
        self.upmix = tk.BooleanVar(value=True)        # fest: weniger Kanäle werden immer hochgerechnet
        self.sensitivity = tk.StringVar(value=list(SENS_MODES)[0])     # fest
        f = ttk.Frame(opt)
        f.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 3))
        ttk.Checkbutton(f, variable=self.max_prec).pack(side="left")
        lb = ttk.Label(f, text="Maximale Genauigkeit (sehr langsam)", font="DSNormalBold", cursor="hand2")
        lb.pack(side="left")
        lb.bind("<Button-1>", lambda e: self.max_prec.set(not self.max_prec.get()))
        ttk.Label(f, text="  – viel dichter messen, jedes Stück nachmessen und nachbessern "
                          "(etwa 3- bis 10-mal so lange)", style="Hint.TLabel").pack(side="left")
        f = ttk.Frame(opt)
        f.grid(row=1, column=0, columnspan=2, sticky="w", pady=2)
        ttk.Checkbutton(f, text="Lautstärke der eingefügten Stellen angleichen (EBU R128)",
                        variable=self.loud).pack(side="left")
        ttk.Label(f, text="   zusätzlich:").pack(side="left")
        ttk.Spinbox(f, from_=-12, to=12, increment=0.5, width=5, textvariable=self.extra_db).pack(side="left")
        ttk.Label(f, text="dB").pack(side="left")
        f = ttk.Frame(opt)
        f.grid(row=2, column=0, columnspan=2, sticky="w", pady=2)
        ttk.Checkbutton(f, text="Tempo automatisch erkennen und angleichen (PAL, freies und schwankendes Tempo)",
                        variable=self.tempo).pack(side="left")
        ttk.Checkbutton(f, text="dabei Tonhöhe unverändert lassen", variable=self.keep_pitch) \
            .pack(side="left", padx=12)
        f = ttk.Frame(opt)
        f.grid(row=3, column=0, columnspan=2, sticky="w", pady=2)
        ttk.Checkbutton(f, text="Vor dem Schreiben prüfen (Kontrollfenster mit Player und Timeline)",
                        variable=self.review_var).pack(side="left")
        ttk.Checkbutton(f, text="Kapitelmarken an den eingefügten Stellen", variable=self.chapters) \
            .pack(side="left", padx=12)
        self.reorder = tk.BooleanVar(value=True)
        self.detect_err = tk.BooleanVar(value=True)
        self.err_mode = tk.StringVar(value=list(ERR_MODES)[0])
        f = ttk.Frame(opt)
        f.grid(row=4, column=0, columnspan=2, sticky="w", pady=2)
        self._w_reorder = ttk.Checkbutton(f, text="Umgestellte Szenen erkennen (im ganzen Film suchen)",
                                          variable=self.reorder)
        self._w_reorder.pack(side="left")
        ttk.Checkbutton(f, text="Empfangsfehler suchen (fragt beim Start: TV-Aufnahme?), dann:",
                        variable=self.detect_err).pack(side="left", padx=(16, 4))
        ttk.Combobox(f, textvariable=self.err_mode, values=list(ERR_MODES), state="readonly", width=34) \
            .pack(side="left")
        self.video_match = tk.BooleanVar(value=True)
        self.video_hw = tk.BooleanVar(value=True)
        f = ttk.Frame(opt)
        f.grid(row=5, column=0, columnspan=2, sticky="w", pady=2)
        ttk.Checkbutton(f, text="Bildabgleich (wenn beide Dateien ein Video haben – findet Schnitte auch in "
                                "Dialogszenen)", variable=self.video_match).pack(side="left")
        ttk.Label(opt, text="Weitere Einstellungen (Schlüssel, Darstellung, Rechenleistung, Schnittlisten, "
                            "Debug-Modus): Knopf „Einstellungen …“ unten bzw. Menü Datei.", style="Hint.TLabel") \
            .grid(row=6, column=0, columnspan=2, sticky="w", pady=(6, 0))
        # in den Einstellungen-Fenster (werden dort angezeigt, Werte leben hier)
        self.close_mode = tk.StringVar(value=list(CLOSE_MODES)[0])
        self.tmdb_key = tk.StringVar()
        self.custom_tags = tk.StringVar()
        self.parts_mode = tk.StringVar(value=EXP.PART_MODES["none"])
        self.fanedit = tk.BooleanVar(value=False)
        self.debug = tk.BooleanVar(value=False)
        self._build_fancut_tab(fcf)

        # Warteschlange
        qf = ttk.LabelFrame(outer, text=" 5. Warteschlange ", padding=(8, 4, 8, 6))
        qf.grid(row=3, column=0, sticky="nsew", pady=(0, 4))
        outer.rowconfigure(3, weight=1)
        qf.columnconfigure(0, weight=1)
        qf.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(qf, columns=("job", "fmt", "status"), show="headings", height=3)
        self.tree.heading("job", text="Auftrag")
        self.tree.heading("fmt", text="Format")
        self.tree.heading("status", text="Status")
        self.tree.column("job", width=430, stretch=True)
        self.tree.column("fmt", width=170, stretch=False)
        self.tree.column("status", width=150, stretch=False)
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<Double-1>", lambda e: self._open_report())
        bf = ttk.Frame(qf)
        bf.grid(row=0, column=1, sticky="n", padx=(6, 0))
        for k, (txt, cmd) in enumerate((("Hinzufügen", self._add), ("Entfernen", self._remove),
                                        ("Bericht öffnen", self._open_report), ("Ordner öffnen", self._open_folder))):
            ttk.Button(bf, text=txt, command=cmd, width=15).grid(row=k // 2, column=k % 2, padx=(0, 4), pady=(0, 3))

        # Start / Fortschritt
        pf = ttk.Frame(outer)
        pf.grid(row=4, column=0, sticky="ew")
        pf.columnconfigure(1, weight=1)
        self.start_btn = ttk.Button(pf, text="▶  Start", command=self._start, width=14)
        self.start_btn.grid(row=0, column=0, rowspan=4, sticky="ns")
        self.stop_btn = ttk.Button(pf, text="■  Abbrechen", command=self._stop, width=14, state="disabled")
        self.stop_btn.grid(row=0, column=2, rowspan=4, sticky="ns")
        self.status_total = ttk.Label(pf, text="Gesamt: bereit.", font="DSNormalBold")
        self.status_total.grid(row=0, column=1, sticky="w", padx=8)
        self.pbar_total = ttk.Progressbar(pf, maximum=1000)
        self.pbar_total.grid(row=1, column=1, sticky="ew", padx=8)
        self.status = ttk.Label(pf, text="Aktueller Schritt: –")
        self.status.grid(row=2, column=1, sticky="w", padx=8, pady=(2, 0))
        self.pbar = ttk.Progressbar(pf, maximum=1000)
        self.pbar.grid(row=3, column=1, sticky="ew", padx=8)
        xf = ttk.Frame(pf)
        xf.grid(row=0, column=3, rowspan=4, sticky="ns", padx=(6, 0))
        self.log_btn = ttk.Button(xf, text="Protokoll anzeigen", command=self._show_log, width=18)
        self.log_btn.pack(fill="x")
        ttk.Button(xf, text="Einstellungen …", command=self._settings_dialog, width=18).pack(fill="x", pady=(3, 0))
        self._build_log_window()
        self._prog = None

    # ------------------------------------------------------------------ Protokoll-Fenster
    def _build_log_window(self):
        """Protokoll in einem eigenen Fenster (verschiebbar, auch auf einen zweiten Bildschirm). Es öffnet sich von
        selbst, sobald ein Hinweis oder Fehler kommt."""
        w = tk.Toplevel(self)
        w.withdraw()
        w.title(f"{APP} – Protokoll")
        try:
            B.set_icon(w)
        except Exception:       # noqa: BLE001
            pass
        SF.fit_window(w, 920, 520, 520, 300)
        w.protocol("WM_DELETE_WINDOW", self._hide_log)
        self._log_win = w
        self._log_shown = False
        top = ttk.Frame(w, padding=(8, 6, 8, 2))
        top.pack(fill="x")
        ttk.Checkbutton(top, text="Debug-Modus (jeden Arbeitsschritt zeigen, <Name>_Debug.log speichern)",
                        variable=self.debug, command=self._debug_toggled).pack(side="left")
        ttk.Button(top, text="Schließen", command=self._hide_log).pack(side="right")
        ttk.Button(top, text="Speichern …", command=self._save_log).pack(side="right", padx=4)
        ttk.Button(top, text="Leeren", command=lambda: self.log_txt.delete("1.0", "end")).pack(side="right")
        lf = ttk.Frame(w, padding=(8, 2, 8, 8))
        lf.pack(fill="both", expand=True)
        lf.columnconfigure(0, weight=1)
        lf.rowconfigure(0, weight=1)
        self.log_txt = tk.Text(lf, height=20, wrap="word", font="DSMono")
        TH.style_text(self.log_txt)
        self.log_txt.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(lf, command=self.log_txt.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.log_txt.configure(yscrollcommand=sb.set)

        def _log_colors():
            self.log_txt.tag_configure("dbg", foreground=TH.c("log_dbg"))
            self.log_txt.tag_configure("warn", foreground=TH.c("log_warn"))
            self.log_txt.tag_configure("err", foreground=TH.c("log_err"))
        _log_colors()
        TH.on_change(_log_colors)
        self.log_txt.tag_configure("dbg", elide=True)

    def _show_log(self, auto=False):
        w = self._log_win
        if not self._log_shown:
            w.deiconify()
            if not getattr(self, "_log_placed", False):
                self._log_placed = True
                try:       # neben bzw. über das Hauptfenster, nicht darüber hinaus
                    self.update_idletasks()
                    sw, sh = SF.work_area(self)
                    x = min(self.winfo_rootx() + 40, max(0, sw - w.winfo_width() - 10))
                    y = min(self.winfo_rooty() + 80, max(0, sh - w.winfo_height() - 10))
                    w.geometry(f"+{x}+{y}")
                except tk.TclError:
                    pass
            try:
                TH.title_bar(w)
            except Exception:       # noqa: BLE001
                pass
            self._log_shown = True
        if not auto:
            w.lift()
            w.focus_force()
        else:
            w.lift()
        self.log_txt.see("end")
        self.log_btn.config(text="Protokoll anzeigen")

    def _hide_log(self):
        self._log_win.withdraw()
        self._log_shown = False

    # ------------------------------------------------------------------ Einstellungen-Fenster
    def _settings_dialog(self):
        if getattr(self, "_set_win", None) is not None and self._set_win.winfo_exists():
            self._set_win.deiconify()
            self._set_win.lift()
            return
        d = tk.Toplevel(self)
        self._set_win = d
        d.title(f"{APP} – Einstellungen")
        try:
            B.set_icon(d)
        except Exception:       # noqa: BLE001
            pass
        d.transient(self)
        f = ttk.Frame(d, padding=10)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        r = 0

        def head(txt):
            nonlocal r
            ttk.Label(f, text=txt, font="DSNormalBold").grid(row=r, column=0, columnspan=4, sticky="w",
                                                             pady=(8 if r else 0, 2))
            r += 1
        head("Allgemein")
        ttk.Label(f, text="Beim Schließen (X):").grid(row=r, column=0, sticky="w")
        ttk.Combobox(f, textvariable=self.close_mode, values=list(CLOSE_MODES), state="readonly", width=44) \
            .grid(row=r, column=1, columnspan=3, sticky="w", padx=4)
        r += 1
        ttk.Label(f, text="Darstellung:").grid(row=r, column=0, sticky="w", pady=(3, 0))
        g = ttk.Frame(f)
        g.grid(row=r, column=1, columnspan=3, sticky="w", pady=(3, 0))
        cb = ttk.Combobox(g, textvariable=self.theme_mode, values=list(TH.MODES), state="readonly", width=12)
        cb.pack(side="left", padx=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self._set_theme())
        ttk.Label(g, text="  Schrift: Strg + / Strg − / Strg 0 (oder Menü Ansicht)", style="Hint.TLabel") \
            .pack(side="left")
        r += 1
        head("Namen und Übersetzung")
        ttk.Label(f, text="TMDB-Schlüssel (für „Name suchen“):").grid(row=r, column=0, sticky="w")
        tmdb = ttk.Entry(f, textvariable=self.tmdb_key, show="•", width=40)
        tmdb.grid(row=r, column=1, sticky="ew", padx=4)
        v1 = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="anzeigen", variable=v1, command=lambda: tmdb.config(show="" if v1.get() else "•")) \
            .grid(row=r, column=2)
        ttk.Button(f, text="Kostenlosen Schlüssel holen …",
                   command=lambda: webbrowser.open("https://www.themoviedb.org/settings/api")) \
            .grid(row=r, column=3, padx=4)
        r += 1
        ttk.Label(f, text="Eigene Kennzeichen (mit Komma getrennt):").grid(row=r, column=0, sticky="w", pady=(3, 0))
        ttk.Entry(f, textvariable=self.custom_tags).grid(row=r, column=1, columnspan=3, sticky="ew", padx=4,
                                                         pady=(3, 0))
        r += 1
        ttk.Label(f, text="DeepL-Schlüssel (optional):").grid(row=r, column=0, sticky="w", pady=(3, 0))
        dl = ttk.Entry(f, textvariable=self.deepl_key, show="•", width=40)
        dl.grid(row=r, column=1, sticky="ew", padx=4, pady=(3, 0))
        v2 = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="anzeigen", variable=v2, command=lambda: dl.config(show="" if v2.get() else "•")) \
            .grid(row=r, column=2, pady=(3, 0))
        ttk.Label(f, text="leer = kostenlose Offline-Übersetzung", style="Hint.TLabel") \
            .grid(row=r, column=3, sticky="w", padx=4, pady=(3, 0))
        r += 1
        head("Rechenleistung")
        ttk.Checkbutton(f, text="Grafikkarte zum Dekodieren der Videos nutzen (Bildabgleich)",
                        variable=self.video_hw).grid(row=r, column=0, columnspan=4, sticky="w")
        r += 1
        ok = SP.whisper_available()
        ttk.Label(f, text="Spracherkennung:").grid(row=r, column=0, sticky="w", pady=(3, 0))
        g = ttk.Frame(f)
        g.grid(row=r, column=1, columnspan=3, sticky="w", pady=(3, 0))
        ttk.Combobox(g, textvariable=self.wmodel, values=list(SP.MODELS), state="readonly", width=34) \
            .pack(side="left", padx=4)
        ttk.Label(g, text=("✓ Whisper installiert (Modell wird beim ersten Mal geladen: 0,5–3 GB)" if ok else
                           "✗ Whisper nicht installiert – DubSync_starten.bat erneut ausführen."),
                  style="Ok.TLabel" if ok else "Err.TLabel").pack(side="left")
        r += 1
        ttk.Label(f, text="Rechnen auf:").grid(row=r, column=0, sticky="w", pady=(3, 0))
        g = ttk.Frame(f)
        g.grid(row=r, column=1, columnspan=3, sticky="w", pady=(3, 0))
        ttk.Combobox(g, textvariable=self.wdevice, values=list(SP.DEVICES), state="readonly", width=52) \
            .pack(side="left", padx=4)
        self.gpu_lbl = ttk.Label(g, textvariable=self.gpu_txt, style=self._gpu_style, wraplength=420)
        self.gpu_lbl.pack(side="left")
        r += 1
        head("Nachbearbeiten im Schnittprogramm")
        ttk.Label(f, text="Teile ausgeben:").grid(row=r, column=0, sticky="w")
        ttk.Combobox(f, textvariable=self.parts_mode, values=list(EXP.PART_MODES.values()), state="readonly",
                     width=58).grid(row=r, column=1, columnspan=3, sticky="w", padx=4)
        r += 1
        ttk.Label(f, text="Schnittliste (EDL/OTIO) mit Quelldatei und Zeiten jedes Stücks – für DaVinci Resolve, "
                          "Premiere, Shotcut, Kdenlive.", style="Hint.TLabel") \
            .grid(row=r, column=1, columnspan=3, sticky="w", padx=4)
        r += 1
        ttk.Checkbutton(f, text="Fanedit-Schnittliste: Bild der Referenz in der Schnittfolge der anzupassenden "
                                "Fassung", variable=self.fanedit).grid(row=r, column=0, columnspan=4, sticky="w",
                                                                       pady=(3, 0))
        r += 1
        head("Fehlersuche")
        ttk.Checkbutton(f, text="Debug-Modus (zeigt jeden Arbeitsschritt im Protokoll und speichert "
                                "<Name>_Debug.log)", variable=self.debug, command=self._debug_toggled) \
            .grid(row=r, column=0, columnspan=4, sticky="w")
        r += 1
        bf = ttk.Frame(f)
        bf.grid(row=r, column=0, columnspan=4, sticky="e", pady=(12, 0))

        def close():
            self._save_settings()
            d.destroy()
            self._set_win = None
        ttk.Button(bf, text="Schließen", command=close, width=14).pack(side="right")
        d.protocol("WM_DELETE_WINDOW", close)
        d.bind("<Escape>", lambda e: close())
        try:
            TH.title_bar(d)
        except Exception:       # noqa: BLE001
            pass
        d.update_idletasks()
        try:
            x = self.winfo_rootx() + max(0, (self.winfo_width() - d.winfo_reqwidth()) // 2)
            y = self.winfo_rooty() + 40
            sw, sh = SF.work_area(self)
            d.geometry(f"+{max(0, min(x, sw - d.winfo_reqwidth()))}+{max(0, min(y, sh - d.winfo_reqheight()))}")
        except tk.TclError:
            pass

    def _build_fancut_tab(self, f):
        """Einstellungen für den Fan-Cut (Bild der eingesetzten Szenen, Kodierung)."""
        from . import fancut as FC
        self.fc_smart = tk.StringVar(value="smart")
        self.fc_encoder = tk.StringVar(value=FC.ENCODERS["x264"])
        self.fc_crf = tk.DoubleVar(value=18.0)
        self.fc_preset = tk.StringVar(value="slow")
        self.fc_res = tk.StringVar(value="wie Hauptfassung")
        self.fc_full_deint = tk.BooleanVar(value=False)
        self.fc_deint = tk.StringVar(value=FC.DEINT["auto"])
        self.fc_fpsconv = tk.StringVar(value=FC.FPSCONV["drop"])
        self.fc_frame = tk.StringVar(value="auto")      # auto | manual (von Hand im Crop-Fenster festgelegt)
        self.fc_cl = tk.IntVar(value=0)
        self.fc_ct = tk.IntVar(value=0)
        self.fc_cr = tk.IntVar(value=0)
        self.fc_cb = tk.IntVar(value=0)
        self.fc_frame_review = tk.BooleanVar(value=True)
        self.fc_color = tk.BooleanVar(value=True)
        self.fc_bars = tk.BooleanVar(value=True)
        self.fc_external = tk.BooleanVar(value=False)
        self.fc_min_s = tk.DoubleVar(value=3.0)
        f.columnconfigure(1, weight=1)
        r = 0
        g = ttk.Frame(f)
        g.grid(row=r, column=0, columnspan=4, sticky="w")
        ttk.Label(g, text="Schnitt:").pack(side="left")
        ttk.Radiobutton(g, text="Smart-Cut (empfohlen: Hauptfassung unverändert kopieren, nur neue Stellen kodieren)",
                        value="smart", variable=self.fc_smart, command=self._fc_enc_vis).pack(side="left", padx=(6, 0))
        ttk.Radiobutton(g, text="Komplett neu kodieren", value="full", variable=self.fc_smart,
                        command=self._fc_enc_vis).pack(side="left", padx=(12, 0))
        r += 1
        ef = ttk.Frame(f)
        ef.grid(row=r, column=0, columnspan=4, sticky="w", pady=(3, 0))
        self._fc_ef = ef
        ttk.Label(ef, text="Kodierer:").pack(side="left")
        ttk.Combobox(ef, textvariable=self.fc_encoder, values=list(FC.ENCODERS.values()), state="readonly",
                     width=30).pack(side="left", padx=4)
        ttk.Label(ef, text="CRF:").pack(side="left", padx=(6, 0))
        ttk.Spinbox(ef, from_=10, to=35, increment=1, textvariable=self.fc_crf, width=4).pack(side="left", padx=4)
        ttk.Label(ef, text="Tempo:").pack(side="left", padx=(6, 0))
        ttk.Combobox(ef, textvariable=self.fc_preset, values=["ultrafast", "veryfast", "fast", "medium", "slow",
                                                               "slower", "veryslow"], state="readonly", width=9) \
            .pack(side="left", padx=4)
        ttk.Label(ef, text="Auflösung:").pack(side="left", padx=(6, 0))
        ttk.Combobox(ef, textvariable=self.fc_res, values=["wie Hauptfassung", "2160", "1080", "720", "576", "480"],
                     state="readonly", width=15).pack(side="left", padx=4)
        ttk.Checkbutton(ef, text="Halbbilder entfernen", variable=self.fc_full_deint).pack(side="left", padx=(6, 0))
        r += 1
        g = ttk.Frame(f)
        g.grid(row=r, column=0, columnspan=4, sticky="w", pady=(4, 0))
        ttk.Label(g, text="Eingesetzte Szenen – Halbbilder/Pulldown:").pack(side="left")
        ttk.Combobox(g, textvariable=self.fc_deint, values=list(FC.DEINT.values()), state="readonly", width=28) \
            .pack(side="left", padx=4)
        ttk.Label(g, text="Bildrate angleichen:").pack(side="left", padx=(10, 0))
        ttk.Combobox(g, textvariable=self.fc_fpsconv, values=list(FC.FPSCONV.values()), state="readonly",
                     width=34).pack(side="left", padx=4)
        r += 1
        g = ttk.Frame(f)
        g.grid(row=r, column=0, columnspan=4, sticky="w", pady=(4, 0))
        ttk.Label(g, text="Ausschnitt:").pack(side="left")
        self.fc_crop_btn = ttk.Button(g, text="Ausschnitt einstellen (Crop-Fenster) …", command=self._fc_crop_now)
        self.fc_crop_btn.pack(side="left", padx=(6, 0))
        ttk.Button(g, text="Automatisch", command=self._fc_crop_auto).pack(side="left", padx=(4, 0))
        self.fc_crop_lbl = ttk.Label(g, text="", style="Hint.TLabel")
        self.fc_crop_lbl.pack(side="left", padx=(8, 0))
        r += 1
        g = ttk.Frame(f)
        g.grid(row=r, column=0, columnspan=4, sticky="w", pady=(2, 0))
        ttk.Checkbutton(g, text="Im Lauf nochmal im Crop-Fenster prüfen (dann auch eigener Ausschnitt je Szene)",
                        variable=self.fc_frame_review).pack(side="left")
        r += 1
        g = ttk.Frame(f)
        g.grid(row=r, column=0, columnspan=4, sticky="w", pady=(2, 0))
        ttk.Checkbutton(g, text="Farbe und Helligkeit angleichen", variable=self.fc_color).pack(side="left")
        ttk.Checkbutton(g, text="Schwarze Balken der Hauptfassung übernehmen", variable=self.fc_bars) \
            .pack(side="left", padx=(12, 0))
        ttk.Label(g, text="    Einsätze kürzer als").pack(side="left")
        ttk.Spinbox(g, from_=0, to=60, increment=0.5, textvariable=self.fc_min_s, width=5).pack(side="left", padx=4)
        ttk.Label(g, text="s nicht automatisch einsetzen").pack(side="left")
        r += 1
        ttk.Checkbutton(f, text="Eingesetzte Szenen extern bearbeiten: DubSync speichert sie, "
                                "wartet und übernimmt die bearbeiteten Dateien", variable=self.fc_external) \
            .grid(row=r, column=0, columnspan=4, sticky="w", pady=(2, 0))
        r += 1
        self.fc_hint = ttk.Label(f, text="", style="Hint.TLabel", wraplength=980, justify="left")
        self.fc_hint.grid(row=r, column=0, columnspan=4, sticky="w", pady=(4, 0))
        for v in (self.fc_frame, self.fc_cl, self.fc_ct, self.fc_cr, self.fc_cb):
            v.trace_add("write", lambda *a: self._fc_crop_show())
        self._fc_enc_vis()
        self._fc_crop_show()
        self._mode_changed()

    def _fc_enc_vis(self):
        if self.fc_smart.get() == "full":
            self._fc_ef.grid()
        else:
            self._fc_ef.grid_remove()

    def _fc_crop_show(self):
        try:
            if self.fc_frame.get() == "manual":
                txt = (f"von Hand: oben {self.fc_ct.get()}, unten {self.fc_cb.get()}, links {self.fc_cl.get()}, "
                       f"rechts {self.fc_cr.get()} Bildpunkte (gilt für alle Szenen)")
            else:
                txt = "automatisch (aus dem Bildvergleich mit der Hauptfassung)"
            self.fc_crop_lbl.config(text=txt)
        except (tk.TclError, AttributeError):
            pass

    def _fc_crop_auto(self):
        self.fc_frame.set("auto")

    def _fc_crop_now(self):
        """Crop-Fenster schon vor dem Start: Ausschnitt für alle eingesetzten Szenen festlegen."""
        en, de = self.en_path.get().strip(), self.de_path.get().strip()
        if not (en and de and os.path.isfile(en) and os.path.isfile(de)):
            messagebox.showinfo(APP, "Bitte zuerst oben die Ergänzung und die Hauptfassung wählen.", parent=self)
            return
        if not (self.en_info and self.en_info.get("video") and self.de_info and self.de_info.get("video")):
            messagebox.showinfo(APP, "Für das Crop-Fenster brauchen beide Dateien ein Video.", parent=self)
            return
        from . import fancut as FC
        crop = (self.fc_cl.get(), self.fc_ct.get(), self.fc_cr.get(), self.fc_cb.get()) \
            if self.fc_frame.get() == "manual" else None
        self.fc_crop_btn.config(state="disabled", text="Bilder werden geladen …")
        self.config(cursor="watch")
        box = {}

        def work():
            try:
                box["ctx"] = FC.prestart_ctx(en, de, crop, self.fc_bars.get())[0]
            except Exception as e:      # noqa: BLE001
                box["err"] = e
            self.msgs.put(("ui", lambda: self._fc_crop_open(box), threading.Event(), {}))
        threading.Thread(target=work, daemon=True).start()

    def _fc_crop_open(self, box):
        self.fc_crop_btn.config(state="normal", text="Ausschnitt einstellen (Crop-Fenster) …")
        self.config(cursor="")
        if "err" in box:
            messagebox.showerror(APP, f"Crop-Fenster nicht möglich:\n{box['err']}", parent=self)
            return
        from . import framing
        got = framing.run_framing(self, dict(ctx=box["ctx"]))
        if not got:
            return
        L, T, R, B_ = got["crop"]
        self.fc_cl.set(L)
        self.fc_ct.set(T)
        self.fc_cr.set(R)
        self.fc_cb.set(B_)
        self.fc_frame.set("manual")
        self.fc_bars.set(bool(got.get("bars")))
        self._save_settings()

    def _mode_changed(self):
        fan = self.mode.get() == "fancut"
        if not hasattr(self, "lbl_en"):
            return
        if fan:
            self.lbl_en.config(text="Ergänzung (liefert nur die fehlenden Szenen):")
            self.lbl_de.config(text="Hauptfassung (wird komplett verwendet, Bild und Ton):")
        else:
            self.lbl_en.config(text="Referenz-Fassung (bestimmt Länge und Bild):")
            self.lbl_de.config(text="Anzupassende Fassung (kürzer / andere Schnittfassung):")
        if hasattr(self, "_auto_name"):
            self._refresh_auto_name()
        if hasattr(self, "src_info"):
            self._update_info()
        if hasattr(self, "fc_hint"):
            self.fc_hint.config(text=(
                "Hauptfassung bleibt komplett (Bild, alle Ton- und Untertitelspuren); fehlende Szenen kommen aus der "
                "Ergänzung, nie doppelt. Ausgabe: MKV."))
        # Was nur für einen Modus gilt, wird im anderen ausgeblendet
        if not hasattr(self, "_dub_only"):
            self._dub_only = []
            out = self.nb.nametowidget(self.nb.tabs()[0])
            for w in out.grid_slaves():
                gi = w.grid_info()
                row, col = int(gi["row"]), int(gi["column"])
                if row in (0, 2, 3, 4) or (row == 1 and col >= 2):
                    self._dub_only.append(w)
            for w in self._sp_tab.grid_slaves():
                if int(w.grid_info()["row"]) in (0, 5) or (int(w.grid_info()["row"]) == 5):
                    self._dub_only.append(w)
        for w in self._dub_only:
            if fan:
                w.grid_remove()
            else:
                w.grid()
        try:
            if fan:
                self.nb.add(self._fc_tab, text="  Fan-Cut  ")
            else:
                if self.nb.select() == str(self._fc_tab):
                    self.nb.select(0)
                self.nb.hide(self._fc_tab)
        except (AttributeError, tk.TclError):
            pass

    def _build_speech_tab(self, sp):
        sp.columnconfigure(1, weight=1)
        self.speech_cuts = tk.BooleanVar(value=True)
        self.speech_ext = tk.DoubleVar(value=3.0)
        self.wmodel = tk.StringVar(value=list(SP.MODELS)[0])
        self.wdevice = tk.StringVar(value=list(SP.DEVICES)[0])
        self.subs_langs = []
        self.deepl_key = tk.StringVar()
        ok = SP.whisper_available()
        self.gpu_txt = tk.StringVar(value="Grafikkarte wird geprüft …" if ok else "")
        self._gpu_style = "Hint.TLabel"
        f = ttk.Frame(sp)
        f.grid(row=0, column=0, columnspan=3, sticky="w")
        self._w_speech = ttk.Checkbutton(f, text="Übergänge zwischen den Sprachen in Sprechpausen legen (nicht "
                                                 "mitten im Wort)", variable=self.speech_cuts)
        self._w_speech.pack(side="left")
        ttk.Label(f, text="   eingefügte Stelle max. verlängern um").pack(side="left")
        ttk.Spinbox(f, from_=0, to=15, increment=0.5, width=5, textvariable=self.speech_ext).pack(side="left")
        ttk.Label(f, text="s je Seite").pack(side="left")
        ttk.Label(sp, text=("Spracherkennung: Whisper installiert (Modell und Grafikkarte: „Einstellungen …“)" if ok
                            else "Whisper nicht installiert – nur einfache Pausenerkennung, keine Untertitel. "
                                 "DubSync_starten.bat erneut ausführen."),
                  style="Hint.TLabel" if ok else "Err.TLabel").grid(row=1, column=0, columnspan=3, sticky="w",
                                                                     pady=(2, 0))
        if ok:
            threading.Thread(target=lambda: self.msgs.put(("gpu", SP.gpu_info())), daemon=True).start()
        ttk.Separator(sp).grid(row=2, column=0, columnspan=3, sticky="ew", pady=6)
        ttk.Label(sp, text="Forced-Untertitel für eingefügte Stellen:").grid(row=3, column=0, sticky="w")
        self.subs = tk.StringVar(value="Keine")
        self.subs_cb = ttk.Combobox(sp, textvariable=self.subs, values=["Keine"], state="readonly")
        self.subs_cb.grid(row=3, column=1, columnspan=2, sticky="ew", padx=4)
        self.subs_cb.bind("<<ComboboxSelected>>", lambda e: self._subs_changed())
        self.subs_file = ""
        ttk.Label(sp, text="Sprachen (automatisch):").grid(row=4, column=0, sticky="w", pady=(4, 0))
        f = ttk.Frame(sp)
        f.grid(row=4, column=1, columnspan=2, sticky="ew", pady=(4, 0))
        ttk.Button(f, text="Sprachen wählen …", command=self._pick_langs).pack(side="left", padx=4)
        self.langs_lbl = ttk.Label(f, text="")
        self.langs_lbl.pack(side="left", padx=6)
        ttk.Label(f, text="(Übersetzung: offline oder mit DeepL-Schlüssel aus „Einstellungen …“)",
                  style="Hint.TLabel").pack(side="left", padx=6)
        ttk.Label(sp, text="Untertitel der anzupassenden Fassung übertragen:").grid(row=5, column=0, sticky="w",
                                                                                   pady=(4, 0))
        self.adj_subs = tk.StringVar(value="Keine")
        self.adj_subs_cb = ttk.Combobox(sp, textvariable=self.adj_subs, values=["Keine"], state="readonly")
        self.adj_subs_cb.grid(row=5, column=1, columnspan=2, sticky="ew", padx=4, pady=(4, 0))
        self.adj_subs_cb.bind("<<ComboboxSelected>>", lambda e: self._adj_subs_changed())
        self._langs_changed()

    def _update_adj_subs(self):
        vals = ["Keine"]
        if self.de_info:
            vals += [f"Spur {ff.describe_sub(x)}" for x in self.de_info["subs"] if x["text"]]
        vals.append("Externe SRT-Datei …")
        if self.adj_subs_file:
            vals.insert(-1, f"Datei: {os.path.basename(self.adj_subs_file)}")
        self.adj_subs_cb["values"] = vals
        if self.adj_subs.get() not in vals:
            self.adj_subs.set("Keine")

    def _adj_subs_changed(self):
        if self.adj_subs.get().startswith("Externe"):
            p = filedialog.askopenfilename(title="Untertitel der anzupassenden Fassung",
                                           initialdir=self._initial_dir("subs"),
                                           filetypes=[("SRT-Untertitel", "*.srt"), ("Alle Dateien", "*.*")])
            if p:
                self.adj_subs_file = os.path.normpath(p)
                self.last_dirs["subs"] = os.path.dirname(p)
                self._update_adj_subs()
                self.adj_subs.set(f"Datei: {os.path.basename(p)}")
            else:
                self.adj_subs.set("Keine")

    def _pick_extra(self):
        if not self.de_info:
            messagebox.showinfo(APP, "Bitte zuerst die anzupassende Fassung wählen.")
            return
        main = self.de_track.current()
        others = [a for a in self.de_info["audio"] if a["rel"] != main]
        if not others:
            messagebox.showinfo(APP, "Die anzupassende Datei hat keine weiteren Tonspuren.")
            return
        d = tk.Toplevel(self)
        d.title("Weitere Spuren anpassen")
        d.transient(self)
        d.grab_set()
        ttk.Label(d, text="Diese Spuren derselben Datei werden mit derselben Schnittliste angepasst\n"
                          "(z. B. Stereo-Fassung oder Kommentar) und als zusätzliche Spuren ausgegeben:",
                  padding=10).pack(anchor="w")
        vs = {}
        for a in others:
            v = tk.BooleanVar(value=a["rel"] in self.extra_tracks)
            vs[a["rel"]] = v
            ttk.Checkbutton(d, text=ff.describe_audio(a), variable=v).pack(anchor="w", padx=14)

        def ok():
            self.extra_tracks = [k for k, v in vs.items() if v.get()]
            self._update_info()
            d.destroy()
        b = ttk.Frame(d, padding=10)
        b.pack(fill="x")
        ttk.Button(b, text="OK", command=ok).pack(side="right")
        ttk.Button(b, text="Abbrechen", command=d.destroy).pack(side="right", padx=6)

    def _langs_changed(self):
        self.langs_lbl.config(text=", ".join(TR.lang_name(c) for c in self.subs_langs)
                              or f"{self.adj_lang.get()} (Zielsprache)")

    def _pick_langs(self):
        d = tk.Toplevel(self)
        d.title("Untertitel-Sprachen")
        d.transient(self)
        d.grab_set()
        ttk.Label(d, text="Für welche Sprachen sollen Untertitel der eingefügten Stellen erstellt werden?\n"
                          "Jede Sprache wird eine eigene Untertitelspur (die erste ist Standard).",
                  padding=10).grid(row=0, column=0, columnspan=4, sticky="w")
        vars_ = {}
        for n, (name, code, *_x) in enumerate(TR.LANGS):
            v = tk.BooleanVar(value=code in self.subs_langs)
            vars_[code] = v
            ttk.Checkbutton(d, text=name, variable=v).grid(row=1 + n // 4, column=n % 4, sticky="w", padx=10)

        def ok():
            chosen = [c for c in self.subs_langs if vars_.get(c) and vars_[c].get()]
            chosen += [c for _, c, *_x in TR.LANGS if vars_[c].get() and c not in chosen]
            if chosen == [self._code(self.adj_lang)]:
                chosen = []   # = immer die Zielsprache
            self.subs_langs = chosen
            self._langs_changed()
            d.destroy()
        b = ttk.Frame(d, padding=10)
        b.grid(row=99, column=0, columnspan=4, sticky="e")
        ttk.Button(b, text="OK", command=ok).pack(side="right")
        ttk.Button(b, text="Abbrechen", command=d.destroy).pack(side="right", padx=6)

    # ------------------------------------------------------------- Rechtsklick-Menü
    def _install_context_menu(self):
        """Ausschneiden/Kopieren/Einfügen/Alles markieren per Rechtsklick in allen Eingabefeldern."""
        menu = tk.Menu(self, tearoff=0)
        self._ctx_menu = menu
        for cls in ("TEntry", "Entry", "TCombobox", "TSpinbox", "Spinbox", "Text"):
            self.bind_class(cls, "<Button-3>", self._show_context_menu, add="+")
            self.bind_class(cls, "<Control-a>", self._select_all, add="+")
            self.bind_class(cls, "<Control-A>", self._select_all, add="+")

    def _readonly(self, w):
        try:
            if isinstance(w, tk.Text):
                return w is self.log_txt
            return "readonly" in str(w.cget("state")) or str(w.cget("state")) == "disabled"
        except tk.TclError:
            return False

    def _select_all(self, event):
        w = event.widget
        try:
            if isinstance(w, tk.Text):
                w.tag_add("sel", "1.0", "end-1c")
            else:
                w.selection_range(0, "end")
                w.icursor("end")
        except tk.TclError:
            pass
        return "break"

    def _show_context_menu(self, event):
        w = event.widget
        try:
            w.focus_set()
        except tk.TclError:
            pass
        ro = self._readonly(w)
        if isinstance(w, tk.Text):
            has_sel = bool(w.tag_ranges("sel"))
        else:
            try:
                has_sel = w.selection_present()
            except (tk.TclError, AttributeError):
                has_sel = False
        if not has_sel and not isinstance(w, tk.Text):
            try:  # nichts markiert -> ganzes Feld markieren, damit "Kopieren" sofort klappt
                w.selection_range(0, "end")
                has_sel = bool(w.get())
            except (tk.TclError, AttributeError):
                pass
        try:
            clip = bool(self.clipboard_get())
        except tk.TclError:
            clip = False
        m = self._ctx_menu
        m.delete(0, "end")
        st = lambda ok: "normal" if ok else "disabled"
        m.add_command(label="Ausschneiden", accelerator="Strg+X", state=st(has_sel and not ro),
                      command=lambda: w.event_generate("<<Cut>>"))
        m.add_command(label="Kopieren", accelerator="Strg+C", state=st(has_sel),
                      command=lambda: self._copy(w))
        m.add_command(label="Einfügen", accelerator="Strg+V", state=st(clip and not ro),
                      command=lambda: self._paste(w))
        m.add_separator()
        m.add_command(label="Alles markieren", accelerator="Strg+A",
                      command=lambda: self._select_all(type("E", (), {"widget": w})()))
        if not ro and not isinstance(w, tk.Text):
            m.add_command(label="Feld leeren", command=lambda: w.delete(0, "end"))
        m.tk_popup(event.x_root, event.y_root)
        m.grab_release()
        return "break"

    def _copy(self, w):
        try:
            txt = w.get("sel.first", "sel.last") if isinstance(w, tk.Text) else w.selection_get()
        except tk.TclError:
            txt = w.get() if not isinstance(w, tk.Text) else ""
        if txt:
            self.clipboard_clear()
            self.clipboard_append(txt)

    def _paste(self, w):
        try:
            txt = self.clipboard_get()
        except tk.TclError:
            return
        if isinstance(w, tk.Text):
            w.insert("insert", txt)
            return
        txt = txt.strip().strip('"').replace("\r", "").replace("\n", " ")  # z. B. "Als Pfad kopieren"
        try:
            if w.selection_present():
                w.delete("sel.first", "sel.last")
        except tk.TclError:
            pass
        w.insert("insert", txt)
        w.icursor("insert")
        w.focus_set()
        self._path_pasted(w)

    def _path_pasted(self, w):
        """Wurde ein Dateipfad in ein Quellenfeld eingefügt, die Datei gleich einlesen."""
        for which, var in (("en", self.en_path), ("de", self.de_path), ("video", self.video_path)):
            if str(w.cget("textvariable")) == str(var) and os.path.isfile(var.get()):
                p = os.path.normpath(var.get())
                var.set(p)
                self.last_dirs[which] = os.path.dirname(p)
                if which == "en":
                    if not self.out_dir.get():
                        self.out_dir.set(os.path.dirname(p))
                    self._reset_mkv_meta()
                if which in ("en", "de"):
                    self._refresh_auto_name()
                self._probe(which, p)

    # ------------------------------------------------------------- Dateien
    def _initial_dir(self, which, current=""):
        if current and os.path.isdir(os.path.dirname(current)):
            return os.path.dirname(current)
        d = self.last_dirs.get(which)
        if d and os.path.isdir(d):
            return d
        for other in ("en", "de", "video", "out"):
            d = self.last_dirs.get(other)
            if d and os.path.isdir(d):
                return d
        return os.path.expanduser("~")

    def _pick(self, which):
        titles = {"en": "Referenz-Fassung wählen", "de": "Anzupassende Fassung wählen",
                  "video": "Videodatei wählen"}
        cur = {"en": self.en_path, "de": self.de_path, "video": self.video_path}[which].get()
        p = filedialog.askopenfilename(title=titles[which], filetypes=MEDIA_TYPES,
                                       initialdir=self._initial_dir(which, cur))
        if not p:
            return
        p = os.path.normpath(p)
        self.last_dirs[which] = os.path.dirname(p)
        if which == "en":
            self.en_path.set(p)
            if not self.out_dir.get():
                self.out_dir.set(os.path.dirname(p))
            self._reset_mkv_meta()
            self._refresh_auto_name()
        elif which == "de":
            self.de_path.set(p)
            self._refresh_auto_name()
        else:
            self.video_path.set(p)
        self._probe(which, p)

    def _refresh_auto_name(self):
        """Dateinamen-Vorschlag neu bilden (Titel aus der anzupassenden Datei, Rest aus der Referenz) –
        nur solange der Nutzer den Namen nicht selbst geändert hat."""
        from .pipeline import default_name
        en = self.en_path.get().strip()
        de = self.de_path.get().strip()
        fan = getattr(self, "mode", None) is not None and self.mode.get() == "fancut"
        if fan and not de:
            return
        if (en or fan) and (not self.out_name.get() or self.out_name.get() == self._auto_name):
            self._auto_name = (os.path.splitext(os.path.basename(de))[0] + ".FanCut" if fan else
                               default_name(en, self._code(self.adj_lang), de))
            self.out_name.set(self._auto_name)

    def _name_search(self):
        from . import namedialog as ND
        en = self.en_path.get().strip()
        if not en:
            messagebox.showinfo(APP, "Bitte zuerst die Referenz-Fassung wählen (Reiter 1).")
            return
        ch = {"stereo": 2, "5.1": 6, "7.1": 8, "mono": 1}.get(CHANNEL_CHOICES.get(self.channels.get()), 0)
        if not ch and self.de_info and self.de_info.get("audio"):
            try:
                ch = self.de_info["audio"][max(0, self.de_track.current())]["channels"]
                if CHANNEL_CHOICES.get(self.channels.get()) == "best" and self.en_info and self.en_info.get("audio"):
                    ch = max(ch, self.en_info["audio"][max(0, self.en_track.current())]["channels"])
            except (IndexError, KeyError):
                ch = 2
        others = [a.get("lang") for a in (self.en_info or {}).get("audio", [])] \
            if self.mux.get() and self.keep_orig.get() else []
        jobs = [{"key": j["iid"], "filename": os.path.basename(j["job"].en_path),
                 "adj_filename": os.path.basename(j["job"].de_path or ""),
                 "video_path": j["job"].video_path or j["job"].en_path}
                for j in self.jobs if j["status"] == "wartet"]
        ctx = dict(filename=os.path.basename(en), adj_filename=os.path.basename(self.de_path.get().strip()),
                   video_path=self.video_path.get().strip() or en,
                   fmt=self.fmt.get(), channels=ch, adj_lang=self._code(self.adj_lang), other_langs=others,
                   name=self.out_name.get(), tmdb_key=self.tmdb_key.get().strip(),
                   custom_tags=[t for t in self.custom_tags.get().split(",") if t.strip()],
                   settings=self.name_settings, jobs=jobs, ffprobe=ff.FFPROBE,
                   name_is_auto=self.out_name.get() == self._auto_name,
                   state=self.name_states.get((en, self.de_path.get().strip())))
        d = ND.NameDialog(self, ctx)
        self.wait_window(d)
        r = d.result
        if not r:
            return
        self.name_settings = r["settings"]
        if r.get("state"):          # beim nächsten Öffnen für dieselben Dateien wieder herstellen
            self.name_states[(en, self.de_path.get().strip())] = r["state"]
        if r["all"]:
            for key, name, title, ids in r["all"]:
                j = next((x for x in self.jobs if x["iid"] == key), None)
                if j is None:
                    continue
                j["job"].out_name, j["job"].mkv_title, j["job"].mkv_ids = name, title, tuple(ids)
                self.tree.item(key, values=(j["job"].label(), j["job"].fmt, j["status"]))
        else:
            self.out_name.set(r["name"])
            self.mkv_title.set(r["mkv_title"])
            self.mkv_ids = tuple(r["mkv_ids"])
            self._show_mkv_meta()
        self._save_settings()

    def _show_mkv_meta(self):
        parts = []
        if self.mkv_title.get().strip():
            parts.append(f"MKV-Titel: {self.mkv_title.get().strip()}")
        parts += [f"{k}: {v}" for k, v in self.mkv_ids]
        txt = "   ".join(parts) or "(ohne Endung)"
        self.mkv_lbl.config(text=txt if len(txt) <= 60 else txt[:58] + " …")

    def _reset_mkv_meta(self):
        self.mkv_title.set("")
        self.mkv_ids = ()
        if hasattr(self, "mkv_lbl"):
            self._show_mkv_meta()

    def _pick_dir(self):
        p = filedialog.askdirectory(title="Zielordner wählen",
                                    initialdir=self.out_dir.get() if os.path.isdir(self.out_dir.get())
                                    else self._initial_dir("out"))
        if p:
            self.out_dir.set(os.path.normpath(p))
            self.last_dirs["out"] = os.path.normpath(p)

    def _probe(self, which, path):
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            info = ff.probe(path)
        except Exception as e:
            messagebox.showerror(APP, f"Datei kann nicht gelesen werden:\n{e}")
            return
        finally:
            self.config(cursor="")
        if which in ("en", "de") and not info["audio"]:
            messagebox.showerror(APP, "Diese Datei enthält keine Tonspur.")
            return
        if which == "en":
            self.en_info = info
            self.en_track["values"] = [ff.describe_audio(a) for a in info["audio"]]
            pick = next((a["rel"] for a in info["audio"] if TR.lang_from_tag(a["lang"]) == self._code(self.ref_lang)), 0)
            self.en_track.current(pick)
        elif which == "de":
            self.de_info = info
            self.de_track["values"] = [ff.describe_audio(a) for a in info["audio"]]
            pick = next((a["rel"] for a in info["audio"] if TR.lang_from_tag(a["lang"]) == self._code(self.adj_lang)), 0)
            self.de_track.current(pick)
        else:
            self.vid_info = info
        if which == "de":
            self.extra_tracks = []
            self._update_adj_subs()
        if which in ("en", "de") and not getattr(self, "_loading_project", False):
            self.project_file = ""
        self._update_subs()
        self._update_info()
        self._update_default_choices()

    def _update_info(self):
        t = []
        fan = self.mode.get() == "fancut"
        if self.en_info:
            t.append(f"{'Ergänzung' if fan else 'Referenz'} {ff.fmt_time(self.en_info['duration'], ms=False)}"
                     + (" (Video)" if self.en_info["video"] else " (nur Ton)"))
        if self.de_info:
            t.append(f"{'Hauptfassung' if fan else 'Anzupassen'} {ff.fmt_time(self.de_info['duration'], ms=False)}")
        if self.en_info and self.de_info and self.en_info["duration"] and self.de_info["duration"]:
            diff = self.en_info["duration"] - self.de_info["duration"]
            t.append(f"Unterschied {diff:+.3f} s".replace(".", ","))
        if self.extra_tracks:
            t.append(f"+ {len(self.extra_tracks)} weitere Spur(en)")
        if self.project_file:
            t.append(f"Projekt: {os.path.basename(self.project_file)} (Analyse wird übernommen)")
        self.src_info.config(text="  ·  ".join(t))

    @staticmethod
    def _code(var):
        return next((c for n, c, *_x in TR.LANGS if n == var.get()), "en")

    def _langs_sel_changed(self):
        if self._code(self.ref_lang) == self._code(self.adj_lang):
            messagebox.showinfo(APP, "Beide Fassungen haben dieselbe Sprache – z. B. Kinofassung mit alter "
                                     "Synchro als Referenz und Director's Cut mit neuer Synchro (oder umgekehrt).\n\n"
                                     "Das funktioniert genauso: Die Referenz bestimmt Länge und Bild, die andere "
                                     "Fassung wird angepasst; fehlende Stellen kommen aus der Referenz. In Anzeigen "
                                     "und Bericht steht „(Referenz)“ bzw. „(anzupassen)“ hinter der Sprache. "
                                     "Automatische Untertitel entfallen.")
        self._refresh_auto_name()
        self._langs_changed()
        self._update_default_choices()
        self._update_subs()

    def _update_default_choices(self):
        name = self.track_title.get().strip() or f"{self.adj_lang.get()} (angepasst)"
        vals = [f"Neue Spur: {name}"]
        src = self._sub_source()
        if src and self.keep_orig.get():
            vals += [f"Original {ff.describe_audio(a)}" for a in src["audio"]]
        old = self.default_cb.current() if self.default_cb["values"] else 0
        self.default_cb["values"] = vals
        self.default_cb.current(old if 0 <= old < len(vals) else 0)

    def _sub_source(self):
        return self.vid_info if (self.video_path.get() and self.vid_info) else self.en_info

    def _update_subs(self):
        vals = ["Keine", AUTO_SUBS]
        src = self._sub_source()
        if src:
            vals += [f"Spur {ff.describe_sub(s)}" for s in src["subs"] if s["text"]]
        vals.append("Externe SRT-Datei …")
        self.subs_cb["values"] = vals
        if self.subs.get() not in vals or self.subs.get() in ("Keine", AUTO_SUBS):
            want = self._code(self.adj_lang)
            pref = next((v for v in vals if v.startswith("Spur #") and
                         TR.lang_from_tag(v.split(":")[1].split("–")[0].strip()) == want), None)
            if pref is None:   # keine deutsche Untertitelspur vorhanden -> selbst erstellen
                pref = AUTO_SUBS if SP.whisper_available() else "Keine"
            self.subs.set(pref)

    def _subs_changed(self):
        if self.subs.get().startswith("Externe"):
            p = filedialog.askopenfilename(title="Untertitel wählen", initialdir=self._initial_dir("subs"),
                                           filetypes=[("SRT-Untertitel", "*.srt"), ("Alle Dateien", "*.*")])
            if p:
                self.subs_file = os.path.normpath(p)
                self.last_dirs["subs"] = os.path.dirname(self.subs_file)
                vals = list(self.subs_cb["values"])
                label = f"Datei: {os.path.basename(p)}"
                vals = [v for v in vals if not v.startswith("Datei:")]
                vals.insert(-1, label)
                self.subs_cb["values"] = vals
                self.subs.set(label)
            else:
                self.subs.set("Keine")

    def _fmt_changed(self):
        name = self.fmt.get()
        choices = ["Automatisch"]
        if name in O.FORMATS:
            choices += O.FORMATS[name].get("choices", [])
        self.br_cb["values"] = choices
        if self.bitrate.get() not in choices:
            self.bitrate.set("Automatisch")

    # ------------------------------------------------------------- Aufträge
    def _make_job(self, override=None):
        if override:
            return self._job_from_settings(**override)
        # von Hand eingetippte/eingefügte Pfade einlesen
        for which, var, info in (("en", self.en_path, self.en_info), ("de", self.de_path, self.de_info)):
            p = var.get().strip().strip('"')
            if p and os.path.isfile(p) and (not info or os.path.normcase(info["path"]) != os.path.normcase(p)):
                var.set(os.path.normpath(p))
                self._probe(which, os.path.normpath(p))
        if not self.en_info or not self.en_path.get():
            messagebox.showwarning(APP, "Bitte zuerst die Referenz-Fassung wählen.")
            return None
        if not self.de_info or not self.de_path.get():
            messagebox.showwarning(APP, "Bitte die anzupassende Fassung wählen.")
            return None
        if os.path.normcase(self.en_path.get()) == os.path.normcase(self.de_path.get()) and \
                self.en_track.current() == self.de_track.current():
            messagebox.showwarning(APP, "Referenz- und anzupassende Spur sind identisch.")
            return None
        if self.mode.get() != "fancut" and self.fmt.get() not in O.FORMAT_NAMES:
            d = FormatDialog(self, self.fmt.get())
            if not d.result:
                return None
            self.fmt.set(d.result)
            self._fmt_changed()
        from .pipeline import safe_name
        if self.out_name.get().strip() and not safe_name(self.out_name.get()):
            messagebox.showwarning(APP, "Der Dateiname ist ungültig.")
            return None
        return self._job_from_settings(
            en_path=self.en_path.get(), en_track=max(0, self.en_track.current()), de_path=self.de_path.get(),
            de_track=max(0, self.de_track.current()), out_name=self.out_name.get(),
            out_dir=self.out_dir.get() or os.path.dirname(self.en_path.get()),
            extra_tracks=tuple(self.extra_tracks), project_file=self.project_file,
            adj_subs=self.adj_subs.get(), video_path=self.video_path.get(),
            mkv_title=self.mkv_title.get().strip(), mkv_ids=self.mkv_ids)

    def _job_from_settings(self, en_path, en_track, de_path, de_track, out_name, out_dir, extra_tracks=(),
                           project_file="", adj_subs="Keine", video_path="", mkv_title="", mkv_ids=()):
        out = out_dir
        sub = self.subs.get()
        subs_mode, subs_track, subs_file = "none", 0, ""
        if sub == AUTO_SUBS:
            subs_mode = "auto"

        elif sub.startswith("Spur #"):
            subs_mode, subs_track = "track", int(sub.split("#")[1].split(":")[0])
        elif sub.startswith("Datei:"):
            subs_mode, subs_file = "file", self.subs_file
        try:
            extra, xf, ms = float(self.extra_db.get()), float(self.xfade.get()), float(self.maxshift.get())
            ext = float(self.speech_ext.get())
        except (tk.TclError, ValueError):
            messagebox.showwarning(APP, "Bitte gültige Zahlen bei den Optionen eingeben.")
            return None
        adj_mode, adj_track, adj_file = "none", 0, ""
        if adj_subs.startswith("Spur #"):
            adj_mode, adj_track = "track", int(adj_subs.split("#")[1].split(":")[0])
        elif adj_subs.startswith("Datei:"):
            adj_mode, adj_file = "file", self.adj_subs_file
        return Job(en_path=en_path, en_track=en_track, de_path=de_path, de_track=de_track, out_dir=out,
                   fmt=self.fmt.get(), bitrate="" if self.bitrate.get() == "Automatisch" else self.bitrate.get(),
                   channels=CHANNEL_CHOICES[self.channels.get()], sample_rate=SR_CHOICES[self.srate.get()],
                   loudness=self.loud.get(), extra_gain_db=extra, tempo_auto=self.tempo.get(),
                   keep_pitch=self.keep_pitch.get(), upmix=self.upmix.get(), max_precision=self.max_prec.get(), mux_mkv=self.out_mode.get() != "audio",
                   audio_copy=self.out_mode.get() == "both", video_path=video_path,
                   parts_mode=next((k for k, v in EXP.PART_MODES.items() if v == self.parts_mode.get()), "none"),
                   fanedit=self.fanedit.get(),
                   keep_orig=self.keep_orig.get(), default_audio=max(0, self.default_cb.current()),
                   out_name=out_name, track_title=self.track_title.get().strip(),
                   ref_lang=self._code(self.ref_lang), adj_lang=self._code(self.adj_lang),
                   subs_mode=subs_mode, subs_langs=tuple(self.subs_langs), deepl_key=self.deepl_key.get().strip(),
                   speech_cuts=self.speech_cuts.get(), speech_ext_s=ext,
                   whisper_model=SP.MODELS.get(self.wmodel.get(), "small"),
                   whisper_device=SP.DEVICES.get(self.wdevice.get(), "auto"), debug=self.debug.get(),
                   subs_track=subs_track, subs_file=subs_file, chapters=self.chapters.get(),
                   previews=self.previews.get(), xfade_ms=xf, maxshift_min=ms, review=self.review_var.get(),
                   allow_reorder=self.reorder.get(), detect_errors=self.detect_err.get(),
                   video_match=self.video_match.get(), video_hw=self.video_hw.get(),
                   sensitivity=SENS_MODES.get(self.sensitivity.get(), "normal"),
                   err_mode=ERR_MODES[self.err_mode.get()], extra_tracks=tuple(extra_tracks),
                   project_file=project_file, adj_subs_mode=adj_mode, adj_subs_track=adj_track,
                   adj_subs_file=adj_file, mkv_title=mkv_title, mkv_ids=tuple(mkv_ids), **self._fc_job())

    def _fc_job(self):
        from . import fancut as FC

        def num(v, d):
            try:
                return float(v.get())
            except (tk.TclError, ValueError):
                return d
        res = self.fc_res.get()
        return dict(fancut=self.mode.get() == "fancut", fc_smart=self.fc_smart.get() == "smart",
                    fc_encoder=next((k for k, v in FC.ENCODERS.items() if v == self.fc_encoder.get()), "x264"),
                    fc_crf=num(self.fc_crf, 18.0), fc_preset=self.fc_preset.get() or "slow",
                    fc_res=res if res.isdigit() else "keep", fc_full_deint=self.fc_full_deint.get(),
                    fc_deint=next((k for k, v in FC.DEINT.items() if v == self.fc_deint.get()), "auto"),
                    fc_fpsconv=next((k for k, v in FC.FPSCONV.items() if v == self.fc_fpsconv.get()), "drop"),
                    fc_frame=self.fc_frame.get(),
                    fc_crop=",".join(str(int(num(v, 0))) for v in (self.fc_cl, self.fc_ct, self.fc_cr, self.fc_cb)),
                    fc_frame_review=self.fc_frame_review.get(),
                    fc_color=self.fc_color.get(), fc_bars=self.fc_bars.get(), fc_external=self.fc_external.get(),
                    fc_min_s=max(0.0, num(self.fc_min_s, 3.0)))

    def _add(self):
        job = self._make_job()
        if not job:
            return False
        iid = self.tree.insert("", "end", values=(job.label(), "Fan-Cut (MKV)" if job.fancut else job.fmt, "wartet"))
        self._save_settings()
        self.jobs.append({"job": job, "iid": iid, "status": "wartet", "result": None})
        self._save_settings()
        return True

    def _remove(self):
        for iid in self.tree.selection():
            j = next((j for j in self.jobs if j["iid"] == iid), None)
            if j and j["status"] == "läuft":
                continue
            self.tree.delete(iid)
            self.jobs = [x for x in self.jobs if x["iid"] != iid]

    def _selected(self):
        sel = self.tree.selection()
        if sel:
            return next((j for j in self.jobs if j["iid"] == sel[0]), None)
        done = [j for j in self.jobs if j["result"]]
        return done[-1] if done else None

    def _open_report(self):
        j = self._selected()
        if j and j["result"]:
            open_path(j["result"]["report"])

    def _open_folder(self):
        j = self._selected()
        if j:
            open_path(j["job"].out_dir)

    # ------------------------------------------------------------- Ablauf
    def _start(self):
        if self.worker and self.worker.is_alive():
            return
        if not any(j["status"] == "wartet" for j in self.jobs):
            if not self._add():
                return
        ff.CANCEL.clear()
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.worker = threading.Thread(target=self._work, daemon=True)
        self.worker.start()

    def _stop(self):
        if messagebox.askyesno(APP, "Laufenden Auftrag abbrechen?"):
            ff.CANCEL.set()

    def _work(self):
        todo = [j for j in self.jobs if j["status"] == "wartet"]
        n_jobs = len(todo)
        done = 0
        while True:
            j = next((j for j in self.jobs if j["status"] == "wartet"), None)
            if j is None or ff.CANCEL.is_set():
                break
            if j not in todo:
                todo.append(j)
                n_jobs += 1
            if j["job"].detect_errors and not j.get("tv_asked"):
                ans = self._ui_call(lambda j=j: self._ask_tv(j))
                if ans is None:
                    self.msgs.put(("log", "Abgebrochen (Frage nach TV-Aufnahme)."))
                    break
                for x in self.jobs:      # gilt für alle wartenden Aufträge (ganze Staffel)
                    if x["status"] == "wartet" and x["job"].detect_errors and not x.get("tv_asked"):
                        x["job"].tv_recording = ans
                        x["tv_asked"] = True
                self.msgs.put(("log", "TV-Aufnahme: " + ("ja – Empfangsfehler werden gesucht." if ans else
                                                         "nein – kleine Versatzsprünge gelten als Schnittunterschiede.")))
            done += 1
            self.msgs.put(("status", j, "läuft"))
            self.msgs.put(("start", time.time()))
            self.msgs.put(("log", f"\n=== {j['job'].label()} ==="))
            try:
                res = run_job(j["job"], lambda m: self.msgs.put(("log", m)),
                              lambda d, k=done, n=n_jobs: self.msgs.put(("prog", d, k, n)),
                              debug=lambda m: self.msgs.put(("dbg", m)),
                              ask=lambda q: self._ui_call(lambda: messagebox.askyesno(APP, q)),
                              review=lambda data: self._ui_call(lambda: self._review(data)))
                j["result"] = res
                col = (res.get("ampel") or ("", ""))[0]
                st = "fertig" + (f" – {col.upper()}" if col else "") + \
                    (f" ({len(res['warnings'])} Hinweise)" if res["warnings"] else "")
                self.msgs.put(("status", j, st))
            except ff.Cancelled as e:
                from .pipeline import JobPaused
                if isinstance(e, JobPaused):
                    self.msgs.put(("status", j, "pausiert – Projekt gespeichert"))
                    self.msgs.put(("log", f"Pausiert. Bearbeitungsstand gespeichert in {e.path}. Weitermachen: "
                                          "Datei → Projekt laden, dann Start."))
                    continue
                self.msgs.put(("status", j, "abgebrochen"))
                self.msgs.put(("log", "Abgebrochen."))
                break
            except Exception as e:
                self.msgs.put(("status", j, "Fehler"))
                self.msgs.put(("log", f"FEHLER: {e}\n{traceback.format_exc()}"))
                jj = j["job"]
                self.msgs.put(("ui", lambda jj=jj, e=e: messagebox.askyesno(
                    APP, f"Beim Auftrag ist ein Fehler aufgetreten:\n\n{e}\n\nFehlerbericht für das Forum "
                         "erstellen?") and self._bugreport(jj), threading.Event(), {}))
        self.msgs.put(("notify",))
        self.msgs.put(("done",))

    def _ask_tv(self, j):
        """Nach dem Start einmal fragen: Ist die anzupassende Fassung eine TV-Aufnahme? True/False/None."""
        from .pipeline import guess_tv
        waiting = [x for x in self.jobs if x["status"] == "wartet" and x["job"].detect_errors and not x.get("tv_asked")]
        g, why = guess_tv(j["job"].de_path)
        hint = {True: "eher JA (TV-Aufnahme)", False: "eher NEIN (keine TV-Aufnahme)",
                None: "nicht sicher"}[g] + f" – {why}"
        more = f"\n\nDie Antwort gilt für alle {len(waiting)} wartenden Aufträge." if len(waiting) > 1 else ""
        self.deiconify()
        self.lift()
        return messagebox.askyesnocancel(
            f"{APP} – TV-Aufnahme?",
            "Ist die anzupassende Fassung eine TV-Aufnahme (z. B. mit dem Receiver aufgenommen)?\n\n"
            f"Datei: {os.path.basename(j['job'].de_path)}\n"
            f"Einschätzung von DubSync: {hint}\n\n"
            "JA: Es werden Empfangsfehler gesucht (fehlende Millisekunden, Aussetzer, Knackser) und so "
            "behandelt, wie unter „Optionen“ eingestellt.\n"
            "NEIN (z. B. DVD, Blu-ray, WEB): Es gibt keine Empfangsfehler. Kleine Versatzsprünge werden als "
            "Schnittunterschiede behandelt – Fehlendes kommt aus der Referenz, nie Stille.\n\n"
            "Abbrechen: nicht starten." + more, parent=self)

    def _ui_call(self, fn):
        """Aus dem Arbeits-Thread: fn im Fenster-Thread ausführen und auf das Ergebnis warten."""
        ev, box = threading.Event(), {}
        self.msgs.put(("ui", fn, ev, box))
        ev.wait()
        if "err" in box:
            raise box["err"]
        return box.get("res")

    def _review(self, data):
        self.deiconify()
        self.lift()
        if data.get("kind") == "framing":
            from .framing import run_framing
            return run_framing(self, data)
        if data.get("ea") is not None:
            try:
                from .editor import run_editor
                return run_editor(self, data)
            except ff.Cancelled:
                raise
            except Exception as e:          # Notlösung: bisheriges Prüf-Fenster
                ff.dbg(f"[Kontrolle] neues Fenster nicht möglich: {e}")
                self.msgs.put(("log", f"Hinweis: Neues Kontrollfenster nicht möglich ({e}) – einfaches Prüf-Fenster."))
        from .review import run_review
        return run_review(self, data)

    def _poll(self):
        try:
            last_prog = None
            while True:
                m = self.msgs.get_nowait()
                if m[0] == "log":
                    tag = "warn" if m[1].startswith(("Hinweis", "Achtung", "Warnung")) else (
                        "err" if m[1].startswith("FEHLER") else ())
                    self.log_txt.insert("end", m[1] + "\n", tag)
                    self.log_txt.see("end")
                    if tag and not self._log_shown and not self._hidden():
                        self._show_log(auto=True)        # Hinweis oder Fehler: Protokoll von selbst zeigen
                elif m[0] == "dbg":
                    self.log_txt.insert("end", m[1] + "\n", "dbg")
                    if self.debug.get():
                        self.log_txt.see("end")
                elif m[0] == "ui":
                    _, fn, ev, box = m
                    self._need_user()
                    if last_prog:   # Fortschritt vor dem Dialog noch anzeigen
                        _, d, k, n = last_prog
                        self._prog = dict(d=d, k=k, n=n, t=time.time(), step_start=time.time(),
                                          job_start=(self._prog or {}).get("job_start", time.time()))
                        self._render_progress(time.time())
                        last_prog = None
                    try:
                        box["res"] = fn()
                    except Exception as e:
                        box["err"] = e
                    finally:
                        ev.set()
                elif m[0] == "notify":
                    self._notify_done()
                elif m[0] == "gpu":
                    n_gpu, txt = m[1]
                    self.gpu_txt.set("  " + txt)
                    self._gpu_style = "Ok.TLabel" if n_gpu else "Hint.TLabel"
                    try:
                        self.gpu_lbl.config(style=self._gpu_style)
                    except (AttributeError, tk.TclError):
                        pass
                elif m[0] == "start":
                    self._prog = None
                elif m[0] == "prog":
                    last_prog = m
                elif m[0] == "status":
                    m[1]["status"] = m[2]
                    vals = list(self.tree.item(m[1]["iid"], "values"))
                    vals[2] = m[2]
                    self.tree.item(m[1]["iid"], values=vals)
                elif m[0] == "done":
                    last_prog = None
                    self._prog = None
                    self.start_btn.config(state="normal")
                    self.stop_btn.config(state="disabled")
                    self.status.config(text="Aktueller Schritt: –")
                    self.status_total.config(text="Gesamt: fertig.")
                    self.pbar["value"] = 0
                    self.pbar_total["value"] = 0
                    self.bell()
            # (unreachable)
        except queue.Empty:
            pass
        now = time.time()
        if last_prog:
            _, d, k, n = last_prog
            old = self._prog
            step_start = old["step_start"] if old and old["d"]["step_no"] == d["step_no"] and old["k"] == k \
                else now
            job_start = old["job_start"] if old and old["k"] == k else now
            self._prog = dict(d=d, k=k, n=n, t=now, step_start=step_start, job_start=job_start)
        if self._prog and self.worker and self.worker.is_alive():
            self._render_progress(now)
            if self.tray.visible:
                self.tray.set_title(f"{APP} – " + self.status_total.cget("text").replace("Gesamt: ", ""))
        elif self.tray.visible:
            self.tray.set_title(B.title())
        self.tray.poll()
        self.after(100, self._poll)

    @staticmethod
    def _fmt_dur(t):
        t = max(0, int(t))
        return f"{t // 3600}:{t // 60 % 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"

    def _remaining(self, eta, t_recv, frac, elapsed, now):
        """Restzeit läuft zwischen den Meldungen weiter herunter; ist sie abgelaufen, wird aus dem
        bisherigen Tempo neu geschätzt."""
        if eta is not None:
            rem = eta - (now - t_recv)
            if rem >= 1:
                return rem, False
        if frac > 0.02 and elapsed > 2:
            return elapsed * (1 - frac) / frac, True
        return None, False

    def _render_progress(self, now):
        p = self._prog
        d, k, n = p["d"], p["k"], p["n"]
        qfrac = ((k - 1) + d["overall"]) / max(1, n)
        self.pbar_total["value"] = int(qfrac * 1000)
        self.pbar["value"] = int(d["step_frac"] * 1000)
        el_job, el_step = now - p["job_start"], now - p["step_start"]

        def eta_txt(rem, est):
            if rem is None:
                return ""
            return f" – noch {'ungefähr ' if est else 'ca. '}{self._fmt_dur(rem)}"
        rt, et = self._remaining(d["eta_total"], p["t"], d["overall"], el_job, now)
        rs, es = self._remaining(d["eta_step"], p["t"], d["step_frac"], el_step, now)
        job_txt = f"Auftrag {k} von {n} – " if n > 1 else ""
        self.status_total.config(text=f"Gesamt: {job_txt}{d['overall'] * 100:.0f} % – läuft seit "
                                      f"{self._fmt_dur(el_job)}{eta_txt(rt, et)}")
        det = f" – {d['detail']}" if d.get("detail") else ""
        extra = ""
        if self.debug.get():
            extra = f"   [Schritt {d['step_frac']:.4f} · Gesamt {d['overall']:.4f} · letzte Meldung vor " \
                    f"{now - p['t']:.1f} s]"
        self.status.config(text=f"Schritt {d['step_no']} von {d['n_steps']}: {d['step']}{det} – "
                                f"{d['step_frac'] * 100:.0f} % – {self._fmt_dur(el_step)}{eta_txt(rs, es)}{extra}")

    def _debug_toggled(self):
        self.log_txt.tag_configure("dbg", elide=not self.debug.get())
        self.log_txt.see("end")

    def _save_log(self):
        p = filedialog.asksaveasfilename(title="Protokoll speichern", defaultextension=".log",
                                         initialdir=self._initial_dir("out"), initialfile="DubSync_Protokoll.log",
                                         filetypes=[("Protokoll", "*.log *.txt"), ("Alle Dateien", "*.*")])
        if p:
            with open(p, "w", encoding="utf-8") as f:
                f.write(ff.anon(self.log_txt.get("1.0", "end")))   # inkl. ausgeblendeter Debug-Zeilen

    # ------------------------------------------------------------- Einstellungen
    def _settings_vars(self):
        return {"channels2": self.channels, "srate": self.srate,
                "mux": self.mux, "out_mode": self.out_mode, "keep_orig": self.keep_orig, "track_title": self.track_title,
                "loud": self.loud, "extra_db": self.extra_db, "tempo": self.tempo, "keep_pitch": self.keep_pitch, "max_prec": self.max_prec,
                "chapters": self.chapters, "review": self.review_var,
                "speech_cuts": self.speech_cuts, "speech_ext": self.speech_ext,
                "wmodel": self.wmodel, "deepl_key": self.deepl_key, "wdevice": self.wdevice,
                "ref_lang": self.ref_lang, "adj_lang": self.adj_lang, "reorder": self.reorder,
                "detect_err": self.detect_err, "err_mode": self.err_mode,
                "video_match": self.video_match, "video_hw": self.video_hw,
                "close_mode": self.close_mode, "theme_mode": self.theme_mode,
                "font_step": self.font_step, "debug": self.debug, "tmdb_key": self.tmdb_key,
                "custom_tags": self.custom_tags, "parts_mode": self.parts_mode, "fanedit": self.fanedit,
                "mode": self.mode, "fc_smart": self.fc_smart, "fc_encoder": self.fc_encoder, "fc_crf": self.fc_crf,
                "fc_preset": self.fc_preset, "fc_res": self.fc_res, "fc_full_deint": self.fc_full_deint,
                "fc_deint": self.fc_deint, "fc_fpsconv": self.fc_fpsconv, "fc_frame": self.fc_frame,
                "fc_cl": self.fc_cl, "fc_ct": self.fc_ct, "fc_cr": self.fc_cr, "fc_cb": self.fc_cb,
                "fc_frame_review": self.fc_frame_review, "fc_color": self.fc_color, "fc_bars": self.fc_bars,
                "fc_external": self.fc_external, "fc_min_s": self.fc_min_s}

    def _save_settings(self):
        try:
            os.makedirs(os.path.dirname(settings_path()), exist_ok=True)
            data = {k: v.get() for k, v in self._settings_vars().items()}
            data["last_dirs"] = self.last_dirs
            data["subs_langs"] = self.subs_langs
            data["skip_version"] = self.skip_version
            data["py_warned"] = getattr(self, "py_warned", "")
            data["name_settings"] = getattr(self, "name_settings", {})
            try:
                if self.state() == "normal" and self.winfo_width() > 200:
                    data["geom"] = [self.winfo_width(), self.winfo_height()]
                else:
                    data["geom"] = getattr(self, "_saved_geom", None)
            except tk.TclError:
                pass
            with open(settings_path(), "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1)
        except Exception as e:      # noqa: BLE001
            ff.dbg(f"[Hinweis] gui:1495 ignoriert: {e}")

    def _load_settings(self):
        try:
            with open(settings_path(), encoding="utf-8") as f:
                data = json.load(f)
            for k, v in self._settings_vars().items():
                if k in data:
                    v.set(data[k])
            if "out_mode" not in data and "mux" in data:          # Einstellungen aus 2.1 und älter
                self.out_mode.set("mkv" if data["mux"] else "audio")
            if self.out_mode.get() not in ("mkv", "audio", "both"):
                self.out_mode.set("mkv")
            self.mux.set(self.out_mode.get() != "audio")
            self.last_dirs = dict(data.get("last_dirs") or {})
            self.subs_langs = list(data.get("subs_langs") or [])
            self.skip_version = str(data.get("skip_version") or "")
            self.py_warned = str(data.get("py_warned") or "")
            self.name_settings = dict(data.get("name_settings") or {})
            self._saved_geom = data.get("geom")
            self._langs_changed()
            self._debug_toggled()
            if self.err_mode.get() not in ERR_MODES:
                self.err_mode.set(list(ERR_MODES)[0])
            if self.channels.get() not in CHANNEL_CHOICES:
                self.channels.set(list(CHANNEL_CHOICES)[0])
            if self.wdevice.get() not in SP.DEVICES:
                self.wdevice.set(list(SP.DEVICES)[0])
            if self.theme_mode.get() not in TH.MODES:
                self.theme_mode.set("Hell")
            if self.close_mode.get() not in CLOSE_MODES:
                self.close_mode.set(list(CLOSE_MODES)[0])
            if self.wmodel.get() not in SP.MODELS:
                self.wmodel.set(list(SP.MODELS)[0])
            self._fmt_changed()
            if self.mode.get() not in ("dub", "fancut"):
                self.mode.set("dub")
            self._mode_changed()
        except Exception as e:      # noqa: BLE001
            ff.dbg(f"[Hinweis] gui:1519 ignoriert: {e}")

    # ------------------------------------------------------------------ Darstellung
    def _set_theme(self):
        TH.apply(self, TH.MODES.get(self.theme_mode.get(), "light"))
        for w in self.winfo_children():
            if isinstance(w, tk.Toplevel):
                TH.title_bar(w)
        self._save_settings()

    def _font(self, d):
        self.font_step.set(TH.set_step(self, 0 if d == 0 else TH.step() + d))
        self._save_settings()
        return "break"

    def _fit_main(self):
        """Fenstergröße an den Inhalt und den Bildschirm anpassen; eine selbst gewählte Größe wird gemerkt."""
        try:
            self.update_idletasks()
            sw, sh = SF.work_area(self)
            need_w = self._sf.inner.winfo_reqwidth() + 4
            need_h = self._sf.inner.winfo_reqheight() + 4
            w, h = need_w, need_h
            g = getattr(self, "_saved_geom", None)
            if g and len(g) == 2:
                w, h = max(need_w, int(g[0])), max(int(g[1]), min(need_h, 420))
            w, h = min(w, sw - 16), min(h, sh - 34)
            self.minsize(min(860, sw - 40), min(420, sh - 60))
            x = max(0, min(self.winfo_x(), sw - w - 8))
            y = max(0, min(self.winfo_y(), sh - h - 30))
            self.geometry(f"{w}x{h}+{x}+{y}")
        except (tk.TclError, ValueError, TypeError):
            pass

    def _grow(self):
        """Wird der Inhalt höher (z. B. Kodier-Zeile eingeblendet), wächst das Fenster mit, solange es auf den
        Bildschirm passt – erst danach erscheint die Bildlaufleiste."""
        try:
            if self.state() != "normal":
                return
            need = self._sf.inner.winfo_reqheight() + 4
            cur = self.winfo_height()
            if cur < 100 or need <= cur:
                self._sf._layout()
                return
            sw, sh = SF.work_area(self)
            h = min(need, sh - 34)
            if h > cur:
                y = max(0, min(self.winfo_y(), sh - h - 30))
                self.geometry(f"{self.winfo_width()}x{h}+{self.winfo_x()}+{y}")
            self.after_idle(self._sf._layout)
        except tk.TclError:
            pass

    def _fit_tree_rows(self):
        try:
            h = tkfont.nametofont("TkDefaultFont", root=self).metrics("linespace")
            ttk.Style(self).configure("Treeview", rowheight=h + 6)
        except Exception:       # noqa: BLE001
            pass

    # ------------------------------------------------------------------ Schließen / Infobereich
    def _close(self):
        """Klick auf X: je nach Einstellung verkleinern oder beenden (beim ersten Mal fragen)."""
        mode = CLOSE_MODES.get(self.close_mode.get(), "ask")
        if mode == "ask":
            mode = self._ask_close()
            if mode is None:
                return
            self.close_mode.set(next(k for k, v in CLOSE_MODES.items() if v == mode))
            self._save_settings()
        if mode == "taskbar":
            self.iconify()
        elif mode == "tray":
            self._to_tray()
        else:
            self._quit()

    def _ask_close(self):
        """Fragt einmal, was das X tun soll. Die Antwort wird gespeichert (änderbar unter Einstellungen)."""
        dlg = tk.Toplevel(self)
        dlg.title(APP)
        dlg.transient(self)
        dlg.resizable(False, False)
        box = {"v": None}
        fr = ttk.Frame(dlg, padding=16)
        fr.pack(fill="both", expand=True)
        ttk.Label(fr, text="Was soll beim Schließen passieren?", font="DSBig").pack(anchor="w")
        ttk.Label(fr, text="Deine Wahl wird gespeichert und gilt ab jetzt immer.\nÄndern kannst du sie jederzeit "
                           "unter „Einstellungen …“, Zeile „Beim Schließen (X)“.", style="Hint.TLabel",
                  justify="left").pack(anchor="w", pady=(4, 12))

        def pick(v):
            box["v"] = v
            dlg.destroy()
        for txt, v in (("In die Taskleiste verkleinern", "taskbar"),
                       ("In den Infobereich verkleinern (neben der Uhr)", "tray"),
                       ("DubSync beenden", "quit")):
            if v == "tray" and not TRAY.available():
                continue
            ttk.Button(fr, text=txt, command=lambda v=v: pick(v)).pack(fill="x", pady=2)
        ttk.Button(fr, text="Abbrechen", command=dlg.destroy).pack(anchor="e", pady=(10, 0))
        dlg.protocol("WM_DELETE_WINDOW", dlg.destroy)
        dlg.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - dlg.winfo_reqwidth()) // 2
        y = self.winfo_rooty() + (self.winfo_height() - dlg.winfo_reqheight()) // 3
        dlg.geometry(f"+{max(0, x)}+{max(0, y)}")
        dlg.grab_set()
        dlg.focus_set()
        self.wait_window(dlg)
        return box["v"]

    def _to_tray(self):
        if not self.tray.show():
            self.iconify()            # kein Infobereich möglich -> Taskleiste
            return
        self.withdraw()
        self.after(2000, self._tray_check)
        if not self._tray_hint:
            self._tray_hint = True
            self.tray.notify(APP, "DubSync läuft im Infobereich weiter. Doppelklick auf das Symbol öffnet es wieder.")

    def _tray_check(self):
        """Sicherung: Ist kein Symbol im Infobereich erschienen, das Fenster nicht unerreichbar lassen."""
        if self.state() == "withdrawn" and not self.tray.ok():
            self.tray.hide()
            self.deiconify()
            self.iconify()
            self.msgs.put(("log", "Hinweis: Das Symbol im Infobereich konnte nicht angezeigt werden – "
                                  "DubSync wurde stattdessen in die Taskleiste verkleinert."))

    def _restore(self):
        self.tray.hide()
        self.deiconify()
        self.lift()
        try:
            self.focus_force()
        except tk.TclError:
            pass

    def _hidden(self):
        try:
            return self.state() in ("withdrawn", "iconic")
        except tk.TclError:
            return False

    def _need_user(self):
        """Ein Dialog wartet (z. B. Kontrollfenster): Fenster zurückholen und Bescheid geben."""
        if not self._hidden():
            return
        in_tray = self.tray.visible
        if in_tray:
            self.tray.notify(APP, "DubSync braucht eine Entscheidung von dir.")
        self._restore()
        B.flash_taskbar(self)

    def _notify_done(self):
        """Alle Aufträge durch: Windows-Meldung (Infobereich) bzw. Taskleiste blinken lassen."""
        sts = [j["status"] for j in self.jobs if j.get("status") not in (None, "wartet")]
        if not sts:
            return
        if len(sts) == 1:
            j = next(j for j in self.jobs if j.get("status") not in (None, "wartet"))
            jb = j["job"]
            from .pipeline import out_stem
            msg = f"{out_stem(jb)}: {sts[0]}"
        else:
            n_ok = sum(1 for x in sts if x.startswith("fertig"))
            msg = f"{n_ok} von {len(sts)} Aufträgen fertig."
            cols = [x.split("–")[1].split("(")[0].strip() for x in sts if x.startswith("fertig") and "–" in x]
            if cols:
                msg += " Ampel: " + ", ".join(f"{cols.count(c)}× {c}" for c in dict.fromkeys(cols))
        title = f"{APP} – fertig"
        if self.tray.visible:
            self.tray.notify(title, msg)
        else:
            try:
                focused = self.focus_displayof() is not None
            except tk.TclError:
                focused = False
            if self._hidden() or not focused:
                B.flash_taskbar(self)
                if self._hidden() and TRAY.available() and self.tray.show():   # kurz ein Symbol für die Meldung
                    self.tray.notify(title, msg)
                    self.after(12000, lambda: (self.state() != "withdrawn") and self.tray.hide())

    def _about(self):
        dlg = tk.Toplevel(self)
        dlg.title(f"Über {APP_FULL}")
        dlg.transient(self)
        dlg.resizable(False, False)
        fr = ttk.Frame(dlg, padding=18)
        fr.pack(fill="both", expand=True)
        try:
            self._about_img = tk.PhotoImage(master=dlg, file=B.res("icon_256.png")).subsample(2, 2)
            ttk.Label(fr, image=self._about_img).grid(row=0, column=0, rowspan=3, padx=(0, 18), sticky="n")
        except tk.TclError:
            pass
        ttk.Label(fr, text=APP_FULL, font="DSHuge").grid(row=0, column=1, sticky="w")
        ttk.Label(fr, text=f"Version {VERSION}", style="Hint.TLabel").grid(row=1, column=1, sticky="w")
        ttk.Label(fr, text="Passt Tonspuren automatisch an andere Schnittfassungen an.\n\n"
                           "Lizenz: GNU GPL v3 (siehe LICENSE)\n"
                           "Verwendete Fremdsoftware: siehe DRITTANBIETER.txt\n\n"
                           "„Name suchen“ nutzt TMDB, Wikipedia und TVmaze.\n"
                           "This product uses the TMDB API but is not endorsed or certified by TMDB.",
                  justify="left") \
            .grid(row=2, column=1, sticky="w", pady=(10, 0))
        bf = ttk.Frame(fr)
        bf.grid(row=3, column=0, columnspan=2, sticky="e", pady=(16, 0))
        ttk.Button(bf, text="Projektseite auf GitHub",
                   command=lambda: webbrowser.open("https://github.com/xXMoMoHXx/DubSync")).pack(side="left", padx=4)
        ttk.Button(bf, text="OK", command=dlg.destroy).pack(side="left")
        dlg.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - dlg.winfo_reqwidth()) // 2
        y = self.winfo_rooty() + (self.winfo_height() - dlg.winfo_reqheight()) // 3
        dlg.geometry(f"+{max(0, x)}+{max(0, y)}")
        dlg.grab_set()

    def _quit(self):
        if self.state() == "withdrawn":
            self._restore()
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno(APP, "Es läuft noch ein Auftrag. Trotzdem beenden?", parent=self):
                return
            ff.CANCEL.set()
        self._save_settings()
        self.tray.hide()
        self.destroy()

def main():
    from .launcher import main as start
    start()


if __name__ == "__main__":
    main()
