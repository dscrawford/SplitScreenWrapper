"""The merge: a sound every player hears plays once, a sound one player hears is untouched.

Signals are made to look like a GBA's: square-wave notes and noise bursts at
48 kHz, in 10 ms blocks, through the Merger exactly as the helper feeds it.
"""
import numpy as np
import pytest

from splitscreen.merge import BLOCK, LATENCY, RATE, Merger, similarities

rng = np.random.default_rng(7)


def square(freq: float, seconds: float, level: float = 0.25) -> np.ndarray:
    t = np.arange(int(RATE * seconds)) / RATE
    mono = level * np.sign(np.sin(2 * np.pi * freq * t))
    return np.stack((mono, mono), axis=1)


def noise(seconds: float, level: float = 0.1) -> np.ndarray:
    mono = level * rng.standard_normal(int(RATE * seconds))
    return np.stack((mono, mono), axis=1)


def melody(seconds: float) -> np.ndarray:
    """Notes that change every 80 ms, so a merge that only matches a held tone fails."""
    notes = [262, 330, 392, 523, 440, 349]
    parts = [square(notes[i % len(notes)], 0.08) for i in range(int(seconds / 0.08))]
    return np.concatenate(parts)


def delayed(signal: np.ndarray, ms: float) -> np.ndarray:
    pad = np.zeros((int(RATE * ms / 1000), 2))
    return np.concatenate((pad, signal))[: len(signal)]


def run(*streams: np.ndarray) -> np.ndarray:
    """Every stream through one Merger, block by block, lined up with the input."""
    length = min(len(s) for s in streams) // BLOCK * BLOCK
    merger = Merger(len(streams))
    padded = [np.concatenate((s[:length], np.zeros((LATENCY, 2)))) for s in streams]
    to16 = [np.round(s * 32767).astype(np.int16) for s in padded]
    out = [merger.mix(np.stack([s[i:i + BLOCK] for s in to16])) for i in range(0, length + LATENCY, BLOCK)]
    return np.concatenate(out)[LATENCY:].astype(np.float64) / 32768


def rms(x: np.ndarray, skip: float = 0.1) -> float:
    """Level after the first `skip` seconds, once the gains have settled."""
    x = x[int(RATE * skip):]
    return float(np.sqrt(np.mean(x * x)))


def test_one_stream_alone_is_untouched():
    sound = melody(1.0)
    out = run(sound)
    assert np.max(np.abs(out - sound[: len(out)])) < 1e-3


def test_a_sound_only_one_player_hears_keeps_its_level():
    sound = melody(1.0)
    silent = np.zeros_like(sound)
    out = run(sound, silent, silent, silent)
    assert rms(out) == pytest.approx(rms(sound), rel=0.01)


@pytest.mark.parametrize("players", [2, 3, 4])
def test_the_same_sound_from_every_player_plays_once(players):
    sound = melody(1.0)
    out = run(*[sound] * players)
    # Summed it would be `players` times as loud; merged it is one copy.
    assert rms(out) == pytest.approx(rms(sound), rel=0.05)


def test_copies_a_few_milliseconds_apart_are_still_one_sound():
    sound = melody(1.0)
    out = run(sound, delayed(sound, 3), delayed(sound, 7), delayed(sound, 12))
    assert rms(out) == pytest.approx(rms(sound), rel=0.05)


def test_different_sounds_keep_their_full_level():
    a, b = noise(1.0), delayed(noise(1.0), 0)
    out = run(a, b)
    assert rms(out) == pytest.approx(rms(a + b), rel=0.08)


def test_different_tunes_keep_their_full_level():
    a, b = square(262, 1.0), square(415, 1.0)
    out = run(a, b)
    assert rms(out) == pytest.approx(rms(a + b), rel=0.08)


def test_a_shared_sound_plays_once_beside_one_only_one_player_hears():
    shared = melody(1.0)
    own = 0.6 * noise(len(shared) / RATE)
    out = run(shared, shared, own)
    assert rms(out) == pytest.approx(rms(shared + own), rel=0.08)


def test_a_shared_sound_that_starts_mid_game_is_loud_for_one_block_at_most():
    quiet = np.zeros((RATE // 2, 2))
    sound = np.concatenate((quiet, melody(0.5)))
    out = run(sound, sound, sound, sound)
    start = RATE // 2
    after = out[start + BLOCK:]
    assert np.max(np.abs(after)) <= 0.25 * 1.05


def test_the_gain_comes_back_when_the_copies_stop():
    shared = melody(0.5)
    tail = melody(0.5)
    first = np.concatenate((shared, tail))
    second = np.concatenate((shared, np.zeros_like(tail)))
    out = run(first, second)
    assert rms(out[RATE // 2:], skip=0.15) == pytest.approx(rms(tail, skip=0.15), rel=0.05)


def test_silence_is_silence_and_never_nan():
    out = run(np.zeros((RATE // 10, 2)), np.zeros((RATE // 10, 2)))
    assert not np.any(out)
    assert not np.any(similarities(np.zeros((3, 752))))


def test_loud_sums_clip_rather_than_wrap():
    a, b = square(262, 0.2, level=0.9), square(415, 0.2, level=0.9)
    out = run(a, b)
    assert np.max(out) <= 1.0 and np.min(out) >= -1.0


def test_a_quieter_copy_adds_nothing_and_a_louder_one_only_the_difference():
    sound = melody(1.0)
    assert rms(run(sound, 0.5 * sound)) == pytest.approx(rms(sound), rel=0.05)
    assert rms(run(0.5 * sound, sound)) == pytest.approx(rms(sound), rel=0.05)


def test_a_sound_one_player_starts_as_a_shared_one_ends_is_heard_at_once():
    shared, own = melody(0.5), 0.6 * noise(0.5)
    gap = np.zeros_like(shared)
    first = np.concatenate((shared, gap))
    second = np.concatenate((shared, own[: len(gap)]))
    out = run(first, second)
    start = len(shared)
    # From the second block on: the first may still be ramping up.
    after = out[start + BLOCK: start + 5 * BLOCK]
    assert rms(after, skip=0) == pytest.approx(rms(own[BLOCK: 5 * BLOCK], skip=0), rel=0.1)


def test_a_sound_one_player_hears_over_a_shared_one_keeps_its_level():
    """Music everyone hears with one player's own sound over it: the music's
    copies go and the player's own sound stays. Where the music is louder than
    it at the same frequency some of it goes too; a whole-stream gain kept 4%."""
    music = melody(1.0)
    own = 0.6 * noise(len(music) / RATE)
    out = run(music, delayed(music, 3) + own, delayed(music, 7), delayed(music, 12))
    kept = out[: len(music)] - music[: len(out)]
    assert rms(kept) > 0.4 * rms(own)
    assert rms(out) == pytest.approx(rms(music + own), rel=0.05)


def test_a_shared_sound_keeps_its_ups_and_downs():
    """The merge takes copies away; it does not flatten what is left."""
    t = np.arange(RATE) / RATE
    swell = 0.05 + 0.3 * (0.5 + 0.5 * np.sin(2 * np.pi * 3 * t))[:, None]
    tune = melody(1.0)
    sound = tune * swell[: len(tune)]
    out = run(sound, delayed(sound, 5), delayed(sound, 10))
    env = lambda x: np.sqrt((x[: RATE // 480 * 480].reshape(-1, 480, 2) ** 2).mean(axis=(1, 2)))
    assert np.corrcoef(env(out)[10:], env(sound)[10:])[0, 1] > 0.98
