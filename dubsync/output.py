"""Zielformate, Encoder-Aufruf, Untertitel, Kapitel und MKV-Mux."""
import os
import re

from . import ff

# Anzeigename -> Encoder-Einstellungen
FORMATS = {
    "FLAC (verlustfrei, empfohlen)": dict(codec="flac", ext="flac", maxch=8,
                                           args=["-compression_level", "8", "-sample_fmt", "s32"],
                                           rates=None),
    "AC3 (Dolby Digital)": dict(codec="ac3", ext="ac3", maxch=6, args=[],
                                rates={2: "224k", 6: "640k"}, choices=["640k", "448k", "384k", "224k", "192k"]),
    "E-AC3 (Dolby Digital Plus)": dict(codec="eac3", ext="eac3", maxch=6, args=[],
                                       rates={2: "256k", 6: "768k"},
                                       choices=["1536k", "1024k", "768k", "640k", "448k", "256k"]),
    "DTS (Kern, experimentell)": dict(codec="dca", ext="dts", maxch=6, args=["-strict", "-2"],
                                      rates={2: "768k", 6: "1509k"}, choices=["1509k", "1411k", "768k"],
                                      srs=(44100, 48000)),
    "AAC": dict(codec="aac", ext="m4a", maxch=8, args=[], rates={2: "256k", 6: "512k", 8: "768k"},
                choices=["768k", "512k", "384k", "320k", "256k", "192k", "128k"]),
    "Opus": dict(codec="libopus", ext="opus", maxch=8, args=[], rates={2: "192k", 6: "448k", 8: "576k"},
                 choices=["576k", "448k", "320k", "256k", "192k", "128k"], srs=(48000,)),
    "MP3": dict(codec="libmp3lame", ext="mp3", maxch=2, args=[], rates={2: "320k"},
                choices=["320k", "256k", "192k"], srs=(32000, 44100, 48000)),
    "WAV (PCM 24 Bit)": dict(codec="pcm_s24le", ext="wav", maxch=8, args=["-rf64", "auto"], rates=None),
}
SAME_AS_GERMAN = "Wie anzupassende Spur (automatisch)"
FORMAT_NAMES = [SAME_AS_GERMAN] + list(FORMATS)

_CODEC_MAP = {"ac3": "AC3 (Dolby Digital)", "eac3": "E-AC3 (Dolby Digital Plus)",
              "dts": "DTS (Kern, experimentell)", "aac": "AAC", "opus": "Opus", "mp3": "MP3",
              "flac": "FLAC (verlustfrei, empfohlen)"}

LAYOUTS = {1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}


def resolve_format(name, de_stream):
    if name == SAME_AS_GERMAN:
        c = de_stream["codec"]
        if c.startswith("pcm"):
            return "WAV (PCM 24 Bit)"
        return _CODEC_MAP.get(c, "FLAC (verlustfrei, empfohlen)")
    return name


def resolve_channels(choice, de_stream):
    if choice in ("auto", None, ""):
        n = de_stream["channels"]
        if n <= 1:
            return 1
        if n == 2:
            return 2
        return 6 if n <= 6 else 8
    return {"mono": 1, "stereo": 2, "2.0": 2, "5.1": 6, "7.1": 8}[choice]


def default_bitrate(fmt, ch, de_stream=None, same_codec=False):
    spec = FORMATS[fmt]
    if not spec.get("rates"):
        return None
    if same_codec and de_stream and de_stream.get("bit_rate"):
        return f"{max(64, de_stream['bit_rate'] // 1000)}k"
    key = max(k for k in spec["rates"] if k <= max(2, ch)) if any(k <= ch for k in spec["rates"]) \
        else min(spec["rates"])
    return spec["rates"][key]


def writer_cmd(fmt, ch, sr, bitrate, out_path, lang="ger", title="Deutsch (angepasst)"):
    spec = FORMATS[fmt]
    cmd = [ff.FFMPEG, "-v", "error", "-y", "-f", "f32le", "-ar", str(sr), "-ac", str(ch), "-i", "pipe:0",
           "-c:a", spec["codec"]] + spec["args"]
    if bitrate:
        cmd += ["-b:a", bitrate]
    if spec["codec"] == "libopus" and ch > 2:
        cmd += ["-mapping_family", "1"]
    cmd += ["-metadata:s:a:0", f"language={lang}", "-metadata:s:a:0", f"title={title}", out_path]
    return cmd


