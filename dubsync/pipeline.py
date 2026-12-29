"""Gesamtablauf eines Auftrags: Analyse -> Feinabgleich -> Zusammenbau -> Ausgabe."""
import os
import re
import shutil
import subprocess
import threading
import time
import wave
from dataclasses import dataclass, asdict
from fractions import Fraction

import numpy as np

from . import analysis as A
from . import tempocurve as TC
from . import warp as WP
from . import ff, output as O, report, speech as SP, translate as TR, video as VID, checks as CK
from . import filecheck as FC
from . import learn as LR
from .loudness import integrated_loudness


@dataclass
class Job:
    en_path: str
    en_track: int
    de_path: str
    de_track: int
    out_dir: str
    fmt: str = O.SAME_AS_GERMAN
    bitrate: str = ""            # "" = automatisch
    channels: str = "best"       # best (beste der beiden) | auto (wie anzupassende) | stereo | 5.1 | 7.1 | mono
    sample_rate: int = 0         # 0 = automatisch (48 kHz bzw. wie Quelle)
    loudness: bool = True
    extra_gain_db: float = 0.0
    tempo_auto: bool = True
    allow_reorder: bool = True   # umgestellte Szenen erkennen (Suche im ganzen Film)
    video_match: bool = True     # Bildabgleich zusätzlich nutzen (wenn beide Dateien ein Video haben)
    tv_recording: bool = True    # anzupassende Fassung ist eine TV-Aufnahme (Empfangsfehler möglich)
    sensitivity: str = "normal"  # normal | tolerant (alte Filme, schwankende Geschwindigkeit, andere Abmischung)
    video_hw: bool = True        # Grafikkarte beim Dekodieren der Videos nutzen
    detect_errors: bool = True   # Empfangsfehler in der anzupassenden Spur suchen
    err_mode: str = "keep"       # keep (übernehmen) | bridge (Referenz einsetzen) | smooth (glätten)
    ts_gapfill: bool = True      # MPEG-TS: Lücken laut Zeitstempel auffüllen
    keep_pitch: bool = False
    mux_mkv: bool = True
    audio_copy: bool = False      # bei MKV zusätzlich die Tonspur als eigene Datei in den Zielordner („Beides“)
    parts_mode: str = "none"      # Teile ausgeben: none | list (EDL+OTIO) | exact | fast (dazu Einzeldateien)
    fanedit: bool = False        # zusätzlich Schnittliste in der Schnittfolge der anzupassenden Fassung
    upmix: bool = True           # Stücke mit weniger Kanälen auf 5.1/7.1 hochrechnen (Pseudo)
    max_precision: bool = False  # Maximale Genauigkeit: dichter messen, mehrere Verfahren, nachmessen (langsam)
    video_path: str = ""         # "" = englische Quelle
    keep_orig: bool = True
    default_audio: int = 0       # 0 = neue Spur, n = n-te Original-Tonspur
    out_name: str = ""           # "" = <englischer Name>.DE-angepasst
    track_title: str = ""         # "" = "<Sprache> (angepasst)"
    mkv_title: str = ""           # Titel in der MKV ("" = unverändert)
    mkv_ids: tuple = ()           # ((Schlüssel, Wert), …) z. B. (("IMDB", "tt0383126"), ("TMDB", "tv/1428"))
    ref_lang: str = "en"          # Sprache der Referenz-Fassung (bestimmt Länge und Bild)
    adj_lang: str = "de"          # Sprache der anzupassenden Fassung
    subs_mode: str = "none"      # none | track | file | auto
    subs_track: int = 0
    subs_file: str = ""
    subs_langs: tuple = ()        # Sprachen für automatisch erstellte Untertitel ("" = Zielsprache)
    deepl_key: str = ""
    speech_cuts: bool = True     # Übergänge in Sprechpausen legen
    speech_ext_s: float = 3.0    # max. Verlängerung der englischen Stellen je Seite
    whisper_model: str = "small"
    whisper_device: str = "auto"  # auto | cuda | cpu | vulkan
    extra_tracks: tuple = ()      # weitere Spuren der anzupassenden Datei (rel. Index), gleiche Schnittliste
    adj_subs_mode: str = "none"   # Untertitel der anzupassenden Fassung mit anpassen: none | track | file
    adj_subs_track: int = 0
    adj_subs_file: str = ""
    review: bool = True           # vor dem Schreiben prüfen (nur mit Fenster)
    project_file: str = ""        # gespeicherte Analyse laden statt neu zu analysieren
    save_project: bool = True     # Analyse als <Name>.dubsync.json speichern
    debug: bool = False           # Debug-Protokoll zusätzlich als Datei speichern
    chapters: bool = True
    previews: bool = True
    xfade_ms: float = 20.0
    maxshift_min: float = 15.0
    # Fan-Cut: Hauptfassung (= anzupassende Datei) komplett + fehlende Szenen aus der Ergänzung (= Referenz)
    fancut: bool = False
    fc_smart: bool = True         # Smart-Cut (Hauptfassung kopieren) – sonst komplett neu kodieren
    fc_encoder: str = "x264"      # bei „komplett neu“: x264 | x265 | nvenc_h264 | nvenc_hevc
    fc_crf: float = 18.0
    fc_preset: str = "slow"
    fc_res: str = "keep"          # keep | 2160 | 1080 | 720 | 576 | 480 (nur „komplett neu“)
    fc_full_deint: bool = False   # „komplett neu“: Halbbilder der Hauptfassung entfernen
    fc_deint: str = "auto"        # Ergänzung: auto | bwdif | ivtc | off
    fc_fpsconv: str = "drop"      # drop | interp
    fc_frame: str = "auto"        # Ausschnitt: auto | manual
    fc_crop: str = ""             # Zuschnitt von Hand: "links,oben,rechts,unten" (Bildpunkte der Ergänzung)
    fc_frame_review: bool = True  # Ausschnitt vor dem Schreiben im Fenster prüfen
    fc_color: bool = True         # Farbe automatisch angleichen
    fc_bars: bool = True          # Balken der Hauptfassung auch über eingesetzte Szenen
    fc_external: bool = False     # Szenen extern bearbeiten
    fc_min_s: float = 3.0         # kürzere Einsätze nicht automatisch einsetzen (0 = alle)

    def label(self):
        name = out_stem(self)
        if self.fancut:
            return f"Fan-Cut: {os.path.basename(self.de_path)}  +  {os.path.basename(self.en_path)}   →  {name}"
        return f"{os.path.basename(self.en_path)}  ⇐  {os.path.basename(self.de_path)}   →  {name}"


def default_name(en_path, adj_lang="de", de_path=""):
    """Titel aus der anzupassenden (z. B. deutschen) Datei, Kennzeichen aus der Referenz – siehe
    namesearch.default_base. Ohne brauchbaren Namen der anzupassenden Datei: Name der Referenz."""
    try:
        from .namesearch import default_base
        base = default_base(en_path, de_path) or os.path.splitext(os.path.basename(en_path))[0]
    except Exception:
        base = os.path.splitext(os.path.basename(en_path))[0]
    return base + f".{adj_lang.upper()}-angepasst"


TS_FIX = "aresample=async=1:min_hard_comp=0.005"   # Lücken laut Zeitstempel mit Stille füllen


def en_pre(job):
    return [TS_FIX] if getattr(job, "_en_ts", False) else []


def upmix_filter(src_ch, C):
    """Stereo/Mono-Stellen der Referenz auf 5.1/7.1 verteilen: Sprache (Mitte) in den Center, Raumanteil
    (Differenz L−R, ohne Sprache) nach hinten, kein LFE. Ohne Filter würde ffmpeg Stereo nur auf vorne
    links/rechts legen – Center und hinten blieben an diesen Stellen stumm."""
    if C < 6 or src_ch > 2:
        return []
    if src_ch == 1:
        return ["pan=5.1|FC=c0" if C == 6 else "pan=7.1|FC=c0"]
    base = "FL=0.6*c0|FR=0.6*c1|FC=0.5*c0+0.5*c1|LFE=0*c0|BL=0.35*c0-0.35*c1|BR=0.35*c1-0.35*c0"
    if C == 6:
        return ["pan=5.1|" + base]
    return ["pan=7.1|" + base + "|SL=0.35*c0-0.35*c1|SR=0.35*c1-0.35*c0"]


UPMIX_LAT = 2048          # Verzögerung des surround-Filters (halbes FFT-Fenster, in Eingangs-Samples) – wird ausgeglichen
_FILTERS = None


def has_filter(name):
    global _FILTERS
    if _FILTERS is None:
        try:
            p = ff.run([ff.FFMPEG, "-hide_banner", "-filters"], check=False)
            _FILTERS = set(ln.split()[1] for ln in p.stdout.splitlines() if len(ln.split()) > 2)
        except Exception:       # noqa: BLE001
            _FILTERS = set()
    return name in _FILTERS


def pseudo_filter(src_ch, C):
    """Hochwertiges Hochrechnen für die fertige Spur: Stereo → 5.1/7.1 und 5.1 → 7.1 mit dem
    surround-Filter (trennt Sprache, Musik und Raum nach Frequenzen; holt bei Dolby-Surround-Stereo Center und
    Rückkanal heraus). Seine feste Verzögerung wird samplegenau ausgeglichen, die Länge bleibt gleich. Mono
    kommt in den Center. Ohne surround-Filter: einfache Verteilung (upmix_filter)."""
    if C <= src_ch or C < 6:
        return []
    if src_ch == 1:
        return upmix_filter(1, C)
    if src_ch in (2, 6) and has_filter("surround"):
        cin = "stereo" if src_ch == 2 else "5.1"
        return [f"aformat=channel_layouts={cin}", f"apad=pad_len={UPMIX_LAT}",
                f"surround=chl_in={cin}:chl_out={'5.1' if C == 6 else '7.1'}",
                f"atrim=start_sample={UPMIX_LAT}", "asetpts=PTS-STARTPTS"]
    if src_ch == 6:
        return ["pan=7.1|FL=c0|FR=c1|FC=c2|LFE=c3|BL=0.71*c4|BR=0.71*c5|SL=0.71*c4|SR=0.71*c5"]
    return upmix_filter(src_ch, C)


def pseudo_note(src_ch, C):
    """Kurzer Zusatz für den Spurtitel, z. B. „Pseudo-5.1 aus Stereo“ (leer, wenn nichts hochgerechnet wird)."""
    if C <= src_ch or C < 6:
        return ""
    name = {1: "Mono", 2: "Stereo"}.get(src_ch, O.LAYOUTS.get(src_ch, f"{src_ch} Kanälen"))
    return f"Pseudo-{O.LAYOUTS[C]} aus {name}"


def with_note(title, note):
    if not note:
        return title
    if title.endswith(")"):
        return title[:-1] + ", " + note + ")"
    return f"{title} ({note})"


def pick_channels(job, da, ea, spec, warns=None):
    """Kanalzahl der fertigen Spur. „best“: die bessere der beiden Fassungen (höchstens 7.1 bzw. was das Format
    kann) – Stücke mit weniger Kanälen werden hochgerechnet."""
    ch = getattr(job, "channels", "best") or "best"
    if ch == "best":
        C = max(O.resolve_channels("auto", da), O.resolve_channels("auto", ea))
        if C > spec["maxch"]:
            if warns is not None:
                warns.append(f"Das Ausgabeformat kann höchstens {spec['maxch']} Kanäle – die fertige Spur wird "
                             f"{O.LAYOUTS[spec['maxch']]} (für mehr Kanäle z. B. FLAC wählen).")
            C = spec["maxch"]
        return C
    C = O.resolve_channels(ch, da)
    if C > spec["maxch"]:
        if warns is not None:
            warns.append(f"Das Ausgabeformat kann höchstens {spec['maxch']} Kanäle – es wird auf "
                         f"{O.LAYOUTS[spec['maxch']]} heruntergemischt.")
        C = spec["maxch"]
    return C


def en_out(job, ea, C, final=False):
    """Filter für die Referenz, wenn sie in die fertige Spur kommt. final=True: beim Schreiben der fertigen Spur
    (hochwertiges Hochrechnen), sonst (Messungen) die einfache Verteilung wie bisher."""
    if not getattr(job, "upmix", True):
        return en_pre(job)
    return en_pre(job) + (pseudo_filter(ea["channels"], C) if final else upmix_filter(ea["channels"], C))


def de_pre(job, r, da):
    kp = getattr(job, "_keep_pitch", None)          # gemessen (freies Tempo) – sonst Einstellung
    return ([TS_FIX] if getattr(job, "_de_ts", False) else []) + A.tempo_filters(
        r, da["sample_rate"], job.keep_pitch if kp is None else kp)


def de_input(job, res, dx, C=None):
    """(Datei, Spur, Filter) zum Lesen einer Spur der anzupassenden Datei – bei schwankendem Tempo die
    entzerrte Fassung aus dem Zwischenordner. C: Kanalzahl der fertigen Spur (nur beim Schreiben) – hat die
    Spur weniger Kanäle, wird sie hochgerechnet."""
    up = pseudo_filter(int(dx["channels"]), C) if C and getattr(job, "upmix", True) else []
    wf = getattr(job, "_warp_files", {}) or {}
    if res.get("warp") is not None and dx["rel"] in wf:
        return wf[dx["rel"]], 0, up
    return job.de_path, dx["rel"], de_pre(job, res["ratio"], dx) + up


def same_lang(job):
    """Zwei Fassungen derselben Sprache (z. B. Kinofassung mit alter Synchro + Director's Cut mit neuer)."""
    return job.ref_lang == job.adj_lang


def RN(job):
    if getattr(job, "fancut", False):
        return "Ergänzung"
    return TR.lang_name(job.ref_lang) + (" (Referenz)" if same_lang(job) else "")


def AN(job):
    if getattr(job, "fancut", False):
        return "Hauptfassung"
    return TR.lang_name(job.adj_lang) + (" (anzupassen)" if same_lang(job) else "")


def out_stem(job):
    """Dateiname ohne Endung (Fan-Cut: <Hauptfassung>.FanCut)."""
    if safe_name(job.out_name):
        return safe_name(job.out_name)
    if getattr(job, "fancut", False):
        return os.path.splitext(os.path.basename(job.de_path))[0] + ".FanCut"
    return default_name(job.en_path, job.adj_lang, job.de_path)


def track_title(job):
    return job.track_title.strip() or f"{TR.lang_name(job.adj_lang)} (angepasst)"


def safe_name(name):
    """Dateiname ohne Endung und ohne unter Windows verbotene Zeichen."""
    name = (name or "").strip()
    for ext in (".mkv", ".flac", ".ac3", ".eac3", ".dts", ".m4a", ".opus", ".mp3", ".wav"):
        if name.lower().endswith(ext):
            name = name[: -len(ext)]
    name = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in name)
    return name.strip(" .")


STEP_NAMES = {
    "probe": "Dateien prüfen",
    "en": "Englische Spur einlesen",
    "de": "Deutsche Spur einlesen (Tempo prüfen)",
    "vid": "Bild-Fingerabdrücke erstellen",
    "offs": "Fehlende Szenen suchen",
    "fine": "Feinabgleich auf die Millisekunde",
    "errs": "Versatzsprünge und Empfangsfehler prüfen",
    "check": "Prüfrunde (Ton und Bild gegenprüfen)",
    "verify": "Fertige Datei kontrollieren",
    "speech": "Sprechpausen an den Übergängen erkennen",
    "subs": "Untertitel erstellen",
    "build": "Neue Tonspur zusammensetzen und kodieren",
    "mux": "MKV erstellen",
    "parts": "Teile und Schnittlisten ausgeben",
    "review": "Kontrolle vor dem Schreiben",
    "tempo": "Tempo-Schwankungen prüfen",
    "warp": "Tempo-Schwankung ausgleichen",
    "prec": "Jedes Stück nachmessen (maximale Genauigkeit)",
    "fcprep": "Fan-Cut: Bild prüfen, Ausschnitt und Farbe",
    "fcdup": "Fan-Cut: eingesetzte Szenen übers Bild nachprüfen",
    "fcext": "Fan-Cut: externe Bearbeitung",
    "fcvideo": "Fan-Cut: Bild zusammensetzen und prüfen",
    "fcaudio": "Fan-Cut: Tonspuren zusammensetzen",
    "fcmux": "Fan-Cut: Untertitel, Kapitel, MKV",
}
STEP_WEIGHTS = {"check": 6, "verify": 6, "vid": 14, "review": 3, "probe": 1, "en": 8, "de": 10, "offs": 10, "fine": 8, "errs": 5, "speech": 8, "subs": 12,
                "build": 38, "mux": 5, "parts": 4, "tempo": 6, "warp": 12, "prec": 3,
                "fcprep": 4, "fcdup": 5, "fcext": 2, "fcvideo": 30, "fcaudio": 14, "fcmux": 3}


class Tracker:
    """Fortschritt: aktueller Schritt + gesamt, jeweils mit Restzeit."""

    def __init__(self, cb, keys, names=None):
        self.cb, self.keys = cb, list(keys)
        self.names = dict(STEP_NAMES, **(names or {}))
        self.total_w = sum(STEP_WEIGHTS[k] for k in self.keys)
        self.t0 = time.time()
        self.key = None
        self.ts = self.t0
        self.detail = ""
        self.last = 0.0

    def begin(self, key, detail=""):
        if key not in self.keys:       # unterwegs dazugekommener Schritt: hinter den aktuellen einreihen
            pos = self.keys.index(self.key) + 1 if self.key in self.keys else len(self.keys)
            self.keys.insert(pos, key)
            self.total_w += STEP_WEIGHTS[key]
        now = time.time()
        if self.key:
            ff.dbg(f"[Schritt] „{self.names[self.key]}“ fertig nach {now - self.ts:.1f} s")
        ff.dbg(f"[Schritt] ▶ {self.names[key]}" + (f" – {detail}" if detail else ""))
        self.key, self.ts, self.detail = key, now, detail
        self.update(0.0, detail)

    def update(self, f, detail=None):
        if detail:
            self.detail = detail
        f = max(0.0, min(1.0, f))
        i = self.keys.index(self.key)
        done = sum(STEP_WEIGHTS[k] for k in self.keys[:i])
        overall = (done + STEP_WEIGHTS[self.key] * f) / self.total_w
        overall = max(overall, self.last) if i >= 0 else overall
        self.last = overall
        now = time.time()
        es, et = now - self.ts, now - self.t0
        eta_s = es * (1 - f) / f if f > 0.03 and es > 2 else None
        eta_t = et * (1 - overall) / overall if overall > 0.03 and et > 5 else None
        self.cb(dict(overall=overall, step_no=i + 1, n_steps=len(self.keys), step=self.names[self.key],
                     step_frac=f, detail=self.detail, eta_step=eta_s, eta_total=eta_t))

    def part(self, a, b, detail=None):
        """Funktion f -> update(a + (b-a) f) für Unterschritte."""
        return lambda f, *x: self.update(a + (b - a) * max(0.0, min(1.0, f)), detail)


# ---------------------------------------------------------------------------
# Analyse
# ---------------------------------------------------------------------------
def _fps_ratio(en_info, de_info):
    """Verhältnis der Bildraten (anzupassend / Referenz) als Hinweis für die Tempo-Erkennung, sonst None."""
    try:
        fe = Fraction(en_info["video"][0]["fps"])
        fg = Fraction(de_info["video"][0]["fps"])
        ntsc = {Fraction(30000, 1001): Fraction(24000, 1001), Fraction(60000, 1001): Fraction(24000, 1001)}
        fe, fg = ntsc.get(fe, fe), ntsc.get(fg, fg)      # NTSC-Video ist meist umgerechneter Kinofilm (23,976)
        if fe > 0 and fg > 0 and fe != fg:
            return fg / fe
    except Exception:       # noqa: BLE001 – kein Video oder unbekannte Bildrate
        pass
    return None


