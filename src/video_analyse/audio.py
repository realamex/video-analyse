from fractions import Fraction

import av
import numpy as np
from scipy import fft, ndimage, signal

from .decoder import open_video
from .manifest import nearest


RATE = 22050
HOP = 128
FFT = 1024


def pcm(path):
    with open_video(path) as container:
        if not container.streams.audio:
            return np.empty(0, dtype=np.float32), 0.0
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="fltp", layout="mono", rate=RATE)
        chunks = []
        position = 0
        origin = None

        def append(output):
            nonlocal origin, position
            samples = output.to_ndarray()[0]
            timestamp = output.pts * output.time_base if output.pts is not None else None
            if origin is None:
                origin = timestamp if timestamp is not None else Fraction(0)
            offset = round((timestamp - origin) * RATE) if timestamp is not None else position
            if offset > position:
                chunks.append(np.zeros(offset - position, dtype=np.float32))
                position = offset
            samples = samples[max(0, position - offset):]
            chunks.append(samples)
            position += len(samples)

        for frame in container.decode(stream):
            for output in resampler.resample(frame):
                append(output)
        for output in resampler.resample(None):
            append(output)
    return (np.concatenate(chunks) if chunks else np.empty(0, dtype=np.float32), float(origin or 0))


def impact_features(samples):
    from librosa.decompose import hpss
    from librosa.filters import mel

    # Use the centered Hann STFT directly to avoid a first-run Numba compilation
    # in librosa.stft. HPSS and the Mel filter bank are still supplied by librosa.
    padded = np.pad(samples, FFT // 2)
    windows = np.lib.stride_tricks.sliding_window_view(padded, FFT)[::HOP]
    window = signal.windows.hann(FFT, sym=False).astype(np.float32)
    spectrum = np.abs(fft.rfft(windows * window, axis=1)).T
    _, percussive = hpss(spectrum, kernel_size=(17, 17))
    filters = mel(sr=RATE, n_fft=FFT, n_mels=48)
    return np.log1p(100 * (filters @ percussive)).astype(np.float32)


def onsets(features, origin, pts):
    from librosa.onset import onset_detect

    flux = np.maximum(0, np.diff(features, prepend=features[:, :1], axis=1)).mean(axis=0)
    maximum = float(flux.max())
    if not maximum:
        return []
    threshold = max(maximum * 0.07, float(np.median(flux) * 3))
    peaks = onset_detect(onset_envelope=flux, sr=RATE, hop_length=HOP, normalize=False,
                         pre_max=3, post_max=4, pre_avg=4, post_avg=5,
                         delta=threshold, wait=round(0.04 * RATE / HOP) - 1)
    result = {}
    for peak in peaks:
        time = origin + peak * HOP / RATE
        if not pts[0] - 0.05 <= time <= pts[-1] + 0.05:
            continue
        frame = nearest(pts, time)
        strength = float(flux[peak] / maximum)
        if frame not in result or strength > result[frame]["strength"]:
            result[frame] = dict(frame=frame, t=time, strength=strength)
    return list(result.values())


def sfx_matches(features, origin, pts, reference):
    samples, _ = pcm(reference)
    if not len(samples):
        raise ValueError("reference SFX has no audio samples")
    template = impact_features(samples)
    length = template.shape[1]
    if length > features.shape[1] or length < 2:
        return []
    size = template.size
    window = np.ones(length, dtype=np.float32)
    sums = signal.convolve(features.sum(axis=0), window, mode="valid")
    squares = signal.convolve((features ** 2).sum(axis=0), window, mode="valid")
    energy = np.sqrt(np.maximum(0, squares - sums ** 2 / size))
    candidates = []
    pitches = (-1.0, -0.5, 0.0, 0.5, 1.0)
    # Warp the log-Mel template along frequency while keeping its time span fixed.
    bins = np.arange(template.shape[0], dtype=float)
    for pitch in pitches:
        frequencies = bins / 48 * (2595 * np.log10(1 + (RATE / 2) / 700))
        hz = 700 * np.expm1(frequencies * np.log(10) / 2595) / 2 ** (pitch / 12)
        shifted_bins = np.interp(hz, 700 * np.expm1(frequencies * np.log(10) / 2595), bins)
        coordinates = np.meshgrid(shifted_bins, np.arange(length), indexing="ij")
        shifted = ndimage.map_coordinates(template, coordinates, order=1)
        shifted -= shifted.mean()
        norm = np.linalg.norm(shifted)
        if not norm:
            continue
        cross = signal.correlate(features, shifted, mode="valid", method="fft")[0]
        scores = np.clip(cross / np.maximum(energy * norm, 1e-6), -1, 1)
        anchor = int(np.argmax(template.sum(axis=0)))
        peaks, _ = signal.find_peaks(np.pad(scores, (1, 1)), height=0.45)
        for offset in peaks - 1:
            time = origin + (offset + anchor) * HOP / RATE
            if pts[0] <= time <= pts[-1]:
                candidates.append((float(scores[offset]), time, pitch))
    chosen = []
    for score, time, pitch in sorted(candidates, reverse=True):
        if all(abs(time - event["t"]) >= max(0.06, length * HOP / RATE / 2) for event in chosen):
            chosen.append(dict(ref=reference.name, frame=nearest(pts, time), t=time,
                               score=score, pitch_semitones=pitch))
    return sorted(chosen, key=lambda event: event["t"])


def audio_signals(path, pts, reference=None):
    samples, origin = pcm(path)
    if not len(samples) or not np.any(samples):
        return dict(audio_onsets=[], sfx_matches=[])
    features = impact_features(samples)
    return dict(audio_onsets=onsets(features, origin, pts),
                sfx_matches=sfx_matches(features, origin, pts, reference) if reference else [])
