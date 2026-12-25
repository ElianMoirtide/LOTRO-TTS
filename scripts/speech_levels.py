"""Dialogue loudness control for mono speech, before fades and pause padding."""

from functools import lru_cache

import numpy as np
from scipy.signal import sosfilt


@lru_cache(maxsize=4)
def _k_weighting(rate):
    """BS.1770 shelf and high-pass sections, recalculated for the source rate."""
    def section(freq, q, gain):
        k = np.tan(np.pi * freq / rate)
        h = 10 ** (gain / 20)
        m = h ** 0.499666774155
        a = np.array([1 + k/q + k*k, 2*(k*k - 1), 1 - k/q + k*k])
        b = np.array([h + k*m/q + k*k, 2*(k*k - h), h - k*m/q + k*k]) if gain else np.array([1, -2, 1])
        return np.concatenate((b, a)) / a[0]

    return np.stack((section(1681.97445, 0.70717524, 3.99984),
                     section(38.13547, 0.500327, 0)))


def _loudness(power):
    return -0.691 + 10 * np.log10(max(float(power), 1e-12))


def _tame_restarts(out, power, rate, previous_tail):
    """Reduce only strong attacks, including those after pauses inside a request."""
    hop = max(1, round(0.02 * rate))
    frames = power[:power.size // hop * hop].reshape(-1, hop)
    voiced = np.flatnonzero(frames.mean(axis=1) > 1e-5)
    # Start the envelope in the quiet gap, before the next consonant.
    gaps = np.flatnonzero(np.diff(voiced) >= 18)
    starts = [((voiced[i] + 1) * hop, (voiced[i+1] - 1) * hop) for i in gaps]
    for last, start in [(0, 0), *starts]:
        if last:
            # Ignore the pause itself when measuring the previous phrase.
            previous_tail = _loudness(power[max(0, last-rate):last].mean())
        attack = power[start:start + rate]
        if attack.size < rate // 5:
            continue
        ceiling = -19.5 if previous_tail is None else np.clip(previous_tail + 2.5, -21.5, -19.5)
        excess = max(_loudness(attack[:round(rate * 0.4)].mean()) - ceiling,
                     _loudness(attack.mean()) - ceiling + 0.5)
        if excess <= 0:
            continue
        n = min(out.size - start, round(rate * 1.5))
        # Preserve the level of very brief calls and the natural release.
        amount = min(5., excess) * min(1., n / (rate * 1.5))
        release = np.clip((np.arange(n) / rate - 0.55) / 0.95, 0., 1.)
        reduction = 0.5 * amount * (1 + np.cos(np.pi * release))
        envelope = 10 ** (-reduction / 20)
        out[start:start+n] *= envelope
        power[start:start+n] *= envelope ** 2
    return _loudness(power[-rate:].mean())


def level_speech(wav, rate, history=None, voice=None):
    """Measure K-weighted speech in overlapping windows. Never filter the audible signal."""
    if not wav.size:
        return wav
    power = sosfilt(_k_weighting(rate), wav) ** 2
    hop = max(1, round(0.1 * rate))
    window = min(4 * hop, wav.size)
    sums = np.cumsum(np.r_[0., power])
    blocks = (sums[window::hop] - sums[:-window:hop]) / window
    # Speech gate deliberately ignores quiet breaths and gaps. Short utterances
    # use a partial window, so this is a speech estimate, not programme LUFS.
    active = blocks[blocks > 1e-5]
    out = wav.astype(np.float32, copy=True)
    if active.size and wav.size >= hop:
        active = active[active >= active.mean() * 0.1]
        level = _loudness(active.mean())
        previous = history.get(voice) if history is not None else None
        gain = float(np.clip(-21.0 - level, -12., 6.))
        # A brief interjection is a poor guide to vocal level. Retain the
        # same speaker's calibration across paragraphs and narrator switches.
        reliability = min(1., (active.size + 3) / 12)
        if previous is not None:
            gain += float(np.clip((previous[0] - gain) * (1 - reliability), -2., 1.))
        elif gain > 0:
            gain *= reliability
        out *= np.float32(10 ** (gain / 20))

        if history is not None:
            history[voice] = (gain, level)

    # Soft knee only on rare peaks. A single plosive must not turn down
    # the whole sentence.
    hot = np.abs(out) > 0.85
    if hot.any():
        peaks = out[hot]
        out[hot] = np.sign(peaks) * (0.85 + 0.10 * np.tanh((np.abs(peaks) - 0.85) / 0.10))
    return out
