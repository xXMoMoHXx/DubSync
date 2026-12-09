"""Prüfen und Reparieren fertiger MKV-Dateien.

- ein einziger Durchlauf über alle Pakete (Datei wird nur einmal gelesen, kaum Arbeitsspeicher)
- Zeitstempel je Tonspur (lückenlos, Beginn, Ende)
- Verzahnung: liegt jede Tonspur in der Datei nah bei dem Bild, zu dem sie gehört?
  (sonst bleiben Player hängen oder spielen ohne Ton)
- Reparatur: Datei neu zusammenfügen; Untertitel kommen dabei aus einer kleinen Zwischendatei,
  sonst wartet ffmpeg auf den nächsten Untertitel und schreibt eine Tonspur als Block ans Ende.
"""
import os
import subprocess

from . import ff

TS_TOL = 0.002      # Zeitstempel-Sprünge ab 2 ms gelten als Fehler
IL_TOL = 2.0        # Tonspur darf in der Datei höchstens 2 s neben dem Bild liegen
HANG = "Diese Datei kann in Playern hängen bleiben."


def streams(path):
    """Alle Spuren: [dict(index, kind, pic, rel)] in Datei-Reihenfolge (rel = Nummer innerhalb der Art)."""
    import json
    p = ff.run([ff.FFPROBE, "-v", "error", "-show_entries",
                "stream=index,codec_type,codec_name:stream_disposition=attached_pic", "-of", "json", path])
    out, cnt = [], {}
    for s in json.loads(p.stdout).get("streams", []):
        kind = s.get("codec_type", "")
        pic = bool((s.get("disposition") or {}).get("attached_pic"))
        out.append(dict(index=int(s["index"]), kind=kind, pic=pic, codec=s.get("codec_name", "?"),
                        rel=cnt.get(kind, 0)))
        cnt[kind] = cnt.get(kind, 0) + 1
    return out


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):     # „N/A“
        return None


def scan(path, progress=None):
    """Ein Durchlauf über alle Pakete.
    -> dict(audio={a_rel: dict(n, first, end, jumps, late, late_at, early)}, video=bool, vend)"""
    st = streams(path)
    vid = next((s["index"] for s in st if s["kind"] == "video" and not s["pic"]), None)
    arel = {s["index"]: s["rel"] for s in st if s["kind"] == "audio"}
    size = os.path.getsize(path) or 1
    A = {r: dict(n=0, first=None, end=None, jumps=[], late=0.0, late_at=None, early_ev=[])
         for r in arel.values()}
    cmd = [ff.FFPROBE, "-v", "error", "-show_entries", "packet=stream_index,pts_time,dts_time,duration_time,pos",
           "-of", "compact=p=0", path]
    ff.dbg(f"[Kontrolle] {ff.cmd_str(cmd)}")
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=1 << 20,
                         **ff._POPEN_KW)
    lastv, vend, vfirst, cnt = None, None, None, 0
    try:
        for raw in p.stdout:
            cnt += 1
            if cnt % 20000 == 0:
                if ff.CANCEL.is_set():
                    p.kill()
                    raise ff.Cancelled()
            d = {}
            for kv in raw.decode("ascii", "replace").strip().split("|"):
                k, _, v = kv.partition("=")
                d[k] = v
            try:
                si = int(d.get("stream_index", -1))
            except ValueError:
                continue
            pts, dts, dur = _num(d.get("pts_time")), _num(d.get("dts_time")), _num(d.get("duration_time"))
            t = dts if dts is not None else pts
            if si == vid:
                if t is not None:
                    lastv = t
                    vend = t if vend is None else max(vend, t)
                    vfirst = t if vfirst is None else min(vfirst, t)
                if progress and cnt % 5000 == 0:
                    pos = _num(d.get("pos"))
                    if pos is not None:
                        progress(min(1.0, pos / size))
                continue
            r = arel.get(si)
            if r is None:
                continue
            a = A[r]
            first_pkt = a["n"] == 0
            if pts is not None:
                a["n"] += 1
                if a["first"] is None:
                    a["first"] = pts
                if a["end"] is not None and abs(pts - a["end"]) > TS_TOL:
                    a["jumps"].append((pts, pts - a["end"]))
                a["end"] = pts + (dur or 0.0)
            if lastv is not None and t is not None and t >= vfirst:     # Ton vor dem ersten Bild zählt nicht
                late = lastv - t
                if late > a["late"]:
                    a["late"], a["late_at"] = late, t
                if not first_pkt and t - lastv > IL_TOL and len(a["early_ev"]) < 20000:
                    a["early_ev"].append((t - lastv, t))
    finally:
        if p.poll() is None:
            p.wait()
    for a in A.values():                # Ton nach dem Bild-Ende ist kein Fehler
        ev = [(e, t) for e, t in a.pop("early_ev") if vend is None or t <= vend + 0.5]
        a["early"], a["early_at"] = max(ev) if ev else (0.0, None)
    ff.dbg(f"[Kontrolle] {cnt} Pakete gelesen; Verzahnung: " +
           ", ".join(f"a:{r} spät {a['late']:.2f} s/früh {a['early']:.2f} s" for r, a in A.items()))
    return dict(audio=A, video=vid is not None, vend=vend)


