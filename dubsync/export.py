"""Teile und Schnittlisten ausgeben – zum Nachbearbeiten in Schnittprogrammen.

- Schnittliste der fertigen Fassung (Zeitleiste = Referenz): jedes Stück der neuen Spur als Ereignis, mit
  Bild und Ton aus der Datei, aus der es stammt (Referenz bzw. anzupassende Fassung).
- Fanedit-Schnittliste (Zeitleiste = anzupassende Fassung): das Bild der Referenz (z. B. HD) in der
  Schnittfolge der anzupassenden Fassung; Teile, die es nur dort gibt, kommen aus deren eigenem Bild.
- Formate: CMX3600-EDL (DaVinci Resolve, Premiere, Avid …) und OpenTimelineIO (.otio – Resolve, Kdenlive,
  OTIO-Werkzeuge). Tempo-Unterschiede (z. B. PAL) stehen nur in der OTIO-Datei (EDL kennt das nicht sauber).
- Einzeldateien: jedes Stück fortlaufend nummeriert als eigene MKV (Bild + Ton), wahlweise bildgenau neu
  kodiert oder schnell ohne Neukodieren (dann nur an Schlüsselbildern genau)."""
import json
import os
import pathlib
from fractions import Fraction

from . import ff

PART_MODES = {"none": "Aus", "list": "Schnittliste (EDL + OTIO)",
              "exact": "Schnittliste + Einzeldateien (bildgenau, neu kodiert)",
              "fast": "Schnittliste + Einzeldateien (schnell, nur an Schlüsselbildern genau)"}


def fps_of(video_info, default=25.0):
    try:
        v = (video_info or {}).get("video") or []
        r = v[0].get("fps") if v else None
        if r and "/" in str(r):
            n, d = str(r).split("/")
            f = float(Fraction(int(n), int(d)))
        else:
            f = float(r or 0)
        return f if 5 <= f <= 121 else default
    except Exception:      # noqa: BLE001
        return default


# ---------------------------------------------------------------------------
# Teile bestimmen
# ---------------------------------------------------------------------------
def _adj_fn(ratio, adj_off, adj_time):
    r = float(ratio)
    return adj_time or (lambda x: x / r + adj_off)


def parts_result(segs, ref_path, ref_off, adj_path, adj_off, ratio, labels=("Referenz", "Anzupassen"),
                 adj_time=None, adj_audio=None):
    """Stücke der fertigen Fassung. Zeiten: rec = Zeit der neuen Spur; src = Zeit in der Quelldatei.
    ref_off: Zeit der neuen Spur → Zeit in der Referenz-Datei (Versatz); adj: Datei-Zeit = (t + d) / ratio + adj_off
    (bei schwankendem Tempo: adj_time(t + d)). speed = Wiedergabe-Faktor der Quelle (1 = normal; bei schwankendem
    Tempo der Mittelwert des Stücks). adj_audio: Tonquelle im Takt der neuen Spur (entzerrt) – dann exakt."""
    fn = _adj_fn(ratio, adj_off, adj_time)
    out = []
    for s in segs:
        a, b = float(s["a"]), float(s["b"])
        if b - a < 1e-3:
            continue
        if s["src"] == "de":
            si, so = float(fn(a + s["d"])), float(fn(b + s["d"]))
            p = dict(kind="adj", label=labels[1], path=adj_path, rec_in=a, rec_out=b,
                     src_in=si, src_out=so, speed=(so - si) / (b - a))
            if adj_audio:
                p.update(apath=adj_audio, a_in=a + s["d"])
            out.append(p)
        else:
            out.append(dict(kind="ref" if s["src"] == "en" else "sil",
                            label=labels[0] if s["src"] == "en" else "Stille", path=ref_path, rec_in=a, rec_out=b,
                            src_in=a + ref_off, src_out=b + ref_off, speed=1.0))
    for n, p in enumerate(out, 1):
        p["n"] = n
    return out


