"""Keep test-owned Tcl interpreter finalization on the main thread.

GUI tests create and destroy many independent Tk roots in one pytest process.
Destroyed Tk widgets can still be involved in Python reference cycles. A later
network test uses asyncio's worker threads, where automatic cyclic GC can
otherwise finalize an old Tcl interpreter on the wrong thread (fatal on Win32).
This policy is limited to the test runner; production GC is not changed.
"""
import gc
import threading

import pytest


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item, nextitem):
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("FlipZero GUI tests must run on the main thread")
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        # Collect previous test objects before an executor can be started.
        gc.collect()
        return (yield)
    finally:
        # The complete test protocol (including fixture teardown) has finished.
        # Explicit collection is safe here, on the thread that owns Tk.
        try:
            gc.collect()
        finally:
            if was_enabled:
                gc.enable()
