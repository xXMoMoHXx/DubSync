"""Fan-Cut: die Hauptfassung komplett, dazu jede Szene, die ihr fehlt, aus der Ergänzung (Bild und Ton).

Rollen in der Analyse (wie beim Dubben): Referenz = Ergänzung, anzupassende Fassung = Hauptfassung. Die Analyse
liefert eine Schnittliste in der Zeit der Ergänzung: „de“-Stücke = Stellen der Hauptfassung, „en“-Stücke = Stellen,
die es nur in der Ergänzung gibt. Daraus entsteht hier der Plan in der Zeit der HAUPTFASSUNG:

    Hauptfassung von Anfang bis Ende (auch Szenen, die nur sie hat) + eingesetzte Stücke der Ergänzung.

Bild:
- Smart-Cut (Standard): die Hauptfassung wird zwischen Schlüsselbildern unverändert kopiert; neu kodiert werden nur
  die Stücke um die Schnittstellen und die eingesetzten Szenen – mit denselben Einstellungen wie die Hauptfassung
  (Codec, Profil, Auflösung, Bildrate, Halbbilder, Farbraum, HDR). Jedes Stück trägt seine Parameter-Sätze selbst
  (Annex B), so dass Player beim Wechsel richtig dekodieren.
- Komplett neu kodieren (Option oder automatischer Rückfall).
- Eingesetzte Szenen: Halbbilder/Pulldown, Tempo, Bildrate, Ausschnitt (automatisch oder von Hand), Ränder wie in
  der Hauptfassung, Farbe (automatisch angeglichen), SDR/HDR.
Danach wird die fertige Datei komplett dekodiert und Bild für Bild mit der Hauptfassung verglichen; bei Fehlern wird
das betroffene Stück neu kodiert bzw. auf „komplett neu kodieren“ zurückgefallen.
"""
import json
import os
import subprocess
from fractions import Fraction

import numpy as np

from . import ff
from . import warp as WP

SMART_CODECS = ("h264", "hevc")
TEXT_SUBS = ("subrip", "ass", "ssa", "mov_text", "webvtt", "text")
BITMAP_SUBS = ("hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle")
ENCODERS = {
    "x264": "H.264 (x264, beste Qualität)",
    "x265": "HEVC (x265, kleinere Datei)",
    "nvenc_h264": "H.264 über die Grafikkarte (NVENC, schnell)",
    "nvenc_hevc": "HEVC über die Grafikkarte (NVENC, schnell)",
}
DEINT = {"auto": "automatisch erkennen", "bwdif": "Halbbilder entflimmern", "ivtc": "Pulldown entfernen",
         "off": "nichts tun"}
FPSCONV = {"drop": "Bilder weglassen/doppeln (scharf)", "interp": "Zwischenbilder berechnen (flüssiger)"}


# ---------------------------------------------------------------------------
# Eigenschaften der Dateien
# ---------------------------------------------------------------------------
def _frac(s, default=None):
    try:
        if s in (None, "", "N/A", "0/0", "0:1", "0/1"):
            return default
        f = Fraction(str(s).replace(":", "/"))
        return f if f > 0 else default
    except (ValueError, ZeroDivisionError):
        return default


def probe_video(path):
    """Eigenschaften des ersten Videos (für passende Encoder-Einstellungen)."""
    p = ff.run([ff.FFPROBE, "-v", "error", "-select_streams", "V:0", "-show_streams", "-show_format",
                "-of", "json", path])
    d = json.loads(p.stdout)
    if not d.get("streams"):
        raise RuntimeError(f"{os.path.basename(path)} enthält kein Video.")
    s = d["streams"][0]
    fmt = d.get("format", {})
    fps = _frac(s.get("r_frame_rate")) or _frac(s.get("avg_frame_rate")) or Fraction(25)
    avg = _frac(s.get("avg_frame_rate")) or fps
    pf = s.get("pix_fmt", "yuv420p")
    v = dict(path=path, codec=s.get("codec_name", "?"), profile=s.get("profile", ""), level=s.get("level"),
             pix_fmt=pf, width=int(s.get("width", 0)), height=int(s.get("height", 0)),
             sar=_frac(s.get("sample_aspect_ratio"), Fraction(1)), fps=fps, avg_fps=avg,
             field_order=s.get("field_order", "progressive") or "progressive",
             color_range=s.get("color_range"), color_space=s.get("color_space"),
             color_trc=s.get("color_transfer"), color_primaries=s.get("color_primaries"),
             start=float(s.get("start_time", fmt.get("start_time", 0)) or 0),
             fstart=float(fmt.get("start_time", 0) or 0),
             duration=float(s.get("duration") or fmt.get("duration") or 0),
             bits=10 if ("10" in pf or "p010" in pf) else 12 if "12" in pf else 8,
             dovi=any(sd.get("side_data_type", "").startswith("DOVI") for sd in s.get("side_data_list", [])),
             hdr=None)
    v["hdr_trc"] = v["color_trc"] in ("smpte2084", "arib-std-b67")
    if v["hdr_trc"]:
        v["hdr"] = _hdr_meta(path)
    return v


def _hdr_meta(path):
    """Mastering-Display und Lichtwerte (HDR10) aus dem ersten Bild."""
    try:
        p = ff.run([ff.FFPROBE, "-v", "error", "-select_streams", "V:0", "-read_intervals", "%+#2",
                    "-show_frames", "-show_entries", "frame=side_data_list", "-of", "json", path])
        md = cl = None
        for fr in json.loads(p.stdout).get("frames", []):
            for sd in fr.get("side_data_list", []) or []:
                t = sd.get("side_data_type", "")
                if "Mastering display" in t and md is None:
                    def q(k, den=50000):
                        return int(round(float(Fraction(sd[k])) * den))
                    md = (f"G({q('green_x')},{q('green_y')})B({q('blue_x')},{q('blue_y')})R({q('red_x')},"
                          f"{q('red_y')})WP({q('white_point_x')},{q('white_point_y')})"
                          f"L({q('max_luminance', 10000)},{q('min_luminance', 10000)})")
                if "Content light" in t and cl is None:
                    cl = f"{int(sd.get('max_content', 0))},{int(sd.get('max_average', 0))}"
        return dict(master_display=md, max_cll=cl)
    except Exception as e:      # noqa: BLE001
        ff.dbg(f"[Fan-Cut] HDR-Daten nicht lesbar: {e}")
        return dict(master_display=None, max_cll=None)


def frame_table(path, progress=None):
    """Alle Videopakete: Zeitstempel (Darstellung) in Dekodier-Reihenfolge und Schlüsselbild-Kennung."""
    cmd = [ff.FFPROBE, "-v", "error", "-select_streams", "V:0", "-show_entries", "packet=pts_time,dts_time,flags",
           "-of", "csv=p=0", path]
    p = subprocess.run(cmd, capture_output=True, text=True, check=False, **ff._POPEN_KW)
    pts, key = [], []
    for ln in p.stdout.splitlines():
        parts = ln.split(",")
        if len(parts) < 3:
            continue
        try:
            t = float(parts[0]) if parts[0] not in ("N/A", "") else float(parts[1])
        except ValueError:
            continue
        pts.append(t)
        key.append("K" in parts[2])
    if not pts:
        raise RuntimeError("Zeitstempel des Videos nicht lesbar.")
    pts = np.array(pts)
    key = np.array(key)
    return pts, key


def gop_info(pts, key):
    """Je Schlüsselbild (Dekodier-Reihenfolge): (pts, kleinste pts der GOP inkl. vorlaufender Bilder)."""
    ki = np.flatnonzero(key)
    out = []
    for j, i in enumerate(ki):
        end = ki[j + 1] if j + 1 < len(ki) else len(pts)
        out.append((float(pts[i]), float(pts[i:end].min())))
    return out


def is_cfr(pts, fps):
    d = np.diff(np.sort(pts))
    if len(d) < 10:
        return True
    fd = 1 / float(fps)
    return float(np.percentile(np.abs(d - fd), 99)) < 0.35 * fd


def detect_pulldown(v, secs=8.0):
    """3:2-Pulldown (Film auf 29,97/59,94): in jedem 5er-Takt wiederholt sich ein oberes und ein unteres
    Halbbild. Rückgabe (Verhältnis oben, unten) wenn erkannt, sonst None."""
    fps = float(v["fps"])
    if not (29.5 < fps < 30.1 or 59.5 < fps < 60.1):
        return None
    W, H = 160, v["height"] - v["height"] % 2
    dur = v["duration"] or 600
    rt, rb = [], []
    for f in (0.2, 0.45, 0.7):
        p = subprocess.run([ff.FFMPEG, "-v", "error", "-nostdin", "-ss", f"{dur * f:.1f}", "-i", v["path"], "-map", "V:0",
                            "-t", str(secs), "-vf", f"scale={W}:{H}:flags=neighbor:interl=0,format=gray",
                            "-f", "rawvideo", "pipe:1"], capture_output=True, check=False, **ff._POPEN_KW)
        n = len(p.stdout) // (W * H)
        if n < 30:
            continue
        a = np.frombuffer(p.stdout[:n * W * H], np.uint8).reshape(n, H, W).astype(np.float32)
        top, bot = a[:, 0::2], a[:, 1::2]
        dt = np.abs(np.diff(top, axis=0)).mean((1, 2))
        db = np.abs(np.diff(bot, axis=0)).mean((1, 2))
        for d, out in ((dt, rt), (db, rb)):
            k = len(d) // 5 * 5
            if k < 25:
                continue
            ph = np.median(d[:k].reshape(-1, 5), axis=0)
            o = np.sort(ph)
            if o[2] > 0.5:                     # genug Bewegung zum Beurteilen
                out.append(o[0] / o[2])
    if len(rt) < 2 or len(rb) < 2:
        return None
    mt, mb = float(np.median(rt)), float(np.median(rb))
    return (mt, mb) if mt < 0.3 and mb < 0.3 else None


def measure_fields(v, sample_s=60):
    """Halbbilder/Pulldown messen (idet) an drei Stellen. Rückgabe 'progressive' | 'interlaced' | 'telecine'."""
    tot = dict(tff=0, bff=0, prog=0, und=0, rep=0, n=0)
    dur = v["duration"] or 600
    for f in (0.25, 0.5, 0.75):
        p = ff.run([ff.FFMPEG, "-hide_banner", "-nostdin", "-ss", f"{dur * f:.1f}", "-i", v["path"], "-map", "V:0",
                    "-t", str(sample_s / 3), "-vf", "idet", "-an", "-f", "null", "-"], check=False)
        for ln in p.stderr.splitlines():
            if "Multi frame detection" in ln:
                for k, key in (("TFF", "tff"), ("BFF", "bff"), ("Progressive", "prog"), ("Undetermined", "und")):
                    try:
                        tot[key] += int(ln.split(f"{k}:")[1].split()[0])
                    except (IndexError, ValueError):
                        pass
            if "Repeated Fields" in ln:
                try:
                    tot["rep"] += int(ln.split("Top:")[1].split()[0]) + int(ln.split("Bottom:")[1].split()[0])
                    tot["n"] += int(ln.split("Neither:")[1].split()[0])
                except (IndexError, ValueError):
                    pass
    tc = detect_pulldown(v)
    if tc:
        ff.dbg(f"[Fan-Cut] Halbbild-Prüfung {os.path.basename(v['path'])}: Pulldown (wiederholte Halbbilder im "
               f"5er-Takt, Verhältnis oben {tc[0]:.2f}, unten {tc[1]:.2f})")
        return "telecine"
    inter = tot["tff"] + tot["bff"]
    n = inter + tot["prog"] + 1e-9
    fi = inter / n
    fps = float(v["fps"])
    rep = tot["rep"] / (tot["rep"] + tot["n"] + 1e-9)
    if 29 < fps < 30.1 and (0.2 < fi < 0.6 or rep > 0.25):
        kind = "telecine"
    elif fi > 0.6 or (v["field_order"] in ("tt", "bb", "tb", "bt") and fi > 0.3):
        kind = "interlaced"
    else:
        kind = "progressive"
    ff.dbg(f"[Fan-Cut] Halbbild-Prüfung {os.path.basename(v['path'])}: {kind} (Halbbild-Anteil {fi:.2f}, "
           f"wiederholte Halbbilder {rep:.2f}, Kennzeichnung {v['field_order']})")
    return kind


# ---------------------------------------------------------------------------
# Plan in der Zeit der Hauptfassung
# ---------------------------------------------------------------------------
def build_plan(res, segs, m_v, m_pts, da, ea, keep_pitch, vfr=False):
    """Teile in Abspielreihenfolge: M-Teile (Zeitstempel der Hauptfassung, auf Bildgrenzen) und E-Teile
    (Zeitstempel der Ergänzung, mit Länge in Bildern und Tempo)."""
    fps = float(m_v["fps"])
    fd = 1.0 / fps
    frames = np.sort(m_pts)
    m_start, m_end = float(frames[0]), float(frames[-1] + fd)
    r = float(res["ratio"])
    tm = res.get("warp")

    def mabs(x):
        return float(WP.de_raw(res, x)) + da["start_time"]

    def snap(t):
        i = int(np.clip(np.searchsorted(frames, t - fd / 2), 0, len(frames)))
        return float(frames[i]) if i < len(frames) else m_end

    parts = []
    g = m_start

    def add_m(a, b):
        a, b = snap(a), snap(b)
        if b - a < fd / 2:
            return
        if parts and parts[-1]["src"] == "m" and abs(parts[-1]["b"] - a) < fd / 2:
            parts[-1]["b"] = b
        else:
            parts.append(dict(src="m", a=a, b=b))

    ss = [x for x in sorted(segs, key=lambda x: x["a"]) if x["b"] - x["a"] >= 1e-4 and not
          (x["src"] != "de" and x.get("glitch"))]      # Empfangsfehler-Flicken: Hauptfassung bleibt unverändert
    # nicht einzusetzende Stellen (doppelt / zu kurz) trennen Einsätze, werden aber selbst nicht verwendet
    last_de = None
    i = 0
    while i < len(ss):
        s = ss[i]
        if s["src"] == "de":
            me = mabs(s["b"] + s["d"])             # alles bis hier gehört zur Hauptfassung (auch nur dort Vorhandenes)
            last_de = s
            i += 1
            if me <= g + fd / 2:
                continue                       # schon verwendet (umgestellte/doppelte Stelle)
            add_m(g, max(g, me))
            g = snap(max(g, me))
            continue
        if s.get("fc_skip"):
            i += 1
            continue
        # Stelle(n) nur in der Ergänzung: an der aktuellen Stelle der Hauptfassung einsetzen
        j = i
        while j < len(ss) and ss[j]["src"] != "de" and not ss[j].get("fc_skip"):
            j += 1
        grp = ss[i:j]
        nxt = ss[j] if j < len(ss) and ss[j]["src"] == "de" else None
        i = j
        xa, xb = grp[0]["a"], grp[-1]["b"]
        d_prev = last_de["d"] if last_de else (nxt["d"] if nxt else 0.0)
        gx = xa + d_prev
        if tm is not None:
            sp = float(WP.de_raw(res, gx + 0.5) - WP.de_raw(res, gx - 0.5))
        else:
            sp = 1.0 / r
        # Anfang/Ende so verschieben, dass der Inhalt genau dort anschließt, wo die Hauptfassung (auf Bildgrenzen)
        # geschnitten ist – sonst springt der Inhalt an der Naht um bis zu ½ Bild
        if last_de is not None:
            dm = g - mabs(xa + last_de["d"])
            if abs(dm) <= fd:
                xa += dm / sp
        if nxt is not None:
            dm = g - mabs(xb + nxt["d"])
            if abs(dm) <= fd:
                xb += dm / sp
        e0 = xa + ea["start_time"]
        L = (xb - xa) * sp
        n = int(round(L * fps))
        if n < 1:
            continue
        mode = (tm.mode_at(gx) if tm is not None else ("stretch" if keep_pitch else "resample"))
        # Tempo bleibt exakt (sonst läuft der Ton in der Szene weg); die Länge wird auf ganze Bilder gerundet,
        # dafür wird ein Hauch mehr/weniger der Ergänzung genommen (höchstens ½ Bild)
        parts.append(dict(src="e", a=e0, b=e0 + n * fd / sp, n=n, speed=sp, mode=mode, at=g,
                          sil=all(x["src"] == "sil" for x in grp)))
    if g < m_end - fd / 2:
        add_m(g, m_end)
    # Zeitachse der Ausgabe
    T = 0.0
    for p in parts:
        if p["src"] == "m":
            if vfr:
                p["n"] = max(1, int(round((p["b"] - p["a"]) / fd)))
            else:
                p["n"] = int(np.sum((frames >= p["a"] - fd / 2) & (frames < p["b"] - fd / 2)))
        p["T0"] = T
        T += p["n"] * fd
        p["T1"] = T
    return parts