# ---------------------------------------------------------------------------
# Untertitel
# ---------------------------------------------------------------------------
def _parse_ts(s):
    h, m, rest = s.strip().replace(".", ",").split(":")
    sec, ms = rest.split(",")
    return int(h) * 3600 + int(m) * 60 + int(sec) + int(ms.ljust(3, "0")[:3]) / 1000


def parse_srt(text):
    cues = []
    blocks = re.split(r"\r?\n\s*\r?\n", text.replace("﻿", ""))
    for b in blocks:
        lines = [l for l in b.strip().splitlines()]
        for i, l in enumerate(lines):
            if "-->" in l:
                a, z = l.split("-->")
                try:
                    t0, t1 = _parse_ts(a), _parse_ts(z.split()[0])
                except Exception:
                    break
                txt = "\n".join(lines[i + 1:]).strip()
                if txt:
                    cues.append((t0, t1, txt))
                break
    return cues


def read_text_file(path):
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", "replace")


def extract_sub_track(video_path, rel, tmp_dir):
    out = os.path.join(tmp_dir, f"subs_{rel}.srt")
    ff.run([ff.FFMPEG, "-v", "error", "-y", "-i", video_path, "-map", f"0:s:{rel}", "-c:s", "srt", out])
    return parse_srt(read_text_file(out))


def _ts(t):
    t = max(0.0, t)
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_srt(cues, path):
    with open(path, "w", encoding="utf-8") as f:
        for i, (a, b, t) in enumerate(cues, 1):
            f.write(f"{i}\n{_ts(a)} --> {_ts(b)}\n{t}\n\n")


def forced_cues(cues, inserts, shift):
    """Untertitel, die (in der Zeitachse der englischen Spur) mit eingefügten Stellen überlappen.
    shift: Zeit der Untertitel minus Zeit der englischen Tonspur."""
    out = []
    for a, b, t in cues:
        a2, b2 = a - shift, b - shift
        for s, e in inserts:
            ov = min(b2, e) - max(a2, s)
            if ov > 0.25 * (b2 - a2) or ov > 0.4:
                out.append((a2, b2, t))
                break
    return out