def ts_problems(sc, tracks, exp_start=None, exp_dur=None):
    """Zeitstempel prüfen. tracks: [(a_rel, titel)]; exp_start/exp_dur None = nur Sprünge prüfen.
    -> (probleme je Spur {a_rel: (titel, [texte])}, Zeilen)"""
    bad, lines = {}, []
    for a_rel, title in tracks:
        r = sc["audio"].get(a_rel)
        pr = []
        if r is None or r["n"] == 0:
            pr.append("keine Tonpakete gefunden")
        else:
            if r["jumps"]:
                t0, dj = r["jumps"][0]
                pr.append(f"{len(r['jumps'])} Sprung/Sprünge in den Zeitstempeln (erster bei {ff.fmt_time(t0)}: "
                          f"{dj * 1000:+.0f} ms)")
            if exp_start is not None and abs(r["first"] - exp_start) > 0.005:
                pr.append(f"beginnt bei {r['first']:.3f} s statt {exp_start:.3f} s")
            if exp_start is not None and exp_dur is not None and abs(r["end"] - (exp_start + exp_dur)) > 0.1:
                pr.append(f"endet bei {ff.fmt_time(r['end'])} statt {ff.fmt_time(exp_start + exp_dur)}")
        if pr:
            bad[a_rel] = (title, pr)
        else:
            lines.append(f"Zeitstempel von „{title}“ lückenlos ({r['n']} Pakete, {ff.fmt_time(r['first'])} – "
                         f"{ff.fmt_time(r['end'])}).")
    return bad, lines


def il_problems(sc, titles=None):
    """Verzahnung aller Tonspuren. -> {a_rel: text}"""
    out = {}
    if not sc["video"]:
        return out
    for r, a in sc["audio"].items():
        name = (titles or {}).get(r) or f"Tonspur {r + 1}"
        if a["late"] > IL_TOL:
            out[r] = (f"„{name}“ liegt in der Datei bis zu {a['late']:.0f} s hinter dem Bild "
                      f"(ab {ff.fmt_time(a['late_at'], ms=False)})")
        elif a["early"] > IL_TOL:
            out[r] = (f"„{name}“ liegt in der Datei bis zu {a['early']:.0f} s vor dem Bild "
                      f"(bei {ff.fmt_time(a['early_at'], ms=False)})")
    return out


def space_needed(path):
    """Freier Speicher für eine Reparatur: neue Datei + Zwischendateien (Ton, Untertitel) + Reserve."""
    return os.path.getsize(path) * 1.3 + 200e6


