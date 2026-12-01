"""Run the TKINTER machine on the thread that owns the Tk event loop."""

from threading import Event, Thread, current_thread, main_thread

from . import lifecycle


_IDLE_WAKE_MS = 15
_BATCH_SIZE = 16


def run_tk(root) -> None:
    """Run the configured system on main, with an application-owned Tk root."""
    if current_thread() is not main_thread():
        raise RuntimeError("run_tk must run on the main thread.")
    from tkinter import TclError

    wake = Event()
    core = Thread(target=lifecycle._run_core, name="PyMaST-CORE")
    adapter = {"timer": None}

    def handle_when_tk_checks_for_core_wakeup():
        adapter["timer"] = None
        if lifecycle._is_tk_run_closing():
            root.quit()
            return

        more = False
        if wake.is_set():
            wake.clear()
            try:
                more = lifecycle._run_tk_batch(_BATCH_SIZE)
            except BaseException as error:
                lifecycle._record_failure(error)
        if more:
            wake.set()
        delay = 1 if wake.is_set() else _IDLE_WAKE_MS
        adapter["timer"] = root.after(delay, handle_when_tk_checks_for_core_wakeup)

    def handle_when_tk_event_loop_is_ready():
        adapter["timer"] = None
        try:
            core.start()
        except BaseException as error:
            lifecycle._record_failure(error)
            root.quit()
            return
        handle_when_tk_checks_for_core_wakeup()

    lifecycle._begin_run(wake)
    try:
        adapter["timer"] = root.after(0, handle_when_tk_event_loop_is_ready)
        root.mainloop()
    except BaseException as error:
        lifecycle._record_failure(error)
    finally:
        if not lifecycle._is_tk_run_closing():
            lifecycle._record_failure(RuntimeError("Tk mainloop left before PyMaST closed."))
        if core.ident is not None:
            core.join()
        if adapter["timer"] is not None:
            try:
                root.after_cancel(adapter["timer"])
            except TclError:
                # The host may have destroyed its root during a fatal exit.
                pass
        # Release the recursive callback and its root reference on main.
        del handle_when_tk_checks_for_core_wakeup
        failure = lifecycle._finish_tk_run()

    if failure is not None:
        raise RuntimeError("PyMaST stopped after a lifecycle failure.") from failure