def _analyze(job, ea, da, log, T, forced_ratio=None):
    T.begin("en", "Ton wird dekodiert und analysiert")
    tmp = getattr(job, "_tmp", None)
    xe = ff.read_all_mono(job.en_path, ea["rel"], A.AN_SR, pre_filters=en_pre(job), expected_dur=ea["duration"],
                          progress=T.part(0, 0.9), copy_to=os.path.join(tmp, "ton_referenz.mka") if tmp else None)
    E_dur = len(xe) / A.AN_SR
    envE = _envelope(xe)
    FE = A.features(xe)
    mx = bool(getattr(job, "max_precision", False))
    # Ton im Speicher behalten, wenn er für die Tempo-Kurve oder das Nachmessen gebraucht wird
    keep_x = (job.tempo_auto and forced_ratio is None) or mx
    if not keep_x:
        del xe
        xe = None
    FE16 = FE.astype(np.float16)
    CE, FEf = A.coarse_feat(FE), A.fine_feat(FE)
    del FE

    feats = {}

    def feats_of(xg):
        feats["envG"] = _envelope(xg)
        FG = A.features(xg)
        feats["FG16"] = FG.astype(np.float16)
        return A.coarse_feat(FG), A.fine_feat(FG), len(xg) / A.AN_SR

    def load_de(r, P2):
        flt = de_pre(job, r, da)
        xg = ff.read_all_mono(job.de_path, da["rel"], A.AN_SR, pre_filters=flt,
                              expected_dur=(da["duration"] or ea["duration"]) * float(r), progress=P2,
                              copy_to=os.path.join(tmp, "ton_anzupassen.mka") if tmp else None)
        out = feats_of(xg)
        feats["xg"] = xg if keep_x else None
        return out

    r = Fraction(forced_ratio) if forced_ratio else Fraction(1)
    tname = "manuell verfeinert" if forced_ratio else "keine"
    T.begin("de", "Ton wird dekodiert und analysiert")
    CG, FGf, G_dur = load_de(r, T.part(0, 0.5))
    maxshift = int(max(job.maxshift_min * 60, abs(E_dur - G_dur) + 120) * A.FPS)
    if forced_ratio is None and job.tempo_auto:
        T.update(0.5, "Tempo (PAL) wird geprüft")
        r, tname = A.detect_tempo(CE, CG, maxshift, log, hint=getattr(job, "_fps_hint", None),
                                  n_pos=120 if mx else 40)
        if r != 1:
            CG, FGf, G_dur = load_de(r, T.part(0.55, 1, "Spur wird mit Tempokorrektur neu gelesen"))
            maxshift = int(max(job.maxshift_min * 60, abs(E_dur - G_dur) + 120) * A.FPS)
    vE = vG = None
    CEu, CGu = CE, CG
    if getattr(job, "_vid_ok", False):
        try:
            if getattr(job, "_vfp", None) is None:
                T.begin("vid", "Beide Videos werden gelesen")
                import threading
                got, pr = {}, [0.0, 0.0]
                Pv = T.part(0, 1, "Beide Videos werden gelesen")

                def rd(i, path, info):
                    def pg(x):
                        pr[i] = x
                        Pv(min(pr))
                    try:
                        got[i] = VID.fingerprints(path, info, pg, job.video_hw,
                                                  fps=VID.native_fps(info) if mx else None)
                    except BaseException as e_:
                        got[i] = e_
                ths = [threading.Thread(target=rd, args=(0, job._vref_path, job._vref_info), daemon=True),
                       threading.Thread(target=rd, args=(1, job.de_path, job._de_info), daemon=True)]
                for th in ths:
                    th.start()
                for th in ths:
                    th.join()
                for i in (0, 1):
                    if isinstance(got[i], BaseException):
                        raise got[i]
                fpE, fpG = got[0], got[1]
                job._vfp = (fpE, fpG)
            fpE, fpG = job._vfp

            def build_video(r_, tmap_=None):
                vE_ = VID.VideoTrack(fpE, job._ea_off, 1)
                vG_ = VID.VideoTrack(fpG, job._da_off, r_, tmap_)
                CEu_ = np.vstack([CE, A.norm_rows(vE_.coarse(CE.shape[1], A.FPS, A.FRAME_T0))])
                CGu_ = np.vstack([CG, A.norm_rows(vG_.coarse(CG.shape[1], A.FPS, A.FRAME_T0))])
                return vE_, vG_, CEu_, CGu_
            vE, vG, CEu, CGu = build_video(r)
            log(f"Bildabgleich aktiv: {len(vE.cuts)} / {len(vG.cuts)} Kameraschnitte erkannt.")
        except ff.Cancelled:
            raise
        except Exception as e:
            log(f"Hinweis: Bildabgleich nicht möglich ({e}) – es wird nur der Ton verglichen.")
            vE = vG = None
            CEu, CGu = CE, CG
    T.begin("offs", "Versatzkurve wird berechnet")
    chunks = A.coarse_offsets(CEu, CGu, maxshift, T.part(0, 0.75), job.allow_reorder)
    if vE is not None:
        # Plausibel? Passen die Bilder an den gefundenen Stellen zusammen? Sonst nur Ton verwenden
        # (z. B. völlig anderer Bildausschnitt, anderes Video in der Datei).
        tt, dd = [], []
        for e, d, c in chunks:
            if d is not None and c > 0.5:
                t0 = e / A.FPS + 5.0
                tt.append(t0)
                dd.append(d / A.FPS)
        med = None
        if len(tt) >= 5:
            sv = vE.sim(vG, np.array(tt), np.array(tt) + np.array(dd))
            sv = sv[np.isfinite(sv)]
            med = float(np.median(sv)) if len(sv) >= 5 else None
        ff.dbg(f"[Bild] Übereinstimmung an den Ton-Treffern: {med}")
        if med is not None and med < 0.3:
            log("Hinweis: Die Bilder der beiden Dateien passen kaum zusammen (anderer Bildausschnitt?) – "
                "Bildabgleich wird nicht verwendet.")
            vE = vG = None
            CEu, CGu = CE, CG
            chunks = A.coarse_offsets(CE, CG, maxshift, T.part(0.5, 0.75), job.allow_reorder)
    # --- Schwankendes oder ungewöhnliches Tempo (Kabel-/VHS-Aufnahmen) -------------------------------
    warp, tc_info, tc_extra = None, None, {}
    if forced_ratio is None and job.tempo_auto and xe is not None and feats.get("xg") is not None:
        good0 = sum(1 for c in chunks if c[1] is not None and c[2] >= A.THR)
        valid0 = sum(1 for c in chunks if c[1] is not None or c[2] > 0) or 1
        force = bool(getattr(job, "_force_tempo", False))
        want, why = TC.gate(chunks, good0 / valid0, mx, force, fan=bool(job.fancut))
        if want:
            T.begin("tempo", "Tempo-Verlauf wird verfolgt")
            ff.dbg(f"[Tempo] Prüfung auf schwankendes Tempo ({why})")
            pts = TC.track(CEu, CGu, maxshift, mx, progress=T.part(0, 0.45, "Tempo-Verlauf wird verfolgt"))
            chs = TC.chains(pts, mx)
            P_ = TC.PARAMS[mx]
            pairs = [TC.smooth_chain(c, P_["sigma"], 0.0, E_dur) for c in chs]
            kind, b, worst = TC.classify(pairs, E_dur, 0.004 if force else 0.012 if mx else 0.04)
            ff.dbg(f"[Tempo] {len(pts)} Treffer, {len(chs)} Kette(n), Art „{kind}“, Verhältnis {b:.5f}, "
                   f"größte Abweichung von festem Tempo {worst * 1000:.0f} ms")
            if kind != "none":
                T.update(0.48, "Tonhöhe wird geprüft")
                modes, glob, ptxt = TC.detect_pitch(xe, feats["xg"], A.AN_SR, pairs, mx)
                default = "stretch" if job.keep_pitch else "resample"
                ff.dbg(f"[Tempo] Tonhöhe: {ptxt}; je Abschnitt {modes}, gesamt {glob}")
                md0 = {ci: (modes.get(ci) or glob or default) for ci in range(len(pairs))}
            if kind == "constant":
                ok_c, vtxt = TC.verify_constant(xe, feats["xg"], A.AN_SR, pairs, md0)
                ff.dbg(f"[Tempo] Gegenprobe festes Tempo: {vtxt} → {'bestätigt' if ok_c else 'verworfen'}")
                if not ok_c:
                    kind = "none"
            if kind == "none":
                log("Tempo geprüft: gleichmäßig – keine Schwankung." if mx else
                    "Tempo geprüft: keine Schwankung gefunden.")
            if kind == "constant":
                pm = glob or default
                job._keep_pitch = pm == "stretch"
                r = Fraction(float(r) / b).limit_denominator(100000)
                tname = f"frei gemessen ({float(r):.5f})"
                log(f"Ungewöhnliches, gleichbleibendes Tempo erkannt: Faktor {float(r):.5f} – {WP.MODE_NAMES[pm]}"
                    + ("" if glob else " (Tonhöhe nicht eindeutig messbar – nach Einstellung)") + ".")
                CG, FGf, G_dur = load_de(r, T.part(0.5, 0.95, "Spur wird mit dem gemessenen Tempo neu gelesen"))
                maxshift = int(max(job.maxshift_min * 60, abs(E_dur - G_dur) + 120) * A.FPS)
                CEu, CGu = CE, CG
                if vE is not None:
                    vE, vG, CEu, CGu = build_video(r)
                tc_info = dict(kind="constant", factor=float(r), pitch=pm, pitch_measured=bool(glob))
                T.begin("offs", "Versatzkurve wird neu berechnet")
                chunks = A.coarse_offsets(CEu, CGu, maxshift, T.part(0.0, 0.97), job.allow_reorder)
            elif kind == "variable":
                md = md0
                # erst grob nachmessen und gegenprüfen (schnell), dann – nur wenn bestätigt – ganz genau
                pairs, tmap, offs, rres, st, hist = TC.refine(
                    xe, feats["xg"], A.AN_SR, pairs, md, mx, log, iters=1,
                    progress=T.part(0.5, 0.6, "Tempo-Kurve wird nachgemessen"))
                T.update(0.6, "Gegenprobe: Tempo-Kurve gegen festes Tempo")
                ok_v, vtxt, _sh = TC.verify_variable(xe, feats["xg"], A.AN_SR, pairs, md)
                ff.dbg(f"[Tempo] Gegenprobe: {vtxt} → {'bestätigt' if ok_v else 'verworfen'}")
                if not ok_v:
                    kind = "none"
                    log("Tempo geprüft: keine echte Schwankung (Gegenprobe) – festes Tempo wird beibehalten.")
                else:
                    pairs, tmap, offs, rres, st, hist = TC.refine(
                        xe, feats["xg"], A.AN_SR, pairs, md, mx, log,
                        progress=T.part(0.7, 0.9, "Tempo-Kurve wird genau nachgemessen"))
            if kind == "variable":
                T.update(0.92, "Spur wird entzerrt")
                warp = tmap
                G0_dur = len(feats["xg"]) / A.AN_SR
                xgw = WP.warp_array(feats["xg"], A.AN_SR, tmap)
                CG, FGf, G_dur = feats_of(xgw)
                feats["xg"] = xgw if mx else None
                kk = TC.curve(pairs, r)
                ks = [k for _, k in kk] or [1.0]
                used = sorted(set(md.values()))
                kmin, kmax = float(np.percentile(ks, 2)), float(np.percentile(ks, 98))
                log(f"Tempo der anzupassenden Fassung schwankt (Faktor {kmin:.3f} bis {kmax:.3f}) – wird abschnittsweise "
                    f"ausgeglichen: " + " / ".join(WP.MODE_NAMES[m] for m in used)
                    + ("" if (glob or any(modes.values())) else " (Tonhöhe nicht eindeutig messbar – nach Einstellung)")
                    + ".")
                if st:
                    log(f"Tempo-Kurve nachgemessen: Abweichung im Median {st['med']:.2f} ms, 95 % unter "
                        f"{st['p95']:.2f} ms ({st['n']} Messstellen).")
                tc_info = dict(kind="variable", kmin=kmin, kmax=kmax, modes=used, stats=st,
                               pitch_measured=bool(glob or any(modes.values())), chains=len(pairs),
                               rounds=[h for h in hist if h])
                tc_extra = dict(tempo_curve=kk, tempo_conf=TC.confidence(pairs, offs, rres, pts, E_dur),
                                G0_dur=G0_dur)
                maxshift = int(max(job.maxshift_min * 60, abs(E_dur - G_dur) + 120) * A.FPS)
                CEu, CGu = CE, CG
                if vE is not None:
                    vE, vG, CEu, CGu = build_video(r, tmap)
                tname = "schwankend (Tempo-Kurve)"
                T.begin("offs", "Versatzkurve wird neu berechnet")
                chunks = A.coarse_offsets(CEu, CGu, maxshift, T.part(0.0, 0.97), job.allow_reorder)
    if job.tempo_auto and warp is None:
        drift, npairs = A.estimate_drift(chunks)
        ff.dbg(f"[Tempo] Drift aus Versatzkurve: {drift * 1e6:+.1f} ppm ({npairs} Paare)")
        if abs(drift) > 5e-5:
            r = Fraction(float(r) / (1 + drift)).limit_denominator(20000)
            tname = f"{tname}, nachjustiert"
            log(f"Tempo nachjustiert: Faktor {float(r):.6f} (Drift {drift * 1e6:+.0f} ppm)")
            CG, FGf, G_dur = load_de(r, T.part(0.75, 0.85, "Tempo nachjustiert – neu lesen"))
            CEu, CGu = CE, CG
            if vE is not None:
                vE, vG, CEu, CGu = build_video(r)
            chunks = A.coarse_offsets(CEu, CGu, maxshift, T.part(0.85, 0.97, "Versatzkurve wird neu berechnet"),
                                      job.allow_reorder)
    runs = A.build_runs(chunks, job.allow_reorder)
    if runs and vE is not None:
        runs = _unify_runs(runs, FEf, FGf, vE, vG, log)
        if len(runs) == 1:
            log("Bild: keine Schnittunterschiede gefunden – die Spur wird nur im Tempo angepasst und verschoben; "
                "kleine Ton-Aussetzer der Datei werden ohne Referenz-Ton überbrückt.")
    if not runs:
        raise RuntimeError("Keine Übereinstimmung zwischen den Spuren gefunden. Sind es wirklich "
                           "zwei Fassungen desselben Films?")
    T.update(0.98, "Schnittstellen werden bestimmt")
    good = sum(1 for c in chunks if c[1] is not None and c[2] >= A.THR)
    log(f"{good} von {len(chunks)} Abschnitten zugeordnet, {len(runs)} zusammenhängende Bereiche.")

    def _vsim(x0, x1, d):
        tE = np.arange(x0, x1) / A.FPS + A.FRAME_T0
        return vE.sim(vG, tE, tE + d / A.FPS)
    vsim = _vsim if vE is not None else None
    plan = []
    for R in runs:
        plan.append(dict(start=None, end=None, d=R.d / A.FPS, chunks=R.chunks, cut_in=None,
                         cut_out=None, pure_in=False, kind_in=None, reorder=getattr(R, "reorder", False)))
        if getattr(R, "unified", False):     # Versatz aus Bild+Ton-Abgleich: Feinmessung breiter suchen lassen,
            plan[-1]["m"], plan[-1]["tol"] = 0.26, 0.24     # damit Sprünge bis 0,2 s im Bereich gefunden werden
    plan[0]["start"] = max(0.0, -plan[0]["d"])
    plan[-1]["end"] = min(E_dur, G_dur - plan[-1]["d"])
    # Filmanfang und -ende: wo passt die anzupassende Spur wirklich? (Studio-Logo, Abspann)
    # Nichts automatisch ändern – die Prüfrunde macht daraus einen Prüfpunkt.
    edge = {}
    h = A.edge_trim(FEf, FGf, runs[0], True, vsim=vsim) / A.FPS + A.FRAME_T0 - 0.5 / A.FPS
    if h > plan[0]["start"] + 0.5:
        ff.dbg(f"[Rand] Anfang: anzupassende Spur passt erst ab {h:.2f} s")
        edge["head"] = float(h)
    e = A.edge_trim(FEf, FGf, runs[-1], False, vsim=vsim) / A.FPS + A.FRAME_T0 - 0.5 / A.FPS
    if e < plan[-1]["end"] - 0.5:
        ff.dbg(f"[Rand] Ende: anzupassende Spur passt nur bis {e:.2f} s")
        edge["tail"] = float(e)
    for k in range(len(runs) - 1):
        RA, RB = runs[k], runs[k + 1]
        L0 = max(0, RA.d - RB.d)
        gap = RB.e0 - RA.e1
        # Sprung zurück, der nicht durch eine Lücke in der Referenz erklärbar ist = umgestellte Szene
        jump = L0 > gap + 2 * A.CHUNK
        if jump:
            L0 = 0
        c1, c2, conf = A.find_cut(FEf, FGf, RA, RB, L0=L0, vsim=vsim)
        pure = abs((c2 - c1) - L0) <= 50   # reine Einfügung bzw. reine Entfernung / Sprung
        kind = "jump" if jump else ("insert" if L0 > 0 else "remove") if pure else "replace"
        ff.dbg(f"[Schnitt] Bereich {k}→{k + 1}: Art {kind}, Versatz {RA.d / A.FPS:+.2f} → {RB.d / A.FPS:+.2f} s")
        plan[k + 1]["kind_in"] = kind
        if pure:
            c2 = c1 + L0
        plan[k]["end"] = c1 / A.FPS + A.FRAME_T0 - 0.5 / A.FPS
        plan[k + 1]["start"] = c2 / A.FPS + A.FRAME_T0 - 0.5 / A.FPS
        plan[k]["cut_out"] = plan[k + 1]["cut_in"] = conf
        plan[k + 1]["pure_in"] = pure
    for p in plan:
        p["start"] = max(p["start"], -p["d"], 0.0)
        p["end"] = min(p["end"], G_dur - p["d"], E_dur)
        p["ncc"] = float(np.mean([c[2] for c in p["chunks"]]))
    plan = [p for p in plan if p["end"] - p["start"] > 0.05]
    st_thr = None
    if warp is not None:        # Restunsicherheit der Tempo-Kurve ist kein Empfangsfehler
        p95 = ((tc_info or {}).get("stats") or {}).get("p95") or 1.0
        st_thr = float(min(4e-3, max(1.5e-3, 3.0 * p95 / 1000)))
        ff.dbg(f"[Tempo] Versatzsprünge erst ab {st_thr * 1000:.1f} ms (Restunsicherheit der Tempo-Kurve)")
    for i, p in enumerate(plan):
        p["pid"] = i            # feste Kennung (bleibt beim Aufteilen erhalten)
        p["bid_out"] = i        # Kennung der Grenze nach diesem Bereich
        if st_thr:
            p["step_thr"] = st_thr
    valid = sum(1 for c in chunks if c[1] is not None or c[2] > 0) or 1
    out = dict(plan=plan, ratio=r, tempo_name=tname, E_dur=E_dur, G_dur=G_dur, chunks=chunks,
               match_frac=good / valid, vE=vE, vG=vG, envE=envE, envG=feats.get("envG"), edge=edge,
               FE16=FE16, FG16=feats.get("FG16"), warp=warp, tempo=tc_info, **tc_extra)
    if mx and xe is not None and feats.get("xg") is not None:
        out["x8e"], out["x8g"] = xe, feats["xg"]          # für das Nachmessen (maximale Genauigkeit)
    return out


UNIFY_MAX = 0.6     # s: nur so kleine Versatzunterschiede zwischen Nachbarbereichen werden geprüft
UNIFY_CAND = 30     # Suchrand in Frames (±0,3 s) für den Ton-/Bild-Versatz eines Bereichs


