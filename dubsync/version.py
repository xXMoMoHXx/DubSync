"""Version und Update-Prüfung.

UPDATE_URL: Adresse einer kleinen Textdatei (z. B. GitHub "raw"-Link oder Pastebin "raw"), die so aussieht:
    {"version": "1.7.0", "url": "https://forum.example/thema/123", "text": "Was ist neu …"}
Leer lassen = keine Update-Prüfung.
"""
import json
import re
import urllib.request

VERSION = "1.7.0 Beta"
UPDATE_URL = "https://raw.githubusercontent.com/xXMoMoHXx/DubSync/main/version.json"


def _tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def check_update(timeout=8):
    """(neuere_version, url, text) oder None."""
    if not UPDATE_URL:
        return None
    req = urllib.request.Request(UPDATE_URL, headers={"User-Agent": "DubSync-by-MoMoH"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    v = str(data.get("version", ""))
    if v and _tuple(v) > _tuple(VERSION):
        return v, data.get("url", ""), data.get("text", "")
    return None
