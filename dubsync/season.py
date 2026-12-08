"""Staffeln: Folgen zweier Ordner anhand von S01E02 / 1x02 / Folge 2 zuordnen."""
import os
import re

MEDIA_EXT = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".ts", ".m2ts", ".mts", ".vob", ".mpg", ".mpeg", ".wmv",
             ".webm", ".flv", ".ogm", ".ac3", ".eac3", ".ec3", ".dts", ".thd", ".mka", ".mp3", ".aac", ".m4a",
             ".flac", ".wav", ".opus", ".ogg", ".wma"}
PATTERNS = [
    re.compile(r"[Ss](\d{1,2})[ ._-]?[Ee](\d{1,3})"),
    re.compile(r"(?<!\d)(\d{1,2})x(\d{2,3})(?!\d)"),
    re.compile(r"(?i)staffel[ ._-]*(\d{1,2}).*?(?:folge|episode|ep)[ ._-]*(\d{1,3})"),
    re.compile(r"(?i)(?:folge|episode|ep\.?)[ ._-]*(\d{1,3})"),
    re.compile(r"(?i)[ ._-]E(\d{2,3})(?!\d)"),
]


def episode_key(name):
    base = os.path.splitext(os.path.basename(name))[0]
    for i, p in enumerate(PATTERNS):
        m = p.search(base)
        if m:
            g = m.groups()
            return (int(g[0]), int(g[1])) if len(g) == 2 else (1, int(g[0]))
    return None


def scan(folder):
    out = {}
    for f in sorted(os.listdir(folder)):
        p = os.path.join(folder, f)
        if os.path.isfile(p) and os.path.splitext(f)[1].lower() in MEDIA_EXT:
            k = episode_key(f)
            if k and k not in out:
                out[k] = p
    return out


def pair(ref_folder, adj_folder):
    """Rückgabe: (paare [(key, ref, adj)], nur_ref [pfade], nur_adj [pfade])."""
    a, b = scan(ref_folder), scan(adj_folder)
    pairs = [(k, a[k], b[k]) for k in sorted(set(a) & set(b))]
    return pairs, [a[k] for k in sorted(set(a) - set(b))], [b[k] for k in sorted(set(b) - set(a))]
