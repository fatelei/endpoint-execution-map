#!/usr/bin/env python3
"""Publish an explicit, short design note to the connected local viewer."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import re
import time

from hooks.capture import PROVIDERS, append_event, find_connection


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--decision", required=True)
parser.add_argument("--reason", required=True)
parser.add_argument("--flow", required=True)
parser.add_argument("--client", choices=sorted(PROVIDERS))
parser.add_argument("--session", help="session hash shown in Live Code Map")
args = parser.parse_args()
try:
    cwd = Path.cwd().resolve()
    connection = find_connection(cwd)
    if connection is None or not cwd.is_relative_to(connection[0]):
        raise ValueError("Run from within the connected project.")
    _, log = connection
    if bool(args.client) != bool(args.session) or (args.session and not re.fullmatch("[0-9a-f]{8}", args.session)):
        raise ValueError("Supply both --client and an eight-character --session hash.")
    note = {key: " ".join(getattr(args, key).split()) for key in ("decision", "reason", "flow")}
    if any(not value or len(value) > 400 for value in note.values()):
        raise ValueError("Each part of the design note must be between 1 and 400 characters.")
    append_event(log, {"type": "live-code-map.design", "at": time.strftime("%H:%M:%S"),
                       "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "provider": args.client, "session": args.session, **note})
except (KeyError, OSError, ValueError) as error:
    parser.exit(2, f"Cannot record note: {error}\n")
