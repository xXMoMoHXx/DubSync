"""Eigener Player für das Kontrollfenster (ersetzt VLC).

- Ton: spielt die fertigen Vorschau-Dateien (24 kHz Stereo, 16 Bit) direkt über die Soundkarte ab
  (Paket „sounddevice“). Umschalten zwischen Ergebnis / ganzer Referenz / ganzer anzupassender Spur geht
  sofort und ohne Versatz, weil nur die gelesene Datei gewechselt wird. Der Ton ist die Uhr.
- Bild: ffmpeg dekodiert die Referenz (wenn möglich auf der Grafikkarte, HDR wird in normale Farben
  umgerechnet) und liefert fertige Bilder in Fenstergröße. Das Bild richtet sich nach der Ton-Uhr –
  hinkt es hinterher, werden Bilder ausgelassen; ist es zu weit weg, wird neu angesetzt.
- Ohne Soundkarte läuft die Uhr über die Systemzeit (Bild ohne Ton).
Alle Zeiten auf der Zeitachse der Referenz-Tonspur. Tk wird nur im Hauptthread angefasst.
"""
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk

import numpy as np

from . import ff

try:
    import sounddevice as sd
except Exception:            # noqa: BLE001 – auch OSError, wenn PortAudio fehlt
    sd = None
try:
    from PIL import Image, ImageTk
except Exception:            # noqa: BLE001
    Image = ImageTk = None

SR = 24000
FPS_MAX = 30.0
MAX_W = 1280
HDR_TRC = ("smpte2084", "arib-std-b67")
F8 = ("Segoe UI", 9) if sys.platform == "win32" else ("DejaVu Sans", 9)


def _rate(s):
    try:
        a, b = str(s).split("/")
        a, b = float(a), float(b)
        return a / b if a > 0 and b > 0 else None
    except (ValueError, TypeError):
        try:
            return float(s) or None
        except (ValueError, TypeError):
            return None


