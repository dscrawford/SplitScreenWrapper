"""One sink per player, merged into one stream on the real output.

The session gives every audio stream a null sink of its own on the desktop's
PulseAudio/PipeWire server, then runs this module as a helper: it records
each sink's monitor, merges the blocks (`merge.Merger`) and plays the result.

    python3 -m splitscreen.audio <sink> [<sink> ...]

Anything missing -- no server, no pactl -- means no merge and no sinks: every
stream then plays on the default output exactly as it would without us.
"""
from __future__ import annotations

import argparse
import array
import fcntl
import os
import re
import shutil
import signal
import subprocess
import sys
import termios
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np

from .merge import BLOCK, CHANNELS, RATE, Merger

SAMPLE = f"--format=s16le --rate={RATE} --channels={CHANNELS}".split()
BLOCK_BYTES = BLOCK * CHANNELS * 2
# A stream more than this far behind has drifted from the output's clock;
# it is cut back to one block rather than played ever later.
BACKLOG_BYTES = 4 * BLOCK_BYTES

PLACEHOLDER = re.compile(r"\{sink:([A-Za-z0-9_.-]+)\}")
OURS = re.compile(r"^(\d+)\s+module-null-sink\s.*\bsink_name=splitscreen_(\d+)_")


def sink_name(stream: str, pid: int | None = None) -> str:
    """Keyed by the session's pid, so two sessions never share a sink."""
    return f"splitscreen_{pid or os.getpid()}_{stream}"


def stale_modules(listing: str, alive=lambda pid: os.path.exists(f"/proc/{pid}")) -> list[str]:
    """Our null sinks whose session is gone: one killed outright never closed
    them, and they would sit in the desktop's output list for good."""
    found = (OURS.match(line) for line in listing.splitlines())
    return [m.group(1) for m in found if m and not alive(int(m.group(2)))]


def substitute(text: str, sinks: Mapping[str, str]) -> str:
    """Replace `{sink:<stream>}` with that stream's sink; empty when there is
    none, which to Dolphin and most programs means the default output."""
    return PLACEHOLDER.sub(lambda m: sinks.get(m.group(1), ""), text)


def instance_env(default_sink: str | None) -> dict[str, str]:
    """What sends a whole instance's audio to its sink.

    PULSE_SINK is read by PulseAudio clients and pipewire-pulse alike, but not
    by a native PipeWire client; SDL picks PipeWire when it can, so SDL is
    asked for its PulseAudio driver.
    """
    if not default_sink:
        return {}
    return {"PULSE_SINK": default_sink, "SDL_AUDIODRIVER": "pulseaudio", "SDL_AUDIO_DRIVER": "pulseaudio"}


@dataclass
class Sinks:
    """Null sinks this session made; `close` takes them away again."""
    names: dict[str, str] = field(default_factory=dict)  # stream -> sink
    modules: list[str] = field(default_factory=list)
    pactl: str = "pactl"

    @classmethod
    def create(cls, streams: Sequence[str], pactl: str = "pactl") -> Sinks:
        sinks = cls(pactl=pactl)
        if not streams or shutil.which(pactl) is None:
            return sinks
        listing = subprocess.run([pactl, "list", "short", "modules"], capture_output=True, text=True)
        if listing.returncode != 0:
            return sinks
        for module in stale_modules(listing.stdout):
            subprocess.run([pactl, "unload-module", module], capture_output=True)
        for stream in streams:
            name = sink_name(stream)
            done = subprocess.run(
                [pactl, "load-module", "module-null-sink", f"sink_name={name}", f"rate={RATE}",
                 f"channels={CHANNELS}", f"sink_properties=device.description=Split-screen_{stream}"],
                capture_output=True, text=True,
            )
            if done.returncode != 0:
                sinks.close()
                return cls(pactl=pactl)
            sinks.modules.append(done.stdout.strip())
            sinks.names[stream] = name
        return sinks

    def close(self) -> None:
        for module in reversed(self.modules):
            subprocess.run([self.pactl, "unload-module", module], capture_output=True)
        self.modules.clear()
        self.names.clear()


def _read_block(fd: int) -> bytes | None:
    chunks, need = [], BLOCK_BYTES
    while need:
        chunk = os.read(fd, need)
        if not chunk:
            return None
        chunks.append(chunk)
        need -= len(chunk)
    return b"".join(chunks)


def _queued(fd: int) -> int:
    buf = array.array("i", [0])
    try:
        fcntl.ioctl(fd, termios.FIONREAD, buf)
    except OSError:
        return 0
    return buf[0]


def _drop_backlog(fd: int) -> None:
    excess = _queued(fd) - BLOCK_BYTES
    if excess > BACKLOG_BYTES - BLOCK_BYTES:
        excess -= excess % BLOCK_BYTES
        while excess > 0:
            got = os.read(fd, min(excess, 65536))
            if not got:
                return
            excess -= len(got)


def pump(readers: Sequence[int], writer: int, merger: Merger | None = None, drop: bool = True) -> None:
    """Merge a block from every reader into the writer until one of them ends."""
    merger = merger or Merger(len(readers))
    while True:
        blocks = [_read_block(fd) for fd in readers]
        if any(b is None for b in blocks):
            return
        frames = np.stack([np.frombuffer(b, dtype="<i2").reshape(BLOCK, CHANNELS) for b in blocks])
        out = merger.mix(frames).astype("<i2").tobytes()
        view = memoryview(out)
        while view:
            view = view[os.write(writer, view):]
        for fd in readers if drop else ():
            _drop_backlog(fd)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sinks", nargs="+", help="null sinks whose monitors are merged")
    ap.add_argument("--name", default="Split screen", help="what the merged stream is called")
    args = ap.parse_args(argv)

    recorders = [
        subprocess.Popen(["parec", "--raw", *SAMPLE, "--latency-msec=10", f"--device={sink}.monitor",
                          "--client-name=splitscreen", f"--stream-name={sink}"], stdout=subprocess.PIPE)
        for sink in args.sinks
    ]
    player = subprocess.Popen(["pacat", "--playback", "--raw", *SAMPLE, "--latency-msec=20",
                               "--client-name=splitscreen", f"--stream-name={args.name}"], stdin=subprocess.PIPE)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        pump([r.stdout.fileno() for r in recorders], player.stdin.fileno())
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    finally:
        for proc in (*recorders, player):
            proc.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
