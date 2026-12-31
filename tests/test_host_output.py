"""The frame goes on the screen it was launched from, from sway's own JSON (swaymsg -t get_tree / get_outputs).

Seen: a picker on a 3440x1440 monitor got a frame sized for the 2560x1440 one beside it, which had the focus.
"""

import json
from pathlib import Path

from splitscreen import screen, session

FIX = Path(__file__).parent / "fixtures"
TREE = json.loads((FIX / "sway-tree-three.json").read_text())
OUTPUTS = json.loads((FIX / "sway-outputs-three.json").read_text())
# session 9000 <- gotg 8000 <- picker 5000 <- steam 4000
PARENTS = {9000: 8000, 8000: 5000, 5000: 4000, 4000: 1}


def pick(pid, parents=PARENTS, tree=TREE, outputs=OUTPUTS):
    return screen.pick_host_output(tree, outputs, pid, parents.get)


def test_the_launching_window_s_output_not_the_focused_one():
    assert pick(9000) == screen.Output("DP-2", 3840, 0, 3440, 1440)


def test_the_nearest_ancestor_with_a_window_wins():
    # Steam's window is on DP-3, but the picker is nearer.
    assert pick(9000).name == "DP-2"
    assert pick(9000, {9000: 4000, 4000: 1}).name == "DP-3"


def test_no_window_among_the_ancestors_falls_back_to_the_focused_output():
    assert pick(9000, {9000: 1}).name == "DP-3"


def test_no_focused_output_falls_back_to_the_first_active():
    outputs = [dict(o, focused=False) for o in OUTPUTS]
    assert pick(9000, {9000: 1}, outputs=outputs).name == "DP-1"


def test_a_window_on_an_output_that_is_off_or_the_scratchpad_is_not_chosen():
    assert pick(9000, {9000: 7777, 7777: 1}).name == "DP-3"


def test_no_active_output_is_none():
    assert pick(9000, outputs=[dict(o, active=False) for o in OUTPUTS]) is None


def test_sway_is_asked_before_xrandr(monkeypatch):
    monkeypatch.setattr(screen, "host_output", lambda env: screen.Output("DP-2", 0, 0, 3440, 1440))
    monkeypatch.setattr(screen, "_xrandr", lambda env: (2560, 1440))
    assert screen.host_screen_size({"DISPLAY": ":1", "SWAYSOCK": "/x"}) == (3440, 1440)


def test_xrandr_when_the_host_is_not_sway(monkeypatch):
    monkeypatch.setattr(screen, "host_output", lambda env: None)
    monkeypatch.setattr(screen, "_xrandr", lambda env: (1280, 800))
    assert screen.host_screen_size({"DISPLAY": ":0"}) == (1280, 800)


def test_sway_s_socket_is_found_without_swaysock(tmp_path):
    import os

    sock = tmp_path / f"sway-ipc.{os.getuid()}.{os.getpid()}.sock"
    sock.touch()
    (tmp_path / f"sway-ipc.{os.getuid()}.999999999.sock").touch()  # a sway that is gone
    assert screen.host_sway_socket({"XDG_RUNTIME_DIR": str(tmp_path)}) == str(sock)
    assert screen.host_sway_socket({"SWAYSOCK": "/s", "XDG_RUNTIME_DIR": str(tmp_path)}) == "/s"
    assert screen.host_sway_socket({}) is None


def test_a_frame_that_follows_the_screen_fills_that_output():
    assert session.frame_command(3440, 1440, "DP-2", fill=True) == 'move container to output "DP-2", fullscreen enable'


def test_a_frame_the_config_sized_floats_on_that_output():
    assert session.frame_command(1920, 1080, "DP-2", fill=False) == (
        'move container to output "DP-2", floating enable, border none, resize set 1920 px 1080 px, move position center')


def test_no_output_known_floats_as_before():
    assert session.frame_command(1920, 1080, None, fill=True) == (
        "floating enable, border none, resize set 1920 px 1080 px, move position center")
    assert session.frame_command(None, None, None, fill=True) is None
