"""Play several players' audio as one, with a sound they all hear played once.

Summing N copies of one sound makes it N times as loud. A stream is turned
down by how much of what it plays an earlier stream is already playing: a
stream alone, or playing something nobody else is, keeps its level; of four
copies of one sound the first plays and the other three are silent.

Copies are dropped rather than averaged because they are rarely aligned, and
four copies a few milliseconds apart, averaged, cancel each other into a
quieter, hollow sound.

Copies from different players are not sample-aligned (each has its own buffer
in front of it), so they are matched by the best correlation over a short lag
rather than sample for sample. Pure: blocks in, a block out.
"""
from __future__ import annotations

import numpy as np

RATE = 48000
CHANNELS = 2
BLOCK = 480  # frames: 10 ms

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
# sound that starts in four streams is loud for 10 ms at most.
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


def targets(histories: np.ndarray, window: int = WINDOW, block: int = BLOCK // DECIMATE) -> np.ndarray:
    """The gain each stream should have, from (streams, window + lag) histories.

    A stream loses what it shares with the earlier stream most like it, up to
    as much of it as that stream plays: a copy of an earlier stream goes to 0,
    a quieter copy of a louder one too, a louder copy of a quieter one keeps
    the difference, and a stream sharing nothing keeps 1.

    Whether a stream is sounding, and how loud, is judged on the newest
    `block` alone: on the whole window, a sound that had just stopped still
    covered the one starting in its place, and swallowed its first 40 ms.
    """
    n = len(histories)
    recent = histories[:, -window:]
    newest = histories[:, -block:]
    energy = np.einsum("ij,ij->i", newest, newest) / block
    loud = energy > SILENCE
    out = np.ones(n)
    for i in range(n):
        if not loud[i]:
            continue
        for j in range(i):
            if not loud[j]:
                continue
            covered = min(1.0, float(np.sqrt(energy[j] / energy[i])))
            s = similarity(recent[i], histories[i], recent[j], histories[j])
            out[i] = min(out[i], 1.0 - s * covered)
    return out


class Merger:
    """Mixes one block from every stream at a time, keeping the history it
    needs to recognise a copy that arrives late."""

    def __init__(self, streams: int, window: int = WINDOW, max_lag: int = MAX_LAG):
        self.window = window
        self.histories = np.zeros((streams, window + max_lag))
        self.gains = np.ones(streams)

    def mix(self, blocks: np.ndarray) -> np.ndarray:
        """(streams, frames, channels) int16 -> (frames, channels) int16."""
        x = blocks.astype(np.float64) / 32768.0
        fresh = np.stack([_decimate(b) for b in x])
        step = fresh.shape[1]
        self.histories = np.concatenate((self.histories[:, step:], fresh), axis=1)
        want = targets(self.histories, self.window)
        new = np.where((want < self.gains) | (want >= 1.0), want, self.gains + (want - self.gains) * RELEASE)
        # Ramped across the block, so a gain change is never a click.
        ramp = np.linspace(0.0, 1.0, x.shape[1], endpoint=False)[None, :]
        gain = self.gains[:, None] + (new - self.gains)[:, None] * ramp
        self.gains = new
        out = np.einsum("sf,sfc->fc", gain, x)
        return np.clip(np.round(out * 32768.0), -32768, 32767).astype(np.int16)
