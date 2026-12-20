"""Kommandozeile (für Tests und Stapelbetrieb ohne Fenster)."""
import argparse
import sys

from .pipeline import Job, run_job


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] == "--check-file":
        return check_file(argv[1:])
    ap = argparse.ArgumentParser(prog="dubsync", description="Deutsche Tonspur an englische Fassung anpassen")
    ap.add_argument("--en", required=True)
    ap.add_argument("--en-track", type=int, default=0)
    ap.add_argument("--de", required=True)
    ap.add_argument("--de-track", type=int, default=0)
    ap.add_argument("--out", required=True)
    ap.add_argument("--format", default="Wie anzupassende Spur (automatisch)")
    ap.add_argument("--ref-lang", default="en")
    ap.add_argument("--adj-lang", default="de")
    ap.add_argument("--channels", default="auto")
    ap.add_argument("--bitrate", default="")
    ap.add_argument("--no-mkv", action="store_true")
    ap.add_argument("--subs-file", default="")
    ap.add_argument("--subs-track", type=int, default=None)
    ap.add_argument("--subs-auto", default="", help="Sprachen für automatische Untertitel, z. B. de,fr")
    ap.add_argument("--deepl-key", default="")
    ap.add_argument("--whisper-model", default="small")
    ap.add_argument("--no-speech", action="store_true", help="Übergänge nicht in Sprechpausen legen")
    ap.add_argument("--ext", type=float, default=3.0)
    ap.add_argument("--err-mode", default="keep", choices=["keep", "bridge", "smooth"])
    ap.add_argument("--no-errors", action="store_true")
    ap.add_argument("--no-reorder", action="store_true")
    ap.add_argument("--no-video", action="store_true", help="keinen Bildabgleich verwenden")
    ap.add_argument("--not-tv", action="store_true",
                    help="anzupassende Fassung ist keine TV-Aufnahme (Versatzsprünge = Schnittunterschiede)")
    ap.add_argument("--no-video-hw", action="store_true", help="Videos ohne Grafikkarte dekodieren")
    ap.add_argument("--tolerant", action="store_true",
                    help="Empfindlichkeit tolerant (alte Filme, schwankende Geschwindigkeit, andere Abmischung)")
    ap.add_argument("--debug", action="store_true", help="Diagnose-Ausgaben anzeigen und als Datei speichern")
    ap.add_argument("--project", default="")
    ap.add_argument("--extra-tracks", default="", help="weitere Spuren der anzupassenden Datei, z. B. 1,2")
    ap.add_argument("--adj-subs-track", type=int, default=None)
    ap.add_argument("--teile", choices=["none", "list", "exact", "fast"], default="none",
                    help="Teile/Schnittlisten ausgeben (list = EDL+OTIO, exact/fast = dazu Einzeldateien)")
    ap.add_argument("--max", action="store_true", help="Maximale Genauigkeit (sehr langsam)")
    ap.add_argument("--no-upmix", action="store_true", help="Stereo-Stellen nicht auf 5.1/7.1 verteilen")
    ap.add_argument("--fanedit", action="store_true", help="Fanedit-Schnittliste (Schnittfolge der anzupassenden Fassung)")
    ap.add_argument("--auch-tonspur", action="store_true", help="MKV und zusätzlich die Tonspur als Datei")
    ap.add_argument("--fancut", action="store_true",
                    help="Fan-Cut: --de = Hauptfassung (komplett), --en = Ergänzung (liefert fehlende Szenen)")
    ap.add_argument("--fc-full", action="store_true", help="Fan-Cut komplett neu kodieren (statt Smart-Cut)")
    ap.add_argument("--fc-encoder", default="x264", choices=["x264", "x265", "nvenc_h264", "nvenc_hevc"])
    ap.add_argument("--fc-crf", type=float, default=18.0)
    ap.add_argument("--fc-preset", default="slow")
    ap.add_argument("--fc-res", default="keep")
    ap.add_argument("--fc-deint", default="auto", choices=["auto", "bwdif", "ivtc", "off"])
    ap.add_argument("--fc-interp", action="store_true", help="Bildrate mit Zwischenbildern umrechnen")
    ap.add_argument("--fc-manual", default="", help="Ausschnitt von Hand: zoom,dx,dy,seitenverh. z. B. 1.1,0,0,1")
    ap.add_argument("--fc-no-color", action="store_true")
    ap.add_argument("--fc-no-bars", action="store_true")
    a = ap.parse_args(argv)
    job = Job(en_path=a.en, en_track=a.en_track, de_path=a.de, de_track=a.de_track, out_dir=a.out,
              fmt=a.format, channels=a.channels, bitrate=a.bitrate, mux_mkv=not a.no_mkv,
              speech_cuts=not a.no_speech, speech_ext_s=a.ext, whisper_model=a.whisper_model,
              deepl_key=a.deepl_key, ref_lang=a.ref_lang, adj_lang=a.adj_lang, err_mode=a.err_mode,
              detect_errors=not a.no_errors, allow_reorder=not a.no_reorder, project_file=a.project,
              video_match=not a.no_video, video_hw=not a.no_video_hw, tv_recording=not a.not_tv,
              sensitivity="tolerant" if a.tolerant else "normal",
              extra_tracks=tuple(int(x) for x in a.extra_tracks.split(",") if x.strip()),
              parts_mode=a.teile, upmix=not a.no_upmix, max_precision=a.max, fanedit=a.fanedit, audio_copy=a.auch_tonspur)
    if a.fancut:
        job.fancut, job.fc_smart, job.fc_encoder, job.fc_crf = True, not a.fc_full, a.fc_encoder, a.fc_crf
        job.fc_preset, job.fc_res, job.fc_deint = a.fc_preset, a.fc_res, a.fc_deint
        job.fc_fpsconv = "interp" if a.fc_interp else "drop"
        job.fc_color, job.fc_bars, job.fc_frame_review = not a.fc_no_color, not a.fc_no_bars, False
        if a.fc_manual:
            z, dx, dy, asp = (float(x) for x in a.fc_manual.split(","))
            job.fc_frame, job.fc_zoom, job.fc_dx, job.fc_dy, job.fc_aspect = "manual", z, dx, dy, asp
    if a.adj_subs_track is not None:
        job.adj_subs_mode, job.adj_subs_track = "track", a.adj_subs_track
    if a.subs_auto:
        job.subs_mode, job.subs_langs = "auto", tuple(x.strip() for x in a.subs_auto.split(",") if x.strip())
    elif a.subs_file:
        job.subs_mode, job.subs_file = "file", a.subs_file
    elif a.subs_track is not None:
        job.subs_mode, job.subs_track = "track", a.subs_track
    last = [-1]

    def prog(d):
        p = int(d["overall"] * 100)
        if p != last[0] and p % 5 == 0:
            last[0] = p
            print(f"[{p:3d}%] Schritt {d['step_no']}/{d['n_steps']} {d['step']}: {d['detail']}", file=sys.stderr)

    job.debug = a.debug
    r = run_job(job, print, prog, debug=(lambda m: print(m, file=sys.stderr)) if a.debug else None)
    return r


