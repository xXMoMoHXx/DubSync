"""Vorschau-Ton für das Kontrollfenster.

Beide Tonspuren werden einmal als Stereo (24 kHz, 16 Bit) auf die Festplatte gelegt:
- ref.wav   Referenz-Spur (Zeitachse der Referenz)
- de.raw    anzupassende Spur (bereits im Tempo angepasst, Zeitachse t + d)
Daraus entstehen ohne erneutes Dekodieren in Sekundenbruchteilen:
- dub.wav   die zusammengesetzte Spur mit der aktuellen Schnittliste (Bereiche werden gezielt neu geschrieben)
- demap.wav die anzupassende Spur überall an der Referenz ausgerichtet (zum Vergleichen: „Deutsche Quelle“)
"""
import os
import struct
import subprocess
import threading

import numpy as np

from . import ff

SR = 24000
C = 2
BLK = 240              # Wellenform-Übersicht: ein Spitzenwert je 10 ms


def _wav_header(n):
    data = n * C * 2
    return (b"RIFF" + struct.pack("<I", 36 + data) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, C, SR, SR * C * 2, C * 2, 16) + b"data" + struct.pack("<I", data))


class Preview:
    def __init__(self, job, ea, da, res, tmpdir):
        from .pipeline import en_pre, de_input
        self.dir = os.path.join(tmpdir, "vorschau")
        os.makedirs(self.dir, exist_ok=True)
        self.E_dur, self.G_dur = res["E_dur"], res["G_dur"]
        self.N = int(np.ceil(self.E_dur * SR))
        self.p_ref = os.path.join(self.dir, "ref.wav")
        self.p_de = os.path.join(self.dir, "de.wav")
        self.p_dub = os.path.join(self.dir, "dub.wav")
        self.p_demap = os.path.join(self.dir, "demap.wav")
        self.cmds = {
            "ref": ff.decode_cmd(job.en_path, ea["rel"], SR, layout="stereo", pre_filters=en_pre(job)),
            "de": (lambda src: ff.decode_cmd(src[0], src[1], SR, layout="stereo", pre_filters=src[2]))(
                de_input(job, res, da)),
        }
        self.prog = {"ref": 0.0, "de": 0.0}
        self.pyr = {}          # Spitzenwerte je 10 ms (für schnelle Wellenformen)
        self.ready = False
        self.error = None
        self.ref = self.de = None
        self._lock = threading.Lock()
        self._procs = []

    # ------------------------------------------------------------------ Dekodieren
    def start(self, on_done=None):
        def run():
            try:
                th = [threading.Thread(target=self._decode, args=(k,), daemon=True) for k in ("ref", "de")]
                for t in th:
                    t.start()
                for t in th:
                    t.join()
                if self.error:
                    raise RuntimeError(self.error)
                self.ref = np.memmap(self.p_ref, np.int16, "r", offset=44).reshape(-1, C)
                self.de = np.memmap(self.p_de, np.int16, "r", offset=44).reshape(-1, C)
                with open(self.p_dub, "wb") as f:
                    f.write(_wav_header(self.N))
                    f.truncate(44 + self.N * C * 2)
                self.ready = True
            except Exception as e:
                self.error = str(e)
            if on_done:
                on_done()
        threading.Thread(target=run, daemon=True).start()

    def _decode(self, which):
        path = self.p_ref if which == "ref" else self.p_de
        total = (self.E_dur if which == "ref" else self.G_dur) * SR
        peaks = []
        p = subprocess.Popen(self.cmds[which], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             bufsize=1 << 20, **ff._POPEN_KW)
        self._procs.append(p)
        n = 0
        try:
            with open(path, "wb") as f:
                f.write(b"\0" * 44)
                blk = SR * C * 4 * 2          # 2 s float32
                while True:
                    b = p.stdout.read(blk)
                    if not b:
                        break
                    b = b[: len(b) // (C * 4) * (C * 4)]
                    x = np.frombuffer(b, np.float32)
                    q = (np.clip(x, -1, 1) * 32767).astype("<i2")
                    f.write(q.tobytes())
                    m = len(q) // C
                    k = m // BLK
                    if k:
                        peaks.append(np.abs(q[: k * BLK * C].reshape(k, BLK * C)).max(1).astype(np.int16))
                    if m % BLK:
                        peaks.append(np.abs(q[k * BLK * C:]).max(keepdims=True).astype(np.int16))
                    n += m
                    self.prog[which] = min(1.0, n / max(1, total))
                f.seek(0)
                f.write(_wav_header(n))
            self.pyr["en" if which == "ref" else "de"] = np.concatenate(peaks) if peaks else np.zeros(1, np.int16)
            p.wait()
            if n == 0:
                self.error = f"Vorschau: Tonspur ({which}) konnte nicht gelesen werden"
        except Exception as e:
            self.error = f"Vorschau ({which}): {e}"
        finally:
            if p.poll() is None:
                p.kill()

    def progress(self):
        return (self.prog["ref"] + self.prog["de"]) / 2

    def close(self):
        for p in self._procs:
            if p.poll() is None:
                p.kill()
        self.ref = self.de = None

    # ------------------------------------------------------------------ Lesen
    def _src(self, which, t0, n, d=0.0):
        """n Samples ab Zeit t0 (bei 'de' Zeit t0 + d) als float32 (n, 2); außerhalb = 0."""
        arr = self.ref if which == "en" else self.de
        out = np.zeros((n, C), np.float32)
        if arr is None or which == "sil":
            return out
        i0 = int(round((t0 + (d if which == "de" else 0.0)) * SR))
        a, b = max(0, i0), min(len(arr), i0 + n)
        if b > a:
            out[a - i0:b - i0] = arr[a:b].astype(np.float32) / 32768.0
        return out

    def peaks(self, which, t0, t1, npx, d=0.0):
        """Spitzenwert je Bildpunkt (0..1) für die Wellenform – schnell über die 10-ms-Übersicht."""
        arr = self.ref if which == "en" else self.de
        if arr is None or npx <= 0 or t1 <= t0:
            return np.zeros(max(0, npx), np.float32)
        off = d if which == "de" else 0.0
        e = np.linspace(t0 + off, t1 + off, npx + 1) * SR
        pyr = self.pyr.get(which)
        if pyr is not None and (e[-1] - e[0]) / npx >= 2 * BLK:
            src, idx = pyr, (e / BLK).astype(np.int64)
            n_ = len(pyr)
        else:                                        # stark hineingezoomt: direkt aus den Samples
            i0, i1 = int(max(0, e[0])), int(min(len(arr), e[-1] + 1))
            if i1 <= i0:
                return np.zeros(npx, np.float32)
            src = np.abs(arr[i0:i1]).max(1)
            idx = e.astype(np.int64) - i0
            n_ = len(src)
        idx = np.clip(idx, 0, n_)
        lo = idx[:-1]
        ok = lo < n_
        out = np.zeros(npx, np.float32)
        if ok.any():
            end = int(min(n_, max(idx[-1], lo[ok].max() + 1)))
            seg = np.abs(src[:end].astype(np.int32))
            out[ok] = np.maximum.reduceat(seg, lo[ok]).astype(np.float32) / 32768.0
        return out

    def energy(self, which, t0, t1, d=0.0, hop=0.02):
        """Lautheit (dB) in Schritten von hop Sekunden – zum Einrasten an leisen Stellen."""
        n = max(1, int((t1 - t0) / hop))
        x = self._src(which, t0, int(n * hop * SR), d)
        if not len(x):
            return np.full(n, -120.0)
        x = x[: n * int(hop * SR)].reshape(n, -1, C)
        rms = np.sqrt((x ** 2).mean(axis=(1, 2)) + 1e-12)
        return 20 * np.log10(rms)

    # ------------------------------------------------------------------ Schreiben
    def _mix(self, segs, r0, r1, demap=False):
        n0, n1 = max(0, int(r0 * SR)), min(self.N, int(np.ceil(r1 * SR)))
        n = n1 - n0
        out = np.zeros((max(0, n), C), np.float32)
        if n <= 0:
            return n0, out
        lst = demap_segs(segs) if demap else segs
        t0 = n0 / SR
        for i, sg in enumerate(lst):
            xin = max(0.005, sg.get("xf", 0.02)) if i else 0.0
            xout = max(0.005, lst[i + 1].get("xf", 0.02)) if i + 1 < len(lst) else 0.0
            lo, hi = max(t0, sg["a"] - xin / 2), min(n1 / SR, sg["b"] + xout / 2)
            if hi <= lo or sg["src"] == "sil":
                continue
            i0, i1 = int(round((lo - t0) * SR)), int(round((hi - t0) * SR))
            i1 = min(i1, n)
            if i1 <= i0:
                continue
            x = self._src(sg["src"], t0 + i0 / SR, i1 - i0, sg.get("d", 0.0))
            tt = t0 + (i0 + np.arange(i1 - i0)) / SR
            w = np.ones(i1 - i0, np.float32)
            if xin:
                w *= np.sin(np.pi / 2 * np.clip((tt - (sg["a"] - xin / 2)) / xin, 0, 1))
            if xout:
                w *= np.cos(np.pi / 2 * np.clip((tt - (sg["b"] - xout / 2)) / xout, 0, 1))
            g = 1.0 if demap else 10 ** (sg.get("gain", 0.0) / 20)
            out[i0:i1] += x * (w * g)[:, None]
        return n0, out

    def render(self, segs, r0=None, r1=None, demap=False):
        """dub.wav (und demap.wav) im Bereich r0..r1 neu schreiben (ganzer Film, wenn None)."""
        if not self.ready:
            return
        r0 = 0.0 if r0 is None else max(0.0, r0 - 1.0)
        r1 = self.E_dur if r1 is None else min(self.E_dur, r1 + 1.0)
        with self._lock:
            targets = [(self.p_dub, False)] + ([(self.p_demap, True)] if demap else [])
            for path, dm in targets:
                with open(path, "r+b") as f:
                    t = r0
                    while t < r1:                       # in Stücken von 60 s (wenig Speicher)
                        te = min(r1, t + 60.0)
                        n0, x = self._mix(segs, t, te, dm)
                        f.seek(44 + n0 * C * 2)
                        f.write((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
                        t = te

    def path(self, which):
        return {"dub": self.p_dub, "ref": self.p_ref, "de": self.p_de}[which]

    def snippet(self, path, t0, t1, which="dub", aoff=0.0):
        """Ausschnitt als eigene WAV-Datei."""
        src = self.path(which)
        lim = len(self.de) if which == "de" and self.de is not None else self.N
        n0, n1 = max(0, int((t0 + aoff) * SR)), min(lim, int((t1 + aoff) * SR))
        with open(src, "rb") as f:
            f.seek(44 + n0 * C * 2)
            data = f.read(max(0, n1 - n0) * C * 2)
        with open(path, "wb") as f:
            f.write(_wav_header(len(data) // (C * 2)))
            f.write(data)
        return path


def demap_segs(segs):
    """Alle Stücke als anzupassende Spur (Versatz vom nächsten deutschen Stück) – zum Vergleichen."""
    out = []
    ds = [(i, s) for i, s in enumerate(segs) if s["src"] == "de"]
    for i, s in enumerate(segs):
        if s["src"] == "de" or not ds:
            out.append(s)
            continue
        prv = next((x for j, x in reversed(ds) if j < i), None)
        nxt = next((x for j, x in ds if j > i), None)
        nb = prv if prv is not None else nxt
        out.append(dict(s, src="de", d=nb["d"], xf=s.get("xf", 0.02)))
    return out
