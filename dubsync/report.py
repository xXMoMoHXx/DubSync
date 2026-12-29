"""HTML-Bericht mit Schnittliste, Hinweisen und Hörproben."""
import html
import os

import numpy as np

from .ff import fmt_time
from .version import VERSION


def _conf(seg, plan):
    if seg["src"] != "de":
        return "", ""
    p = _plan_of(seg, plan)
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


def _plan_of(seg, plan):
    r = seg.get("run")
    return plan[r] if isinstance(r, int) and 0 <= r < len(plan) else {}


ERR_NAMES = {"loss": "Zeitverlust", "gain": "Zusatzdaten", "dropout": "Aussetzer", "click": "Knackser"}


def write(path, d):
    res = d["res"]
    plan = res["plan"]
    segs = d["segs"]
    SR = d["sr"]
    prev = {i: os.path.relpath(f, os.path.dirname(path)).replace("\\", "/") for i, f in d["previews"]}
    rows = []
    chk = {c["id"]: c for c in res.get("checks", [])}
    for i, s in enumerate(segs):
        ln = (s["n1"] - s["n0"]) / SR
        if s["src"] == "de":
            src = d["an"] + (" (umgestellt)" if s.get("reorder") else "")
            detail = f"{d['an']} ab {fmt_time(s['a'] + s['d'])}, Versatz {s['d'] * 1000:+.2f} ms"
            p = _plan_of(s, plan)
            if p.get("d_spread_ms") is not None:
                detail += f" (Streuung {p['d_spread_ms']:.2f} ms, {p['n_anchor']} Messpunkte)"
            if s.get("vmatch") is not None:
                detail += f"<br>Bild: {max(0.0, s['vmatch']) * 100:.0f} % Übereinstimmung"
            if s.get("check"):
                c = chk.get(s["check"])
                if c:
                    detail += f"<br>Prüfpunkt {c['id']}: {html.escape(c['title'])}"
            if s.get("level_jump") is not None:
                detail += f"<br><b>Pegelsprung {s['level_jump']:+.0f} dB am Anfang – bitte anhören</b>"
            if p.get("cut_video_ms") is not None:
                detail += f"<br>Ende per Bild auf den Kameraschnitt gelegt ({p['cut_video_ms']:+.0f} ms)"
            gain = ""
        elif s["src"] == "sil":
            src = "Stille"
            detail = (f"Empfangsfehler übernommen: {s['err']['ms']:.1f} ms fehlen in der Aufnahme" if s.get("err")
                      else "Stille")
            gain = ""
        else:
            src = f"<b>{d['rn']}</b>"
            detail = f"Brücke über Schnitt ({d['an']})" if s.get("bridge") else "eingefügt"
            if s.get("check"):
                c = chk.get(s["check"])
                if c:
                    detail = f"Prüfpunkt {c['id']}: {html.escape(c['title'])}"
            if s.get("glitch") and s.get("err"):
                if s["err"].get("edit"):
                    detail = f"kleiner Schnittunterschied ({s['err']['ms']:.0f} ms) – Fehlendes aus {d['rn']}"
                else:
                    detail = (f"Empfangsfehler ({ERR_NAMES.get(s['err']['type'], '')}, {s['err']['ms']:.0f} ms): "
                              f"{html.escape(s['err'].get('action', 'ersetzt'))}")
            for lab, k in (("Anfang", "moved_in"), ("Ende", "moved_out")):
                m = s.get(k)
                if m:
                    st = f"mitten in Sprache ({d['an']})!" if m["de_speech"] else "in Sprechpause"
                    detail += f"<br>{lab}: {st}" + (f", um {abs(m['moved']) * 1000:.0f} ms verschoben"
                                                     if abs(m["moved"]) > 0.005 else "")
            gain = f"{s['gain']:+.1f} dB"
        if s.get("manual"):
            detail += "<br><i>im Kontrollfenster von Hand geändert</i>"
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
    edit = bool(res.get("edit_mode"))
    err_head = ("Kleine Schnittunterschiede (keine TV-Aufnahme)" if edit else "Empfangsfehler in der angepassten Spur")
    err_expl = ("Versatzsprünge innerhalb eines Abschnitts. Da es keine TV-Aufnahme ist, gelten sie als kleine "
                "Schnittunterschiede: Fehlendes kommt aus der Referenz, Überzähliges wird entfernt – nie Stille."
                if edit else
                "Zeitverlust = in der Aufnahme fehlen Millisekunden (Spur wird kürzer) · Zusatzdaten = doppelte/"
                "zusätzliche Daten · Aussetzer = Ton bricht kurz ein · Knackser = kurzes Störgeräusch. Fehlende "
                "Millisekunden werden nie einfach stumm gelassen, außer die Referenz ist dort selbst still.")
    col, why = res.get("ampel") or ("–", "")
    colors = {"grün": "#1a7f37", "gelb": "#bf8700", "rot": "#cf222e"}
    ampel_html = (f"<div style='border-left:10px solid {colors.get(col, '#888')};padding:8px 14px;"
                  f"background:#f6f8fa;margin:1em 0'><b style='color:{colors.get(col, '#888')};font-size:1.2em'>"
                  f"Ergebnis: {html.escape(col.upper())}</b><br>{html.escape(why)}</div>")
    names_opt = {}
    ck_rows = ""
    for c in res.get("checks", []):
        names_opt = {o["key"]: o["label"] for o in c["opts"]}
        chosen = names_opt.get(c["choice"], c["choice"])
        dflt = "" if c["choice"] == c["default"] else f" (Vorschlag war: {html.escape(names_opt.get(c['default'], ''))})"
        ck_rows += (f"<tr><td>{c['id']}</td><td>{html.escape(c['title'])}</td><td>{fmt_time(c['a'])}</td>"
                    f"<td>{fmt_time(c['b'])}</td><td>{html.escape(c['detail'])}</td>"
                    f"<td><b>{html.escape(chosen)}</b>{dflt}</td></tr>")
    ck_html = (f"<table><tr><th>#</th><th>Art</th><th>von</th><th>bis</th><th>Befund</th><th>Entscheidung</th></tr>"
               f"{ck_rows}</table>") if ck_rows else "<p>Keine – alles eindeutig.</p>"
    fc = res.get("final_check")
    if fc:
        fc_html = "<ul>" + "".join(f"<li class='ok'>✓ {html.escape(x)}</li>" for x in fc["lines"]) + \
            "".join(f"<li class='low'>✗ {html.escape(x)}</li>" for x in fc["problems"]) + "</ul>"
    else:
        fc_html = "<p>Nicht durchgeführt.</p>"
    un = res.get("unused_de") or []
    from .warp import de_raw, MODE_NAMES
    un_html = ("<p>" + ", ".join(f"{fmt_time(de_raw(res, a))}–{fmt_time(de_raw(res, b))}" for a, b in un) + "</p>") \
        if un else "<p>Keine (alle längeren Teile wurden verwendet).</p>"
    # Tempo-Kurve und Genauigkeit (schwankendes Tempo / maximale Genauigkeit)
    tp = res.get("tempo") or {}
    tempo_html = ""
    if tp.get("kind") == "variable":
        st = tp.get("stats") or {}
        conf = res.get("tempo_conf") or []
        tot = sum(b - a for a, b, _ in conf) or 1.0
        share = {lv: sum(b - a for a, b, l in conf if l == lv) / tot * 100 for lv in (2, 1, 0)}
        curve = res.get("tempo_curve") or []
        rows_t = ""
        if curve:
            for i in np.linspace(0, len(curve) - 1, min(len(curve), 24)).astype(int):
                t, k = curve[i]
                rows_t += f"<tr><td>{fmt_time(t)}</td><td>{k:.4f}</td><td>{25 * k:.2f}</td></tr>"
        tempo_html = (
            "<h2>Tempo der angepassten Fassung</h2>"
            f"<p>Das Tempo schwankt (Faktor {tp.get('kmin', 1):.3f} bis {tp.get('kmax', 1):.3f}, Faktor 1 = gleich "
            f"schnell wie die Referenz) und wurde abschnittsweise ausgeglichen: "
            f"{html.escape(' / '.join(MODE_NAMES.get(m, m) for m in tp.get('modes', [])))}"
            f"{'' if tp.get('pitch_measured') else ' (Tonhöhe nicht eindeutig messbar – nach Einstellung)'}.</p>"
            + (f"<p>Nachgemessen an {st.get('n', 0)} Stellen: Abweichung im Median {st.get('med', 0):.2f} ms, "
               f"95 % unter {st.get('p95', 0):.2f} ms. Davon direkt gemessen: {share[2]:.0f} % der Zeit, nur "
               f"verfolgt (Merkmale/Bild): {share[1]:.0f} %, überbrückt (keine gemeinsamen Geräusche): "
               f"{share[0]:.0f} %.</p>" if st else "")
            + (f"<table><tr><th>Zeit (Referenz)</th><th>Tempo-Faktor</th><th>entspricht fps (bei 25 fps)</th></tr>"
               f"{rows_t}</table>" if rows_t else ""))
    elif tp.get("kind") == "constant":
        tempo_html = (f"<h2>Tempo der angepassten Fassung</h2><p>Ungewöhnliches, gleichbleibendes Tempo frei "
                      f"gemessen: Faktor {tp.get('factor', 1):.5f} – {html.escape(MODE_NAMES.get(tp.get('pitch'), ''))}"
                      f".</p>")
    pr = res.get("precision")
    prec_html = ""
    if pr:
        worst = ", ".join(f"{fmt_time(t)} ({m:.2f} ms)" for m, t in (pr.get("worst") or [])[:8])
        fixed = f" {pr['fixed']} Stück(e) nachgebessert." if pr.get("fixed") else ""
        if pr.get("n"):
            body = (f"<p>Jedes Stück der angepassten Spur wurde jede Sekunde gegen die Referenz nachgemessen: "
                    f"{pr['n']} Messstellen, Abweichung im Median {pr.get('med', 0):.2f} ms, 95 % unter "
                    f"{pr.get('p95', 0):.2f} ms, größte {pr.get('max', 0):.2f} ms. Messbar an "
                    f"{pr.get('share', 0) * 100:.0f} % der Zeit (sonst keine gemeinsamen Geräusche/Musik).{fixed}"
                    f"</p><p>Größte Abweichungen: {worst or '–'}</p>")
        else:
            body = "<p>Keine messbaren Stellen (kaum gemeinsame Geräusche/Musik).</p>"
        prec_html = "<h2>Genauigkeit (maximale Genauigkeit)</h2>" + body
    fcut = res.get("fancut")
    fc_cut_html = ""
    if fcut:
        kind = {"progressive": "Vollbilder", "interlaced": "Halbbilder (entflimmert)",
                "telecine": "Pulldown (entfernt)"}.get(fcut.get("e_kind"), "?")
        rows_i = "".join(
            f"<tr><td>{i}</td><td>{fmt_time(x['e0'])} – {fmt_time(x['e1'])}</td><td>{fmt_time(x['t0'])}</td>"
            f"<td>{x['t1'] - x['t0']:.3f} s</td><td>×{x['speed']:.5f}</td><td>{'ja' if x['ext'] else '–'}</td></tr>"
            for i, x in enumerate(fcut.get("inserts") or [], 1))
        m_, e_ = fcut.get("m") or {}, fcut.get("e") or {}
        cut = (f"Smart-Cut: {fcut['copied'] * 100 / max(1, fcut['frames']):.1f} % der Bilder der Hauptfassung "
               f"unverändert kopiert" if fcut.get("smart") else "komplett neu kodiert")
        fc_cut_html = (
            "<h2>Fan-Cut</h2><dl>"
            f"<dt>Hauptfassung (Bild)</dt><dd>{html.escape(str(m_.get('codec', '?')).upper())} {m_.get('w')}×{m_.get('h')}, "
            f"{m_.get('fps', 0):.3f} Bilder/s</dd>"
            f"<dt>Ergänzung (Bild)</dt><dd>{html.escape(str(e_.get('codec', '?')).upper())} {e_.get('w')}×{e_.get('h')}, "
            f"{e_.get('fps', 0):.3f} Bilder/s, {kind}</dd>"
            f"<dt>Schnitt</dt><dd>{cut}, {fcut.get('pieces', 0)} Stück(e), {fcut.get('frames', 0)} Bilder</dd>"
            f"<dt>Ausschnitt</dt><dd>{html.escape(fcut.get('frame') or '–')}</dd>"
            f"<dt>Farbe</dt><dd>{'automatisch angeglichen' if fcut.get('color') else 'unverändert'}"
            f"{' · ' + html.escape(fcut['color_txt']) if fcut.get('color_txt') else ''}</dd>"
            f"<dt>Länge Fan-Cut</dt><dd>{fmt_time(fcut.get('total', 0))}</dd>"
            f"<dt>Spuren</dt><dd>{fcut.get('audio', 0)} Tonspur(en), {fcut.get('subs', 0)} Untertitelspur(en)</dd></dl>"
            "<table><tr><th>#</th><th>aus der Ergänzung</th><th>im Fan-Cut ab</th><th>Länge</th><th>Tempo</th>"
            f"<th>extern bearbeitet</th></tr>{rows_i or '<tr><td colspan=6>keine</td></tr>'}</table>")
        un_html = "<p>Fan-Cut: die Hauptfassung wird vollständig verwendet.</p>"
    doc = f"""<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<title>DubSync {VERSION} – Bericht – {html.escape(os.path.basename(d['out']))}</title>
<style>
body{{font-family:Segoe UI,Arial,sans-serif;margin:2em;color:#222;max-width:1400px}}
h1{{font-size:1.5em}} table{{border-collapse:collapse;width:100%;font-size:.9em}}
td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left;vertical-align:middle}}
th{{background:#f0f0f0}} tr.en{{background:#fff6dd}} .ok{{color:#1a7f37}} .mid{{color:#9a6700}}
.low{{color:#cf222e;font-weight:bold}} dl{{display:grid;grid-template-columns:max-content auto;gap:4px 16px}}
dt{{font-weight:bold}} audio{{height:28px;width:260px}}
</style></head><body>
<h1>DubSync {VERSION} – Bericht</h1>
<dl>
<dt>Ergebnis</dt><dd>{html.escape(d['out'])}</dd>
<dt>Referenz ({d['rn']})</dt><dd>{html.escape(job['en_path'])}<br>{html.escape(d['ea'])}</dd>
<dt>Angepasst ({d['an']})</dt><dd>{html.escape(job['de_path'])}<br>{html.escape(d['da'])}</dd>
<dt>Zielformat</dt><dd>{html.escape(d['fmt'])}, {d['layout']}, {SR} Hz{', ' + d['bitrate'] if d['bitrate'] else ''}</dd>
<dt>Länge</dt><dd>{d['rn']} {fmt_time(res['E_dur'])} · {d['an']} {fmt_time(de_raw(res, res['G_dur']))}
 · neue Spur {fmt_time(d['n_out'] / SR)}</dd>
<dt>Tempo-Korrektur</dt><dd>{html.escape(res['tempo_name'])} (Faktor {float(res['ratio']):.6f})</dd>
<dt>Eingefügt ({d['rn']})</dt><dd>{len(ins)} Stück, zusammen {sum((s['n1'] - s['n0']) for s in ins) / SR:.1f} s</dd>
<dt>Forced-Untertitel</dt><dd>{d['n_forced']} Zeilen</dd>
<dt>Dauer der Verarbeitung</dt><dd>{d['secs'] / 60:.1f} min</dd>
</dl>
{ampel_html}
<h2>Prüfpunkte</h2>
<p>Stellen, die DubSync nicht eindeutig entscheiden konnte, mit Befund und Entscheidung.</p>
{ck_html}
{fc_cut_html}
<h2>Kontrolle der fertigen Datei</h2>
{fc_html}
{tempo_html}
{prec_html}
<h2>{err_head}</h2>
<p>{err_expl}</p>
{err_html}
<h2>Nicht verwendete Teile der angepassten Fassung ({d['an']}, Zeit dieser Fassung, ab 5 s)</h2>
{un_html}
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
