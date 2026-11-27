#!/usr/bin/env python3
"""Publish an explicit, short design note to the connected local viewer."""
import argparse
from pathlib import Path
import time

from hooks.capture import append_event, find_connection


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--decision", required=True)
parser.add_argument("--reason", required=True)
parser.add_argument("--flow", required=True)
args = parser.parse_args()
try:
    cwd = Path.cwd().resolve()
    connection = find_connection(cwd)
    if connection is None or not cwd.is_relative_to(connection[0]):
        raise ValueError("Run from within the connected project.")
    _, log = connection
    note = {key: " ".join(value.split()) for key, value in vars(args).items()}
    if any(not value or len(value) > 400 for value in note.values()):
        raise ValueError("Each part of the design note must be between 1 and 400 characters.")
    append_event(log, {"type": "live-code-map.design", "at": time.strftime("%H:%M:%S"), **note})
except (KeyError, OSError, ValueError) as error:
    parser.exit(2, f"Cannot record note: {error}\n")