def check_file(argv):
    """dubsync --check-file DATEI.mkv [--repair] – fertige Datei prüfen und bei Bedarf reparieren."""
    from . import filecheck
    ap = argparse.ArgumentParser(prog="dubsync --check-file")
    ap.add_argument("path")
    ap.add_argument("--repair", action="store_true", help="bei Fehlern eine reparierte Kopie anlegen")
    ap.add_argument("--fancut", action="store_true",
                    help="Fan-Cut: --de = Hauptfassung (komplett), --en = Ergänzung (liefert fehlende Szenen)")
    ap.add_argument("--fc-full", action="store_true", help="Fan-Cut komplett neu kodieren (statt Smart-Cut)")
    ap.add_argument("--fc-encoder", default="x264", choices=["x264", "x265", "nvenc_h264", "nvenc_hevc"])
    ap.add_argument("--fc-crf", type=float, default=18.0)
    ap.add_argument("--fc-preset", default="slow")
    ap.add_argument("--fc-res", default="keep")
    ap.add_argument("--fc-deint", default="auto", choices=["auto", "bwdif", "ivtc", "off"])
    ap.add_argument("--fc-interp", action="store_true", help="Bildrate mit Zwischenbildern umrechnen")
    ap.add_argument("--fc-manual", default="", help="Ausschnitt von Hand: zoom,dx,dy,seitenverh. z. B. 1.1,0,0,1")
    ap.add_argument("--fc-no-color", action="store_true")
    ap.add_argument("--fc-no-bars", action="store_true")
    a = ap.parse_args(argv)
    r = filecheck.check_file(a.path, print, ask_repair=lambda t: a.repair)
    print("OK" if r["ok"] else "PROBLEME")
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    main()