def out_time(parts, src, t):
    """Zeit in einer Quelle ('m': Zeitstempel der Hauptfassung, 'e': Ergänzung) -> Zeit der Ausgabe (oder None)."""
    for p in parts:
        if p["src"] != src:
            continue
        if p["a"] - 1e-6 <= t < p["b"] + 1e-6:
            if src == "m":
                return p["T0"] + (t - p["a"])
            return p["T0"] + (t - p["a"]) * p["speed"]
    return None


# ---------------------------------------------------------------------------
# Ton
# ---------------------------------------------------------------------------
class _PartWriter:
    """Ein Teil der Tonspur (want Samples inkl. Überblend-Rändern) blockweise: Anfang wird mit dem Ende des
    vorigen Teils überblendet, das eigene Ende für den nächsten Teil zurückgehalten."""

    def __init__(self, sink, want, h_in, h_out, pending, C):
        self.sink, self.want, self.h_in, self.h_out, self.pending, self.C = sink, want, h_in, h_out, pending, C
        self.pos = 0
        self.tail = np.zeros((2 * h_out, C), np.float32) if h_out else None
        self.up = ((np.arange(2 * h_in) + 0.5) / (2 * h_in)).astype(np.float32)[:, None] if h_in else None
        self.down = ((np.arange(2 * h_out) + 0.5) / (2 * h_out)).astype(np.float32)[::-1, None] if h_out else None

    def write(self, arr):
        arr = np.array(arr[:max(0, self.want - self.pos)], np.float32)
        n = len(arr)
        if not n:
            return
        p0 = self.pos
        if self.h_in and p0 < 2 * self.h_in:
            k1 = min(n, 2 * self.h_in - p0)
            arr[:k1] = arr[:k1] * self.up[p0:p0 + k1] + self.pending[p0:p0 + k1]
        t0 = self.want - 2 * self.h_out
        if self.h_out and p0 + n > t0:
            j = max(0, t0 - p0)
            seg = arr[j:]
            o = p0 + j - t0
            self.tail[o:o + len(seg)] = seg * self.down[o:o + len(seg)]
            arr = arr[:j]
        if len(arr):
            self.sink.write(arr)
        self.pos += n

    def close(self):
        if self.pos < self.want:
            blk = 1 << 16
            while self.pos < self.want:
                self.write(np.zeros((min(blk, self.want - self.pos), self.C), np.float32))
        return self.tail