def remux(path, out, ts_fix=None, progress=None, duration=None, sep_audio=()):
    """Datei neu zusammenfügen (nur kopieren, kein neues Kodieren, kaum Arbeitsspeicher).
    ts_fix: {a_rel: startzeit} – diese Tonspuren bekommen durchgehende Zeitstempel.
    sep_audio: falsch verzahnte Tonspuren – werden vorher in eine Zwischendatei gezogen, damit
    ffmpeg sie unabhängig vom Bild lesen und richtig einsortieren kann.
    Coverbilder werden weggelassen (manche Player bleiben sonst stumm).
    -> Liste der Hinweise (z. B. weggelassene Spuren)"""
    P = progress or (lambda f: None)
    st = streams(path)
    notes = []
    subs = [s for s in st if s["kind"] == "subtitle"]
    sep = sorted(set(sep_audio))
    side = out[:-4] + ".untertitel.mks"
    side_a = out[:-4] + ".ton.mka"
    try:
        cmd = [ff.FFMPEG, "-v", "error", "-y", "-i", path]
        n_in, s_in, a_in = 1, None, None
        if subs or sep:
            # Untertitel (und falsch verzahnte Tonspuren) zuerst in Zwischendateien – liest ffmpeg sie aus
            # der großen Datei, schreibt es sie wieder an die falsche Stelle
            xc = [ff.FFMPEG, "-v", "error", "-y", "-i", path]
            if subs:
                xc += ["-map", "0:s", "-c", "copy", "-f", "matroska", side]
            if sep:
                for r in sep:
                    xc += ["-map", f"0:a:{r}"]
                xc += ["-c", "copy", "-f", "matroska", side_a]
            ff.run_progress(xc, duration, lambda f: P(0.3 * f))
            if subs:
                cmd += ["-i", side]
                s_in, n_in = n_in, n_in + 1
            if sep:
                cmd += ["-i", side_a]
                a_in, n_in = n_in, n_in + 1
        for s in st:
            if s["kind"] == "video" and s["pic"]:
                notes.append("Coverbild weggelassen (manche Player bleiben damit stumm)")
            elif s["kind"] == "subtitle":
                cmd += ["-map", f"{s_in}:s:{s['rel']}"]
            elif s["kind"] == "audio" and s["rel"] in sep:
                cmd += ["-map", f"{a_in}:a:{sep.index(s['rel'])}"]
            elif s["kind"] in ("video", "audio", "attachment"):
                cmd += ["-map", f"0:{s['index']}"]
            else:
                notes.append(f"Spur {s['index']} ({s['kind'] or '?'}) weggelassen")
        cmd += ["-map_metadata", "0", "-map_chapters", "0", "-c", "copy"]
        for a_rel, start in (ts_fix or {}).items():
            s0 = f"{start:.6f}/TB"
            cmd += [f"-bsf:a:{a_rel}", f"setts=pts=if(N\\,PREV_OUTPTS+PREV_OUTDURATION\\,{s0})"
                                       f":dts=if(N\\,PREV_OUTDTS+PREV_OUTDURATION\\,{s0})"]
        cmd += [out]
        a0 = 0.3 if (subs or sep) else 0.0
        ff.run_progress(cmd, duration, lambda f: P(a0 + (1 - a0) * f))
    except Exception:
        if os.path.exists(out):
            os.remove(out)
        raise
    finally:
        for f_ in (side, side_a):
            if os.path.exists(f_):
                os.remove(f_)
    return notes


def shifted(sc1, sc2):
    """Sicherheitsprüfung nach einer Reparatur: Beginn und Ende jeder Tonspur unverändert?"""
    out = []
    for r, a in sc1["audio"].items():
        b = sc2["audio"].get(r)
        if b is None:
            out.append(f"Tonspur {r + 1} fehlt nach der Reparatur")
        elif a["first"] is not None and (b["first"] is None or abs(a["first"] - b["first"]) > 0.005
                                         or abs(a["end"] - b["end"]) > 0.005):
            out.append(f"Tonspur {r + 1} beginnt/endet nach der Reparatur anders "
                       f"({a['first']:.3f}–{a['end']:.3f} s statt jetzt {b['first'] or 0:.3f}–{b['end'] or 0:.3f} s)")
    return out


