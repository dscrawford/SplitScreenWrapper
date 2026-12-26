"""A nested sway outlives a session-wide signal (a gamescope whose sway left first aborts), and the session still ends it."""

import os
import shutil
import subprocess
import textwrap

import pytest

from splitscreen.session import stop_sway, sway_preload


def test_the_preload_is_only_there_when_asked_and_keeps_another():
    assert sway_preload({}) == {}
    assert sway_preload({"SPLITSCREEN_SWAY_PRELOAD": "/h.so"}) == {"LD_PRELOAD": "/h.so"}
    assert sway_preload({"SPLITSCREEN_SWAY_PRELOAD": "/h.so", "LD_PRELOAD": "/o.so"}) == {"LD_PRELOAD": "/h.so /o.so"}


def test_a_sway_without_ipc_is_still_stopped():
    proc = subprocess.Popen(["sh", "-c", "trap '' TERM INT; while :; do sleep 0.1; done"])
    stop_sway(proc, None, grace=0.2)
    assert proc.poll() is not None


HOLDER = textwrap.dedent(
    r"""
    #include <signal.h>
    #include <stdio.h>
    #include <unistd.h>
    #include <wayland-server-core.h>
    static int ended(int sig, void *data) { (void)sig; *(int *)data = 1; return 0; }
    static int ticked(void *data) { (void)data; return 0; }
    int main(void)
    {
        struct wl_event_loop *loop = wl_event_loop_create();
        int term = 0, usr = 0;
        wl_event_loop_add_signal(loop, SIGTERM, ended, &term);
        wl_event_loop_add_signal(loop, SIGUSR1, ended, &usr);
        struct wl_event_source *t = wl_event_loop_add_timer(loop, ticked, NULL);
        kill(getpid(), SIGTERM);
        kill(getpid(), SIGUSR1);
        wl_event_source_timer_update(t, 200);
        for (int i = 0; i < 3; i++) wl_event_loop_dispatch(loop, 100);
        printf("%d %d\n", term, usr);
        return 0;
    }
    """
)


@pytest.mark.skipif(not (shutil.which("cc") and os.environ.get("SPLITSCREEN_SWAY_PRELOAD")), reason="needs cc and the built sway_hold")
def test_the_hold_takes_term_from_wayland_and_leaves_other_signals(tmp_path):
    src = tmp_path / "holder.c"
    src.write_text(HOLDER)
    flags = subprocess.run(["pkg-config", "--cflags", "--libs", "wayland-server"], capture_output=True, text=True, check=True).stdout.split()
    subprocess.run(["cc", "-o", str(tmp_path / "holder"), str(src), *flags], check=True)
    env = {**os.environ, **sway_preload(os.environ)}
    out = subprocess.run([str(tmp_path / "holder")], env=env, capture_output=True, text=True, timeout=10)
    assert out.returncode == 0, out
    assert out.stdout.split() == ["0", "1"]
