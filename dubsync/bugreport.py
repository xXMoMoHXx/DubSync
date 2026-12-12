"""Fehlerbericht: Protokoll, Systeminfos und Berichte als ZIP (ohne Benutzernamen/-pfade)."""
import json
import os
import platform
import sys
import time
import zipfile

from . import ff
from .version import VERSION


def system_info():
    lines = [f"DubSync {VERSION}", f"Zeit: {time.strftime('%Y-%m-%d %H:%M:%S')}",
             f"System: {platform.platform()}", f"Python: {sys.version.split()[0]} ({platform.architecture()[0]})",
             f"EXE-Version: {bool(getattr(sys, 'frozen', False))}", f"CPU-Threads: {os.cpu_count()}"]
    try:
        import numpy
        lines.append(f"numpy: {numpy.__version__}")
    except Exception:
        lines.append("numpy: fehlt")
    try:
        p = ff.run([ff.FFMPEG, "-hide_banner", "-version"], check=False)
        lines.append("ffmpeg: " + (p.stdout.splitlines()[0] if p.stdout else "?"))
        lines.append(f"soxr: {ff.has_soxr()}")
    except Exception as e:
        lines.append(f"ffmpeg: nicht gefunden ({e})")
    try:
        import faster_whisper
        import ctranslate2
        lines.append(f"faster-whisper: {faster_whisper.__version__}, ctranslate2: {ctranslate2.__version__}")
    except Exception:
        lines.append("faster-whisper: nicht installiert")
    try:
        from . import speech
        lines.append("Grafik: " + speech.gpu_info()[1])
    except Exception as e:
        lines.append(f"Grafik: ? ({e})")
    return "\n".join(lines)


def make_zip(path, log_text, settings=None, files=()):
    """Erstellt die ZIP. Textdateien werden anonymisiert, Schlüssel entfernt."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("system.txt", ff.anon(system_info()))
        z.writestr("protokoll.txt", ff.anon(log_text or ""))
        if settings:
            st = dict(settings)
            st.pop("deepl_key", None)
            st.pop("last_dirs", None)
            z.writestr("einstellungen.json", ff.anon(json.dumps(st, ensure_ascii=False, indent=1)))
        for f in files:
            if f and os.path.isfile(f) and os.path.getsize(f) < 20e6:
                with open(f, "rb") as fh:
                    data = fh.read()
                try:
                    txt = data.decode("utf-8")
                    if f.endswith(".json"):
                        try:
                            j = json.loads(txt)
                            if isinstance(j, dict) and isinstance(j.get("job"), dict):
                                j["job"].pop("deepl_key", None)
                            txt = json.dumps(j, ensure_ascii=False, indent=1)
                        except Exception as e:      # noqa: BLE001
                            ff.dbg(f"[Hinweis] bugreport:64 ignoriert: {e}")
                    z.writestr(os.path.basename(f), ff.anon(txt))
                except UnicodeDecodeError:
                    pass
    return path
