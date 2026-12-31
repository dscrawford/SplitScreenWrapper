"""How big the screen is, asked of the host rather than assumed.

A frame size used to be written into the config -- 1920x1080, because that is
what the machine it was written on had -- and a nested compositor of that size
on a Steam Deck's 1280x800 panel hangs off the edge with a player's Game Boy
somewhere past the bezel. The layouts are already fractions of the frame; this
is the frame following the screen.

Two questions, in order: a sway host, through its socket, for the output
showing the window that launched us (see pick_host_output); then an X display
(gamescope, KDE's Xwayland, a plain X session) through xrandr. Neither
answering leaves the size to the nested compositor's own default.
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .procmatch import parent_pid

# "eDP-1 connected primary 1280x800+0+0 right (normal left ...) 100mm x 160mm"
# -- an output's geometry on the screen, which is what the frame should fill.
_CONNECTED = re.compile(r"^(\S+) connected (primary )?(\d+)x(\d+)\+\d+\+\d+", re.MULTILINE)
# "Screen 0: minimum 320 x 200, current 1280 x 800, maximum 16384 x 16384"
_CURRENT = re.compile(r"\bcurrent\s+(\d+)\s*x\s*(\d+)")


def parse_xrandr(text: str) -> tuple[int, int] | None:
    """The screen size out of `xrandr --current`.

    An output's geometry, the primary one first: that is the size it takes
    on the screen after rotation, and one monitor's rather than the desktop
    spanning all of them. Not the starred mode -- a Steam Deck's panel is
    800x1280 and is shown rotated, so its mode is portrait while its
    geometry is 1280x800, and a frame sized from the mode came up on its
    side. The "current" figure is the fallback for an xrandr that lists no
    outputs it can size.
    """
    outputs = _CONNECTED.findall(text)
    if outputs:
        primary = [o for o in outputs if o[1]]
        _, _, width, height = (primary or outputs)[0]
        return int(width), int(height)
    current = _CURRENT.search(text)
    if current:
        return int(current.group(1)), int(current.group(2))
    return None


# Which xrandr to ask. The one on PATH, unless SPLITSCREEN_XRANDR names
# another: a test harness pretending to be a machine with a different panel
# hands over that machine's xrandr, verbatim, and a launcher's PATH prefix
# would otherwise win over anything it put in front.
XRANDR_ENV = "SPLITSCREEN_XRANDR"


def _xrandr(environ: Mapping[str, str]) -> tuple[int, int] | None:
    if not environ.get("DISPLAY"):
        return None
    try:
        done = subprocess.run(
            [environ.get(XRANDR_ENV) or "xrandr", "--current"],
            capture_output=True, text=True, timeout=5, env=dict(environ), check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_xrandr(done.stdout) if done.returncode == 0 else None


@dataclass(frozen=True)
class Output:
    name: str
    x: int
    y: int
    width: int
    height: int


def _ancestors(pid: int, parent_of: Callable[[int], int | None], depth: int = 64) -> list[int]:
    out: list[int] = []
    cur: int | None = pid
    while cur and cur > 1 and len(out) < depth:
        out.append(cur)
        cur = parent_of(cur)
    return out


def _windows(node: dict, output: str | None = None):
    """(pid, output name) for every window in a sway tree."""
    if node.get("type") == "output":
        output = node.get("name")
    if node.get("pid") and output and output != "__i3":
        yield node["pid"], output
    for child in (*node.get("nodes", ()), *node.get("floating_nodes", ())):
        yield from _windows(child, output)


def pick_host_output(
    tree: dict, outputs: list[dict], pid: int, parent_of: Callable[[int], int | None] = parent_pid,
) -> Output | None:
    """The output this session belongs on: the one showing the nearest ancestor
    with a window (the picker, or the terminal that ran us), else the focused one,
    else the first active one.

    Not just the first, nor the focused: a desktop with three monitors gave a
    3440x1440 picker a frame sized for the 2560x1440 one beside it.
    """
    usable = {o["name"]: o for o in outputs if o.get("active") and o.get("rect", {}).get("width", 0) > 0}
    if not usable:
        return None
    where = {}
    for wpid, name in _windows(tree):
        where.setdefault(wpid, name)
    chosen = next((where[a] for a in _ancestors(pid, parent_of) if where.get(a) in usable), None)
    if chosen is None:
        chosen = next((n for n, o in usable.items() if o.get("focused")), next(iter(usable)))
    r = usable[chosen]["rect"]
    return Output(chosen, r["x"], r["y"], r["width"], r["height"])


def host_sway_socket(environ: Mapping[str, str]) -> str | None:
    """The host's sway socket: SWAYSOCK, else the one sway made in the runtime dir.

    A game started from Steam can lack SWAYSOCK while sway is right there.
    """
    sock = environ.get("SWAYSOCK") or environ.get("I3SOCK")
    if sock:
        return sock
    runtime = environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return None
    for path in sorted(glob.glob(os.path.join(runtime, f"sway-ipc.{os.getuid()}.*.sock"))):
        pid = path.rsplit(".", 2)[-2]
        if pid.isdigit() and os.path.exists(f"/proc/{pid}"):
            return path
    return None


def host_output(environ: Mapping[str, str] | None = None, pid: int | None = None) -> Output | None:
    """The sway host's output for this session, or None when the host is not sway."""
    env = os.environ if environ is None else environ
    sock = host_sway_socket(env)
    if not sock:
        return None
    try:
        import i3ipc

        conn = i3ipc.Connection(socket_path=sock)
        tree = json.loads(conn.message(i3ipc.MessageType.GET_TREE, ""))
        outputs = json.loads(conn.message(i3ipc.MessageType.GET_OUTPUTS, ""))
    except Exception:  # not a sway or i3 host after all, or one that refuses
        return None
    return pick_host_output(tree, outputs, os.getpid() if pid is None else pid)


def host_screen_size(environ: Mapping[str, str] | None = None) -> tuple[int, int] | None:
    """The size of the screen this session will be shown on, or None when
    nobody can say."""
    env = os.environ if environ is None else environ
    # Sway first: Xwayland's xrandr lists every monitor and cannot say which one we are on.
    output = host_output(env)
    return (output.width, output.height) if output else _xrandr(env)
