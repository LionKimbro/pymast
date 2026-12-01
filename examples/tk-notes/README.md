# PyMaST Notes

PyMaST Notes is a separately installable UTF-8 text editor built on
the public PyMaST API. The root window and text widget live on the main
thread. A DISK worker opens and saves the file using mobile stacks to
return results to Tk.

From the PyMaST repository root, install both local projects into the
same Python environment.

```console
python -m pip install -e . -e ./examples/tk-notes
pymast-notes path/to/notes.txt
```

Python 3.10 or later with Tkinter is required. The default file is
`notes.txt` in the working directory. A missing file opens as a blank
note and is created when saved. Save with the button or Ctrl+S.
Closing the window saves any unsaved changes before exiting. If that
write fails, the editor keeps the note open and displays the error
so you can fix the problem and retry.