def parts_fanedit(segs, ref_path, ref_off, adj_path, adj_off, ratio, adj_dur, labels=("Referenz", "Anzupassen"),
                  adj_time=None, adj_audio=None):
    """Zeitleiste der anzupassenden Fassung (in ihrer Tempo-angepassten Zeit G): wo sie zur Referenz passt,
    Bild der Referenz; dazwischen (nur in der anzupassenden Fassung) ihr eigenes Bild. Ton: immer der der
    anzupassenden Fassung (eigene Spur in der Schnittliste) – bei schwankendem Tempo die entzerrte Spur
    adj_audio (läuft genau im Takt der Zeitleiste)."""
    fn = _adj_fn(ratio, adj_off, adj_time)

    def adj_part(g0, g1):
        si, so = float(fn(g0)), float(fn(g1))
        return dict(kind="adj", label=labels[1], path=adj_path, rec_in=g0, rec_out=g1, src_in=si, src_out=so,
                    speed=(so - si) / max(1e-6, g1 - g0))
    cover = sorted(((s["a"] + s["d"], s["b"] + s["d"], s["a"]) for s in segs if s["src"] == "de"),
                   key=lambda x: x[0])
    out, g = [], 0.0
    for g0, g1, a in cover:
        if g1 <= g + 1e-3:
            continue                                    # schon abgedeckt (doppelt verwendete Stelle)
        if g0 > g + 0.04:                               # nur in der anzupassenden Fassung
            out.append(adj_part(g, g0))
            g = g0
        st = max(g0, g)
        a2 = a + (st - g0)
        out.append(dict(kind="ref", label=labels[0], path=ref_path, rec_in=st, rec_out=g1,
                        src_in=a2 + ref_off, src_out=a2 + (g1 - st) + ref_off, speed=1.0))
        g = g1
    if adj_dur and adj_dur > g + 0.04:
        out.append(adj_part(g, adj_dur))
    for n, p in enumerate(out, 1):
        p["n"] = n
    end = max(adj_dur or 0.0, g)
    if adj_audio:
        audio = dict(kind="adj", label=labels[1], path=adj_audio, rec_in=0.0, rec_out=end, src_in=0.0, src_out=end,
                     speed=1.0)
    else:
        audio = adj_part(0.0, end)
    return out, audio


# ---------------------------------------------------------------------------
# EDL (CMX3600)
# ---------------------------------------------------------------------------
def _tc(t, fps):
    fr = int(round(max(0.0, t) * fps))
    nf = int(round(fps))
    f = fr % nf
    s = fr // nf
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{f:02d}"


