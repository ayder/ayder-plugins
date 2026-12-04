"""Cleanup of a failed launch: signal only the recorded child, through the
original handle; keep ownership on an uncertain reap and block replacement.
Runs in an executor worker under cleanup_mutex (single owner)."""
import shutil
import subprocess
import time

import zendriver_tools_leftovers as zleft
import zendriver_tools_state as state


def cleanup_launch(ctx, end):
    with state.cleanup_mutex:
        h = ctx.handle
        if h is None and ctx.browser is not None:
            h = getattr(ctx.browser, "_process", None)
        # Chrome's singleton folder (D55): recorded at the launch, or read
        # now if it failed before that, while Chrome still runs.
        lo = ctx.leftovers
        try:
            if lo is None and h is not None:
                lo = zleft.Leftovers(ctx.profile_dir)
            if lo is not None and h is not None and h.poll() is None:
                lo.read()
        except Exception:
            pass
        try:
            if h is not None and h.poll() is None:
                h.terminate()
                try:
                    h.wait(timeout=max(0.0, min(5.0, end - time.monotonic())))
                except subprocess.TimeoutExpired:
                    h.kill()
                    try:
                        h.wait(timeout=max(0.0, min(2.0, end - time.monotonic())))
                    except subprocess.TimeoutExpired:
                        pass
        except Exception:
            pass
        reaped = h is None or h.poll() is not None
        if reaped:
            if lo is not None:
                lo.remove()
            if ctx.throwaway and ctx.profile_dir is not None:
                shutil.rmtree(ctx.profile_dir, ignore_errors=True)
            # open_work may have recorded this launch in state before it
            # failed (a first navigation that timed out): forget it, so the
            # next browser_open starts a fresh browser (spec §5.1, X1).
            if state.browser is None or state.browser is ctx.browser:
                state.clear_browser()
        else:
            # Uncertain reap: keep the handle and the directory, and block
            # every new launch until the process is restarted (MVP; the
            # automatic recovery path is backlog 3).
            state.pending_reap = True
            state.handle = h