def video_info(path):
    """Breite, Höhe (mit Pixel-Seitenverhältnis), Bildrate und HDR des ersten Videostroms."""
    p = ff.run([ff.FFPROBE, "-v", "error", "-select_streams", "V:0", "-show_entries",
                "stream=width,height,r_frame_rate,avg_frame_rate,sample_aspect_ratio,color_transfer",
                "-of", "default=nw=1", path], check=False)
    d = {}
    for line in (p.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip()
    w, h = int(d.get("width", 0) or 0), int(d.get("height", 0) or 0)
    if not w or not h:
        return None
    sar = _rate((d.get("sample_aspect_ratio") or "1:1").replace(":", "/")) or 1.0
    fps = _rate(d.get("avg_frame_rate")) or _rate(d.get("r_frame_rate")) or 25.0
    if fps > 120:
        fps = _rate(d.get("r_frame_rate")) or 25.0
    return dict(w=w, h=h, dar=w * sar / h, fps=fps, fps_s=d.get("r_frame_rate") or "25",
                hdr=d.get("color_transfer", "") in HDR_TRC)


class MediaPlayer:
    """Bild + Ton im Kontrollfenster. Gleiche Bedienung wie der frühere VLC-Player."""

    def __init__(self, parent, video, off, bg="black"):
        self.video, self.off = video, off
        self.cv = tk.Canvas(parent, bg=bg, highlightthickness=0)
        self.cv.pack(fill="both", expand=True)
        self.ok = True                  # bedienbar ist er immer (notfalls ohne Bild oder ohne Ton)
        self.err = None
        self.note = ""
        self.audio = None
        self.aoff = 0.0
        # Ton / Uhr
        self._data = None
        self._aoffN = 0
        self._pos = 0                   # nächste Probe, die an die Soundkarte geht (Zeitachse der Referenz)
        self._playing = False
        self._t_play = 0.0              # Zeit beim letzten Start
        self._wall = None               # Systemzeit beim Start (nur ohne Soundkarte)
        self._lat = 0.0
        self._stream = None
        self._open_audio()
        # Bild
        self.vi = None
        self._hw = True
        self._hdr_ok = True
        self._gen = 0
        self._proc = None
        self._q = queue.Queue(maxsize=6)
        self._next = None
        self._shown_t = None
        self._last_req = None
        self._size = (0, 0)
        self._img = None
        self._img_item = None
        self._resize_job = None
        self._first = False
        self._restart_t = 0.0
        self._closed = False
        self.frames_shown = 0
        self.frames_dropped = 0
        if video:
            threading.Thread(target=self._probe, daemon=True).start()
        else:
            self._text("Keine Videodatei – nur Ton.")
        self.cv.bind("<Configure>", self._on_resize)
        self.cv.after(15, self._tick)

    # ------------------------------------------------------------------ Ton
    def _open_audio(self):
        if os.environ.get("DUBSYNC_NO_AUDIO"):
            self.note = "Ton abgeschaltet (Test)."
            return
        if sd is None:
            self.note = "Kein Tonausgang (Paket sounddevice fehlt) – Bild läuft ohne Ton."
            return
        try:
            self._stream = sd.OutputStream(samplerate=SR, channels=2, dtype="int16", blocksize=1024,
                                           latency="high", callback=self._cb)
            self._stream.start()
            lat = self._stream.latency
            self._lat = float(lat[1] if isinstance(lat, (tuple, list)) else lat or 0.0)
        except Exception as e:          # noqa: BLE001 – keine Soundkarte, Treiberfehler …
            self._stream = None
            self.note = f"Kein Tonausgang ({e}) – Bild läuft ohne Ton."

    def _cb(self, out, frames, _ti, _status):
        if not self._playing:
            out.fill(0)
            return
        d = self._data
        i = self._pos + self._aoffN
        out.fill(0)
        if d is not None:
            a, b = max(0, i), min(len(d), i + frames)
            if b > a:
                out[a - i:b - i] = d[a:b]
        self._pos += frames

    def _map(self, path):
        try:
            return np.memmap(path, np.int16, "r", offset=44).reshape(-1, 2)
        except (OSError, ValueError):
            return None

    # ------------------------------------------------------------------ Bedienung (wie früher)
    def load(self, audio, t=0.0, play=False, aoff=0.0):
        """Ton-Datei wählen und an Stelle t setzen. aoff: Ton-Datei läuft um aoff Sekunden versetzt."""
        if audio != self.audio or self._data is None:
            self._data = self._map(audio)
            self.audio = audio
        self.aoff = aoff
        self._aoffN = int(round(aoff * SR))
        was = self._playing
        if not (was and abs(t - self.time()) < 0.3):    # nur Spur gewechselt: nahtlos weiterlaufen
            self.seek(t)
        if play and not was:
            self.play()
        elif not play and was:
            self.pause()

    def reload(self, audio=None, aoff=None):
        """Vorschau wurde neu geschrieben: die Datei wird direkt gelesen, also nur ggf. Datei/Versatz wechseln."""
        if audio and audio != self.audio:
            self.load(audio, self.time(), self.playing(), self.aoff if aoff is None else aoff)
        elif aoff is not None and aoff != self.aoff:
            self.aoff = aoff
            self._aoffN = int(round(aoff * SR))

    def toggle(self):
        self.pause() if self.playing() else self.play()

    def playing(self):
        return self._playing

    def time(self):
        if not self._playing:
            return self._pos / SR
        wall = self._t_play + (time.perf_counter() - self._wall)
        if self._stream is None:
            return wall
        ta = self._pos / SR - self._lat
        if ta > wall + 1.0:             # Tonausgang läuft nicht in Echtzeit (defekter Treiber) -> Systemuhr
            self._broken_audio()
            return wall
        return max(self._t_play, ta)

    def _broken_audio(self):
        st, self._stream = self._stream, None
        self.note = "Tonausgang arbeitet nicht in Echtzeit – Bild läuft ohne Ton."
        try:
            st.stop()
            st.close()
        except Exception:               # noqa: BLE001
            pass

    def play(self):
        if self._playing:
            return
        t = self._pos / SR
        self._t_play = t
        self._wall = time.perf_counter()
        self._playing = True
        if self._shown_t is None or abs(self._shown_t - t) > 0.25:
            self._vstart(t)

    def pause(self):
        if not self._playing:
            return
        t = self.time()
        self._playing = False
        self._pos = int(round(t * SR))
        self._t_play = t
        if self._shown_t is None or abs(self._shown_t - t) > 0.08:
            self._vstart(t)             # genaues Standbild der Pausenstelle

    def seek(self, t):
        t = max(0.0, t)
        self._pos = int(round(t * SR))
        self._t_play = t
        self._wall = time.perf_counter()
        self._vstart(t)

    def sync(self):
        """Früher für VLC nötig – das Bild folgt jetzt laufend selbst der Ton-Uhr."""

    def close(self):
        self._closed = True
        self._playing = False
        self._vstop()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:           # noqa: BLE001
                pass
            self._stream = None
        self._data = None

    # ------------------------------------------------------------------ Bild: ffmpeg
    def _probe(self):
        try:
            vi = video_info(self.video)
        except Exception as e:          # noqa: BLE001
            vi, self.err = None, str(e)
        self.vi = vi
        if vi is None:
            self.err = self.err or "Video konnte nicht gelesen werden"
        self._want_video = True

    def _target_size(self):
        cw, ch = max(16, self.cv.winfo_width()), max(16, self.cv.winfo_height())
        vi = self.vi
        dar = vi["dar"] if vi else 16 / 9
        w = min(cw, MAX_W)
        h = w / dar
        if h > ch:
            h = ch
            w = h * dar
        w, h = max(16, int(w) // 2 * 2), max(16, int(h) // 2 * 2)
        return w, h

    def _filters(self, w, h, hdr):
        vi = self.vi
        fps = vi["fps"]
        rate = vi["fps_s"] if fps <= FPS_MAX + 0.01 else f"{FPS_MAX:g}"
        if hdr:
            core = (f"zscale=w={w}:h={h}:filter=bilinear,zscale=t=linear:npl=100,format=gbrpf32le,"
                    f"zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv")
        else:
            core = f"scale={w}:{h}:flags=bilinear"
        return f"fps={rate},{core},format=rgb24", (_rate(rate) or 25.0)

    def _vstop(self):
        self._gen += 1
        p, self._proc = self._proc, None
        if p is not None and p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass
        self._next = None
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass

    def _vstart(self, t):
        if not self.video or self._closed:
            return
        self._last_req = t
        if self.vi is None:
            return                      # kommt nach dem Einlesen der Videodaten
        self._vstop()
        self._first = True
        w, h = self._target_size()
        self._size = (w, h)
        gen = self._gen
        threading.Thread(target=self._vrun, args=(gen, t, w, h), daemon=True).start()

    def _cmd(self, t, w, h, hw, hdr):
        vf, fps = self._filters(w, h, hdr)
        ss = max(0.0, t + self.off)
        cmd = [ff.FFMPEG, "-v", "error", "-nostdin"]
        if hw:
            cmd += ["-hwaccel", "auto"]
        cmd += ["-ss", f"{ss:.3f}", "-i", self.video, "-map", "0:V:0", "-an", "-sn", "-dn",
                "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
        return cmd, fps, ss - self.off

    def _vrun(self, gen, t, w, h):
        tries = [(self._hw, self.vi["hdr"] and self._hdr_ok)]
        if self._hw:
            tries.append((False, self.vi["hdr"] and self._hdr_ok))
        if self.vi["hdr"] and self._hdr_ok:
            tries.append((False, False))
        for hw, hdr in tries:
            if gen != self._gen:
                return
            n = self._vread(gen, t, w, h, hw, hdr)
            if n != 0 or gen != self._gen:
                if n > 0:
                    if not hw and self._hw:
                        self._hw = False                 # Grafikkarte klappt hier nicht – ab jetzt Prozessor
                    if self.vi["hdr"] and not hdr:
                        self._hdr_ok = False
                return
        if gen == self._gen:
            self.err = "Video konnte nicht dekodiert werden"

    def _vread(self, gen, t, w, h, hw, hdr):
        cmd, fps, t0 = self._cmd(t, w, h, hw, hdr)
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
                                 **ff._POPEN_KW)
        except OSError as e:
            self.err = str(e)
            return -1
        if gen != self._gen:
            p.kill()
            return -1
        self._proc = p
        size = w * h * 3
        k = 0
        try:
            while gen == self._gen:
                buf = bytearray(size)
                mv, got = memoryview(buf), 0
                while got < size:
                    r = p.stdout.readinto(mv[got:])
                    if not r:
                        break
                    got += r
                if got < size:
                    break
                item = (gen, t0 + k / fps, w, h, bytes(buf))
                k += 1
                while gen == self._gen:
                    try:
                        self._q.put(item, timeout=0.2)
                        break
                    except queue.Full:
                        continue
        finally:
            if p.poll() is None:
                p.kill()
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        return k

    # ------------------------------------------------------------------ Bild: anzeigen (Hauptthread)
    def _get(self):
        if self._next is not None:
            it, self._next = self._next, None
            return it
        try:
            return self._q.get_nowait()
        except queue.Empty:
            return None

    def _tick(self):
        if self._closed:
            return
        try:
            if getattr(self, "_want_video", False):
                self._want_video = False
                if self.vi is None:
                    self._text(f"Kein Bild ({self.err}).")
                else:
                    self._vstart(self._last_req if self._last_req is not None else self.time())
            t = self.time()
            show = None
            while True:
                it = self._get()
                if it is None:
                    break
                if it[0] != self._gen:
                    continue
                if it[1] <= t + 0.01 or (self._first and not self._playing):
                    if show is not None:
                        self.frames_dropped += 1
                    show = it
                    self._first = False
                    if not self._playing:
                        break
                else:
                    self._next = it
                    break
            if show is not None:
                self._show(show)
            elif self._playing and self.vi is not None and self._shown_t is not None and \
                    self._next is None and t - self._shown_t > 2.0 and \
                    time.perf_counter() - self._restart_t > 5.0:
                self._restart_t = time.perf_counter()     # Bild hängt weit hinterher: einmal neu ansetzen
                self._vstart(t + 0.5)
        except tk.TclError:
            return
        self.cv.after(10 if self._playing else 30, self._tick)

    def _show(self, it):
        _, ft, w, h, data = it
        self._shown_t = ft
        self.frames_shown += 1
        if Image is not None:
            im = Image.frombuffer("RGB", (w, h), data, "raw", "RGB", 0, 1)
            if self._img is None or self._img.width() != w or self._img.height() != h:
                self._img = ImageTk.PhotoImage(im)
            else:
                self._img.paste(im)
        else:
            ppm = b"P6 %d %d 255\n" % (w, h) + data
            self._img = tk.PhotoImage(data=ppm, format="PPM")
        cw, ch = self.cv.winfo_width(), self.cv.winfo_height()
        if self._img_item is None:
            self.cv.delete("txt")
            self._img_item = self.cv.create_image(cw // 2, ch // 2, image=self._img, anchor="center")
        else:
            self.cv.itemconfigure(self._img_item, image=self._img)
            self.cv.coords(self._img_item, cw // 2, ch // 2)

    def _text(self, msg):
        self.cv.delete("txt")
        self.cv.create_text(max(20, self.cv.winfo_width() // 2), max(20, self.cv.winfo_height() // 2),
                            text=msg, fill="#ddd", font=F8, tags="txt", width=500)

    def _on_resize(self, _e=None):
        if self._img_item is not None:
            self.cv.coords(self._img_item, self.cv.winfo_width() // 2, self.cv.winfo_height() // 2)
        if self._resize_job:
            self.cv.after_cancel(self._resize_job)
        self._resize_job = self.cv.after(250, self._resized)

    def _resized(self):
        self._resize_job = None
        if self.vi is None or self._closed:
            return
        if self._target_size() != self._size:
            self._vstart(self.time())

    def status(self):
        """Kurzer Hinweis für die Anzeige unter dem Bild."""
        parts = []
        if self.note:
            parts.append(self.note)
        if self.err:
            parts.append(f"Bild: {self.err}")
        return " · ".join(parts)
