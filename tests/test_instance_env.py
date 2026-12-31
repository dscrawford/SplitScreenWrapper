"""What SDL in a copy needs reaches it through gamescope and bwrap: the launcher's hints and
mapping, the copy's own env, its pad and nobody else's.

Seen: a seated Puck drove nothing in a split Wind Waker HD; the copies are where that is checked.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from splitscreen import layout, session
from splitscreen.config import Instance, Session
from splitscreen.sandbox import bwrap_argv

SDL = {
    "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS": "1",
    "SDL_GAMECONTROLLERCONFIG": "030000005e0400008e02000010010000,danstick Player 1,a:b0,platform:Linux,",
    "SDL_GAMECONTROLLER_IGNORE_DEVICES_EXCEPT": "0x045e/0x028e",
    "SDL_JOYSTICK_HIDAPI": "0",
}
CLEARING = {"--clearenv", "--unsetenv", "--env", "--setenv"}


def launched(monkeypatch, tmp_path, inst):
    seen = {}

    class Popen:
        def __init__(self, argv, env, **_):
            seen.update(argv=argv, env=env)
            self.pid = 4242

    for k, v in SDL.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(session.subprocess, "Popen", Popen)
    runner = session.Runner(Session(instances=(inst,)), tmp_path)
    runner.slots = {inst.id: layout.Rect(0, 0, 1720, 1440)}
    runner.launch_instances({"WAYLAND_DISPLAY": "wayland-2", "DISPLAY": ":1"})
    return seen


def test_a_copy_gets_the_launcher_s_sdl_hints_and_its_own_env(monkeypatch, tmp_path):
    inst = Instance(id="p1", command=("game",), devices=("/dev/input/event257",), isolate_input=True,
                    gamescope=True, env=(("XDG_CACHE_HOME", "/elsewhere/p1"),))
    seen = launched(monkeypatch, tmp_path, inst)
    for k, v in SDL.items():
        assert seen["env"][k] == v
    assert seen["env"]["XDG_CACHE_HOME"] == "/elsewhere/p1"
    assert seen["env"]["DISPLAY"] == ":1"
    argv = seen["argv"]
    assert argv[0] == "gamescope" and "bwrap" in argv
    assert not CLEARING & set(argv[: argv.index("game")]), "something between the launcher and the game edits its env"
    assert ("--dev-bind", "/dev/input/event257", "/dev/input/event257") in zip(argv, argv[1:], argv[2:])


@pytest.mark.skipif(shutil.which("bwrap") is None, reason="no bwrap")
def test_inside_bwrap_the_env_and_udev_s_view_are_the_host_s(tmp_path):
    marker = tmp_path / "udev-data"
    marker.write_text("E:ID_INPUT_JOYSTICK=1\n")
    argv = bwrap_argv(["sh", "-c", f'env; cat {marker}; ls -A /dev/input | wc -l'], [])
    try:
        done = subprocess.run(argv, env={**os.environ, **SDL}, capture_output=True, text=True, timeout=20)
    except OSError as exc:
        pytest.skip(f"bwrap cannot run here: {exc}")
    if done.returncode and "namespace" in done.stderr:
        pytest.skip(f"bwrap cannot run here: {done.stderr.strip()}")
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    for k, v in SDL.items():
        assert f"{k}={v}" in lines
    # The rest of the filesystem (/run/udev's database among it) is the host's; /dev/input is empty here.
    assert "E:ID_INPUT_JOYSTICK=1" in lines
    assert lines[-1].strip() == "0"
