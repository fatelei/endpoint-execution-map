"""Bounded turn history keyed by client and hashed session ID."""
from datetime import datetime, timezone
import json
import secrets

from history import MAX_CHANGES

MAX_TURNS = 12
MAX_REPORT_BYTES = 200_000


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def event_timestamp(value):
    if isinstance(value, str) and len(value) <= 32:
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo is not None:
                return stamp.astimezone(timezone.utc).isoformat(timespec="seconds")
        except (ValueError, OverflowError):
            pass
    return utc_now()


class TurnLog:
    def __init__(self):
        self.active = {}
        self.completed = {}

    def start(self, owner, timestamp, prompt, native):
        turn = {
            "id": secrets.token_hex(8), "provider": owner[0], "session": owner[1],
            "startedAt": timestamp, "endedAt": "", "status": "running", "prompt": prompt,
            "events": [], "notes": [], "pairs": {}, "prior": {}, "native": native, "capture": False,
        }
        self.active[owner] = turn
        return turn

    def event(self, turn, event):
        event["turn"] = turn["id"]
        events = turn["events"]
        events.append(event)
        if len(events) > 64:
            del events[1]
            turn["truncated"] = True

    def update(self, turn, path, pair):
        pairs = turn["pairs"]
        if path not in pairs and len(pairs) >= MAX_CHANGES:
            turn["truncated"] = True
            return
        pairs[path] = pair

    @staticmethod
    def metadata(turn):
        return {key: turn[key] for key in ("id", "provider", "session", "startedAt", "endedAt", "status", "prompt")}

    def finish(self, owner, timestamp, status, report):
        turn = self.active.pop(owner)
        self.completed[turn["id"]] = {
            **report, "endedAt": timestamp, "status": status,
        }
        if len(self.completed) > MAX_TURNS:
            del self.completed[next(iter(self.completed))]

    def summaries(self):
        turns = [*self.completed.values(), *self.active.values()]
        return [self.metadata(turn) for turn in sorted(reversed(turns),
                                                       key=lambda turn: turn["startedAt"], reverse=True)]

    def persisted(self):
        # A restart interrupts active attribution. Its events remain in the JSONL activity log.
        reports = list(self.completed.values())[-MAX_TURNS:]
        budget = MAX_TURNS * MAX_REPORT_BYTES
        kept = []
        for report in reversed(reports):
            size = len(json.dumps(report, ensure_ascii=False).encode())
            if size > budget:
                break
            kept.append(report)
            budget -= size
        return kept[::-1]

    def restore(self, reports):
        if not isinstance(reports, list):
            return
        for row in reports[-MAX_TURNS:]:
            if (isinstance(row, dict)
                    and all(isinstance(row.get(key), str) for key in
                            ("id", "provider", "session", "startedAt", "endedAt", "status", "prompt"))
                    and all(isinstance(row.get(key), list) for key in ("events", "notes", "symbols", "callers", "locations"))
                    and isinstance(row.get("diffs"), dict)
                    and all(isinstance(location, list) and len(location) == 4
                            and isinstance(location[0], str) and type(location[1]) is int
                            and type(location[2]) is int and location[3] in ("direct", "upstream")
                            for location in row["locations"])):
                self.completed[row["id"]] = row