# ---------------------------------------------------------------------------
# Kapitel
# ---------------------------------------------------------------------------
def write_chapters(path, chapters, total):
    chapters = sorted(chapters, key=lambda c: c[0])
    with open(path, "w", encoding="utf-8") as f:
        f.write(";FFMETADATA1\n")
        for i, (st, title) in enumerate(chapters):
            en = chapters[i + 1][0] if i + 1 < len(chapters) else total
            if en <= st:
                en = st + 0.001
            t = title.replace("=", "\\=").replace(";", "\\;").replace("#", "\\#")
            f.write(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={int(st * 1000)}\nEND={int(en * 1000)}\ntitle={t}\n")


# ---------------------------------------------------------------------------
# MKV
# ---------------------------------------------------------------------------
WARN = None   # optional: Funktion für Hinweise im Protokoll/Bericht (setzt die Pipeline)


def mux_mkv(video_info, audios, offset, out_path, keep_orig, default_audio=0, subs=(),
            chapters_path=None, progress=None, meta=None):
    """audios: [(pfad, sprache3, titel)] – neue Spuren (erste = Haupt-Spur).
    meta: zusätzliche Datei-Angaben, z. B. {"title": "…", "IMDB": "tt…", "TMDB": "tv/1428"}.
    default_audio: 0 = erste neue Spur, n = n-te Original-Tonspur (1-basiert).
    subs: [(srt-pfad, sprache3, titel, forced)]; die erste Forced-Spur wird Standard."""
    vp = video_info["path"]
    P = progress or (lambda f: None)
    side = None
    if keep_orig and video_info["subs"]:
        # Original-Untertitel zuerst in eine kleine Zwischendatei: Liest ffmpeg sie aus der großen
        # Videodatei, wartet es dort auf den nächsten Untertitel und schreibt die neue Tonspur als
        # Block weit hinten in die Datei – Player bleiben dann hängen (Fehler bis 1.9.1).
        side = out_path[:-4] + ".untertitel.mks"
        xc = [ff.FFMPEG, "-v", "error", "-y", "-fflags", "+genpts", "-i", vp, "-map", "0:s", "-c", "copy"]
        if any(s["codec"] == "mov_text" for s in video_info["subs"]):
            xc += ["-c:s", "srt"]  # MP4-Untertitel können nicht 1:1 ins MKV
        xc += ["-f", "matroska", side]
        try:
            ff.run_progress(xc, video_info["duration"], lambda f: P(0.3 * f))
        except Exception:
            if os.path.exists(side):
                os.remove(side)
            raise
    try:
        try:
            _mux(video_info, audios, offset, out_path, keep_orig, default_audio, subs, chapters_path,
                 (lambda f: P(0.3 + 0.7 * f)) if side else P, side, meta)
        except RuntimeError as e:
            if not chapters_path:
                raise
            # Notfall: ohne Kapitel noch einmal – lieber eine fertige Datei ohne Kapitel als gar keine
            ff.dbg(f"[MKV] Zusammenfügen fehlgeschlagen, neuer Versuch ohne Kapitel: {str(e)[-300:]}")
            _mux(video_info, audios, offset, out_path, keep_orig, default_audio, subs, None,
                 (lambda f: P(0.3 + 0.7 * f)) if side else P, side, meta)
            if WARN is not None:
                WARN("MKV ohne Kapitel geschrieben – mit Kapiteln hat ffmpeg die Datei nicht schreiben können.")
    finally:
        if side and os.path.exists(side):
            os.remove(side)


def _mux(video_info, audios, offset, out_path, keep_orig, default_audio, subs, chapters_path, P, side,
         meta=None):
    vp = video_info["path"]
    # +genpts: XviD/DivX aus AVI (auch in MKV umverpackt) hat Bilder ohne Zeitstempel. Ohne das bricht ffmpeg
    # beim Zusammenfügen mit „Can't write packet with unknown timestamp“ ab (gemeldet wird dabei oft eine
    # andere Spur, z. B. die neue Tonspur oder die Untertitel). Vorhandene Zeitstempel bleiben unverändert.
    cmd = [ff.FFMPEG, "-v", "error", "-y", "-fflags", "+genpts", "-i", vp]
    idx = 1
    a_idx = []
    for pth, lang, title in audios:
        cmd += ["-itsoffset", f"{offset:.6f}", "-i", pth]
        a_idx.append(idx)
        idx += 1
    s_idx = []
    for sub in subs:
        cmd += ["-itsoffset", f"{offset:.6f}", "-i", sub[0]]
        s_idx.append(idx)
        idx += 1
    side_idx = None
    if side:
        cmd += ["-i", side]
        side_idx = idx
        idx += 1
    chap_idx = None
    if chapters_path:
        cmd += ["-i", chapters_path]
        chap_idx = idx
        idx += 1
    cmd += ["-map", "0:V?"]   # V = echtes Video, ohne Coverbilder (sonst bleibt der Ton in Playern stumm)
    for ai in a_idx:
        cmd += ["-map", f"{ai}:a"]
    if keep_orig:
        cmd += ["-map", "0:a?"]
    for si in s_idx:
        cmd += ["-map", f"{si}:s"]
    if side_idx is not None:
        cmd += ["-map", f"{side_idx}:s"]
    cmd += ["-map", "0:t?", "-c", "copy"]
    if chap_idx is not None:
        cmd += ["-map_chapters", str(chap_idx)]
    cmd += ["-disposition:a", "0"]
    for n, (pth, lang, title) in enumerate(audios):
        cmd += [f"-metadata:s:a:{n}", f"language={lang}", f"-metadata:s:a:{n}", f"title={title}"]
    n_orig = len(video_info["audio"]) if keep_orig else 0
    if not (0 <= default_audio <= n_orig):
        default_audio = 0
    out_a = 0 if default_audio == 0 else len(audios) + default_audio - 1
    cmd += [f"-disposition:a:{out_a}", "default"]
    if s_idx:
        cmd += ["-disposition:s", "0"]
        first_forced = next((n for n, x in enumerate(subs) if x[3]), None)
        for n, (pth, lang, title, forced) in enumerate(subs):
            disp = ("forced+default" if n == first_forced else "forced") if forced else "0"
            cmd += [f"-disposition:s:{n}", disp, f"-metadata:s:s:{n}", f"language={lang}",
                    f"-metadata:s:s:{n}", f"title={title}"]
    for k, v in (meta or {}).items():
        if v:
            cmd += ["-metadata", f"{k}={v}"]
    cmd += [out_path]
    ff.run_progress(cmd, video_info["duration"], P)
