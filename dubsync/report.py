"""HTML-Bericht mit Schnittliste, Hinweisen und Hörproben."""
import html
import os

from .ff import fmt_time


def _conf(seg, plan):
    if seg["src"] != "de":
        return "", ""
    p = plan[seg["run"]]
    if seg.get("video_bad"):
        return "Bild passt nicht – bitte prüfen", "low"
    ncc = p.get("ncc", 0)
    cuts = [c for c in (p.get("cut_in"), p.get("cut_out")) if c is not None]
    cut = min(cuts) if cuts else 1.0
    if p.get("n_anchor", 0) >= 2 and ncc >= 0.5 and cut >= 0.35:
        return "hoch", "ok"
    if p.get("n_anchor", 0) >= 1 and ncc >= 0.4 and cut >= 0.2:
        return "mittel", "mid"
    return "niedrig – bitte anhören", "low"


ERR_NAMES = {"loss": "Zeitverlust", "gain": "Zusatzdaten", "dropout": "Aussetzer", "click": "Knackser"}


def write(path, d):
    res = d["res"]
    plan = res["plan"]
    segs = d["segs"]
    SR = d["sr"]
    prev = {i: os.path.relpath(f, os.path.dirname(path)).replace("\\", "/") for i, f in d["previews"]}
    rows = []
    for i, s in enumerate(segs):
        ln = (s["n1"] - s["n0"]) / SR
        if s["src"] == "de":
            src = d["an"] + (" (umgestellt)" if s.get("reorder") else "")
            detail = f"{d['an']} ab {fmt_time(s['a'] + s['d'])}, Versatz {s['d'] * 1000:+.2f} ms"
            p = plan[s["run"]]
            if p.get("d_spread_ms") is not None:
                detail += f" (Streuung {p['d_spread_ms']:.2f} ms, {p['n_anchor']} Messpunkte)"
            if s.get("vmatch") is not None:
                detail += f"<br>Bild: {s['vmatch'] * 100:.0f} % Übereinstimmung"
            if p.get("cut_video_ms") is not None:
                detail += f"<br>Ende per Bild auf den Kameraschnitt gelegt ({p['cut_video_ms']:+.0f} ms)"
            gain = ""
        elif s["src"] == "sil":
            src = "Stille"
            detail = f"Empfangsfehler übernommen: {s['err']['ms']:.1f} ms fehlen in der Aufnahme"
            gain = ""
        else:
            src = f"<b>{d['rn']}</b>"
            detail = f"Brücke über Schnitt ({d['an']})" if s.get("bridge") else "eingefügt"
            if s.get("glitch"):
                detail = f"Empfangsfehler ({ERR_NAMES.get(s['err']['type'], '')}, {s['err']['ms']:.0f} ms) ersetzt"
            for lab, k in (("Anfang", "moved_in"), ("Ende", "moved_out")):
                m = s.get(k)
                if m:
                    st = f"mitten in Sprache ({d['an']})!" if m["de_speech"] else "in Sprechpause"
                    detail += f"<br>{lab}: {st}" + (f", um {abs(m['moved']) * 1000:.0f} ms verschoben"
                                                     if abs(m["moved"]) > 0.005 else "")
            gain = f"{s['gain']:+.1f} dB"
        conf, cls = _conf(s, plan)
        audio = ""
        if i in prev:
            audio = f'<audio controls preload="none" src="{html.escape(prev[i])}"></audio>'
        xf = f"<br><small>Überblendung {s.get('xf', 0) * 1000:.0f} ms</small>" if i else ""
        rows.append(f"<tr class='{s['src']}'><td>{i + 1}{xf}</td><td>{src}</td><td>{fmt_time(s['a'])}</td>"
                    f"<td>{fmt_time(s['b'])}</td><td>{ln:.3f} s</td><td>{detail}</td><td>{gain}</td>"
                    f"<td class='{cls}'>{conf}</td><td>{audio}</td></tr>")
    warns = "".join(f"<li>{html.escape(w)}</li>" for w in d["warns"]) or "<li>Keine.</li>"
    ins = [s for s in segs if s["src"] == "en" and not s.get("glitch")]
    job = d["job"]
    errs = res.get("errors", [])
    err_rows = "".join(
        f"<tr><td>{n}</td><td>{ERR_NAMES.get(e['type'], e['type'])}</td><td>{fmt_time(e['at'])}</td>"
        f"<td>{e['ms']:.1f} ms</td><td>{html.escape(e.get('action', ''))}"
        f"{'' if e.get('sure', True) else ' (Position ungenau)'}</td></tr>"
        for n, e in enumerate(errs, 1))
    err_html = (f"<table><tr><th>#</th><th>Art</th><th>Zeit</th><th>Länge</th><th>Behandlung</th></tr>"
                f"{err_rows}</table>") if errs else "<p>Keine gefunden.</p>"
    doc = f"""<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<title>DubSync by MoMoH – Bericht – {html.escape(os.path.basename(d['out']))}</title>
<style>
body{{font-family:Segoe UI,Arial,sans-serif;margin:2em;color:#222;max-width:1400px}}
h1{{font-size:1.5em}} table{{border-collapse:collapse;width:100%;font-size:.9em}}
td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left;vertical-align:middle}}
th{{background:#f0f0f0}} tr.en{{background:#fff6dd}} .ok{{color:#1a7f37}} .mid{{color:#9a6700}}
.low{{color:#cf222e;font-weight:bold}} dl{{display:grid;grid-template-columns:max-content auto;gap:4px 16px}}
dt{{font-weight:bold}} audio{{height:28px;width:260px}}
</style></head><body>
<h1>DubSync by MoMoH – Bericht</h1>
<dl>
<dt>Ergebnis</dt><dd>{html.escape(d['out'])}</dd>
<dt>Referenz ({d['rn']})</dt><dd>{html.escape(job['en_path'])}<br>{html.escape(d['ea'])}</dd>
<dt>Angepasst ({d['an']})</dt><dd>{html.escape(job['de_path'])}<br>{html.escape(d['da'])}</dd>
<dt>Zielformat</dt><dd>{html.escape(d['fmt'])}, {d['layout']}, {SR} Hz{', ' + d['bitrate'] if d['bitrate'] else ''}</dd>
<dt>Länge</dt><dd>{d['rn']} {fmt_time(res['E_dur'])} · {d['an']} {fmt_time(res['G_dur'] / float(res['ratio']))}
 · neue Spur {fmt_time(d['n_out'] / SR)}</dd>
<dt>Tempo-Korrektur</dt><dd>{html.escape(res['tempo_name'])} (Faktor {float(res['ratio']):.6f})</dd>
<dt>Eingefügt ({d['rn']})</dt><dd>{len(ins)} Stück, zusammen {sum((s['n1'] - s['n0']) for s in ins) / SR:.1f} s</dd>
<dt>Forced-Untertitel</dt><dd>{d['n_forced']} Zeilen</dd>
<dt>Dauer der Verarbeitung</dt><dd>{d['secs'] / 60:.1f} min</dd>
</dl>
<h2>Empfangsfehler in der angepassten Spur</h2>
<p>Zeitverlust = in der Aufnahme fehlen Millisekunden (Spur wird kürzer) · Zusatzdaten = doppelte/
zusätzliche Daten · Aussetzer = Ton bricht kurz ein · Knackser = kurzes Störgeräusch.</p>
{err_html}
<h2>Hinweise</h2><ul>{warns}</ul>
<h2>Schnittliste</h2>
<p>Zeiten beziehen sich auf die Referenz-Spur (= neue Spur). Die Hörproben gehen von 5 s vor bis 5 s nach dem
jeweiligen Übergang (Stereo-Mischung).</p>
<table><tr><th>#</th><th>Quelle</th><th>von</th><th>bis</th><th>Länge</th><th>Details</th><th>Pegel</th>
<th>Sicherheit</th><th>Hörprobe (Übergang am Anfang)</th></tr>
{''.join(rows)}
</table></body></html>"""
    from .ff import anon
    with open(path, "w", encoding="utf-8") as f:
        f.write(anon(doc))