def _run_curves(R, FEf, FGf, vE, vG, cand):
    """Ton- und Bild-Übereinstimmung eines Bereichs für jeden Kandidaten-Versatz (Frames)."""
    x0, x1 = R.e0, min(R.e1, FEf.shape[1])
    W = 200
    nwin = int(max(1, min(40, (x1 - x0) // 250)))
    starts = np.linspace(x0, max(x0, x1 - W), nwin).astype(int)
    aud = np.array([float(np.mean([A._sim(FEf, FGf, st, st + W, int(d)).mean() for st in starts]))
                    for d in cand])
    vid = None
    if vE is not None:
        tE = np.concatenate([np.arange(st, st + W, 4) for st in starts]) / A.FPS + A.FRAME_T0
        vid = []
        for d in cand:
            v = vE.sim(vG, tE, tE + d / A.FPS)
            v = v[np.isfinite(v)]
            vid.append(float(v.mean()) if len(v) > 10 else np.nan)
        vid = np.array(vid)
        if not np.isfinite(vid).any():
            vid = None
    return aud, vid


def _unify_runs(runs, FEf, FGf, vE, vG, log):
    """Schein-Sprünge entfernen: Ton und Bild können um einen festen Betrag gegeneinander versetzt sein
    (z. B. AVI-Aufnahmen: Ton liegt in der Datei 0,1 s hinter dem Bild). Die gemeinsame Grobsuche nimmt dann
    abschnittsweise mal den Bild-, mal den Ton-Wert – daraus würden lauter kleine „Schnitte“.

    - Für jeden Bereich wird der Versatz getrennt per Ton und per Bild bestimmt.
    - Der Ton-Bild-Versatz der anzupassenden Datei = Median (Ton − Bild) über die eindeutigen Bereiche.
    - Wo der Ton nicht eindeutig ist (z. B. nur Sprecher, andere Stimmen), gilt Bild + Ton-Bild-Versatz.
    - Ein Schnitt bleibt nur, wenn auch das Bild ihn zeigt. Sonst werden die Bereiche zusammengelegt;
      ein kleiner Ton-Sprung bis 0,2 s (Aussetzer in der Datei) wird in der Feinstufe als Versatzsprung
      gefunden und wie jeder andere behandelt.
    Rückgabe: die zusammengelegten Bereiche."""
    if len(runs) < 2 or vE is None:
        return runs
    info = []
    for R in runs:
        cand = np.arange(R.d - UNIFY_CAND, R.d + UNIFY_CAND + 1, 1)
        aud, vid = _run_curves(R, FEf, FGf, vE, vG, cand)
        ia = int(np.argmax(aud))
        a_clear = aud[ia] >= 0.12 and aud[ia] - float(np.median(aud)) >= 0.05
        iv = int(np.nanargmax(vid)) if vid is not None else None
        info.append(dict(cand=cand, aud=aud, vid=vid, d_aud=int(cand[ia]), a_clear=a_clear,
                         d_vid=int(cand[iv]) if iv is not None else None,
                         v_peak=float(vid[iv]) if iv is not None else None))
    diffs = [x["d_aud"] - x["d_vid"] for x in info if x["a_clear"] and x["d_vid"] is not None]
    av = int(np.median(diffs)) if len(diffs) >= 2 else (diffs[0] if diffs else 0)

    def vid_at(x, d):
        if x["vid"] is None:
            return None
        j = int(np.clip(d - x["cand"][0], 0, len(x["cand"]) - 1))
        return float(x["vid"][j])

    def same_picture(i, j):
        """Zeigt das Bild KEINEN Schnitt zwischen Bereich i und j? Jede Seite muss den Bild-Versatz der
        anderen fast genauso gut finden wie den eigenen."""
        a, b = info[i], info[j]
        if a["d_vid"] is None or b["d_vid"] is None:
            return False
        va, vb = vid_at(a, b["d_vid"]), vid_at(b, a["d_vid"])
        return (va is not None and vb is not None and a["v_peak"] - va <= 0.012 and b["v_peak"] - vb <= 0.012
                and abs(a["d_vid"] - b["d_vid"]) <= 6)

    for R, x in zip(runs, info):
        tgt = x["d_aud"] if x["a_clear"] else (x["d_vid"] + av if x["d_vid"] is not None else R.d)
        x["tgt"] = int(tgt)
        ff.dbg(f"[Abgleich] EN {R.e0 / A.FPS:7.1f}–{R.e1 / A.FPS:7.1f} s: grob {R.d / A.FPS:+.3f} s, "
               f"Ton {x['d_aud'] / A.FPS:+.3f} s ({'eindeutig' if x['a_clear'] else 'unklar'}, "
               f"Gipfel {float(np.max(x['aud'])):.2f}), Bild "
               f"{(x['d_vid'] / A.FPS) if x['d_vid'] is not None else float('nan'):+.3f} s "
               f"→ {tgt / A.FPS:+.3f} s")
    out = []
    n_phantom = 0
    for i, R in enumerate(runs):
        x = info[i]
        if out:
            P, px = out[-1]
            cont = (not getattr(R, "reorder", False) and not getattr(P, "reorder", False)
                    and abs(x["tgt"] - px["tgt"]) <= UNIFY_MAX * A.FPS and abs(R.d - P.d) <= UNIFY_MAX * A.FPS
                    and same_picture(px["idx"], i))
            if cont and abs(x["tgt"] - px["tgt"]) <= SOFT_MAX * A.FPS:
                # gleicher Versatz oder kleiner Ton-Sprung (bis 0,2 s) ohne Bild-Schnitt: ein Bereich. Den Sprung
                # findet die Feinstufe als Versatzsprung; er wird dann wie jeder andere behandelt (keine TV-Aufnahme:
                # mit der deutschen Spur überbrückt; TV-Aufnahme: nach der gewählten Fehler-Behandlung).
                P.chunks.extend(R.chunks)
                P.unified = True
                n_phantom += 1
                continue
        if R._d is None and x["tgt"] != R.d:
            R.unified = True
        R._d = x["tgt"]
        out.append((R, dict(x, idx=i)))
    runs2 = [R for R, _ in out]
    if n_phantom or av:
        log(f"Bild und Ton abgeglichen: Ton der anzupassenden Datei liegt {av * 1000 / A.FPS:+.0f} ms gegen "
            f"das eigene Bild" + (f"; {n_phantom} Schein-Sprung/-Sprünge ohne Bild-Schnitt entfernt"
                                  if n_phantom else "") + ".")
    return runs2


def _inserts_from_plan(plan, E_dur):
    """Englische Lücken: (key, start, end, run_before, run_after)."""
    ins = []
    t = 0.0
    for k, p in enumerate(plan):
        if p["start"] > t + 1e-4:
            ins.append(("pre" if k == 0 else k - 1, t, p["start"], k - 1 if k else None, k))
        t = max(t, p["end"])
    if t < E_dur - 1e-4:
        ins.append(("post", t, E_dur, len(plan) - 1, None))
    return ins


# ---------------------------------------------------------------------------
# Feindurchgang (GCC-PHAT + Lautheit)
# ---------------------------------------------------------------------------
M = 0.08   # Suchrand für GCC in Sekunden
ANCHOR = 2.0
ANCHOR_EVERY = 20.0   # ein Messpunkt alle 20 s (findet auch kleine Versatzsprünge)
CW = 0.35  # halbe Fensterbreite der Schnitt-Feinsuche (s)
CM = 0.06  # Rand für Versatzkorrektur (s)


def _snippet_pass(path, rel, filters, SR, layout, C, reqs, handler, P):
    """Liest alle angeforderten Ausschnitte (start, länge, schlüssel) in einem Durchgang."""
    reqs = sorted(reqs, key=lambda r: r[0])
    if not reqs:
        return
    st = ff.PCMStream(ff.decode_cmd(path, rel, SR, layout=layout, pre_filters=filters), C,
                      ring_samples=SR * 36)
    try:
        for i, (s, n, key) in enumerate(reqs):
            handler(key, st.read(s, n))
            P(i / len(reqs))
    finally:
        st.close()


def _add_long(lst, s0, n, key, SR, maxlen=20):
    """Lange Ausschnitte in Stücke ≤ maxlen Sekunden teilen (Ringpuffer)."""
    step = int(maxlen * SR)
    i = 0
    while i < n:
        lst.append((s0 + i, min(step, n - i), key + (i,)))
        i += step


def _speech_windows(plan, E_dur, ext):
    """Fenster (Ausgabe-Zeit) für die Sprecherkennung an jedem Übergang."""
    w = []
    for k in range(len(plan) - 1):
        a, b = plan[k]["end"], plan[k + 1]["start"]
        dA, dB = plan[k]["d"], plan[k + 1]["d"]
        w += [(("enA", k), "en", a - ext - 2, a + 2, 0.0), (("enB", k), "en", b - 2, b + ext + 2, 0.0),
              (("deA", k), "de", a - ext - 2, a + 1, dA), (("deB", k), "de", b - 1, b + ext + 2, dB)]
    if plan[0]["start"] > 0.05:
        b, d = plan[0]["start"], plan[0]["d"]
        w += [(("enB", "pre"), "en", b - 2, b + ext + 2, 0.0), (("deB", "pre"), "de", b - 1, b + ext + 2, d)]
    if plan[-1]["end"] < E_dur - 0.05:
        a, d = plan[-1]["end"], plan[-1]["d"]
        w += [(("enA", "post"), "en", a - ext - 2, a + 2, 0.0), (("deA", "post"), "de", a - ext - 2, a + 1, d)]
    return [x for x in w if x[3] > x[2]]


def _fine(job, ea, da, res, SR, layout, C, log, T, want_speech=False, want_subs=False):
    T.begin("fine", "Messpunkte werden gelesen")
    plan = res["plan"]
    de_src, de_rel, de_flt = de_input(job, res, da)
    en_req, de_req = [], []
    for k, p in enumerate(plan):
        p["anchors"] = []
        lo, hi = p["start"] + 0.3, p["end"] - ANCHOR - 0.3
        if hi <= lo:
            continue
        cands = [(e / A.FPS + 4.0, c) for e, d, c in p["chunks"]]
        cands = [x for x in cands if lo <= x[0] <= hi]
        if not cands:
            cands = [((lo + hi) / 2, 0.0)]
        nb = max(8, int((hi - lo) / (5.0 if job.max_precision else ANCHOR_EVERY)))
        edges = np.linspace(lo, hi + 1e-6, nb + 1)
        chosen = []
        for i in range(nb):
            inb = [x for x in cands if edges[i] <= x[0] < edges[i + 1]]
            if inb:
                chosen.append(max(inb, key=lambda x: x[1])[0])
        for i, t in enumerate(chosen):
            en_req.append((int(round(t * SR)), int(ANCHOR * SR), ("xc", k, i)))
            m_ = p.get("m", M)
            de_req.append((int(round((t + p["d"] - m_) * SR)), int((ANCHOR + 2 * m_) * SR), ("xc", k, i)))
            p["anchors"].append([t, None, None])
    # Schnittstellen-Feinsuche: Ausschnitte um jede reine Einfügung/Entfernung
    cut_req = {}
    nreq = int((2 * CW + 2 * CM) * SR)
    for k in range(len(plan) - 1):
        Ap, Bp = plan[k], plan[k + 1]
        if not Bp.get("pure_in"):
            continue
        L = Ap["d"] - Bp["d"] if Bp.get("kind_in") == "insert" else 0.0
        c = Ap["end"]
        if L > 0:   # Englisch hat mehr: deutsche Spur läuft durch
            spec = {"x": ("de", c + Ap["d"]), "a": ("en", c), "b": ("en", c + L)}
        else:       # Deutsch hat mehr: englische Spur läuft durch
            spec = {"x": ("en", c), "a": ("de", c + Ap["d"]), "b": ("de", c + Bp["d"])}
        cut_req[k] = (L, spec)
        for role, (which, t) in spec.items():
            s0 = int(round((t - CW - CM) * SR))
            (en_req if which == "en" else de_req).append((s0, nreq, ("cut", k, role)))
            spec[role] = (which, t, s0)

    if job.loudness:
        for key, a, b, kb, ka in _inserts_from_plan(plan, res["E_dur"]):
            for side, kk in (("vor", kb), ("nach", ka)):
                if kk is None:
                    continue
                p = plan[kk]
                s, e = (max(p["start"], a - 30), a) if side == "vor" else (b, min(p["end"], b + 30))
                if e - s < 3:
                    continue
                en_req.append((int(s * SR), int((e - s) * SR), ("ld", key, side)))
                de_req.append((int((s + p["d"]) * SR), int((e - s) * SR), ("ld", key, side)))
    ext = max(0.0, float(job.speech_ext_s))
    res["speech_win"] = {}
    if want_speech or want_subs:
        for wid, which, t0, t1, d in _speech_windows(plan, res["E_dur"], ext):
            t0 = max(t0, -d, 0.0)
            if t1 <= t0 + 0.3:
                continue
            res["speech_win"][wid] = dict(which=which, t0=t0, t1=t1, d=d, parts={})
            _add_long(en_req if which == "en" else de_req, int(round((t0 + d) * SR)), int((t1 - t0) * SR),
                      ("sp", wid), SR)
    if want_subs:
        for key, a, b, kb, ka in _inserts_from_plan(plan, res["E_dur"]):
            t0, t1 = max(0.0, a - ext - 1.5), min(res["E_dur"], b + ext + 1.5)
            res["speech_win"][("sa", key)] = dict(which="en", t0=t0, t1=t1, parts={})
            _add_long(en_req, int(round(t0 * SR)), int((t1 - t0) * SR), ("sp", ("sa", key)), SR)
    store = {"en": {}, "de": {}}

    def handler_for(which):
        def h(key, data):
            if key[0] == "sp":
                res["speech_win"][key[1]]["parts"][key[2]] = SP.resample_to_16k(data.mean(1), SR)
                return
            if key[0] == "xc":
                store[which][key] = data.mean(1).copy()
            elif key[0] == "cut":
                store[which][key] = data.copy()
            else:
                store[which][key] = integrated_loudness(data, SR)
        return h

    _snippet_pass(job.en_path, ea["rel"], en_out(job, ea, C), SR, layout, C, en_req, handler_for("en"),
                  T.part(0, 0.5, f"Referenz ({RN(job)}): Messpunkte"))
    _snippet_pass(de_src, de_rel, de_flt, SR, layout, C, de_req, handler_for("de"),
                  T.part(0.5, 1, f"Anzupassende Spur ({AN(job)}): Messpunkte"))
    for wid, w in res["speech_win"].items():  # Teilstücke zusammensetzen
        w["audio"] = np.concatenate([w["parts"][k] for k in sorted(w["parts"])]) if w["parts"] \
            else np.zeros(0, np.float32)
        del w["parts"]

    # Versatz je Bereich
    pts = []
    for k, p in enumerate(plan):
        vals = []
        for i, an in enumerate(p["anchors"]):
            e = store["en"].get(("xc", k, i))
            g = store["de"].get(("xc", k, i))
            if e is None or g is None or np.abs(e).max() < 1e-5:
                continue
            lag, q = A.gcc_lag(e, g)
            if lag < 2 or lag > len(g) - len(e) - 2:   # Treffer am Rand = ungültig
                q = 0.0
            df = p["d"] - p.get("m", M) + lag / SR
            an[1], an[2] = df, q
            tol_ = p.get("tol", 0.045)
            ff.dbg(f"[Fein] Bereich {k}: Messpunkt {an[0]:.1f} s → Versatz {df * 1000:+.3f} ms, Güte {q:.1f}"
                   + ("" if q > 7 and abs(df - p["d"]) < tol_ else " (verworfen)"))
            if q > 7 and abs(df - p["d"]) < tol_:
                vals.append(df)
                pts.append((k, an[0], df))
        if vals:
            p["d_fine"] = float(np.median(vals))
            p["d_spread_ms"] = float(np.median(np.abs(np.array(vals) - p["d_fine"])) * 1000)
            p["n_anchor"] = len(vals)
        else:
            p["d_fine"] = p["d"]
            p["d_spread_ms"] = None
            p["n_anchor"] = 0
    # Schnittstellen auf die Millisekunde
    for k, (L, spec) in cut_req.items():
        Ap, Bp = plan[k], plan[k + 1]
        dfA, dfB = Ap["d_fine"], Bp["d_fine"]
        sig = {}
        for role, (which, t, s0) in spec.items():
            data = store[which].get(("cut", k, role))
            if data is None:
                break
            # exakte Position mit Fein-Versatz (statt grobem Versatz)
            if L > 0:
                t2 = {"x": t - Ap["d"] + dfA, "a": t, "b": t - (Ap["d"] - Bp["d"]) + (dfA - dfB)}[role]
            else:
                t2 = {"x": t, "a": t - Ap["d"] + dfA, "b": t - Bp["d"] + dfB}[role]
            off = int(round((t2 - CW) * SR)) - s0
            n = int(2 * CW * SR)
            if off < 0 or off + n > len(data):
                break
            sig[role] = data[off:off + n]
        strength = 0.0
        if len(sig) == 3:
            pos, strength = A.refine_cut(sig["x"], sig["a"], sig["b"], SR,
                                         use_side=ea["channels"] >= 6 and da["channels"] >= 6)
            if strength > 0:
                shift = pos / SR - CW
                ff.dbg(f"[Fein] Schnitt {k}: um {shift * 1000:+.1f} ms korrigiert (Stärke {strength:.1f})")
                Ap["end"] = Ap["end"] + shift
                Ap["cut_refined_ms"] = shift * 1000
                Bp["start"] = Ap["end"] + (max(0.0, dfA - dfB) if L > 0 else 0.0)
        Ap["cut_strength"] = float(strength)
        _video_cut(res, k, Ap, Bp, L, dfA, dfB, strength)
    # Drift (Tempo minimal falsch?) – aus aufeinanderfolgenden Messpunkten, Versatzsprünge ausgenommen
    slope = 0.0
    num = den = 0.0
    for k in set(x[0] for x in pts):
        seq = sorted((x[1], x[2]) for x in pts if x[0] == k)
        for (t1, d1), (t2, d2) in zip(seq, seq[1:]):
            if t2 > t1 and abs(d2 - d1) < min(3e-3, STEP_THR + 80e-6 * (t2 - t1)):
                num += d2 - d1
                den += t2 - t1
    if den > 300:
        slope = num / den
    res["slope"] = slope
    ff.dbg(f"[Fein] Restdrift {slope * 1e6:+.2f} ppm")
    for k_, v_ in store["en"].items():
        if k_[0] == "ld":
            ff.dbg(f"[Lautheit] {k_[1]} {k_[2]}: Englisch {v_} LUFS, Deutsch {store['de'].get(k_)} LUFS")
    res["loud"] = {k: (store["en"].get(k), store["de"].get(k)) for k in store["en"] if k[0] == "ld"}
    return slope


def _video_cut(res, k, Ap, Bp, L, dfA, dfB, strength):
    """Schnittstelle mit dem Bild prüfen und ggf. auf den Kameraschnitt legen."""
    vE, vG = res.get("vE"), res.get("vG")
    if vE is None:
        return
    Ta = Ap["end"]
    try:
        r_ = VID.locate_cut(vE, vG, Ta, dfA, dfB, L if L > 0 else 0.0)
    except Exception as e:
        ff.dbg(f"[Bild] Schnitt {k}: Bildprüfung nicht möglich ({e})")
        return
    if r_ is None:
        ff.dbg(f"[Bild] Schnitt {k}: im Bild nicht eindeutig")
        return
    Tv, clarity, snapped = r_
    dist = Tv - Ta
    ff.dbg(f"[Bild] Schnitt {k}: Ton {Ta:.3f} s, Bild {Tv:.3f} s ({dist * 1000:+.0f} ms), Deutlichkeit {clarity:.2f}"
           + (", auf Kameraschnitt" if snapped else ""))
    Ap["video_clarity"] = clarity
    # Ton ist auf die ms genau, wenn er deutlich ist und zum Bild passt (±2,5 Bilder)
    if abs(dist) <= 0.1 and strength > 0:
        Ap["video_ok"] = True
        return
    if clarity < 0.25 or (not snapped and clarity < 0.4):
        return
    Ap["end"] = Tv
    Ap["cut_video_ms"] = dist * 1000
    Ap["video_ok"] = True
    Bp["start"] = Tv + (max(0.0, dfA - dfB) if L > 0 else 0.0)


ENV_HZ = 10


def _envelope(x):
    """Pegel (dBFS) in 0,1-s-Schritten aus dem 8-kHz-Analyse-Ton."""
    n = int(A.AN_SR / ENV_HZ)
    m = len(x) // n
    if m == 0:
        return np.zeros(0, np.float32)
    e = (x[:m * n].astype(np.float32).reshape(m, n) ** 2).mean(1)
    return (10 * np.log10(e + 1e-12)).astype(np.float32)


def _video_verify(res, segs, warns, log):
    """Schlusskontrolle per Bild: zeigt jeder übernommene Abschnitt dasselbe Bild wie die Referenz?"""
    vE, vG = res.get("vE"), res.get("vG")
    if vE is None:
        return
    n_bad = 0
    for s_ in segs:
        if s_["src"] != "de" or s_.get("glitch"):
            continue
        m = VID.verify_segment(vE, vG, s_["a"], s_["b"], s_["d"])
        s_["vmatch"] = m
        if m is not None and m < 0.4:
            s_["video_bad"] = True
            n_bad += 1
            warns.append(f"Bildkontrolle: {ff.fmt_time(s_['a'])}–{ff.fmt_time(s_['b'])} zeigt im Bild nicht "
                         f"dasselbe wie die Referenz (Übereinstimmung {max(0.0, m) * 100:.0f} %) – bitte prüfen.")
        ff.dbg(f"[Bild] Kontrolle {s_['a']:.2f}–{s_['b']:.2f} s: Übereinstimmung {m}")
    if n_bad:
        log(f"Bildkontrolle: {n_bad} Abschnitt(e) auffällig – siehe Bericht.")
    else:
        log("Bildkontrolle: alle übernommenen Abschnitte passen auch im Bild.")


# ---------------------------------------------------------------------------
# Empfangsfehler
# ---------------------------------------------------------------------------
STEP_THR = 0.25e-3      # ab 0,25 ms gilt ein Versatzsprung als Fehler (Zeitverlust/Zusatzdaten)


def _find_steps(p):
    good = sorted((an[0], an[1]) for an in p.get("anchors", [])
                  if an[1] is not None and an[2] and an[2] > 7 and abs(an[1] - p["d"]) < p.get("tol", 0.045))
    steps = []
    if len(good) < 2:
        return steps
    thr = p.get("step_thr", STEP_THR)     # bei entzerrtem Tempo: über der Restunsicherheit der Tempo-Kurve
    level = good[0][1]
    for i in range(1, len(good)):
        t, df = good[i]
        if abs(df - level) > thr:
            # Bestätigung durch den nächsten Messpunkt; kleine Restdrift (bis 60 ppm) zwischen den Punkten zulassen
            nxt_ok = i + 1 == len(good) or abs(good[i + 1][1] - df) < min(
                3e-3, 0.15e-3 + 60e-6 * (good[i + 1][0] - t))
            # Treppe: der nächste Punkt springt weiter, kehrt aber nicht zum alten Wert zurück (zwei Aussetzer
            # kurz hintereinander, dazwischen kaum Messpunkte) – dann ist auch dieser Sprung echt
            if not nxt_ok and i + 1 < len(good):
                nx = good[i + 1][1]
                nxt_ok = abs(nx - level) > thr and (nx - level) * (df - level) > 0
            if nxt_ok:
                steps.append(dict(t1=good[i - 1][0], t2=t, dA=level, dB=df))
                level = df
        else:
            level = 0.7 * level + 0.3 * df
    return steps


def _run_levels(p, steps):
    """Versatz je Teilbereich (Median der Messpunkte zwischen den Sprüngen)."""
    good = [(an[0], an[1]) for an in p.get("anchors", [])
            if an[1] is not None and an[2] and an[2] > 7 and abs(an[1] - p["d"]) < p.get("tol", 0.045)]
    cuts = [st["pe"] for st in steps]
    lv = []
    for i in range(len(cuts) + 1):
        lo = cuts[i - 1] if i else -1e9
        hi = cuts[i] if i < len(cuts) else 1e9
        v = [df for t, df in good if lo < t + ANCHOR / 2 < hi]
        lv.append(float(np.median(v)) if v else (steps[i - 1]["dB"] if i else steps[0]["dA"]))
    return lv


def _feature_glitches(FE, FG, t0, t1, d):
    """Aussetzer (Ton bricht ein) und Knackser in der anzupassenden Spur, die es in der Referenz
    an derselben Stelle nicht gibt. Zeiten in Ausgabe-Zeit."""
    x0, x1 = int((t0 + 0.6) * A.FPS), int((t1 - 0.6) * A.FPS)
    dfr = int(round(d * A.FPS))
    if x1 - x0 < 50:
        return []
    xs = np.arange(max(0, x0), min(x1, FE.shape[0]))
    gs = xs + dfr
    ok = (gs >= 0) & (gs < FG.shape[0])
    xs, gs = xs[ok], gs[ok]
    if len(xs) < 50:
        return []
    E = FE[xs].astype(np.float32)
    G = FG[gs].astype(np.float32)
    tE = np.log10((10.0 ** E).sum(1) + 1e-9)
    tG = np.log10((10.0 ** G).sum(1) + 1e-9)
    mv = lambda v, w: A._movavg(v[None, :], w)[0]

    def floor(v):
        """Ruhepegel: leiseste normale Stellen in 2–6 s Abstand (ohne die eigene Umgebung)."""
        nb = len(v) // 100
        if nb < 3:
            return np.full(len(v), v.min())
        blk = np.sort(v[:nb * 100].reshape(nb, 100), axis=1)[:, 3]
        f = np.full(nb, np.inf)
        for dd in range(2, 7):
            f[dd:] = np.minimum(f[dd:], blk[:-dd])
            f[:-dd] = np.minimum(f[:-dd], blk[dd:])
        f[~np.isfinite(f)] = blk.min()
        f = np.repeat(f, 100)
        return np.concatenate([f, np.full(len(v) - len(f), f[-1])])
    fG, fE = floor(tG), floor(tE)
    mG = mv(tG, 101)
    active = mG > np.percentile(tG, 25)
    # Aussetzer: deutlich (≥ 15 dB) leiser als die leisesten normalen Stellen der Umgebung,
    # während die Referenz an derselben Stelle normal weiterläuft
    drop = (tG < fG - 1.5) & (tE > fE - 0.3)
    rG = G - A._movavg(G.T, 21).T
    rE = E - A._movavg(E.T, 21).T
    # Referenz auch im Nachbar-Frame ansehen: der Versatz liegt meist zwischen zwei 10-ms-Rastern, ein kurzes
    # Geräusch fällt dann in der einen Spur ein Raster früher als in der anderen
    rEn = np.maximum(rE, np.maximum(np.roll(rE, 1, 0), np.roll(rE, -1, 0)))
    # Knackser: sehr kurzer, breitbandiger Sprung (v. a. in den Höhen), den die Referenz nicht hat
    click = ((rG[:, -8:] > 1.5).mean(1) >= 0.75) & ((rG > 0.8).mean(1) >= 0.5) & \
        ((rEn[:, -8:] > 0.5).mean(1) < 0.25) & active
    out = []
    for kind, mask, maxlen in (("dropout", drop, 300), ("click", click, 3)):
        idx = np.flatnonzero(mask)
        if not len(idx):
            continue
        groups = np.split(idx, np.flatnonzero(np.diff(idx) > 2) + 1)
        for g in groups:
            if len(g) > maxlen:
                continue
            a = xs[g[0]] / A.FPS + A.FRAME_T0 - 0.012
            b = xs[g[-1]] / A.FPS + A.FRAME_T0 + 0.012
            out.append(dict(type=kind, at=float(a), end=float(b), ms=(b - a) * 1000))
    return out


def guess_tv(path):
    """Einschätzung anhand von Dateiname/-endung: (True/False/None, Begründung)."""
    name = os.path.basename(path or "")
    low = name.lower()
    ext = os.path.splitext(low)[1]
    if ext in (".ts", ".trp", ".tp", ".rec", ".mts") and ext != ".m2ts":
        return True, f"Dateiendung {ext} (typisch für Aufnahmen vom Receiver)"
    for tag in ("web-dl", "webrip", "web.", ".web", "web ", "bluray", "blu-ray", "bdrip", "brrip", "remux", "dvdrip",
                "dvd", "uhd", "amzn", "dsnp"):
        if tag in low:
            return False, f"„{tag.strip('. ')}“ im Dateinamen (keine TV-Aufnahme)"
    for tag in ("hdtv", "dvb", "sattv", "sat.", "tvrip", "pdtv", "aufnahme", "tv-aufnahme"):
        if tag in low:
            return True, f"„{tag.strip('. ')}“ im Dateinamen (TV-Aufnahme)"
    if ext == ".m2ts":
        return False, "Dateiendung .m2ts (meist Blu-ray)"
    return None, "nicht eindeutig erkennbar"


def tv_mode(job):
    """True = Empfangsfehler einer TV-Aufnahme suchen; False = kleine Versatzsprünge sind Schnittunterschiede."""
    return bool(job.detect_errors and job.tv_recording)


def _detect_errors(job, ea, da, res, SR, layout, C, log, T, warns):
    """Versatzsprünge innerhalb eines Bereichs finden (immer). Bei TV-Aufnahmen zusätzlich Aussetzer und
    Knackser. Ohne TV-Aufnahme gelten Sprünge als kleine Schnittunterschiede: Fehlendes wird mit
    Referenz-Ton gefüllt (nie mit Stille), Überzähliges entfernt."""
    tv = tv_mode(job)
    res["edit_mode"] = not tv
    T.begin("errs", "Versatzsprünge werden gesucht")
    plan = res["plan"]
    errors = []
    steps_by = {}
    for k, p in enumerate(plan):
        st = _find_steps(p)
        if st:
            steps_by[k] = st
            for x in st:
                ff.dbg(f"[Fehler] Bereich {k}: Versatzsprung zwischen {x['t1']:.1f} und {x['t2']:.1f} s: "
                       f"{x['dA'] * 1000:+.3f} → {x['dB'] * 1000:+.3f} ms")
    # Sprünge genau verorten (eigener Lesedurchgang)
    if steps_by:
        en_req, de_req = [], []
        for k, sts in steps_by.items():
            for n, x in enumerate(sts):
                ws = max(x["t1"], x["t2"] - 28)
                we = x["t2"] + ANCHOR
                x["ws"], x["we"] = ws, we
                lo = min(x["dA"], x["dB"]) - 0.06
                hi = max(x["dA"], x["dB"]) + 0.06
                x["gs0"] = int(round((ws + lo) * SR))
                en_req.append((int(round(ws * SR)), int((we - ws) * SR), ("st", k, n)))
                de_req.append((x["gs0"], int((we - ws + hi - lo) * SR), ("st", k, n)))
        store = {"en": {}, "de": {}}
        _snippet_pass(job.en_path, ea["rel"], en_out(job, ea, C), SR, layout, C, en_req,
                      lambda key, d_: store["en"].__setitem__(key, d_), T.part(0.1, 0.4, "Referenz lesen"))
        _snippet_pass(*de_input(job, res, da), SR, layout, C, de_req,
                      lambda key, d_: store["de"].__setitem__(key, d_), T.part(0.4, 0.7, "Anzupassende Spur lesen"))
        def locate(kn):        # Sprung genau verorten (läuft parallel auf allen Kernen)
            k, n, x = kn
            xe = store["en"].get(("st", k, n))
            g = store["de"].get(("st", k, n))
            pe, sure = (x["t1"] + x["t2"]) / 2, False
            if xe is not None and g is not None:
                L = len(xe)
                oa = int(round((x["ws"] + x["dA"]) * SR)) - x["gs0"]
                ob = int(round((x["ws"] + x["dB"]) * SR)) - x["gs0"]
                if min(oa, ob) >= 0 and max(oa, ob) + L <= len(g):
                    pos, strength = A.refine_cut(xe, g[oa:oa + L], g[ob:ob + L], SR,
                                                 use_side=ea["channels"] >= 6 and da["channels"] >= 6)
                    if strength > 0:
                        pe, sure = x["ws"] + pos / SR, True
            return pe, sure
        from concurrent.futures import ThreadPoolExecutor
        todo = [(k, n, x) for k, sts in steps_by.items() for n, x in enumerate(sts)]
        with ThreadPoolExecutor(A._workers()) as ex:
            located = dict(zip([(k, n) for k, n, _ in todo], ex.map(locate, todo)))
        for k, sts in steps_by.items():
            for n, x in enumerate(sts):
                pe, sure = located[(k, n)]
                x["pe"] = pe
                X = (x["dA"] - x["dB"]) * 1000
                kind = "loss" if X > 0 else "gain"
                e = dict(type=kind, at=pe, end=pe + max(0.0, X / 1000), ms=abs(X), sure=sure, edit=not tv,
                         action=("entfernt" if kind == "gain" else
                                 "Referenz eingesetzt" if not tv else
                                 {"keep": "übernommen (zeitlich exakt)", "bridge": "Referenz eingesetzt",
                                  "smooth": "geglättet"}[job.err_mode]))
                errors.append(e)
                ff.dbg(f"[Fehler] {'Zeitverlust' if kind == 'loss' else 'Zusatzdaten'} {abs(X):.2f} ms bei "
                       f"{ff.fmt_time(pe)}" + ("" if sure else " (Position unsicher)"))
        # Bereiche an den Sprüngen aufteilen
        new = []
        for k, p in enumerate(plan):
            sts = steps_by.get(k)
            if not sts:
                new.append(p)
                continue
            sts = sorted(sts, key=lambda x: x["pe"])
            lv = _run_levels(p, sts)
            for i in range(len(sts) + 1):
                q = dict(p)
                q["d_fine"] = lv[i]
                q["start"] = p["start"] if i == 0 else sts[i - 1]["pe"]
                q["end"] = p["end"] if i == len(sts) else sts[i]["pe"]
                if i > 0:
                    q["kind_in"] = "loss" if lv[i - 1] > lv[i] else "gain"
                    q["err"] = next(e for e in errors if abs(e["at"] - sts[i - 1]["pe"]) < 1e-9)
                    q["pure_in"] = True
                if i < len(sts):
                    q["bid_out"] = None
                new.append(q)
        res["plan"] = plan = new
    # Aussetzer / Knackser ohne Zeitverlust (nur bei TV-Aufnahmen)
    T.update(0.75, "Aussetzer und Knackser werden gesucht" if tv else "Versatzsprünge werden eingeordnet")
    FE, FG = res.get("FE16"), res.get("FG16")
    if tv and FE is not None and FG is not None:
        for p in plan:
            gl = _feature_glitches(FE, FG, p["start"], p["end"], p["d_fine"])
            for g in gl:
                g["action"] = "übernommen"
                ff.dbg(f"[Fehler] {'Aussetzer' if g['type'] == 'dropout' else 'Knackser'} {g['ms']:.0f} ms "
                       f"bei {ff.fmt_time(g['at'])}")
            errors += gl
    errors.sort(key=lambda e: e["at"])
    res["errors"] = errors
    if not tv:
        if errors:
            log(f"Kleine Versatzsprünge (keine TV-Aufnahme): {len(errors)} gefunden. Bis "
                f"{SOFT_MAX * 1000:.0f} ms wird die deutsche Spur ohne Referenz-Ton überbrückt bzw. gekürzt; "
                "größere Lücken werden mit Referenz-Ton gefüllt.")
            for e in errors[:30]:
                log(f"  {'fehlt' if e['type'] == 'loss' else 'zu viel'} bei {ff.fmt_time(e['at'])}: {e['ms']:.1f} ms")
            if len(errors) > 30:
                log(f"  … und {len(errors) - 30} weitere (siehe Bericht)")
        else:
            log("Keine Versatzsprünge gefunden.")
        T.update(1.0)
        return
    names = {"loss": "Zeitverlust", "gain": "Zusatzdaten", "dropout": "Aussetzer", "click": "Knackser"}
    if errors:
        log(f"Empfangsfehler in der anzupassenden Spur: {len(errors)} gefunden "
            f"(Behandlung: {dict(keep='übernehmen', bridge='Referenz einsetzen', smooth='glätten')[job.err_mode]}).")
        for e in errors[:30]:
            log(f"  {names[e['type']]} bei {ff.fmt_time(e['at'])}: {e['ms']:.1f} ms")
        if len(errors) > 30:
            log(f"  … und {len(errors) - 30} weitere (siehe Bericht)")
    else:
        log("Keine Empfangsfehler gefunden.")
    T.update(1.0)


# ---------------------------------------------------------------------------
# Schnittliste
# ---------------------------------------------------------------------------
QUIET_DB = -50.0   # Referenz gilt hier als still (dann darf eine Lücke still bleiben)
SOFT_MAX = 0.2     # s: so kleine Ton-Sprünge ohne Bild-Schnitt werden ohne Referenz-Ton überbrückt
TINY_LOSS = 0.1    # s: TV-Aufnahme („übernehmen“): so kleine Fehlstücke überbrückt die eigene Spur (unhörbar)
SPEECH_GAP = 0.08  # s: kürzere Lücken zwischen Wörtern zählen nicht als Sprechpause


def ref_quiet(res, a, b, pad=0.15):
    """Ist die Referenz im Bereich a..b (± pad) still? Ohne Pegeldaten: nein (sicherer: Referenz-Ton)."""
    eE = res.get("envE")
    if eE is None or not len(eE):
        return False
    i0 = max(0, int((a - pad) * ENV_HZ))
    i1 = min(len(eE), int(np.ceil((b + pad) * ENV_HZ)) + 1)
    return i1 > i0 and float(np.max(eE[i0:i1])) < QUIET_DB


def _segments_sec(res, err_mode="keep"):
    """Schnittliste in Sekunden (Zeitachse der Referenz-Spur).
    Eine Lücke wird nie einfach mit Stille gefüllt – außer die Referenz ist an der Stelle selbst still."""
    plan = res["plan"]
    if res.get("edit_mode"):
        err_mode = "bridge"     # keine TV-Aufnahme: fehlende Stücke kommen aus der Referenz
    E_dur = res["E_dur"]
    # reine Einfügungen exakt schließen (deutsche Spur läuft lückenlos weiter)
    for k in range(1, len(plan)):
        A_, B_ = plan[k - 1], plan[k]
        if B_.get("kind_in") == "loss":
            B_["start"] = A_["end"] + max(0.0, A_["d_fine"] - B_["d_fine"])
        elif B_.get("kind_in") == "gain":
            B_["start"] = A_["end"]
        elif B_.get("kind_in") == "soft":
            B_["start"] = A_["end"]          # kein Bild-Schnitt: deutsche Spur läuft nahtlos weiter
        elif B_.get("pure_in"):
            if B_.get("kind_in") == "insert":
                B_["start"] = A_["end"] + max(0.0, A_["d_fine"] - B_["d_fine"])
            else:
                B_["start"] = A_["end"]
    segs = []
    t = 0.0
    for k, p in enumerate(plan):
        st = max(p["start"], t)
        if st > t + 1e-6:
            key = "pre" if k == 0 else plan[k - 1]["bid_out"]
            if p.get("kind_in") == "loss":
                err = p["err"]
                tiny = err_mode == "keep" and st - t <= TINY_LOSS      # TV-Aufnahme: winziger Fehlfetzen
                if (res.get("edit_mode") and st - t <= SOFT_MAX or tiny) and segs and segs[-1]["src"] == "de":
                    # kleiner Aussetzer der Datei (kein Schnitt): deutsche Spur kurz weiterführen statt
                    # Referenz-Ton einzusetzen (wiederholt höchstens ein paar Millisekunden, weich überblendet)
                    segs[-1]["b"] = st
                    p["xf_in"] = 0.03
                    err["action"] = "überbrückt (deutsche Spur kurz weitergeführt, kein Referenz-Ton)"
                    st = t = segs[-1]["b"]
                elif err_mode == "keep" and ref_quiet(res, t, st):
                    segs.append(dict(src="sil", a=t, b=st, key=key, keep_short=True, err=err))
                    err["action"] = "übernommen (Referenz ist hier auch still)"
                elif err_mode == "keep":
                    # Fehler übernehmen, aber die fehlenden Millisekunden nicht stumm lassen
                    segs.append(dict(src="en", a=t, b=st, key=key, keep_short=True, glitch=True, err=err, xf=0.01))
                    err["action"] = "übernommen, Lücke mit Referenz-Ton gefüllt (keine Stille)"
                elif err_mode == "smooth" and st - t <= 0.08:
                    mid = (t + st) / 2         # Lücke durch weiche Überblendung schließen
                    if segs:
                        segs[-1]["b"] = mid
                    st = mid
                    p["xf_in"] = (st - t) * 2 + 0.03
                else:
                    segs.append(dict(src="en", a=t, b=st, key=key, keep_short=True, glitch=True, err=err,
                                     xf=0.01 if err_mode == "bridge" else 0.03))
            else:
                segs.append(dict(src="en", a=t, b=st, key=key))
        if p["end"] > st:
            segs.append(dict(src="de", a=st, b=p["end"], d=p["d_fine"], run=k, pid=p["pid"], bid=p["bid_out"],
                             reorder=p.get("reorder", False)))
            if p.get("kind_in") in ("soft", "loss", "gain"):
                segs[-1]["soft_in"] = True            # kein Bild-Schnitt davor (nur Ton-Sprung)
                segs[-1].setdefault("xf", 0.03)
            if p.get("xf_in"):
                segs[-1]["xf"] = p["xf_in"]
            elif p.get("kind_in") == "gain":
                segs[-1]["xf"] = 0.02
            t = p["end"]
    if t < E_dur - 1e-4:
        segs.append(dict(src="en", a=t, b=E_dur, key="post"))
    # Aussetzer/Knackser ohne Zeitverlust: durch Referenz ersetzen (außer "übernehmen")
    if err_mode != "keep":
        for g in [e for e in res.get("errors", []) if e["type"] in ("dropout", "click")]:
            pad = 0.02 if err_mode == "bridge" else 0.03
            a, b = g["at"] - pad, g["end"] + pad
            for i, sg in enumerate(segs):
                if sg["src"] == "de" and sg["a"] + 0.05 < a and b < sg["b"] - 0.05:
                    left = dict(sg, b=a)
                    right = dict(sg, a=b)
                    right.pop("xf", None)
                    patch = dict(src="en", a=a, b=b, key=sg["bid"], glitch=True, keep_short=True, err=g,
                                 xf=0.01 if err_mode == "bridge" else 0.03)
                    right["xf"] = patch["xf"]
                    segs[i:i + 1] = [left, patch, right]
                    g["action"] = "Referenz eingesetzt" if err_mode == "bridge" else "geglättet"
                    break
    return segs


def _loud_diffs(res):
    diffs = {}
    for (kind, key, side), (le, lg) in res.get("loud", {}).items():
        if le is not None and lg is not None:
            diffs.setdefault(key, []).append(lg - le)
    alld = [v for vs in diffs.values() for v in vs]
    return diffs, (float(np.median(alld)) if alld else 0.0)


GAIN_MAX = 24.0       # höchstens so viel wird ein eingefügtes Stück lauter/leiser gemacht
ACTIVE_DB = -55.0     # leiser zählt beim Pegelvergleich nicht (Stille, Rauschen)


def _env_diff(res, t0, t1, d):
    """Pegelunterschied anzupassende − Referenz (dB) in t0..t1 bei Versatz d: Median über alle 0,1-s-Schritte, in
    denen beide Spuren hörbar sind. Robust gegen kurze Unterschiede in Musik/Effekten. -> (Wert, Anzahl) oder None"""
    eE, eG = res.get("envE"), res.get("envG")
    if eE is None or eG is None or t1 - t0 < 0.5:
        return None
    i = np.arange(max(0, int(t0 * ENV_HZ)), int(t1 * ENV_HZ))
    j = i + int(round(d * ENV_HZ))
    ok = (i < len(eE)) & (j >= 0) & (j < len(eG))
    i, j = i[ok], j[ok]
    if not len(i):
        return None
    a, b = eE[i], eG[j]
    act = (a > ACTIVE_DB) & (b > ACTIVE_DB)
    if act.sum() < 15:
        return None
    return float(np.median(b[act] - a[act])), int(act.sum())


def global_gain(res):
    """Grundunterschied der Lautstärke über den ganzen Film (alle übernommenen Abschnitte)."""
    if "gain_global" in res:
        return res["gain_global"]
    vals = []
    for s in res.get("base") or []:
        if s["src"] == "de" and s["b"] - s["a"] > 5:
            r = _env_diff(res, s["a"], s["b"], s["d"])
            if r:
                vals += [r[0]] * min(50, r[1] // 10)
    g = float(np.median(vals)) if vals else None
    if g is None:
        diffs, glob = _loud_diffs(res)
        g = glob
    res["gain_global"] = g
    ff.dbg(f"[Lautheit] Grundunterschied anzupassende − Referenz: {g:+.1f} dB")
    return g


def seg_gain(res, segs, i):
    """Pegel für ein eingefügtes Referenz-Stück: so laut wie die anzupassende Spur direkt davor und danach
    (je bis 30 s, Median über hörbare Stellen). Ohne Messung: Grundunterschied des Films."""
    s = segs[i]
    vals = []
    prv = next((segs[k] for k in range(i - 1, -1, -1) if segs[k]["src"] == "de"), None)
    nxt = next((segs[k] for k in range(i + 1, len(segs)) if segs[k]["src"] == "de"), None)
    if prv is not None:
        r = _env_diff(res, max(prv["a"], s["a"] - 30), s["a"], prv["d"])
        if r:
            vals.append(r)
    if nxt is not None:
        r = _env_diff(res, s["b"], min(nxt["b"], s["b"] + 30), nxt["d"])
        if r:
            vals.append(r)
    gg = global_gain(res)
    if len(vals) == 2 and abs(vals[0][0] - vals[1][0]) > 6:
        # vor und nach der Stelle sehr verschieden (andere Abmischung auf einer Seite):
        # die Seite nehmen, die zum Grundunterschied des Films passt
        vals = [min(vals, key=lambda v: abs(v[0] - gg))] if gg is not None else vals
    if vals:
        g = float(np.average([v for v, n in vals], weights=[n for v, n in vals]))
        if gg is not None and abs(g - gg) > 10:      # unplausibel weit weg vom ganzen Film
            ff.dbg(f"[Lautheit] {ff.fmt_time(s['a'])}: Messung {g:+.1f} dB unplausibel – Grundunterschied "
                   f"{gg:+.1f} dB")
            g = gg
    else:
        g = gg if gg is not None else 0.0
    return max(-GAIN_MAX, min(GAIN_MAX, g))


def _finalize(segs, res, SR, xfade_ms, extra_gain, use_loud):
    """Samplegenau machen, zu kurze Stücke zusammenlegen, Pegel festlegen."""
    diffs, glob = _loud_diffs(res)
    xmin = xfade_ms / 1000
    for s in segs:
        s.setdefault("xf", xmin)
        s["n0"] = int(round(s["a"] * SR))
        s["n1"] = int(round(s["b"] * SR))
    out = []
    for s in segs:
        minlen = int((s["xf"] + 0.03) * SR) + 2
        if s["n1"] - s["n0"] < minlen and out and not s.get("keep_short") and not out[-1].get("keep_short"):
            out[-1]["n1"] = s["n1"]
            out[-1]["b"] = s["b"]
        else:
            out.append(s)
    if len(out) > 1 and out[0]["n1"] - out[0]["n0"] < int(0.05 * SR):
        out[1]["n0"], out[1]["a"] = 0, 0.0
        out.pop(0)
    # Überblendung darf nicht länger als die halbe Länge der Nachbarn sein
    for i, s in enumerate(out):
        if i == 0:
            s["xf"] = 0.0
            continue
        lim = min(out[i - 1]["n1"] - out[i - 1]["n0"], s["n1"] - s["n0"]) / SR
        s["xf"] = max(0.0, min(s["xf"], lim * 0.9))
    for i, s in enumerate(out):
        if s["src"] == "sil":
            s["src0"], s["gain"] = s["n0"], 0.0
            ff.dbg(f"[Schnittliste] STILLE {ff.fmt_time(s['a'])}–{ff.fmt_time(s['b'])} (Empfangsfehler übernommen)")
            continue
        if s["src"] == "de":
            s["src0"] = int(round((s["a"] + s["d"]) * SR))
            s["gain"] = 0.0
            ff.dbg(f"[Schnittliste] DE {ff.fmt_time(s['a'])}–{ff.fmt_time(s['b'])}  Samples {s['n0']}–{s['n1']}  "
                   f"Quelle ab {s['src0']} (Versatz {s['d'] * 1000:+.3f} ms)  Überblendung {s['xf'] * 1000:.0f} ms")
        else:
            s["src0"] = s["n0"]
            g = 0.0
            if use_loud:
                g = seg_gain(res, out, i)
            s["gain"] = g + extra_gain
            ff.dbg(f"[Schnittliste] EN {ff.fmt_time(s['a'])}–{ff.fmt_time(s['b'])}  Samples {s['n0']}–{s['n1']}  "
                   f"Pegel {s['gain']:+.2f} dB  Überblendung {s['xf'] * 1000:.0f} ms"
                   + ("  (Brücke)" if s.get("bridge") else ""))
    return out


# ---------------------------------------------------------------------------
# Übergänge in Sprechpausen
# ---------------------------------------------------------------------------
def _clear(iv, t):
    """Abstand von t zur nächsten Sprache (0 = mitten in Sprache)."""
    d = 10.0
    for s, e in iv:
        if s <= t <= e:
            return 0.0
        d = min(d, abs(t - s), abs(t - e))
    return d


def _best_cut(lo, hi, t0, ivG, ivE):
    """Bester Schnittpunkt in [lo, hi] – möglichst in einer Pause beider Sprachen, nah an t0."""
    if hi < lo:
        lo = hi = t0
    grid = np.unique(np.concatenate([np.arange(lo, hi + 1e-9, 0.01), [t0]]))
    best = None
    for t in grid:
        cg, ce = _clear(ivG, t), _clear(ivE, t)
        # eine Lücke zwischen zwei Wörtern ist keine Pause: dort zu wechseln hieße, mitten im Satz die
        # Sprache zu wechseln (z. B. Englisch in einen deutschen Satz hinein verlängern)
        c = (10 if cg < SPEECH_GAP else 0) + (5 if ce < SPEECH_GAP else 0) + 0.5 * abs(t - t0) \
            - min(cg, 0.15) - 0.5 * min(ce, 0.15)
        if best is None or c < best[1]:
            best = (float(t), c, cg, ce)
    return best


def _xf_for(cg, ce, xmin):
    cl = min(cg, ce)
    if cg == 0:
        return 0.2                     # mitten in deutscher Sprache: weich überblenden
    return float(np.clip(1.6 * cl, xmin, 0.12))


class _NoTracker:
    def begin(self, *a, **k):
        pass

    def update(self, *a, **k):
        pass

    def part(self, *a, **k):
        return lambda *x: None


def _merge_windows(win, ids):
    """Fenster derselben Spur mit gleichem Versatz, die sich überschneiden, zusammen erkennen (spart Zeit)."""
    order = sorted(ids, key=lambda k: (win[k]["which"], round(win[k].get("d", 0.0), 3), win[k]["t0"]))
    groups = []
    for k in order:
        w = win[k]
        if groups:
            g0 = win[groups[-1][0]]
            end = max(win[x]["t1"] for x in groups[-1])
            if g0["which"] == w["which"] and abs(g0.get("d", 0.0) - w.get("d", 0.0)) < 1e-3 and \
                    w["t0"] <= end and "audio" in w and all("audio" in win[x] for x in groups[-1]):
                groups[-1].append(k)
                continue
        groups.append([k])
    return groups


def _group_audio(win, grp):
    """Ton einer Fenstergruppe (16 kHz) lückenlos zusammensetzen."""
    if len(grp) == 1:
        w = win[grp[0]]
        return w["audio"], w["t0"], w["t1"]
    t0 = min(win[k]["t0"] for k in grp)
    t1 = max(win[k]["t1"] for k in grp)
    out = np.zeros(int(round((t1 - t0) * SP.SR16)) + 1, np.float32)
    for k in grp:
        w = win[k]
        i0 = int(round((w["t0"] - t0) * SP.SR16))
        a = w["audio"][: max(0, len(out) - i0)]
        out[i0:i0 + len(a)] = a
    return out, t0, t1


def _speech_masks(job, res, log, T, warns):
    """Spracherkennung in den Fenstern um die Übergänge (einmal; Ergebnis in res["masks"])."""
    T.begin("speech", "Spracherkennung wird vorbereitet")
    win = res.get("speech_win", {})
    model = None
    use_w = SP.whisper_available()
    if use_w:
        try:
            T.update(0.0, "Whisper-Modell wird geladen (beim ersten Mal Download)")
            model = SP.get_model(job.whisper_model, log, job.whisper_device,
                                  progress=lambda f, t: T.update(0.3 * f, t))
        except ff.Cancelled:
            raise
        except Exception as e:
            warns.append(f"Whisper-Modell konnte nicht geladen werden ({e}) – nur einfache Pausenerkennung.")
    else:
        warns.append("Spracherkennung (faster-whisper) ist nicht installiert – nur einfache Pausenerkennung.")
    masks = {}
    ids = [w for w in win if w[0] != "sa"]
    groups = _merge_windows(win, ids)
    n_skip = 0
    for n, grp in enumerate(groups):
        w = win[grp[0]]
        which = w["which"]
        T.update(0.3 + 0.7 * n / max(1, len(groups)), f"Übergang {n + 1} von {len(groups)}: "
                                       f"{AN(job) if which == 'de' else RN(job)} wird erkannt")
        audio, t0, t1 = _group_audio(win, grp)
        lang = job.adj_lang if which == "de" else job.ref_lang
        if model is not None and not SP.has_speech(audio):
            iv, words = [], []                       # still: Whisper würde hier nur Sätze erfinden
            n_skip += 1
        else:
            iv, words = SP.speech_mask(audio, lang, model)
        ff.dbg(f"[Sprache] Fenster {', '.join(str(g) for g in grp)} ({which}) {ff.fmt_time(t0)}–{ff.fmt_time(t1)}: "
               + (" ".join(t for s_, e_, t, p_ in words).strip()[:300] if words else "(still)" if not iv else ""))
        for wid in grp:
            masks[wid] = [(s + t0, e + t0) for s, e in iv]
            win[wid]["words"] = [(s + t0, e + t0, t) for s, e, t, p in words]
    if groups:
        ff.dbg(f"[Sprache] {len(ids)} Fenster in {len(groups)} Durchgängen erkannt, {n_skip} still übersprungen")
    res["masks"] = masks
    T.update(1.0)


def _speech_transitions(job, res, segs, log, T, warns):
    """Verschiebt die Grenzen der englischen Stellen in Sprechpausen (Spracherkennung nur beim ersten Mal)."""
    T = T or _NoTracker()
    if res.get("masks") is None:
        _speech_masks(job, res, log, T, warns)
    masks = res["masks"]
    ext = max(0.0, float(job.speech_ext_s))
    xmin = job.xfade_ms / 1000
    info = []
    segs = list(segs)
    i = 0
    while i < len(segs):
        s = segs[i]
        prev = segs[i - 1] if i > 0 else None
        nxt = segs[i + 1] if i + 1 < len(segs) else None
        if s["src"] == "en" and (not s.get("glitch") or (res.get("edit_mode") and s["b"] - s["a"] > 0.25)):
            # ohne TV-Aufnahme auch echte Lücken (fehlende Stücke) in Sprechpausen legen – nie mitten im Satz
            key = s["key"]
            if prev is not None and prev["src"] == "de":
                ivG, ivE = masks.get(("deA", key)), masks.get(("enA", key))
                if ivG is not None or ivE is not None:
                    t, c, cg, ce = _best_cut(max(prev["a"] + 0.5, s["a"] - ext), s["a"], s["a"], ivG or [], ivE or [])
                    info.append(dict(at=t, moved=t - s["a"], de_speech=cg == 0, en_speech=ce == 0, kind="Start"))
                    ff.dbg(f"[Übergang] Start Englisch: {ff.fmt_time(s['a'])} → {ff.fmt_time(t)} "
                           f"(Kosten {c:.2f}, Abstand dt. Sprache {cg * 1000:.0f} ms, engl. {ce * 1000:.0f} ms)")
                    prev["b"] = s["a"] = t
                    s["xf"] = _xf_for(cg, ce, xmin)
                    s["moved_in"] = info[-1]
            if nxt is not None and nxt["src"] == "de":
                ivG, ivE = masks.get(("deB", key)), masks.get(("enB", key))
                if ivG is not None or ivE is not None:
                    t, c, cg, ce = _best_cut(s["b"], min(nxt["b"] - 0.5, s["b"] + ext), s["b"], ivG or [], ivE or [])
                    info.append(dict(at=t, moved=t - s["b"], de_speech=cg == 0, en_speech=ce == 0, kind="Ende"))
                    ff.dbg(f"[Übergang] Ende Englisch: {ff.fmt_time(s['b'])} → {ff.fmt_time(t)} "
                           f"(Kosten {c:.2f}, Abstand dt. Sprache {cg * 1000:.0f} ms, engl. {ce * 1000:.0f} ms)")
                    s["b"] = nxt["a"] = t
                    nxt["xf"] = _xf_for(cg, ce, xmin)
                    s["moved_out"] = info[-1]
        elif s["src"] == "de" and nxt is not None and nxt["src"] == "de" and nxt.get("soft_in"):
            pass        # nur ein kleiner Ton-Sprung, kein Schnitt im Bild: nie eine Brücke mit Referenz-Ton
        elif s["src"] == "de" and nxt is not None and nxt["src"] == "de" and abs(nxt["a"] - s["b"]) < 1e-6 \
                and s.get("bid") is not None:
            # deutsche Szene entfernt: Schnitt Deutsch -> Deutsch
            k = s["bid"]
            c0 = s["b"]
            ivA, ivB = masks.get(("deA", k)), masks.get(("deB", k))
            ivE = (masks.get(("enA", k)) or []) + (masks.get(("enB", k)) or [])
            if ivA is not None and ivB is not None:
                inA, inB = _clear(ivA, c0 - 0.02) == 0, _clear(ivB, c0 + 0.02) == 0
                if inA or inB:
                    t1, c1, g1, e1 = _best_cut(max(s["a"] + 0.5, c0 - ext), c0, c0, ivA, ivE)
                    t2, c2, g2, e2 = _best_cut(c0, min(nxt["b"] - 0.5, c0 + ext), c0, ivB, ivE)
                    if c1 + c2 < 9 and t2 - t1 > 0.05:
                        br = dict(src="en", a=t1, b=t2, key=k, bridge=True, xf=_xf_for(g1, e1, xmin))
                        s["b"] = t1
                        nxt["a"] = t2
                        nxt["xf"] = _xf_for(g2, e2, xmin)
                        segs.insert(i + 1, br)
                        info.append(dict(at=t1, moved=t1 - c0, de_speech=g1 == 0, en_speech=e1 == 0,
                                         kind="Brücke"))
                        log(f"  Schnitt bei {ff.fmt_time(c0)} lag mitten in Sprache ({AN(job)}) – Brücke ({RN(job)}) "
                            f"{ff.fmt_time(t1)} – {ff.fmt_time(t2)} eingesetzt.")
                        i += 2
                        continue
                    nxt["xf"] = 0.2
                else:
                    nxt["xf"] = _xf_for(min(_clear(ivA, c0), _clear(ivB, c0)), 10, xmin)
        i += 1
    moved = [x for x in info if abs(x["moved"]) > 0.005]
    bad = [x for x in info if x["de_speech"]]
    log(f"Übergänge: {len(info)} geprüft, {len(moved)} in eine Sprechpause verschoben"
        + (f", {len(bad)} liegen weiter mitten in Sprache ({AN(job)}, weich überblendet)." if bad else "."))
    for x in bad:
        warns.append(f"Übergang bei {ff.fmt_time(x['at'])} liegt mitten in Sprache ({AN(job)}) "
                     f"(keine Pause innerhalb ±{ext:.1f} s gefunden) – bitte anhören.")
    res["transitions"] = info
    return segs


# ---------------------------------------------------------------------------
# Untertitel automatisch (Whisper + Übersetzung)
# ---------------------------------------------------------------------------
def _gather_en(win, a, b):
    """Englischen Ton (16 kHz) für [a, b] aus den gelesenen Ausschnitten zusammensetzen."""
    n = int((b - a) * SP.SR16)
    out = np.zeros(n, np.float32)
    cov = np.zeros(n, bool)
    for wid, w in win.items():
        if w["which"] != "en" or "audio" not in w:
            continue
        s0 = int(round((w["t0"] - a) * SP.SR16))
        lo, hi = max(0, s0), min(n, s0 + len(w["audio"]))
        if hi > lo:
            out[lo:hi] = w["audio"][lo - s0:hi - s0]
            cov[lo:hi] = True
    return out, (cov.mean() if n else 0.0)


def _wrap(text, width=42):
    words = text.split()
    if len(text) <= width:
        return text
    best = None
    for k in range(1, len(words)):
        l1, l2 = " ".join(words[:k]), " ".join(words[k:])
        sc = max(len(l1), len(l2))
        if best is None or sc < best[0]:
            best = (sc, l1 + "\n" + l2)
    return best[1] if best else text


def _spoken_text(text):
    """Nur Gesprochenes: Geräusch-/Musik-Angaben wie „(upbeat music)“, „[Musik]“, „♪“ entfernen – auch halbe
    Reste davon („music)“). Bleibt kein Wort übrig, ist es keine Untertitel-Zeile."""
    t = re.sub(r"[\(\[\{][^\)\]\}]*[\)\]\}]", " ", text or "")
    t = re.sub(r"^[^\(\[\{]*[\)\]\}]", " ", t)              # Rest einer Angabe aus der Zeile davor
    t = re.sub(r"[\(\[\{][^\)\]\}]*$", " ", t)              # angefangene Angabe am Zeilenende
    t = re.sub(r"[♪♫♬*#]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^[-–—:;,.\s]+", "", t)
    t = re.sub(r"[-–—:;,\s]+$", "", t)
    return t if re.search(r"[^\W\d_]{2,}", t) else ""


def _make_cues(words):
    cues, cur = [], []
    for w in words:
        if cur:
            text = "".join(x[2] for x in cur).strip()
            gap = w[0] - cur[-1][1]
            if len(text) + len(w[2]) > 84 or w[1] - cur[0][0] > 6.0 or gap > 0.7 or \
                    (text[-1:] in ".?!" and len(text) > 25):
                cues.append(cur)
                cur = []
        cur.append(w)
    if cur:
        cues.append(cur)
    out = []
    for i, c in enumerate(cues):
        a, b = c[0][0], c[-1][1] + 0.3
        nxt = cues[i + 1][0][0] if i + 1 < len(cues) else None
        b = max(b, a + 1.0)
        if nxt is not None:
            b = min(b, nxt - 0.05)
        txt = _spoken_text("".join(x[2] for x in c).strip())
        if txt:
            out.append([a, max(b, a + 0.3), txt])
    return out


def _auto_subs(job, res, segs, log, T, warns):
    """Liefert {sprachcode: [(start, ende, text)]} in Zeit der englischen Spur."""
    T.begin("subs", "Spracherkennung wird vorbereitet")
    if not SP.whisper_available():
        warns.append("Untertitel konnten nicht erstellt werden: faster-whisper ist nicht installiert.")
        return {}
    T.update(0.0, "Whisper-Modell wird geladen (beim ersten Mal Download)")
    model = SP.get_model(job.whisper_model, log, job.whisper_device,
                         progress=lambda f, t: T.update(0.2 * f, t))
    win = res.get("speech_win", {})
    ins = [s for s in segs if s["src"] == "en"]
    cues = []
    for n, s in enumerate(ins):
        T.update(0.2 + 0.55 * n / max(1, len(ins)), f"Eingefügte Stelle {n + 1} von {len(ins)} wird erkannt")
        a0, a1 = max(0.0, s["a"] - 1.0), s["b"] + 1.0
        audio, cov = _gather_en(win, a0, a1)
        if cov < 0.9:
            warns.append(f"Untertitel: Referenz-Ton bei {ff.fmt_time(s['a'])} nicht vollständig verfügbar.")
        words = SP.transcribe_words(model, audio, job.ref_lang,
                                    progress=lambda f, n=n: T.update(0.2 + 0.55 * (n + f) / max(1, len(ins))))
        words = [(a0 + ws, a0 + we, w) for ws, we, w, p in words if s["a"] - 0.05 <= a0 + (ws + we) / 2 <= s["b"]]
        cues += _make_cues(words)
    log(f"Spracherkennung: {len(cues)} Untertitel-Zeilen für die eingefügten Stellen ({RN(job)}).")
    for c in cues:
        ff.dbg(f"[Untertitel] {ff.fmt_time(c[0])} → {ff.fmt_time(c[1])}: {c[2]}")
    if not cues:
        log("Keine gesprochenen Zeilen an den eingefügten Stellen (nur Musik/Geräusche) – keine Forced-Untertitel.")
        return {}
    result = {}
    langs = list(job.subs_langs) or [job.adj_lang]
    for n, lang in enumerate(langs):
        T.update(0.75 + 0.25 * n / len(langs), f"Übersetzung nach {TR.lang_name(lang)}")
        try:
            texts, service = TR.translate([c[2] for c in cues], lang, job.deepl_key, log, source=job.ref_lang,
                                          progress=lambda t, n=n: T.update(0.75 + 0.25 * n / len(langs), t))
            result[lang] = [(c[0], c[1], _wrap(t)) for c, t in zip(cues, texts)]
            for c, t in zip(cues, texts):
                ff.dbg(f"[Übersetzung {lang}] {c[2]}  ⇒  {t}")
            log(f"Untertitel {TR.lang_name(lang)}: {len(texts)} Zeilen ({service}).")
            same = sum(1 for c, t in zip(cues, texts) if t.strip().lower() == c[2].strip().lower())
            if service == "Original" and lang != job.ref_lang:
                pass
            elif service == "Original" and lang == job.ref_lang and lang == job.adj_lang:
                msg = (f"Untertitel bleiben unübersetzt: Die Sprache der Referenz ist auf {TR.lang_name(lang)} "
                       "eingestellt bzw. wurde so erkannt. Bitte unter „4. Sprachen und Untertitel“ die Sprache der "
                       "Referenz (z. B. Englisch) richtig einstellen.")
                warns.append(msg)
                log("WARNUNG: " + msg)
            elif texts and service != "Original" and same >= 0.5 * len(texts):
                msg = (f"Übersetzung nach {TR.lang_name(lang)} hat fast nichts geändert ({same} von {len(texts)} "
                       "Zeilen unverändert) – Untertitel bitte prüfen.")
                warns.append(msg)
                log("WARNUNG: " + msg)
        except ff.Cancelled:
            raise
        except Exception as e:
            hint = ("Tipp: Python 3.12 verwenden (im DubSync-Ordner „.venv“ löschen und neu starten) oder einen "
                    "kostenlosen DeepL-API-Schlüssel eintragen.")
            msg = f"Übersetzung nach {TR.lang_name(lang)} nicht möglich – die Untertitel bleiben in der Originalsprache. " \
                  f"Grund: {e}. {hint}"
            warns.append(msg)
            log("WARNUNG: " + msg)
    T.update(1.0)
    return result


# ---------------------------------------------------------------------------
# Zusammenbau
# ---------------------------------------------------------------------------
def _downmix_matrix(C):
    if C == 1:
        return np.array([[1.0, 1.0]])
    if C == 2:
        return np.eye(2)
    m = np.zeros((C, 2))
    m[0, 0] = m[1, 1] = 1
    m[2, :] = 0.707
    for i in range(4, C):
        m[i, (i - 4) % 2] = 0.707
    return m / 1.8


def _softclip(x):
    a = np.abs(x)
    over = a > 0.97
    if over.any():
        x[over] = np.sign(x[over]) * (0.97 + 0.03 * np.tanh((a[over] - 0.97) / 0.03))
    return x


def calibrate_delay(fmt, C, SR, bitrate, tmp, via_mkv):
    """Misst die Verzögerung, die Encoder (+Container) beim Abspielen erzeugen (z. B. AC3: 256 Samples),
    damit sie ausgeglichen werden kann."""
    spec = O.FORMATS[fmt]
    n = SR * 2
    rng = np.random.default_rng(0)
    sig = np.zeros((n, C), np.float32)
    a, b = int(0.5 * SR), int(1.5 * SR)
    env = np.hanning(b - a).astype(np.float32)[:, None]
    sig[a:b] = rng.standard_normal((b - a, C)).astype(np.float32) * 0.2 * env
    path = os.path.join(tmp, "calib." + spec["ext"])
    p = subprocess.run(O.writer_cmd(fmt, C, SR, bitrate, path), input=sig.tobytes(), capture_output=True,
                       check=False, **ff._POPEN_KW)
    if p.returncode != 0:
        raise RuntimeError("Encoder-Test fehlgeschlagen:\n" + p.stderr.decode("utf-8", "replace")[-1500:])
    dec = path
    if via_mkv:
        dec = os.path.join(tmp, "calib.mka")
        ff.run([ff.FFMPEG, "-v", "error", "-y", "-i", path, "-c", "copy", dec])
    y = ff.read_all_mono(dec, 0, SR)
    x = sig[a + SR // 10:b - SR // 10].mean(1)
    m = SR // 5
    g = y[a + SR // 10 - m:b - SR // 10 + m]
    if len(g) < len(x) + 1:
        return 0
    lag, q = A.gcc_lag(x, g)
    ff.dbg(f"[Encoder] Testsignal: Verzögerung {lag - m:.2f} Samples, Güte {q:.1f}")
    if q < 6:
        return 0
    return int(round(lag)) - m


class _Sink:
    def __init__(self, w, total, delay):
        self.w, self.total, self.skip, self.written = w, total, max(0, delay), 0

    def _put(self, arr):
        self.w.stdin.write(np.ascontiguousarray(arr, np.float32).tobytes())

    def write(self, arr):
        if self.skip:
            k = min(self.skip, len(arr))
            arr = arr[k:]
            self.skip -= k
        arr = arr[:max(0, self.total - self.written)]
        if len(arr):
            self._put(arr)
            self.written += len(arr)

    def finish(self, C):
        if self.written < self.total:
            self._put(np.zeros((self.total - self.written, C), np.float32))
            self.written = self.total


def _assemble(job, ea, da, res, segs, SR, layout, C, wcmd, prev_dir, P, delay=0):
    hs = [0] + [int(s.get("xf", job.xfade_ms / 1000) * SR / 2) for s in segs[1:]]
    de_src, de_rel, de_flt = de_input(job, res, da, C)
    BLK = SR * 5
    en = ff.SeekStream(ff.decode_cmd(job.en_path, ea["rel"], SR, layout=layout, pre_filters=en_out(job, ea, C, True)), C, BLK + SR * 2, "Referenz")
    de = ff.SeekStream(ff.decode_cmd(de_src, de_rel, SR, layout=layout, pre_filters=de_flt),
                       C, BLK + SR * 2, "Anzupassen")
    w = subprocess.Popen(wcmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, **ff._POPEN_KW)
    werr = []
    threading.Thread(target=lambda: werr.extend(l.decode("utf-8", "replace") for l in w.stderr),
                     daemon=True).start()
    total = segs[-1]["n1"]
    dm = _downmix_matrix(C)
    previews = []
    if job.previews:
        for i in range(1, len(segs)):
            b = segs[i]["n0"]
            previews.append(dict(at=b, lo=max(0, b - 5 * SR), hi=min(total, b + 5 * SR),
                                 data=np.zeros((min(total, b + 5 * SR) - max(0, b - 5 * SR), 2),
                                               np.float32), seg=i))
    pending = None
    out_pos = 0
    sink = _Sink(w, total, 0)
    if delay < 0:
        sink.w.stdin.write(np.zeros((-delay, C), np.float32).tobytes())
        sink.written = -delay
    else:
        sink.skip = delay
    try:
        for i, s in enumerate(segs):
            pre = hs[i]
            post = hs[i + 1] if i < len(segs) - 1 else 0
            n_total = s["n1"] - s["n0"] + pre + post
            ov_in, ov_out = 2 * pre, 2 * post
            if ov_in:
                kk = (np.arange(ov_in) + 0.5) / ov_in
                fin = np.sin(np.pi / 2 * kk).astype(np.float32)[:, None]
                fout = np.cos(np.pi / 2 * kk).astype(np.float32)[:, None]
            stream = {"de": de, "en": en}.get(s["src"])
            g = np.float32(10 ** (s["gain"] / 20))
            ff.dbg(f"[Zusammenbau] Stück {i + 1}/{len(segs)}: {s['src'].upper()} {ff.fmt_time(s['a'])}–"
                   f"{ff.fmt_time(s['b'])}, Quelle ab Sample {s['src0'] - pre}, {n_total} Samples, "
                   f"Überblendung ein {ov_in} / aus {ov_out} Samples, Faktor {float(g):.4f}")
            src0 = s["src0"] - pre
            new_pending = []
            j = 0
            while j < n_total:
                m = min(BLK, n_total - j)
                blk = stream.read(src0 + j, m) if stream is not None else np.zeros((m, C), np.float32)
                if g != 1:
                    blk *= g
                    _softclip(blk)
                if j < ov_in:
                    e = min(ov_in, j + m)
                    blk[: e - j] = blk[: e - j] * fin[j:e] + pending[j:e] * fout[j:e]
                emit_end = min(m, n_total - ov_out - j)
                if emit_end < m:
                    new_pending.append(blk[max(0, emit_end):])
                if emit_end > 0:
                    part = blk[:emit_end]
                    sink.write(part)
                    o0, o1 = out_pos, out_pos + emit_end
                    for pv in previews:
                        lo, hi = max(o0, pv["lo"]), min(o1, pv["hi"])
                        if hi > lo:
                            pv["data"][lo - pv["lo"]:hi - pv["lo"]] = part[lo - o0:hi - o0] @ dm
                    out_pos = o1
                j += m
                P(out_pos / total)
            pending = np.concatenate(new_pending) if new_pending else None
        sink.finish(C)
        w.stdin.close()
        w.wait()
        if w.returncode != 0:
            raise RuntimeError("Fehler beim Kodieren:\n" + "".join(werr)[-2000:])
    except BrokenPipeError:
        w.wait()
        raise RuntimeError("Encoder abgebrochen:\n" + "".join(werr)[-2000:])
    finally:
        en.close()
        de.close()
        if w.poll() is None:
            w.kill()
    files = []
    if job.previews and prev_dir:
        os.makedirs(prev_dir, exist_ok=True)
        for n, pv in enumerate(previews, 1):
            fn = os.path.join(prev_dir, f"Uebergang_{n:02d}.wav")
            d = np.clip(pv["data"], -1, 1)
            with wave.open(fn, "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(SR)
                wf.writeframes((d * 32767).astype("<i2").tobytes())
            files.append((pv["seg"], fn))
    return out_pos, files


# ---------------------------------------------------------------------------
# Hauptfunktion
# ---------------------------------------------------------------------------
def _wobbles(plan):
    """Schwankt der fein gemessene Versatz innerhalb der Bereiche hin und her (Gleichlauf-Schwankung, z. B.
    VHS)? Empfangsfehler sind dagegen einzelne Sprünge, nach denen der Versatz gleich bleibt."""
    n_pairs = n_big = flips = 0
    for p in plan:
        good = sorted((an[0], an[1]) for an in p.get("anchors", []) if an[1] is not None and an[2] and an[2] > 7)
        last = 0
        for (t1, d1), (t2, d2) in zip(good, good[1:]):
            n_pairs += 1
            dd = d2 - d1
            if abs(dd) > 1e-3:
                n_big += 1
                sg = 1 if dd > 0 else -1
                if last and sg != last:
                    flips += 1
                last = sg
    ff.dbg(f"[Tempo] Messpunkt-Versatz: {n_big} von {n_pairs} Schritten über 1 ms, {flips} Richtungswechsel")
    return n_big >= 6 and n_big >= 0.5 * max(1, n_pairs) and flips >= 3


def _warp_audio(job, res, tracks, SR, T, log):
    """Schwankendes Tempo: jede verwendete Spur der anzupassenden Datei einmal in voller Qualität entzerren
    (verlustfrei, 32-bit Fließkomma, Zwischenordner). Danach lesen alle Schritte diese Fassung."""
    tm = res["warp"]
    T.begin("warp", "Spur wird entzerrt")
    job._warp_files = {}
    G0 = res.get("G0_dur") or float(tm.w2x(res["G_dur"]))
    n_total = int(np.ceil(float(tm.x2w(G0)) * SR))
    for i, dx in enumerate(tracks):
        C = int(dx["channels"])
        lay = dx.get("channel_layout") or None
        need = n_total * C * 4 * 0.8
        free = shutil.disk_usage(job._tmp).free
        if free < need + 300e6:
            raise RuntimeError(f"Zu wenig freier Speicher im Zielordner: Für das Ausgleichen des schwankenden Tempos "
                               f"werden etwa {need / 1e9:.1f} GB Zwischenspeicher gebraucht, frei sind "
                               f"{free / 1e9:.1f} GB.")
        out = os.path.join(job._tmp, f"ton_anzupassen_entzerrt_{dx['rel']}.wv")
        cmd = ff.decode_cmd(job.de_path, dx["rel"], SR, layout=lay, pre_filters=de_pre(job, res["ratio"], dx))
        t0 = time.time()
        WP.render_file(cmd, C, SR, lay, tm, n_total, out,
                       progress=T.part(i / len(tracks), (i + 1) / len(tracks),
                                       f"Spur {i + 1}/{len(tracks)} wird entzerrt" if len(tracks) > 1 else
                                       "Spur wird entzerrt"))
        job._warp_files[dx["rel"]] = out
        ff.dbg(f"[Tempo] Spur a:{dx['rel']} entzerrt in {time.time() - t0:.1f} s: {os.path.basename(out)} "
               f"({os.path.getsize(out) / 1e6:.0f} MB, {n_total / SR:.1f} s)")
    log("Anzupassende Spur entzerrt" + (f" ({len(tracks)} Spuren)" if len(tracks) > 1 else "") + ".")


PREC_THR = 0.25e-3     # ab dieser gleichbleibenden Abweichung wird ein Stück nachgebessert (Maximalmodus)


def _measure(xe, xg, t, d, sr, win=2.0, M=0.02):
    """Abweichung (s) und Güte: Inhalt der Referenz bei t gegen anzupassende Spur bei t + d (8 kHz)."""
    n = int(win * sr)
    m = int(M * sr)
    i0 = int(round((t - win / 2) * sr))
    j0 = int(round((t - win / 2 + d) * sr)) - m
    if i0 < 0 or j0 < 0 or i0 + n > len(xe) or j0 + n + 2 * m > len(xg):
        return None
    e = xe[i0:i0 + n]
    if np.abs(e).max() < 1e-4:
        return None
    lag, q = A.gcc_lag(e, xg[j0:j0 + n + 2 * m])
    if lag < 2 or lag > 2 * m - 2:
        return None
    return (lag - m) / sr, q


def _precision_pass(job, res, segs, SR, log, T):
    """Maximale Genauigkeit: jedes Stück der anzupassenden Spur jede Sekunde gegen die Referenz nachmessen
    (GCC-PHAT, Bruchteile einer Millisekunde) und gleichbleibende Abweichungen nachbessern. Danach die
    Sicherheit je Sekunde festhalten."""
    xe, xg = res.get("x8e"), res.get("x8g")
    if xe is None or xg is None:
        return
    T.begin("prec", "Jedes Stück wird nachgemessen")
    sr = A.AN_SR
    n_fix, fixes = 0, []
    cand = [s_ for s_ in segs if s_["src"] == "de" and s_["b"] - s_["a"] >= 2.4]
    for rnd in range(2):
        changed = False
        for k, s_ in enumerate(cand):
            if k % 10 == 0:
                T.update((rnd + k / max(1, len(cand))) / 2)
            rows = []
            for t in np.arange(s_["a"] + 1.1, s_["b"] - 1.1 + 1e-9, 1.0):
                m_ = _measure(xe, xg, t, s_["d"], sr)
                if m_ is not None and m_[1] > 7:
                    rows.append((float(t), m_[0], m_[1]))
            s_["prec"] = rows
            if len(rows) >= 4:
                y = np.array([r_[1] for r_ in rows])
                med = float(np.median(y))
                mad = float(np.median(np.abs(y - med)))
                if abs(med) > PREC_THR and mad < 0.5e-3:
                    for b_ in res.get("base") or []:      # auch in der Grund-Schnittliste (Kontrollfenster)
                        if b_["src"] == "de" and abs(b_.get("d", 1e9) - s_["d"]) < 1e-7 and \
                                b_["a"] < s_["b"] and b_["b"] > s_["a"]:
                            b_["d"] += med
                    s_["d"] += med
                    s_["src0"] = int(round((s_["a"] + s_["d"]) * SR))
                    fixes.append((s_["a"], med))
                    n_fix += 1
                    changed = True
        if not changed:
            break
    # Sicherheit je Sekunde: 2 = gemessen und passt (< 1 ms), 1 = gemessen mit Abweichung, 0 = nicht messbar
    E = res["E_dur"]
    lvl = np.full(int(np.ceil(E)), -1, int)
    dev = np.full(len(lvl), np.nan)
    for s_ in segs:
        if s_["src"] != "de":
            continue
        i0, i1 = int(s_["a"]), min(len(lvl), int(np.ceil(s_["b"])))
        lvl[i0:i1] = np.maximum(lvl[i0:i1], 0)
        for t, r_, q in s_.get("prec", []):
            i = int(t)
            if 0 <= i < len(lvl):
                a_ = abs(r_)
                dev[i] = a_
                lvl[max(0, i - 1):i + 2] = np.maximum(lvl[max(0, i - 1):i + 2], 2 if a_ < 1e-3 else 1)
    tc = res.get("tempo_conf")
    if tc:      # schwankendes Tempo: überbrückte Stellen der Tempo-Kurve sind höchstens „mittel“
        for a_, b_, lv in tc:
            if lv == 0:
                i0, i1 = int(a_), min(len(lvl), int(np.ceil(b_)))
                lvl[i0:i1] = np.minimum(lvl[i0:i1], np.where(lvl[i0:i1] >= 0, 1, -1))
    conf = []
    for i, v in enumerate(lvl):
        if conf and conf[-1][2] == v:
            conf[-1][1] = float(min(E, i + 1))
        else:
            conf.append([float(i), float(min(E, i + 1)), int(v)])
    res["confidence"] = [tuple(c) for c in conf if c[2] >= 0]
    allv = np.array([abs(r_[1]) for s_ in segs if s_["src"] == "de" for r_ in s_.get("prec", [])]) * 1000
    worst = sorted(((abs(r_[1]) * 1000, r_[0]) for s_ in segs if s_["src"] == "de" for r_ in s_.get("prec", [])),
                   reverse=True)[:8]
    meas = float(np.sum(lvl == 2) + np.sum(lvl == 1))
    tot_de = float(np.sum(lvl >= 0)) or 1.0
    st = dict(n=int(len(allv)), fixed=n_fix, fixes=fixes[:20], worst=[(round(m, 3), round(t, 2)) for m, t in worst],
              share=meas / tot_de)
    if len(allv):
        st.update(med=float(np.median(allv)), p95=float(np.percentile(allv, 95)), max=float(allv.max()))
        log(f"Nachgemessen: {len(allv)} Messstellen, Abweichung im Median {st['med']:.2f} ms, 95 % unter "
            f"{st['p95']:.2f} ms; messbar an {st['share'] * 100:.0f} % der Zeit"
            + (f"; {n_fix} Stück(e) nachgebessert." if n_fix else "."))
    else:
        log("Nachgemessen: keine messbaren Stellen (kaum gemeinsame Geräusche/Musik).")
    res["precision"] = st
    for s_ in segs:
        s_.pop("prec", None)
    T.update(1.0)


def run_job(job: Job, log, progress, debug=None, ask=None, review=None):
    ff.check_tools()
    t_start = time.time()
    dbg_lines = []

    def _dbg(msg):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        dbg_lines.append(line)
        if debug:
            debug(line)
    ff.set_debug(_dbg)
    try:
        return _run_job(job, log, progress, dbg_lines, t_start, ask, review)
    except Exception:
        import traceback
        _dbg("[Fehler] " + traceback.format_exc())
        raise
    finally:
        for f_ in list(ff.AUDIO_CACHE.values()):   # Kopien gehören zu diesem Auftrag (auch bei Abbruch löschen)
            try:
                if os.path.exists(f_):
                    os.remove(f_)
            except OSError as e:
                ff.dbg(f"[Aufräumen] {os.path.basename(f_)} nicht gelöscht: {e}")
        ff.AUDIO_CACHE.clear()
        ff.set_debug(None)
        if job.debug and dbg_lines:
            try:
                stem = out_stem(job)
                os.makedirs(job.out_dir, exist_ok=True)
                with open(os.path.join(job.out_dir, f"{stem}_Debug.log"), "w", encoding="utf-8") as f:
                    f.write(ff.anon("\n".join(dbg_lines)))
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Ton für Kontrolle / Untertitel nachladen
# ---------------------------------------------------------------------------
def _collect(job, ea, da, res, en_req, de_req, store, SR, layout, C, P_en, P_de):
    def handler(key, data):
        store.setdefault(key[1], {})[key[2]] = SP.resample_to_16k(data.mean(1), SR)
    _snippet_pass(job.en_path, ea["rel"], en_out(job, ea, C), SR, layout, C, en_req, handler, P_en)
    _snippet_pass(*de_input(job, res, da), SR, layout, C, de_req, handler, P_de)


def _fetch_boundary_audio(job, ea, da, res, segs, SR, layout, C, T):
    """Ton (16 kHz, mono) um jede Grenze und um jeden Prüfpunkt (für alle Möglichkeiten) – für das Anhören
    im Prüf-Fenster. Ein Lesedurchgang je Datei; danach werden keine Daten mehr nachgeladen."""
    W = 4.0 + max(1.0, float(job.speech_ext_s))
    want = {}

    def need(which, d, t):
        t0, t1 = max(0.0, t - W), min(res["E_dur"], t + W)
        if t1 - t0 < 0.5:
            return
        k = (which, round(float(d), 3) if which == "de" else 0.0, round(t0, 1))
        want.setdefault(k, (t0, t1, float(d)))
    for i in range(1, len(segs)):
        t = segs[i]["a"]
        need("en", 0.0, t)
        for sg in (segs[i - 1], segs[i]):
            if sg["src"] == "de":
                need("de", sg["d"], t)
    base = res.get("base") or []
    for c in res.get("checks", []):
        for t in (c["a"], c["b"]):
            need("en", 0.0, t)
            for o in c["opts"]:
                if o["src"] == "de":
                    need("de", o["d"], t)
            for sg in base:
                if sg["src"] == "de" and sg["a"] - W <= t <= sg["b"] + W:
                    need("de", sg["d"], t)
    en_req, de_req, keys = [], [], list(want.items())
    for n, (k, (t0, t1, d)) in enumerate(keys):
        lst = en_req if k[0] == "en" else de_req
        _add_long(lst, int(round((t0 + (d if k[0] == "de" else 0.0)) * SR)), int((t1 - t0) * SR), ("bw", n), SR)
    store = {}
    _collect(job, ea, da, res, en_req, de_req, store, SR, layout, C,
             T.part(0, 0.5, "Referenz: Ton an den Übergängen"), T.part(0.5, 1, "Anzupassen: Ton an den Übergängen"))
    res["bw2"] = [dict(which=k[0], d=d, t0=t0, audio=np.concatenate([store[n][j] for j in sorted(store[n])]))
                  for n, (k, (t0, t1, d)) in enumerate(keys) if n in store]
    res["bw_W"] = W


def _bw_find(res, which, d, a0, a1):
    """Passendes vorab gelesenes Tonstück für [a0, a1] (Zeit der Referenz) – oder None."""
    best, cov = None, 0.0
    for w in res.get("bw2", []):
        if w["which"] != which or (which == "de" and abs(w["d"] - d) > 0.002):
            continue
        c = min(a1, w["t0"] + len(w["audio"]) / SP.SR16) - max(a0, w["t0"])
        if c > cov:
            best, cov = w, c
    return best


def _fetch_insert_audio(job, ea, res, segs, SR, layout, C, T):
    """Referenz-Ton der eingefügten Stellen (für Untertitel, wenn keine Analyse-Daten vorliegen)."""
    en_req, store = [], {}
    for n, s_ in enumerate(x for x in segs if x["src"] == "en"):
        t0, t1 = max(0.0, s_["a"] - 1.5), min(res["E_dur"], s_["b"] + 1.5)
        _add_long(en_req, int(round(t0 * SR)), int((t1 - t0) * SR), ("sp", ("sa", n)), SR)
        res.setdefault("speech_win", {})[("sa", n)] = dict(which="en", t0=t0, t1=t1)

    def handler(key, data):
        store.setdefault(key[1], {})[key[2]] = SP.resample_to_16k(data.mean(1), SR)
    _snippet_pass(job.en_path, ea["rel"], en_out(job, ea, C), SR, layout, C, en_req, handler,
                  T.part(0, 0.2, "Referenz-Ton der eingefügten Stellen"))
    for k, v in store.items():
        res["speech_win"][k]["audio"] = np.concatenate([v[j] for j in sorted(v)])


def render_at(res, segs, t, path, span=3.0):
    """Hörprobe (16 kHz) um den Zeitpunkt t mit der aktuellen Schnittliste als WAV schreiben.
    Übergänge werden wie in der fertigen Spur überblendet. Gibt (Pfad, fehlende Teile) zurück."""
    sr = SP.SR16
    a0 = t - span
    n = int(2 * span * sr)
    out = np.zeros(n, np.float32)
    tt = a0 + np.arange(n) / sr
    missing = 0
    for i, sg in enumerate(segs):
        if sg["b"] <= a0 or sg["a"] >= a0 + 2 * span or sg["src"] == "sil":
            continue
        xin = max(0.005, sg.get("xf", 0.02)) if i else 0.0
        xout = max(0.005, segs[i + 1].get("xf", 0.02)) if i + 1 < len(segs) else 0.0
        lo, hi = max(a0, sg["a"] - xin / 2), min(a0 + 2 * span, sg["b"] + xout / 2)
        w = _bw_find(res, sg["src"], sg.get("d", 0.0), lo, hi)
        if w is None:
            missing += 1
            continue
        i0, i1 = max(0, int((lo - a0) * sr)), min(n, int(np.ceil((hi - a0) * sr)))
        if i1 <= i0:
            continue
        src0 = int(round((a0 - w["t0"]) * sr)) + i0
        buf = np.zeros(i1 - i0, np.float32)
        s0, s1 = max(0, src0), min(len(w["audio"]), src0 + (i1 - i0))
        if s1 > s0:
            buf[s0 - src0:s1 - src0] = w["audio"][s0:s1]
        x = tt[i0:i1]
        wgt = np.ones(i1 - i0, np.float32)
        if xin:
            k = np.clip((x - (sg["a"] - xin / 2)) / xin, 0, 1)
            wgt *= np.sin(np.pi / 2 * k)
        if xout:
            k = np.clip((x - (sg["b"] - xout / 2)) / xout, 0, 1)
            wgt *= np.cos(np.pi / 2 * k)
        out[i0:i1] += buf * wgt * (10 ** (sg.get("gain", 0.0) / 20))
    peak = float(np.abs(out).max()) or 1.0
    out = out / max(peak, 0.3) * 0.9
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes((np.clip(out, -1, 1) * 32767).astype("<i2").tobytes())
    return path, missing


def render_preview(res, segs, i, path, span=3.0):
    """Hörprobe des Übergangs i (Anfang von Stück i)."""
    return render_at(res, segs, segs[i]["a"], path, span)[0]


def set_error_action(segs, err, action, res):
    """Behandlung eines einzelnen Empfangsfehlers im Prüf-Fenster ändern: keep | bridge."""
    for i, sg in enumerate(segs):
        if sg.get("err") is err or (sg.get("err") and sg["err"].get("at") == err.get("at")
                                    and sg["err"].get("type") == err.get("type")):
            if err["type"] == "loss":           # Lücke: Referenz-Ton (Stille nur, wenn die Referenz still ist)
                quiet = action == "keep" and ref_quiet(res, sg["a"], sg["b"])
                sg["src"] = "sil" if quiet else "en"
                sg["glitch"] = sg["src"] == "en"
                sg["gain"] = 0.0 if quiet else max(-20.0, min(20.0, _loud_diffs(res)[1]))
                err["action"] = ("übernommen (Referenz ist hier auch still)" if quiet else
                                 "übernommen, Lücke mit Referenz-Ton gefüllt (keine Stille)" if action == "keep"
                                 else "Referenz eingesetzt")
                return segs
            if action == "keep" and sg.get("glitch") and 0 < i < len(segs) - 1:
                L, R = segs[i - 1], segs[i + 1]   # Flicken entfernen, Nachbarn wieder verbinden
                L["b"] = R["b"]
                segs[i:i + 2] = []
                err["action"] = "übernommen"
                return segs
            return segs
    if action == "bridge" and err["type"] in ("dropout", "click"):
        a, b = err["at"] - 0.02, err["end"] + 0.02
        for i, sg in enumerate(segs):
            if sg["src"] == "de" and sg["a"] + 0.05 < a and b < sg["b"] - 0.05:
                left, right = dict(sg, b=a), dict(sg, a=b)
                patch = dict(src="en", a=a, b=b, key=sg.get("bid"), glitch=True, keep_short=True, err=err,
                             xf=0.01, gain=next((x["gain"] for x in segs if x["src"] == "en" and
                                                 not x.get("glitch")), 0.0))
                right["xf"] = 0.01
                segs[i:i + 1] = [left, patch, right]
                err["action"] = "Referenz eingesetzt"
                break
    return segs


def _verify_output(job, final, audio_files, video_info, n_subs, res, segs, log, P, eng_off=0.0):
    """Die fertige Datei noch einmal einlesen und prüfen. Gibt dict(ok, lines, problems) zurück."""
    lines, problems = [], []
    try:
        info = ff.probe(final)
    except Exception as e:
        return dict(ok=False, lines=[], problems=[f"Fertige Datei nicht lesbar: {e}"])
    if video_info is not None:
        exp_v = len(video_info["video"])
        exp_a = len(audio_files) + (len(video_info["audio"]) if job.keep_orig else 0)
        exp_s = n_subs + (len(video_info["subs"]) if job.keep_orig else 0)
        if len(info["video"]) != exp_v:
            pics = sum(1 for v in info["video"] if v["codec"] in ("mjpeg", "png", "bmp", "gif", "webp"))
            problems.append(f"{len(info['video'])} Videospur(en) statt {exp_v}" +
                            (f" ({pics} davon vermutlich Coverbilder – manche Player bleiben dann stumm)"
                             if pics else ""))
        if info.get("covers"):
            problems.append(f"{info['covers']} Coverbild(er) als zusätzliche Videospur – manche Player bleiben "
                            "dann stumm")
        if len(info["audio"]) != exp_a:
            problems.append(f"{len(info['audio'])} Tonspur(en) statt {exp_a}")
        if len(info["subs"]) != exp_s:
            problems.append(f"{len(info['subs'])} Untertitelspur(en) statt {exp_s}")
        nd = sum(1 for a in info["audio"] if a.get("default"))
        if nd != 1:
            problems.append(f"{nd} Tonspuren als Standard markiert (richtig wäre genau eine)")
        if not problems:
            lines.append(f"Spuren in Ordnung: {len(info['video'])} Video, {len(info['audio'])} Ton, "
                         f"{len(info['subs'])} Untertitel, keine überflüssigen Spuren.")
    # Ein Durchlauf über alle Pakete: Zeitstempel der neuen Tonspur(en) (lückenlos, Beginn, Ende) und
    # Verzahnung aller Tonspuren mit dem Bild – bei Fehlern einmal neu zusammenfügen und erneut prüfen
    P(0.0, "Zeitstempel und Verzahnung werden geprüft")
    tracks = [(i, a[2]) for i, a in enumerate(audio_files)]
    if video_info is not None:
        exp_start = eng_off
        vs0 = video_info["video"][0]["start_time"] - video_info["start_time"] if video_info["video"] else 0.0
        if info["video"]:
            exp_start = (info["video"][0]["start_time"] - info["start_time"]) + eng_off - vs0
        titles = {a["rel"]: a.get("title") or f"{a['lang']} {a['codec'].upper()}" for a in info["audio"]}
        titles.update({i: t for i, t in tracks})
        sc = FC.scan(final, lambda f: P(0.15 * f, "Zeitstempel und Verzahnung werden geprüft"))
        bad, tl = FC.ts_problems(sc, tracks, exp_start, res["E_dur"])
        il = FC.il_problems(sc, titles)
        for a_rel, (title, pr) in bad.items():
            log(f"  ! Zeitstempel von „{title}“: " + "; ".join(pr) + " – wird korrigiert …")
        for a_rel, txt in il.items():
            log(f"  ! Verzahnung: {txt} – Datei wird neu zusammengefügt …")
        if bad or il:
            def fail(why):
                for a_rel, (title, pr) in bad.items():
                    problems.append(f"Zeitstempel von „{title}“: " + "; ".join(pr) + f" – {why}")
                for a_rel, txt in il.items():
                    problems.append(f"Verzahnung: {txt} – {why}. {FC.HANG}")
            need = FC.space_needed(final)
            if shutil.disk_usage(os.path.dirname(os.path.abspath(final))).free < need:
                fail(f"Korrektur nicht möglich, zu wenig freier Speicher ({need / 1e9:.1f} GB nötig)")
            else:
                tmp = final[:-4] + ".neu.mkv"
                try:
                    FC.remux(final, tmp, {a_rel: exp_start for a_rel in bad},
                             lambda f: P(0.15 + 0.15 * f, "Datei wird neu zusammengefügt"), video_info["duration"],
                             sep_audio=list(il))
                    sc2 = FC.scan(tmp)
                    bad2, tl2 = FC.ts_problems(sc2, tracks, exp_start, res["E_dur"])
                    il2 = FC.il_problems(sc2, titles)
                    moved = [x for x in FC.shifted(sc, sc2) if not any(f"Tonspur {r + 1} " in x for r in bad)]
                    if bad2 or il2 or moved:
                        for x in moved:
                            problems.append("Neu zusammenfügen: " + x)
                        os.remove(tmp)
                        bad, il = bad2, il2
                        fail("Korrektur hat nicht geholfen")
                    else:
                        os.replace(tmp, final)
                        info = ff.probe(final)
                        tl = tl2
                        if bad:
                            lines.append("Zeitstempel korrigiert: " + ", ".join(f"„{t}“" for t, _ in bad.values()) +
                                         " – jetzt lückenlos.")
                        if il:
                            lines.append("Spuren neu verzahnt – jetzt liegen alle Tonspuren richtig beim Bild.")
                        il = {}
                except ff.Cancelled:
                    raise
                except Exception as e:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                    fail(f"Korrektur fehlgeschlagen: {e}")
        lines += tl
        if sc["video"] and not any("Verzahnung" in x or "verzahnt" in x for x in problems + lines) and not il:
            lines.append(f"Spuren richtig verzahnt: alle {len(info['audio'])} Tonspur(en) liegen in der Datei "
                         f"beim passenden Bild.")
    else:
        for path, lang3, title in audio_files:
            bad, tl = FC.ts_problems(FC.scan(path), [(0, title)], 0.0, res["E_dur"])
            for a_rel, (t, pr) in bad.items():
                problems.append(f"Zeitstempel von „{t}“: " + "; ".join(pr))
            lines += tl
    xo = ff.read_all_mono(final, 0, A.AN_SR, expected_dur=res["E_dur"],
                          progress=lambda f: P(0.3 + 0.5 * f, "Neue Tonspur wird eingelesen"))
    dur = len(xo) / A.AN_SR
    if abs(dur - res["E_dur"]) > 0.25:
        problems.append(f"Neue Tonspur ist {ff.fmt_time(dur)} lang, der Film {ff.fmt_time(res['E_dur'])}")
    else:
        lines.append(f"Länge der neuen Tonspur stimmt ({ff.fmt_time(dur)}).")
    # überall Ton, wo welcher sein muss?
    envO = _envelope(xo)
    eE, eG = res.get("envE"), res.get("envG")
    if eE is not None and eG is not None and len(envO):
        exp = np.full(len(envO), -120.0, np.float32)
        for sg in segs:
            i0, i1 = max(0, int(sg["a"] * ENV_HZ)), min(len(envO), int(sg["b"] * ENV_HZ))
            if i1 <= i0 or sg["src"] == "sil":
                continue
            idx = np.arange(i0, i1)
            if sg["src"] == "de":
                j = idx + int(round(sg["d"] * ENV_HZ))
                ok = (j >= 0) & (j < len(eG))
                exp[idx[ok]] = eG[j[ok]]
            else:
                ok = idx < len(eE)
                exp[idx[ok]] = eE[idx[ok]] + sg.get("gain", 0.0)
        bad = (exp > -45) & (envO < exp - 20)
        quiet = CK._runs(bad, int(2 * ENV_HZ))
        for i0, i1 in quiet[:10]:
            problems.append(f"Stumm oder viel zu leise: {ff.fmt_time(i0 / ENV_HZ)}–{ff.fmt_time(i1 / ENV_HZ)}")
        if not quiet:
            lines.append("Überall Ton, wo Ton sein muss.")
    # Maximale Genauigkeit: fertige Datei jede Sekunde gegen die Quellen nachmessen
    x8e, x8g = res.get("x8e"), res.get("x8g")
    if job.max_precision and x8e is not None and x8g is not None:
        P(0.82, "Fertige Datei wird nachgemessen")
        sr8 = A.AN_SR
        vals = []
        for sg in segs:
            if sg["src"] not in ("de", "en") or sg["b"] - sg["a"] < 2.4:
                continue
            src = x8g if sg["src"] == "de" else x8e
            d_ = sg["d"] if sg["src"] == "de" else 0.0
            for t in np.arange(sg["a"] + 1.1, sg["b"] - 1.1 + 1e-9, 1.0):
                n = int(2 * sr8)
                i0 = int(round((t - 1) * sr8))
                m = int(0.02 * sr8)
                j0 = int(round((t - 1 + d_) * sr8)) - m
                if i0 < 0 or j0 < 0 or i0 + n > len(xo) or j0 + n + 2 * m > len(src):
                    continue
                e_ = xo[i0:i0 + n]
                if np.abs(e_).max() < 1e-4:
                    continue
                got = TC.measure(e_, src[j0:j0 + n + 2 * m], sr8)
                if got is not None and not (2 <= got[0] <= 2 * m - 2):
                    got = None                      # Treffer am Rand des Suchbereichs: unsicher
                if got is not None and got[1] > 7:
                    vals.append(abs(got[0] - m) / sr8 * 1000)
                    if vals[-1] > 2:
                        ff.dbg(f"[Nachmessen] fertige Datei bei {ff.fmt_time(t)} ({sg['src']}): "
                               f"{vals[-1]:.2f} ms, Güte {got[1]:.1f}")
        if vals:
            va = np.array(vals)
            res["final_prec"] = dict(n=len(va), med=float(np.median(va)), p95=float(np.percentile(va, 95)),
                                     max=float(va.max()))
            txt = (f"Fertige Datei jede Sekunde nachgemessen: {len(va)} Stellen, Abweichung im Median "
                   f"{np.median(va):.2f} ms, 95 % unter {np.percentile(va, 95):.2f} ms.")
            if np.percentile(va, 95) > 2.0:
                problems.append(txt + " Das ist mehr als erwartet – bitte anhören.")
            else:
                lines.append(txt)
    # Inhalt und Synchronität an Stichproben
    FE, FG = res.get("FE16"), res.get("FG16")
    if FE is not None and FG is not None:
        FOf = A.fine_feat(A.features(xo))
        del xo
        FEf, FGf = A.fine_feat(FE.astype(np.float32)), A.fine_feat(FG.astype(np.float32))
        cand = [sg for sg in segs if sg["src"] in ("de", "en") and sg["b"] - sg["a"] >= 3.0]
        if len(cand) > 40 and not job.max_precision:
            cand = [cand[int(i)] for i in np.linspace(0, len(cand) - 1, 40)]
        n_ok, worst, bad_c, bad_s, n_quiet = 0, 0, [], [], 0

        def src_level(sg, m):
            """Pegel der Quelle um m (dB, Median über 2 s) – stille Stellen taugen nicht als Stichprobe."""
            env = eG if sg["src"] == "de" else eE
            if env is None:
                return 0.0
            sh = sg["d"] if sg["src"] == "de" else 0.0
            i0, i1 = int((m - 1.0 + sh) * ENV_HZ), int((m + 1.0 + sh) * ENV_HZ)
            v = env[max(0, i0):max(0, min(len(env), i1))]
            return float(np.median(v)) if len(v) else -120.0

        def probe(sg, m):
            x0 = int(round((m - 1.0 - A.FRAME_T0) * A.FPS))
            xs = np.arange(max(0, x0), min(FOf.shape[1], x0 + 200))
            S = FGf if sg["src"] == "de" else FEf
            dd = int(round(sg["d"] * A.FPS)) if sg["src"] == "de" else 0
            vals = []
            for k in range(-8, 9):
                gs = xs + dd + k
                ok = (gs >= 0) & (gs < S.shape[1])
                vals.append(float((FOf[:, xs[ok]] * S[:, gs[ok]]).sum(0).mean()) if ok.sum() > 100 else -1.0)
            return int(np.argmax(vals)) - 8, max(vals)

        for sg in cand:
            # Stichproben-Stellen: Mitte zuerst, dann weitere über das Stück verteilt; stille Stellen überspringen
            ms = [(sg["a"] + sg["b"]) / 2] + list(np.linspace(sg["a"] + 1.2, sg["b"] - 1.2, 5))
            ms = [m for m in ms if sg["a"] + 1.0 <= m <= sg["b"] - 1.0] or [(sg["a"] + sg["b"]) / 2]
            loud = [m for m in ms if src_level(sg, m) > -45.0]
            if not loud:
                n_quiet += 1          # Stück ist (fast) still: Inhalt nicht prüfbar, kein Fehler
                continue
            res_ = None
            for m in loud[:3]:        # eine unpassende Stelle an einer zweiten bestätigen lassen
                k, v = probe(sg, m)
                if v >= 0.5 and abs(k) <= 1:
                    res_ = ("ok", m, k)
                    break
                if res_ is None:
                    res_ = ("c", m, k) if v < 0.5 else ("s", m, k)
            kind_, m, k = res_
            if kind_ == "c":
                bad_c.append(m)
            elif kind_ == "s":
                bad_s.append((m, k * 10))
            else:
                n_ok += 1
                worst = max(worst, abs(k) * 10)
        for m in bad_c[:5]:
            problems.append(f"Inhalt passt nicht zur Schnittliste bei {ff.fmt_time(m)}")
        for m, ms in bad_s[:5]:
            problems.append(f"Versatz von {ms:+d} ms bei {ff.fmt_time(m)}")
        if cand and n_quiet == len(cand):
            lines.append("Inhalt und Synchronität nicht prüfbar – an den Stichproben ist es überall still.")
        elif cand and not bad_c and not bad_s:
            lines.append(f"Inhalt und Synchronität an {len(cand) - n_quiet} Stichproben geprüft – alles passt "
                         f"(Abweichung ≤ {max(worst, 10)} ms, Messraster 10 ms)"
                         + (f"; {n_quiet} stille(s) Stück(e) nicht prüfbar." if n_quiet else "."))
    ok = not problems
    for ln in lines:
        log("  ✓ " + ln)
    for pr in problems:
        log("  ✗ " + pr)
    return dict(ok=ok, lines=lines, problems=problems)


# ---------------------------------------------------------------------------
# Referenz-Ton nur mit Beweis
# ---------------------------------------------------------------------------
PREFER = dict(   # je Empfindlichkeit: kurze Lücken ohne Beweis schließen, Schwellen für Bild/Ton
    normal=dict(short=0.25, video=0.60, audio=0.35),
    tolerant=dict(short=1.00, video=0.50, audio=0.20))


def _quiet_cut(res, lo, hi, d1, d2, pref):
    """Leiseste Stelle zwischen lo und hi für einen Sprung Deutsch(d1) -> Deutsch(d2)."""
    eG = res.get("envG")
    if eG is None or not len(eG) or hi - lo < 0.1:
        return pref
    ts = np.arange(lo, hi, 1 / ENV_HZ)
    i1 = np.clip(((ts + d1) * ENV_HZ).astype(int), 0, len(eG) - 1)
    i2 = np.clip(((ts + d2) * ENV_HZ).astype(int), 0, len(eG) - 1)
    cost = np.maximum(eG[i1], eG[i2]) + np.abs(ts - pref) * 2.0      # leise + nah an der gemessenen Stelle
    return float(ts[int(np.argmin(cost))])


def _prefer_de(job, res, segs, log):
    """Ohne TV-Aufnahme: Referenz-Ton zwischen zwei deutschen Abschnitten nur behalten, wenn wirklich etwas fehlt.
    Zeigt das Bild (oder deutlich der Ton), dass die Szene in der deutschen Fassung vorhanden ist, bleibt der
    deutsche Ton – der Sprung im Versatz wird in eine leise Stelle gelegt. Sehr kurze Lücken (z. B. durch
    schwankende Geschwindigkeit) werden immer so geschlossen."""
    if not res.get("edit_mode") or len(segs) < 3:
        return segs
    cfg = PREFER.get(job.sensitivity, PREFER["normal"])
    ctx = CK.Ctx(res)
    ext = max(0.3, float(job.speech_ext_s))
    out = [dict(x) for x in segs]
    rescued, kept = [], 0
    i = 1
    while i < len(out) - 1:
        p_, s_, n_ = out[i - 1], out[i], out[i + 1]
        if s_["src"] != "en" or p_["src"] != "de" or n_["src"] != "de" or s_.get("check") is not None:
            i += 1
            continue
        a, b = s_["a"], s_["b"]
        L = b - a
        cands = []
        for side, nb in (("l", p_), ("r", n_)):
            # Gegenprobe: Fehlt das Stück wirklich, zeigt die deutsche Spur bei diesem Versatz das, was in der
            # Referenz direkt danach (links) bzw. davor (rechts) kommt. Beweis nur, wenn „vorhanden“ klar besser passt.
            ga, gb, gd = (b, b + L, nb["d"] - L) if side == "l" else (a - L, a, nb["d"] + L)
            vm = vm0 = am = am0 = None
            if ctx.video:
                vm, vm0 = ctx.video_sim(a, b, nb["d"]), ctx.video_sim(ga, gb, gd)
            am, am0 = ctx.audio_sim(a, b, nb["d"]), ctx.audio_sim(ga, gb, gd)
            raw = (vm, vm0, am, am0)               # echte Messwerte (für die Lern-Daten)
            if vm is not None and vm0 is not None and vm < vm0 + 0.10:
                vm = None if vm >= cfg["video"] else vm        # kein Beweis (Bild davor/danach zu ähnlich)
                vm = -1.0 if vm is None else vm
            if am is not None and am0 is not None and am < am0 + 0.10:
                am = -1.0
            cands.append((side, nb, vm, am, raw))
        why, pick = None, None
        if L <= cfg["short"]:
            why, pick = f"kurze Lücke ({L * 1000:.0f} ms)", max(cands, key=lambda c: (c[2] or -1, c[3] or -1))
        else:
            vs = [c for c in cands if c[2] is not None and c[2] >= cfg["video"]]
            if vs:
                pick = max(vs, key=lambda c: c[2])
                why = f"Szene im Bild vorhanden ({pick[2] * 100:.0f} %)"
            elif not any(c[2] is not None for c in cands):      # kein Bild: nur bei deutlichem Ton (mit Gegenprobe)
                as_ = [c for c in cands if c[3] is not None and c[3] >= cfg["audio"]]
                if as_ and (job.sensitivity == "tolerant" or L <= 3.0):
                    pick = max(as_, key=lambda c: c[3])
                    why = f"Ton passt ({pick[3] * 100:.0f} %)"
        ff.dbg(f"[Beweis] Referenz {ff.fmt_time(a)}–{ff.fmt_time(b)} ({L:.2f} s): " +
               "; ".join(f"{c[0]} Bild {c[2] if c[2] is None else round(c[2], 2)} Ton "
                         f"{c[3] if c[3] is None else round(c[3], 2)}" for c in cands) +
               (f" → Deutsch ({why})" if pick else " → Referenz bleibt"))
        rd = lambda v: None if v is None else round(float(v), 3)      # noqa: E731
        ev = dict(L=round(L, 3))
        for c in cands:      # Bild/Ton bei diesem Versatz und bei der Gegenprobe („fehlt wirklich“)
            ev.update({f"v{c[0]}": rd(c[4][0]), f"v{c[0]}_gegen": rd(c[4][1]),
                       f"a{c[0]}": rd(c[4][2]), f"a{c[0]}_gegen": rd(c[4][3])})
        if pick is None:
            s_["ev"] = ev                    # Messwerte merken (für die Lern-Daten)
            kept += 1
            i += 1
            continue
        # links bzw. rechts weiterlaufen lassen; der Sprung zum anderen Versatz kommt an eine leise Stelle
        lo, hi = max(p_["a"] + 0.3, a - ext), min(n_["b"] - 0.3, b + ext)
        t = _quiet_cut(res, lo, hi, p_["d"], n_["d"], b if pick[0] == "l" else a)
        p_["b"] = t
        n_["a"] = t
        n_["xf"] = 0.06
        n_.pop("kind_in", None)
        n_["rescue_at"] = t              # nur zur Anzeige im Kontrollfenster
        if s_.get("err"):
            s_["err"]["action"] = "deutscher Ton behalten (" + why + ")"
        del out[i]
        rescued.append((a, b, why))
        n_["rescue_ev"] = dict(ev, at=round(t, 3))
    if rescued:
        tot = sum(b - a for a, b, _ in rescued)
        log(f"Referenz-Ton vermieden: {len(rescued)} Stelle(n), zusammen {tot:.1f} s – der deutsche Ton ist dort "
            f"vorhanden (Empfindlichkeit: {job.sensitivity}).")
        for a, b, why in rescued[:20]:
            log(f"  {ff.fmt_time(a)} ({(b - a) * 1000:.0f} ms): {why}")
        if len(rescued) > 20:
            log(f"  … und {len(rescued) - 20} weitere")
    res["rescued"] = [dict(a=a, b=b, why=w) for a, b, w in rescued]
    return out


# ---------------------------------------------------------------------------
# Gründliche Übergangsprüfung
# ---------------------------------------------------------------------------
TC_MAX = 10.0      # so weit (s) wird an jedem Übergang geprüft
TC_STEP = 0.4      # Schrittweite
_CTX_CACHE = {}


def _tc_ctx(res):
    k = id(res)
    if k not in _CTX_CACHE:
        _CTX_CACHE.clear()
        _CTX_CACHE[k] = CK.Ctx(res)
    return _CTX_CACHE[k]


def _tc_proof(res, t0, t1, d, d_other):
    """Läuft in t0..t1 die Szene in der anzupassenden Fassung (Versatz d) weiter?
    Gegenprobe: Fehlt das Stück wirklich, zeigt die anzupassende Fassung dort, was in der Referenz bei
    Versatz d_other liegt. -> True (weiter), False (fehlt), None (unklar)"""
    vE, vG = res.get("vE"), res.get("vG")
    if vE is not None and vG is not None:
        ts = np.arange(t0, t1, 0.2)
        if len(ts) < 2:
            return None
        s1 = vE.sim(vG, ts, ts + d)
        s0 = vE.sim(vG, ts + d - d_other, ts + d)
        ok = np.isfinite(s1) & np.isfinite(s0)
        if ok.sum() < 2:
            return None
        m1, m0 = float(np.median(s1[ok])), float(np.median(s0[ok]))
        if m1 >= 0.6 and m1 >= m0 + 0.1:
            return True
        if m1 < 0.45 or m0 >= m1 + 0.1:
            return False
        return None
    ctx = _tc_ctx(res)                       # kein Bild: mit dem Ton prüfen (1-s-Fenster)
    a = ctx.audio_sim(t0 - 0.3, t1 + 0.3, d)
    a0 = ctx.audio_sim(t0 - 0.3 + d - d_other, t1 + 0.3 + d - d_other, d_other)
    if a is None:
        return None
    if a >= 0.35 and (a0 is None or a >= a0 + 0.1):
        return True
    if a < 0.1:
        return False
    return None


def _tc_scan(res, t, lim, d, d_other, forward):
    """Von t aus (vorwärts oder rückwärts) prüfen, wie weit die Szene in der anzupassenden Fassung weiterläuft.
    -> (sicher bis e_true, erste klar andere Szene e_false oder None, Anfangsbefund)"""
    e, e_true, e_false, first = 0.0, 0.0, None, "leer"
    while e + TC_STEP <= lim + 1e-9:
        a, b = (t + e, t + e + TC_STEP) if forward else (t - e - TC_STEP, t - e)
        r = _tc_proof(res, a, b, d, d_other)
        if first == "leer":
            first = r
        if r is False:
            e_false = e
            break
        e += TC_STEP
        if r is True:
            e_true = e
    return e_true, e_false, first


def _tc_cut(res, lo, hi, forward):
    """Bildschnitt im Bereich lo..hi – vorwärts der früheste, rückwärts der späteste."""
    vE = res.get("vE")
    cuts = getattr(vE, "cuts", None) if vE is not None else None
    if cuts is None or not len(cuts):
        return None
    c = [float(x) for x in cuts if lo <= x <= hi]
    if not c:
        return None
    return min(c) if forward else max(c)


def _transition_check(job, res, segs, log, dyn):
    """Jeden Wechsel anzupassende Fassung ↔ Referenz gründlich prüfen: Läuft die Szene in der anzupassenden
    Fassung über den Wechsel hinaus weiter, bleibt ihr Ton, bis das Bild das Ende zeigt (bis zu 10 s)."""
    out = [dict(x) for x in segs]
    moved, unsure, total = [], [], 0
    i = 1
    while i < len(out):
        L, R = out[i - 1], out[i]
        pair = (L["src"], R["src"])
        en_ = R if pair == ("de", "en") else L
        if pair not in (("de", "en"), ("en", "de")) or L.get("check") is not None or R.get("check") is not None \
                or en_.get("glitch") or en_.get("bridge") or en_.get("err") or en_["b"] - en_["a"] < 1.0:
            # nur eingefügte Szenen prüfen – Fehler-Füllstücke und Brücken sind bewusst so gesetzt
            i += 1
            continue
        total += 1
        t = R["a"]
        if pair == ("de", "en"):                 # Deutsch → Referenz: läuft Deutsch nach t weiter?
            de, en, fw = L, R, True
            other = next((x for x in out[i + 1:] if x["src"] == "de"), None)
            lim = min(TC_MAX, en["b"] - t)
        else:                                     # Referenz → Deutsch: begann Deutsch schon vor t?
            en, de, fw = L, R, False
            other = next((x for x in reversed(out[:i - 1]) if x["src"] == "de"), None)
            lim = min(TC_MAX, t - en["a"])
        d_other = other["d"] if other is not None else de["d"]
        e_true, e_false, first = _tc_scan(res, t, lim, de["d"], d_other, fw)
        sg = 1 if fw else -1
        if e_true == 0.0:
            if first is None and _lev_at(res, t - (0 if fw else 0.5), de["d"]) > -35:
                unsure.append(t)
                en["tc_unsure"] = True
        else:
            sure = t + sg * e_true                         # bis hier sicher dieselbe Szene
            stop = t + sg * (e_false if e_false is not None else lim)
            reach = sure + sg * 3.0                       # unklare Strecke höchstens 3 s mitnehmen
            far = min(stop, reach) if fw else max(stop, reach)
            whole = (en["b"] - 0.3) if fw else (en["a"] + 0.3)
            cut = _tc_cut(res, min(sure, far), max(sure, far), fw)
            if cut is not None:
                nt, how = cut, "Bildschnitt"
            else:
                nt = _quiet_cut(res, min(sure, sure - sg * 0.3), max(sure, sure - sg * 0.3), de["d"], de["d"], sure)
                how = "leise Stelle"
            if (fw and nt >= whole) or (not fw and nt <= whole):
                nt, how = (en["b"], "ganzes Stück") if fw else (en["a"], "ganzes Stück")
            r0, r1 = min(t, nt), max(t, nt)
            de_sp = _speech_in(res, "de", r0, r1, de["d"])
            en_sp = _speech_in(res, "en", r0, r1)
            if de_sp is False and en_sp is True:
                # dort spricht nur die Referenz (z. B. Satz läuft über den Bildschnitt) – Satz nicht abschneiden
                ff.dbg(f"[Übergang] {ff.fmt_time(t)}: Szene vorhanden, aber dort spricht nur die Referenz – "
                       "Wechsel bleibt (Satz wird nicht abgeschnitten)")
            elif abs(nt - t) > 0.05 and (nt > t) == fw:
                if fw:
                    de["b"] = en["a"] = nt
                else:
                    en["b"] = de["a"] = nt
                de["tc_moved"] = round(nt - t, 2)
                moved.append((t, nt - t, how))
        out = [x for x in out if x["b"] - x["a"] > 1e-6]      # nur durch die Prüfung leer gewordene Stücke
        i += 1
    # gleiche Nachbarn zusammenfassen (Referenz-Stück ganz verschwunden)
    merged = []
    for x in out:
        if merged and merged[-1]["src"] == x["src"] == "de" and abs(merged[-1]["d"] - x["d"]) < 1e-6:
            merged[-1]["b"] = x["b"]
            continue
        merged.append(x)
    for t, dt, how in moved:
        ff.dbg(f"[Übergang] {ff.fmt_time(t)}: Szene läuft in der anzupassenden Fassung weiter – Wechsel um "
               f"{dt:+.2f} s verlegt ({how})")
    for t in unsure:
        ff.dbg(f"[Übergang] {ff.fmt_time(t)}: unklar – anzupassende Spur ist hier hörbar, Bild nicht eindeutig")
    if total:
        log(f"Übergangsprüfung: {total} Übergänge geprüft, {len(moved)} verlegt "
            f"(zusammen {sum(abs(d) for _, d, _ in moved):.1f} s mehr {AN(job)})"
            + (f", {len(unsure)} unklar – im Kontrollfenster markiert" if unsure else "") + ".")
    if unsure:
        dyn.append(f"{len(unsure)} Übergang/Übergänge unklar (Bild nicht eindeutig, {AN(job)} hörbar) – bitte im "
                   "Kontrollfenster anhören.")
    return merged


def _speech_in(res, which, t0, t1, d=None):
    """Wird in t0..t1 gesprochen? (Spracherkennung um die Übergänge) -> True/False, None = nicht untersucht."""
    win, masks = res.get("speech_win") or {}, res.get("masks") or {}
    covered = False
    for wid, w in win.items():
        if w.get("which") != which or wid not in masks:
            continue
        if d is not None and "d" in w and abs(w["d"] - d) > 0.05:
            continue
        if w["t0"] > t0 + 0.05 or w["t1"] < t1 - 0.05:
            continue
        covered = True
        if any(s_ < t1 and e_ > t0 for s_, e_ in masks[wid]):
            return True
    return False if covered else None


def _lev_at(res, t, d):
    eG = res.get("envG")
    if eG is None or not len(eG):
        return -120.0
    i = int((t + d) * ENV_HZ)
    return float(np.max(eG[max(0, i - 3):i + 4])) if 0 <= i < len(eG) else -120.0


def build_segments(job, res, SR, log):
    """Grund-Schnittliste + Prüfpunkte -> fertige Schnittliste. Gibt (segs, wechselnde Hinweise) zurück."""
    dyn = []
    segs = CK.apply_checks(res["base"], res.get("checks", []))
    if res.get("masks") is not None:
        segs = _speech_transitions(job, res, segs, log, None, dyn)
    segs = _transition_check(job, res, segs, log, dyn)
    segs = _finalize(segs, res, SR, job.xfade_ms, job.extra_gain_db, job.loudness)
    _video_verify(res, segs, dyn, log)
    if job.loudness:
        CK.level_fix(res, segs, log)         # Pegelsprünge an den Übergängen ausgleichen
    CK.level_jumps(res, segs, dyn)
    return segs, dyn


def _frame_info(job, ea, da, en_info, de_info, res):
    """Wo die Standbilder für das Prüf-Fenster herkommen (Datei + Zeitumrechnung)."""
    fi = dict(ratio=float(res["ratio"]), en_video=None, en_off=0.0, de_video=None, de_off=0.0, de_map=res.get("warp"))
    if job.video_path:
        try:
            if ff.probe(job.video_path)["video"]:
                fi["en_video"] = job.video_path
        except Exception as e:      # noqa: BLE001
            ff.dbg(f"[Hinweis] pipeline:2051 ignoriert: {e}")
    elif en_info["video"]:
        fi["en_video"], fi["en_off"] = job.en_path, ea["start_time"] - en_info["start_time"]
    if de_info["video"]:
        fi["de_video"], fi["de_off"] = job.de_path, da["start_time"] - de_info["start_time"]
    return fi


# ---------------------------------------------------------------------------
# Projekt (gespeicherte Analyse)
# ---------------------------------------------------------------------------
PROJECT_VERSION = 1
SEG_KEYS = ("src", "a", "b", "d", "key", "gain", "xf", "glitch", "bridge", "reorder", "keep_short", "err", "soft_in",
            "run", "pid", "bid", "moved_in", "moved_out", "vmatch", "video_bad", "check", "level_jump", "fc_skip",
            "fc_dup_m", "manual", "gain_manual", "orig_d", "flag")


class JobPaused(ff.Cancelled):
    """Kontrollfenster: „Speichern und später weitermachen“ – Projekt mit dem Bearbeitungsstand ist gespeichert."""

    def __init__(self, path):
        super().__init__(path)
        self.path = path


def _fileinfo(path):
    try:
        st = os.stat(path)
        return dict(path=path, size=st.st_size, mtime=int(st.st_mtime))
    except OSError:
        return dict(path=path)


def save_project(path, job, res, segs, warns):
    import json
    jd = asdict(job)
    jd["deepl_key"] = ""
    jd["project_file"] = ""
    plan = [{k: p.get(k) for k in ("start", "end", "d", "d_fine", "ncc", "n_anchor", "d_spread_ms", "cut_in",
                                    "cut_out", "reorder", "kind_in", "pid", "extra", "cut_video_ms")}
            for p in res["plan"]]
    data = dict(version=PROJECT_VERSION, program="DubSync", created=time.strftime("%Y-%m-%d %H:%M:%S"),
                job=jd, sources=dict(en=_fileinfo(job.en_path), de=_fileinfo(job.de_path)),
                ratio=[res["ratio"].numerator, res["ratio"].denominator], tempo_name=res.get("tempo_name"),
                E_dur=res["E_dur"], G_dur=res["G_dur"], match_frac=res.get("match_frac"),
                plan=plan, errors=res.get("errors", []), transitions=res.get("transitions", []),
                segs=[{k: s_[k] for k in SEG_KEYS if k in s_} for s_ in segs], warns=warns,
                base=[{k: s_[k] for k in SEG_KEYS if k in s_} for s_ in (res.get("base") or [])] or None,
                checks=res.get("checks", []), edit_mode=bool(res.get("edit_mode")),
                ampel=res.get("ampel"), different=res.get("different") or [],
                warp=res["warp"].to_json() if res.get("warp") is not None else None, tempo=res.get("tempo"),
                tempo_curve=res.get("tempo_curve"), tempo_conf=res.get("tempo_conf"), G0_dur=res.get("G0_dur"),
                keep_pitch_auto=getattr(job, "_keep_pitch", None), confidence=res.get("confidence"),
                precision=res.get("precision"))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, default=float)


def load_project(path, job, log, warns):
    import json
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if data.get("version") != PROJECT_VERSION:
        raise RuntimeError("Projektdatei stammt aus einer anderen Programmversion.")
    for k, cur in (("en", job.en_path), ("de", job.de_path)):
        old = data["sources"].get(k, {})
        now = _fileinfo(cur)
        if old.get("size") and now.get("size") and old["size"] != now["size"]:
            raise RuntimeError(f"Die Datei {os.path.basename(cur)} hat sich seit der Analyse geändert – "
                               "bitte neu analysieren.")
    res = dict(plan=data["plan"], ratio=Fraction(*data["ratio"]), tempo_name=data.get("tempo_name", ""),
               E_dur=data["E_dur"], G_dur=data["G_dur"], match_frac=data.get("match_frac", 1.0),
               errors=data.get("errors", []), transitions=data.get("transitions", []), speech_win={}, chunks=[],
               base=data.get("base"), checks=data.get("checks") or [], edit_mode=data.get("edit_mode", False),
               different=data.get("different") or [],
               warp=WP.TimeMap.from_json(data["warp"]) if data.get("warp") else None, tempo=data.get("tempo"),
               tempo_curve=data.get("tempo_curve"), tempo_conf=data.get("tempo_conf"), G0_dur=data.get("G0_dur"),
               confidence=data.get("confidence"), precision=data.get("precision"))
    if data.get("keep_pitch_auto") is not None:
        job._keep_pitch = bool(data["keep_pitch_auto"])
    warns += [w for w in data.get("warns", []) if w not in warns]
    log(f"Projekt geladen ({data.get('created', '?')}): Analyse wird übernommen.")
    return res, data["segs"]


def fix_edited(segs, res, job):
    """Nach Handänderungen: Lücken/Überlappungen schließen, fehlende Pegel und Überblendungen ergänzen."""
    diffs, glob = _loud_diffs(res)
    out = []
    for s_ in sorted((dict(x) for x in segs if x["b"] - x["a"] > 1e-4), key=lambda x: x["a"]):
        if out:
            s_["a"] = out[-1]["b"]
            if s_["b"] <= s_["a"] + 1e-4:
                continue
        out.append(s_)
    if out:
        out[0]["a"] = 0.0
        out[-1]["b"] = max(out[-1]["b"], res["E_dur"])
    for i, s_ in enumerate(out):
        s_.setdefault("xf", job.xfade_ms / 1000)
        if i == 0:
            s_["xf"] = 0.0
        if "gain" not in s_ or (s_.get("edited_src") and not s_.get("gain_manual")):
            if s_["src"] == "en":          # wie _finalize: Pegelausgleich der Referenz an diese Fassung
                g = seg_gain(res, out, i) if job.loudness else 0.0
                s_["gain"] = g + job.extra_gain_db
            else:
                s_["gain"] = 0.0
        if s_["src"] == "de" and "d" not in s_:
            raise ValueError("deutsches Stück ohne Versatz")
    for i in range(1, len(out)):              # Überblendung höchstens 90 % des kürzeren Nachbarn
        lim = min(out[i - 1]["b"] - out[i - 1]["a"], out[i]["b"] - out[i]["a"])
        out[i]["xf"] = max(0.0, min(out[i]["xf"], lim * 0.9))
    return out


def merge_trivial(segs, tol):
    """Übergänge ohne hörbaren Unterschied entfernen: gleiche Quelle, gleicher Versatz (bis tol s), gleiche
    Lautstärke, keine Prüfstelle – sonst blieben „Übergänge, an denen nichts passiert“."""
    out, n = [], 0
    for s_ in segs:
        p = out[-1] if out else None
        if p is not None and p["src"] == s_["src"] and not p.get("glitch") and not s_.get("glitch") \
                and p.get("check") is None and s_.get("check") is None and p.get("fc_skip") == s_.get("fc_skip") \
                and abs(p.get("gain", 0.0) - s_.get("gain", 0.0)) < 0.05 and bool(p.get("reorder")) == \
                bool(s_.get("reorder")) and (s_["src"] != "de" or abs(p["d"] - s_["d"]) <= tol):
            p["b"] = s_["b"]
            n += 1
            continue
        out.append(dict(s_))
    return out, n


def _to_samples(segs, SR):
    for s_ in segs:
        s_["n0"] = int(round(s_["a"] * SR))
        s_["n1"] = int(round(s_["b"] * SR))
        if s_["src"] == "de":
            s_["src0"] = int(round((s_["a"] + s_["d"]) * SR))
        else:
            s_["src0"] = s_["n0"]
    return segs


# ---------------------------------------------------------------------------
# Untertitel der anzupassenden Fassung auf die Referenz übertragen
# ---------------------------------------------------------------------------
def _export_parts(job, res, segs, en_info, de_info, ea, da, video_info, stem, log, warns, P):
    """Schnittlisten (EDL + OTIO) und auf Wunsch Einzeldateien; dazu die Fanedit-Schnittliste."""
    from . import export as EX
    vinfo = video_info or (en_info if en_info.get("video") else None)
    ref_path = vinfo["path"] if vinfo else job.en_path
    ref_off = ea["start_time"] - (vinfo or en_info)["start_time"]
    adj_off = da["start_time"] - de_info["start_time"]
    fps = EX.fps_of(vinfo or en_info)
    labels = (RN(job), AN(job))
    ratio = res["ratio"]
    made = []
    warped = res.get("warp") is not None
    adj_time = (lambda x: WP.de_raw(res, x) + adj_off) if warped else None
    wfile = (getattr(job, "_warp_files", {}) or {}).get(da["rel"]) if warped else None
    if job.parts_mode != "none":
        parts = EX.parts_result(segs, ref_path, ref_off, job.de_path, adj_off, ratio, labels, adj_time=adj_time,
                                adj_audio=wfile if job.parts_mode in ("exact", "fast") else None)
        edl = os.path.join(job.out_dir, f"{stem}.Schnittliste.edl")
        otio = os.path.join(job.out_dir, f"{stem}.Schnittliste.otio")
        EX.write_edl(edl, stem, parts, fps)
        EX.write_otio(otio, stem, parts, fps)
        made += [edl, otio]
        log(f"Schnittliste: {len(parts)} Teile → {os.path.basename(edl)}, {os.path.basename(otio)}")
        if job.parts_mode in ("exact", "fast"):
            folder = os.path.join(job.out_dir, f"{stem}_Teile")
            tracks = {ref_path: ea["rel"] if ref_path == job.en_path else 0, job.de_path: da["rel"]}
            files = EX.export_clips(parts, folder, job.parts_mode, tracks, progress=lambda f: P(0.1 + 0.8 * f))
            log(f"Einzeldateien: {len(files)} Teile in {folder}"
                + (" (schnell: nur an Schlüsselbildern genau)" if job.parts_mode == "fast" else " (bildgenau)"))
    if job.fanedit:
        if not de_info.get("video") and not vinfo:
            warns.append("Fanedit-Schnittliste: keine Videodatei vorhanden.")
        else:
            fa = None
            if wfile:       # schwankendes Tempo: entzerrte Tonspur als eigene Datei (läuft im Takt der Liste)
                fa = os.path.join(job.out_dir, f"{stem}.Fanedit-Ton.flac")
                ff.run([ff.FFMPEG, "-v", "error", "-y", "-i", wfile, "-c:a", "flac", "-sample_fmt", "s32",
                        "-bits_per_raw_sample", "24", fa])
                made.append(fa)
                log(f"Fanedit: entzerrte Tonspur → {os.path.basename(fa)}")
            fparts, faudio = EX.parts_fanedit(segs, ref_path, ref_off, job.de_path, adj_off, ratio,
                                              res.get("G_dur"), labels, adj_time=adj_time, adj_audio=fa)
            edl = os.path.join(job.out_dir, f"{stem}.Fanedit.edl")
            otio = os.path.join(job.out_dir, f"{stem}.Fanedit.otio")
            EX.write_edl(edl, stem + " (Fanedit)", fparts, fps, faudio)
            EX.write_otio(otio, stem + " (Fanedit)", fparts, fps, faudio)
            made += [edl, otio]
            n_ref = sum(1 for p in fparts if p["kind"] == "ref")
            log(f"Fanedit-Schnittliste: {len(fparts)} Teile ({n_ref} mit Bild der Referenz, {len(fparts) - n_ref} "
                f"nur in {AN(job)}) → {os.path.basename(edl)}, {os.path.basename(otio)}")
    if warped and made:
        log("Hinweis: Das Tempo der anzupassenden Fassung schwankt. In den Schnittlisten laufen ihre Teile mit dem "
            "mittleren Tempo des jeweiligen Teils (in der EDL im Original-Tempo) – das Bild kann darin leicht "
            "wandern. Der Ton der Einzeldateien und der Fanedit-Ton sind exakt entzerrt.")
    elif abs(float(ratio) - 1) > 1e-6 and made:
        log(f"Hinweis: Tempo-Unterschied (Faktor {float(ratio):.6f}) steht nur in den .otio-Dateien; in der EDL "
            "laufen die Teile der anzupassenden Fassung im Original-Tempo.")
    P(1.0)
    return made


def map_adj_cues(cues, segs, ratio, de_off, to_g=None):
    """cues in Zeit der anzupassenden DATEI -> Zeit der Referenz-Spur (nur deutsche Stücke).
    to_g: Tonspur-Zeit -> Analyse-Zeit (bei schwankendem Tempo), sonst mal ratio."""
    r = float(ratio)
    to_g = to_g or (lambda t: t * r)
    out = []
    for a, b, txt in cues:
        ga, gb = float(to_g(a - de_off)), float(to_g(b - de_off))
        pieces = []
        for s_ in segs:
            if s_["src"] != "de":
                continue
            lo, hi = s_["a"] + s_["d"], s_["b"] + s_["d"]
            x0, x1 = max(ga, lo), min(gb, hi)
            if x1 - x0 > 0.05:
                pieces.append((x0 - s_["d"], x1 - s_["d"]))
        if not pieces:
            continue
        pieces.sort()
        merged = [list(pieces[0])]
        for p0, p1 in pieces[1:]:
            if p0 - merged[-1][1] < 0.3:
                merged[-1][1] = max(merged[-1][1], p1)
            else:
                merged.append([p0, p1])
        for p0, p1 in merged:
            if p1 - p0 >= 0.3:
                out.append((p0, p1, txt))
    out.sort()
    return out


def _disk_check(job, en_info, dur, fmt, C, SR, bitrate, log, ask, n_tracks, ea=None, da=None, review=False):
    spec = O.FORMATS[fmt]
    if spec["codec"] == "flac":
        audio = SR * C * 3 * dur * 0.65
    elif spec["codec"].startswith("pcm"):
        audio = SR * C * 3 * dur
    else:
        br = int(str(bitrate or "640k").rstrip("k")) * 1000
        audio = br / 8 * dur
    audio *= n_tracks
    need = audio * 2 + 300e6
    # Kopien der beiden Tonspuren (die großen Dateien werden nur einmal gelesen)
    for a_ in (ea, da):
        if a_:
            need += (a_.get("bit_rate") or 1_536_000) / 8 * dur
    if review:              # Vorschau im Kontrollfenster: 3 Spuren Stereo, 24 kHz, 16 Bit
        need += dur * 24000 * 2 * 2 * 3
    if job.mux_mkv:
        vp = job.video_path or job.en_path
        try:
            need += os.path.getsize(vp)
        except OSError:
            pass
    os.makedirs(job.out_dir, exist_ok=True)
    free = shutil.disk_usage(job.out_dir).free
    ff.dbg(f"[Speicher] benötigt ca. {need / 1e9:.2f} GB, frei {free / 1e9:.2f} GB im Zielordner")
    if free < need:
        msg = (f"Im Zielordner sind nur {free / 1e9:.1f} GB frei, benötigt werden voraussichtlich etwa "
               f"{need / 1e9:.1f} GB (fertige Datei, Zwischendateien und Vorschau im Kontrollfenster).")
        if ask is None or not ask(msg + "\n\nTrotzdem starten?"):
            raise RuntimeError(msg + " Bitte Platz schaffen oder einen anderen Zielordner wählen.")


def _run_job(job, log, progress, dbg_lines, t_start, ask=None, review=None):
    from_project = bool(job.project_file)
    job._keep_pitch = None
    job._warp_files = {}
    job._force_tempo = False
    fan = bool(job.fancut)
    if fan:     # Fan-Cut: Schnitte liegen auf Bildgrenzen, nicht in Sprechpausen; nur MKV
        job.speech_cuts = False
        job.parts_mode, job.fanedit, job.mux_mkv = "none", False, False
        job.fmt = O.SAME_AS_GERMAN         # Tonspuren bleiben im Format der Hauptfassung
        job.video_match = True
    want_speech = bool(job.speech_cuts) and not from_project
    want_subs = job.subs_mode == "auto" and not same_lang(job)
    want_review = bool(job.review and review)
    want_parts = job.parts_mode != "none" or job.fanedit
    if fan:
        tail = ["fcprep", "fcvideo", "fcaudio", "fcmux", "verify"]
        keys = (["probe"] if from_project else ["probe", "en", "de", "vid", "offs", "fine", "errs", "check",
                                                 "fcdup"]) + \
            (["subs"] if want_subs else []) + (["review"] if want_review else []) + tail
    elif from_project:
        keys = ["probe"] + (["subs"] if want_subs else []) + (["review"] if want_review else []) + \
            ["build"] + (["mux"] if job.mux_mkv else []) + (["parts"] if want_parts else []) + ["verify"]
    else:
        keys = ["probe", "en", "de"] + (["vid"] if job.video_match else []) + ["offs", "fine"] + \
            ["errs", "check"] + \
            (["speech"] if want_speech else []) + (["subs"] if want_subs else []) + \
            (["review"] if want_review else []) + ["build"] + (["mux"] if job.mux_mkv else []) + \
            (["parts"] if want_parts else []) + ["verify"]
    T = Tracker(progress, keys, {"en": f"Referenz-Spur ({RN(job)}) einlesen",
                                 "de": f"Anzupassende Spur ({AN(job)}) einlesen, Tempo prüfen"} if not fan else
                {"en": "Ergänzung einlesen", "de": "Hauptfassung einlesen, Tempo prüfen",
                 "offs": "Fehlende Szenen suchen (beide Richtungen)"})
    T.begin("probe", "Dateien werden untersucht")
    ff.dbg(f"[Auftrag] {asdict(job) | {'deepl_key': '***' if job.deepl_key else ''}}")
    ff.dbg(f"[System] ffmpeg: {ff.FFMPEG}, soxr: {ff.has_soxr()}, CPU-Threads: {os.cpu_count()}")
    warns = []
    en_info = ff.probe(job.en_path)
    de_info = ff.probe(job.de_path)
    job._fps_hint = _fps_ratio(en_info, de_info)
    if job.en_track >= len(en_info["audio"]) or job.de_track >= len(de_info["audio"]):
        raise RuntimeError("Gewählte Tonspur existiert nicht.")
    ea = en_info["audio"][job.en_track]
    if fan and not from_project:
        # Fan-Cut: Szenen mit der Spur der Hauptfassung suchen, die dieselbe Sprache hat wie die Ergänzung (gleicher
        # Dialog = viel sicherer). Der Schnitt gilt danach für alle Spuren der Hauptfassung (eine Zeitachse).
        from .fancut import _lang_match
        same = [a for a in de_info["audio"] if _lang_match(a["lang"], ea["lang"])]
        cur = de_info["audio"][job.de_track]
        if same and not _lang_match(cur["lang"], ea["lang"]):
            same.sort(key=lambda a: (-a["channels"], a["rel"]))
            job.de_track = same[0]["rel"]
            log(f"Fan-Cut: Szenensuche mit Tonspur {job.de_track + 1} der Hauptfassung ({ea['lang']}, gleiche "
                f"Sprache wie die Ergänzung). Der Schnitt gilt danach für alle Tonspuren.")
        elif not same:
            log(f"Fan-Cut: Die Hauptfassung hat keine Tonspur in der Sprache der Ergänzung ({ea['lang']}) – die "
                "Szenen werden über Musik und Geräusche gesucht (unsicherer).")
            warns.append("Fan-Cut: keine Tonspur gleicher Sprache in der Hauptfassung – Zuordnung über Musik/Geräusche, "
                         "bitte im Kontrollfenster besonders genau prüfen.")
    da = de_info["audio"][job.de_track]
    if fan and not from_project:
        from .fancut import preflight
        preflight(job, de_info, log, warns, ask)
    extra = [de_info["audio"][x] for x in job.extra_tracks
             if 0 <= x < len(de_info["audio"]) and x != job.de_track]
    if job.ts_gapfill:
        job._en_ts = "mpegts" in en_info.get("format_name", "")
        job._de_ts = "mpegts" in de_info.get("format_name", "")
        if job._en_ts or job._de_ts:
            log("TV-Aufnahme (MPEG-TS) erkannt: Lücken im Datenstrom werden anhand der Zeitstempel "
                "in der richtigen Länge aufgefüllt.")
    job._vid_ok = False
    job._vfp = None
    if job.video_match and not from_project:
        vref_info = en_info if en_info["video"] else (ff.probe(job.video_path) if job.video_path else None)
        if vref_info and vref_info["video"] and de_info["video"]:
            job._vid_ok = True
            job._vref_path, job._vref_info, job._de_info = vref_info["path"], vref_info, de_info
            job._ea_off = ea["start_time"] - en_info["start_time"] if vref_info is en_info else 0.0
            job._da_off = da["start_time"] - de_info["start_time"]
        else:
            log("Bildabgleich nicht möglich (eine der Dateien hat kein Video) – es wird nur der Ton verglichen.")
    log(f"Referenz ({RN(job)}): {ff.describe_audio(ea)}")
    log(f"Anzupassen ({AN(job)}): {ff.describe_audio(da)}")
    for x in extra:
        log(f"Zusätzlich anzupassen: {ff.describe_audio(x)}")

    fmt = O.resolve_format(job.fmt, da)
    spec = O.FORMATS[fmt]
    C = pick_channels(job, da, ea, spec, warns)
    layout = O.LAYOUTS[C]
    for who, x in ((AN(job), da), (RN(job), ea)):
        if not fan and getattr(job, "upmix", True) and pseudo_note(int(x["channels"]), C):
            log(f"{who}: {ff.describe_audio(x)} – wird auf {layout} hochgerechnet (Pseudo-{layout}).")
    SR = job.sample_rate or (48000 if da["sample_rate"] >= 48000 or ea["sample_rate"] >= 48000 else 44100)
    if spec.get("srs") and SR not in spec["srs"]:
        SR = 48000 if 48000 in spec["srs"] else spec["srs"][-1]
    same = job.fmt == O.SAME_AS_GERMAN and da["codec"] in ("ac3", "eac3", "dts", "aac", "opus", "mp3") \
        and C <= int(da["channels"])
    bitrate = job.bitrate or O.default_bitrate(fmt, C, da, same)
    log(f"Ziel: {fmt}, {layout}, {SR} Hz" + (f", {bitrate}" if bitrate else ""))
    if da["codec"] == "truehd" or "MA" in (da.get("profile") or "") or "X" in (da.get("profile") or ""):
        warns.append("Die anzupassende Quelle ist ein HD-/Objekt-Format (TrueHD/Atmos/DTS-HD/DTS:X). "
                     "Es wird als PCM verarbeitet; Atmos-/DTS:X-Objektdaten können nicht erhalten werden.")
    _disk_check(job, en_info, ea["duration"] or en_info["duration"], fmt, C, SR, bitrate, log, ask, 1 + len(extra),
                ea=ea, da=da, review=want_review)
    stem = out_stem(job)
    os.makedirs(job.out_dir, exist_ok=True)

    # Zwischenordner gleich zu Beginn: dort landen auch die Kopien der Tonspuren
    tmp = os.path.join(job.out_dir, f"_{stem}_tmp")
    os.makedirs(tmp, exist_ok=True)
    job._tmp = tmp

    # --- Analyse ---------------------------------------------------------
    if from_project:
        res, segs = load_project(job.project_file, job, log, warns)
        _to_samples(segs, SR)
        if res.get("warp") is not None:
            _warp_audio(job, res, [da] + extra, SR, T, log)
    else:
        res = _analyze(job, ea, da, log, T)
        if res.get("warp") is not None:
            _warp_audio(job, res, [da] + extra, SR, T, log)
        slope = _fine(job, ea, da, res, SR, layout, C, log, T, want_speech, want_subs)
        if abs(slope) > 4e-6 and job.tempo_auto and res.get("warp") is None:
            s_ = 1 + slope
            newr = Fraction(float(res["ratio"]) / s_).limit_denominator(20000)
            log(f"Leichte Tempoabweichung erkannt ({slope * 1e6:+.1f} ppm) – Analyse wird mit Faktor "
                f"{float(newr):.7f} wiederholt.")
            res = _analyze(job, ea, da, log, T, forced_ratio=newr)
            res["tempo_name"] = f"individuell ({float(newr):.6f})"
            slope = _fine(job, ea, da, res, SR, layout, C, log, T, want_speech, want_subs)
        if res.get("warp") is None and res.get("tempo") is None and job.tempo_auto and \
                not getattr(job, "_de_ts", False) and _wobbles(res["plan"]):
            log("Der Versatz zwischen Referenz und anzupassender Spur schwankt hin und her (Gleichlauf, z. B. VHS) – "
                "Analyse wird mit Tempo-Kurve wiederholt.")
            job._force_tempo = True
            res = _analyze(job, ea, da, log, T)
            if res.get("warp") is not None:
                _warp_audio(job, res, [da] + extra, SR, T, log)
            slope = _fine(job, ea, da, res, SR, layout, C, log, T, want_speech, want_subs)
        if abs(slope) > 4e-6:
            warns.append(f"Restliche Tempoabweichung von {slope * 1e6:+.1f} ppm (≈ "
                         f"{abs(slope) * res['E_dur'] * 1000:.0f} ms über den Film).")
        for p in res["plan"]:
            if p["n_anchor"] == 0:
                warns.append(f"Bereich ab {ff.fmt_time(p['start'])}: Feinabgleich nicht möglich, "
                             "Genauigkeit nur ±10 ms.")
        _detect_errors(job, ea, da, res, SR, layout, C, log, T, warns)
        base = _segments_sec(res, job.err_mode)
        T.begin("check", "Ton und Bild werden gegengeprüft")
        base = _prefer_de(job, res, base, log)
        checks = CK.find_checks(job, res, base, log, AN(job), RN(job))
        res["base"], res["checks"] = base, checks
        if checks:
            log(f"Prüfrunde: {len(checks)} Prüfpunkt(e) – " + ", ".join(
                f"{c['title']} ({ff.fmt_time(c['a'])})" for c in checks[:6]) + (" …" if len(checks) > 6 else ""))
        else:
            log("Prüfrunde: alles eindeutig, keine Prüfpunkte.")
        if want_speech:
            _speech_masks(job, res, log, T, warns)
    if not from_project:
        segs, dyn = build_segments(job, res, SR, log)
        if job.max_precision:
            _precision_pass(job, res, segs, SR, log, T)
        segs, n_m = merge_trivial(segs, 0.00005 if job.max_precision else 0.00025)
        if n_m:
            _to_samples(segs, SR)
            ff.dbg(f"[Schnittliste] {n_m} Übergang/Übergänge ohne Unterschied zusammengefasst")
        if fan:
            from . import fancut as FC
            T.begin("fcdup", "Doppelte und sehr kurze Einsätze werden gesucht")
            segs = FC.check_inserts(job, res, segs, en_info, de_info, ea, da, log, warns, T)
    else:                     # Projekt: gespeicherte Schnittliste unverändert übernehmen
        dyn = []

    def ins_list():
        return [s_ for s_ in segs if s_["src"] == "en" and not s_.get("glitch") and not s_.get("fc_skip")]

    # --- Plausibilität ------------------------------------------------------
    share = sum(s_["b"] - s_["a"] for s_ in ins_list()) / max(1.0, res["E_dur"])
    mf = res.get("match_frac", 1.0)
    ff.dbg(f"[Prüfung] Anteil Referenz-Ton {share * 100:.1f} %, zugeordnete Abschnitte {mf * 100:.0f} %")
    if not from_project:       # bei Projekten steht der Hinweis schon in den übernommenen Hinweisen
        res["different"] = CK.very_different(job, res, segs, en_info, de_info)
    if res.get("different") and not from_project:
        msg_d = ("Die beiden Fassungen sind sehr verschieden: " + ", ".join(res["different"]) +
                 ". Bitte die markierten Stellen besonders genau prüfen.")
        warns.append(msg_d)
        log("Achtung: " + msg_d)
    if (share > 0.2 or mf < 0.5) and not fan:     # Fan-Cut: viele Einsätze sind dort gewollt (eigene Prüfung)
        res["plaus"] = True
        msg = (f"Auffällig: {share * 100:.0f} % der neuen Spur wären Ton der Referenz ({RN(job)}), "
               f"nur {mf * 100:.0f} % der Abschnitte wurden in der anzupassenden Spur gefunden.\n"
               "Vielleicht ist die falsche Datei, Folge oder Tonspur gewählt.")
        warns.append(msg.replace("\n", " "))
        if ask is not None and not ask(msg + "\n\nTrotzdem fortfahren?"):
            raise ff.Cancelled()

    # --- Ausgabe vorbereiten --------------------------------------------
    video_info = None
    if job.mux_mkv:
        vp = job.video_path or job.en_path
        video_info = en_info if vp == job.en_path else ff.probe(vp)
        if not video_info["video"]:
            warns.append("Die Videoquelle enthält kein Video – es wird nur die Tonspur ausgegeben.")
            video_info = None
    if video_info is not None and video_info["path"] == job.en_path:
        eng_off = ea["start_time"] - video_info["start_time"]
    else:
        eng_off = 0.0

    # --- Prüfen vor dem Schreiben ------------------------------------------
    if want_review:
        T.begin("review", "Übergänge werden für die Kontrolle vorbereitet")
        _fetch_boundary_audio(job, ea, da, res, segs, SR, layout, C, T)
        T.update(1.0, "Warte auf Bestätigung im Prüf-Fenster")
        state = dict(dyn=dyn)

        def rebuild():
            sg, dy = build_segments(job, res, SR, lambda m: None)
            state["dyn"] = dy
            return sg
        col, why = CK.traffic_light(res, segs, res.get("checks", []))
        edited = review(dict(job=job, res=res, segs=segs, rn=RN(job), an=AN(job), SR=SR,
                             checks=res.get("checks", []), rebuild=rebuild if res.get("base") is not None else None,
                             frames=_frame_info(job, ea, da, en_info, de_info, res),
                             ampel=(col, why), different=res.get("different") or [],
                             edit_mode=bool(res.get("edit_mode")),
                             ea=ea, da=da, tmp=tmp,
                             video=dict(path=job.en_path if en_info["video"] else None,
                                        off=ea["start_time"] - en_info["start_time"]),
                             video_m=dict(path=job.de_path, off=da["start_time"] - de_info["start_time"])
                             if fan and de_info["video"] else None))
        if edited is None:
            raise ff.Cancelled()
        if isinstance(edited, dict) and edited.get("pause"):
            # Bearbeitungsstand speichern und den Auftrag hier beenden – später per „Projekt laden“ weitermachen
            segs_p = fix_edited(edited["segs"], res, job)
            pj = job.project_file if from_project and job.project_file else \
                os.path.join(job.out_dir, f"{stem}.dubsync.json")
            save_project(pj, job, res, segs_p, warns)
            log(f"Bearbeitungsstand gespeichert: {pj} – später über „Datei → Projekt laden“ weitermachen.")
            shutil.rmtree(tmp, ignore_errors=True)
            raise JobPaused(pj)
        dyn = state["dyn"]
        try:                                  # Lern-Daten (nur lokal): Vorschlag gegen Ergebnis, nur Zahlen
            LR.save_record(LR.build_record(job, res, segs, edited, res.get("checks")))
        except Exception as e:      # noqa: BLE001
            ff.dbg(f"[Lernen] Datensatz nicht gespeichert: {e}")
        segs = _to_samples(fix_edited(edited, res, job), SR)
        ff.dbg("[Prüfung] Schnittliste nach Kontrolle übernommen: " +
               ", ".join(f"{s_['src']} {s_['a']:.3f}-{s_['b']:.3f}" for s_ in segs))
    inserts = ins_list()
    log(f"{len(inserts)} Stelle(n) mit Ton der Referenz ({RN(job)}), insgesamt "
        f"{sum((s_['n1'] - s_['n0']) for s_ in inserts) / SR:.1f} s.")
    for s_ in inserts:
        log(f"  {RN(job)} {ff.fmt_time(s_['a'])} – {ff.fmt_time(s_['b'])} "
            f"({(s_['n1'] - s_['n0']) / SR:.3f} s, Pegel {s_['gain']:+.1f} dB)")
    if job.save_project and not from_project:
        try:
            pj = os.path.join(job.out_dir, f"{stem}.dubsync.json")
            save_project(pj, job, res, segs, warns)
            log(f"Analyse gespeichert: {os.path.basename(pj)} (über „Projekt laden“ wiederverwendbar)")
        except Exception as e:
            ff.dbg(f"[Projekt] Speichern fehlgeschlagen: {e}")

    # --- Untertitel -----------------------------------------------------------
    sub_sets = []   # [(cues in Zeit der Referenz-Spur, sprache3, titel, forced)]
    if job.subs_mode == "auto" and same_lang(job) and inserts:
        log("Gleiche Sprache in beiden Fassungen – keine automatischen Forced-Untertitel nötig.")
    if job.subs_mode != "none" and inserts and not (job.subs_mode == "auto" and same_lang(job)):
        try:
            if job.subs_mode == "auto":
                if not res.get("speech_win"):
                    _fetch_insert_audio(job, ea, res, segs, SR, layout, C, T)
                for lang, cues in _auto_subs(job, res, segs, log, T, warns).items():
                    if cues:
                        sub_sets.append((cues, TR.BY_CODE[lang][2],
                                         f"Forced – {TR.lang_name(lang)} (automatisch)", True))
            else:
                if job.subs_mode == "track":
                    src = video_info or (ff.probe(job.video_path) if job.video_path else en_info)
                    sinfo = src["subs"][job.subs_track]
                    sub_lang = sinfo["lang"] if sinfo["lang"] != "und" else TR.iso3(job.adj_lang)
                    cues = O.extract_sub_track(src["path"], job.subs_track, tmp)
                else:
                    sub_lang = TR.iso3(job.adj_lang)
                    cues = O.parse_srt(O.read_text_file(job.subs_file))
                fc = O.forced_cues(cues, [(s_["a"], s_["b"]) for s_ in inserts], eng_off)
                if fc:
                    sub_sets.append((fc, sub_lang, f"Forced (Stellen in {RN(job)})", True))
                else:
                    warns.append("Für die eingefügten Stellen wurden keine passenden Untertitel gefunden.")
        except ff.Cancelled:
            raise
        except Exception as e:
            warns.append(f"Untertitel konnten nicht erstellt werden: {e}")
    if job.adj_subs_mode != "none":
        try:
            if job.adj_subs_mode == "track":
                sinfo = de_info["subs"][job.adj_subs_track]
                cues = O.extract_sub_track(job.de_path, job.adj_subs_track, tmp)
                lang3 = sinfo["lang"] if sinfo["lang"] != "und" else TR.iso3(job.adj_lang)
            else:
                cues = O.parse_srt(O.read_text_file(job.adj_subs_file))
                lang3 = TR.iso3(job.adj_lang)
            de_off = da["start_time"] - de_info["start_time"]
            mc = map_adj_cues(cues, segs, res["ratio"], de_off,
                              (lambda t: WP.de_from_raw(res, t)) if res.get("warp") is not None else None)
            if mc:
                sub_sets.append((mc, lang3, f"{AN(job)} (angepasst)", False))
                log(f"Untertitel der anzupassenden Fassung übertragen: {len(mc)} von {len(cues)} Zeilen.")
            else:
                warns.append("Die Untertitel der anzupassenden Fassung passten an keiner Stelle.")
        except Exception as e:
            warns.append(f"Untertitel der anzupassenden Fassung konnten nicht übertragen werden: {e}")
    sub_files = []
    for n, (cues, lang3, title, forced) in enumerate(sub_sets):
        if video_info:
            pth = os.path.join(tmp, f"subs_{n}.srt")
            O.write_srt(cues, pth)
        else:
            pth = os.path.join(job.out_dir, f"{stem}.{'forced.' if forced else ''}{lang3}.srt")
            O.write_srt([(a + eng_off, b + eng_off, t) for a, b, t in cues], pth)
        sub_files.append((pth, lang3, title, forced))
        log(f"Untertitel „{title}“: {len(cues)} Zeilen.")
    n_forced = sum(len(c) for c, _, _, f in sub_sets if f)
    if fan:
        return _run_fancut(job, res, segs, en_info, de_info, ea, da, log, warns, T, stem, tmp,
                           [(c, l3, t) for c, l3, t, f in sub_sets if f], ask, review, dyn, t_start, SR)

    prev_dir = os.path.join(job.out_dir, f"{stem}_Hoerproben") if job.previews else None
    if prev_dir and os.path.isdir(prev_dir):
        shutil.rmtree(prev_dir, ignore_errors=True)

    # --- Zusammenbau ------------------------------------------------------
    T.begin("build", "Encoder wird geprüft")
    delay = calibrate_delay(fmt, C, SR, bitrate, tmp, video_info is not None)
    if delay:
        log(f"Encoder-Verzögerung {delay} Samples ({delay / SR * 1000:.2f} ms) wird ausgeglichen.")
    total_s = segs[-1]["n1"] / SR
    tracks = [(da, track_title(job), TR.iso3(job.adj_lang))]
    if not job.track_title.strip() and getattr(job, "upmix", True):
        tracks[0] = (da, with_note(track_title(job), pseudo_note(int(da["channels"]), C)), tracks[0][2])
    for n, x in enumerate(extra, 2):
        tracks.append((x, (x.get("title") or f"{AN(job)} #{n}") + " (angepasst)",
                       x["lang"] if x["lang"] != "und" else TR.iso3(job.adj_lang)))
    audio_files = []
    prev_files = []
    n_out = 0
    for ti, (dx, title, lang3) in enumerate(tracks):
        Cx = C if ti == 0 or job.channels not in ("auto", "best") else pick_channels(job, dx, ea, spec)
        if ti and getattr(job, "upmix", True):
            title = with_note(title, pseudo_note(int(dx["channels"]), Cx))
        layx = O.LAYOUTS[Cx]
        brx = bitrate if Cx == C else (job.bitrate or O.default_bitrate(fmt, Cx, dx, same and Cx <= int(dx["channels"])))
        dl = delay if Cx == C else calibrate_delay(fmt, Cx, SR, brx, tmp, video_info is not None)
        out_x = os.path.join(tmp if video_info else job.out_dir,
                             f"{stem}.{spec['ext']}" if ti == 0 else f"{stem}.spur{ti + 1}.{spec['ext']}")
        wcmd = O.writer_cmd(fmt, Cx, SR, brx, out_x, lang=lang3, title=title)
        a_, b_ = ti / len(tracks), (ti + 1) / len(tracks)

        def prog_build(f, a_=a_, b_=b_, ti=ti):
            T.update(a_ + (b_ - a_) * f, (f"Spur {ti + 1}/{len(tracks)}: " if len(tracks) > 1 else "") +
                     f"{ff.fmt_time(f * total_s, ms=False)} von {ff.fmt_time(total_s, ms=False)} geschrieben")
        nx, pf = _assemble(job, ea, dx, res, segs, SR, layx, Cx, wcmd, prev_dir if ti == 0 else None,
                           prog_build, dl)
        if ti == 0:
            n_out, prev_files = nx, pf
        audio_files.append((out_x, lang3, title))
    log(f"Länge neue Spur: {ff.fmt_time(n_out / SR)} (Referenz: {ff.fmt_time(res['E_dur'])})")

    # --- Kapitel + MKV -----------------------------------------------------
    final = audio_files[0][0]
    if video_info:
        T.begin("mux", "Video, Ton und Untertitel werden zusammengefügt")
        chap = None
        if job.chapters and inserts:
            chs = [(c["start"] - video_info["start_time"], c["title"] or f"Kapitel {i + 1}")
                   for i, c in enumerate(video_info["chapters"])]
            if not chs:
                chs.append((0.0, "Anfang"))
            for n, s_ in enumerate(inserts, 1):
                chs.append((s_["a"] + eng_off, f"{RN(job)} eingefügt #{n} ({(s_['b'] - s_['a']):.1f} s)"))
                if s_["b"] < res["E_dur"] - 1:
                    chs.append((s_["b"] + eng_off, f"{AN(job)} weiter (nach #{n})"))
            chap = os.path.join(tmp, "chapters.txt")
            O.write_chapters(chap, chs, video_info["duration"])
        final = os.path.join(job.out_dir, f"{stem}.mkv")
        meta = dict(job.mkv_ids or ())
        if job.mkv_title.strip():
            meta["title"] = job.mkv_title.strip()
        O.WARN = lambda m: (log(m), warns.append(m))
        O.mux_mkv(video_info, audio_files, eng_off, final, job.keep_orig, job.default_audio, sub_files,
                  chap, progress=lambda f: T.update(f), meta=meta)
        T.update(1.0)
        log(f"Fertig: {final}")
        if job.audio_copy:            # „Beides“: Tonspur(en) zusätzlich als eigene Datei
            for pth, _, _ in audio_files:
                dst = os.path.join(job.out_dir, os.path.basename(pth))
                shutil.copy2(pth, dst)
                log(f"Tonspur zusätzlich gespeichert: {dst}")
    else:
        log("Fertig: " + ", ".join(os.path.basename(a[0]) for a in audio_files))

    # --- Teile und Schnittlisten -------------------------------------------
    if job.parts_mode != "none" or job.fanedit:
        T.begin("parts", "Schnittlisten werden geschrieben")
        try:
            _export_parts(job, res, segs, en_info, de_info, ea, da, video_info, stem, log, warns,
                          lambda f: T.update(f))
        except ff.Cancelled:
            raise
        except Exception as e:
            warns.append(f"Teile/Schnittlisten konnten nicht ausgegeben werden: {e}")
            log(f"Teile/Schnittlisten konnten nicht ausgegeben werden: {e}")
        T.update(1.0)

    # --- Kontrolle der fertigen Datei, unbenutzte Teile, Ampel ---------------
    T.begin("verify", "Fertige Datei wird eingelesen")
    log("Kontrolle der fertigen Datei:")
    try:
        fc = _verify_output(job, final, audio_files, video_info, len(sub_files), res, segs, log,
                            lambda f, txt="Fertige Datei wird geprüft": T.update(f, txt), eng_off)
    except ff.Cancelled:
        raise
    except Exception as e:
        fc = dict(ok=False, lines=[], problems=[f"Kontrolle nicht möglich: {e}"])
        log(f"  ✗ Kontrolle nicht möglich: {e}")
    res["final_check"] = fc
    if not fc["ok"]:
        warns.append("Kontrolle der fertigen Datei: " + "; ".join(fc["problems"]))
    T.update(1.0)
    CK.unused_report(res, segs, AN(job), warns)
    col, why = CK.traffic_light(res, segs, res.get("checks", []))
    res["ampel"] = (col, why)
    log(f"Ergebnis: {col.upper()} – {why}")

    # --- Bericht -------------------------------------------------------------
    warns = warns + [w_ for w_ in dyn if w_ not in warns]
    rep = os.path.join(job.out_dir, f"{stem}_Bericht.html")
    jd = asdict(job)
    jd["deepl_key"] = "***" if job.deepl_key else ""
    report.write(rep, dict(job=jd, rn=RN(job), an=AN(job), ea=ff.describe_audio(ea), da=ff.describe_audio(da),
                           fmt=fmt, layout=layout, sr=SR, bitrate=bitrate, res=res, segs=segs, warns=warns,
                           previews=prev_files, out=final, n_out=n_out, n_forced=n_forced,
                           secs=time.time() - t_start, report_dir=job.out_dir))
    shutil.rmtree(tmp, ignore_errors=True)
    for w_ in warns:
        log("Hinweis: " + w_)
    res["video_used"] = res.get("vE") is not None
    for k_ in ("FE16", "FG16", "vE", "vG", "bw2", "masks", "x8e", "x8g"):    # Speicher freigeben (Warteschlange)
        res.pop(k_, None)
    return dict(output=final, report=rep, warnings=warns, segments=segs, res=res, SR=SR, ampel=res["ampel"])


def _run_fancut(job, res, segs, en_info, de_info, ea, da, log, warns, T, stem, tmp, forced, ask, review, dyn,
                t_start, SR):
    from . import fancut as FC
    if not en_info["video"] or not de_info["video"]:
        raise RuntimeError("Für den Fan-Cut brauchen Hauptfassung und Ergänzung ein Video.")
    O.WARN = lambda m: (log(m), warns.append(m))
    try:                         # Platz: Bild der Hauptfassung zweimal (Stücke + fertige Datei) plus Puffer
        need = 2.2 * os.path.getsize(job.de_path) + 0.3 * os.path.getsize(job.en_path)
        free = shutil.disk_usage(job.out_dir).free
        if free < need:
            msg = (f"Im Zielordner sind nur {free / 1e9:.1f} GB frei, der Fan-Cut braucht etwa {need / 1e9:.1f} GB "
                   "(Zwischendateien und fertige Datei).")
            warns.append(msg)
            if ask is not None and not ask(msg + "\n\nTrotzdem fortfahren?"):
                raise ff.Cancelled()
    except OSError as e:
        ff.dbg(f"[Fan-Cut] Platz nicht prüfbar: {e}")
    r = FC.run(job, res, segs, en_info, de_info, ea, da, log, warns, T, stem, tmp, forced, ask, review)
    final = r["output"]
    T.begin("verify", "Fertige Datei wird eingelesen")
    log("Kontrolle der fertigen Datei:")
    try:
        fc = FC.verify_final(final, r, de_info, en_info, log, lambda f: T.update(f))
    except ff.Cancelled:
        raise
    except Exception as e:      # noqa: BLE001
        fc = dict(ok=False, lines=[], problems=[f"Kontrolle nicht möglich: {e}"])
        log(f"  ✗ Kontrolle nicht möglich: {e}")
    fc["lines"] = r["lines"] + fc["lines"]
    res["final_check"] = fc
    res["fancut"] = r["info"]
    if not fc["ok"]:
        warns.append("Kontrolle der fertigen Datei: " + "; ".join(fc["problems"]))
    col, why = CK.traffic_light(res, segs, res.get("checks", []))
    res["ampel"] = (col, why)
    log(f"Ergebnis: {col.upper()} – {why}")
    warns = warns + [w_ for w_ in dyn if w_ not in warns]
    rep = os.path.join(job.out_dir, f"{stem}_Bericht.html")
    jd = asdict(job)
    jd["deepl_key"] = "***" if job.deepl_key else ""
    report.write(rep, dict(job=jd, rn="Ergänzung", an="Hauptfassung", ea=ff.describe_audio(ea),
                           da=ff.describe_audio(da), fmt="wie Hauptfassung", layout="wie Hauptfassung", sr=SR,
                           bitrate="", res=res, segs=segs, warns=warns, previews=[], out=final,
                           n_out=int(r["info"]["total"] * SR), n_forced=0,
                           secs=time.time() - t_start, report_dir=job.out_dir))
    shutil.rmtree(tmp, ignore_errors=True)
    for w_ in warns:
        log("Hinweis: " + w_)
    res["video_used"] = True
    for k_ in ("FE16", "FG16", "vE", "vG", "bw2", "masks", "x8e", "x8g"):
        res.pop(k_, None)
    return dict(output=final, report=rep, warnings=warns, segments=segs, res=res, SR=SR, ampel=res["ampel"])