def check_file(path, log, progress=None, ask_repair=None):
    """Menüpunkt „Fertige Datei prüfen und reparieren“ – für beliebige MKV-Dateien, ohne Projekt.
    ask_repair(text) -> bool. Die Original-Datei bleibt unverändert; repariert wird in eine neue Datei.
    -> dict(ok, lines, problems, repaired=pfad|None)"""
    P = progress or (lambda f, txt="": None)
    lines, problems = [], []
    info = ff.probe(path)
    titles = {a["rel"]: a.get("title") or f"{a['lang']} {a['codec'].upper()}" for a in info["audio"]}
    log(f"Datei: {os.path.basename(path)}")
    log(f"  {len(info['video'])} Video, {len(info['audio'])} Ton, {len(info['subs'])} Untertitel"
        + (f", {info['covers']} Coverbild(er)" if info["covers"] else ""))
    P(0.0, "Alle Pakete werden gelesen")
    sc = scan(path, lambda f: P(0.5 * f, "Alle Pakete werden gelesen"))

    def evaluate(sc_, info_):
        ln, pr, fixable = [], [], False
        if info_["covers"]:
            pr.append(f"{info_['covers']} Coverbild(er) als zusätzliche Videospur – manche Player bleiben dann stumm")
            fixable = True
        nd = sum(1 for a in info_["audio"] if a.get("default"))
        if len(info_["audio"]) > 1 and nd != 1:
            ln.append(f"Hinweis: {nd} Tonspuren als Standard markiert – der Player nimmt dann einfach die "
                      "erste; ändern lässt sich das z. B. mit MKVToolNix.")
        bad, tl = ts_problems(sc_, sorted(titles.items()))
        for r, (t, p_) in bad.items():
            pr.append(f"Zeitstempel von „{t}“: " + "; ".join(p_) + " – wird nicht automatisch geändert, "
                      "weil das bei fremden Dateien den Ton verschieben könnte")
        ln += tl
        il = il_problems(sc_, titles)
        for r, txt in il.items():
            pr.append(txt + " – " + HANG)
            fixable = True
        if sc_["video"] and not il:
            ln.append(f"Alle {len(sc_['audio'])} Tonspur(en) richtig mit dem Bild verzahnt.")
        if not sc_["video"]:
            ln.append("Keine Videospur – Verzahnung nicht nötig.")
        return ln, pr, fixable, il

    lines, problems, fixable, il = evaluate(sc, info)
    for ln in lines:
        log("  ✓ " + ln)
    for pr in problems:
        log("  ✗ " + pr)
    repaired = None
    if fixable and (ask_repair is None or ask_repair(
            "Die Datei hat Fehler, die sich reparieren lassen:\n\n• " + "\n• ".join(problems) +
            "\n\nEine reparierte Kopie anlegen? (Die Original-Datei bleibt unverändert.)")):
        import shutil
        out = os.path.splitext(path)[0] + ".repariert.mkv"
        need = space_needed(path)
        if shutil.disk_usage(os.path.dirname(os.path.abspath(path))).free < need:
            problems.append(f"Reparatur nicht möglich: zu wenig freier Speicher ({need / 1e9:.1f} GB nötig)")
            log("  ✗ " + problems[-1])
        else:
            log("Reparatur: Datei wird neu zusammengefügt …")
            notes = remux(path, out, None, lambda f: P(0.5 + 0.3 * f, "Datei wird neu zusammengefügt"),
                          info["duration"], sep_audio=list(il))
            for n_ in dict.fromkeys(notes):
                log("  • " + n_)
            info2 = ff.probe(out)
            sc2 = scan(out, lambda f: P(0.8 + 0.2 * f, "Reparierte Datei wird geprüft"))
            lines, problems, fixable2, il2 = evaluate(sc2, info2)
            moved = shifted(sc, sc2)
            for txt in moved:
                problems.insert(0, txt)
            if moved:
                problems.insert(0, "Reparatur hat Spuren verschoben – reparierte Datei bitte NICHT verwenden")
            if il2 or info2["covers"]:
                problems.insert(0, "Reparatur hat nicht geholfen")
            else:
                done = (["Spuren neu verzahnt"] if il else []) + (["Coverbild entfernt"] if info["covers"] else [])
                lines.insert(0, ", ".join(done) + f" – gespeichert als „{os.path.basename(out)}“.")
            repaired = out
            log("Ergebnis nach der Reparatur:")
            for ln in lines:
                log("  ✓ " + ln)
            for pr in problems:
                log("  ✗ " + pr)
    P(1.0, "Fertig")
    return dict(ok=not problems, lines=lines, problems=problems, repaired=repaired)
