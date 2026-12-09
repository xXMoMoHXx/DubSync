"""Version und Update-Prüfung.

UPDATE_URL zeigt auf version.json im GitHub-Projekt. Aufbau:
    {
      "version": "1.8.0 Beta",
      "url": "https://github.com/xXMoMoHXx/DubSync/releases",
      "date": "2026-12-09",
      "text": "Kurzfassung (wird auch von älteren Versionen angezeigt)",
      "changes": {"1.8.0 Beta": ["Neu: …", "Verbessert: …"], "1.7.0 Beta": ["…"]}
    }
Im Update-Fenster erscheinen die Änderungen aller Versionen, die neuer sind als die installierte.
"""
import json
import re
import urllib.request

VERSION = "1.9.1 Beta"
UPDATE_URL = "https://raw.githubusercontent.com/xXMoMoHXx/DubSync/main/version.json"
RELEASES_URL = "https://github.com/xXMoMoHXx/DubSync/releases"


def _tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def newer(a, b=VERSION):
    return _tuple(a) > _tuple(b)


def changes_since(data, current=VERSION):
    """[(version, [Punkte])] aller Versionen neuer als current, neueste zuerst."""
    ch = data.get("changes")
    out = []
    if isinstance(ch, dict):
        for v, items in ch.items():
            if newer(v, current):
                if isinstance(items, str):
                    items = [items]
                out.append((v, [str(x) for x in items]))
        out.sort(key=lambda x: _tuple(x[0]), reverse=True)
    elif isinstance(ch, list):
        out.append((str(data.get("version", "")), [str(x) for x in ch]))
    if not out and data.get("text"):
        out.append((str(data.get("version", "")), [str(data["text"])]))
    return out


def check_update(timeout=8):
    """dict(version, url, date, text, changes=[(v, [..])]) wenn eine neuere Version da ist, sonst None."""
    if not UPDATE_URL:
        return None
    req = urllib.request.Request(UPDATE_URL, headers={"User-Agent": "DubSync-by-MoMoH", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    v = str(data.get("version", ""))
    if v and newer(v):
        return dict(version=v, url=data.get("url") or RELEASES_URL, date=str(data.get("date", "")),
                    text=str(data.get("text", "")), changes=changes_since(data))
    return None
