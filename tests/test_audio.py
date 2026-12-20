"""The audio plumbing around the merge: sinks, placeholders, and the pump."""
import os
import threading

import numpy as np

from splitscreen import audio
from splitscreen.config import instance_from_dict, session_from_dict
from splitscreen.merge import BLOCK, CHANNELS
from splitscreen.session import audio_env, start_audio, with_sinks


def test_placeholders_become_sinks_and_unknown_ones_the_default():
    sinks = {"gba1": "splitscreen_9_gba1"}
    assert audio.substitute("Dev={sink:gba1}", sinks) == "Dev=splitscreen_9_gba1"
    assert audio.substitute("Dev={sink:gba2}", sinks) == "Dev="
    assert audio.substitute("no placeholder", sinks) == "no placeholder"


def test_an_instance_gets_its_sinks_in_command_env_and_pre_launch():
    inst = instance_from_dict({
        "id": "fsa", "command": ["dolphin", "-C", "X={sink:gba1}"], "env": {"OUT": "{sink:gba2}"},
        "pre_launch": [["echo", "{sink:gba1}"]], "audio_streams": ["gba1", "gba2"],
    })
    made = with_sinks(inst, {"gba1": "s1", "gba2": "s2"})
    assert made.command == ("dolphin", "-C", "X=s1")
    assert dict(made.env) == {"OUT": "s2"}
    assert made.pre_launch == (("echo", "s1"),)


def test_a_whole_instance_is_sent_to_its_sink():
    inst = instance_from_dict({"id": "p1", "command": ["game"]})
    env = audio_env(inst, {"p1": "splitscreen_9_p1"})
    assert env["PULSE_SINK"] == "splitscreen_9_p1"
    assert env["SDL_AUDIODRIVER"] == "pulseaudio"
    assert audio_env(inst, {}) == {}


def test_an_instance_that_routes_its_own_streams_keeps_its_output():
    # FSA: the television is nobody's, so Dolphin's own output stays put.
    inst = instance_from_dict({"id": "fsa", "command": ["dolphin"], "audio_streams": ["gba1"]})
    assert audio_env(inst, {"gba1": "s1"}) == {}


def test_stream_names_are_unique_and_plain():
    ok = {"instances": [{"id": "a", "command": ["x"]}, {"id": "b", "command": ["x"]}], "audio": {"merge": True}}
    session = session_from_dict(ok)
    assert session.merge_audio and [i.streams for i in session.instances] == [("a",), ("b",)]
    clash = {"instances": [{"id": "a", "command": ["x"], "audio_streams": ["b"]}, {"id": "b", "command": ["x"]}]}
    try:
        session_from_dict(clash)
    except ValueError as exc:
        assert "unique" in str(exc)
    else:
        raise AssertionError("two streams called b were accepted")
    try:
        instance_from_dict({"id": "a", "command": ["x"], "audio_streams": ["no spaces"]})
    except ValueError as exc:
        assert "audio_streams" in str(exc)
    else:
        raise AssertionError("a stream name with a space was accepted")


def test_no_merge_unless_asked(tmp_path):
    session = session_from_dict({"instances": [{"id": "a", "command": ["x"]}]})
    sinks, helper = start_audio(session, tmp_path)
    assert sinks.names == {} and helper is None


def test_no_sound_server_means_no_merge_and_nothing_breaks(tmp_path):
    sinks = audio.Sinks.create(["a", "b"], pactl="/nonexistent/pactl")
    assert sinks.names == {}
    sinks.close()


def test_a_dead_sessions_sinks_are_found_and_a_live_ones_kept():
    listing = "\n".join([
        "536870913\tmodule-null-sink\tsink_name=splitscreen_111_gba1 rate=48000 channels=2",
        "536870914\tmodule-null-sink\tsink_name=splitscreen_222_gba1 rate=48000",
        "536870915\tmodule-null-sink\tsink_name=somebody_else",
        "536870916\tmodule-loopback\tsink_name=splitscreen_111_x",
    ])
    assert audio.stale_modules(listing, alive=lambda pid: pid == 222) == ["536870913"]


def test_sinks_are_made_and_unmade_with_pactl(tmp_path):
    log = tmp_path / "calls"
    fake = tmp_path / "pactl"
    fake.write_text(f"""#!/bin/sh
echo "$*" >> {log}
case "$1" in
  list) printf '7\\tmodule-null-sink\\tsink_name=splitscreen_99999999_old\\n' ;;
  load-module) echo 4$(wc -l < {log}) ;;
esac
""")
    fake.chmod(0o755)
    sinks = audio.Sinks.create(["gba1", "gba2"], pactl=str(fake))
    pid = os.getpid()
    assert sinks.names == {"gba1": f"splitscreen_{pid}_gba1", "gba2": f"splitscreen_{pid}_gba2"}
    sinks.close()
    calls = log.read_text().splitlines()
    assert calls[0] == "list short modules"
    assert calls[1] == "unload-module 7"  # beyond pid_max: that session cannot be running
    assert calls[2].startswith(f"load-module module-null-sink sink_name=splitscreen_{pid}_gba1 ")
    assert calls[-2:] == ["unload-module 44", "unload-module 43"]
    assert sinks.names == {}


def _feed(fd: int, data: bytes) -> None:
    os.write(fd, data)
    os.close(fd)


def _drain(fd: int, into: bytearray) -> None:
    while chunk := os.read(fd, 65536):
        into.extend(chunk)


def test_the_pump_plays_two_copies_as_one():
    tone = (8000 * np.sign(np.sin(np.arange(BLOCK * 40) * 0.05))).astype("<i2")
    stereo = np.repeat(tone, CHANNELS).tobytes()
    (r1, w1), (r2, w2), (ro, wo) = os.pipe(), os.pipe(), os.pipe()
    collected = bytearray()
    threads = [threading.Thread(target=_feed, args=(w1, stereo)), threading.Thread(target=_feed, args=(w2, stereo)),
               threading.Thread(target=_drain, args=(ro, collected))]
    for t in threads:
        t.start()
    audio.pump([r1, r2], wo, drop=False)
    os.close(wo)
    for t in threads:
        t.join()
    out = np.frombuffer(bytes(collected), dtype="<i2").reshape(-1, CHANNELS)
    assert len(out) == BLOCK * 40
    level = np.sqrt(np.mean(out[BLOCK * 10:, 0].astype(float) ** 2))
    one = np.sqrt(np.mean(tone[BLOCK * 10:].astype(float) ** 2))
    assert abs(level / one - 1) < 0.05


def test_a_stream_that_runs_ahead_is_cut_back_to_one_block():
    r, w = os.pipe()
    size = BLOCK * CHANNELS * 2
    os.write(w, bytes(size * 10))
    audio._drop_backlog(r)
    assert audio._queued(r) == size
    os.write(w, bytes(size * 2))
    audio._drop_backlog(r)
    assert audio._queued(r) == size * 3  # a little behind is left alone
    os.close(w)
    os.close(r)
