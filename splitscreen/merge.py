"""Play several players' audio as one, with a sound they all hear played once.

Summing N copies of one sound makes it N times as loud. Each stream is turned
down, frequency by frequency, by how much of it an earlier stream already
plays: a stream alone, or playing something nobody else is, keeps its level;
of four copies of one sound the first plays and the other three are silent.

Per frequency, not per stream: a player's own sound over music everyone hears
shares a stream with that music, and a whole-stream gain that dropped the
music's copy took the player's own sound down with it.

Copies are dropped rather than averaged because they are rarely aligned, and
four copies a few milliseconds apart, averaged, cancel each other into a
quieter, hollow sound.

Whether two streams are one sound at all is their best correlation over a
short lag (each has its own buffer in front of it, so they are not
sample-aligned); two different tunes that share a frequency both keep it.
Pure: blocks in, a block out, one block (10 ms) late.
"""
from __future__ import annotations

import numpy as np

RATE = 48000
CHANNELS = 2
BLOCK = 480  # frames: 10 ms
# Spectra are taken over two blocks, half overlapped, so the output is a block late.
FRAME = 2 * BLOCK
LATENCY = BLOCK
# sqrt-Hann for analysis and synthesis sums back to the input exactly at 50% overlap.
_TAPER = np.sqrt(np.hanning(FRAME + 1)[:-1])

# Analysis runs on a 12 kHz mono copy, at a sixteenth of the work; GBA and
# console audio keep most of what tells two sounds apart below 6 kHz.
DECIMATE = 4
WINDOW = 512  # analysis frames: ~43 ms
MAX_LAG = 240  # analysis frames: 20 ms either way

# Unrelated noise peaks near 0.15 over that many lags; one sound in two
# streams is near 1. Below KNEE is "different", above FULL is "the same".
KNEE = 0.3
FULL = 0.9

# Mean square, in full-scale units, below which a stream is silent.
SILENCE = 1e-7

# How far a gain rises back per block while a copy is fading out: ~15 ms.
# Nothing left to copy is back to 1 within a block, as is every fall, so a
# sound that starts in four streams is loud for 10 ms at most. The slow rise
# also keeps per-frequency gains from flickering into a warble.
RELEASE = 0.5


def _decimate(block: np.ndarray) -> np.ndarray:
    """(frames, channels) float -> mono at RATE / DECIMATE."""
    mono = block.mean(axis=1)
    usable = len(mono) - len(mono) % DECIMATE
    return mono[:usable].reshape(-1, DECIMATE).mean(axis=1)


def best_correlation(recent: np.ndarray, history: np.ndarray) -> float:
    """Highest normalised correlation of `recent` with any window of `history`.

    `history` is `recent`'s length plus the lags to try, ending at the same
    moment, so each candidate window overlaps `recent` completely.
    """
    n = len(recent)
    energy = float(recent @ recent)
    if energy <= 0.0 or len(history) < n:
        return 0.0
    dots = np.correlate(history, recent, mode="valid")
    squares = np.concatenate(([0.0], np.cumsum(history * history)))
    windows = squares[n:] - squares[:-n]
    denom = np.sqrt(np.maximum(windows, 1e-30) * energy)
    return float(np.max(dots / denom))


def similarity(recent_a, history_a, recent_b, history_b) -> float:
    """How much two streams are one sound, 0 to 1, whichever of them leads."""
    rho = max(best_correlation(recent_a, history_b), best_correlation(recent_b, history_a))
    return float(np.clip((rho - KNEE) / (FULL - KNEE), 0.0, 1.0))


def similarities(histories: np.ndarray, window: int = WINDOW, block: int = FRAME // DECIMATE) -> np.ndarray:
    """(streams, streams): how much stream i is one sound with each earlier j, 0 to 1.

    Whether a stream is sounding is judged on the frame being mixed alone: on
    the whole window, a sound that had just stopped still covered the one
    starting in its place, and swallowed its first 40 ms.
    """
    n = len(histories)
    recent = histories[:, -window:]
    newest = histories[:, -block:]
    loud = np.einsum("ij,ij->i", newest, newest) / block > SILENCE
    out = np.zeros((n, n))
    for i in range(n):
        for j in range(i):
            if loud[i] and loud[j]:
                out[i, j] = similarity(recent[i], histories[i], recent[j], histories[j])
    return out


def targets(mags: np.ndarray, covers: np.ndarray, same: np.ndarray) -> np.ndarray:
    """The gain of each stream at each frequency, from (streams, bins) magnitudes.

    Stream i keeps, in each bin, what an earlier stream like it does not
    already play there: a copy goes to 0, a louder copy keeps the difference,
    a bin only it has keeps 1. `covers` is each stream's loudest over this
    frame and the last, so a copy a few ms early still counts.
    """
    out = np.ones_like(mags)
    for i in range(len(mags)):
        for j in range(i):
            s = same[i, j]
            if s <= 0.0:
                continue
            covered = np.minimum(1.0, covers[j] / np.maximum(mags[i], 1e-12))
            out[i] = np.minimum(out[i], 1.0 - s * covered)
    return out


class Merger:
    """Mixes one block from every stream at a time, keeping the history it
    needs to recognise a copy that arrives late."""

    def __init__(self, streams: int, window: int = WINDOW, max_lag: int = MAX_LAG, channels: int = CHANNELS):
        self.window = window
        self.histories = np.zeros((streams, window + max_lag))
        self.previous = np.zeros((streams, BLOCK, channels))
        self.tail = np.zeros((BLOCK, channels))
        self.last_mags = np.zeros((streams, FRAME // 2 + 1))
        self.gains = np.ones((streams, FRAME // 2 + 1))

    def mix(self, blocks: np.ndarray) -> np.ndarray:
        """(streams, BLOCK, channels) int16 -> (BLOCK, channels) int16, LATENCY late."""
        x = blocks.astype(np.float64) / 32768.0
        fresh = np.stack([_decimate(b) for b in x])
        self.histories = np.concatenate((self.histories[:, fresh.shape[1]:], fresh), axis=1)
        same = similarities(self.histories, self.window)

        spectra = np.fft.rfft(np.concatenate((self.previous, x), axis=1) * _TAPER[None, :, None], axis=1)
        self.previous = x
        mags = np.abs(spectra).mean(axis=2)
        want = targets(mags, np.maximum(mags, self.last_mags), same)
        self.last_mags = mags
        self.gains = np.where((want < self.gains) | (want >= 1.0), want,
                              self.gains + (want - self.gains) * RELEASE)

        # The taper on the way out is what makes a gain change a crossfade, never a click.
        frame = np.fft.irfft(np.einsum("sb,sbc->bc", self.gains, spectra), n=FRAME, axis=0) * _TAPER[:, None]
        out = self.tail + frame[:BLOCK]
        self.tail = frame[BLOCK:]
        return np.clip(np.round(out * 32768.0), -32768, 32767).astype(np.int16)
