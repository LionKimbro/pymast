"""Start the notes editor from the command line."""

from argparse import ArgumentParser
from pathlib import Path

from .editor import run_editor


def main() -> None:
    parser = ArgumentParser(description="Edit a UTF-8 note using PyMaST.")
    parser.add_argument("path", nargs="?", default=Path("notes.txt"), type=Path)
    run_editor(parser.parse_args().path)


if __name__ == "__main__":
    main()