def assemble_audio(parts, m_cmd, e_cmd, C, SR, sink, m_t0, e_t0, progress=None, xf=0.01):
    """Eine Tonspur: M-Teile aus m_cmd (PCM ab Zeitstempel m_t0), E-Teile aus e_cmd (ab e_t0), E-Teile im Tempo
    angepasst (Tonhöhe je nach Art). Überblendung (je xf s vor und nach jeder Naht). Schreibt in sink."""
    ms = ff.SeekStream(m_cmd, C, SR * 30, "Hauptfassung")
    es = ff.SeekStream(e_cmd, C, SR * 30, "Ergänzung") if any(p["src"] == "e" for p in parts) else None
    H = int(xf * SR)
    ns = [int(round(p["T1"] * SR)) - int(round(p["T0"] * SR)) for p in parts]
    hb = [min(H, ns[i] // 3, ns[i + 1] // 3) for i in range(len(parts) - 1)]      # Überblendung je Naht
    total = int(round(parts[-1]["T1"] * SR)) if parts else 0
    pending = None
    done = 0
    blk = SR * 5
    try:
        for i, p in enumerate(parts):
            n = ns[i]
            h_in = hb[i - 1] if i > 0 else 0
            h_out = hb[i] if i < len(parts) - 1 else 0
            want = n + h_in + h_out
            pw = _PartWriter(sink, want, h_in, h_out, pending, C)
            if p["src"] == "m":
                s0 = int(round((p["a"] - m_t0) * SR)) - h_in
                for k in range(0, want, blk):
                    if ff.CANCEL.is_set():
                        raise ff.Cancelled()
                    pw.write(ms.read(s0 + k, min(blk, want - k)))
                    if progress:
                        progress((done + k) / max(1, total))
            elif not p.get("sil"):
                L = n / SR
                e0 = p["a"] - e_t0
                sp = p["speed"]
                # lineare Zeitkarte: Ausgabe-Index k (k/SR - h_in/SR = Zeit im Teil) <- Ergänzung e0 + Zeit/sp
                tmap = WP.TimeMap([e0 - 10.0, e0 + (L + 10.0) / sp],
                                  [-10.0 * sp + h_in / SR, L + 10.0 + h_in / SR], [(-1e18, p["mode"])])
                WP.render(es.read, tmap, SR, C, want, pw.write)
            pending = pw.close()
            done += n
            if progress:
                progress(done / max(1, total))
    finally:
        ms.close()
        if es is not None:
            es.close()
    return total


# ---------------------------------------------------------------------------
# Untertitel und Kapitel
# ---------------------------------------------------------------------------
def map_cues(parts, cues, src="m", min_len=0.2):
    """Untertitel (Zeitstempel der Quelle) -> Zeit der Ausgabe; Zeilen über eine Naht werden geteilt."""
    out = []
    for a, b, txt in cues:
        for p in parts:
            if p["src"] != src:
                continue
            x0, x1 = max(a, p["a"]), min(b, p["b"])
            if x1 - x0 < min(min_len, (b - a) * 0.5):
                continue
            k = 1.0 if src == "m" else p["speed"]
            out.append((p["T0"] + (x0 - p["a"]) * k, p["T0"] + (x1 - p["a"]) * k, txt))
    out.sort(key=lambda c: c[0])
    return out


def read_ass(path):
    """ASS-Datei: (Kopf bis [Events] inkl. Format-Zeile, [(start, end, rest_der_zeile)])"""
    head, ev = [], []
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        lines = f.read().splitlines()
    in_ev = False
    fmt = None
    for ln in lines:
        if ln.strip().lower() == "[events]":
            in_ev = True
            head.append(ln)
            continue
        if in_ev and ln.lower().startswith("format:"):
            fmt = [x.strip().lower() for x in ln.split(":", 1)[1].split(",")]
            head.append(ln)
            continue
        if in_ev and ln.lower().startswith(("dialogue:", "comment:")) and fmt:
            kind, body = ln.split(":", 1)
            fields = body.split(",", len(fmt) - 1)
            try:
                i0, i1 = fmt.index("start"), fmt.index("end")
                ev.append((_ass_t(fields[i0]), _ass_t(fields[i1]), (kind, fields, i0, i1)))
            except (ValueError, IndexError):
                pass
            continue
        if not in_ev:
            head.append(ln)
    return head, ev


def _ass_t(s):
    h, m, sec = s.strip().split(":")
    return int(h) * 3600 + int(m) * 60 + float(sec)


def _ass_fmt(t):
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def write_ass(path, head, events):
    with open(path, "w", encoding="utf-8") as f:
        for ln in head:
            f.write(ln + "\n")
        for a, b, (kind, fields, i0, i1) in events:
            fl = list(fields)
            fl[i0], fl[i1] = _ass_fmt(a), _ass_fmt(b)
            f.write(f"{kind}:{','.join(fl)}\n")


# ---------------------------------------------------------------------------
# Bild der eingesetzten Szenen: Ausschnitt und Farbe
# ---------------------------------------------------------------------------
def disp_size(v):
    """Anzeigegröße (quadratische Bildpunkte)."""
    w = int(round(v["width"] * float(v["sar"])))
    return w - w % 2, v["height"]


SDR_VIEW = ["zscale=t=linear:npl=100", "format=gbrpf32le", "zscale=p=709", "tonemap=hable:desat=0",
            "zscale=t=709:m=709:r=tv", "format=yuv420p"]


def grab(v, t_abs, w, h, deint=False, fmt="gray"):
    """Ein Bild zur Zeit t_abs (Zeitstempel der Datei), in Anzeigegröße w×h. fmt gray | yuv444p | yuv444p16le.
    HDR wird für Graustufen-Vergleiche auf SDR abgebildet (sonst verzerrt die PQ-Kurve den Vergleich)."""
    hdr = fmt == "gray" and v.get("hdr_trc") and has_filter("zscale")
    vf = (["yadif=0"] if deint else []) + (SDR_VIEW if hdr else []) + [f"scale={w}:{h}:flags=area"]
    cmd = [ff.FFMPEG, "-v", "error", "-nostdin", "-ss", f"{max(0.0, t_abs - v['fstart']):.3f}", "-i", v["path"],
           "-map", "V:0", "-frames:v", "1", "-vf", ",".join(vf), "-pix_fmt", fmt, "-f", "rawvideo", "pipe:1"]
    p = subprocess.run(cmd, capture_output=True, check=False, **ff._POPEN_KW)
    if fmt == "gray":
        n = w * h
        if len(p.stdout) < n:
            return None
        return np.frombuffer(p.stdout[:n], np.uint8).reshape(h, w).astype(np.float32)
    bpp = 2 if fmt.endswith("16le") else 1
    n = w * h * 3 * bpp
    if len(p.stdout) < n:
        return None
    a = np.frombuffer(p.stdout[:n], np.uint16 if bpp == 2 else np.uint8).reshape(3, h, w).astype(np.float32)
    return a


def bars(v, t_list=None, n=12):
    """Schwarze Balken der Hauptfassung (Bildpunkte oben, unten, links, rechts): Zeilen/Spalten, die in allen
    Probebildern schwarz bleiben (auch bei 10 bit/HDR, wo cropdetect versagt)."""
    W, H = v["width"], v["height"]
    dur = v["duration"] or 600
    mx = None
    for k in range(n):
        t = v["fstart"] + dur * (0.08 + 0.84 * k / max(1, n - 1))
        p = subprocess.run([ff.FFMPEG, "-v", "error", "-nostdin", "-ss", f"{t - v['fstart']:.2f}", "-i", v["path"],
                            "-map", "V:0", "-frames:v", "1", "-vf", "format=gray", "-f", "rawvideo", "pipe:1"],
                           capture_output=True, check=False, **ff._POPEN_KW)
        if len(p.stdout) < W * H:
            continue
        a = np.frombuffer(p.stdout[:W * H], np.uint8).reshape(H, W)
        if a.std() < 3:                       # schwarzes/einfarbiges Bild nicht werten
            continue
        mx = a.copy() if mx is None else np.maximum(mx, a)
    if mx is None:
        return (0, 0, 0, 0)
    floor = float(np.percentile(mx, 0.5))
    rows = mx.max(1) <= floor + 12
    cols = mx.max(0) <= floor + 12

    def run(b):
        k = 0
        while k < len(b) and b[k]:
            k += 1
        return k
    t, b_, l, r = run(rows), run(rows[::-1]), run(cols), run(cols[::-1])
    if t + b_ > H * 0.6 or l + r > W * 0.6:
        return (0, 0, 0, 0)
    ff.dbg(f"[Fan-Cut] Balken der Hauptfassung: oben {t}, unten {b_}, links {l}, rechts {r} Bildpunkte")
    return (t, b_, l, r)


def _resize(img, w, h):
    """Bild auf w×h (Fläche mitteln bzw. bilinear) – ohne zusätzliche Bibliotheken."""
    H, W = img.shape
    ys = (np.arange(h) + 0.5) * H / h - 0.5
    xs = (np.arange(w) + 0.5) * W / w - 0.5
    y0 = np.clip(np.floor(ys).astype(int), 0, H - 1)
    x0 = np.clip(np.floor(xs).astype(int), 0, W - 1)
    y1, x1 = np.clip(y0 + 1, 0, H - 1), np.clip(x0 + 1, 0, W - 1)
    fy = np.clip(ys - y0, 0, 1)[:, None]
    fx = np.clip(xs - x0, 0, 1)[None, :]
    a = img[y0][:, x0] * (1 - fx) + img[y0][:, x1] * fx
    b = img[y1][:, x0] * (1 - fx) + img[y1][:, x1] * fx
    return (a * (1 - fy) + b * fy).astype(np.float32)


def _hp(img):
    """Kanten betonen (Bildinhalt statt Helligkeit/Farbe vergleichen)."""
    k = max(2, img.shape[1] // 40)
    pad = np.pad(img, k, mode="edge")
    c = np.pad(pad, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    h, w = img.shape
    s = c[2 * k + 1:2 * k + 1 + h, 2 * k + 1:2 * k + 1 + w] - c[:h, 2 * k + 1:2 * k + 1 + w] - \
        c[2 * k + 1:2 * k + 1 + h, :w] + c[:h, :w]
    return img - s / (2 * k + 1) ** 2


def _half(img):
    h, w = img.shape[0] // 2 * 2, img.shape[1] // 2 * 2
    i = img[:h, :w]
    return (i[0::2, 0::2] + i[1::2, 0::2] + i[0::2, 1::2] + i[1::2, 1::2]) / 4


def _ncc_sum(Ms, Es, s, a, mw, mh):
    """Summe der normierten Kreuzkorrelation (M-Vorlagen über skalierte E-Bilder). s: E-Bildpunkte je
    M-Bildpunkt waagrecht, a: senkrecht zusätzlich. Rückgabe (Güte, dx, dy) oder None."""
    th, tw = Ms[0].shape
    eh, ew = Es[0].shape
    nw, nh = int(round(ew / s)), int(round(eh / (s * a)))
    if nw < tw + 2 or nh < th + 2 or nw > 5 * mw or nh > 5 * mh:
        return None
    fh, fw = A_np2(nh + th), A_np2(nw + tw)
    tot = None
    n = th * tw
    for Mi, Ei in zip(Ms, Es):
        Er = _resize(Ei, nw, nh)
        T = Mi - Mi.mean()
        nT = np.sqrt((T ** 2).sum()) + 1e-9
        F = np.fft.rfft2(Er, (fh, fw)) * np.conj(np.fft.rfft2(T, (fh, fw)))
        cc = np.fft.irfft2(F, (fh, fw))[:nh - th + 1, :nw - tw + 1]
        c1 = np.pad(Er, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
        c2 = np.pad(Er ** 2, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
        s1 = c1[th:, tw:] - c1[:-th, tw:] - c1[th:, :-tw] + c1[:-th, :-tw]
        s2 = c2[th:, tw:] - c2[:-th, tw:] - c2[th:, :-tw] + c2[:-th, :-tw]
        den = np.sqrt(np.maximum(s2 - s1 * s1 / n, 1e-6))
        ncc = cc / (den * nT)
        tot = ncc if tot is None else tot + ncc
    k = np.unravel_index(int(np.argmax(tot)), tot.shape)
    # Unterpixel (Parabel)
    def sub(v, i, n_):
        if 0 < i < n_ - 1:
            d = v[i - 1] - 2 * v[i] + v[i + 1]
            return i + (0.5 * (v[i - 1] - v[i + 1]) / d if d < 0 else 0.0)
        return float(i)
    dy = sub(tot[:, k[1]], k[0], tot.shape[0])
    dx = sub(tot[k[0], :], k[1], tot.shape[1])
    return float(tot[k]) / len(Ms), dx, dy


def estimate_framing(pairs, m_disp, e_disp, mbars, log=None):
    """Ausschnitt der Ergänzung, der dem Bild der Hauptfassung entspricht (Maßstab, Seitenverhältnis, Lage).
    pairs: [(M-Bild, E-Bild)] Graustufen, M in Arbeitsgröße (Anzeige-Seitenverhältnis), E in Arbeitsgröße.
    Rückgabe dict(x, y, w, h, q) in Bildpunkten der E-ANZEIGE (volle Größe) – oder None."""
    if not pairs:
        return None
    mh, mw = pairs[0][0].shape
    eh, ew = pairs[0][1].shape
    EW, EH = e_disp
    MW, MH = m_disp
    bt, bb, bl, br = mbars
    y0, y1 = int(np.ceil(bt / MH * mh)) + 1, mh - int(np.ceil(bb / MH * mh)) - 1
    x0, x1 = int(np.ceil(bl / MW * mw)) + 1, mw - int(np.ceil(br / MW * mw)) - 1
    if y1 - y0 < mh * 0.3 or x1 - x0 < mw * 0.3:
        y0, y1, x0, x1 = 0, mh, 0, mw
    Ms = [_hp(m)[y0:y1, x0:x1] for m, _ in pairs]
    Es = [_hp(e) for _, e in pairs]
    s_fit = min(ew / mw, eh / mh)
    # 1. grob (halbe Größe, wenige Bilder): Maßstab und Seitenverhältnis
    Ms2, Es2 = [_half(m) for m in Ms[:6]], [_half(e) for e in Es[:6]]
    cand = []
    for a in np.exp(np.arange(np.log(0.66), np.log(1.53), 0.05)):
        for s_ in s_fit * np.exp(np.arange(np.log(0.45), np.log(2.6), 0.05)):
            r = _ncc_sum(Ms2, Es2, s_, a, mw / 2, mh / 2)
            if r:
                cand.append((r[0], s_, a))
    if not cand:
        return None
    cand.sort(reverse=True)
    best = None
    # 2. fein um die besten Kandidaten (volle Arbeitsgröße, alle Bilder)
    seen = []
    for q0, s0, a0 in cand:
        if any(abs(np.log(s0 / s1)) < 0.08 and abs(np.log(a0 / a1)) < 0.08 for s1, a1 in seen):
            continue
        seen.append((s0, a0))
        if len(seen) > 3:
            break
        for st in (0.02, 0.006):
            loc = None
            for da in np.arange(-2, 3) * st:
                for ds in np.arange(-2, 3) * st:
                    r = _ncc_sum(Ms, Es, s0 * np.exp(ds), a0 * np.exp(da), mw, mh)
                    if r and (loc is None or r[0] > loc[0]):
                        loc = (r[0], s0 * np.exp(ds), a0 * np.exp(da), r[1], r[2])
            if loc is None:
                break
            _, s0, a0, _, _ = loc
        if loc and (best is None or loc[0] > best[0]):
            best = loc
    if best is None:
        return None
    # 3. Bildpaare, die nicht passen (Bewegung, Szenenwechsel, Einblendungen), weglassen und nachfeinen
    if len(Ms) >= 5:
        qs = [(_ncc_sum([m], [e], best[1], best[2], mw, mh) or (0,))[0] for m, e in zip(Ms, Es)]
        thr = 0.7 * float(np.median(qs))
        keep = [i for i, q_ in enumerate(qs) if q_ >= thr]
        if 3 <= len(keep) < len(Ms):
            Ms, Es = [Ms[i] for i in keep], [Es[i] for i in keep]
            ff.dbg(f"[Fan-Cut] Ausschnitt: {len(qs) - len(keep)} unpassende Bildpaare weggelassen")
        _, s0, a0, _, _ = best
        best = None
        for st in (0.006, 0.002):
            loc = None
            for da in np.arange(-3, 4) * st:
                for ds in np.arange(-3, 4) * st:
                    r = _ncc_sum(Ms, Es, s0 * np.exp(ds), a0 * np.exp(da), mw, mh)
                    if r and (loc is None or r[0] > loc[0]):
                        loc = (r[0], s0 * np.exp(ds), a0 * np.exp(da), r[1], r[2])
            if loc is None:
                break
            best = loc
            _, s0, a0, _, _ = loc
        if best is None:
            return None
    q, s_, a, dx, dy = best
    kx, ky = EW / ew, EH / eh
    rx = (dx - x0) * s_ * kx
    ry = (dy - y0) * s_ * a * ky
    rw = mw * s_ * kx
    rh = mh * s_ * a * ky
    ff.dbg(f"[Fan-Cut] Ausschnitt automatisch: E-Bereich x={rx:.1f} y={ry:.1f} w={rw:.1f} h={rh:.1f} "
           f"(Seitenverhältnis-Korrektur {a:.3f}), Übereinstimmung {q:.2f}")
    return dict(x=rx, y=ry, w=rw, h=rh, q=q)


def A_np2(n):
    return 1 << int(np.ceil(np.log2(max(2, n))))


def region_filter(reg, e_v, m_v):
    """ffmpeg-Filter: E (Speichergröße) -> Bild der Hauptfassung (Speichergröße, SAR wie M)."""
    EW, EH = disp_size(e_v)
    MW, MH = disp_size(m_v)
    W, H = m_v["width"], m_v["height"]
    sx, sy = MW / reg["w"], MH / reg["h"]               # Maßstab E-Anzeige -> M-Anzeige
    nw, nh = max(2, int(round(EW * sx / 2)) * 2), max(2, int(round(EH * sy / 2)) * 2)
    ox, oy = reg["x"] * sx, reg["y"] * sy               # Lage des Ausschnitts im skalierten E-Bild
    # Rand so groß, dass der Ausschnitt immer im (aufgefüllten) Bild liegt
    pl = int(max(0, np.ceil(-ox))) + 2
    pt = int(max(0, np.ceil(-oy))) + 2
    pr = int(max(0, np.ceil(ox + MW - nw))) + 2
    pb = int(max(0, np.ceil(oy + MH - nh))) + 2
    pl, pt, pr, pb = pl + pl % 2, pt + pt % 2, pr + pr % 2, pb + pb % 2
    cxp, cyp = int(round(ox + pl)), int(round(oy + pt))
    chain = [f"scale={nw}:{nh}:flags=lanczos", "setsar=1",
             f"pad={nw + pl + pr}:{nh + pt + pb}:{pl}:{pt}:black",
             f"crop={MW}:{MH}:{cxp}:{cyp}"]
    if (MW, MH) != (W, H):
        chain.append(f"scale={W}:{H}:flags=lanczos")
    sar = m_v["sar"]
    chain.append(f"setsar={sar.numerator}/{sar.denominator}")
    return chain


def bar_filter(m_v, mbars):
    """Balken der Hauptfassung auch über die eingesetzten Szenen legen."""
    bt, bb, bl, br = mbars
    out = []
    W, H = m_v["width"], m_v["height"]
    if bt > 1:
        out.append(f"drawbox=x=0:y=0:w={W}:h={bt}:color=black:t=fill")
    if bb > 1:
        out.append(f"drawbox=x=0:y={H - bb}:w={W}:h={bb}:color=black:t=fill")
    if bl > 1:
        out.append(f"drawbox=x=0:y=0:w={bl}:h={H}:color=black:t=fill")
    if br > 1:
        out.append(f"drawbox=x={W - br}:y=0:w={br}:h={H}:color=black:t=fill")
    return out


def has_filter(name):
    if not hasattr(has_filter, "cache"):
        try:
            p = ff.run([ff.FFMPEG, "-hide_banner", "-filters"], check=False)
            has_filter.cache = set(ln.split()[1] for ln in p.stdout.splitlines() if len(ln.split()) > 2)
        except Exception:       # noqa: BLE001
            has_filter.cache = set()
    return name in has_filter.cache


def has_bsf(name):
    if not hasattr(has_bsf, "cache"):
        try:
            p = ff.run([ff.FFMPEG, "-hide_banner", "-bsfs"], check=False)
            has_bsf.cache = set(x.strip() for x in p.stdout.splitlines())
        except Exception:       # noqa: BLE001
            has_bsf.cache = set()
    return name in has_bsf.cache


def color_filter(e_v, m_v):
    """Farbraum der Ergänzung -> Farbraum der Hauptfassung (SDR/HDR, BT.601/709/2020)."""
    m_hdr = m_v["color_trc"] in ("smpte2084", "arib-std-b67")
    e_hdr = e_v["color_trc"] in ("smpte2084", "arib-std-b67")
    pf = m_v["pix_fmt"] if m_v["bits"] > 8 else "yuv420p"

    def prim(v):
        p = v.get("color_primaries")
        if p in ("bt709", "bt2020", "bt470bg", "smpte170m"):
            return p
        return "bt709" if v["height"] >= 700 else ("bt470bg" if abs(float(v["fps"]) - 25) < 1 else "smpte170m")

    def mat(v):
        c = v.get("color_space")
        if c in ("bt709", "bt2020nc", "bt470bg", "smpte170m"):
            return c
        return "bt709" if v["height"] >= 700 else ("bt470bg" if abs(float(v["fps"]) - 25) < 1 else "smpte170m")
    zp = {"bt709": "709", "bt2020": "2020", "bt470bg": "470bg", "smpte170m": "170m"}
    zm = {"bt709": "709", "bt2020nc": "2020_ncl", "bt470bg": "470bg", "smpte170m": "170m"}
    if m_hdr and not e_hdr:
        if not has_filter("zscale"):
            return None, "SDR→HDR nicht möglich (ffmpeg ohne zscale) – eingesetzte Szenen bleiben SDR"
        tm = "smpte2084" if m_v["color_trc"] == "smpte2084" else "arib-std-b67"
        rin = "full" if e_v.get("color_range") == "pc" else "tv"
        return ([f"zscale=tin=709:min={zm[mat(e_v)]}:pin={zp[prim(e_v)]}:rin={rin}:t=linear:npl=203:p=2020",
                 "format=gbrpf32le", f"zscale=t={tm}:m=2020_ncl:r=tv:npl=203", f"format={pf}"],
                "eingesetzte Szenen von SDR nach HDR umgerechnet")
    if e_hdr and not m_hdr:
        if not has_filter("zscale"):
            return None, "HDR→SDR nicht möglich (ffmpeg ohne zscale)"
        return (["zscale=t=linear:npl=100", "format=gbrpf32le", "zscale=p=709", "tonemap=hable:desat=0",
                 "zscale=t=709:m=709:r=tv", f"format={pf}"], "eingesetzte Szenen von HDR nach SDR umgerechnet")
    if m_hdr and e_hdr:
        return [f"format={pf}"], None
    pm, pe = mat(m_v), mat(e_v)
    if pm != pe and pm in ("bt709", "bt470bg", "smpte170m") and pe in ("bt709", "bt470bg", "smpte170m"):
        cs = {"bt709": "bt709", "bt470bg": "bt601-6-625", "smpte170m": "bt601-6-525"}
        return [f"colorspace=all={cs[pm]}:iall={cs[pe]}:fast=1", f"format={pf}"], None
    return [f"format={pf}"], None


def estimate_color(m_imgs, e_imgs, mbars_small):
    """Mittelwert/Streuung je Ebene (Y, U, V) der Hauptfassung und der umgerechneten Ergänzung -> lutyuv-Ausdrücke.
    Bilder: (3, h, w) in gleicher Bittiefe. Rückgabe Filter-Text oder None."""
    if not m_imgs:
        return None
    bt, bb, bl, br = mbars_small
    exprs = []
    COLOR_PARAMS.clear()
    for k, nm in enumerate(("y", "u", "v")):
        mv = np.concatenate([m[k, bt:m.shape[1] - bb, bl:m.shape[2] - br].ravel() for m in m_imgs])
        ev = np.concatenate([e[k, bt:e.shape[1] - bb, bl:e.shape[2] - br].ravel() for e in e_imgs])
        # robuste Kennwerte (Ausreißer wie Untertitel/Logos dämpfen)
        mm, em = float(np.median(mv)), float(np.median(ev))
        ms = float(np.percentile(mv, 90) - np.percentile(mv, 10)) or 1.0
        es = float(np.percentile(ev, 90) - np.percentile(ev, 10)) or 1.0
        g = float(np.clip(ms / es, 0.6, 1.6))
        scale = 255.0 / (1023.0 if mv.max() > 300 else 255.0)      # Vorschau rechnet in 8 bit
        if k == 0:
            exprs.append(f"{nm}='clip((val-{em:.2f})*{g:.4f}+{mm:.2f},minval,maxval)'")
            COLOR_PARAMS.append((g, em * scale, mm * scale, 0.0))
        else:       # Farbe: um die Mitte (neutral) skalieren, Verschiebung nur gering
            mid = 512.0 if mv.max() > 300 else 128.0
            off = float(np.clip(mm - mid - (em - mid) * g, -12 * mid / 128, 12 * mid / 128))
            exprs.append(f"{nm}='clip((val-{mid:.0f})*{g:.4f}+{mid:.0f}+{off:.2f},minval,maxval)'")
            COLOR_PARAMS.append((g, mid * scale, mid * scale, off * scale))
    return "lutyuv=" + ":".join(exprs)


COLOR_PARAMS = []      # je Ebene (Faktor, Bezug Ergänzung, Bezug Hauptfassung, Verschiebung) – für die Vorschau


# ---------------------------------------------------------------------------
# Encoder-Einstellungen
# ---------------------------------------------------------------------------
def _h264_level(lv):
    try:
        lv = int(lv)
        return f"{lv // 10}.{lv % 10}" if lv >= 10 else None
    except (TypeError, ValueError):
        return None


def enc_args(m_v, enc, crf, preset, for_smart):
    """Encoder-Einstellungen passend zur Hauptfassung (Smart-Cut) bzw. nach Wahl (komplett neu)."""
    codec = m_v["codec"] if for_smart else ("hevc" if enc in ("x265", "nvenc_hevc") else "h264")
    hw = enc.startswith("nvenc")
    pf = m_v["pix_fmt"] if m_v["bits"] > 8 else "yuv420p"
    inter = m_v["field_order"] in ("tt", "bb", "tb", "bt") and for_smart
    tff = m_v["field_order"] in ("tt", "tb")
    a = []
    color = []
    for k, opt in (("color_primaries", "-color_primaries"), ("color_trc", "-color_trc"),
                   ("color_space", "-colorspace"), ("color_range", "-color_range")):
        if m_v.get(k) and m_v[k] not in ("unknown", "reserved"):
            color += [opt, m_v[k]]
    if codec == "h264":
        if hw:
            a = ["-c:v", "h264_nvenc", "-preset", "p6", "-rc", "vbr", "-cq", str(int(crf)), "-b:v", "0",
                 "-bf", "2", "-forced-idr", "1"]
            prof = (m_v["profile"] or "high").lower().replace(" ", "")
            a += ["-profile:v", "high" if "high" in prof else "main"]
        else:
            xp = ["open-gop=0", "keyint=240", "min-keyint=24"]
            if inter:
                xp.append("tff=1" if tff else "bff=1")
            a = ["-c:v", "libx264", "-preset", preset, "-crf", f"{crf:g}", "-x264-params", ":".join(xp)]
            prof = (m_v["profile"] or "").lower().replace(" ", "")
            if for_smart and prof:
                pmap = {"high": "high", "main": "main", "baseline": "baseline", "constrainedbaseline": "baseline",
                        "high10": "high10", "high4:2:2": "high422", "high4:4:4predictive": "high444"}
                if prof in pmap:
                    a += ["-profile:v", pmap[prof]]
            lv = _h264_level(m_v.get("level")) if for_smart else None
            if lv:
                a += ["-level:v", lv]
        if inter:
            a += ["-flags", "+ildct+ilme"]
        bsf = "h264_mp4toannexb"
    else:
        if hw:
            a = ["-c:v", "hevc_nvenc", "-preset", "p6", "-rc", "vbr", "-cq", str(int(crf)), "-b:v", "0",
                 "-forced-idr", "1", "-profile:v", "main10" if m_v["bits"] > 8 else "main"]
        else:
            xp = ["log-level=error", "open-gop=0", "keyint=240", "min-keyint=24", "repeat-headers=1"]
            if m_v.get("color_primaries") in ("bt2020", "bt709"):
                xp.append(f"colorprim={m_v['color_primaries']}")
            if m_v.get("color_trc") in ("smpte2084", "arib-std-b67", "bt709"):
                xp.append(f"transfer={m_v['color_trc']}")
            if m_v.get("color_space") in ("bt2020nc", "bt709"):
                xp.append(f"colormatrix={m_v['color_space']}")
            hd = m_v.get("hdr") or {}
            if hd.get("master_display"):
                xp.append(f"master-display={hd['master_display']}")
            if hd.get("max_cll"):
                xp.append(f"max-cll={hd['max_cll']}")
            if m_v.get("hdr_trc") and m_v.get("color_trc") == "smpte2084":
                xp.append("hdr10=1")
            if for_smart and m_v.get("level"):
                try:
                    xp.append(f"level-idc={int(m_v['level']) / 30:.1f}")
                except (TypeError, ValueError):
                    pass
            a = ["-c:v", "libx265", "-preset", preset, "-crf", f"{crf:g}", "-x265-params", ":".join(xp),
                 "-profile:v", "main10" if m_v["bits"] > 8 else "main"]
        bsf = "hevc_mp4toannexb"
    return a + ["-pix_fmt", pf] + color, bsf


# ---------------------------------------------------------------------------
# Video zusammensetzen
# ---------------------------------------------------------------------------
def _cq(path):
    """Pfad für die concat-Liste (Apostroph maskieren, Schrägstriche)."""
    return path.replace(chr(92), "/").replace("'", "'\\''")


class VideoBuilder:
    """Stücke erzeugen (kopieren / neu kodieren) und verketten."""

    def __init__(self, job, m_v, e_v, parts, gops, m_pts, tmp, log, e_kind, e_filters, smart, vfr=False,
                 out_size=None):
        self.job, self.m_v, self.e_v, self.parts = job, m_v, e_v, parts
        self.vfr = vfr
        self.out_size = out_size          # (B, H) bei „komplett neu“ mit anderer Auflösung
        self.gops, self.m_pts = gops, np.sort(m_pts)
        self.tmp, self.log = tmp, log
        self.e_kind, self.e_filters, self.smart = e_kind, e_filters, smart
        self.fps = m_v["fps"]
        self.fd = 1.0 / float(self.fps)
        self.dir = os.path.join(tmp, "fancut")
        os.makedirs(self.dir, exist_ok=True)
        self.pieces = []
        self.notes = []

    def frames_between(self, a, b):
        if self.vfr:
            return max(1, int(round((b - a) / self.fd)))
        f = self.m_pts
        return int(np.sum((f >= a - self.fd / 2) & (f < b - self.fd / 2)))

    def plan_pieces(self, force_enc=()):
        """Stücke festlegen: ('copy', a, b) / ('encm', a, b, n) / ('ence', part)."""
        out = []
        for pi, p in enumerate(self.parts):
            if p["src"] == "e":
                out.append(dict(kind="ence", part=p, n=p["n"], pi=pi))
                continue
            a, b = p["a"], p["b"]
            if not self.smart or pi in force_enc:
                out.append(dict(kind="encm", a=a, b=b, n=self.frames_between(a, b), pi=pi))
                continue
            ks = [g for g in self.gops if g[0] >= a - self.fd / 2]
            ka = next((g for g in ks), None)
            kb = None
            for g in reversed(self.gops):
                if g[1] <= b + self.fd / 2 and ka is not None and g[0] > ka[0] + self.fd / 2:
                    kb = g
                    break
            if ka is None or kb is None or kb[1] - ka[0] < 2.0:
                out.append(dict(kind="encm", a=a, b=b, n=self.frames_between(a, b), pi=pi))
                continue
            c0, c1 = ka[0], kb[1]
            if c0 - a > self.fd / 2:
                out.append(dict(kind="encm", a=a, b=c0, n=self.frames_between(a, c0), pi=pi))
            out.append(dict(kind="copy", a=c0, b=c1, n=self.frames_between(c0, c1), pi=pi))
            if b - c1 > self.fd / 2:
                out.append(dict(kind="encm", a=c1, b=b, n=self.frames_between(c1, b), pi=pi))
        self.pieces = [x for x in out if x["n"] > 0]
        return self.pieces

    def _run(self, cmd, P=None, dur=None):
        ff.dbg(f"[Fan-Cut] {ff.cmd_str(cmd)}")
        if P and dur:
            ff.run_progress(cmd, dur, P)
        else:
            p = ff.run(cmd, check=False)
            if p.returncode != 0:
                raise RuntimeError("ffmpeg-Fehler:\n" + p.stderr[-1500:])

    def make(self, i, pc, P=None):
        job, m_v = self.job, self.m_v
        out = os.path.join(self.dir, f"stueck_{i:04d}.mkv")
        enc, bsf = enc_args(m_v, job.fc_encoder, job.fc_crf, job.fc_preset, self.smart)
        rate = f"{self.fps.numerator}/{self.fps.denominator}"
        sar = m_v["sar"]
        dur = pc["n"] * self.fd
        if pc["kind"] == "copy":
            ka, kb = pc["a"], pc["b"]
            drop = f"lt(pts*tb\\,{ka - self.fd / 2:.6f})+gte(pts*tb\\,{kb - self.fd / 2:.6f})"
            bs = [f"noise=drop='{drop}'"]
            if m_v.get("dovi") and has_bsf("dovi_rpu"):
                bs.append("dovi_rpu=strip=1")
            bs.append(bsf)
            cmd = [ff.FFMPEG, "-v", "error", "-y", "-ss", f"{ka - m_v['fstart'] + 0.0005:.6f}", "-i", m_v["path"],
                   "-map", "V:0", "-c:v", "copy", "-copyts", "-to", f"{kb + 2.0:.3f}", "-bsf:v", ",".join(bs),
                   "-an", "-sn", "-dn", out]
            self._run(cmd)
        elif pc["kind"] == "encm":
            vf = []
            if job.fc_full_deint and not self.smart and m_v["field_order"] in ("tt", "bb", "tb", "bt"):
                vf.append("bwdif=0")
            if self.vfr:      # schwankende Bildrate: auf feste Bildrate bringen
                vf += [f"fps={rate}:start_time={pc['a'] - m_v['fstart']:.6f}"]
            vf += self.scale_out() + [f"setsar={sar.numerator}/{sar.denominator}" if not self.out_size else "setsar=1"]
            vf += ["tpad=stop_mode=clone:stop_duration=1"]
            # genau ab dem Bild a (Zeitstempel minus ¼ Bild, damit Rundung das Bild nicht verwirft)
            cmd = [ff.FFMPEG, "-v", "error", "-y", "-ss", f"{max(0.0, pc['a'] - m_v['fstart'] - self.fd / 4):.6f}",
                   "-i", m_v["path"], "-map", "V:0", "-vf", ",".join(vf), "-fps_mode", "cfr",
                   "-frames:v", str(pc["n"])] + enc + ["-r", rate, "-bsf:v", bsf, "-an", "-sn", "-dn", out]
            self._run(cmd, P, dur)
        else:
            p = pc["part"]
            src = p.get("ext_file")
            if src:
                e_in = ["-i", src]
                k = (p["n"] * self.fd) / max(1e-6, p.get("ext_dur", 1))
                chain = [f"setpts=(PTS-STARTPTS)*{k:.9f}"]
                chain += self.e_filters["fps"](rate, 1.0, p.get("ext_fps")) + self.e_filters["geom_ext"](src, p.get("reg"))
            else:
                start = max(0.0, p["a"] - self.e_v["fstart"] - 1.0)
                pre = p["a"] - self.e_v["fstart"] - start
                # Zeitstempel beginnen nach -ss genau bei 0 = start (nicht neu bezogen, sonst Versatz um ein Bild)
                e_in = ["-ss", f"{start:.6f}", "-i", self.e_v["path"]]
                chain = list(self.e_filters["deint"]) + [
                    f"trim=start={pre:.6f}", f"setpts=(PTS-STARTPTS)*{p['speed']:.9f}"]
                chain += self.e_filters["fps"](rate, p["speed"]) + (
                    region_filter(p["reg"], self.e_v, self.m_v) if p.get("reg") else self.e_filters["geom"])
            chain += self.e_filters["color"] + self.e_filters["bars"] + self.e_filters["final"]
            chain += self.scale_out() + (["setsar=1"] if self.out_size else [])
            chain += ["tpad=stop_mode=clone:stop_duration=2"]
            cmd = [ff.FFMPEG, "-v", "error", "-y"] + e_in + [
                "-map", "V:0", "-vf", ",".join(chain), "-fps_mode", "cfr", "-r", rate, "-frames:v", str(pc["n"])] + \
                enc + ["-bsf:v", bsf, "-an", "-sn", "-dn", out]
            self._run(cmd, P, dur)
        pc["file"] = out
        return out

    def scale_out(self):
        if not self.out_size:
            return []
        return [f"scale={self.out_size[0]}:{self.out_size[1]}:flags=lanczos"]

    def count(self, path):
        p = ff.run([ff.FFPROBE, "-v", "error", "-select_streams", "V:0", "-count_packets", "-show_entries",
                    "stream=nb_read_packets", "-of", "csv=p=0", path], check=False)
        try:
            return int(p.stdout.strip().split()[0])
        except (ValueError, IndexError):
            return -1

    def build(self, P=None):
        total = sum(pc["n"] for pc in self.pieces) or 1
        done = 0
        for i, pc in enumerate(self.pieces):
            if ff.CANCEL.is_set():
                raise ff.Cancelled()
            sub = (lambda f, d0=done, n=pc["n"]: P and P((d0 + f * n) / total))
            try:
                self.make(i, pc, sub)
            except RuntimeError as e:
                e.piece_kind = pc["kind"]
                raise
            got = self.count(pc["file"])
            if got != pc["n"] and pc["kind"] == "copy":
                ff.dbg(f"[Fan-Cut] Stück {i}: kopiert {got} statt {pc['n']} Bilder – wird neu kodiert")
                pc["kind"] = "encm"
                self.make(i, pc, sub)
                got = self.count(pc["file"])
            if got != pc["n"]:
                raise RuntimeError(f"Stück {i} ({pc['kind']}): {got} statt {pc['n']} Bilder.")
            done += pc["n"]
            if P:
                P(done / total)
        lst = os.path.join(self.dir, "liste.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for pc in self.pieces:
                f.write(f"file '{_cq(pc['file'])}'\nduration {pc['n'] * self.fd:.9f}\n")
        out = os.path.join(self.dir, "video.mkv")
        self._run([ff.FFMPEG, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-map", "0:v",
                   "-c", "copy", out])
        return out


# ---------------------------------------------------------------------------
# Prüfung der fertigen Datei: Bild für Bild gegen die Hauptfassung
# ---------------------------------------------------------------------------
def _fingerprints_all(path, w=32, h=18, start=None, dur=None, vf_pre=()):
    vf = list(vf_pre) + [f"scale={w}:{h}:flags=area", "format=gray"]
    cmd = [ff.FFMPEG, "-v", "error", "-nostdin"]
    if start is not None:
        cmd += ["-ss", f"{start:.6f}"]
    cmd += ["-i", path, "-map", "V:0"]
    if dur is not None:
        cmd += ["-t", f"{dur:.6f}"]
    cmd += ["-vf", ",".join(vf), "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **ff._POPEN_KW)
    data, err = p.communicate()
    n = len(data) // (w * h)
    a = np.frombuffer(data[:n * w * h], np.uint8).reshape(n, h * w).astype(np.float32)
    return a, err.decode("utf-8", "replace")


def _norm(a):
    a = a - a.mean(1, keepdims=True)
    return a / (np.linalg.norm(a, axis=1, keepdims=True) + 1e-3)


def verify_video(path, m_v, parts, pieces, log, P=None):
    """Fertiges Video komplett dekodieren (Bildanzahl, Dekodier-Meldungen) und die unverändert KOPIERTEN Stücke
    Bild für Bild mit der Hauptfassung vergleichen – dort können Smart-Cut-Fehler entstehen. Neu kodierte Stücke
    entstehen aus genau denselben dekodierten Bildern; ein Vergleich dort misst nur Ungenauigkeiten beim Springen
    in der Quelle (z. B. VC-1) und führte früher zu Fehlalarmen.
    Rückgabe (ok, Liste der Stück-Nummern mit Fehlern, Text)."""
    out, err = _fingerprints_all(path)
    if P:
        P(0.5)
    n_exp = sum(pc["n"] for pc in pieces)
    errs = [ln for ln in err.splitlines() if ln.strip()]
    if abs(len(out) - n_exp) > 0:
        return False, [], f"{len(out)} statt {n_exp} Bilder"
    bad = set()
    pos = 0
    on = _norm(out)
    fd = 1 / float(m_v["fps"])
    copies = [i for i, pc in enumerate(pieces) if pc["kind"] == "copy"]
    for k, i in enumerate(copies):
        pc = pieces[i]
        pos = sum(q["n"] for q in pieces[:i])
        ref, _ = _fingerprints_all(m_v["path"], start=max(0.0, pc["a"] - m_v["fstart"] - 3 * fd),
                                   dur=(pc["n"] + 6) * fd)
        if len(ref) < pc["n"]:
            continue
        rn = _norm(ref)
        seg = on[pos:pos + pc["n"]]
        # Lage der Vergleichsbilder (das Springen in der Quelle ist auf ±3 Bilder genau)
        best = None
        for sh in range(0, min(7, len(rn) - pc["n"] + 1)):
            sim = (seg * rn[sh:sh + pc["n"]]).sum(1)
            m = float(np.median(sim))
            if best is None or m > best[0]:
                best = (m, sh, sim)
        _, sh, sim = best
        # Nachbarbild-Toleranz
        nb = np.maximum(sim, np.maximum(np.r_[sim[1:], sim[-1]], np.r_[sim[0], sim[:-1]]))
        flat = (out[pos:pos + pc["n"]].std(1) < 2) | (ref[sh:sh + pc["n"]].std(1) < 2)
        low = (nb < 0.9) & ~flat
        if low.sum() > max(2, 0.01 * pc["n"]):
            bad.add(i)
            ff.dbg(f"[Fan-Cut] Prüfung kopiertes Stück {i}: {int(low.sum())} Bild(er) weichen ab, schlechtestes "
                   f"{float(nb.min()):.3f}")
        if P:
            P(0.5 + 0.5 * (k + 1) / len(copies))
    txt = f"{n_exp} Bilder dekodiert" + (f", {len(errs)} Dekodier-Meldung(en)" if errs else ", fehlerfrei")
    if copies:
        txt += f", {len(copies) - len(bad)} von {len(copies)} kopierten Stücken Bild für Bild gleich"
    if errs:
        ff.dbg("[Fan-Cut] Dekodier-Meldungen: " + " | ".join(errs[:10]))
    return not bad, sorted(bad), txt


# ---------------------------------------------------------------------------
# Bild der eingesetzten Szenen: Filterkette
# ---------------------------------------------------------------------------
def deint_chain(kind, e_v, m_v, mode="auto"):
    """Halbbilder/Pulldown der Ergänzung entfernen."""
    k = kind if mode == "auto" else {"bwdif": "interlaced", "ivtc": "telecine", "off": "progressive"}[mode]
    if k == "telecine":
        return ["fieldmatch", "yadif=deint=interlaced", "decimate"]
    if k == "interlaced":
        # doppelte Bildrate, wenn die Hauptfassung deutlich mehr Bilder/s hat (z. B. 50i -> 50p)
        return ["bwdif=mode=send_field" if float(m_v["fps"]) > 1.3 * float(e_v["fps"]) else "bwdif=mode=send_frame"]
    return []


def e_rate_after(kind, e_v, m_v, mode="auto"):
    ch = deint_chain(kind, e_v, m_v, mode)
    f = float(e_v["avg_fps"] or e_v["fps"])
    if ch and ch[0].startswith("fieldmatch"):
        return f * 4 / 5
    if ch and "send_field" in ch[0]:
        return f * 2
    return f


def look_pairs(res, segs, da, ea, n=12):
    """Zeitpaare (Ergänzung, Hauptfassung) an Stellen, die es in beiden gibt (für Ausschnitt/Farbe)."""
    cand = [s for s in segs if s["src"] == "de" and s["b"] - s["a"] > 6]
    if not cand:
        return []
    tot = sum(s["b"] - s["a"] - 4 for s in cand)
    out = []
    for k in range(n):
        x = (k + 0.5) / n * tot
        for s in cand:
            L = s["b"] - s["a"] - 4
            if x <= L:
                t = s["a"] + 2 + x
                out.append((t + ea["start_time"], float(WP.de_raw(res, t + s["d"])) + da["start_time"]))
                break
            x -= L
    return out


def crop_to_region(crop, e_v):
    """Zuschnitt (Links, Oben, Rechts, Unten in Bildpunkten der Ergänzung wie gespeichert; negativ = Rand anfügen)
    -> Bereich in Anzeige-Bildpunkten der Ergänzung."""
    L, T, R, B = (float(x) for x in crop)
    sar = float(e_v["sar"])
    W, H = e_v["width"], e_v["height"]
    return dict(x=L * sar, y=T, w=max(2.0, (W - L - R) * sar), h=max(2.0, H - T - B), q=None)


def region_to_crop(reg, e_v):
    sar = float(e_v["sar"])
    W, H = e_v["width"], e_v["height"]
    L = reg["x"] / sar
    T = reg["y"]
    return (int(round(L)), int(round(T)), int(round(W - L - reg["w"] / sar)), int(round(H - T - reg["h"])))


def parse_crop(txt):
    try:
        v = [int(round(float(x))) for x in str(txt).replace(";", ",").split(",")]
        return tuple(v) if len(v) == 4 else None
    except ValueError:
        return None


def content_box(e_v):
    """Bildbereich der Ergänzung ohne schwarze Ränder (Anzeige-Bildpunkte): dict(x, y, w, h)."""
    t, b, l, r = bars(e_v)
    sar = float(e_v["sar"])
    return dict(x=l * sar, y=float(t), w=(e_v["width"] - l - r) * sar, h=float(e_v["height"] - t - b))


def fill_region(reg, box):
    """Bereich so weit verkleinern (Seitenverhältnis bleibt) und verschieben, dass er ganz im Bildbereich liegt –
    dann kommen keine schwarzen Ränder der Ergänzung ins Bild."""
    f = min(1.0, box["w"] / reg["w"], box["h"] / reg["h"])
    w, h = reg["w"] * f, reg["h"] * f
    cx, cy = reg["x"] + reg["w"] / 2, reg["y"] + reg["h"] / 2
    x = min(max(cx - w / 2, box["x"]), box["x"] + box["w"] - w)
    y = min(max(cy - h / 2, box["y"]), box["y"] + box["h"] - h)
    return dict(reg, x=x, y=y, w=w, h=h)


def full_region(e_v, m_v, box=None):
    """Ganzes Bild der Ergänzung (ohne ihre Ränder), Seitenverhältnis der Hauptfassung – fehlender Platz wird mit
    Schwarz aufgefüllt."""
    box = box or dict(x=0.0, y=0.0, w=float(disp_size(e_v)[0]), h=float(e_v["height"]))
    MW, MH = disp_size(m_v)
    am = MW / MH
    w, h = box["w"], box["h"]
    if w / h > am:
        h = w / am
    else:
        w = h * am
    return dict(x=box["x"] + box["w"] / 2 - w / 2, y=box["y"] + box["h"] / 2 - h / 2, w=w, h=h, q=None)


def crop_txt(crop):
    L, T, R, B = crop
    return f"oben {T}, unten {B}, links {L}, rechts {R} Bildpunkte"


def analyze_look(job, m_v, e_v, e_kind, pairs, mbars, log):
    """Ausschnitt bestimmen. Automatisch: Bildvergleich mit der Hauptfassung (gleicher Maßstab), danach so verkleinert,
    dass keine schwarzen Ränder der Ergänzung ins Bild kommen. Rückgabe (Bereich, Text); zusätzlich werden die
    Varianten in look_variants (Modul-Zwischenspeicher) für das Crop-Fenster abgelegt."""
    MW, MH = disp_size(m_v)
    EW, EH = disp_size(e_v)
    box = content_box(e_v)
    reg = None
    txt = ""
    variants = dict(box=box, full=full_region(e_v, m_v, box))
    if job.fc_frame == "auto" and pairs:
        mw = 192
        mh = int(round(mw * MH / MW))
        ew = 192
        eh = int(round(ew * EH / EW))
        imgs = []
        for te, tm in pairs:
            mi = grab(m_v, tm, mw, mh)
            ei = grab(e_v, te, ew, eh, deint=e_kind != "progressive")
            if mi is not None and ei is not None and mi.std() > 4 and ei.std() > 4:
                imgs.append((mi, ei))
        if len(imgs) >= 3:
            reg = estimate_framing(imgs, (MW, MH), (EW, EH), mbars)
            if reg is not None and reg["q"] < 0.3:
                ff.dbg(f"[Fan-Cut] Ausschnitt automatisch unsicher (Übereinstimmung {reg['q']:.2f})")
                txt = (f"Ausschnitt automatisch UNSICHER (Übereinstimmung nur {reg['q']:.2f}) – bitte im Crop-Fenster "
                       "prüfen. Vorschlag: ganzes Bild der Ergänzung.")
                reg = None
            elif reg is not None:
                variants["scale"] = dict(reg)
                filled = fill_region(reg, box)
                variants["fill"] = filled
                cut = 1 - filled["w"] / reg["w"]
                reg = filled
                txt = (f"Ausschnitt automatisch (Übereinstimmung {variants['scale']['q']:.2f}): "
                       f"{crop_txt(region_to_crop(reg, e_v))}" +
                       (f"; {cut * 100:.0f} % weiter hineingezoomt, damit keine schwarzen Ränder der Ergänzung ins "
                        "Bild kommen" if cut > 0.01 else ""))
    if reg is None:
        crop = parse_crop(getattr(job, "fc_crop", "")) if job.fc_frame == "manual" else None
        if crop:
            reg = crop_to_region(crop, e_v)
            if not txt:
                txt = f"Ausschnitt von Hand: {crop_txt(crop)}"
        else:
            reg = dict(variants["full"])
            if not txt:
                txt = "Ausschnitt: ganzes Bild der Ergänzung (ohne ihre schwarzen Ränder)"
    LOOK_VARIANTS.clear()
    LOOK_VARIANTS.update(variants)
    return reg, txt


LOOK_VARIANTS = {}


def visible_fill_region(e_v, m_v, mbars, box=None):
    """Vorschlag ohne Bildvergleich: Der sichtbare Teil der Hauptfassung (ohne ihre Balken) wird mit dem größten
    passenden Ausschnitt der Ergänzung ohne deren schwarze Ränder gefüllt (mittig). Der Bereich wird auf das ganze
    Bild der Hauptfassung erweitert, die Balken legen sich darüber."""
    box = box or content_box(e_v)
    MW, MH = disp_size(m_v)
    sm = float(m_v["sar"])
    t, b, l, r = mbars or (0, 0, 0, 0)
    vw, vh = max(16.0, MW - (l + r) * sm), max(16.0, MH - t - b)
    av = vw / vh
    if box["w"] / box["h"] > av:
        h = box["h"]
        w = h * av
    else:
        w = box["w"]
        h = w / av
    x = box["x"] + (box["w"] - w) / 2
    y = box["y"] + (box["h"] - h) / 2
    k = w / vw                     # Bildpunkte der Ergänzung je Bildpunkt der Hauptfassung
    return dict(x=x - l * sm * k, y=y - t * k, w=MW * k, h=MH * k, q=None)


def prestart_ctx(en_path, de_path, crop=None, bars_on=True, n=12):
    """Crop-Fenster VOR dem Start (ohne Analyse): Bilder an gleichmäßig verteilten Stellen der Ergänzung; zum
    Vergleich die Hauptfassung an ungefähr derselben Stelle (anteilig). Rückgabe (ctx, e_v)."""
    m_v, e_v = probe_video(de_path), probe_video(en_path)
    mbars = bars(m_v)
    box = content_box(e_v)
    V = dict(fill=visible_fill_region(e_v, m_v, mbars, box), full=full_region(e_v, m_v, box))
    auto = {"fill": ("Automatik: Bild füllen (ohne schwarze Ränder)", region_to_crop(V["fill"], e_v)),
            "full": ("Ganzes Bild der Ergänzung (mit Rändern auf Seitenverhältnis)", region_to_crop(V["full"], e_v))}
    ed = float(e_v["duration"] or 0) or 600.0
    md = float(m_v["duration"] or 0) or ed
    e0, m0 = float(e_v.get("fstart") or 0), float(m_v.get("fstart") or 0)
    samples = []
    for k in range(n):
        te = ed * (0.05 + 0.9 * k / max(1, n - 1))
        samples.append(dict(kind="pair", t=e0 + te,
                            label=f"Ergänzung {ff.fmt_time(te, ms=False)} (Hauptfassung ungefähr gleiche Stelle)"))
    deint = (e_v.get("field_order") or "progressive") not in ("progressive", "unknown")
    ctx = dict(e_size=(e_v["width"], e_v["height"]), sar=float(e_v["sar"]), m_disp=disp_size(m_v),
               crop=tuple(crop) if crop else auto["fill"][1], auto=auto,
               txt=("Ausschnitt für alle eingesetzten Szenen festlegen. Welche Szenen eingesetzt werden, steht erst "
                    "nach der Analyse fest – der Regler zeigt deshalb Stellen aus dem ganzen Film. Die Hauptfassung "
                    "rechts ist nur ungefähr dieselbe Stelle (zum Vergleich von Größe und Rändern)."),
               color=False, color_params=None, bars=bool(bars_on), m_bars=mbars, samples=samples, prestart=True,
               e_frame=lambda t: grab_rgb(e_v, t, deint=deint),
               m_frame=lambda t: grab_rgb(m_v, m0 + (t - e0) * md / ed, sdr=True))
    return ctx, e_v


def make_e_filters(job, m_v, e_v, e_kind, reg, mbars, color_lut, color_conv):
    rate_m = float(m_v["fps"])
    pf = m_v["pix_fmt"] if m_v["bits"] > 8 else "yuv420p"
    sar = m_v["sar"]

    e_base = e_rate_after(e_kind, e_v, m_v, job.fc_deint)

    def fps_chain(rate, speed, src_fps=None):
        """Bildrate der Ergänzung (nach Tempo-Anpassung) -> Bildrate der Hauptfassung."""
        have = (src_fps or e_base) / max(1e-6, speed)
        if job.fc_fpsconv == "interp" and abs(have - rate_m) / rate_m > 0.03 and has_filter("minterpolate"):
            return [f"minterpolate=fps={rate}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"]
        return [f"fps={rate}"]

    def geom_ext(path, r=None):
        r = r or reg
        try:
            v = probe_video(path)
        except Exception:      # noqa: BLE001
            return region_filter(r, e_v, m_v)
        EW, EH = disp_size(e_v)
        XW, XH = disp_size(v)
        k = dict(x=r["x"] * XW / EW, y=r["y"] * XH / EH, w=r["w"] * XW / EW, h=r["h"] * XH / EH)
        return region_filter(k, v, m_v)
    return dict(deint=deint_chain(e_kind, e_v, m_v, job.fc_deint), fps=fps_chain,
                geom=region_filter(reg, e_v, m_v), geom_ext=geom_ext,
                color=(color_conv or [f"format={pf}"]) + ([color_lut] if color_lut else []),
                bars=bar_filter(m_v, mbars) if job.fc_bars else [],
                final=[f"setsar={sar.numerator}/{sar.denominator}", f"format={pf}"], rate=rate_m)


def fps_note(e_kind, e_v, m_v, speed, mode="auto"):
    """Wie die Bildrate der Ergänzung an die Hauptfassung kommt – für Protokoll/Bericht."""
    er = e_rate_after(e_kind, e_v, m_v, mode) * speed if speed else e_rate_after(e_kind, e_v, m_v, mode)
    mr = float(m_v["fps"])
    return er, mr


def color_stats(job, m_v, e_v, e_kind, pairs, reg, color_conv, mbars):
    """Farbe automatisch angleichen: Ergänzung (umgerechnet, Ausschnitt) gegen Hauptfassung an denselben Stellen."""
    if not pairs:
        return None
    hi = m_v["bits"] > 8
    fmt = "yuv444p16le" if hi else "yuv444p"
    w, h = 192, max(2, int(round(192 * m_v["height"] / m_v["width"] / 2)) * 2)
    m_imgs, e_imgs = [], []
    deint = deint_chain(e_kind, e_v, m_v, job.fc_deint)
    if deint and "send_field" in deint[0]:
        deint = ["bwdif=mode=send_frame"]
    if deint and deint[0] == "fieldmatch":
        deint = ["yadif=0"]
    for te, tm in pairs[:8]:
        a = grab(m_v, tm, w, h, fmt=fmt)
        chain = deint + region_filter(reg, e_v, m_v) + (color_conv or []) + [f"scale={w}:{h}:flags=area",
                                                                             f"format={fmt}"]
        cmd = [ff.FFMPEG, "-v", "error", "-nostdin", "-ss", f"{max(0.0, te - e_v['fstart']):.3f}", "-i", e_v["path"],
               "-map", "V:0", "-frames:v", "1", "-vf", ",".join(chain), "-f", "rawvideo", "pipe:1"]
        p = subprocess.run(cmd, capture_output=True, check=False, **ff._POPEN_KW)
        bpp = 2 if hi else 1
        n = w * h * 3 * bpp
        if a is None or len(p.stdout) < n:
            continue
        b = np.frombuffer(p.stdout[:n], np.uint16 if hi else np.uint8).reshape(3, h, w).astype(np.float32)
        if hi:
            a, b = a / 64.0, b / 64.0           # 16 bit -> 10 bit (Werte von lutyuv)
        m_imgs.append(a)
        e_imgs.append(b)
    if len(m_imgs) < 3:
        return None
    bt, bb, bl, br = mbars
    k = h / m_v["height"]
    small = (int(bt * k) + 1, int(bb * k) + 1, int(bl * w / m_v["width"]) + 1, int(br * w / m_v["width"]) + 1)
    return estimate_color(m_imgs, e_imgs, small)


# ---------------------------------------------------------------------------
# Untertitel, Kapitel, Zusammenfügen
# ---------------------------------------------------------------------------
def write_srt(path, cues):
    def t(x):
        x = max(0.0, x)
        ms = int(round(x * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    with open(path, "w", encoding="utf-8") as f:
        for i, (a, b, txt) in enumerate(cues, 1):
            f.write(f"{i}\n{t(a)} --> {t(b)}\n{txt}\n\n")


def m_subtitles(job, m_info, parts, tmp, log, warns):
    """Alle Untertitelspuren der Hauptfassung in die neue Zeit umrechnen. Rückgabe [(datei, sprache, titel, forced,
    default)]."""
    from . import output as O
    out = []
    for s in m_info["subs"]:
        k = s["rel"]
        codec = s["codec"]
        try:
            if codec in ("ass", "ssa"):
                src = os.path.join(tmp, f"m_sub_{k}.ass")
                ff.run([ff.FFMPEG, "-v", "error", "-y", "-i", m_info["path"], "-map", f"0:s:{k}", "-c:s", "copy", src])
                head, ev = read_ass(src)
                new = []
                for a, b, rest in ev:
                    for (x0, x1, _) in map_cues(parts, [(a + m_info["start_time"], b + m_info["start_time"], "")],
                                                "m"):
                        new.append((x0, x1, rest))
                dst = os.path.join(tmp, f"fc_sub_{k}.ass")
                write_ass(dst, head, new)
            elif s["text"]:
                cues = O.extract_sub_track(m_info["path"], k, tmp)
                st = m_info["start_time"]
                cues = map_cues(parts, [(a + st, b + st, t) for a, b, t in cues], "m")
                dst = os.path.join(tmp, f"fc_sub_{k}.srt")
                write_srt(dst, cues)
            else:
                dst, off = _bitmap_subs(m_info, k, parts, tmp)
                out.append((dst, s["lang"], s.get("title") or "", s.get("forced", False), s.get("default", False),
                            off))
                continue
            out.append((dst, s["lang"], s.get("title") or "", s.get("forced", False), s.get("default", False), 0.0))
        except Exception as e:      # noqa: BLE001
            warns.append(f"Untertitelspur {k + 1} der Hauptfassung konnte nicht übernommen werden: {e}")
    return out


def _bitmap_subs(m_info, k, parts, tmp):
    """Bild-Untertitel (PGS/VobSub/DVB): die Hauptfassung wird lückenlos und in Reihenfolge verwendet, also
    bekommt jedes Paket nur den Versatz seines Teils (Bitstream-Filter setts). Rückgabe (Datei, 0.0)."""
    mp = [p for p in parts if p["src"] == "m"]
    st = m_info["start_time"]
    # verschachtelter Ausdruck in Sekunden (Zeitstempel inkl. Dateianfang, -copyts)
    expr = f"{mp[-1]['T0'] - mp[-1]['a']:.6f}"
    for p in reversed(mp[:-1]):
        expr = f"if(lt(PTS*TB\\,{p['b']:.6f})\\,{p['T0'] - p['a']:.6f}\\,{expr})"
    dst = os.path.join(tmp, f"fc_bsub_{k}.mks")
    bsf = f"setts=pts=PTS+({expr})/TB:dts=PTS+({expr})/TB"
    ff.run([ff.FFMPEG, "-v", "error", "-y", "-copyts", "-i", m_info["path"], "-map", f"0:s:{k}", "-c", "copy",
            "-bsf:s", bsf, "-f", "matroska", dst])
    del st
    return dst, 0.0


def m_chapters(m_info, parts, inserts_label):
    """Kapitel der Hauptfassung (umgerechnet) + je eingesetzter Szene ein Kapitel."""
    ch = []
    st = m_info["start_time"]
    for c in m_info["chapters"]:
        t = out_time(parts, "m", c["start"] + st)
        if t is None:
            # Kapitelanfang liegt in nichts Verwendetem: nächster M-Teil danach
            nxt = [p for p in parts if p["src"] == "m" and p["a"] >= c["start"] + st]
            t = nxt[0]["T0"] if nxt else None
        if t is not None:
            ch.append((t, c["title"] or ""))
    n = 0
    for p in parts:
        if p["src"] == "e" and not p.get("sil") and p["T1"] - p["T0"] >= 0.5:
            n += 1
            ch.append((p["T0"], f"{inserts_label} #{n} ({p['T1'] - p['T0']:.1f} s)"))
            if p["T1"] < parts[-1]["T1"] - 1.0:
                ch.append((p["T1"], f"Hauptfassung weiter (nach #{n})"))
    ch.sort()
    return ch


# ---------------------------------------------------------------------------
# Externe Bearbeitung (anderes Programm)
# ---------------------------------------------------------------------------
def export_for_external(parts, e_v, folder, log, P=None):
    """Eingesetzte Szenen verlustfrei (FFV1, Original-Halbbilder/Bildrate) in einen Ordner schreiben."""
    os.makedirs(folder, exist_ok=True)
    todo = [p for p in parts if p["src"] == "e"]
    for i, p in enumerate(todo, 1):
        name = f"Szene_{i:03d}.mkv"
        p["ext_name"] = name
        out = os.path.join(folder, name)
        ff.run([ff.FFMPEG, "-v", "error", "-y", "-ss", f"{p['a'] - e_v['fstart']:.6f}", "-i", e_v["path"],
                "-map", "V:0", "-t", f"{p['b'] - p['a']:.6f}", "-c:v", "ffv1", "-level", "3", "-an", "-sn", out])
        if P:
            P(i / len(todo))
    log(f"Fan-Cut: {len(todo)} Szene(n) zur Bearbeitung gespeichert in {folder}")
    return todo


def import_external(todo, folder, warns):
    n = 0
    for p in todo:
        f = os.path.join(folder, p["ext_name"])
        if not os.path.isfile(f):
            base = os.path.splitext(p["ext_name"])[0]
            cand = [x for x in os.listdir(folder) if os.path.splitext(x)[0] == base] if os.path.isdir(folder) else []
            f = os.path.join(folder, cand[0]) if cand else None
        if not f:
            warns.append(f"Bearbeitete Szene {p['ext_name']} fehlt – das Original wird verwendet.")
            continue
        try:
            v = probe_video(f)
            p["ext_file"], p["ext_dur"], p["ext_fps"] = f, v["duration"], float(v["avg_fps"] or v["fps"])
            n += 1
        except Exception as e:      # noqa: BLE001
            warns.append(f"Bearbeitete Szene {os.path.basename(f)} nicht lesbar ({e}) – das Original wird verwendet.")
    return n


# ---------------------------------------------------------------------------
# Ablauf
# ---------------------------------------------------------------------------
_B2T = {"deu": "ger", "fra": "fre", "zho": "chi", "ces": "cze", "nld": "dut", "ell": "gre", "fas": "per",
        "ron": "rum", "slk": "slo", "sqi": "alb", "msa": "may", "mya": "bur", "hye": "arm", "kat": "geo",
        "eus": "baq", "isl": "ice", "mkd": "mac", "bod": "tib", "cym": "wel"}


def _lang_norm(x):
    x = (x or "").strip().lower()
    if len(x) == 2:
        try:
            from . import translate as TR
            x = TR.iso3(x)
        except Exception:      # noqa: BLE001
            pass
    return _B2T.get(x, x)


def _lang_match(a, b):
    return _lang_norm(a) == _lang_norm(b) and _lang_norm(a) not in ("", "und")


def _pick_e_track(mt, e_info, default_rel):
    """Tonspur der Ergänzung für eine Tonspur der Hauptfassung: gleiche Sprache, sonst die gewählte."""
    if mt["lang"] not in ("und", ""):
        same = [a for a in e_info["audio"] if a["lang"] not in ("und", "") and _lang_match(a["lang"], mt["lang"])]
        if same:
            same.sort(key=lambda a: (-min(a["channels"], mt["channels"]), a["rel"] != default_rel))
            return same[0]
    return e_info["audio"][default_rel]


def grab_rgb(v, t_abs, deint=False, sdr=False):
    """Ein Bild in voller Auflösung als RGB-Array (gespeicherte Bildpunkte, ohne Seitenverhältnis-Korrektur).
    sdr: HDR für den Bildschirm abbilden."""
    W, H = v["width"], v["height"]
    vf = (["yadif=0"] if deint else []) + (SDR_VIEW if (sdr and v.get("hdr_trc") and has_filter("zscale")) else []) \
        + ["format=rgb24"]
    cmd = [ff.FFMPEG, "-v", "error", "-nostdin", "-ss", f"{max(0.0, t_abs - v['fstart']):.3f}", "-i", v["path"],
           "-map", "V:0", "-frames:v", "1", "-vf", ",".join(vf), "-f", "rawvideo", "pipe:1"]
    p = subprocess.run(cmd, capture_output=True, check=False, **ff._POPEN_KW)
    n = W * H * 3
    if len(p.stdout) < n:
        return None
    return np.frombuffer(p.stdout[:n], np.uint8).reshape(H, W, 3)


def run(job, res, segs, en_info, de_info, ea, da, log, warns, T, stem, tmp, forced_sets, ask=None, review=None):
    """Fan-Cut erstellen. forced_sets: [(cues in Zeit der Ergänzungs-Tonspur, sprache3, titel)].
    Rückgabe dict(output, lines, problems, info)."""
    from . import output as O
    from . import pipeline as PL
    info = {}
    lines, problems = [], []
    # --- Eigenschaften --------------------------------------------------
    T.begin("fcprep", "Bildeigenschaften werden geprüft")
    m_v, e_v = probe_video(job.de_path), probe_video(job.en_path)
    log(f"Hauptfassung: {m_v['codec'].upper()} {m_v['width']}×{m_v['height']}, {float(m_v['fps']):.3f} Bilder/s, "
        f"{m_v['pix_fmt']}" + (", HDR" if m_v["hdr_trc"] else "") + (", Dolby Vision" if m_v["dovi"] else "") +
        (f", Halbbilder ({m_v['field_order']})" if m_v["field_order"] not in ("progressive", "unknown") else ""))
    m_pts, m_key = frame_table(job.de_path)
    T.update(0.25)
    vfr = not is_cfr(m_pts, m_v["fps"])
    if vfr:
        m_v["fps"] = Fraction(m_v["avg_fps"]).limit_denominator(1001)
    e_kind = measure_fields(e_v)
    if e_kind != "telecine" and job.fc_deint == "auto" and 29.5 < float(e_v["fps"]) < 30.1 and \
            23.5 < float(m_v["fps"]) < 24.1 and abs(float(res["ratio"]) - 1) < 0.002:
        # 29,97 gegen Kinofassung bei gleichem Tempo: fast immer Film mit 3:2-Pulldown (bei wenig Bewegung nicht
        # messbar)
        ff.dbg("[Fan-Cut] 29,97 Bilder/s bei gleichem Tempo wie die Kinofassung: Pulldown angenommen")
        e_kind = "telecine"
    log(f"Ergänzung: {e_v['codec'].upper()} {e_v['width']}×{e_v['height']} (Seitenverhältnis Bildpunkt "
        f"{e_v['sar']}), {float(e_v['fps']):.3f} Bilder/s, " +
        {"progressive": "Vollbilder", "interlaced": "Halbbilder", "telecine": "Pulldown (Film auf 29,97)"}[e_kind] +
        (", HDR" if e_v["hdr_trc"] else ""))
    T.update(0.45)
    smart = bool(job.fc_smart)
    why_full = None
    if smart:
        if m_v["codec"] not in SMART_CODECS:
            why_full = f"{m_v['codec'].upper()} kann nicht verlustfrei geschnitten werden (nur H.264/HEVC)"
        elif vfr:
            why_full = "Hauptfassung hat schwankende Bildrate (VFR)"
        elif m_v["dovi"] and not has_bsf("dovi_rpu"):
            why_full = "Dolby Vision (ffmpeg ohne dovi_rpu)"
        if why_full:
            smart = False
            msg = f"Smart-Cut nicht möglich: {why_full} – die Hauptfassung wird komplett neu kodiert."
            warns.append(msg)
            log(msg)
    if m_v["dovi"]:
        warns.append("Dolby Vision der Hauptfassung: die Zusatz-Ebene (RPU) wird entfernt, das HDR10-Grundbild "
                     "bleibt.")
    gops = gop_info(m_pts, m_key)
    kp = getattr(job, "_keep_pitch", None)
    parts = build_plan(res, segs, m_v, m_pts, da, ea, job.keep_pitch if kp is None else kp, vfr)
    e_parts = [p for p in parts if p["src"] == "e"]
    if not e_parts:
        warns.append("Fan-Cut: in der Ergänzung wurde keine Szene gefunden, die der Hauptfassung fehlt – "
                     "die Ausgabe entspricht der Hauptfassung.")
    total = parts[-1]["T1"]
    log(f"Fan-Cut: {len([p for p in parts if p['src'] == 'm'])} Teil(e) Hauptfassung, {len(e_parts)} eingesetzte "
        f"Szene(n) ({sum(p['T1'] - p['T0'] for p in e_parts):.1f} s), Gesamtlänge {ff.fmt_time(total)}")
    for i, p in enumerate(e_parts, 1):
        log(f"  Szene #{i}: Ergänzung {ff.fmt_time(p['a'] - ea['start_time'])} – "
            f"{ff.fmt_time(p['b'] - ea['start_time'])} → im Fan-Cut ab {ff.fmt_time(p['T0'])} "
            f"({p['T1'] - p['T0']:.3f} s, Tempo ×{p['speed']:.4f})")
    T.update(0.5)

    # --- Ausschnitt, Ränder, Farbe -----------------------------------------
    pairs = look_pairs(res, segs, da, ea) if e_parts else []
    look = res.get("fc_look")
    if look and look.get("auto") == (job.fc_frame == "auto") and e_parts:
        mbars, reg, frame_txt = look["mbars"], look["reg"], look["txt"]       # schon bei der Doppel-Prüfung ermittelt
        LOOK_VARIANTS.clear()
        LOOK_VARIANTS.update(look.get("variants") or {})
    else:
        mbars = bars(m_v) if (job.fc_bars or job.fc_frame == "auto") else (0, 0, 0, 0)
        reg, frame_txt = analyze_look(job, m_v, e_v, e_kind, pairs, mbars, log) if e_parts else (None, "")
    T.update(0.75)
    color_conv, color_txt = color_filter(e_v, m_v)
    if color_txt:
        log("Fan-Cut: " + color_txt)
        if color_conv is None:
            warns.append("Fan-Cut: " + color_txt)
    color_lut = None
    if e_parts and job.fc_color:
        color_lut = color_stats(job, m_v, e_v, e_kind, pairs, reg, color_conv, mbars)
        log("Fan-Cut: Farbe/Helligkeit der eingesetzten Szenen automatisch angeglichen." if color_lut else
            "Fan-Cut: Farbangleich nicht möglich (zu wenige gemeinsame Bilder).")
    T.update(1.0)

    # Crop-Fenster: Ausschnitt prüfen und einstellen (für alle Szenen oder je Szene)
    per_crop = {}
    if e_parts and review is not None and job.fc_frame_review:
        def e2m(t):
            for s_ in segs:
                if s_["src"] == "de" and s_["a"] <= t - ea["start_time"] <= s_["b"]:
                    return float(WP.de_raw(res, t - ea["start_time"] + s_["d"])) + da["start_time"]
            return None
        samples = [dict(kind="pair", t=te, label=f"Vergleichsbild {k + 1} ({ff.fmt_time(te - ea['start_time'])})")
                   for k, (te, _) in enumerate(pairs[:6])]
        samples += [dict(kind="insert", t=min(p["b"] - 0.2, p["a"] + min(2.0, (p["b"] - p["a"]) / 2)), part=k,
                         label=f"Eingesetzte Szene #{k + 1} ({ff.fmt_time(p['a'] - ea['start_time'])}, "
                               f"{p['T1'] - p['T0']:.1f} s)")
                    for k, p in enumerate(e_parts)]
        V = LOOK_VARIANTS
        auto = {}
        for key, name in (("fill", "Automatik: Bild füllen (ohne schwarze Ränder)"),
                          ("scale", "Automatik: Maßstab der Hauptfassung (ggf. mit Rändern)"),
                          ("full", "Ganzes Bild der Ergänzung (mit Rändern auf Seitenverhältnis)")):
            if key in V:
                auto[key] = (name, region_to_crop(V[key], e_v))
        ctx = dict(e_size=(e_v["width"], e_v["height"]), sar=float(e_v["sar"]), m_disp=disp_size(m_v),
                   crop=region_to_crop(reg, e_v), auto=auto, txt=frame_txt, color=bool(color_lut),
                   color_params=list(COLOR_PARAMS) if color_lut else None, bars=bool(job.fc_bars),
                   m_bars=mbars, samples=samples, tmp=tmp,
                   e_frame=lambda t: grab_rgb(e_v, t, deint=e_kind != "progressive"),
                   m_frame=lambda t: (lambda tm: grab_rgb(m_v, tm, sdr=True) if tm is not None else None)(e2m(t)))
        got = review(dict(kind="framing", ctx=ctx))
        if got is None:
            raise ff.Cancelled()
        reg = crop_to_region(got["crop"], e_v)
        per_crop = dict(got.get("per") or {})
        if not got.get("color"):
            color_lut = None
        job.fc_bars = bool(got.get("bars"))
        frame_txt = f"Ausschnitt im Crop-Fenster festgelegt: {crop_txt(got['crop'])}" + (
            f"; eigener Ausschnitt für {len(per_crop)} Szene(n)" if per_crop else "")
    for k, p in enumerate(e_parts):
        if k in per_crop:
            p["reg"] = crop_to_region(per_crop[k], e_v)
    if frame_txt:
        log("Fan-Cut: " + frame_txt)
    efil = make_e_filters(job, m_v, e_v, e_kind, reg or dict(x=0, y=0, w=1, h=1), mbars, color_lut, color_conv) \
        if e_parts else None

    # --- externe Bearbeitung ---------------------------------------------------
    if e_parts and job.fc_external:
        if ask is None:
            warns.append("Externe Bearbeitung nur mit Fenster möglich – übersprungen.")
        else:
            T.begin("fcext", "Szenen für die externe Bearbeitung werden gespeichert")
            base = os.path.join(job.out_dir, f"{stem}_Szenen")
            todo = export_for_external(parts, e_v, os.path.join(base, "1_Original"), log, T.update)
            done_dir = os.path.join(base, "2_Bearbeitet")
            os.makedirs(done_dir, exist_ok=True)
            T.update(1.0, "Warte auf die bearbeiteten Szenen")
            ok = ask(f"Die {len(todo)} eingesetzten Szenen liegen jetzt verlustfrei in\n{os.path.join(base, '1_Original')}"
                     f"\n\nBitte bearbeiten und die Ergebnisse mit gleichem Dateinamen "
                     f"(Endung egal) in\n{done_dir}\nablegen.\n\nJa = bearbeitete Szenen verwenden, "
                     "Nein = Originale verwenden.")
            if ok:
                n = import_external(todo, done_dir, warns)
                log(f"Fan-Cut: {n} von {len(todo)} bearbeiteten Szene(n) übernommen.")
                info["external"] = n

    # --- Bild ------------------------------------------------------------------
    T.begin("fcvideo", "Bild wird zusammengesetzt")
    out_size = None
    if not smart and job.fc_res not in ("", "keep"):
        h = int(job.fc_res)
        if h < m_v["height"] - 8 or h > m_v["height"] + 8:
            MW, MH = disp_size(m_v)
            out_size = (int(round(MW * h / MH / 2)) * 2, h)
    vb = VideoBuilder(job, m_v, e_v, parts, gops, m_pts, tmp, log, e_kind, efil, smart, vfr, out_size)
    vb.plan_pieces()
    n_copy = sum(pc["n"] for pc in vb.pieces if pc["kind"] == "copy")
    n_all = sum(pc["n"] for pc in vb.pieces)
    log(f"Fan-Cut Bild: {len(vb.pieces)} Stück(e); " + (
        f"{n_copy * 100 / max(1, n_all):.1f} % der Bilder unverändert kopiert (Smart-Cut)" if smart else
        "komplett neu kodiert"))
    video, vtxt = None, ""
    # Höchstens ein zweiter Durchgang – und nur, wenn er etwas ändern kann (fehlerhafte kopierte Stücke werden
    # dann neu kodiert bzw. bei einem Fehler im Smart-Cut alles neu kodiert). Kein blindes Wiederholen.
    for attempt in range(2):
        try:
            video = vb.build(T.part(0.0, 0.8, "Stücke werden erstellt"))
            T.update(0.8, "Bild wird geprüft")
            ok, bad, vtxt = verify_video(video, m_v, parts, vb.pieces, log, T.part(0.8, 1.0))
            if ok:
                break
            if attempt == 1 or not bad:
                warns.append(f"Fan-Cut Bildprüfung: {vtxt} – bitte die Übergänge im fertigen Film ansehen.")
                break
            log(f"Fan-Cut Bildprüfung: {vtxt}; {len(bad)} kopierte(s) Stück(e) weichen ab und werden neu kodiert.")
            vb.plan_pieces(force_enc={vb.pieces[i]["pi"] for i in bad})
        except ff.Cancelled:
            raise
        except Exception as e:      # noqa: BLE001
            ff.dbg(f"[Fan-Cut] Bild-Durchgang {attempt + 1} fehlgeschlagen: {e}")
            if attempt == 1 or not smart or getattr(e, "piece_kind", "") == "ence":
                raise
            msg = "Smart-Cut ergab einen Fehler – die Hauptfassung wird komplett neu kodiert."
            warns.append(msg)
            log(msg)
            smart = False
            vb.smart = False
            vb.plan_pieces()
    info.update(smart=smart, copied=n_copy if smart else 0, frames=n_all, pieces=len(vb.pieces), vfr=vfr,
                e_kind=e_kind, frame=frame_txt, color=bool(color_lut), color_txt=color_txt, total=total,
                inserts=[dict(e0=p["a"] - ea["start_time"], e1=p["b"] - ea["start_time"], t0=p["T0"], t1=p["T1"],
                              speed=p["speed"], ext=bool(p.get("ext_file"))) for p in e_parts],
                m=dict(codec=m_v["codec"], w=m_v["width"], h=m_v["height"], fps=float(m_v["fps"])),
                e=dict(codec=e_v["codec"], w=e_v["width"], h=e_v["height"], fps=float(e_v["fps"])))
    lines.append(f"Bild: {vtxt}" if vtxt else "Bild: zusammengesetzt")

    # --- Ton ---------------------------------------------------------------------
    T.begin("fcaudio", "Tonspuren werden zusammengesetzt")
    audio_files = []
    m_ts = "mpegts" in de_info.get("format_name", "")
    e_ts = "mpegts" in en_info.get("format_name", "")
    for ti, mt in enumerate(de_info["audio"]):
        et = _pick_e_track(mt, en_info, job.en_track)
        fmt = O.resolve_format(O.SAME_AS_GERMAN, mt)
        spec = O.FORMATS[fmt]
        C = PL.pick_channels(job, mt, et, spec, warns if ti == 0 else None)
        layout = O.LAYOUTS[C]
        up = getattr(job, "upmix", True)
        note = PL.pseudo_note(int(mt["channels"]), C) if up else ""
        SR = mt["sample_rate"] if mt["sample_rate"] in (44100, 48000, 96000) else 48000
        if spec.get("srs") and SR not in spec["srs"]:
            SR = 48000 if 48000 in spec["srs"] else spec["srs"][-1]
        same = mt["codec"] in ("ac3", "eac3", "dts", "aac", "opus", "mp3") and C <= int(mt["channels"])
        br = O.default_bitrate(fmt, C, mt, same)
        out = os.path.join(tmp, f"fc_ton_{ti}.{spec['ext']}")
        title = mt.get("title") or ""
        if note:
            title = PL.with_note(title, note) if title else note
            log(f"Tonspur {ti + 1} ({mt['lang']}): {ff.describe_audio(mt)} – wird auf {layout} hochgerechnet.")
        wcmd = O.writer_cmd(fmt, C, SR, br, out, lang=mt["lang"], title=title)
        delay = PL.calibrate_delay(fmt, C, SR, br, tmp, True)
        m_pre = ([PL.TS_FIX] if m_ts else []) + (PL.pseudo_filter(int(mt["channels"]), C) if up else [])
        m_cmd = ff.decode_cmd(job.de_path, mt["rel"], SR, layout, pre_filters=m_pre)
        e_pre = ([PL.TS_FIX] if e_ts else []) + (PL.pseudo_filter(int(et["channels"]), C) if up else [])
        e_cmd = ff.decode_cmd(job.en_path, et["rel"], SR, layout, pre_filters=e_pre)
        w = subprocess.Popen(wcmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, **ff._POPEN_KW)
        n_total = int(round(total * SR))
        sink = PL._Sink(w, n_total, delay)
        try:
            assemble_audio(parts, m_cmd, e_cmd, C, SR, sink, mt["start_time"], et["start_time"],
                           T.part(ti / len(de_info["audio"]), (ti + 1) / len(de_info["audio"]),
                                  f"Tonspur {ti + 1}/{len(de_info['audio'])}"))
            sink.finish(C)
        finally:
            try:
                w.stdin.close()
            except OSError:
                pass
            err = w.stderr.read().decode("utf-8", "replace")
            rc = w.wait()
        if rc != 0:
            raise RuntimeError(f"Tonspur {ti + 1} konnte nicht kodiert werden:\n{err[-1200:]}")
        audio_files.append(dict(path=out, lang=mt["lang"], title=title, default=mt.get("default", False),
                                e_lang=et["lang"], e_rel=et["rel"]))
        log(f"Tonspur {ti + 1} ({mt['lang']}, {fmt}, {layout}): eingesetzte Szenen aus Ergänzungs-Spur "
            f"{et['rel'] + 1} ({et['lang']})")
    if de_info["audio"] and not any(a["default"] for a in audio_files):
        audio_files[0]["default"] = True

    # --- Untertitel, Kapitel ------------------------------------------------------
    T.begin("fcmux", "Untertitel, Kapitel und MKV")
    m_info = dict(de_info)
    subs = m_subtitles(job, m_info, parts, tmp, log, warns)
    for cues, lang3, title in forced_sets:
        mc = map_cues(parts, [(a + ea["start_time"], b + ea["start_time"], t) for a, b, t in cues], "e")
        if mc:
            pth = os.path.join(tmp, f"fc_forced_{lang3}.srt")
            write_srt(pth, mc)
            subs.append((pth, lang3, f"Forced (eingesetzte Szenen, {lang3})", True, True, 0.0))
            log(f"Forced-Untertitel für die eingesetzten Szenen ({lang3}): {len(mc)} Zeilen.")
    chap = None
    if job.chapters:
        chs = m_chapters(m_info, parts, "Szene aus der Ergänzung")
        if chs:
            if chs[0][0] > 0.5:
                chs.insert(0, (0.0, "Anfang"))
            chap = os.path.join(tmp, "fc_chapters.txt")
            O.write_chapters(chap, chs, total)
    final = os.path.join(job.out_dir, f"{stem}.mkv")
    mux(video, m_v, de_info, audio_files, subs, chap, final, job, T.update)
    log(f"Fertig: {final}")
    T.update(1.0)
    info["subs"] = len(subs)
    info["audio"] = len(audio_files)
    return dict(output=final, lines=lines, problems=problems, info=info, parts=parts, audio=audio_files,
                m_v=m_v, e_v=e_v, subs=subs)


def mux(video, m_v, m_info, audio_files, subs, chap, out, job, P=None):
    cmd = [ff.FFMPEG, "-v", "error", "-y", "-i", video]
    idx = 1
    a_idx = []
    for a in audio_files:
        cmd += ["-i", a["path"]]
        a_idx.append(idx)
        idx += 1
    s_idx = []
    for sb in subs:
        if sb[5]:
            cmd += ["-itsoffset", f"{sb[5]:.6f}"]
        cmd += ["-i", sb[0]]
        s_idx.append(idx)
        idx += 1
    chap_idx = None
    if chap:
        cmd += ["-i", chap]
        chap_idx = idx
        idx += 1
    att_idx = idx                       # Anhänge (Schriften für ASS) aus der Hauptfassung
    cmd += ["-i", m_v["path"]]
    cmd += ["-map", "0:v"] + sum((["-map", f"{i}:a"] for i in a_idx), []) + \
        sum((["-map", f"{i}:s"] for i in s_idx), []) + ["-map", f"{att_idx}:t?", "-c", "copy",
                                                        "-map_metadata", f"{att_idx}", "-map_chapters",
                                                        str(chap_idx if chap_idx is not None else -1)]
    vt = None
    try:
        p = ff.run([ff.FFPROBE, "-v", "error", "-select_streams", "V:0", "-show_entries", "stream_tags=title,language",
                    "-of", "json", m_v["path"]], check=False)
        vt = (json.loads(p.stdout).get("streams") or [{}])[0].get("tags", {})
    except Exception:      # noqa: BLE001
        vt = {}
    for k in ("language", "title"):
        if vt.get(k):
            cmd += ["-metadata:s:v:0", f"{k}={vt[k]}"]
    cmd += ["-disposition:a", "0"]
    for n, a in enumerate(audio_files):
        cmd += [f"-metadata:s:a:{n}", f"language={a['lang']}", f"-metadata:s:a:{n}", f"title={a['title']}"]
        if a["default"]:
            cmd += [f"-disposition:a:{n}", "default"]
    if subs:
        cmd += ["-disposition:s", "0"]
        for n, (pth, lang, title, forced, default, off) in enumerate(subs):
            d = "+".join(x for x, on in (("forced", forced), ("default", default)) if on) or "0"
            cmd += [f"-disposition:s:{n}", d, f"-metadata:s:s:{n}", f"language={lang}",
                    f"-metadata:s:s:{n}", f"title={title}"]
    if job.mkv_title.strip():
        cmd += ["-metadata", f"title={job.mkv_title.strip()}"]
    for k, v in (job.mkv_ids or ()):
        if v:
            cmd += ["-metadata", f"{k}={v}"]
    cmd += [out]
    ff.dbg(f"[Fan-Cut] {ff.cmd_str(cmd)}")
    p = ff.run(cmd, check=False)
    if p.returncode != 0:
        raise RuntimeError("MKV konnte nicht geschrieben werden:\n" + p.stderr[-1500:])


# ---------------------------------------------------------------------------
# Kontrolle der fertigen Datei
# ---------------------------------------------------------------------------
def _snip(path, rel, t, d, sr=8000, fstart=0.0):
    cmd = [ff.FFMPEG, "-v", "error", "-nostdin", "-ss", f"{max(0.0, t - fstart):.4f}", "-i", path,
           "-map", f"0:a:{rel}", "-t", f"{d:.4f}", "-ac", "1", "-ar", str(sr), "-f", "f32le", "pipe:1"]
    p = subprocess.run(cmd, capture_output=True, check=False, **ff._POPEN_KW)
    return np.frombuffer(p.stdout, np.float32)


def verify_final(final, r, m_info, e_info, log, P=None):
    """Länge Bild/Ton, Ton-Synchronität an den Teilen der Hauptfassung und an den eingesetzten Szenen."""
    from . import analysis as A
    lines, problems = [], []
    parts = r["parts"]
    info = ff.probe(final)
    total = parts[-1]["T1"]
    fd = 1.0 / float(r["m_v"]["fps"])
    vdur = info["video"][0]["duration"] if info["video"] else 0
    if not info["video"]:
        problems.append("Kein Video in der fertigen Datei")
    elif abs(vdur - total) > 2 * fd + 0.05:
        problems.append(f"Bildlänge {vdur:.3f} s statt {total:.3f} s")
    else:
        lines.append(f"Bildlänge {ff.fmt_time(vdur)} wie geplant")
    if len(info["audio"]) != len(r["audio"]):
        problems.append(f"{len(info['audio'])} statt {len(r['audio'])} Tonspuren")
    for a in info["audio"]:
        if abs(a["duration"] - total) > 0.1:
            problems.append(f"Tonspur {a['rel'] + 1}: Länge {a['duration']:.3f} s statt {total:.3f} s")
    # Synchronität: Hauptfassung
    SR = 8000
    devs = []
    mp = [p for p in parts if p["src"] == "m" and p["T1"] - p["T0"] > 8]
    pick = mp if len(mp) <= 8 else [mp[int(i * (len(mp) - 1) / 7)] for i in range(8)]
    a0 = m_info["audio"][0] if m_info["audio"] else None
    fstart = info["start_time"]
    for k, p in enumerate(pick):
        if a0 is None:
            break
        T = (p["T0"] + p["T1"]) / 2
        x = _snip(final, 0, T - 1.5, 3.0, SR, fstart)
        y = _snip(m_info["path"], a0["rel"], p["a"] + (T - p["T0"]) - 1.7, 3.4, SR, m_info["start_time"])
        if len(x) > SR * 2 and len(y) > len(x) and np.std(x) > 1e-4:
            lag, q = A.gcc_lag(x, y)
            if q >= 6:
                devs.append((lag - 0.2 * SR) / SR * 1000)
        if P:
            P(0.6 * (k + 1) / max(1, len(pick)))
    if devs:
        mx = max(abs(d) for d in devs)
        (lines if mx <= 2 * 1000 / SR + 1 else problems).append(
            f"Ton an {len(devs)} Stellen der Hauptfassung: Abweichung höchstens {mx:.1f} ms")
    # eingesetzte Szenen (Tonhöhe angepasst = gleiche Umrechnung wie beim Lesen mit anderer Abtastrate)
    devs = []
    ep = [p for p in parts if p["src"] == "e" and p["T1"] - p["T0"] > 4 and p["mode"] == "resample"
          and not p.get("sil")]
    af = r["audio"][0] if r["audio"] else None
    for k, p in enumerate(ep[:6]):
        et = e_info["audio"][af["e_rel"]]
        T = (p["T0"] + p["T1"]) / 2
        x = _snip(final, 0, T - 1.5, 3.0, SR, fstart)
        sr_e = int(round(SR * p["speed"]))
        te = p["a"] + (T - p["T0"]) / p["speed"]
        y = _snip(e_info["path"], et["rel"], te - 1.7 / p["speed"], 3.4 / p["speed"], sr_e, e_info["start_time"])
        if len(x) > SR * 2 and len(y) > len(x) and np.std(x) > 1e-4:
            lag, q = A.gcc_lag(x, y)
            if q >= 6:
                devs.append((lag - 0.2 * SR) / SR * 1000)
        if P:
            P(0.6 + 0.4 * (k + 1) / max(1, len(ep[:6])))
    if devs:
        mx = max(abs(d) for d in devs)
        (lines if mx <= 2 * 1000 / SR + 1 else problems).append(
            f"Ton an {len(devs)} eingesetzten Szenen: Abweichung höchstens {mx:.1f} ms")
    lines.append(f"{len(info['audio'])} Tonspur(en), {len(info['subs'])} Untertitelspur(en), "
                 f"{len(info['chapters'])} Kapitel")
    for ln in lines:
        log("  ✓ " + ln)
    for ln in problems:
        log("  ✗ " + ln)
    return dict(ok=not problems, lines=lines, problems=problems)


# ---------------------------------------------------------------------------
# Vor dem Kontrollfenster: doppelte und sehr kurze Einsätze erkennen
# ---------------------------------------------------------------------------
DUP_FPS = 2.0                     # Proben je Sekunde in den Einsätzen
DUP_WIN = 4.0                     # Bildfolge (s), die am Stück in der Hauptfassung vorkommen muss
DUP_FAR = 3.0                     # Gegenprobe: „fremde“ Stelle = mehr als so viele Sekunden daneben
DUP_SEP = 0.15                    # so weit müssen gleiche und fremde Stellen auseinanderliegen
DUP_SPREAD = 1.0                  # Lage in der Hauptfassung darf innerhalb der Stelle höchstens so schwanken (s)


def _e_vectors(e_v, m_v, reg, mcrop, t0, dur, deint, fps=DUP_FPS):
    """Bilder der Ergänzung im Ausschnitt der Hauptfassung (wie deren Fingerabdrücke: ohne Balken, 16×9 Blöcke)."""
    from . import video as VID
    W_, H_ = VID.W, VID.H
    chain = (["yadif=0"] if deint else []) + [f"fps={fps}"] + region_filter(reg, e_v, m_v)
    if mcrop:
        cw, ch, cx, cy = mcrop
        chain.append(f"crop={cw}:{ch}:{cx}:{cy}")
    chain += [f"scale={W_}:{H_}:flags=area", "format=gray"]
    cmd = [ff.FFMPEG, "-v", "error", "-nostdin", "-ss", f"{max(0.0, t0 - e_v['fstart']):.3f}", "-i", e_v["path"],
           "-map", "V:0", "-t", f"{dur:.3f}", "-vf", ",".join(chain), "-f", "rawvideo", "pipe:1"]
    p = subprocess.run(cmd, capture_output=True, check=False, **ff._POPEN_KW)
    n = len(p.stdout) // (W_ * H_)
    if n == 0:
        return np.zeros((0, 128), np.float32), np.zeros(0), np.zeros(0)
    fr = np.frombuffer(p.stdout[:n * W_ * H_], np.uint8).reshape(n, H_, W_)
    vec = VID.block_vectors(fr)
    flat = fr.reshape(n, -1).std(1) < 6          # schwarze/einfarbige Bilder sagen nichts
    times = t0 + (np.arange(n) + 0.5) / fps
    return vec, times, flat


def check_inserts(job, res, segs, en_info, de_info, ea, da, log, warns, T=None):
    """Stellen, die die Analyse als „fehlt in der Hauptfassung“ eingestuft hat, über das Bild nachprüfen:
    - kommt die Stelle doch in der Hauptfassung vor (anderer Ton, andere Musik, Workprint …), wird sie NICHT
      eingesetzt (fc_skip="doppelt") – sonst liefe die Szene zweimal,
    - Einsätze kürzer als job.fc_min_s werden nicht automatisch eingesetzt (fc_skip="kurz").
    Beides ist im Kontrollfenster markiert und per Rechtsklick umschaltbar. Ermittelt dabei auch den Ausschnitt
    (res["fc_look"]), damit er später nicht noch einmal berechnet werden muss."""
    from . import video as VID
    P = (T.update if T else (lambda *a: None))
    ins = [s for s in segs if s["src"] != "de" and not s.get("glitch")]
    if not ins or not en_info["video"] or not de_info["video"]:
        return segs
    m_v, e_v = probe_video(job.de_path), probe_video(job.en_path)
    e_kind = measure_fields(e_v)
    P(0.05)
    mbars = bars(m_v)
    pairs = look_pairs(res, segs, da, ea)
    reg, frame_txt = analyze_look(job, m_v, e_v, e_kind, pairs, mbars, log)
    res["fc_look"] = dict(reg=reg, txt=frame_txt, mbars=mbars, e_kind=e_kind, auto=job.fc_frame == "auto",
                          variants=dict(LOOK_VARIANTS))
    P(0.25)
    vG = res.get("vG")
    seg_split = segs
    if vG is None or not len(getattr(vG, "vec", [])):
        warns.append("Fan-Cut: Bildvergleich nicht möglich – doppelte Szenen können nicht erkannt werden.")
    else:
        mcrop = VID.detect_crop(job.de_path, de_info["video"][0]["rel"],
                                de_info["video"][0].get("duration") or de_info["duration"])
        if not (mcrop and mcrop[0] > 16 and mcrop[1] > 16):
            mcrop = None
        deint = e_kind != "progressive"
        st = max(1, int(round(vG.fps / 5)))
        Mt = vG.t[::st]                       # mögliche Lagen in der Hauptfassung (etwa 5 je Sekunde)
        e0 = ea["start_time"]
        nw = int(round(DUP_WIN * DUP_FPS))
        # Maßstab: Bildfolgen an bekannt gleichen Stellen gegen Bildfolgen an fremden Stellen
        good, imp = [], []
        de_segs = sorted([s for s in segs if s["src"] == "de" and s["b"] - s["a"] > DUP_WIN + 4],
                         key=lambda s: -(s["b"] - s["a"]))[:12]
        for s in de_segs:
            mid = (s["a"] + s["b"]) / 2
            vec, tt, flat = _e_vectors(e_v, m_v, reg, mcrop, mid - DUP_WIN / 2 + e0, DUP_WIN, deint)
            if len(vec) < nw * 0.8:
                continue
            tt = tt - e0
            o_true = np.array([s["d"]])
            g = _seq_scores(vec, tt, flat, vG, o_true)
            if g is None or not np.isfinite(g[0]):
                continue
            offs = Mt - tt[0]
            sc = _seq_scores(vec, tt, flat, vG, offs[np.abs(offs - s["d"]) > DUP_FAR])
            good.append(float(g[0]))
            if sc is not None and np.isfinite(sc).any():
                imp.append(float(np.nanmax(sc)))
        P(0.35)
        thr = None
        if len(good) < 4:
            warns.append("Fan-Cut: zu wenige gemeinsame Bilder – doppelte Szenen können nicht erkannt werden.")
            log("Fan-Cut: Doppel-Prüfung übersprungen (zu wenige gemeinsame Bilder).")
        else:
            g_lo, g_med = float(np.percentile(good, 20)), float(np.median(good))
            i_hi = float(np.max(imp)) if imp else 0.0
            log(f"Fan-Cut: Bildfolgen-Vergleich gleiche Stellen {g_med:.2f} (20 %: {g_lo:.2f}), ähnlichste fremde "
                f"Stelle {i_hi:.2f}")
            if g_lo - i_hi < DUP_SEP:
                warns.append("Fan-Cut: Die Bilder beider Fassungen sind zu verschieden (oder der Film zu "
                             "gleichförmig), um doppelte Szenen sicher zu erkennen – es wird nichts als doppelt "
                             "aussortiert. Bitte im Kontrollfenster prüfen.")
                log("Fan-Cut: Doppel-Prüfung übersprungen – gleiche und fremde Stellen nicht sicher trennbar.")
            else:
                thr = float(np.clip(i_hi + 0.5 * (g_lo - i_hi), 0.5, 0.98))
                log(f"Fan-Cut: Schwelle für „schon vorhanden“ {thr:.2f}")
        if thr is not None:
            total = sum(s["b"] - s["a"] for s in ins)
            done = 0.0
            dups = []          # (a, b, M-Zeit) in Zeit der Ergänzung (Tonspur)
            for s in ins:
                L = s["b"] - s["a"]
                if L >= DUP_WIN:
                    vec, tt, flat = _e_vectors(e_v, m_v, reg, mcrop, s["a"] + e0, L, deint)
                    tt = tt - e0
                    hits = []          # (Fenster-Anfang, -Ende, Versatz)
                    for k in range(0, max(1, len(vec) - nw + 1), max(1, nw // 4)):
                        w = slice(k, k + nw)
                        if len(vec[w]) < nw * 0.8:
                            continue
                        offs = Mt - tt[k]
                        sc = _seq_scores(vec[w], tt[w], flat[w], vG, offs)
                        if sc is None or not np.isfinite(sc).any():
                            continue
                        b = int(np.nanargmax(sc))
                        if sc[b] >= thr:
                            hits.append((float(tt[w][0]), float(tt[w][-1]), float(offs[b])))
                    dups += _dup_runs(hits)
                done += L
                P(0.35 + 0.6 * done / max(1e-6, total))
                if ff.CANCEL.is_set():
                    raise ff.Cancelled()
            if dups:
                seg_split = _mark(segs, dups, "doppelt")
                tot = sum(b - a for a, b, _ in dups)
                log(f"Fan-Cut: {len(dups)} Stelle(n) ({tot:.0f} s) kommen laut Bild schon in der Hauptfassung vor – "
                    "sie werden NICHT eingesetzt (im Kontrollfenster grau, per Rechtsklick umschaltbar).")
                for a, b, tm in dups[:20]:
                    ff.dbg(f"[Fan-Cut] doppelt: Ergänzung {ff.fmt_time(a)}–{ff.fmt_time(b)} ≈ Hauptfassung "
                           f"{ff.fmt_time(tm)}")
    # sehr kurze Einsätze
    out = _short(seg_split, float(getattr(job, "fc_min_s", 3.0) or 0.0))
    n_short = sum(1 for s in out if s.get("fc_skip") == "kurz")
    if n_short:
        log(f"Fan-Cut: {n_short} Einsatz/Einsätze kürzer als {job.fc_min_s:g} s werden nicht automatisch "
            "eingesetzt (im Kontrollfenster grau, per Rechtsklick einsetzbar).")
    # Plausibilität: wie viel der Hauptfassung wurde wiedergefunden?
    r = float(res.get("ratio", 1.0))
    m_found = sum(s["b"] - s["a"] for s in out if s["src"] == "de") / max(1e-6, r)
    m_dur = de_info["audio"][da["rel"]]["duration"] if de_info["audio"] else 0
    ins_keep = sum(s["b"] - s["a"] for s in out if s["src"] != "de" and not s.get("glitch") and
                   not s.get("fc_skip"))
    res["fc_stats"] = dict(m_found=m_found, m_dur=m_dur, ins=ins_keep)
    if m_dur and m_found < 0.8 * m_dur:
        msg = (f"Fan-Cut: Nur {m_found / m_dur * 100:.0f} % der Hauptfassung wurden in der Ergänzung sicher "
               f"wiedergefunden, eingesetzt würden {ins_keep / 60:.1f} min. Die Zuordnung ist unsicher – bitte im "
               "Kontrollfenster genau prüfen (graue Stellen werden nicht eingesetzt).")
        warns.append(msg)
        log(msg)
    P(1.0)
    return out


def _seq_scores(vec, tt, flat, vG, offs):
    """Mittlere Ähnlichkeit einer Bildfolge der Ergänzung (Zeiten tt) mit der Hauptfassung bei jedem Versatz
    in offs (Hauptfassungs-Zeit = tt + Versatz). NaN, wo zu wenige Bilder vergleichbar sind."""
    ok = ~flat
    if ok.sum() < 3 or not len(offs):
        return None
    V, T = vec[ok], tt[ok]
    out = np.full(len(offs), np.nan, np.float32)
    for c0 in range(0, len(offs), 2000):
        o = offs[c0:c0 + 2000]
        idx = vG.idx(T[None, :] + o[:, None])
        val = idx >= 0
        sims = np.einsum("onk,nk->on", vG.vec[np.clip(idx, 0, None)], V)
        n = val.sum(1)
        sc = (sims * val).sum(1) / np.maximum(n, 1)
        sc[n < 0.8 * len(T)] = np.nan
        out[c0:c0 + 2000] = sc
    return out


def _dup_runs(hits):
    """Überlappende Fenster mit gleichbleibender Lage in der Hauptfassung zu Stellen zusammenfassen."""
    runs = []
    for a, b, o in hits:
        if runs and a <= runs[-1][1] + 0.6 and abs(o - runs[-1][2]) <= DUP_SPREAD:
            runs[-1][1] = max(runs[-1][1], b)
        else:
            runs.append([a, b, o])
    return [(a - 0.5 / DUP_FPS, b + 0.5 / DUP_FPS, (a + b) / 2 + o) for a, b, o in runs]


def _mark(segs, ranges, why):
    """Einsatz-Stücke an den Grenzen von ranges teilen und die Teile darin mit fc_skip markieren."""
    out = []
    for s in segs:
        if s["src"] == "de" or s.get("glitch"):
            out.append(s)
            continue
        cuts = sorted({x for a, b, _ in ranges for x in (a, b) if s["a"] < x < s["b"]})
        bounds = [s["a"]] + cuts + [s["b"]]
        for a, b in zip(bounds, bounds[1:]):
            if b - a < 1e-3:
                continue
            p = dict(s, a=a, b=b)
            mid = (a + b) / 2
            hitr = next((r for r in ranges if r[0] <= mid < r[1]), None)
            if hitr:
                p["fc_skip"] = why
                p["fc_dup_m"] = hitr[2]
            out.append(p)
    return out


def _short(segs, min_s):
    """Zusammenhängende Einsätze (ohne übersprungene) kürzer als min_s markieren."""
    if min_s <= 0:
        return segs
    out = [dict(s) for s in segs]
    i = 0
    while i < len(out):
        s = out[i]
        if s["src"] == "de" or s.get("glitch") or s.get("fc_skip"):
            i += 1
            continue
        j = i
        while j + 1 < len(out) and out[j + 1]["src"] != "de" and not out[j + 1].get("glitch") and \
                not out[j + 1].get("fc_skip"):
            j += 1
        if out[j]["b"] - out[i]["a"] < min_s:
            for k in range(i, j + 1):
                out[k]["fc_skip"] = "kurz"
        i = j + 1
    return out


# ---------------------------------------------------------------------------
# Vor dem Start: geht Smart-Cut? Sonst Dauer schätzen und fragen
# ---------------------------------------------------------------------------
def _fmt_dur(sec):
    m = int(round(sec / 60))
    return f"{m // 60} Std. {m % 60:02d} Min." if m >= 60 else f"{max(1, m)} Min."


def preflight(job, de_info, log, warns, ask=None):
    """Kann die Hauptfassung per Smart-Cut verlustfrei geschnitten werden? Wenn nicht (oder „komplett neu“ gewählt):
    Kodier-Tempo kurz messen, Dauer schätzen und VOR der langen Analyse fragen."""
    try:
        m_v = probe_video(job.de_path)
    except Exception as e:      # noqa: BLE001
        ff.dbg(f"[Fan-Cut] Vorprüfung nicht möglich: {e}")
        return
    why = None
    if job.fc_smart and m_v["codec"] not in SMART_CODECS:
        cn = {"mpeg2video": "MPEG-2", "vc1": "VC-1", "mpeg4": "MPEG-4 (XviD/DivX)", "av1": "AV1", "vp9": "VP9",
              "wmv3": "WMV"}.get(m_v["codec"], m_v["codec"].upper())
        why = (f"Die Hauptfassung ist {cn} – Smart-Cut geht nur mit H.264 oder HEVC. "
               "Die Hauptfassung muss komplett neu kodiert werden.")
    elif not job.fc_smart:
        why = "„Komplett neu kodieren“ ist gewählt."
    if why is None:
        return
    # Tempo messen: 4 s aus der Mitte mit den gewählten Einstellungen
    enc, _ = enc_args(m_v, job.fc_encoder, job.fc_crf, job.fc_preset, False)
    n_test = int(round(4 * float(m_v["fps"])))
    vf = ["setsar=1"]
    if job.fc_res not in ("", "keep"):
        try:
            h = int(job.fc_res)
            MW, MH = disp_size(m_v)
            vf.insert(0, f"scale={int(round(MW * h / MH / 2)) * 2}:{h}")
        except ValueError:
            pass
    import time
    cmd = [ff.FFMPEG, "-v", "error", "-y", "-ss", f"{max(0.0, m_v['duration'] * 0.5):.1f}", "-i", job.de_path,
           "-map", "V:0", "-frames:v", str(n_test), "-vf", ",".join(vf)] + enc + ["-an", "-f", "null", "-"]
    t0 = time.time()
    p = ff.run(cmd, check=False)
    dt = time.time() - t0
    if p.returncode != 0 or dt <= 0:
        est = None
    else:
        fps_enc = n_test / max(0.2, dt - 0.3)                     # Startzeit abziehen
        frames = m_v["duration"] * float(m_v["fps"])
        est = frames / fps_enc * 1.15                             # + eingesetzte Szenen, Prüfung
    names = ENCODERS.get(job.fc_encoder, job.fc_encoder)
    txt = why + "\n\n" + (f"Geschätzte Dauer nur fürs Kodieren des Bildes auf diesem PC ({names}, Tempo "
                          f"„{job.fc_preset}“): etwa {_fmt_dur(est)} (Schätzung)." if est else
                          "Die Dauer konnte nicht geschätzt werden.")
    tips = []
    if job.fc_encoder.startswith("x26") and job.fc_preset in ("slow", "slower", "veryslow"):
        tips.append("Tempo „fast“ oder „medium“ ist meist zwei- bis dreimal so schnell (kaum sichtbarer Unterschied)")
    if not job.fc_encoder.startswith("nvenc"):
        tips.append("mit einer NVIDIA-Grafikkarte ist NVENC ein Vielfaches schneller")
    if tips:
        txt += "\nSchneller geht es: " + "; ".join(tips) + " (Reiter „Fan-Cut“)."
    log("Fan-Cut: " + txt.replace("\n\n", " ").replace("\n", " "))
    if ask is not None and not ask(txt + "\n\nTrotzdem starten?"):
        raise ff.Cancelled()
