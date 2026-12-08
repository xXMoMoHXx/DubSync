"""Lautheitsmessung nach ITU-R BS.1770 / EBU R128 (nur numpy).

Die K-Filterung wird im Frequenzbereich angewendet (nur Betrag – für die Leistungsmessung
genügt das), danach Blöcke à 400 ms mit 75 % Überlappung und Gating (-70 LUFS / -10 LU)."""
import numpy as np


def _k_weight_mag2(freqs, fs):
    w = 2 * np.pi * freqs / fs
    z1 = np.exp(-1j * w)
    z2 = z1 * z1
    # Shelving-Stufe
    f0, G, Q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    K = np.tan(np.pi * f0 / fs)
    Vh = 10 ** (G / 20)
    Vb = Vh ** 0.4996667741545416
    a0 = 1 + K / Q + K * K
    b = [(Vh + Vb * K / Q + K * K) / a0, 2 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0]
    a = [1, 2 * (K * K - 1) / a0, (1 - K / Q + K * K) / a0]
    h1 = (b[0] + b[1] * z1 + b[2] * z2) / (a[0] + a[1] * z1 + a[2] * z2)
    # Hochpass-Stufe
    f0, Q = 38.13547087602444, 0.5003270373238773
    K = np.tan(np.pi * f0 / fs)
    d = 1 + K / Q + K * K
    a = [1, 2 * (K * K - 1) / d, (1 - K / Q + K * K) / d]
    h2 = (1 - 2 * z1 + z2) / (a[0] + a[1] * z1 + a[2] * z2)
    return np.abs(h1 * h2) ** 2


def channel_weights(channels):
    # ffmpeg-Reihenfolge: 5.1 = FL FR FC LFE BL BR ; 7.1 = FL FR FC LFE BL BR SL SR
    if channels == 6:
        return np.array([1, 1, 1, 0, 1.41, 1.41])
    if channels == 8:
        return np.array([1, 1, 1, 0, 1.41, 1.41, 1.41, 1.41])
    return np.ones(channels)


def integrated_loudness(x, fs):
    """x: (n, C) float32. Rückgabe LUFS oder None, wenn (fast) still / zu kurz."""
    n = len(x)
    blk = int(0.4 * fs)
    hop = int(0.1 * fs)
    if n < blk:
        return None
    mag2 = _k_weight_mag2(np.fft.rfftfreq(n, 1 / fs), fs)
    wts = channel_weights(x.shape[1])
    starts = np.arange(0, n - blk + 1, hop)
    z = np.zeros(len(starts))
    for c in range(x.shape[1]):
        if wts[c] == 0:
            continue
        y = np.fft.irfft(np.fft.rfft(x[:, c].astype(np.float64)) * np.sqrt(mag2), n)
        cs = np.concatenate([[0.0], np.cumsum(y * y)])
        z += wts[c] * (cs[starts + blk] - cs[starts]) / blk
    with np.errstate(divide="ignore"):
        lk = -0.691 + 10 * np.log10(np.maximum(z, 1e-20))
    gated = z[lk > -70]
    if len(gated) == 0:
        return None
    rel = -0.691 + 10 * np.log10(gated.mean()) - 10
    gated2 = z[(lk > -70) & (lk > rel)]
    if len(gated2) == 0:
        return None
    return float(-0.691 + 10 * np.log10(gated2.mean()))
