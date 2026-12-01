"""Edit one note. TKINTER owns the view and DISK owns filesystem operations."""

from pathlib import Path
from tempfile import NamedTemporaryFile
import tkinter as tk
from tkinter import ttk

from pymast import configure_system, run_tk, set_desired_state, set_machine_busy, submit_stack
from pymast.mobile_stack import create_frame, create_stack, pop_frame, push_frame


# Main-thread editor facts and widgets. DISK receives only mobile data.
g = {
    "root": None,
    "path": None,
    "loaded": False,
    "dirty": False,
    "closing": False,
    "operation": None,
    "initial_load": None,
}
widgets = {}


def run_editor(path: Path) -> None:
    """Open the editor. A nonexistent path starts as an empty note."""
    root = tk.Tk()
    g.update(
        root=root, path=path.expanduser(), loaded=False, dirty=False,
        closing=False, operation=None, initial_load=None,
    )
    root.withdraw()
    try:
        configure_system({
            "DISK": {"dispatch": _handle_when_disk_receives_note_io},
            "TKINTER": {
                "providers": ["DISK"],
                "setup": _handle_when_tk_establishes_editor,
                "dispatch": _handle_when_tk_receives_editor_work,
                "teardown": _handle_when_tk_releases_editor_widgets,
            },
        })
        run_tk(root)
    finally:
        widgets.clear()
        g["root"] = None
        root.destroy()


def _handle_when_tk_establishes_editor():
    root = g["root"]
    root.title(f"{g['path'].name} - PyMaST Notes")
    root.minsize(360, 240)
    root.columnconfigure(0, weight=1)
    root.rowconfigure(0, weight=1)

    editor = ttk.Frame(root, padding=10)
    editor.grid(sticky="nsew")
    editor.columnconfigure(0, weight=1)
    editor.rowconfigure(0, weight=1)

    text = tk.Text(editor, name="note", width=72, height=22, wrap="word", undo=True, font="TkFixedFont")
    text.grid(row=0, column=0, sticky="nsew")
    scrollbar = ttk.Scrollbar(editor, command=text.yview)
    scrollbar.grid(row=0, column=1, sticky="ns")
    text.configure(yscrollcommand=scrollbar.set)

    footer = ttk.Frame(editor)
    footer.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
    footer.columnconfigure(0, weight=1)
    status = ttk.Label(footer, text="Opening note…")
    status.grid(row=0, column=0, sticky="w")
    save = ttk.Button(footer, name="save", text="Save", command=_handle_when_user_requests_save)
    save.grid(row=0, column=1)
    widgets.update(editor=editor, text=text, save=save, status=status)

    text.bind("<<Modified>>", _handle_when_note_is_modified)
    root.bind("<Control-s>", _handle_when_save_shortcut_is_pressed)
    root.protocol("WM_DELETE_WINDOW", _handle_when_user_closes_window)

    _refresh_editor_controls()
    root.deiconify()
    g["initial_load"] = root.after_idle(_handle_when_editor_can_request_initial_load)


def _handle_when_tk_releases_editor_widgets():
    root = g["root"]
    if g["initial_load"] is not None:
        root.after_cancel(g["initial_load"])
    root.withdraw()
    root.unbind("<Control-s>")
    root.protocol("WM_DELETE_WINDOW", "")
    widgets["editor"].destroy()
    widgets.clear()
    g.update(loaded=False, dirty=False, closing=False, operation=None, initial_load=None)


def _handle_when_editor_can_request_initial_load():
    g["initial_load"] = None
    if not g["closing"]:
        _queue_editor_operation("LOAD")


def _handle_when_note_is_modified(event):
    _record_pending_text_change()


def _record_pending_text_change():
    text = widgets["text"]
    if text.edit_modified():
        text.edit_modified(False)
        if g["loaded"]:
            g["dirty"] = True
            widgets["status"].configure(text="Unsaved changes")
            _refresh_editor_controls()


def _refresh_editor_controls():
    editable = g["loaded"] and g["operation"] is None and not g["closing"]
    widgets["text"].configure(state="normal" if editable else "disabled")
    widgets["save"].configure(state="normal" if editable and g["dirty"] else "disabled")


def _handle_when_save_shortcut_is_pressed(event):
    _handle_when_user_requests_save()
    return "break"


def _handle_when_user_requests_save():
    _record_pending_text_change()
    if g["dirty"] and g["operation"] is None and not g["closing"]:
        _queue_editor_operation("SAVE")


def _handle_when_user_closes_window():
    if g["closing"]:
        return
    _record_pending_text_change()
    if g["dirty"] and g["operation"] is None and not _queue_editor_operation("SAVE"):
        return
    g["closing"] = set_desired_state(False)
    _refresh_editor_controls()


def _queue_editor_operation(operation):
    stack = create_stack()
    push_frame(stack, create_frame("TKINTER", operation))
    if not submit_stack(stack):
        widgets["status"].configure(text="The editor could not start this operation.")
        return False
    g["operation"] = operation
    widgets["status"].configure(text="Saving…" if operation == "SAVE" else "Opening note…")
    _refresh_editor_controls()
    return True


def _handle_when_tk_receives_editor_work(stack):
    operation = pop_frame(stack)["OPERATION"]
    if operation in ("LOAD", "SAVE"):
        set_machine_busy(True)
        push_frame(stack, create_frame("TKINTER", f"{operation}-RESULT"))
        request = create_frame("DISK", operation)
        request["PAYLOAD"] = g["path"]
        push_frame(stack, request)
        if operation == "SAVE":
            stack["REGISTERS"]["text"] = widgets["text"].get("1.0", "end-1c")
        return

    if operation not in ("LOAD-RESULT", "SAVE-RESULT"):
        raise ValueError(f"Unknown editor operation: {operation!r}")
    registers = stack["REGISTERS"]
    if "error" in registers:
        if operation == "SAVE-RESULT" and g["closing"]:
            set_desired_state(True)
            g["closing"] = False
        action = "save" if operation == "SAVE-RESULT" else "open"
        widgets["status"].configure(text=f"Could not {action} note: {registers['error']}")
    elif operation == "LOAD-RESULT":
        text = widgets["text"]
        text.configure(state="normal")
        text.insert("1.0", registers["text"])
        text.edit_reset()
        text.edit_modified(False)
        g["loaded"] = True
        widgets["status"].configure(text="Ready")
        text.focus_set()
    else:
        g["dirty"] = False
        widgets["status"].configure(text="Saved")

    g["operation"] = None
    set_machine_busy(False)
    _refresh_editor_controls()


def _handle_when_disk_receives_note_io(stack):
    frame = pop_frame(stack)
    path = frame["PAYLOAD"]
    operation = frame["OPERATION"]
    if operation not in ("LOAD", "SAVE"):
        raise ValueError(f"Unknown disk operation: {operation!r}")
    registers = stack["REGISTERS"]
    try:
        if operation == "SAVE":
            _write_note_to_disk(path, registers.pop("text"))
        else:
            try:
                registers["text"] = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                registers["text"] = ""
    except (OSError, UnicodeError) as error:
        registers["error"] = str(error)


def _write_note_to_disk(path, text):
    staged = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=path.parent,
            prefix=".pymast-", delete=False,
        ) as stream:
            staged = Path(stream.name)
            stream.write(text)
        staged.replace(path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
