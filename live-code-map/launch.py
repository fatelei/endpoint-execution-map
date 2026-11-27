#!/usr/bin/env python3
"""Open a persistent Live Code Map viewer for a local project."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import time
from urllib.request import ProxyHandler, build_opener
import webbrowser

from hooks.capture import PROVIDERS, auto_open_enabled, find_uv, private_file, project_state_dir as state_dir, set_auto_open


def project_root(path):
    if path is not None:
        root = path.resolve(strict=True)
    else:
        try:
            git = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        except FileNotFoundError:
            git = None
        root = Path(git.stdout.strip()).resolve(strict=True) if git and git.returncode == 0 else Path.cwd().resolve()
    if not root.is_dir():
        raise ValueError("Project must be a directory")
    return root


def running_address(ready):
    try:
        record = json.loads(ready.read_text(encoding="utf-8"))
        address = record["url"]
        if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/",address):
            return None
        with build_opener(ProxyHandler({})).open(address+"api/health",timeout=.6) as response:
            if json.load(response)["instance"] == record["instance"]:
                return address
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def ensure_viewer(root, folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"Expected a private directory at {folder}")
    ready = folder / "ready.json"
    events = folder / "events.jsonl"
    with os.fdopen(private_file(folder/"launch.lock"),"r+") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        address = running_address(ready)
        if address:
            return address
        ready.unlink(missing_ok=True)
        os.close(private_file(events))
        uv = find_uv()
        if not uv:
            raise ValueError("Install uv and make it available on PATH")
        command = [uv,"run","--no-project","--python",">=3.10",
                   str(Path(__file__).with_name("live.py")),str(root),
                   "--events",str(events),"--history",str(folder/"history.json"),
                   "--ready-file",str(ready),"--desktop-hooks","--port","0"]
        log_path = folder / "viewer.log"
        with os.fdopen(private_file(log_path),"w") as log:
            log.truncate()
            proc = subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,
                                    start_new_session=True)
        deadline=time.monotonic()+45
        while proc.poll() is None and time.monotonic()<deadline:
            address = running_address(ready)
            if address:
                return address
            time.sleep(.15)
        if proc.poll() is None:
            os.killpg(proc.pid,signal.SIGTERM)
        raise RuntimeError(f"Viewer did not start. See {log_path}")


def open_browser(address):
    if sys.platform == "darwin":
        return subprocess.run(["/usr/bin/open",address],check=False).returncode == 0
    return webbrowser.open(address)


def claim_auto_open(folder):
    with os.fdopen(private_file(folder / "auto-open.lock"), "r+") as record:
        fcntl.flock(record, fcntl.LOCK_EX)
        previous = record.read().strip()
        now = time.time()
        try:
            if 0 <= now-float(previous) < 20:
                return False
        except ValueError:
            pass
        record.seek(0)
        record.truncate()
        record.write(str(now))
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path,nargs="?",help="project directory (defaults to the git root or current directory)")
    parser.add_argument("--no-open",action="store_true",help="print the address without opening a browser")
    parser.add_argument("--auto-open", choices=("on", "off", "status"), help="set or inspect automatic opening for this project")
    parser.add_argument("--client", choices=sorted(PROVIDERS), default="codex", help="client whose auto-open setting to use")
    parser.add_argument("--from-hook", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform not in {"darwin","linux"}:
        parser.exit(2,"The one-command launcher currently supports macOS and Linux.\n")
    try:
        root = project_root(args.project)
        folder = state_dir(root)
        if args.auto_open:
            if args.auto_open != "status":
                set_auto_open(root,args.auto_open == "on",args.client)
            print(f"Auto-open ({args.client}): {'on' if auto_open_enabled(root,args.client) else 'off'}")
            return
        if args.from_hook and (not auto_open_enabled(root,args.client) or not claim_auto_open(folder)):
            return
        address = ensure_viewer(root,folder) + "?view=modules"
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(2,f"Cannot open Live Code Map: {error}\n")
    print(address,flush=True)
    if args.from_hook and not auto_open_enabled(root,args.client):
        return
    if not args.no_open:
        opened = open_browser(address)
        if args.from_hook and opened:
            print("Opened in the default browser.", flush=True)
        elif not opened:
            print("Open the address above in your browser.",file=sys.stderr)


if __name__=="__main__":
    main()
