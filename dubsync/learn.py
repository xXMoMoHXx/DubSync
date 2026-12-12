"""Lern-Daten: aus den Korrekturen im Kontrollfenster lernen, wann DubSync richtig entscheidet.

Gespeichert werden NUR Zahlen zu jeder Entscheidung (Messwerte, Entscheidung, was der Nutzer daraus gemacht
hat) – keine Dateinamen, Titel, Pfade, Benutzernamen, kein Ton und kein Bild.

Die Daten bleiben auf dem PC (%APPDATA%\\DubSync by MoMoH\\lerndaten); ein Fehlerbericht legt die neuesten bei.
Es wird nichts gesendet.
"""
import json
import os
import time
import uuid

from . import ff
from .version import VERSION

APP = "DubSync by MoMoH"      # Ordnername unter %APPDATA% – bleibt gleich (wie die Einstellungen)


def data_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~/.config")
    d = os.path.join(base, APP, "lerndaten")
    os.makedirs(d, exist_ok=True)
    return d


def _frac(segs, a, b):
    """Anteile der Quellen im Bereich a..b der Schnittliste."""
    out = {"de": 0.0, "en": 0.0, "sil": 0.0}
    L = max(1e-9, b - a)
    for s in segs:
        o = min(b, s["b"]) - max(a, s["a"])
        if o > 0:
            out[s["src"]] += o / L
    return {k: round(v, 3) for k, v in out.items()}


def _edges(segs):
    return [round(s["a"], 3) for s in segs[1:]]


def _nearest_edge_shift(t, edges):
    if not edges:
        return None
    d = min(edges, key=lambda e: abs(e - t)) - t
    return round(d, 3) if abs(d) <= 10 else None


def _kind(s):
    if s.get("check") is not None:
        return "pruefpunkt"
    if s.get("glitch"):
        return "luecke"
    if s.get("key") in ("pre", "post"):
        return s["key"]
    return "einschub"


def build_record(job, res, proposed, final, checks=None):
    """Datensatz aus Vorschlag (vor dem Kontrollfenster) und Ergebnis (nach dem Kontrollfenster)."""
    fe = _edges(final)
    items = []
    for s in proposed:
        if s["src"] == "de" and s.get("rescue_ev") is None:
            continue
        if s["src"] == "de":            # DubSync hat Referenz vermieden (deutsch behalten)
            ev = s["rescue_ev"]
            at = ev.get("at", s["a"])
            a, b = at - ev.get("L", 0.0) / 2, at + ev.get("L", 0.0) / 2
            items.append(dict(entscheidung="deutsch_behalten", art="vermieden", ev={k: v for k, v in ev.items()
                                                                                    if k != "at"},
                              ergebnis=_frac(final, a, b), kante=_nearest_edge_shift(at, fe)))
            continue
        a, b = s["a"], s["b"]
        items.append(dict(entscheidung="referenz" if s["src"] == "en" else "stille", art=_kind(s),
                          L=round(b - a, 3), ev=s.get("ev"), video=s.get("vmatch"),
                          ergebnis=_frac(final, a, b),
                          kante_a=_nearest_edge_shift(a, fe), kante_b=_nearest_edge_shift(b, fe)))
    manual = [s for s in final if s.get("manual")]
    slips = [s for s in final if s["src"] == "de" and abs(s.get("d", 0) - s.get("orig_d", s.get("d", 0))) > 1e-6]
    rec = dict(
        format=1, version=VERSION, film=uuid.uuid4().hex[:12],
        dauer_min=round(res.get("E_dur", 0) / 60, 1),
        tv=not res.get("edit_mode", False), empfindlichkeit=getattr(job, "sensitivity", "normal"),
        tempo=round(float(res.get("ratio", 1)), 6), bild=res.get("vE") is not None,
        stuecke_vorschlag=len(proposed), stuecke_ergebnis=len(final),
        geaendert_von_hand=len(manual), verschoben=len(slips),
        verschiebungen_ms=[round((s.get("orig_d", s["d"]) - s["d"]) * 1000) for s in slips][:50],
        pruefpunkte=[dict(titel=c.get("title", "")[:40], wahl=c.get("choice")) for c in (checks or [])][:50],
        entscheidungen=items[:500],
    )
    return rec


def save_record(rec):
    p = os.path.join(data_dir(), f"lern_{time.strftime('%Y%m%d_%H%M%S')}_{rec['film']}.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))
    ff.dbg(f"[Lernen] Datensatz gespeichert: {os.path.basename(p)} ({len(rec['entscheidungen'])} Entscheidungen)")
    return p


def recent(n=5):
    """Die neuesten Datensätze (für den Fehlerbericht), gesendet oder nicht."""
    d = data_dir()
    fs = [os.path.join(d, f) for f in os.listdir(d) if f.startswith("lern_")]
    sent = os.path.join(d, "gesendet")           # aus Test 3 – falls vorhanden
    if os.path.isdir(sent):
        fs += [os.path.join(sent, f) for f in os.listdir(sent) if f.startswith("lern_")]
    return sorted(fs, key=os.path.getmtime)[-n:]