def write_edl(path, title, parts, fps, audio_track=None):
    """parts mit Bild und Ton (audio_track=None) oder nur Bild, dazu eine durchgehende Tonspur (Fanedit)."""
    lines = [f"TITLE: {title[:70]}", "FCM: NON-DROP FRAME", ""]
    n = 0
    rec = 0
    for p in parts:
        dur = int(round((p["rec_out"] - p["rec_in"]) * fps))
        if dur <= 0:
            continue
        sin = int(round(p["src_in"] * fps))
        n += 1
        chan = "V" if audio_track is not None else ("AA/V" if p["kind"] != "sil" else "V")
        lines.append(f"{n:03d}  AX       {chan:<5} C        {_tc(sin / fps, fps)} {_tc((sin + dur) / fps, fps)} "
                     f"{_tc(rec / fps, fps)} {_tc((rec + dur) / fps, fps)}")
        lines.append(f"* FROM CLIP NAME: {os.path.basename(p['path'])}")
        lines.append(f"* TEIL {p['n']:03d}: {p['label']}" + (f" (Tempo {p['speed']:.6f})" if abs(p["speed"] - 1)
                                                               > 1e-6 else ""))
        lines.append("")
        rec += dur
    if audio_track is not None:
        a = audio_track
        dur = int(round((a["rec_out"] - a["rec_in"]) * fps))
        sin = int(round(a["src_in"] * fps))
        n += 1
        lines.append(f"{n:03d}  AX       AA    C        {_tc(sin / fps, fps)} {_tc((sin + dur) / fps, fps)} "
                     f"{_tc(0, fps)} {_tc(dur / fps, fps)}")
        lines.append(f"* FROM CLIP NAME: {os.path.basename(a['path'])}")
        lines.append("* TON DER ANZUPASSENDEN FASSUNG (durchgehend)")
        lines.append("")
    with open(path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("\n".join(lines))


# ---------------------------------------------------------------------------
# OpenTimelineIO
# ---------------------------------------------------------------------------
def _rt(v, fps):
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": fps, "value": float(v)}


def _clip(p, fps):
    # OTIO: source_range.duration = Länge auf der Zeitleiste; ein LinearTimeWarp (time_scalar) gibt an, wie
    # schnell die Quelle dabei abläuft (verbrauchte Quelle = Dauer × time_scalar)
    rec_d = (p["rec_out"] - p["rec_in"]) * fps
    try:
        url = pathlib.Path(p["path"]).absolute().as_uri()
    except ValueError:
        url = p["path"]
    c = {"OTIO_SCHEMA": "Clip.1", "name": f"Teil {p['n']:03d} – {p['label']}", "metadata": {},
         "source_range": {"OTIO_SCHEMA": "TimeRange.1", "start_time": _rt(round(p["src_in"] * fps, 3), fps),
                          "duration": _rt(round(rec_d, 3), fps)},
         "media_reference": {"OTIO_SCHEMA": "ExternalReference.1", "name": os.path.basename(p["path"]),
                             "target_url": url, "available_range": None, "metadata": {}},
         "effects": [], "markers": [], "enabled": True}
    if abs(p["speed"] - 1) > 1e-6:
        c["effects"].append({"OTIO_SCHEMA": "LinearTimeWarp.1", "name": "Tempo", "effect_name": "LinearTimeWarp",
                             "time_scalar": p["speed"], "metadata": {}})
    return c


def _track(name, kind, items):
    return {"OTIO_SCHEMA": "Track.1", "name": name, "kind": kind, "metadata": {}, "children": items,
            "source_range": None, "effects": [], "markers": [], "enabled": True}


def write_otio(path, title, parts, fps, audio_track=None):
    v = [_clip(p, fps) for p in parts if p["rec_out"] - p["rec_in"] > 0.5 / fps]
    if audio_track is None:
        a = [_clip(p, fps) if p["kind"] != "sil" else
             {"OTIO_SCHEMA": "Gap.1", "name": "Stille", "metadata": {}, "effects": [], "markers": [],
              "source_range": {"OTIO_SCHEMA": "TimeRange.1", "start_time": _rt(0, fps),
                               "duration": _rt(round((p["rec_out"] - p["rec_in"]) * fps, 3), fps)}}
             for p in parts if p["rec_out"] - p["rec_in"] > 0.5 / fps]
    else:
        a = [_clip(dict(audio_track, n=0, label="Ton der anzupassenden Fassung"), fps)]
    tl = {"OTIO_SCHEMA": "Timeline.1", "name": title, "metadata": {"erstellt_mit": "DubSync"},
          "global_start_time": None,
          "tracks": {"OTIO_SCHEMA": "Stack.1", "name": "tracks", "metadata": {}, "source_range": None,
                     "effects": [], "markers": [], "enabled": True,
                     "children": [_track("V1", "Video", v), _track("A1", "Audio", a)]}}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(tl, f, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------------------
# Einzeldateien
# ---------------------------------------------------------------------------
def export_clips(parts, folder, mode, tracks, progress=None, cancel=None):
    """Jedes Stück als eigene MKV: Teil_001_Referenz.mkv … tracks: {pfad: Tonspur-Index (a:N)}.
    mode „exact“: bildgenau neu kodiert (x264 CRF 16, Ton FLAC), Tempo der Quelle angeglichen;
    mode „fast“: ohne Neukodieren (Schnitt nur an Schlüsselbildern genau, Tempo unverändert)."""
    os.makedirs(folder, exist_ok=True)
    total = sum(p["rec_out"] - p["rec_in"] for p in parts) or 1.0
    done = 0.0
    files = []
    for p in parts:
        dur_src = p["src_out"] - p["src_in"]
        if dur_src < 0.02:
            continue
        lab = "".join(ch for ch in p["label"] if ch.isalnum() or ch in " -_").strip().replace(" ", "_")
        name = f"Teil_{p['n']:03d}_{lab}.mkv"
        out = os.path.join(folder, name)
        ai = tracks.get(p["path"], 0)
        cmd = [ff.FFMPEG, "-v", "error", "-y"]
        # -t vor -i: begrenzt die gelesene Quelle (sonst würde bei Tempo-Angleichung zu viel/zu wenig geschnitten);
        # +genpts: XviD/AVI liefert Pakete ohne Zeitstempel
        inp = ["-fflags", "+genpts", "-ss", f"{max(0.0, p['src_in']):.3f}", "-t", f"{dur_src:.3f}",
               "-i", p["path"]]
        amap = f"0:a:{ai}?"
        rec_d = p["rec_out"] - p["rec_in"]
        if p.get("apath"):          # Ton aus der entzerrten Spur (schwankendes Tempo): läuft im Takt der neuen Spur
            inp += ["-ss", f"{max(0.0, p['a_in']):.4f}", "-t", f"{rec_d:.4f}", "-i", p["apath"]]
            amap = "1:a:0"
        if mode == "fast":
            cmd += inp + ["-map", "0:V:0?", "-map", amap, "-c", "copy"]
            if p["kind"] == "sil":
                cmd += ["-an"]
        else:
            sp = p["speed"]
            vf, af = [], []
            if abs(sp - 1) > 1e-6:                   # an das Tempo der Referenz angleichen
                vf.append(f"setpts=PTS/{sp:.9f}")
                if not p.get("apath"):
                    af.append(f"atempo={sp:.9f}")
            if p["kind"] == "sil":
                af.append("volume=0")
            cmd += inp + ["-map", "0:V:0?", "-map", amap, "-c:v", "libx264", "-crf", "16", "-preset", "medium",
                    "-pix_fmt", "yuv420p", "-c:a", "flac"]
            if vf:
                cmd += ["-vf", ",".join(vf)]
            if af:
                cmd += ["-af", ",".join(af)]
        cmd += [out]
        frac0 = done / total
        ff.run_progress(cmd, max(0.1, p["rec_out"] - p["rec_in"]),
                        lambda f, frac0=frac0, p=p: progress and progress(
                            frac0 + f * (p["rec_out"] - p["rec_in"]) / total))
        done += p["rec_out"] - p["rec_in"]
        files.append(out)
        if cancel and cancel():
            break
    return files
