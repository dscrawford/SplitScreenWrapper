"""The merge against a real PulseAudio/PipeWire server: sinks made, sound in,
one stream out. Skipped where there is no server to talk to.

Records a null sink made default for the test, so nothing is played aloud.
"""
import shutil
import subprocess
import sys
import time
import wave

import numpy as np
import pytest

from splitscreen import audio

RATE = 48000
TOOLS = ("pactl", "parec", "paplay")


def server() -> bool:
    if any(shutil.which(t) is None for t in TOOLS):
        return False
    return subprocess.run(["pactl", "info"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not server(), reason="no PulseAudio/PipeWire server")


def write(path, mono):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.round(np.repeat(mono[:, None], 2, 1) * 32767).astype("<i2").tobytes())


@pytest.fixture
def speaker():
    done = subprocess.run(["pactl", "load-module", "module-null-sink", "sink_name=splitscreen_test_speaker"],
                          capture_output=True, text=True, check=True)
    was = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True).stdout.strip()
    subprocess.run(["pactl", "set-default-sink", "splitscreen_test_speaker"], check=True)
    yield "splitscreen_test_speaker"
    if was:
        subprocess.run(["pactl", "set-default-sink", was])
    subprocess.run(["pactl", "unload-module", done.stdout.strip()])


def level(speaker, plays) -> float:
    rec = subprocess.Popen(["parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=2",
                            f"--device={speaker}.monitor"], stdout=subprocess.PIPE)
    time.sleep(0.3)
    for p in [subprocess.Popen(["paplay", f"--device={sink}", str(f)]) for sink, f in plays]:
        p.wait()
    time.sleep(0.5)
    rec.terminate()
    x = np.frombuffer(rec.stdout.read(), "<i2").reshape(-1, 2)[:, 0] / 32768
    x = x[np.abs(x) > 0]
    return float(np.sqrt(np.mean(x ** 2))) if len(x) else 0.0


def test_four_players_hearing_one_sound_hear_it_once(tmp_path, speaker):
    notes = np.repeat([262, 330, 392, 523, 440, 349] * 5, RATE * 8 // 100)[: RATE * 2]
    melody = 0.2 * np.sign(np.sin(2 * np.pi * np.cumsum(notes) / RATE))
    write(tmp_path / "melody.wav", melody)
    write(tmp_path / "noise.wav", 0.08 * np.random.default_rng(1).standard_normal(RATE * 2))

    sinks = audio.Sinks.create(["p1", "p2", "p3", "p4"])
    helper = subprocess.Popen([sys.executable, "-m", "splitscreen.audio", *sinks.names.values()])
    try:
        time.sleep(1)
        p = list(sinks.names.values())
        one = level(speaker, [(speaker, tmp_path / "melody.wav")])
        merged = level(speaker, [(s, tmp_path / "melody.wav") for s in p])
        apart = level(speaker, [(p[0], tmp_path / "melody.wav"), (p[1], tmp_path / "noise.wav")])
        summed = level(speaker, [(speaker, tmp_path / "melody.wav"), (speaker, tmp_path / "noise.wav")])
    finally:
        helper.terminate()
        helper.wait()
        sinks.close()
    assert merged == pytest.approx(one, rel=0.2)
    assert apart == pytest.approx(summed, rel=0.1)
    listed = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True, text=True).stdout
    assert "splitscreen_" not in listed.replace("splitscreen_test_speaker", "")
