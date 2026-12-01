"""Drive one editor session with a real Tk root."""

from argparse import ArgumentParser
from pathlib import Path
import sys
from threading import Event, current_thread, enumerate as live_threads, main_thread
from unittest.mock import patch

import tkinter as tk

from pymast import get_lifecycle, take_lost_stack
from pymast.mobile_stack import top_frame


from pymast_notes import editor
from pymast_notes.__main__ import main as start_editor


def run_editor_with_ui_driver(path, step):
    try:
        root = tk.Tk()
    except tk.TclError as error:
        if any(reason in str(error).lower() for reason in (
            "no display name", "couldn't connect to display", "could not connect to display",
        )):
            print(f"Tk display unavailable: {error}", file=sys.stderr)
            raise SystemExit(77) from None
        raise

    failures = []
    driver = {"done": False, "watchdog": None}

    def handle_when_editor_script_times_out():
        failures.append(AssertionError("Editor script did not finish"))
        root.quit()

    def handle_when_tk_reports_callback_failure(kind, error, traceback):
        failures.append(error.with_traceback(traceback))
        root.quit()

    def handle_when_driver_can_check_editor():
        if step(root):
            driver["done"] = True
            root.after_cancel(driver["watchdog"])
        else:
            root.after(5, handle_when_driver_can_check_editor)

    root.report_callback_exception = handle_when_tk_reports_callback_failure
    driver["watchdog"] = root.after(8000, handle_when_editor_script_times_out)
    root.after(0, handle_when_driver_can_check_editor)
    try:
        with (
            patch.object(editor.tk, "Tk", new=lambda: root),
            patch.object(sys, "argv", ["pymast-notes", str(path)]),
        ):
            start_editor()
    except RuntimeError:
        if failures:
            raise failures[0]
        raise
    finally:
        del root.report_callback_exception
        del handle_when_driver_can_check_editor

    assert not failures
    assert driver["done"], "Editor closed before the integration check finished"
    snapshot = get_lifecycle()
    assert snapshot["phase"] == "closed"
    assert all(machine["state"] == "DOWN" for machine in snapshot["machines"].values())
    assert not any(thread.name.startswith("PyMaST-") for thread in live_threads())
    assert take_lost_stack() is None


def request_window_close(root):
    root.tk.call(root.protocol("WM_DELETE_WINDOW"))


def check_close_save(tmp_path):
    path = tmp_path / "note.txt"
    path.write_text("Existing note", encoding="utf-8")
    write_started = Event()
    release_write = Event()
    ui = {"edited": False}
    write_note = editor._write_note_to_disk
    setup_editor = editor._handle_when_tk_establishes_editor
    dispatch_editor = editor._handle_when_tk_receives_editor_work
    release_widgets = editor._handle_when_tk_releases_editor_widgets
    tk_stages = []

    def handle_when_tk_sets_up_the_window():
        assert current_thread() is main_thread()
        machines = get_lifecycle()["machines"]
        assert machines["DISK"]["state"] == "UP"
        assert machines["TKINTER"]["state"] == "RISING"
        tk_stages.append("setup")
        setup_editor()

    def handle_when_tk_dispatches_editor_work(stack):
        assert current_thread() is main_thread()
        tk_stages.append(top_frame(stack)["OPERATION"])
        dispatch_editor(stack)

    def handle_when_tk_tears_down_the_window():
        assert current_thread() is main_thread()
        tk_stages.append("teardown")
        release_widgets()

    def handle_when_disk_starts_the_real_write(target, text):
        assert current_thread().name == "PyMaST-DISK"
        assert current_thread() is not main_thread()
        assert any(thread.name == "PyMaST-CORE" for thread in live_threads())
        write_started.set()
        assert release_write.wait(timeout=5)
        write_note(target, text)

    def handle_when_tk_can_drive_save_and_close(root):
        assert current_thread() is main_thread()
        if not editor.g["loaded"]:
            return False
        if not ui["edited"]:
            text = editor.widgets["text"]
            assert text.get("1.0", "end-1c") == "Existing note"
            text.insert("end-1c", "\nSaved during close: café")
            ui["edited"] = True
            request_window_close(root)
        if not write_started.is_set():
            return False
        snapshot = get_lifecycle()
        assert not snapshot["system_should_be_up"]
        assert snapshot["machines"]["TKINTER"]["state"] == "UP"
        assert snapshot["machines"]["TKINTER"]["busy"]
        assert snapshot["machines"]["DISK"]["state"] == "UP"
        assert path.read_text(encoding="utf-8") == "Existing note"
        release_write.set()
        return True

    with (
        patch.object(editor, "_write_note_to_disk", handle_when_disk_starts_the_real_write),
        patch.object(editor, "_handle_when_tk_establishes_editor", handle_when_tk_sets_up_the_window),
        patch.object(editor, "_handle_when_tk_receives_editor_work", handle_when_tk_dispatches_editor_work),
        patch.object(editor, "_handle_when_tk_releases_editor_widgets", handle_when_tk_tears_down_the_window),
    ):
        try:
            run_editor_with_ui_driver(path, handle_when_tk_can_drive_save_and_close)
        finally:
            release_write.set()
    assert path.read_text(encoding="utf-8") == "Existing note\nSaved during close: café"
    assert tk_stages == ["setup", "LOAD", "LOAD-RESULT", "SAVE", "SAVE-RESULT", "teardown"]


def check_failed_close_save(tmp_path):
    folder = tmp_path / "notes"
    folder.mkdir()
    path = folder / "new.txt"
    ui = {"stage": "edit"}
    note = "Keep this text after a failed write"

    def handle_when_tk_can_drive_failed_save_and_retry(root):
        if not editor.g["loaded"]:
            return False
        if ui["stage"] == "edit":
            folder.rmdir()
            editor.widgets["text"].insert("1.0", note)
            request_window_close(root)
            ui["stage"] = "inspect-error"
            return False
        if ui["stage"] == "inspect-error":
            status = editor.widgets["status"].cget("text")
            if not status.startswith("Could not save note:"):
                return False
            assert editor.widgets["text"].get("1.0", "end-1c") == note
            assert editor.widgets["text"].cget("state") == "normal"
            assert get_lifecycle()["system_should_be_up"]
            assert not path.exists()
            folder.mkdir()
            editor.widgets["save"].invoke()
            ui["stage"] = "inspect-save"
            return False
        if editor.widgets["status"].cget("text") != "Saved":
            return False
        assert path.read_text(encoding="utf-8") == note
        request_window_close(root)
        return True

    run_editor_with_ui_driver(path, handle_when_tk_can_drive_failed_save_and_retry)
    assert path.read_text(encoding="utf-8") == note

def main():
    scenarios = {"close-save": check_close_save, "failed-save": check_failed_close_save}
    parser = ArgumentParser()
    parser.add_argument("scenario", choices=scenarios)
    parser.add_argument("directory", type=Path)
    options = parser.parse_args()
    scenarios[options.scenario](options.directory)


if __name__ == "__main__":
    main()
