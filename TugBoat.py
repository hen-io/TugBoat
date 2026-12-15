#!/usr/bin/env python3
from __future__ import annotations

import argparse
import atexit
import base64
import difflib
import fcntl
import fnmatch
import functools
import grp
import hashlib
import json
import os
import platform
import pwd
import queue
import re
import select
import shlex
import shutil
import signal
import stat
import tarfile
import subprocess
import sys
import termios
import textwrap
import threading
import time
import tty
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from contextlib import ExitStack, contextmanager
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

__title__ = "TugBoat"
__version__ = "0.10.1"
__author__ = "Henrik Isefjær Olsen"
__git__ = "https://github.com/hen-io/TugBoat"

CONFIG_DEFAULTS = {
    "stacks_directory": "",
    "require_root": "true",
    "status_file": "./.TugBoat/tugboat.json",
    "ignore_folders": "",
    "backup": "true",
    "backup_path": "./.TugBoat/backups/$STACK-NAME",
    "backup_retention": "15",
    "backup_large_mb": "250",
    "backup_large_retention": "5",
    "backup_exclude": "",
    "backup_volumes": "true",
    "docker_user": "",
    "file_owner": "1000:1000",
    "health_wait": "60",
    "image_check": "true",
    "image_prune": "all",
    "image_check_interval": "60",
    "registry_timeout": "10",
    "icons": "true",
    "icon_index_days": "7",
    "healthcheck_mode": "live",
    "manage_cron": "true",
    "healthcheck_interval": "1",
    "live_mode": "events",
    "live_interval": "10",
    "install_dependencies": "true",
    "command_timeout": "0",
    "parallel_stacks": "4",
    "error_actions": "true",
    "update_check": "true",
    "update_check_seconds": "1800",
    "auto_update": "true",
}
CONFIG_HELP = {
    "stacks_directory": "Extra stack folders, one '- \"path\"' per line (the script folder, ./Stacks, ./stacks and "
                        "./Stack are always searched)",
    "require_root": "Restart with sudo when not run as root (true/false)",
    "status_file": "Path of the status JSON file",
    "ignore_folders": "Stack folders to skip, one '- \"name\"' per line",
    "backup": "Back up a stack before an update, before creating its containers and before a rollback (true/false)",
    "backup_path": "Backup folder ($STACK-NAME = the stack's name)",
    "backup_retention": "Backups to keep per stack (count, 0 = all)",
    "backup_large_mb": "Size from which a backup counts as large (MB, 0 = off)",
    "backup_large_retention": "Backups to keep when the newest one is large (count)",
    "backup_volumes": "Also archive the stack's named Docker volumes (tar.gz) in each backup and restore them on a "
                      "rollback (true/false)",
    "backup_exclude": "Left out of every backup and kept on a rollback, one '- \"pattern\"' per line "
                      "(relative to the stack folder, e.g. \"cache\", \"*.log\"; \"volume:NAME\" = a named volume)",
    "docker_user": "User that runs the docker commands (empty = the user running TugBoat)",
    "file_owner": "Owner of the files TugBoat writes (user:group, names or IDs)",
    "health_wait": "Longest wait for containers to become healthy after a start (seconds)",
    "image_check": "Check the registries for new image versions (true/false)",
    "image_prune": "After an update, delete: old = the stack's previous images, all = every unused image (docker "
                   "image prune -a), off = nothing",
    "image_check_interval": "Time between image and icon checks per stack (minutes)",
    "registry_timeout": "Longest wait for a registry to answer (seconds)",
    "icons": "Find logos for stacks and images (true/false)",
    "icon_index_days": "Time between downloads of the icon index (days)",
    "healthcheck_mode": "live = the tugboat-live service updates the status file on every container change, no cron "
                        "job; cron = a cron job (also used when there is no systemd)",
    "healthcheck_interval": "Time between full health checks (minutes; cron mode: 1-59 or whole hours)",
    "live_mode": "Live mode: events = react to Docker events, interval = ask Docker every live_interval",
    "live_interval": "Time between checks when live_mode is interval (seconds, 2 or more)",
    "manage_cron": "Let TugBoat add, update and remove its cron job (true/false)",
    "install_dependencies": "Install missing Docker, Compose plugin and cron with apt, dnf or pacman (true/false)",
    "command_timeout": "Longest run for a stop, start or update command (seconds, 0 = no limit)",
    "parallel_stacks": "Stacks handled at the same time (count, 1 = one by one)",
    "error_actions": "Run the error actions in each stack's TugBoat.stack (true/false)",
    "update_check": "Look for new TugBoat releases (true/false)",
    "update_check_seconds": "Time between checks for a new TugBoat release (seconds)",
    "auto_update": "Install new TugBoat releases by itself (true/false)",
}
CONFIG_GROUPS = (
    ("stacks_directory", "require_root", "status_file", "ignore_folders"),
    ("backup", "backup_path", "backup_retention", "backup_large_mb", "backup_large_retention", "backup_volumes",
     "backup_exclude"),
    ("docker_user", "file_owner", "health_wait", "command_timeout", "parallel_stacks", "error_actions"),
    ("image_check", "image_check_interval", "registry_timeout", "image_prune"),
    ("icons", "icon_index_days"),
    ("healthcheck_mode", "healthcheck_interval", "live_mode", "live_interval", "manage_cron", "install_dependencies"),
    ("update_check", "update_check_seconds", "auto_update"),
)
PREVIOUS_DEFAULTS = {
    "backup_retention": ["10"],
    "backup_large_mb": ["0"],
    "backup_large_retention": ["2", "1"],
    "healthcheck_interval": ["5"],
}
PREVIOUS_HELP = {
    "manage_cron": [
        "Keep the health check cron job in line with this config",
        "Add, update and remove TugBoat's cron job to match healthcheck_mode",
        "Let TugBoat add, update and remove its own cron job (removed while healthcheck_mode is live)",
    ],
    "healthcheck_interval": [
        "Minutes between health checks (1-59, or whole hours: 60, 120 ...)",
        "Minutes between full health checks: image versions, icons, error actions (cron: 1-59, or whole hours: 60, "
        "120 ...)",
        "Minutes between full health checks (image versions, icons, error actions); cron mode takes 1-59 or whole "
        "hours (60, 120 ...)",
    ],
    "healthcheck_mode": [
        "live: the tugboat-live service (systemd, starts at boot) keeps the status file up to date and runs the "
        "health checks; cron: a cron job runs them (also used when there is no systemd)",
        "How health checks run. live: the tugboat-live service (starts at boot) updates the status file within "
        "seconds of any container change and runs the full check every healthcheck_interval minutes, no cron job. "
        "cron: a cron job runs the full check every healthcheck_interval minutes (used by itself when the host has "
        "no systemd)",
    ],
    "live_mode": [
        "events: update as soon as Docker reports a change; interval: check every live_interval seconds",
        "healthcheck_mode live - events: update as soon as Docker reports a change; interval: check every "
        "live_interval seconds",
        "Live mode only. events: wait for Docker to report a change, no CPU used while nothing happens. interval: "
        "ask Docker every live_interval seconds (for hosts where Docker events are unreliable)",
    ],
    "live_interval": [
        "Seconds between checks when live_mode is interval",
        "Live mode with live_mode: interval only - seconds between checks (2 or more)",
    ],
    "stacks_directory": [
        "More folders that hold stacks, one '- \"path\"' line each (the script folder, ./Stacks, ./stacks and "
        "./Stack are always searched)",
    ],
    "require_root": [
        "Restart with sudo when not run as root",
    ],
    "status_file": [
        "Where the status JSON is written",
    ],
    "ignore_folders": [
        "Stack folder names to leave alone, one '- \"name\"' line each",
    ],
    "backup": [
        "Back up a stack folder before every update",
    ],
    "backup_path": [
        "Where backups go ($STACK-NAME becomes the stack name)",
    ],
    "backup_retention": [
        "Backups to keep per stack (0 = keep all)",
    ],
    "backup_large_mb": [
        "A backup bigger than this many MB counts as large (0 = off)",
    ],
    "backup_large_retention": [
        "Backups to keep for a stack whose newest backup is large",
    ],
    "docker_user": [
        "Run docker commands as this user (empty = the user running TugBoat)",
    ],
    "file_owner": [
        "Owner of the files TugBoat writes (.TugBoat, TugBoat.stack), user:group as names or numbers",
    ],
    "health_wait": [
        "Seconds to wait for containers to become healthy after a start",
    ],
    "image_check": [
        "Check the registries for new image versions during the health check",
    ],
    "image_prune": [
        "After a successful update - old: delete the images the stack used before, if nothing else uses them; all: "
        "docker image prune -a -f (every image no container uses, also other projects'); off: keep everything",
    ],
    "image_check_interval": [
        "Minutes between registry checks per stack",
    ],
    "registry_timeout": [
        "Seconds to wait for a registry to answer",
    ],
    "icons": [
        "Find a logo for each stack and image (saved in .TugBoat/cache/icons)",
    ],
    "icon_index_days": [
        "Days between downloads of the icon index",
    ],
    "install_dependencies": [
        "Install missing Docker, Compose plugin and cron (apt, dnf, pacman)",
    ],
    "command_timeout": [
        "Seconds before a stop, start or update command is stopped (0 = no limit)",
    ],
    "parallel_stacks": [
        "Stacks handled at the same time by update, start, stop and restart (1 = one by one)",
    ],
    "error_actions": [
        "Run the error actions from each stack's TugBoat.stack file during the health check",
    ],
    "update_check": [
        "Look for a new TugBoat release",
    ],
    "update_check_seconds": [
        "Seconds between checks for a new TugBoat release (checked when TugBoat starts)",
    ],
    "auto_update": [
        "Install new TugBoat releases automatically",
    ],
}
PINNED_CONFIG_KEYS = ("stacks_directory", "status_file", "backup_path")
LIST_CONFIG_KEYS = ("stacks_directory", "ignore_folders", "backup_exclude")
BUILTIN_STACK_DIRS = (".", "./Stacks", "./stacks", "./Stack")

SCRIPT_DIR = Path(__file__).resolve().parent
LIVE_MODES = ("events", "interval")
HEALTHCHECK_MODES = ("live", "cron")
IMAGE_PRUNE_MODES = ("old", "all", "off")


class Layout:

    def __init__(self, root: Path):
        self.root = root
        self.data = root / ".TugBoat"
        self.state = self.data / "state"
        self.cache = self.data / "cache"
        self.bin = self.data / "bin"
        self.cron_entry = self.bin / "cron.entry"
        self.fixes = self.bin / "fixes.sh"
        self.config = self.data / "TugBoat.conf"
        self.old_configs = (root / "TugBoat" / "TugBoat.conf", root / "TugBoat.conf")


LAYOUT = Layout(SCRIPT_DIR)
CONFIG_FILE = LAYOUT.config


def owned_paths(stacks: list[Path], backup_roots: list[Path]) -> list[Path]:
    paths = [s / STACK_FILE for s in stacks]
    skip = {os.path.realpath(r) for r in backup_roots}
    for root, dirs, files in os.walk(LAYOUT.data):
        rel = Path(root).relative_to(LAYOUT.data).parts
        if rel[:1] == ("bin",):
            dirs[:] = []
            continue
        paths.append(Path(root))
        if (rel[:1] == ("backups",) and len(rel) == 2) or os.path.realpath(root) in skip:
            dirs[:] = []
            continue
        paths += [Path(root) / f for f in files]
    return paths


def fix_ownership(owner: tuple[int, int], stacks: list[Path], backup_roots: list[Path]) -> int:
    if os.geteuid() != 0:
        return 0
    failed = changed = 0
    for path in owned_paths(stacks, backup_roots):
        try:
            st = os.lstat(path)
            if (st.st_uid, st.st_gid) != owner:
                os.lchown(path, *owner)
                changed += 1
        except FileNotFoundError:
            continue
        except OSError:
            failed += 1
    if failed:
        say(yellow(f"{SYM['warn']} {failed} TugBoat file(s) could not be given to {owner[0]}:{owner[1]}"))
    return changed


def config_source() -> Path:
    return next((path for path in (CONFIG_FILE, *LAYOUT.old_configs) if path.is_file()), CONFIG_FILE)


def ensure_parent(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
TIMESTAMP_FORMAT = "%d_%m_%y_%H_%M_%S"
STACK_PLACEHOLDER = "$STACK-NAME"
ERROR_TAIL_LINES = 20


IS_TTY = sys.stdout.isatty()
UNICODE = "utf" in (sys.stdout.encoding or "").lower()

SYM = {
    "ok":   "✓" if UNICODE else "+",
    "fail": "✗" if UNICODE else "x",
    "warn": "!",
    "skip": "–" if UNICODE else "-",
    "dry":  "○" if UNICODE else "o",
    "bar":  "│" if UNICODE else "|",
    "arrow": "›" if UNICODE else ">",
    "up":   "↑" if UNICODE else "^",
    "rule": "─" if UNICODE else "-",
}
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" if UNICODE else "|/-\\"


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if IS_TTY else text


def bold(t: str) -> str:   return _c("1", t)
def dim(t: str) -> str:    return _c("2", t)
def red(t: str) -> str:    return _c("31", t)
def green(t: str) -> str:  return _c("32", t)
def yellow(t: str) -> str: return _c("33", t)
def cyan(t: str) -> str:   return _c("36", t)


STATUS_STYLE = {"ok": green, "fail": red, "warn": yellow, "skip": dim, "dry": cyan}


def write(text: str) -> None:
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except BrokenPipeError:
        sys.stdout = open(os.devnull, "w")


def say(msg: str = "") -> None:
    write(msg + "\n")


def say_error(msg: str) -> None:
    say(red(f"{SYM['fail']} {msg}"))


def term_width() -> int:
    return shutil.get_terminal_size((100, 24)).columns


def term_height() -> int:
    return shutil.get_terminal_size((100, 24)).lines


def fmt_time(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    m, s = divmod(int(seconds), 60)
    return f"{m}m {s:02d}s"


def rule(title: str = "") -> None:
    width = min(term_width(), 80)
    if title:
        say("\n" + bold(title) + " " + dim(SYM["rule"] * max(0, width - len(title) - 1)))
    else:
        say(dim(SYM["rule"] * width))


def banner() -> None:
    if os.environ.get(MENU_ENV):
        return
    lines = [f"{__title__} v{__version__}", "Docker Compose stack updater",
             f"by {__author__}", __git__]
    h, v, tl, tr, bl, br = ("─", "│", "╭", "╮", "╰", "╯") if UNICODE else ("-", "|", "+", "+", "+", "+")
    width = max(len(line) for line in lines) + 4
    say(cyan(tl + h * width + tr))
    for i, line in enumerate(lines):
        text = f"  {line}".ljust(width)
        say(cyan(v) + (bold(cyan(text)) if i == 0 else text) + cyan(v))
    say(cyan(bl + h * width + br))


@dataclass
class Issue:
    stack: str
    step: str
    message: str
    details: list[str] = field(default_factory=list)
    output: list[str] = field(default_factory=list)


@dataclass
class StackResult:
    name: str
    ok: bool = True
    status: str = ""
    seconds: float = 0.0
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    backup: str | None = None
    health: dict | None = None


StepWork = Callable[[Callable[[str], None]], "tuple[bool, str, list[str]]"]


@dataclass
class StepOutcome:
    ok: bool
    warn: bool
    note: str
    details: list[str]
    output: list[str]
    seconds: float


CANCEL = threading.Event()
ACTIVE_PROCS: set[subprocess.Popen] = set()


class StepControl:

    def __init__(self):
        self.cancel = threading.Event()
        self.procs: set[subprocess.Popen] = set()


_STEP = threading.local()


def cancelled() -> bool:
    ctl = getattr(_STEP, "ctl", None)
    return CANCEL.is_set() or (ctl is not None and ctl.cancel.is_set())


def wait_cancelled(seconds: float) -> bool:
    end = time.monotonic() + seconds
    while not cancelled() and time.monotonic() < end:
        time.sleep(min(0.2, max(0.0, end - time.monotonic())))
    return cancelled()


def stop_active(grace: float = 10) -> None:
    CANCEL.set()
    kill_procs(list(ACTIVE_PROCS), grace)


def kill_procs(procs: list[subprocess.Popen], grace: float = 10) -> None:
    for proc in procs:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + grace
    for proc in procs:
        try:
            proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass


class Runner:
    def __init__(self, verbose: bool, dry_run: bool, buffer: list[str] | None = None):
        self.verbose = verbose
        self.dry_run = dry_run
        self.buffer = buffer

    def out(self, text: str) -> None:
        if self.buffer is None:
            say(text)
        else:
            self.buffer.append(text)

    def _line(self, status: str, label: str, seconds: float | None, note: str) -> None:
        sym = STATUS_STYLE[status](SYM[status])
        t = dim(f"{fmt_time(seconds):>7}") if seconds is not None else " " * 7
        self.out(f"  {sym} {label:<20} {t}  {note}".rstrip())

    def skip(self, label: str, note: str) -> None:
        self._line("skip", label, None, dim(note))

    def dry(self, label: str, note: str) -> None:
        self._line("dry", label, None, dim(note))

    def step(self, label: str, work: StepWork, warn_only: bool = False,
             timeout: float = 0) -> StepOutcome:
        output: list[str] = []
        result: dict = {}
        timed_out = False
        ctl = StepControl()
        live = IS_TTY and not self.verbose and self.buffer is None

        def emit(line: str) -> None:
            output.append(line)
            if self.verbose:
                self.out(dim(f"      {SYM['bar']} {line}"))

        def worker() -> None:
            _STEP.ctl = ctl
            try:
                result["r"] = work(emit)
            except Exception as e:
                result["r"] = (False, f"{type(e).__name__}: {e}", [])

        start = time.monotonic()
        if self.verbose:
            self.out(f"  {cyan(SYM['arrow'])} {label}")
        t = threading.Thread(target=worker, daemon=True)
        t.start()
        frame = 0
        try:
            while t.is_alive():
                if timeout and not timed_out and time.monotonic() - start > timeout:
                    timed_out = True
                    ctl.cancel.set()
                    kill_procs(list(ctl.procs))
                if live:
                    elapsed = fmt_time(time.monotonic() - start)
                    last = output[-1].strip() if output else ""
                    room = max(0, term_width() - 36)
                    write(f"\r\033[K  {cyan(SPINNER[frame % len(SPINNER)])} "
                                     f"{label:<20} {dim(f'{elapsed:>7}')}  {dim(last[:room])}")
                    frame += 1
                t.join(0.1)
        except KeyboardInterrupt:
            stop_active()
            t.join(30)
            raise
        finally:
            if live:
                write("\r\033[K")

        ok, note, details = result.get("r", (False, "no result", []))
        if timed_out:
            ok, note = False, f"timed out after {fmt_time(timeout)}"
        seconds = time.monotonic() - start
        if ok is True:
            status = "ok"
        elif ok == "warn" or warn_only:
            status = "warn"
        else:
            status = "fail"
        style = {"ok": dim, "warn": yellow, "fail": red}[status]
        self._line(status, label, seconds, style(note) if note else "")
        return StepOutcome(ok is True, status == "warn", note, details, output, seconds)


def owner_run_as(path: Path) -> dict | None:
    try:
        st = path.stat()
    except OSError:
        return None
    if os.geteuid() != 0 or (st.st_uid == 0 and not st.st_mode & 0o002):
        return None
    uid = st.st_uid if st.st_uid else 65534
    try:
        pw = pwd.getpwuid(uid)
        name, gid, home, groups = pw.pw_name, pw.pw_gid, pw.pw_dir, os.getgrouplist(pw.pw_name, pw.pw_gid)
    except KeyError:
        name, gid, home, groups = str(uid), st.st_gid, "/", [st.st_gid]
    env = {k: v for k, v in os.environ.items() if not k.startswith("SUDO_")}
    env.update(HOME=home, USER=name, LOGNAME=name)
    return {"user": uid, "group": gid, "extra_groups": groups, "env": env}


def command_work(cmd: str, cwd: Path, env: dict | None = None, as_root: bool = False,
                 run_as_user: dict | None = None) -> StepWork:
    def work(emit: Callable[[str], None]) -> tuple[bool, str, list[str]]:
        run_as = dict(run_as_user) if run_as_user is not None else {} if as_root else dict(DOCKER_RUN_AS)
        if env:
            run_as["env"] = {**(run_as.get("env") or os.environ), **env}
        proc = subprocess.Popen(cmd, shell=True, cwd=cwd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                text=True, errors="replace", bufsize=1,
                                start_new_session=True, **run_as)
        assert proc.stdout is not None
        ctl = getattr(_STEP, "ctl", None)
        own = ctl.procs if ctl else set()
        ACTIVE_PROCS.add(proc)
        own.add(proc)
        try:
            for line in proc.stdout:
                emit(line.rstrip("\n").split("\r")[-1])
            rc = proc.wait()
        finally:
            ACTIVE_PROCS.discard(proc)
            own.discard(proc)
            proc.stdout.close()
        if cancelled():
            return False, "cancelled", []
        return rc == 0, "" if rc == 0 else f"exit code {rc}", []
    return work


GITHUB_REPO = __git__.rstrip("/").split("github.com/")[-1]
GITHUB_API = "https://api.github.com"
GITHUB_RAW = "https://raw.githubusercontent.com"
UPDATED_ENV = "TUGBOAT_JUST_UPDATED"


FIXES_RETRY_SECONDS = 3600
SHIPPED_FILES = (".TugBoat/bin/cron.entry", ".TugBoat/bin/fixes.sh")


def fetch_fixes() -> None:
    marker = LAYOUT.state / "fixes.fetch-failed"
    try:
        if LAYOUT.fixes.exists() or time.time() - marker.stat().st_mtime < FIXES_RETRY_SECONDS:
            return
    except OSError:
        pass
    for tag in (__version__, "main"):
        try:
            data = http_get(f"{GITHUB_RAW}/{GITHUB_REPO}/{tag}/{SHIPPED_FILES[1]}", 10)
            if data.strip():
                ensure_parent(LAYOUT.fixes).write_bytes(data)
                return
        except (URLError, OSError, HTTPException):
            continue
    try:
        ensure_parent(marker).write_text(now_iso() + "\n", encoding="utf-8")
    except OSError:
        pass


def run_fixes(verbose: bool, force: bool = False) -> bool | None:
    done = LAYOUT.state / "fixes.done"
    try:
        content = LAYOUT.fixes.read_bytes()
    except OSError:
        return None
    digest = hashlib.sha256(content).hexdigest()
    try:
        lock = open(ensure_parent(LAYOUT.state / "fixes.lock"), "ab")
        fcntl.flock(lock, fcntl.LOCK_EX)
    except OSError:
        return None
    try:
        try:
            last = done.read_text(encoding="utf-8").split()
            recent = time.time() - done.stat().st_mtime < FIXES_RETRY_SECONDS
        except OSError:
            last, recent = [], False
        if not force and last[:1] == [digest] and (last[1:2] == ["ok"] or recent):
            return None
        env = {"TUGBOAT_DIR": str(SCRIPT_DIR), "TUGBOAT_DATA": str(LAYOUT.data),
               "TUGBOAT_CONFIG": str(CONFIG_FILE), "TUGBOAT_VERSION": __version__}
        out = Runner(verbose, False).step(
            "Fixes", command_work(f"sh {shlex.quote(str(LAYOUT.fixes))}", SCRIPT_DIR, env=env, as_root=True,
                                  run_as_user=owner_run_as(LAYOUT.fixes)), timeout=600)
        for line in [] if verbose else out.output[-ERROR_TAIL_LINES:]:
            say(dim(f"      {SYM['bar']} {line}"))
        try:
            done.write_text(f"{digest} {'ok' if out.ok else 'failed'}\n", encoding="utf-8")
        except OSError:
            pass
        return out.ok
    finally:
        lock.close()


def parse_version(v: str) -> tuple[int, ...]:
    core = v.strip().lstrip("vV").split("-")[0].split("+")[0]
    nums = re.findall(r"\d+", core)
    return tuple(int(n) for n in nums) if nums else (0,)


def http_get(url: str, timeout: float) -> bytes:
    req = Request(url, headers={"User-Agent": f"{__title__}/{__version__}",
                                "Accept": "application/vnd.github+json"})
    with urlopen(req, timeout=timeout) as r:
        return r.read()


def latest_release(timeout: float = 5) -> dict:
    try:
        data = json.loads(http_get(f"{GITHUB_API}/repos/{GITHUB_REPO}/releases/latest", timeout))
    except HTTPError as e:
        if e.code == 404:
            raise RuntimeError(f"no releases published on github.com/{GITHUB_REPO} yet")
        if e.code == 403:
            raise RuntimeError("GitHub refused the request (rate limit?) - try again later")
        raise RuntimeError(f"GitHub returned HTTP {e.code}")
    except (URLError, OSError, HTTPException) as e:
        raise RuntimeError(f"could not reach GitHub: {getattr(e, 'reason', e)}")
    except ValueError:
        raise RuntimeError("unexpected answer from GitHub")
    if not isinstance(data, dict):
        raise RuntimeError("unexpected answer from GitHub")
    tag = data.get("tag_name") or ""
    return {
        "tag": tag,
        "version": parse_version(tag),
        "name": data.get("name") or tag,
        "notes": data.get("body") or "",
        "url": data.get("html_url") or f"{__git__}/releases",
        "published": (data.get("published_at") or "")[:10],
        "assets": {a.get("name", ""): a.get("browser_download_url", "") for a in data.get("assets", [])},
    }


def check_update(timeout: float = 5) -> tuple[dict | None, dict | None, str]:
    try:
        rel = latest_release(timeout)
    except RuntimeError as e:
        return None, None, str(e)
    newer = rel if rel["version"] > parse_version(__version__) else None
    return rel, newer, ""


def _conf_keys(text: str) -> list[str]:
    keys = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and ":" in line:
            keys.append(line.split(":", 1)[0].strip().lower())
    return keys


def install_release(rel: dict, dry_run: bool) -> bool:
    script = Path(__file__).resolve()
    assets = {k.lower(): v for k, v in rel["assets"].items()}
    url = (assets.get(script.name.lower()) or assets.get("tugboat.py")
           or f"{GITHUB_RAW}/{GITHUB_REPO}/{rel['tag']}/TugBoat.py")

    say(f"  Downloading {dim(url)}")
    try:
        raw = http_get(url, 30)
        text = raw.decode("utf-8-sig")
    except (URLError, OSError, HTTPException, UnicodeDecodeError) as e:
        say_error(f"Download failed: {getattr(e, 'reason', e)}")
        return False

    expected = release_checksum(rel, script.name)
    if expected and hashlib.sha256(raw).hexdigest() != expected:
        say_error("Downloaded file does not match the release's SHA-256 checksum - aborting")
        return False

    m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text, re.M)
    if not m:
        say_error("Downloaded file has no __version__ - not a TugBoat script, aborting")
        return False
    if parse_version(m.group(1)) != rel["version"]:
        say_error(f"Release is {rel['tag']} but the file says {m.group(1)} - aborting")
        return False
    try:
        compile(text, str(script), "exec")
    except SyntaxError as e:
        say_error(f"Downloaded file has a syntax error (line {e.lineno}) - aborting")
        return False
    say(f"  {green(SYM['ok'])} Verified {m.group(1)}" + (" (SHA-256)" if expected else ""))

    if dry_run:
        say(cyan(f"  {SYM['dry']} Dry run - would replace {script}"))
        return True

    with file_lock(LAYOUT.state / "update.lock"):
        if script_version(script) == m.group(1):
            say(f"  {green(SYM['ok'])} Already installed by another TugBoat run")
            return True
        if not replace_script(script, raw):
            return False
    say(f"  {green(SYM['ok'])} Installed {bold(rel['tag'])}  {dim(f'(old version kept as script-{__version__}.bak)')}")
    fetch_shipped(rel["tag"])
    show_new_settings(rel["tag"])
    return True


CHECKSUM_RE = re.compile(r"\b([0-9a-f]{64})\b", re.I)


def release_checksum(rel: dict, name: str) -> str:
    assets = {k.lower(): v for k, v in rel["assets"].items()}
    url = next((assets[k] for k in (f"{name.lower()}.sha256", "tugboat.py.sha256", "sha256sums", "sha256sums.txt")
                if assets.get(k)), "")
    if not url:
        return ""
    try:
        text = http_get(url, 10).decode("utf-8", "replace")
    except (URLError, OSError, HTTPException):
        return ""
    lines = [l for l in text.splitlines() if name.lower() in l.lower()] or text.splitlines()
    found = next((m.group(1).lower() for m in map(CHECKSUM_RE.search, lines) if m), "")
    return found


def script_version(path: Path) -> str:
    try:
        m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', path.read_text(encoding="utf-8-sig"), re.M)
    except OSError:
        return ""
    return m.group(1) if m else ""


def replace_script(script: Path, raw: bytes) -> bool:
    st = script.stat()
    backup = LAYOUT.state / f"script-{__version__}.bak"
    tmp = script.with_name(f".{script.name}.{os.getpid()}.new")
    try:
        shutil.copy2(script, ensure_parent(backup))
        tmp.write_bytes(raw)
        os.chmod(tmp, st.st_mode)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except PermissionError:
            pass
        try:
            check = subprocess.run([sys.executable, str(tmp), "--version"], capture_output=True, text=True,
                                   stdin=subprocess.DEVNULL, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            check = None
            problem = str(e)
        else:
            problem = _last_line(check.stderr, f"exit code {check.returncode}")
        if check is None or check.returncode != 0:
            tmp.unlink(missing_ok=True)
            say_error(f"The downloaded file does not run ({problem}) - keeping the current version")
            return False
        os.replace(tmp, script)
    except OSError as e:
        tmp.unlink(missing_ok=True)
        say_error(f"Could not replace {script}: {e}")
        return False
    return True


def fetch_shipped(tag: str) -> None:
    for shipped in SHIPPED_FILES:
        try:
            data = http_get(f"{GITHUB_RAW}/{GITHUB_REPO}/{tag}/{shipped}", 10)
            if data.strip():
                target = SCRIPT_DIR / shipped
                tmp_file = ensure_parent(target).with_name(f"{target.name}.{os.getpid()}.new")
                tmp_file.write_bytes(data)
                os.replace(tmp_file, target)
        except (URLError, OSError, HTTPException):
            pass


def show_new_settings(tag: str) -> None:
    rel = {"tag": tag}
    try:
        example = http_get(f"{GITHUB_RAW}/{GITHUB_REPO}/{rel['tag']}/.TugBoat/TugBoat.conf", 10).decode("utf-8")
        local = (set(_conf_keys(CONFIG_FILE.read_text(encoding="utf-8")))
                 if CONFIG_FILE.is_file() else set())
        new_keys = [k for k in _conf_keys(example) if k not in local]
        if new_keys:
            say(yellow(f"  {SYM['warn']} New config settings (added to your config on the next run): "
                       f"{', '.join(new_keys)}"))
            say(dim(f"    see {__git__}/blob/{rel['tag']}/.TugBoat/TugBoat.conf"))
    except (URLError, OSError, HTTPException, UnicodeDecodeError):
        pass


def print_release_notes(rel: dict, max_lines: int = 15) -> None:
    lines = [l.rstrip() for l in rel["notes"].strip().splitlines()]
    if not lines:
        return
    say(dim("  Release notes:"))
    for line in lines[:max_lines]:
        say(dim(f"    {line}"))
    if len(lines) > max_lines:
        say(dim(f"    ... more at {rel['url']}"))


def run_check_update() -> int:
    rel, newer, err = check_update(timeout=10)
    if err:
        say_error(f"Update check failed: {err}")
        return 2
    if newer:
        title = f"{__title__} {rel['tag']}"
        say(f"\n{yellow(SYM['warn'])} {bold(title)} is available "
            f"(you have {__version__}, released {rel['published']})")
        print_release_notes(rel)
        say(f"\n  Install with: {bold('sudo python3 ' + Path(__file__).name + ' --self-update')}\n")
        return 0
    say(f"\n{green(SYM['ok'])} {__title__} {__version__} is up to date (latest release: {rel['tag']})\n")
    return 0


def run_self_update(dry_run: bool) -> int:
    rel, newer, err = check_update(timeout=10)
    if err:
        say_error(f"Update check failed: {err}")
        return 2
    if not newer:
        say(f"\n{green(SYM['ok'])} {__title__} {__version__} is up to date (latest release: {rel['tag']})\n")
        return 0
    say(f"\n{bold(f'Updating {__title__}')} {__version__} {SYM['arrow']} {rel['tag']}")
    ok = install_release(rel, dry_run)
    if ok:
        print_release_notes(rel)
    say()
    return 0 if ok else 1


def startup_update_check(cfg: "Config", dry_run: bool, db: "StatusDB | None") -> None:
    if not (cfg.update_check or cfg.auto_update) or os.environ.get(UPDATED_ENV):
        if os.environ.get(UPDATED_ENV):
            say(green(f"{SYM['ok']} Updated to {__title__} {__version__}"))
        return
    cached = db.data.get("release_check") if db else None
    if isinstance(cached, dict) and is_fresh(cached.get("checked_at"), cfg.update_check_seconds):
        latest = str(cached.get("latest") or "")
        if parse_version(latest) > parse_version(__version__):
            say(yellow(f"{SYM['warn']} {__title__} {latest} is available (you have {__version__}) - "
                       f"run with --self-update to install"))
        return
    rel, newer, err = check_update(timeout=3)
    if db:
        known = cached if isinstance(cached, dict) else {}
        db.set_top("release_check", {"checked_at": now_iso(),
                                     "latest": rel["tag"] if rel else str(known.get("latest") or ""),
                                     "url": rel.get("url", "") if rel else str(known.get("url") or ""),
                                     "published": rel.get("published", "") if rel else str(known.get("published") or ""),
                                     "error": err})
        try:
            db.save()
        except OSError:
            pass
    if not newer:
        return
    if cfg.auto_update and not dry_run:
        say(yellow(f"{SYM['warn']} {__title__} {newer['tag']} is available - auto_update is on, installing"))
        if install_release(newer, dry_run=False):
            os.environ[UPDATED_ENV] = "1"
            script = str(Path(__file__).resolve())
            os.execv(sys.executable, [sys.executable, script, *sys.argv[1:]])
        say(yellow("  Continuing with the current version"))
        return
    say(yellow(f"{SYM['warn']} {__title__} {newer['tag']} is available (you have {__version__}) - "
               f"run with --self-update to install"))


@dataclass
class Config:
    stacks_dirs: list[Path]
    backup: bool
    backup_path: str
    backup_retention: int
    backup_large_mb: int
    backup_large_retention: int
    backup_exclude: list[str]
    backup_volumes: bool
    ignore_folders: set[str]
    require_root: bool
    status_file: Path
    health_wait: int
    docker_user: str
    file_owner: tuple[int, int]
    update_check: bool
    auto_update: bool
    image_check: bool
    image_check_interval: int
    image_prune: str
    command_timeout: int
    manage_cron: bool
    healthcheck_interval: int
    update_check_seconds: int
    registry_timeout: int
    install_dependencies: bool
    icons: bool
    icon_index_days: int
    parallel_stacks: int
    error_actions: bool
    healthcheck_mode: str
    live_mode: str
    live_interval: int
    no_volumes: bool = False

    def backup_root(self, stack: str) -> Path:
        return Path(self.backup_path.replace(STACK_PLACEHOLDER, stack))


def parse_owner(value: str) -> tuple[int, int]:
    user, _, group = value.strip().partition(":")
    try:
        if user.isdigit():
            uid = int(user)
            default_gid = uid
        else:
            entry = pwd.getpwnam(user)
            uid, default_gid = entry.pw_uid, entry.pw_gid
        gid = default_gid if not group else int(group) if group.isdigit() else grp.getgrnam(group).gr_gid
    except (KeyError, ValueError):
        raise ValueError(f"'file_owner' must be user:group (names or numbers), got '{value}'")
    return uid, gid


def _parse_bool(value: str, key: str) -> bool:
    v = value.strip().lower()
    if v in ("true", "yes", "1", "on"):
        return True
    if v in ("false", "no", "0", "off"):
        return False
    raise ValueError(f"'{key}' must be true/false, got '{value}'")


def _parse_int(value: str, key: str) -> int:
    digits = ""
    for ch in value.strip():
        if ch.isdigit():
            digits += ch
        else:
            break
    if not digits:
        raise ValueError(f"'{key}' must be a whole number, got '{value}'")
    return int(digits)


def _strip_comment(value: str) -> str:
    for i, ch in enumerate(value):
        if ch == "#" and (i == 0 or value[i - 1].isspace()):
            return value[:i]
    return value


CONFIG_KEY_RE = re.compile(r"^\s*([A-Za-z_][\w-]*)\s*:")


LIST_ITEM_RE = re.compile(r"^\s*-(?:\s+(.*))?$")


def unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        try:
            return str(json.loads(value))
        except ValueError:
            return value[1:-1]
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1]
    return value


def parse_config_text(text: str, name: str) -> dict[str, str | list[str]]:
    raw: dict[str, str | list[str]] = {}
    current = ""
    for lineno, line in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        item = LIST_ITEM_RE.match(line)
        if item:
            if current not in LIST_CONFIG_KEYS:
                raise ValueError(f"{name} line {lineno}: '- value' lines only work under "
                                 f"{', '.join(LIST_CONFIG_KEYS)}")
            value = unquote(_strip_comment(item.group(1) or ""))
            if value:
                raw[current].append(value)
            continue
        if ":" not in stripped:
            raise ValueError(f"{name} line {lineno}: expected 'key: value'")
        key, value = stripped.split(":", 1)
        current = key.strip().lower()
        value = unquote(_strip_comment(value))
        raw[current] = split_list(value) if current in LIST_CONFIG_KEYS else value
    return raw


def split_list(value: str) -> list[str]:
    return [unquote(part) for part in value.split(",") if part.strip()]


def config_list(raw: dict, key: str) -> list[str]:
    value = raw.get(key)
    if value is None:
        value = CONFIG_DEFAULTS[key]
    return list(value) if isinstance(value, list) else split_list(value)


def render_list(key: str, items: list[str], newline: str) -> str:
    return f"{key}:{newline}" + "".join(f'  - "{item}"{newline}' for item in items)


def first_stacks_dir(raw: dict) -> str:
    key = "stacks_directory" if "stacks_directory" in raw or "container_path" not in raw else "container_path"
    items = config_list(raw, key) if key == "stacks_directory" else split_list(str(raw[key]))
    return (items or ["."])[0]


def config_default(key: str, raw: dict[str, str]) -> str:
    return CONFIG_DEFAULTS[key].replace("{container_path}", first_stacks_dir(raw))


def defaults_state_path(path: Path) -> Path:
    return LAYOUT.state / "config.defaults"


def load_defaults_state(path: Path) -> dict[str, str] | None:
    try:
        data = json.loads(defaults_state_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_defaults_state(path: Path) -> None:
    target = defaults_state_path(path)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.new")
    try:
        ensure_parent(tmp).write_text(json.dumps(CONFIG_DEFAULTS, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        tmp.unlink(missing_ok=True)


def help_state_path() -> Path:
    return LAYOUT.state / "config.help"


def load_help_state() -> dict[str, str]:
    try:
        data = json.loads(help_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_help_state() -> None:
    try:
        ensure_parent(help_state_path()).write_text(json.dumps(CONFIG_HELP, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def old_help(key: str, state: dict[str, str]) -> set[str]:
    return {*PREVIOUS_HELP.get(key, []), *([state[key]] if isinstance(state.get(key), str) else [])} - {CONFIG_HELP[key]}


def replace_config_value(line: str, new: str) -> str:
    ending = line[len(line.rstrip("\r\n")):]
    body = line.rstrip("\r\n")
    bom = "\ufeff" if body.startswith("\ufeff") else ""
    body = body[len(bom):]
    head, _, rest = body.partition(":")
    comment = next((rest[i:] for i, ch in enumerate(rest) if ch == "#" and (i == 0 or rest[i - 1].isspace())), "")
    return f"{bom}{head}: {new}".rstrip() + (f"  {comment}" if comment else "") + ending


def config_entry(key: str, value: str, newline: str) -> str:
    body = render_list(key, split_list(value), newline) if key in LIST_CONFIG_KEYS else f"{key}: {value}".rstrip() + newline
    return f"# {CONFIG_HELP[key]}{newline}" + body


def render_default_config(newline: str = "\r\n") -> str:
    return newline.join("".join(config_entry(k, config_default(k, {}), newline) for k in group)
                        for group in CONFIG_GROUPS)


CONFIG_LOCK = LAYOUT.state / "config.lock"


def sync_config(path: Path, write: bool = True) -> tuple[list[str], list[tuple[str, str, str]]]:
    if not write:
        return _sync_config(path, write)
    with file_lock(CONFIG_LOCK):
        return _sync_config(path, write)


def _sync_config(path: Path, write: bool) -> tuple[list[str], list[tuple[str, str, str]]]:
    exists = path.is_file()
    text = path.read_bytes().decode("utf-8") if exists else render_default_config()
    created = not exists
    raw = parse_config_text(text, path.name)
    newline = "\r\n" if "\r\n" in text else "\n"
    state = load_defaults_state(path)
    help_state = load_help_state()
    container = first_stacks_dir(raw)
    present: set[str] = set()
    changed: list[tuple[str, str, str]] = []
    kept: list[str] = []
    described = False
    for line in text.splitlines(keepends=True):
        match = None if line.lstrip("\ufeff").lstrip().startswith("#") else CONFIG_KEY_RE.match(line.lstrip("\ufeff"))
        key = match.group(1).lower() if match else ""
        if key:
            present.add(key)
        above = kept[-1].lstrip("\ufeff").strip() if kept else ""
        if key in CONFIG_HELP and not above.startswith("#"):
            kept.append(f"# {CONFIG_HELP[key]}{newline}")
            described = True
        elif key in CONFIG_HELP and above.lstrip("#").strip() in old_help(key, help_state):
            kept[-1] = ("\ufeff" if kept[-1].startswith("\ufeff") else "") + f"# {CONFIG_HELP[key]}{newline}"
            described = True
        if (key in CONFIG_DEFAULTS and key in raw and key not in PINNED_CONFIG_KEYS
                and key not in LIST_CONFIG_KEYS):
            if state is None:
                olds = PREVIOUS_DEFAULTS.get(key, [])
            else:
                olds = [state[key]] if key in state and state[key] != CONFIG_DEFAULTS[key] else []
            new_value = config_default(key, raw)
            was_default = raw[key] in [old.replace("{container_path}", container) for old in olds]
            if raw[key] != new_value and was_default:
                changed.append((key, raw[key], new_value))
                line = replace_config_value(line, new_value)
        kept.append(line)
    missing = [key for key in CONFIG_DEFAULTS if key not in present]
    if not (missing or changed or described or created):
        if write and state != CONFIG_DEFAULTS:
            save_defaults_state(path)
        if write and help_state != CONFIG_HELP:
            save_help_state()
        return [], []
    out = "".join(kept)
    if missing and out and not out.endswith(("\n", "\r")):
        out += newline
    out += "".join(config_entry(key, config_default(key, raw), newline) for key in missing)
    if write:
        tmp = path.with_name(f".{path.name}.{os.getpid()}.new")
        try:
            if exists:
                ensure_parent(LAYOUT.state / "config.bak").write_bytes(text.encode("utf-8"))
            ensure_parent(tmp).write_bytes(out.encode("utf-8"))
            if exists:
                st = path.stat()
                os.chmod(tmp, st.st_mode)
                try:
                    os.chown(tmp, st.st_uid, st.st_gid)
                except PermissionError:
                    pass
            else:
                os.chmod(tmp, 0o644)
            os.replace(tmp, path)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise
        save_defaults_state(path)
        save_help_state()
    return (list(CONFIG_DEFAULTS) if created else missing), changed


SCHEDULE_KEYS = ("healthcheck_mode", "healthcheck_interval", "manage_cron")


def config_value_text(value: str) -> str:
    return json.dumps(value) if value != value.strip() or "#" in value or value[:1] in "\"'" and value else value


def set_config_value(path: Path, key: str, values: list[str]) -> tuple[str, str]:
    key = key.strip().lower()
    if key not in CONFIG_DEFAULTS:
        close = difflib.get_close_matches(key, CONFIG_DEFAULTS, n=1)
        raise ValueError(f"unknown setting '{key}'" + (f" - did you mean {close[0]}?" if close else
                                                         " (see the settings in " + path.name + ")"))
    sync_config(path)
    with file_lock(CONFIG_LOCK):
        return _set_config_value(path, key, values)


def _set_config_value(path: Path, key: str, values: list[str]) -> tuple[str, str]:
    text = path.read_bytes().decode("utf-8")
    raw = parse_config_text(text, path.name)
    newline = "\r\n" if "\r\n" in text else "\n"
    old = raw.get(key, "")
    old_text = ", ".join(old) if isinstance(old, list) else str(old)
    if key in LIST_CONFIG_KEYS:
        items = [part for v in values for part in split_list(v)]
        block, new_text = render_list(key, items, newline), ", ".join(items)
    else:
        new_text = " ".join(values).strip()
        block = f"{key}: {config_value_text(new_text)}".rstrip() + newline
    lines, out, skipping = text.splitlines(keepends=True), [], False
    for line in lines:
        bare = line.lstrip("\ufeff")
        match = None if bare.lstrip().startswith("#") else CONFIG_KEY_RE.match(bare)
        if skipping and LIST_ITEM_RE.match(line):
            continue
        skipping = False
        if match and match.group(1).lower() == key:
            out.append(("\ufeff" if line.startswith("\ufeff") else "") + block)
            skipping = key in LIST_CONFIG_KEYS
            continue
        out.append(line)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.new")
    try:
        tmp.write_bytes("".join(out).encode("utf-8"))
        try:
            load_config(tmp)
        except ValueError as e:
            raise ValueError(f"{key}: {str(e).replace(tmp.name, path.name)} - nothing was changed")
        st = path.stat()
        os.chmod(tmp, st.st_mode)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except PermissionError:
            pass
        ensure_parent(LAYOUT.state / "config.bak").write_bytes(text.encode("utf-8"))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return old_text, new_text


def run_set_config(values: list[str], dry_run: bool) -> int:
    path = config_source()
    if len(values) == 1:
        key = values[0].strip().lower()
        if key not in CONFIG_DEFAULTS:
            say_error(f"unknown setting '{key}'")
            return 2
        raw = parse_config_text(path.read_text(encoding="utf-8"), path.name) if path.is_file() else {}
        value = raw.get(key, config_default(key, raw))
        say(f"{key}: {', '.join(value) if isinstance(value, list) else value}")
        say(dim(f"  {CONFIG_HELP[key]}"))
        return 0
    if dry_run:
        say(cyan(f"{SYM['dry']} Dry run - would set {values[0]} to {' '.join(values[1:])} in {path}"))
        return 0
    if not os.access(path if path.exists() else path.parent, os.W_OK):
        ensure_root()
    try:
        old, new = set_config_value(path, values[0], values[1:])
    except (OSError, ValueError) as e:
        say_error(str(e))
        return 2
    key = values[0].strip().lower()
    if old == new:
        say(f"{green(SYM['ok'])} {key} is already {new or '(empty)'}")
        return 0
    say(f"{green(SYM['ok'])} {key}: {old or '(empty)'} {SYM['arrow']} {new or '(empty)'}  {dim(str(path))}")
    if key in SCHEDULE_KEYS and os.geteuid() == 0:
        for line in schedule_checks(load_config(path), False, quick=False)[0]:
            say(line)
    elif key.startswith("live_"):
        say(dim(f"  The {LIVE_SERVICE} picks this up by itself"))
    return 0


def stack_dirs(base: Path, configured: list[Path]) -> list[Path]:
    builtin = [base / name for name in BUILTIN_STACK_DIRS if (base / name).is_dir()] or [base]
    seen = {d.resolve() for d in builtin}
    extra = []
    for folder in configured:
        if folder.resolve() not in seen:
            seen.add(folder.resolve())
            extra.append(folder)
    return [d if d != base / "." else base for d in builtin] + extra


def load_config(path: Path, base: Path = SCRIPT_DIR) -> Config:
    raw = parse_config_text(path.read_bytes().decode("utf-8"), path.name) if path.is_file() else {}

    def get(key: str) -> str:
        value = raw.get(key)
        if value is None:
            return config_default(key, raw)
        return value

    stacks = config_list(raw, "stacks_directory") if "stacks_directory" in raw else (
        split_list(str(raw["container_path"])) if "container_path" in raw else config_list(raw, "stacks_directory"))

    def resolve(value: str | Path) -> Path:
        return base / Path(value).expanduser()

    return Config(
        stacks_dirs=stack_dirs(base, [resolve(d) for d in stacks]),
        backup=_parse_bool(get("backup"), "backup"),
        backup_path=str(resolve(get("backup_path") or config_default("backup_path", raw))),
        backup_retention=_parse_int(get("backup_retention"), "backup_retention"),
        backup_large_mb=_parse_int(get("backup_large_mb"), "backup_large_mb"),
        backup_large_retention=_parse_int(get("backup_large_retention"), "backup_large_retention"),
        backup_exclude=clean_patterns(config_list(raw, "backup_exclude")),
        backup_volumes=_parse_bool(get("backup_volumes"), "backup_volumes"),
        ignore_folders={os.path.basename(n.strip().rstrip("/")).lower() for n in config_list(raw, "ignore_folders")
                        if n.strip().rstrip("/")},
        require_root=_parse_bool(get("require_root"), "require_root"),
        docker_user=get("docker_user").strip(),
        file_owner=parse_owner(get("file_owner")),
        update_check=_parse_bool(get("update_check"), "update_check"),
        auto_update=_parse_bool(get("auto_update"), "auto_update"),
        status_file=resolve(get("status_file") or config_default("status_file", raw)),
        health_wait=_parse_int(get("health_wait"), "health_wait"),
        image_check=_parse_bool(get("image_check"), "image_check"),
        image_check_interval=_parse_int(get("image_check_interval"), "image_check_interval"),
        image_prune=parse_choice(get("image_prune"), "image_prune", IMAGE_PRUNE_MODES),
        command_timeout=_parse_int(get("command_timeout"), "command_timeout"),
        manage_cron=_parse_bool(get("manage_cron"), "manage_cron"),
        healthcheck_interval=max(1, _parse_int(get("healthcheck_interval"), "healthcheck_interval")),
        update_check_seconds=max(60, _parse_int(get("update_check_seconds"), "update_check_seconds")),
        registry_timeout=max(1, _parse_int(get("registry_timeout"), "registry_timeout")),
        install_dependencies=_parse_bool(get("install_dependencies"), "install_dependencies"),
        icons=_parse_bool(get("icons"), "icons"),
        icon_index_days=max(1, _parse_int(get("icon_index_days"), "icon_index_days")),
        parallel_stacks=max(1, _parse_int(get("parallel_stacks"), "parallel_stacks")),
        error_actions=_parse_bool(get("error_actions"), "error_actions"),
        healthcheck_mode=parse_choice(get("healthcheck_mode"), "healthcheck_mode", HEALTHCHECK_MODES),
        live_mode=parse_choice(get("live_mode"), "live_mode", LIVE_MODES),
        live_interval=max(2, _parse_int(get("live_interval"), "live_interval")),
    )


def parse_choice(value: str, key: str, choices: tuple[str, ...]) -> str:
    choice = value.strip().lower()
    if choice not in choices:
        raise ValueError(f"'{key}' must be {' or '.join(choices)}, got '{value}'")
    return choice


DOCKER_RUN_AS: dict = {}


def setup_docker_user(user: str) -> str | None:
    DOCKER_RUN_AS.clear()
    if not user:
        return None
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        raise ValueError(f"docker_user '{user}' does not exist on this system")

    if os.geteuid() != 0:
        if os.geteuid() == pw.pw_uid:
            return None
        raise PermissionError(f"Running docker as '{user}' needs root - run TugBoat with sudo")
    if pw.pw_uid == 0:
        return None

    groups = os.getgrouplist(user, pw.pw_gid)
    env = {k: v for k, v in os.environ.items() if not k.startswith("SUDO_")}
    env.update(HOME=pw.pw_dir, USER=user, LOGNAME=user)
    DOCKER_RUN_AS.update(user=pw.pw_uid, group=pw.pw_gid, extra_groups=groups, env=env)

    try:
        docker_gid = grp.getgrnam("docker").gr_gid
        if docker_gid not in groups:
            return (f"'{user}' is not in the docker group - docker commands will probably fail "
                    f"(fix: sudo usermod -aG docker {user})")
    except KeyError:
        pass
    return None


def ensure_root(non_interactive: bool = False) -> None:
    if os.geteuid() == 0:
        return
    if shutil.which("sudo") is None:
        raise PermissionError("TugBoat needs root to back up container data, and sudo was not found.")
    say(yellow("Not running as root - restarting with sudo"))
    sudo = ["sudo", "-n"] if non_interactive else ["sudo"]
    os.execvp("sudo", [*sudo, sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])


PACKAGES = {
    "docker": {"apt-get": [["docker.io"]], "dnf": [["moby-engine"], ["docker-ce"]], "pacman": [["docker"]]},
    "compose": {"apt-get": [["docker-compose-v2"], ["docker-compose-plugin"], ["docker-compose"]],
                "dnf": [["docker-compose"], ["docker-compose-plugin"]], "pacman": [["docker-compose"]]},
    "cron": {"apt-get": [["cron"]], "dnf": [["cronie"]], "pacman": [["cronie"]]},
}
SERVICES = {
    "docker": {"apt-get": "docker", "dnf": "docker", "pacman": "docker"},
    "cron": {"apt-get": "cron", "dnf": "crond", "pacman": "cronie"},
}
DEPS_FAILED = LAYOUT.state / "deps.failed"
DEPS_RETRY_SECONDS = 3600
DEPS_TIMEOUT = 900


def package_manager() -> str | None:
    return next((tool for tool in ("apt-get", "dnf", "pacman") if shutil.which(tool)), None)


def dependency_present(name: str) -> bool:
    if name == "docker":
        return shutil.which("docker") is not None
    if name == "cron":
        return shutil.which("crontab") is not None
    if shutil.which("docker") is None:
        return False
    try:
        return subprocess.run(["docker", "compose", "version"], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


DEPS_OK = LAYOUT.state / "deps.ok"
QUIET_RECHECK_SECONDS = 300


def recently(marker: Path, seconds: float, content: str = "") -> bool:
    try:
        return time.time() - marker.stat().st_mtime < seconds and (
            not content or marker.read_text(encoding="utf-8") == content)
    except OSError:
        return False


def mark(marker: Path, content: str = "") -> None:
    try:
        ensure_parent(marker).write_text(content, encoding="utf-8")
    except OSError:
        pass


def missing_dependencies(need_docker: bool, need_cron: bool) -> list[str]:
    missing: list[str] = []
    if need_docker:
        if not dependency_present("docker"):
            missing += ["docker", "compose"]
        elif not recently(DEPS_OK, QUIET_RECHECK_SECONDS):
            if dependency_present("compose"):
                mark(DEPS_OK)
            else:
                missing.append("compose")
    if need_cron and not dependency_present("cron"):
        missing.append("cron")
    return missing


def install_command(tool: str, packages: list[str]) -> list[str]:
    names = " ".join(shlex.quote(name) for name in packages)
    if tool == "apt-get":
        return [f"DEBIAN_FRONTEND=noninteractive apt-get install -y {names}"]
    if tool == "dnf":
        return [f"dnf install -y {names}"]
    return [f"pacman -S --noconfirm --needed {names}", f"pacman -Sy --noconfirm --needed {names}"]


def install_dependencies(missing: list[str], tool: str, verbose: bool, dry_run: bool) -> list[str]:
    ui = Runner(verbose=verbose, dry_run=dry_run)
    if dry_run:
        for name in missing:
            ui.dry(f"Install {name}", f"would install {' '.join(PACKAGES[name][tool][0])} with {tool}")
        return []
    if tool == "apt-get":
        ui.step("Update package list", command_work("apt-get update -qq", SCRIPT_DIR), warn_only=True,
                timeout=DEPS_TIMEOUT)
    remaining: list[str] = []
    for name in missing:
        if dependency_present(name):
            continue
        for packages in PACKAGES[name][tool]:
            for command in install_command(tool, packages):
                if ui.step(f"Install {name}", command_work(command, SCRIPT_DIR), timeout=DEPS_TIMEOUT).ok:
                    break
            if dependency_present(name):
                break
        if not dependency_present(name):
            remaining.append(name)
            continue
        service = SERVICES.get(name, {}).get(tool)
        if service and shutil.which("systemctl"):
            ui.step(f"Start {service}", command_work(f"systemctl enable --now {service}", SCRIPT_DIR),
                    warn_only=True, timeout=120)
    return remaining


def deps_recently_failed() -> bool:
    try:
        return time.time() - DEPS_FAILED.stat().st_mtime < DEPS_RETRY_SECONDS
    except OSError:
        return False


def handle_dependencies(missing: list[str], cfg: Config, args: argparse.Namespace) -> list[str]:
    names = ", ".join(missing)
    tool = package_manager()
    reason = ""
    if not cfg.install_dependencies:
        reason = "install_dependencies is off"
    elif not args.dry_run and os.geteuid() != 0:
        reason = "installing needs root"
    elif tool is None:
        reason = "no supported package manager (apt, dnf or pacman)"
    elif not args.dry_run and deps_recently_failed():
        reason = "the last install attempt failed less than an hour ago"
    if reason:
        say(yellow(f"{SYM['warn']} Missing: {names} ({reason})"))
        return missing
    say(f"\n{bold('Installing missing dependencies')}: {names}")
    remaining = install_dependencies(missing, tool, args.verbose, args.dry_run)
    if not args.dry_run:
        try:
            if remaining:
                ensure_parent(DEPS_FAILED).write_text(", ".join(remaining) + "\n", encoding="utf-8")
            else:
                DEPS_FAILED.unlink(missing_ok=True)
        except OSError:
            pass
    return remaining


STACK_LOCK_WAIT = 3600
_HELD = threading.local()


def stack_lock_file(name: str) -> Path:
    return LAYOUT.state / "locks" / f"{name}.lock"


def stack_busy(name: str) -> bool:
    try:
        handle = open(stack_lock_file(name), "rb")
    except OSError:
        return False
    try:
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        handle.close()
    return False


@contextmanager
def stack_job(stack: Path, wait: float | None, ui: "Runner | None" = None):
    held = getattr(_HELD, "names", None)
    if held is None:
        held = _HELD.names = set()
    if wait is None or stack.name in held:
        yield True
        return
    try:
        handle = open(ensure_parent(stack_lock_file(stack.name)), "ab")
    except OSError:
        yield True
        return
    deadline = time.monotonic() + wait
    told = False
    got = False
    try:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except OSError:
                if time.monotonic() >= deadline or cancelled():
                    break
                if ui and not told:
                    ui.skip("Waiting", "another job is running on this stack")
                    told = True
                time.sleep(0.5)
        if got:
            held.add(stack.name)
        yield got
    finally:
        held.discard(stack.name) if got else None
        handle.close()


def acquire_healthcheck_lock():
    handle = open(Path(__file__).resolve(), "rb")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


SCRIPT_NAME = Path(__file__).resolve().name
CRON_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin"
CRON_SCHEDULE_RE = re.compile(r"^\s*(@\w+|\S+\s+\S+\s+\S+\s+\S+\s+\S+)\s+(\S.*)$")


def cron_schedule(minutes: int) -> str:
    if minutes == 1:
        return "* * * * *"
    if 2 <= minutes <= 59:
        return f"*/{minutes} * * * *"
    if 60 <= minutes <= 1440 and minutes % 60 == 0:
        hours = minutes // 60
        return "0 * * * *" if hours == 1 else f"0 */{hours} * * *"
    raise ValueError("healthcheck_interval must be 1-59 minutes or a whole number of hours "
                     "(60, 120 ... 1440)")


def fmt_interval(minutes: int) -> str:
    if minutes % 60 == 0:
        hours = minutes // 60
        return "every hour" if hours == 1 else f"every {hours} hours"
    return "every minute" if minutes == 1 else f"every {minutes} minutes"


CRON_TEMPLATE = "# TugBoat - healthcheck\n{schedule} PATH={path} {python} {script} --healthcheck >/dev/null 2>&1\n"
CRON_COMMENT_RE = re.compile(r"^\s*#\s*tugboat\b", re.I)
CRON_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


def cron_command() -> str:
    script = Path(__file__).resolve()
    return (f"PATH={CRON_PATH} {shlex.quote(sys.executable)} {shlex.quote(str(script))} "
            "--healthcheck >/dev/null 2>&1")


def cron_template() -> list[str]:
    try:
        text = LAYOUT.cron_entry.read_text(encoding="utf-8-sig")
    except OSError:
        try:
            ensure_parent(LAYOUT.cron_entry).write_text(CRON_TEMPLATE, encoding="utf-8")
        except OSError:
            pass
        text = CRON_TEMPLATE
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    commands = [line for line in lines if not line.startswith("#")]
    if not commands:
        raise ValueError(f"{LAYOUT.cron_entry} has no cron line")
    comments = [line for line in lines[:lines.index(commands[0])] if CRON_COMMENT_RE.match(line)]
    return comments + [commands[0]]


def cron_block(cfg: Config) -> list[str]:
    values = {key: ",".join(map(str, value)) if isinstance(value, (list, set)) else str(value)
              for key, value in vars(cfg).items()}
    values.update(schedule=cron_schedule(cfg.healthcheck_interval), path=CRON_PATH,
                  python=shlex.quote(sys.executable), script=shlex.quote(str(Path(__file__).resolve())),
                  script_dir=shlex.quote(str(SCRIPT_DIR)))
    template = cron_template()
    unknown = sorted({m for line in template for m in CRON_PLACEHOLDER_RE.findall(line) if m not in values})
    if unknown:
        raise ValueError(f"unknown placeholder(s) in {LAYOUT.cron_entry.name}: " + ", ".join(f"{{{u}}}" for u in unknown))
    return [CRON_PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], line) for line in template]


def cron_line(cfg: Config) -> str:
    return cron_block(cfg)[-1]


CRON_ENV_RE = re.compile(r"^[A-Za-z_]\w*=[\w.,:/@%+=-]*$")
CRON_WORD_RE = re.compile(r"^[\w.,:/@%+=-]+$")
CRON_REDIRECT_RE = re.compile(r"^(?:\d*>>?|&>>?)(?:&\d+|[\w./-]*)$")
CRON_INTERPRETER_RE = re.compile(r"^(?:python[\d.]*|env)$")
CRON_BACKUP = LAYOUT.state / "crontab.bak"


def is_tugboat_cron(line: str) -> bool:
    text = line.strip()
    if not text or text.startswith("#"):
        return False
    match = CRON_SCHEDULE_RE.match(text)
    if not match:
        return False
    try:
        tokens = shlex.split(match.group(2))
    except ValueError:
        return False
    found = next((i for i, token in enumerate(tokens) if os.path.basename(token) == SCRIPT_NAME), None)
    if found is None or found + 1 >= len(tokens) or tokens[found + 1] != "--healthcheck":
        return False
    for token in tokens[:found]:
        if not (CRON_ENV_RE.match(token) or CRON_INTERPRETER_RE.match(os.path.basename(token))):
            return False
    if not all(CRON_WORD_RE.match(t) or CRON_REDIRECT_RE.match(t) for t in tokens[found + 2:]):
        return False
    target = Path(tokens[found])
    return not target.exists() or target.resolve() == Path(__file__).resolve()


def read_crontab() -> str:
    try:
        p = subprocess.run(["crontab", "-l"], capture_output=True, encoding="utf-8", errors="surrogateescape",
                           stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"could not run crontab: {e}")
    if p.returncode == 0:
        return p.stdout
    if "no crontab" in p.stderr.lower():
        return ""
    raise RuntimeError(_last_line(p.stderr, f"crontab -l exit code {p.returncode}"))


def write_crontab(text: str) -> None:
    args = ["crontab", "-"] if text.strip() else ["crontab", "-r"]
    try:
        p = subprocess.run(args, input=text, capture_output=True, encoding="utf-8", errors="surrogateescape",
                           timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"could not run crontab: {e}")
    if p.returncode != 0:
        raise RuntimeError(_last_line(p.stderr, f"{' '.join(args)} exit code {p.returncode}"))


def apply_crontab(current: str, updated: str) -> None:
    if current.strip():
        try:
            ensure_parent(CRON_BACKUP).write_bytes(current.encode("utf-8", "surrogateescape"))
        except OSError as e:
            raise RuntimeError(f"could not back up the crontab to {CRON_BACKUP} ({e.strerror or e}) - "
                               "nothing was changed")
    if read_crontab() != current:
        raise RuntimeError("the crontab changed while TugBoat was reading it - nothing was changed")
    write_crontab(updated)


def cron_lines(text: str) -> list[str]:
    if not text:
        return []
    return (text[:-1] if text.endswith("\n") else text).split("\n")


def plan_cron(current: str, entry: list[str] | str | None) -> tuple[str, str]:
    block = [entry] if isinstance(entry, str) else list(entry or [])
    if block and not (is_tugboat_cron(block[-1]) and all(CRON_COMMENT_RE.match(c) for c in block[:-1])):
        raise RuntimeError(f"the line in {LAYOUT.cron_entry} must run {SCRIPT_NAME} --healthcheck "
                           "without extra commands - nothing was changed")
    lines = cron_lines(current)
    hits = [i for i, text in enumerate(lines) if is_tugboat_cron(text)]
    own = set(hits)
    for hit in hits:
        above = hit - 1
        while above >= 0 and CRON_COMMENT_RE.match(lines[above]):
            own.add(above)
            above -= 1
    others = [text for i, text in enumerate(lines) if i not in own]
    old = lines[hits[0]] if hits else ""
    result: list[str] = []
    placed = not block
    for i, text in enumerate(lines):
        if i not in own:
            result.append(text)
        elif not placed:
            result += block
            placed = True
    if not placed:
        result += block
    kept = list(result)
    for text in block:
        kept.remove(text)
    if kept != others:
        raise RuntimeError("safety check failed: the change would touch lines that are not TugBoat's - "
                           "nothing was changed")
    return ("\n".join(result) + "\n" if result else ""), old


CRON_CHECKED = LAYOUT.state / "cron.checked"


def ensure_cron(cfg: Config, dry_run: bool, quick: bool = False, wanted_entry: bool = True) -> tuple[str, str]:
    try:
        block = cron_block(cfg) if wanted_entry else None
    except ValueError as e:
        return "error", str(e)
    wanted = "\n".join(block) if block else "(none)"
    if quick and recently(CRON_CHECKED, QUIET_RECHECK_SECONDS, wanted):
        return "same", ""
    if shutil.which("crontab") is None:
        if not block:
            return "same", ""
        return "error", "crontab not found - install cron first (Debian/Ubuntu: apt install cron)"
    try:
        current = read_crontab()
        updated, old = plan_cron(current, block)
        if updated.rstrip("\n") == current.rstrip("\n"):
            if not dry_run:
                mark(CRON_CHECKED, wanted)
            return "same", ""
        if not dry_run:
            apply_crontab(current, updated)
            mark(CRON_CHECKED, wanted)
    except RuntimeError as e:
        return "error", f"could not update the crontab: {e}"
    if not block:
        return "removed", old
    return ("updated" if old else "added"), old or ""


def describe_cron(cfg: Config, state: str, old: str, dry_run: bool = False) -> str:
    every = fmt_interval(cfg.healthcheck_interval)
    if state == "error":
        return yellow(f"{SYM['warn']} Cron job not checked: {old} (manage_cron: false stops this check)")
    if state == "removed":
        return (cyan(f"{SYM['dry']} Dry run - would remove the cron job (the {LIVE_SERVICE} runs the health checks)")
                if dry_run else f"{green(SYM['ok'])} Cron job removed: the {LIVE_SERVICE} runs the health checks now")
    if state == "same":
        return f"{green(SYM['ok'])} Health check already runs {every}"
    verb = {"added": "add", "updated": "update"}[state]
    if dry_run:
        return cyan(f"{SYM['dry']} Dry run - would {verb} the cron job: health check {every}")
    if state == "added":
        return f"{green(SYM['ok'])} Cron job added: health check {every}"
    match = CRON_SCHEDULE_RE.match(old)
    before = " ".join(match.group(1).split()) if match else ""
    now = cron_schedule(cfg.healthcheck_interval)
    if before and before != now:
        return f"{green(SYM['ok'])} Cron job updated: {dim(before)} {SYM['arrow']} {now}  ({every})"
    return f"{green(SYM['ok'])} Cron job updated to the current command  ({every})"


def run_install(cfg: Config, dry_run: bool) -> int:
    missing = [d for d in cfg.stacks_dirs if not d.is_dir()]
    if missing:
        say_error(f"stacks_directory does not exist: {', '.join(map(str, missing))} - "
                  f"edit {CONFIG_FILE} and run --install again")
        return 2
    lines, ok = schedule_checks(cfg, dry_run, quick=False)
    say()
    for line in lines:
        say(line)
    if not ok:
        return 2
    say(dim(f"  Change healthcheck_mode / healthcheck_interval in {CONFIG_FILE.name}; "
            "TugBoat keeps the service and cron job in line on every run"))
    return 0


def run_uninstall(cfg: Config, dry_run: bool) -> int:
    if os.geteuid() == 0 and LIVE_UNIT.exists():
        state, note = ensure_live_service(replace(cfg, healthcheck_mode="cron"), dry_run)
        say(describe_live(cfg, state, note, dry_run))
        if cfg.healthcheck_mode == "live" and state != "error":
            say(yellow(f"{SYM['warn']} healthcheck_mode is live, so the next run adds it again - "
                       f"set healthcheck_mode: cron in {CONFIG_FILE.name} to keep it off"))
    if shutil.which("crontab") is None:
        say_error("crontab not found")
        return 2
    try:
        current = read_crontab()
        updated, old = plan_cron(current, None)
        say()
        if not old:
            say(f"{green(SYM['ok'])} No TugBoat cron job found")
            return 0
        if dry_run:
            say(cyan(f"{SYM['dry']} Dry run - would remove the TugBoat cron job"))
            return 0
        apply_crontab(current, updated)
        say(f"{green(SYM['ok'])} Cron job removed")
    except RuntimeError as e:
        say_error(f"Could not update the crontab: {e}")
        return 2
    if cfg.manage_cron:
        say(yellow(f"{SYM['warn']} manage_cron is on, so the next run adds it again - "
                   f"set manage_cron: false in {CONFIG_FILE.name} to keep it off"))
    return 0


LIVE_SERVICE = "tugboat-live.service"
LIVE_UNIT = Path("/etc/systemd/system") / LIVE_SERVICE
LIVE_CHECKED = LAYOUT.state / "live.checked"
LIVE_UNIT_TEMPLATE = """# Written by TugBoat (healthcheck_mode in TugBoat.conf) - changes here are replaced
[Unit]
Description=TugBoat live container status
After=docker.service
Wants=docker.service

[Service]
Type=simple
ExecStart={python} {script} --watch
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=5
# Error actions started by the watcher keep running when it restarts.
KillMode=process
Nice=10

[Install]
WantedBy=multi-user.target
"""


def systemctl(*args: str) -> tuple[int, str]:
    try:
        p = subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)
    return p.returncode, _last_line(p.stderr or p.stdout, f"systemctl {' '.join(args)} exit code {p.returncode}")


def systemd_present() -> bool:
    return Path("/run/systemd/system").is_dir() and shutil.which("systemctl") is not None


def unit_arg(value: object) -> str:
    text = str(value)
    return json.dumps(text) if any(c.isspace() or c in "\"'\\" for c in text) else text


def live_unit() -> str:
    return LIVE_UNIT_TEMPLATE.format(python=unit_arg(sys.executable), script=unit_arg(Path(__file__).resolve()))


def ensure_live_service(cfg: Config, dry_run: bool, quick: bool = False) -> tuple[str, str]:
    wanted = live_unit() if cfg.healthcheck_mode == "live" else ""
    if not systemd_present():
        return ("unsupported", "this system does not use systemd - the health checks run from cron "
                "(or run 'tugboat --watch' with your own service manager)") if wanted else ("same", "")
    if quick and recently(LIVE_CHECKED, QUIET_RECHECK_SECONDS, wanted):
        return "same", ""
    try:
        current = LIVE_UNIT.read_text(encoding="utf-8")
    except OSError:
        current = ""
    if not wanted:
        if current and not dry_run:
            systemctl("disable", "--now", LIVE_SERVICE)
            LIVE_UNIT.unlink(missing_ok=True)
            systemctl("daemon-reload")
        if not dry_run:
            mark(LIVE_CHECKED, "")
        return ("removed" if current else "same"), ""
    running = systemctl("is-active", "--quiet", LIVE_SERVICE)[0] == 0
    enabled = systemctl("is-enabled", "--quiet", LIVE_SERVICE)[0] == 0
    if current == wanted and running and enabled:
        mark(LIVE_CHECKED, wanted)
        return "same", ""
    if dry_run:
        return ("updated" if current else "added"), ""
    try:
        LIVE_UNIT.write_text(wanted, encoding="utf-8")
    except OSError as e:
        return "error", f"could not write {LIVE_UNIT} ({e.strerror or e})"
    for args in (("daemon-reload",), ("enable", LIVE_SERVICE),
                 ("restart" if current != wanted and running else "start", LIVE_SERVICE)):
        rc, err = systemctl(*args)
        if rc != 0:
            return "error", err
    mark(LIVE_CHECKED, wanted)
    return ("updated" if current else "added"), ""


def describe_live(cfg: Config, state: str, note: str, dry_run: bool = False) -> str:
    how = "on every Docker change" if cfg.live_mode == "events" else f"every {cfg.live_interval}s"
    if state in ("error", "unsupported"):
        return yellow(f"{SYM['warn']} Live status not set up: {note}")
    if dry_run and state != "same":
        verb = {"added": "add", "updated": "update", "removed": "remove"}[state]
        return cyan(f"{SYM['dry']} Dry run - would {verb} the {LIVE_SERVICE}")
    return {"same": f"{green(SYM['ok'])} Live status runs ({how})",
            "added": f"{green(SYM['ok'])} Live status service started: {LIVE_SERVICE} ({how})",
            "updated": f"{green(SYM['ok'])} Live status service updated ({how})",
            "removed": f"{green(SYM['ok'])} Live status service removed (healthcheck_mode: cron)"}[state]


LIVE_EVENTS = ("start", "restart", "die", "stop", "oom", "pause", "unpause", "destroy", "health_status")
LIVE_DEBOUNCE = 1.5
LIVE_MIN_GAP = 3.0
LIVE_FALLBACK_SECONDS = 60
LIVE_RECONNECT_SECONDS = (5, 60)
LIVE_RESTART_CODE = 3
LIVE_FIRST_FULL_CHECK = 15


def schedule_checks(cfg: Config, dry_run: bool, quick: bool) -> tuple[list[str], bool]:
    lines: list[str] = []
    live = False
    if cfg.healthcheck_mode == "live":
        if os.geteuid() == 0:
            state, note = ensure_live_service(cfg, dry_run, quick)
            live = state not in ("error", "unsupported")
            if not quick or state not in ("same", "unsupported"):
                lines.append(describe_live(cfg, state, note, dry_run))
        else:
            live = systemd_present() and LIVE_UNIT.exists()
    elif os.geteuid() == 0:
        state, note = ensure_live_service(cfg, dry_run, quick)
        if state != "same":
            lines.append(describe_live(cfg, state, note, dry_run))
    ok = live
    if cfg.manage_cron or not quick:
        state, old = ensure_cron(cfg, dry_run, quick, wanted_entry=not live)
        ok = ok or state != "error"
        if state != "same" or (not quick and not live):
            lines.append(describe_cron(cfg, state, old, dry_run))
    return lines, ok


def uses_cron(cfg: Config) -> bool:
    return cfg.healthcheck_mode == "cron" or not systemd_present()


def health_print(snap: dict) -> str:
    return json.dumps([snap["health"], snap["summary"], snap["problems"],
                       [[c.get(k) for k in ("name", "state", "health", "error")] for c in snap["containers"]]])


def file_stamp(path: Path) -> object:
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


class LiveWatch:

    def __init__(self, cfg: Config, verbose: bool):
        self.cfg, self.verbose = cfg, verbose
        self.seen: dict[str, str] = {}
        self.fixers: dict[str, subprocess.Popen] = {}
        self.events: "queue.Queue[str | None]" = queue.Queue()
        self.proc: subprocess.Popen | None = None
        self.last_fallback = 0.0
        self.backoff = LIVE_RECONNECT_SECONDS[0]
        self.last_check = 0.0
        self.full: subprocess.Popen | None = None
        self.full_at = time.monotonic() + LIVE_FIRST_FULL_CHECK
        self.script, self.conf = Path(__file__).resolve(), config_source()
        self.stamps = (file_stamp(self.script), file_stamp(self.conf))

    def log(self, msg: str) -> None:
        say(f"{datetime.now().strftime('%H:%M:%S')} {msg}")

    def listen(self) -> None:
        args = ["docker", "events", "--format", "{{json .}}", "--filter", "type=container",
                "--filter", f"label={COMPOSE_PROJECT_LABEL}", *(x for e in LIVE_EVENTS for x in ("--filter", f"event={e}"))]
        try:
            self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                         errors="replace", stdin=subprocess.DEVNULL, **DOCKER_RUN_AS)
        except OSError as e:
            self.log(f"could not run docker events: {e}")
            self.events.put(None)
            return
        stream = self.proc.stdout

        def read() -> None:
            for line in stream:
                self.events.put(line)
            self.events.put(None)
        threading.Thread(target=read, daemon=True).start()

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def check(self) -> None:
        now = time.monotonic()
        fallback = self.cfg.live_mode == "events" or now - self.last_fallback >= LIVE_FALLBACK_SECONDS
        if fallback:
            self.last_fallback = now
        self.last_check = now
        stacks = [s for s in find_stacks(self.cfg.stacks_dirs, self.cfg.ignore_folders, quiet=True)
                  if not stack_busy(s.name)]
        snaps = check_all(stacks, fallback=fallback)
        changed = [s for s in stacks if s.name in snaps and self.seen.get(s.name) != health_print(snaps[s.name])]
        db = StatusDB(self.cfg.status_file)
        if changed:
            for stack in changed:
                snap = snaps[stack.name]
                old = db.stack(stack.name).get("health")
                db.set_health(stack.name, snap, stack)
                if old != snap["health"] or snap["problems"] or self.verbose:
                    arrow = f"{old} {SYM['arrow']} " if old and old != snap["health"] else ""
                    problems = f" - {'; '.join(snap['problems'])}" if snap["problems"] else ""
                    self.log(f"{stack.name}: {arrow}{snap['health']} ({snap['summary']}){problems}")
            try:
                db.save()
                if os.geteuid() == 0:
                    os.chown(db.path, *self.cfg.file_owner)
            except OSError as e:
                self.log(f"could not write {db.path}: {e.strerror or e}")
                return
            self.seen.update((s.name, health_print(snaps[s.name])) for s in changed)
        if self.cfg.error_actions and not (self.full and self.full.poll() is None):
            self.fix([s for s in stacks if s.name in snaps], db)

    def fix(self, stacks: list[Path], db: StatusDB) -> None:
        for name in [n for n, p in self.fixers.items() if p.poll() is not None]:
            del self.fixers[name]
        due = [s.name for s, _ in due_error_actions([s for s in stacks if s.name not in self.fixers], db, quiet=True)]
        for name in due:
            self.log(f"{name}: running its error actions")
            try:
                self.fixers[name] = subprocess.Popen(
                    [sys.executable, str(self.script), "--healthcheck", f"--stack={name}", "--no-image-check"],
                    stdin=subprocess.DEVNULL, start_new_session=True)
            except OSError as e:
                self.log(f"{name}: could not start the error actions: {e}")

    def full_check(self) -> None:
        if time.monotonic() < self.full_at or (self.full and self.full.poll() is None):
            return
        if any(p.poll() is None for p in self.fixers.values()):
            return
        self.full_at = time.monotonic() + self.cfg.healthcheck_interval * 60
        try:
            self.full = subprocess.Popen([sys.executable, str(self.script), "--healthcheck"], stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            self.log(f"could not start the health check: {e}")

    def changed_files(self) -> int | None:
        script, conf = file_stamp(self.script), file_stamp(self.conf)
        if script != self.stamps[0]:
            self.log(f"{self.script.name} changed - restarting")
            return LIVE_RESTART_CODE
        if conf != self.stamps[1]:
            self.stamps = (script, conf)
            try:
                cfg = load_config(self.conf)
            except (OSError, ValueError) as e:
                self.log(f"config not reloaded: {e}")
                return None
            if cfg.healthcheck_mode != "live":
                self.log("healthcheck_mode is not live - stopping")
                return 0
            if cfg.docker_user != self.cfg.docker_user:
                try:
                    setup_docker_user(cfg.docker_user)
                except (ValueError, PermissionError) as e:
                    self.log(f"docker_user not changed: {e}")
                    cfg = replace(cfg, docker_user=self.cfg.docker_user)
            if cfg.live_mode != self.cfg.live_mode or cfg.docker_user != self.cfg.docker_user:
                self.stop()
            self.cfg = cfg
            self.log(f"config reloaded (live_mode: {cfg.live_mode})")
        return None

    def run(self) -> int:
        how = "Docker events" if self.cfg.live_mode == "events" else f"a check every {self.cfg.live_interval}s"
        self.log(f"{__title__} {__version__} live status: {how}, full health check every "
                 f"{fmt_time(self.cfg.healthcheck_interval * 60)} -> {self.cfg.status_file}")
        due_at, retry_at = time.monotonic(), 0.0
        try:
            while True:
                now = time.monotonic()
                if self.cfg.live_mode == "events" and self.proc is None and now >= retry_at:
                    self.listen()
                    due_at = min(due_at or now, now)
                wait_for = min(5.0, max(0.0, due_at - now)) if due_at else 5.0
                try:
                    line = self.events.get(timeout=wait_for)
                except queue.Empty:
                    line = ""
                if line is None:
                    if self.cfg.live_mode == "events":
                        self.log(f"docker events stopped - trying again in {self.backoff}s")
                    self.stop()
                    retry_at = time.monotonic() + self.backoff
                    self.backoff = min(self.backoff * 2, LIVE_RECONNECT_SECONDS[1])
                elif line:
                    self.backoff = LIVE_RECONNECT_SECONDS[0]
                    if self.verbose:
                        try:
                            event = json.loads(line)
                            self.log(f"event: {event['Actor']['Attributes'].get('name', '?')} {event.get('Action', '')}")
                        except (ValueError, KeyError, TypeError):
                            pass
                    soon = time.monotonic() + LIVE_DEBOUNCE
                    due_at = max(min(due_at, soon) if due_at else soon, self.last_check + LIVE_MIN_GAP)
                if due_at and time.monotonic() >= due_at:
                    due_at = time.monotonic() + self.cfg.live_interval if self.cfg.live_mode == "interval" else 0.0
                    try:
                        self.check()
                    except (OSError, ValueError) as e:
                        self.log(f"check failed: {e}")
                self.full_check()
                code = self.changed_files()
                if code is not None:
                    return code
                if self.cfg.live_mode == "interval" and not due_at:
                    due_at = time.monotonic()
        except KeyboardInterrupt:
            self.log("stopped")
            return 0
        finally:
            self.stop()


def run_watch(cfg: Config, verbose: bool, dry_run: bool) -> int:
    if cfg.healthcheck_mode != "live":
        say(dim(f"healthcheck_mode is {cfg.healthcheck_mode} in {CONFIG_FILE.name} - nothing to do"))
        return 0
    if dry_run:
        say(cyan(f"{SYM['dry']} Dry run - would keep {cfg.status_file} up to date (live_mode: {cfg.live_mode})"))
        return 0
    handle = open(ensure_parent(LAYOUT.state / "locks" / "live.lock"), "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        say(yellow(f"{SYM['warn']} Live status already runs (see: systemctl status {LIVE_SERVICE})"))
        return 0
    os.environ.pop(UPDATED_ENV, None)
    try:
        return LiveWatch(cfg, verbose).run()
    finally:
        handle.close()


def find_stacks(roots: list[Path], ignore: set[str] = frozenset(), quiet: bool = False) -> list[Path]:
    existing = [root for root in roots if root.is_dir()]
    if not existing:
        raise FileNotFoundError(f"stacks_directory does not exist: {', '.join(map(str, roots))}")
    for root in roots if not quiet else []:
        if root not in existing:
            say(yellow(f"{SYM['warn']} stacks_directory not found, skipped: {root}"))
    found: dict[str, Path] = {}
    for root in dict.fromkeys(r.resolve() for r in existing):
        for d in sorted(root.iterdir()):
            if not (d.is_dir() and not d.name.startswith(".") and d.name.lower() not in ignore
                    and d.resolve() != LAYOUT.data.resolve()
                    and any((d / f).is_file() for f in COMPOSE_FILES)) or not stack_settings(d).enabled:
                continue
            if d.name in found:
                if quiet:
                    continue
                say(yellow(f"{SYM['warn']} Stack '{d.name}' in {root} skipped: "
                           f"{found[d.name].parent} already has a stack with that name"))
                continue
            found[d.name] = d
    return sorted(found.values(), key=lambda d: d.name.lower())


def parse_selection(text: str, count: int) -> list[int] | None:
    text = text.strip().lower()
    if text in ("a", "all", "*"):
        return list(range(count))
    picked: set[int] = set()
    for part in text.replace(",", " ").split():
        try:
            if "-" in part:
                lo, hi = (int(x) for x in part.split("-", 1))
                picked.update(range(lo, hi + 1))
            else:
                picked.add(int(part))
        except ValueError:
            return None
    if not picked or any(n < 1 or n > count for n in picked):
        return None
    return sorted(n - 1 for n in picked)


def pick_stacks_by_name(names: list[str], stacks: list[Path], cfg: Config) -> list[Path]:
    by_name = {s.name: s for s in stacks}
    by_lower = {s.name.lower(): s for s in stacks}
    picked: list[Path] = []
    for raw in names:
        name = raw.strip().strip("/")
        stack = by_name.get(name) or by_lower.get(name.lower())
        if stack is None:
            if name.lower() in cfg.ignore_folders:
                raise ValueError(f"Stack '{name}' is in ignore_folders in TugBoat.conf")
            if any((root / name).is_dir() and not stack_settings(root / name).enabled for root in cfg.stacks_dirs):
                raise ValueError(f"Stack '{name}' is disabled (enabled: false in its {STACK_FILE})")
            if any((root / name).is_dir() for root in cfg.stacks_dirs):
                raise ValueError(f"'{name}' has no compose file ({', '.join(COMPOSE_FILES)})")
            raise ValueError(f"No stack named '{name}'. Available: {', '.join(by_name)}")
        if stack not in picked:
            picked.append(stack)
    return picked


KEY_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z~]|\x1bO.|.", re.S)
KEY_NAMES = {"\x1b[A": "up", "\x1bOA": "up", "\x1b[B": "down", "\x1bOB": "down", "\x1b[C": "right", "\x1bOC": "right",
             "\x1b[D": "left", "\x1bOD": "left", "\x1b[5~": "pgup", "\x1b[6~": "pgdn", "\x1b[H": "home",
             "\x1bOH": "home", "\x1b[1~": "home", "\x1b[F": "end", "\x1bOF": "end", "\x1b[4~": "end",
             "\r": "enter", "\n": "enter", "\x1b": "esc", "\x7f": "esc"}


class Screen:

    def __init__(self, full: bool = True):
        self.full = full
        self.drawn = 0

    def __enter__(self) -> "Screen":
        self.fd = sys.stdin.fileno()
        self.keys: list[str] = []
        self.last = ""
        self.saved = termios.tcgetattr(self.fd)
        tty.setcbreak(self.fd, termios.TCSAFLUSH)
        write(("\033[?1049h" if self.full else "") + "\033[?25l\033[?7l")
        return self

    def __exit__(self, *_) -> None:
        write(("" if self.full else self._back() + "\033[J") + "\033[?7h\033[?25h" + ("\033[?1049l" if self.full else ""))
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)

    def show(self, lines: list[str]) -> None:
        frame = "\n".join(line + "\033[K" for line in lines) + "\033[J"
        if frame != self.last:
            write(("\033[H" if self.full else self._back()) + frame)
            self.last, self.drawn = frame, len(lines)

    def _back(self) -> str:
        return (f"\033[{self.drawn - 1}A" if self.drawn > 1 else "") + "\r"

    def key(self, timeout: float) -> str:
        if not self.keys and select.select([self.fd], [], [], timeout)[0]:
            data = self._read()
            if data.endswith(b"\x1b") and select.select([self.fd], [], [], 0.05)[0]:
                data += self._read()
            self.keys = [KEY_NAMES.get(k, k.lower() if len(k) == 1 else "")
                         for k in KEY_RE.findall(data.decode("utf-8", "ignore"))]
        return self.keys.pop(0) if self.keys else ""

    def _read(self) -> bytes:
        try:
            data = os.read(self.fd, 64)
        except OSError:
            data = b""
        if not data:
            raise KeyboardInterrupt
        return data


ALL = object()


@dataclass
class Choice:
    value: object
    text: str
    note: str = ""
    key: str = ""
    section: str = ""


class Picker:

    def __init__(self, title: str, choices: list[Choice], many: bool = False, start: object = None):
        self.title, self.choices, self.many = title, choices, many
        numbers = iter(range(1, len(choices) + 1))
        self.keys = [c.key or str(next(numbers)) for c in choices]
        self.at = next((i for i, c in enumerate(choices) if start is not None and c.value == start), 0)
        self.marked: set[int] = set()
        self.typed = ""
        self.top = 0
        self.page = 10
        self.done = False
        self.result: list[Choice] | None = None

    def press(self, key: str) -> None:
        last = len(self.choices) - 1
        moves = {"up": (self.at or last + 1) - 1, "down": (self.at + 1) % (last + 1), "home": 0, "end": last,
                 "pgup": max(0, self.at - self.page), "pgdn": min(last, self.at + self.page)}
        typed, self.typed = self.typed, ""
        if key in moves:
            self.at = moves[key]
        elif key in ("q", "esc"):
            self.done = True
        elif key == " " and self.many and self.choices[self.at].value is not None:
            self.marked ^= {self.at}
        elif key == "enter":
            chosen = [self.choices[i] for i in sorted(self.marked)] or [self.choices[self.at]]
            self.done = True
            self.result = None if self.choices[self.at].value is None else chosen
        else:
            self.typed = next((t for t in (typed + key, key) if t in self.keys), "")
            self.at = self.keys.index(self.typed) if self.typed else self.at

    def lines(self, height: int) -> list[str]:
        wide = max(len(c.text) for c in self.choices)
        digits = max(len(k) for k in self.keys)
        body: list[str] = []
        where, head, section = 0, 0, ""
        for i, choice in enumerate(self.choices):
            head = len(body) if i == self.at else head
            if choice.section != section:
                section = choice.section
                body += ["", f"  {dim(section)}"] if section.strip() else [""]
            if i == self.at:
                where = len(body)
            mark = "" if not self.many else "    " if choice.value is None else "[x] " if i in self.marked else "[ ] "
            text = f"{choice.text:<{wide}}" if choice.note else choice.text
            body.append(f"{cyan(SYM['arrow']) if i == self.at else ' '} {cyan(f'{self.keys[i]:>{digits}}')}  {mark}"
                        f"{bold(text) if i == self.at else text}" + (f"  {choice.note}" if choice.note else ""))
        self.page = max(1, height - 3)
        self.top = max(0, min(max(min(self.top, head), where - self.page + 1), len(body) - self.page))
        move, sep = ("↑↓", " · ") if UNICODE else ("up/down", " | ")
        hint = [f"{move} move", *(["Space mark"] if self.many else []), "Enter confirm" if self.many else "Enter select",
                "q back"]
        more = f"{sep}{self.at + 1}/{len(self.choices)}" if len(body) > self.page else ""
        return [bold(self.title), *body[self.top:self.top + self.page], "", dim(sep.join(hint) + more)][:max(1, height)]


def has_keys() -> bool:
    return IS_TTY and sys.stdin.isatty() and os.environ.get("TERM", "") not in ("", "dumb")


def choose(title: str, choices: list[Choice], many: bool = False, start: object = None) -> list[object] | None:
    say()
    if not has_keys():
        return choose_by_number(title, choices, many)
    picker = Picker(title, choices, many, start)
    try:
        with Screen(full=False) as screen:
            while not picker.done:
                screen.show(picker.lines(term_height() - 1))
                key = screen.key(1)
                if key:
                    picker.press(key)
    except KeyboardInterrupt:
        picker.result = None
    if picker.result is None:
        return None
    names = [c.text for c in picker.result]
    say(f"{bold(title)} {dim(SYM['arrow'])} {', '.join(names) if len(names) < 6 else f'{len(names)} chosen'}")
    return [c.value for c in picker.result]


def choose_by_number(title: str, choices: list[Choice], many: bool) -> list[object] | None:
    say(bold(title))
    numbered = [c for c in choices if c.value is not None and c.value is not ALL]
    for i, choice in enumerate(numbered, 1):
        say(f"  {cyan(f'{i:>2}')}  {choice.text}" + (f"  {choice.note}" if choice.note else ""))
    say(dim("  e.g. 1,3 or 2-4, a = all, q = quit" if many else "  q = quit"))
    while True:
        answer = _prompt()
        if answer is None or answer in ("q", "quit", "exit"):
            return None
        picked = parse_selection(answer, len(numbered))
        if picked and (many or len(picked) == 1):
            return [numbered[i].value for i in picked]
        say(yellow("  Invalid choice, try again."))


def _ask_text(text: str) -> str | None:
    try:
        return input(cyan(text)).strip()
    except (EOFError, KeyboardInterrupt):
        say()
        return None


def _prompt(text: str = "> ") -> str | None:
    answer = _ask_text(text)
    return None if answer is None else answer.lower()


def ask_for_action() -> str | None:
    picked = choose("What do you want to do?", [
        Choice("update", "Update", dim("back up, pull new images, start")),
        Choice("start", "Start", dim("create what is missing")),
        Choice("stop", "Stop", dim("keep the containers")),
        Choice("healthcheck", "Health check", dim("containers and new images")),
        Choice("restart", "Restart", dim("no new images")),
        Choice("rollback", "Rollback", dim("restore a backup")),
        Choice("remove", "Remove", dim("delete the containers, keep the files")),
        Choice("backups", "Backups", dim("browse, restore, delete")),
        Choice("advanced", "Advanced", dim("every function and setting")),
        Choice(None, "Quit", key="q")])
    return picked[0] if picked else None


def ask_for_stacks(stacks: list[Path], action: str, snaps: dict[str, dict] | None = None,
                   db: "StatusDB | None" = None) -> list[Path]:
    many = action != "rollback"
    choices = []
    for s in stacks:
        snap = (snaps or {}).get(s.name)
        updates = db.stack(s.name).get("updates_available") if db else 0
        note = HEALTH_STYLE[snap["health"]][1](f"{snap['health']:<9}") if snap else ""
        choices.append(Choice(s, s.name, note + (yellow(f"  {SYM['up']} {fmt_updates(updates)}") if updates else "")))
    if many:
        choices.append(Choice(ALL, "ALL stacks", key="a"))
    choices.append(Choice(None, "Quit", key="q"))
    while True:
        picked = choose(f"Stacks to {'check' if action == 'healthcheck' else action}", choices, many)
        if not picked:
            return []
        chosen = list(stacks) if ALL in picked else picked
        if action in ("stop", "restart", "remove") and len(chosen) == len(stacks) and len(stacks) > 1:
            if _prompt(f"{action.capitalize()} ALL {len(stacks)} stacks? [y/N] ") not in ("y", "yes"):
                say(yellow("  Cancelled - select again or 'q' to quit."))
                continue
        return chosen


def new_backup_dest(stack: Path, cfg: Config) -> Path:
    dest = cfg.backup_root(stack.name) / datetime.now().strftime(TIMESTAMP_FORMAT)
    while dest.exists():
        time.sleep(0.25)
        dest = cfg.backup_root(stack.name) / datetime.now().strftime(TIMESTAMP_FORMAT)
    return dest


def backup_inside_stack(stack: Path, cfg: Config) -> bool:
    try:
        cfg.backup_root(stack.name).resolve().relative_to(stack.resolve())
        return True
    except ValueError:
        return False


def clean_patterns(patterns: list[str]) -> list[str]:
    out = []
    for p in patterns:
        p = str(p).strip().replace("\\", "/")
        while p.startswith("./"):
            p = p[2:]
        p = p.strip("/")
        if p and p not in out:
            out.append(p)
    return out


def excluded(rel: str, patterns: list[str]) -> bool:
    rel = rel.replace(os.sep, "/")
    name = rel.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(rel, p) or ("/" not in p and fnmatch.fnmatchcase(name, p)) for p in patterns)


def backup_excludes(stack: Path, cfg: "Config") -> list[str]:
    return clean_patterns([*cfg.backup_exclude, *stack_settings(stack).backup_exclude])


def wants_backup(stack: Path, cfg: "Config", skip: bool = False) -> bool:
    choice = stack_settings(stack).backup
    return not skip and (cfg.backup if choice == "default" else choice == "true")


VOLUME_DIR = ".tugboat-volumes"
VOLUME_MANIFEST = "volumes.json"
VOLUME_HELPER_IMAGE = "busybox:stable"
VOLUME_TIMEOUT = 6 * 3600


def wants_volumes(stack: Path, cfg: "Config") -> bool:
    choice = stack_settings(stack).backup_volumes
    return not cfg.no_volumes and (cfg.backup_volumes if choice == "default" else choice == "true")


def stack_volumes(stack: Path) -> tuple[str, list[dict], list[str]] | None:
    rc, out, _ = docker(["compose", "config", "--format", "json"], cwd=stack)
    try:
        config = json.loads(out) if rc == 0 else None
    except ValueError:
        config = None
    if not isinstance(config, dict):
        return None
    project = str(config.get("name") or compose_project_name(stack.name))
    volumes, external = [], []
    for key, spec in (config.get("volumes") or {}).items():
        spec = spec if isinstance(spec, dict) else {}
        name = str(spec.get("name") or f"{project}_{key}")
        (external.append(name) if spec.get("external") else volumes.append({"key": str(key), "name": name}))
    return project, volumes, external


def volume_info(name: str) -> dict | None:
    rc, out, _ = docker(["volume", "inspect", name], timeout=30)
    try:
        data = json.loads(out) if rc == 0 else None
    except ValueError:
        return None
    return data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else None


def volume_excluded(volume: dict, patterns: list[str]) -> bool:
    names = (volume["key"], volume["name"])
    return any(p.startswith("volume:") and any(fnmatch.fnmatchcase(n, p[7:]) for n in names) for p in patterns)


def direct_path(info: dict, write: bool = False) -> str:
    mount = str(info.get("Mountpoint") or "")
    wanted = os.R_OK | os.X_OK | (os.W_OK if write else 0)
    return mount if info.get("Driver", "local") == "local" and mount and os.access(mount, wanted) else ""


def archive_volume(name: str, info: dict, file: Path) -> str:
    mount = direct_path(info)
    if mount:
        def keep(member: tarfile.TarInfo) -> tarfile.TarInfo:
            if cancelled():
                raise InterruptedError("cancelled")
            return member
        with tarfile.open(file, "w:gz", compresslevel=1) as tar:
            tar.add(mount, arcname=".", filter=keep)
        return "direct"
    rc, _, err = docker(["run", "--rm", "--network", "none", "-v", f"{name}:/volume:ro", "-v", f"{file.parent}:/backup",
                         VOLUME_HELPER_IMAGE, "tar", "-czf", f"/backup/{file.name}", "-C", "/volume", "."],
                        timeout=VOLUME_TIMEOUT)
    if rc != 0:
        raise RuntimeError(f"{name}: {_last_line(err, f'helper container exit code {rc}')}")
    return "helper"


def fmt_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def volume_backup_work(stack: Path, dest: Path, excludes: list[str], also: list[dict] | None = None) -> StepWork:
    def work(emit: Callable[[str], None]) -> tuple[bool, str, list[str]]:
        found = stack_volumes(stack)
        if found is None:
            return False, "could not read the compose file", []
        project, volumes, external = found
        names = {v["name"] for v in volumes}
        volumes += [{"key": str(v.get("key") or v["name"]), "name": str(v["name"])}
                    for v in also or [] if v["name"] not in names]
        volumes = [v for v in volumes if not volume_excluded(v, excludes)]
        if not volumes:
            return True, "no named volumes" + (f" (external, not saved: {', '.join(external)})" if external else ""), []
        folder = dest / VOLUME_DIR
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        saved, missing, total = [], [], 0
        try:
            for volume in volumes:
                info = volume_info(volume["name"])
                if info is None:
                    missing.append(volume["name"])
                    continue
                file = folder / f"{SAFE_NAME.sub('_', volume['key'])}.tar.gz"
                emit(f"archiving volume {volume['name']}")
                mode = archive_volume(volume["name"], info, file)
                os.chmod(file, 0o600)
                total += file.stat().st_size
                saved.append({**volume, "file": file.name, "driver": str(info.get("Driver") or "local"), "how": mode,
                              "labels": info.get("Labels") if isinstance(info.get("Labels"), dict) else {}})
            (folder / VOLUME_MANIFEST).write_text(json.dumps({"project": project, "volumes": saved}, indent=2) + "\n",
                                                  encoding="utf-8")
        except (OSError, RuntimeError, tarfile.TarError) as e:
            return False, "cancelled" if cancelled() else str(e), []
        note = f"{len(saved)} volume(s), {fmt_size(total)}"
        if missing:
            note += f" (not created yet: {', '.join(missing)})"
        if external:
            note += f" (external, not saved: {', '.join(external)})"
        return True, note, []
    return work


def safe_member(member: tarfile.TarInfo, dest: str) -> tarfile.TarInfo:
    root = os.path.realpath(dest)

    def inside(path: str) -> bool:
        return os.path.commonpath([root, os.path.realpath(path)]) == root
    if not inside(os.path.join(root, member.name)):
        raise tarfile.TarError(f"{member.name}: outside the volume - archive refused")
    if member.islnk() and not inside(os.path.join(root, member.linkname)):
        raise tarfile.TarError(f"{member.name}: hard link outside the volume - archive refused")
    if member.ischr() or member.isblk():
        raise tarfile.TarError(f"{member.name}: device file - archive refused")
    return member


def extract_safely(file: Path, dest: str) -> None:
    with tarfile.open(file, "r:gz") as tar:
        for member in tar:
            if cancelled():
                raise InterruptedError("cancelled")
            safe_member(member, dest)
            if hasattr(tarfile, "data_filter"):
                tar.extract(member, dest, numeric_owner=True, filter="fully_trusted")
            else:
                tar.extract(member, dest, numeric_owner=True)


def restore_volume(volume: dict, file: Path) -> str:
    name = volume["name"]
    info = volume_info(name)
    if info is None:
        labels = [x for k, v in (volume.get("labels") or {}).items() for x in ("--label", f"{k}={v}")]
        rc, _, err = docker(["volume", "create", *labels, name], timeout=60)
        info = volume_info(name) if rc == 0 else None
        if info is None:
            raise RuntimeError(f"{name}: could not create the volume ({_last_line(err, 'no error message')})")
    mount = direct_path(info, write=True)
    if mount:
        clear_folder(Path(mount), Path(mount), [])
        extract_safely(file, mount)
        return name
    script = f"rm -rf /volume/..?* /volume/.[!.]* /volume/*; tar -xzf /backup/{shlex.quote(file.name)} -C /volume"
    rc, _, err = docker(["run", "--rm", "--network", "none", "-v", f"{name}:/volume", "-v", f"{file.parent}:/backup:ro",
                         VOLUME_HELPER_IMAGE, "sh", "-c", script], timeout=VOLUME_TIMEOUT)
    if rc != 0:
        raise RuntimeError(f"{name}: {_last_line(err, f'helper container exit code {rc}')}")
    return name


def backup_volumes_of(backup: Path) -> list[dict]:
    try:
        data = json.loads((backup / VOLUME_DIR / VOLUME_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    volumes = data.get("volumes") if isinstance(data, dict) else None
    return [v for v in volumes if isinstance(v, dict) and v.get("name") and v.get("file")
            and "/" not in str(v["file"]) and str(v["file"]) not in (".", "..")] if isinstance(volumes, list) else []


def volume_restore_work(backup: Path, excludes: list[str]) -> StepWork:
    def work(emit: Callable[[str], None]) -> tuple[bool, str, list[str]]:
        volumes = [v for v in backup_volumes_of(backup) if not volume_excluded(
            {"key": str(v.get("key") or ""), "name": str(v["name"])}, excludes)]
        if not volumes:
            return True, "no volume archives in this backup", []
        done = []
        try:
            for volume in volumes:
                emit(f"restoring volume {volume['name']}")
                done.append(restore_volume(volume, backup / VOLUME_DIR / str(volume["file"])))
        except (OSError, RuntimeError, tarfile.TarError) as e:
            return False, "cancelled" if cancelled() else str(e), [f"restored: {', '.join(done) or 'none'}"]
        return True, f"{len(done)} volume(s)", []
    return work


def _is_special(path: str) -> bool:
    try:
        mode = os.lstat(path).st_mode
    except OSError:
        return False
    return stat.S_ISSOCK(mode) or stat.S_ISFIFO(mode) or stat.S_ISBLK(mode) or stat.S_ISCHR(mode)


def _copy_file(src: str, dst: str, *, follow_symlinks: bool = True) -> str:
    if cancelled():
        raise InterruptedError("cancelled")
    shutil.copyfile(src, dst, follow_symlinks=follow_symlinks)
    st = os.lstat(src)
    try:
        os.chown(dst, st.st_uid, st.st_gid, follow_symlinks=False)
    except PermissionError:
        pass
    shutil.copystat(src, dst, follow_symlinks=follow_symlinks)
    return dst


def _copy_dir_owners(src: Path, dest: Path) -> None:
    for root, dirs, files in os.walk(dest):
        origin = os.path.normpath(os.path.join(src, os.path.relpath(root, dest)))
        names = ["."] + dirs + [f for f in files if os.path.islink(os.path.join(root, f))]
        for name in names:
            try:
                st = os.lstat(os.path.join(origin, name))
                os.chown(os.path.join(root, name), st.st_uid, st.st_gid, follow_symlinks=False)
            except OSError:
                pass


def backup_work(stack: Path, dest: Path, excludes: list[str] | None = None) -> StepWork:
    def work(emit: Callable[[str], None]) -> tuple[bool, str, list[str]]:
        emit(f"copying {stack} -> {dest}")
        skipped: list[str] = []
        left_out: list[str] = []

        def ignore(folder: str, names: list[str]) -> list[str]:
            special = [n for n in names if _is_special(os.path.join(folder, n))]
            for n in special:
                skipped.append(os.path.join(folder, n))
                emit(f"skipping socket/pipe/device {os.path.join(folder, n)}")
            rel = os.path.relpath(folder, stack)
            special += [n for n in names if rel == "." and n == VOLUME_DIR]
            out = [n for n in names if excludes and n not in special
                   and excluded(n if rel == "." else f"{rel}/{n}", excludes)]
            for n in out:
                left_out.append(os.path.join(folder, n))
                emit(f"leaving out {os.path.join(folder, n)} (backup_exclude)")
            return special + out

        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(stack, dest, symlinks=True, ignore=ignore, copy_function=_copy_file)
            _copy_dir_owners(stack, dest)
            try:
                shown = str(dest.relative_to(stack.parent))
            except ValueError:
                shown = str(dest)
            extra = f" ({len(skipped)} socket/pipe file(s) skipped)" if skipped else ""
            extra += f" ({len(left_out)} left out by backup_exclude)" if left_out else ""
            return True, f"{SYM['arrow']} {shown}{extra}", []
        except shutil.Error as e:
            failures = e.args[0] if e.args and isinstance(e.args[0], list) else []
            details = [f"{src}: {str(reason).split(']')[-1].split(':')[0].strip()}"
                       for src, _, reason in failures[:10]]
            if len(failures) > 10:
                details.append(f"... and {len(failures) - 10} more")
            note = "cancelled" if cancelled() else f"{len(failures)} file(s) could not be copied"
        except OSError as e:
            details, note = [], str(e)
        shutil.rmtree(dest, ignore_errors=True)
        return False, note, details
    return work


def list_backups(stack: Path, cfg: Config) -> list[tuple[datetime, Path]]:
    root = cfg.backup_root(stack.name)
    backups: list[tuple[datetime, Path]] = []
    if root.is_dir():
        for d in root.iterdir():
            try:
                if d.is_dir():
                    backups.append((datetime.strptime(d.name, TIMESTAMP_FORMAT), d))
            except ValueError:
                continue
    backups.sort(reverse=True)
    return backups


def tree_stats(root: Path, limit: int | None = None, stop: threading.Event | None = None) -> tuple[int, int]:
    total = count = 0
    for folder, _, files in os.walk(root):
        if stop and stop.is_set():
            break
        for name in files:
            try:
                st = os.lstat(os.path.join(folder, name))
            except OSError:
                continue
            count += 1
            total += st.st_blocks * 512 if hasattr(st, "st_blocks") else st.st_size
            if limit is not None and total > limit:
                return total, count
    return total, count


def tree_size_over(root: Path, limit: int) -> bool:
    return tree_stats(root, limit)[0] > limit


TRASH_PREFIX = ".deleting-"


def remove_backup(folder: Path) -> None:
    if folder.is_symlink():
        raise OSError(f"{folder.name} is a link, not a backup folder")
    for leftover in folder.parent.glob(TRASH_PREFIX + "*"):
        shutil.rmtree(leftover, ignore_errors=True)
    shutil.rmtree(folder.rename(folder.with_name(TRASH_PREFIX + folder.name)))


def prune_work(stack: Path, cfg: Config) -> StepWork:
    def work(emit: Callable[[str], None]) -> tuple[bool, str, list[str]]:
        backups = list_backups(stack, cfg)
        keep, why = cfg.backup_retention, ""
        if cfg.backup_large_mb > 0 and backups and tree_size_over(backups[0][1], cfg.backup_large_mb * 1024 * 1024):
            keep, why = max(1, cfg.backup_large_retention), f", backup is over {cfg.backup_large_mb} MB"
        old = backups[keep:] if keep > 0 else []
        failed: list[str] = []
        for _, d in old:
            emit(f"removing {d.name}")
            try:
                remove_backup(d)
            except OSError as e:
                failed.append(f"{d}: {e}")
        kept = len(backups) - len(old)
        if failed:
            return False, f"{len(failed)} old backup(s) could not be removed", failed
        removed = f"removed {len(old)}, " if old else ""
        return True, f"{removed}keeping {kept}/{keep if keep > 0 else 'all'}{why}", []
    return work


def stack_image_ids(stack: Path) -> set[str]:
    rc, out, _ = docker(["compose", "ps", "--all", "-q"], cwd=stack, timeout=30)
    ids = out.split() if rc == 0 else []
    if not ids:
        return set()
    rc, out, _ = docker(["inspect", "--type", "container", "--format", "{{.Image}}", *ids], timeout=30)
    return set(out.split()) if rc == 0 else set()


def image_prune_work(old: set[str], stack: Path) -> StepWork:
    def work(emit: Callable[[str], None]) -> tuple[bool, str, list[str]]:
        gone = sorted(old - stack_image_ids(stack))
        removed = 0
        for image_id in gone:
            rc, _, err = docker(["image", "rm", image_id], timeout=120)
            if rc == 0:
                removed += 1
                emit(f"removed {image_id[7:19] or image_id}")
        kept = len(gone) - removed
        return True, (f"removed {removed} old image(s)" if removed else "no old images") + (
            f", {kept} still in use" if kept else ""), []
    return work


PRUNE_ALL_CMD = "docker image prune -a -f"
RECLAIMED_RE = re.compile(r"Total reclaimed space:\s*(\S+)")


def prune_all_images(ui: Runner) -> None:
    def work(emit: Callable[[str], None]) -> tuple[bool, str, list[str]]:
        rc, out, err = docker(["image", "prune", "-a", "-f"], timeout=600)
        if rc != 0:
            return False, _last_line(err or out, f"exit code {rc}"), []
        freed = RECLAIMED_RE.search(out)
        return True, f"freed {freed.group(1)}" if freed else "done", []
    ui.step("Prune images", work, warn_only=True)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def age_seconds(iso: object) -> float | None:
    try:
        then = datetime.fromisoformat(str(iso))
        return (datetime.now().astimezone() - then).total_seconds()
    except (ValueError, TypeError):
        return None


def newer(a: object, b: object) -> bool:
    try:
        return datetime.fromisoformat(str(a)) > datetime.fromisoformat(str(b))
    except (ValueError, TypeError):
        return False


def is_fresh(iso: object, max_age: float) -> bool:
    age = age_seconds(iso)
    return age is not None and 0 <= age < max_age


def docker(args: list[str], cwd: Path | None = None, timeout: float = 60) -> tuple[int, str, str]:
    try:
        p = subprocess.run(["docker", *args], cwd=cwd, capture_output=True, text=True, errors="replace",
                           timeout=timeout, stdin=subprocess.DEVNULL, **DOCKER_RUN_AS)
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, "", str(e)
    return p.returncode, p.stdout, p.stderr


def _last_line(text: str, fallback: str) -> str:
    lines = text.strip().splitlines()
    return lines[-1].strip() if lines else fallback


def compose_ps(stack: Path) -> tuple[list[dict] | None, str]:
    rc, out, err = docker(["compose", "ps", "--all", "--format", "json"], cwd=stack)
    if rc != 0:
        return None, _last_line(err or out, f"docker compose ps exit code {rc}")
    text = out.strip()
    if not text:
        return [], ""
    try:
        raw = json.loads(text) if text.startswith("[") else [json.loads(l) for l in text.splitlines() if l.strip()]
    except json.JSONDecodeError as e:
        return None, f"could not parse docker compose ps output: {e}"
    return [{
        "name": c.get("Name", ""),
        "service": c.get("Service", ""),
        "state": (c.get("State") or "").lower(),
        "health": (c.get("Health") or "").lower(),
        "exit_code": c.get("ExitCode"),
        "image": c.get("Image", ""),
        "status": c.get("Status", ""),
        "error": "",
    } for c in raw], ""


def container_problem(c: dict) -> str:
    state, health = c["state"], c["health"]
    if state in ("restarting", "dead", "paused"):
        return state
    if health == "unhealthy":
        return "unhealthy"
    if state == "exited" and c["exit_code"] not in (0, None):
        return f"exited with code {c['exit_code']}"
    if state == "created":
        return "created but not started"
    return ""


ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
ERROR_WORD_RE = re.compile(r"error|fatal|panic|exception|fail|denied|refused|not found|cannot|can't", re.I)
ERROR_MAX = 300


SECRET_PATTERNS = (
    (re.compile(r"(\w+://)[^/\s:@]+:[^/\s@]+@"), r"\1***:***@"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), r"\1 ***"),
    (re.compile(r"(?i)\b([\w-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|auth))([\"']?\s*[=:]\s*)"
                r"([\"']?)[^\s\"',;&]+"), r"\1\2\3***"),
)


def redact(text: str) -> str:
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def clean_error(text: str) -> str:
    text = redact(" ".join(ANSI_RE.sub("", str(text or "")).split()))
    return text if len(text) <= ERROR_MAX else text[:ERROR_MAX - 3].rstrip() + "..."


def log_error(name: str) -> str:
    rc, out, err = docker(["logs", "--tail", "20", name], timeout=15)
    if rc != 0:
        return ""
    lines = [l for l in (err.splitlines() or out.splitlines()) if l.strip()] or [l for l in out.splitlines() if l.strip()]
    hits = [l for l in lines if ERROR_WORD_RE.search(l)]
    return clean_error((hits or lines or [""])[-1])


def add_errors(containers: list[dict]) -> None:
    for c in containers:
        c.setdefault("error", "")
    bad = [c for c in containers if container_problem(c) and not c["error"] and c["name"]]
    if not bad:
        return
    rc, out, _ = docker(["inspect", "--type", "container", *(c["name"] for c in bad)], timeout=20)
    try:
        info = {str(i.get("Name", "")).lstrip("/"): i for i in json.loads(out)} if rc == 0 else {}
    except ValueError:
        info = {}
    for c in bad:
        st = (info.get(c["name"]) or {}).get("State") or {}
        logs = (st.get("Health") or {}).get("Log") or []
        if st.get("OOMKilled"):
            c["error"] = "out of memory (killed by the kernel)"
        elif st.get("Error"):
            c["error"] = clean_error(st["Error"])
        elif c["health"] == "unhealthy" and logs:
            last = logs[-1]
            c["error"] = clean_error(last.get("Output") or f"health check exit code {last.get('ExitCode')}")
        if not c["error"] and c["state"] != "created":
            c["error"] = log_error(c["name"])


def summarize_health(containers: list[dict]) -> tuple[str, str, list[str]]:
    if not containers:
        return "stopped", "no containers", []
    problems: list[str] = []
    for c in containers:
        problem = container_problem(c)
        if problem:
            error = c.get("error")
            problems.append(f"{c['name'] or c['service']}: {problem}" + (f" - {error}" if error else ""))
    running = [c for c in containers if c["state"] == "running"]
    healthy = [c for c in containers if c["health"] == "healthy"]
    starting = [c for c in containers if c["health"] == "starting"]

    summary = f"{len(running)}/{len(containers)} running"
    if healthy:
        summary += f", {len(healthy)} healthy"
    if starting:
        summary += f", {len(starting)} starting"

    if problems:
        return "unhealthy", summary, problems
    if not running:
        return "stopped", summary, []
    if starting:
        return "starting", summary, []
    return "healthy", summary, []


def check_health(stack: Path) -> dict:
    containers, err = compose_ps(stack)
    if containers is None:
        return {"health": "unknown", "summary": "could not read status", "problems": [err],
                "containers": [], "checked_at": now_iso()}
    return snapshot(containers)


def problem_logs(stack: Path, snapshot: dict, tail: int = 15) -> list[str]:
    bad = {c["service"] for c in snapshot["containers"]
           if c["service"] and any(p.startswith((c["name"] or c["service"]) + ":") for p in snapshot["problems"])}
    lines: list[str] = []
    for service in sorted(bad):
        rc, out, err = docker(["compose", "logs", "--no-color", "--tail", str(tail), service],
                              cwd=stack, timeout=30)
        if rc == -1:
            lines.append(f"-- logs: {service}: {err}")
            continue
        lines.append(f"-- logs: {service} (last {tail} lines) --")
        lines += [l for l in (out + err).splitlines() if l.strip()]
    return lines


def health_work(stack: Path, cfg: Config, res: StackResult) -> StepWork:
    def work(emit: Callable[[str], None]) -> tuple[bool | str, str, list[str]]:
        deadline = time.monotonic() + cfg.health_wait
        last = ""
        while True:
            snap = check_health(stack)
            if snap["summary"] != last:
                emit(snap["summary"])
                last = snap["summary"]
            if snap["health"] != "starting" or time.monotonic() >= deadline:
                break
            if wait_cancelled(3):
                break
        res.health = snap
        h = snap["health"]
        if h == "healthy":
            return True, snap["summary"], []
        if h == "starting":
            return "warn", f"still starting after {cfg.health_wait}s ({snap['summary']})", []
        if h == "stopped":
            return False, f"not running ({snap['summary']})", []
        if h == "unknown":
            return False, "could not read status", snap["problems"]
        for line in problem_logs(stack, snap):
            emit(line)
        return False, f"unhealthy ({snap['summary']})", snap["problems"]
    return work


DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
_REPO_PART = r"[a-z0-9]+(?:(?:\.|_{1,2}|-+)[a-z0-9]+)*"
REPO_RE = re.compile(rf"{_REPO_PART}(?:/{_REPO_PART})*")
TAG_RE = re.compile(r"\w[\w.-]{0,127}")
DOCKER_HUB = "docker.io"
DOCKER_HUB_ALIASES = (DOCKER_HUB, "index.docker.io", "registry-1.docker.io", "registry.hub.docker.com")
MANIFEST_TYPES = ", ".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))
REGISTRY_TIMEOUT = 10
IMAGE_OUTDATED = ("update_available", "not_pulled")


REGISTRY_MAX_BYTES = 8 * 1024 * 1024
VERSION_LABEL = "org.opencontainers.image.version"
SOURCE_LABELS = ("org.opencontainers.image.source", "org.opencontainers.image.url")


class RegistryError(RuntimeError):
    pass


@dataclass(frozen=True)
class ImageRef:
    registry: str
    repo: str
    tag: str
    digest: str


def parse_image_ref(image: str) -> ImageRef | None:
    name, _, digest = image.strip().partition("@")
    first, slash, rest = name.partition("/")
    if slash and ("." in first or ":" in first or first == "localhost"):
        registry, path = first.lower(), rest
    else:
        registry, path = DOCKER_HUB, name
    path, colon, tag = path.partition(":")
    if registry in DOCKER_HUB_ALIASES:
        registry = DOCKER_HUB
        if "/" not in path:
            path = "library/" + path
    if not REPO_RE.fullmatch(path) or (colon and not TAG_RE.fullmatch(tag)):
        return None
    if digest and not DIGEST_RE.fullmatch(digest):
        return None
    return ImageRef(registry, path, tag or ("" if digest else "latest"), digest)


def _registry_of(key: str) -> str:
    host = re.sub(r"^[a-z]+://", "", key.strip().lower()).split("/")[0]
    return DOCKER_HUB if host in DOCKER_HUB_ALIASES else host


@functools.lru_cache(maxsize=None)
def docker_cli_config() -> dict:
    home = DOCKER_RUN_AS.get("env", {}).get("HOME") or Path.home()
    folder = os.environ.get("DOCKER_CONFIG") or Path(home) / ".docker"
    try:
        data = json.loads((Path(folder) / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _credential_helper(helper: str, server: str) -> tuple[str, str] | None:
    if not re.fullmatch(r"[\w.-]+", helper):
        return None
    try:
        p = subprocess.run([f"docker-credential-{helper}", "get"], input=server, capture_output=True,
                           text=True, timeout=10, **DOCKER_RUN_AS)
        data = json.loads(p.stdout)
        user, secret = data.get("Username"), data.get("Secret")
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        return None
    return (user, secret) if user and secret and user != "<token>" else None


def registry_credentials(registry: str) -> tuple[str, str] | None:
    conf = docker_cli_config()
    auths = conf.get("auths") if isinstance(conf.get("auths"), dict) else {}
    helpers = conf.get("credHelpers") if isinstance(conf.get("credHelpers"), dict) else {}
    helper = next((h for k, h in helpers.items() if _registry_of(k) == registry), None) or conf.get("credsStore")
    servers = [k for k in auths if _registry_of(k) == registry]
    for key in servers:
        entry = auths[key]
        if isinstance(entry, dict) and entry.get("auth"):
            try:
                user, _, password = base64.b64decode(entry["auth"]).decode("utf-8").partition(":")
            except ValueError:
                continue
            if user and password:
                return user, password
    if isinstance(helper, str):
        for server in servers or ["https://index.docker.io/v1/" if registry == DOCKER_HUB else registry]:
            creds = _credential_helper(helper, server)
            if creds:
                return creds
    return None


class _DropAuthOnNewHost(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme not in WEB_SCHEMES:
            return None
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urlsplit(newurl).netloc != urlsplit(req.full_url).netloc:
            new.headers.pop("Authorization", None)
        return new


_OPENER = build_opener(_DropAuthOnNewHost)


WEB_SCHEMES = ("http", "https")


def _http_open(url: str, timeout: float, method: str = "GET", headers: dict | None = None, data: bytes | None = None):
    if urlsplit(url).scheme.lower() not in WEB_SCHEMES:
        raise ValueError(f"only http(s) addresses are allowed: {url[:80]}")
    req = Request(url, data=data, method=method, headers={"User-Agent": f"{__title__}/{__version__}", **(headers or {})})
    return _OPENER.open(req, timeout=timeout)


def _registry_auth(challenge: str, ref: ImageRef, timeout: float) -> str:
    scheme, _, rest = challenge.strip().partition(" ")
    params = dict(re.findall(r'(\w+)="([^"]*)"', rest))
    creds = registry_credentials(ref.registry)
    basic = "Basic " + base64.b64encode(":".join(creds).encode()).decode() if creds else ""
    if scheme.lower() == "basic":
        if not basic:
            raise RegistryError("login required (docker login)")
        return basic
    realm = params.get("realm", "")
    if scheme.lower() != "bearer" or not realm.startswith(("https://", "http://")):
        raise RegistryError("registry uses an authentication method TugBoat does not know")
    query = {"scope": params.get("scope") or f"repository:{ref.repo}:pull"}
    if params.get("service"):
        query["service"] = params["service"]
    url = realm + ("&" if "?" in realm else "?") + urlencode(query)
    attempts = [{"Authorization": basic}, {}] if basic and realm.startswith("https://") else [{}]
    for i, headers in enumerate(attempts):
        try:
            with _http_open(url, timeout, headers=headers) as r:
                data = json.loads(r.read())
            token = data.get("token") or data.get("access_token") if isinstance(data, dict) else None
            if token:
                return f"Bearer {token}"
            raise RegistryError("registry gave no access token")
        except HTTPError as e:
            if e.code not in (401, 403) or i == len(attempts) - 1:
                raise
    raise RegistryError("registry gave no access token")


_REGISTRY_TOKENS: dict[tuple[str, str], str] = {}
_REGISTRY_BASE: dict[str, str] = {}


def _manifest_digest(url: str, ref: ImageRef, timeout: float) -> str:
    key = (ref.registry, ref.repo)
    headers = {"Accept": MANIFEST_TYPES}
    if key in _REGISTRY_TOKENS:
        headers["Authorization"] = _REGISTRY_TOKENS[key]
    authed = False
    methods = ["HEAD", "GET"]
    while methods:
        try:
            with _http_open(url, timeout, methods[0], headers) as r:
                digest = r.headers.get("Docker-Content-Digest") or ""
                if DIGEST_RE.fullmatch(digest):
                    return digest
                if methods[0] == "GET":
                    return "sha256:" + hashlib.sha256(r.read(REGISTRY_MAX_BYTES)).hexdigest()
        except HTTPError as e:
            if e.code == 401 and not authed:
                authed = True
                headers["Authorization"] = _registry_auth(e.headers.get("WWW-Authenticate") or "", ref, timeout)
                _REGISTRY_TOKENS[key] = headers["Authorization"]
                continue
            if methods[0] == "GET" or e.code not in (400, 405, 501):
                raise
        methods.pop(0)
    raise RegistryError("registry did not return a digest")


@functools.lru_cache(maxsize=None)
def insecure_registries() -> frozenset:
    try:
        data = json.loads(Path("/etc/docker/daemon.json").read_text(encoding="utf-8"))
        found = data.get("insecure-registries") if isinstance(data, dict) else None
    except (OSError, ValueError):
        return frozenset()
    return frozenset(str(r).strip().lower() for r in found if "/" not in str(r)) if isinstance(found, list) else frozenset()


def remote_digest(ref: ImageRef, timeout: float | None = None) -> str:
    timeout = timeout or REGISTRY_TIMEOUT
    host = "registry-1.docker.io" if ref.registry == DOCKER_HUB else ref.registry
    local = host.split(":")[0] in ("localhost", "127.0.0.1") or host in insecure_registries()
    problem = "no answer"
    for scheme in ("https", "http") if local else ("https",):
        try:
            digest = _manifest_digest(f"{scheme}://{host}/v2/{ref.repo}/manifests/{ref.tag}", ref, timeout)
            _REGISTRY_BASE[ref.registry] = f"{scheme}://{host}"
            return digest
        except HTTPError as e:
            raise RegistryError({
                401: "access denied - private image? (docker login)",
                403: "access denied - private image? (docker login)",
                404: "image or tag not found in the registry",
                429: "rate limited by the registry",
            }.get(e.code, f"registry returned HTTP {e.code}"))
        except (URLError, OSError, HTTPException, ValueError) as e:
            problem = f"could not reach {host}: {getattr(e, 'reason', e)}"
    raise RegistryError(problem)


def _registry_get(ref: ImageRef, path: str, accept: str, timeout: float | None = None) -> bytes:
    timeout = timeout or REGISTRY_TIMEOUT
    base = _REGISTRY_BASE.get(ref.registry)
    if not base:
        raise RegistryError("registry not reached yet")
    key = (ref.registry, ref.repo)
    headers = {"Accept": accept}
    if key in _REGISTRY_TOKENS:
        headers["Authorization"] = _REGISTRY_TOKENS[key]
    for attempt in (0, 1):
        try:
            with _http_open(f"{base}/v2/{ref.repo}/{path}", timeout, "GET", headers) as r:
                return r.read(REGISTRY_MAX_BYTES)
        except HTTPError as e:
            if e.code != 401 or attempt:
                raise
            headers["Authorization"] = _registry_auth(e.headers.get("WWW-Authenticate") or "", ref, timeout)
            _REGISTRY_TOKENS[key] = headers["Authorization"]
    raise RegistryError("registry did not answer")


def host_platform() -> tuple[str, str]:
    machine = platform.machine().lower()
    return "linux", {"x86_64": "amd64", "aarch64": "arm64", "armv7l": "arm", "armv6l": "arm"}.get(machine, machine)


CREATED_LABEL = "org.opencontainers.image.created"


def release_date(labels: dict, created: object) -> str:
    for value in (labels.get(CREATED_LABEL), created):
        text = str(value or "").strip()
        match = re.match(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$", text)
        if not match or int(text[:4]) < 2000:
            continue
        zone = match.group(3) or "Z"
        try:
            when = datetime.fromisoformat(f"{match.group(1)}T{match.group(2)}{'+00:00' if zone == 'Z' else zone}")
        except ValueError:
            continue
        return when.isoformat(timespec="seconds")
    return ""


def remote_config(ref: ImageRef, digest: str, wanted: tuple[str, str]) -> tuple[dict, list, str]:
    try:
        manifest = json.loads(_registry_get(ref, f"manifests/{digest}", MANIFEST_TYPES))
        if isinstance(manifest.get("manifests"), list):
            entries = [m for m in manifest["manifests"] if isinstance(m, dict) and m.get("digest")]
            match = [m for m in entries
                     if ((m.get("platform") or {}).get("os"), (m.get("platform") or {}).get("architecture")) == wanted]
            if not match:
                return {}, [], ""
            manifest = json.loads(_registry_get(ref, f"manifests/{match[0]['digest']}", MANIFEST_TYPES))
        config = json.loads(_registry_get(ref, f"blobs/{manifest['config']['digest']}", "application/json"))
        labels = (config.get("config") or {}).get("Labels") or {}
        env = (config.get("config") or {}).get("Env") or []
        labels = labels if isinstance(labels, dict) else {}
        return labels, env if isinstance(env, list) else [], release_date(labels, config.get("created"))
    except (URLError, OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, RegistryError):
        return {}, [], ""


VERSION_LABELS = (VERSION_LABEL, "org.label-schema.version", "version", "io.hass.version")
BUILD_VERSION_RE = re.compile(r"version:-\s*(\S+)", re.I)
NO_VERSION = ("", "latest", "unknown", "none", "null", "n/a")


def image_version(labels: dict, env: list, ref: ImageRef) -> str:
    for key in VERSION_LABELS:
        version = str(labels.get(key) or "").strip()
        if version.lower() not in NO_VERSION:
            return version
    build = BUILD_VERSION_RE.search(str(labels.get("build_version") or ""))
    if build:
        return build.group(1)
    repo = ref.repo.rsplit("/", 1)[-1].upper()
    names = (re.sub(r"[^A-Z0-9]", "_", repo) + "_VERSION", re.sub(r"[^A-Z0-9]", "", repo) + "_VERSION",
             "APP_VERSION", "VERSION")
    values = dict(str(e).partition("=")[::2] for e in env)
    version = next((values[n].strip() for n in names if values.get(n, "").strip().lower() not in NO_VERSION), "")
    return version or (ref.tag if re.search(r"\d", ref.tag) else "")


def image_page(ref: ImageRef) -> str:
    if ref.registry == DOCKER_HUB:
        name = ref.repo.split("/", 1)[1] if ref.repo.startswith("library/") else ""
        return f"https://hub.docker.com/_/{name}" if name else f"https://hub.docker.com/r/{ref.repo}"
    return f"https://{ref.registry}/{ref.repo}"


def image_details(info: dict, ref: ImageRef, local: LocalImage | None, prior: dict) -> None:
    labels = local.labels if local else {}
    registry_image = info["status"] not in ("local", "unknown")
    source = next((str(labels[k]).strip() for k in SOURCE_LABELS if labels.get(k)), "")
    if local:
        info["local_version"] = image_version(labels, local.env, ref)
        info["local_release_date"] = local.created
    if info["status"] == "up_to_date":
        info["remote_version"] = info["local_version"]
        info["remote_release_date"] = info["local_release_date"]
    elif info["status"] in IMAGE_OUTDATED and info["remote_digest"]:
        if (prior.get("remote_digest") == info["remote_digest"] and "remote_version" in prior
                and "remote_release_date" in prior):
            info["remote_version"] = str(prior["remote_version"])
            info["remote_release_date"] = str(prior["remote_release_date"])
            source = source or str(prior.get("source_url") or "")
        else:
            found, env, created = remote_config(
                ref, info["remote_digest"], local.platform if local and all(local.platform) else host_platform())
            info["remote_version"] = image_version(found, env, ref)
            info["remote_release_date"] = created
            source = source or next((str(found[k]).strip() for k in SOURCE_LABELS if found.get(k)), "")
    info["source_url"] = source or (image_page(ref) if registry_image else "")


@dataclass
class LocalImage:
    id: str
    digests: set[str]
    labels: dict
    env: list
    platform: tuple[str, str]
    created: str = ""


def local_image(image: str) -> LocalImage | None:
    rc, out, err = docker(["image", "inspect", image])
    if rc != 0:
        if "no such" in err.lower():
            return None
        raise RegistryError(_last_line(err, f"docker image inspect exit code {rc}"))
    try:
        data = json.loads(out)
        data = data[0] if isinstance(data, list) else data
    except (ValueError, IndexError):
        data = None
    if not isinstance(data, dict):
        raise RegistryError("could not read docker image inspect output")
    config = data.get("Config") if isinstance(data.get("Config"), dict) else {}
    repo_digests = data.get("RepoDigests") if isinstance(data.get("RepoDigests"), list) else []
    labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
    env = config.get("Env") if isinstance(config.get("Env"), list) else []
    return LocalImage(str(data.get("Id") or ""), {str(d).rpartition("@")[2] for d in repo_digests if "@" in str(d)},
                      labels, env, (str(data.get("Os") or ""), str(data.get("Architecture") or "")),
                      release_date(labels, data.get("Created")))


def inspect_image(image: str, built: bool, prior: dict | None = None) -> dict:
    info = {"status": "unknown", "local_digest": "", "remote_digest": "", "detail": "", "id": "",
            "local_version": "", "remote_version": "", "local_release_date": "", "remote_release_date": "",
            "source_url": "", "label_icon": "", "site_url": ""}
    ref = parse_image_ref(image)
    local: LocalImage | None = None
    try:
        local = local_image(image)
        if built:
            info.update(status="local", detail="built from a Dockerfile")
        elif ref is None:
            info["detail"] = "could not understand the image name"
        elif ref.digest and local is None:
            info.update(status="not_pulled", local_digest="", remote_digest=ref.digest, detail="not pulled yet")
        elif local is None:
            info.update(remote_digest=remote_digest(ref), status="not_pulled", detail="not pulled yet")
        elif ref.digest:
            info.update(status="pinned", local_digest=ref.digest, detail="pinned to a digest")
        elif not local.digests:
            info.update(status="local", detail="not from a registry (built or loaded locally)")
        else:
            remote = remote_digest(ref)
            info["remote_digest"] = remote
            info["local_digest"] = remote if remote in local.digests else sorted(local.digests)[0]
            info["status"] = "up_to_date" if remote in local.digests else "update_available"
        if local:
            info["id"] = local.id
            info["label_icon"] = next((str(local.labels[k]) for k in ICON_IMAGE_LABELS if local.labels.get(k)), "")
            info["site_url"] = str(local.labels.get("org.opencontainers.image.url") or "").strip()
    except RegistryError as e:
        info["detail"] = str(e)
    if ref is not None:
        image_details(info, ref, local, prior or {})
    return info


ICON_LABEL = "tugboat.icon"
ICON_IMAGE_LABELS = ("net.unraid.docker.icon", "io.artifacthub.package.logo-url")
ICON_FORMATS = ("svg", "png", "webp")
HUB_LOGO_URL = "https://hub.docker.com/api/media/repos_logo/v1/{}"
ICON_TYPES = {"image/svg+xml": "svg", "image/png": "png", "image/webp": "webp", "image/jpeg": "jpg",
              "image/gif": "gif", "image/x-icon": "ico", "image/vnd.microsoft.icon": "ico"}
ICON_MAX_BYTES = 1024 * 1024
ICON_INDEX_MAX_BYTES = 16 * 1024 * 1024
ICON_PREFIXES = ("docker-",)
ICON_SUFFIXES = ("-docker", "-server", "-app", "-ce", "-oss", "-web", "-ui")
ICON_GENERIC = {"server", "app", "core", "backend", "frontend", "web", "api", "base", "main", "latest", "stable",
                "docker", "db", "database", "proxy", "worker", "client", "service", "agent", "image", "library"}
ICON_ERRORS = (URLError, OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError)
NO_ICON = {"icon": "", "icon_url": ""}


def icon_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def icon_names(*names: str) -> list[str]:
    found: list[str] = []
    for name in names:
        key = icon_key(name)
        short = key
        for prefix in ICON_PREFIXES:
            short = short[len(prefix):] if short.startswith(prefix) else short
        for suffix in ICON_SUFFIXES:
            short = short[:-len(suffix)] if short.endswith(suffix) else short
        for candidate in (key, short):
            if candidate and candidate not in ICON_GENERIC and candidate not in found:
                found.append(candidate)
    for name in list(found):
        rest = name.split("-", 1)[1] if "-" in name else ""
        if len(rest) >= 4 and rest not in ICON_GENERIC and rest not in found:
            found.append(rest)
    return found


def squash(name: str) -> str:
    return name.replace("-", "")


class DashboardIcons:
    name = "dashboard-icons"
    base = "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons@main"

    def load(self, fetch: Callable[[str, int], bytes]) -> dict:
        tree = json.loads(fetch(f"{self.base}/tree.json", ICON_INDEX_MAX_BYTES))
        icons: dict[str, str] = {}
        for ext in reversed(ICON_FORMATS):
            for file in tree.get(ext) or []:
                icons[str(file).rsplit(".", 1)[0]] = ext
        aliases: dict[str, str] = {}
        try:
            meta = json.loads(fetch(f"{self.base}/metadata.json", ICON_INDEX_MAX_BYTES))
        except ICON_ERRORS:
            meta = {}
        for name, item in meta.items():
            for alias in (item or {}).get("aliases") or []:
                aliases.setdefault(icon_key(str(alias)), name)
        return {"icons": icons, "aliases": aliases}

    def url(self, name: str, ext: str) -> str:
        return f"{self.base}/{ext}/{name}.{ext}"


class SelfhstIcons:
    name = "selfhst-icons"
    base = "https://cdn.jsdelivr.net/gh/selfhst/icons@main"

    def load(self, fetch: Callable[[str, int], bytes]) -> dict:
        icons: dict[str, str] = {}
        aliases: dict[str, str] = {}
        for item in json.loads(fetch(f"{self.base}/index.json", ICON_INDEX_MAX_BYTES)):
            ref = str(item.get("Reference") or "")
            ext = next((e for e in ICON_FORMATS if str(item.get(e.upper()) or "").lower() == "yes"), "")
            if ref and ext:
                icons[ref] = ext
                aliases.setdefault(icon_key(str(item.get("Name") or "")), ref)
        return {"icons": icons, "aliases": aliases}

    def url(self, name: str, ext: str) -> str:
        return f"{self.base}/{ext}/{name}.{ext}"


ICON_PROVIDERS = (DashboardIcons(), SelfhstIcons())


class IconStore:
    def __init__(self, folder: Path, base: Path, index_days: int, providers: tuple = ICON_PROVIDERS):
        self.folder = folder
        self.base = base
        self.max_age = index_days * 86400
        self.providers = providers
        self._indexes: dict[str, dict] = {}
        self._matchers: dict[str, Callable[[str], str | None]] = {}

    def fetch(self, url: str, limit: int) -> bytes:
        with _http_open(url, REGISTRY_TIMEOUT) as r:
            data = r.read(limit + 1)
        if len(data) > limit:
            raise ValueError("file is too big")
        return data

    def index(self, provider) -> dict:
        if provider.name in self._indexes:
            return self._indexes[provider.name]
        file = self.folder / f"index-{provider.name}.json"
        data = None
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            fresh = time.time() - file.stat().st_mtime < self.max_age
        except (OSError, ValueError):
            fresh = False
        if not fresh or not isinstance(data, dict):
            try:
                data = provider.load(self.fetch)
                ensure_parent(file).write_text(json.dumps(data), encoding="utf-8")
            except ICON_ERRORS:
                data = data if isinstance(data, dict) else {}
        self._indexes[provider.name] = data
        return data

    def relative(self, file: Path) -> str:
        return os.path.relpath(file, self.base)

    def download(self, url: str, stem: str, ext: str = "") -> dict:
        existing = [self.folder / f"{stem}.{ext}"] if ext else sorted(self.folder.glob(f"{stem}.*"))
        existing = [f for f in existing if f.is_file() and f.suffix not in (".new", ".tmp")]
        if existing:
            return {"icon": self.relative(existing[0]), "icon_url": url}
        with _http_open(url, REGISTRY_TIMEOUT) as r:
            kind = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            data = r.read(ICON_MAX_BYTES + 1)
        if kind not in ICON_TYPES or not data or len(data) > ICON_MAX_BYTES:
            raise ValueError("not a usable picture")
        file = self.folder / f"{stem}.{ext or ICON_TYPES[kind]}"
        tmp = file.with_name(f"{file.name}.{os.getpid()}.new")
        ensure_parent(tmp).write_bytes(data)
        os.replace(tmp, file)
        return {"icon": self.relative(file), "icon_url": url}

    def matcher(self, provider) -> Callable[[str], str | None]:
        if provider.name not in self._matchers:
            index = self.index(provider)
            icons, aliases = index.get("icons") or {}, index.get("aliases") or {}
            squashed: dict[str, str] = {}
            for name in icons:
                squashed.setdefault(squash(name), name)
            for alias, name in aliases.items():
                if name in icons:
                    squashed.setdefault(squash(alias), name)
            self._matchers[provider.name] = lambda key: (
                key if key in icons else aliases.get(key) if aliases.get(key) in icons else squashed.get(squash(key)))
        return self._matchers[provider.name]

    def find(self, names: list[str]) -> dict:
        for name in names:
            for provider in self.providers:
                match = self.matcher(provider)(name)
                if not match:
                    continue
                first = self.index(provider)["icons"][match]
                for ext in dict.fromkeys((first, "png")):
                    try:
                        return self.download(provider.url(match, ext), match, ext)
                    except ICON_ERRORS:
                        continue
        return dict(NO_ICON)

    def named(self, value: str) -> dict:
        key = "url:" + value
        try:
            if value.startswith(("http://", "https://")):
                if self.missed(key, seconds=ICON_URL_RETRY_SECONDS):
                    return dict(NO_ICON)
                return self.download(value, "url-" + hashlib.sha1(value.encode()).hexdigest()[:12])
            return self.find(icon_names(value)) if value else dict(NO_ICON)
        except ICON_ERRORS:
            if value.startswith(("http://", "https://")):
                self.missed(key, mark=True)
            return dict(NO_ICON)

    def first_download(self, urls: list[str], source: str) -> dict | None:
        for url in urls:
            try:
                return dict(self.download(url, "x-" + hashlib.sha1(url.encode()).hexdigest()[:12]), icon_source=source)
            except ICON_ERRORS:
                continue
        return None

    def missed(self, key: str, mark: bool = False, seconds: float = 0) -> bool:
        file = self.folder / "misses.json"
        try:
            misses = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            misses = {}
        if not mark:
            return time.time() - float(misses.get(key) or 0) < (seconds or ICON_MISS_SECONDS)
        misses = {k: v for k, v in misses.items() if time.time() - float(v or 0) < ICON_MISS_SECONDS}
        misses[key] = time.time()
        try:
            ensure_parent(file).write_text(json.dumps(misses), encoding="utf-8")
        except OSError:
            pass
        return True

    def lookup(self, override: str, names: list[str], prior: dict, source_url: str = "",
               ref: "ImageRef | None" = None, site_url: str = "") -> dict:
        try:
            if override:
                found = self.named(override)
                if found["icon"]:
                    return dict(found, icon_source="auto")
            if prior.get("icon") and prior.get("icon_source") not in ("logo", "stack-file") \
                    and (self.base / str(prior["icon"])).is_file():
                return {"icon": str(prior["icon"]), "icon_url": str(prior.get("icon_url") or ""),
                        "icon_source": str(prior.get("icon_source") or "auto")}
            found = self.find(names)
            if found["icon"]:
                return dict(found, icon_source="auto")
            key = f"{ref.registry}/{ref.repo}" if ref else source_url
            if self.missed(key):
                return dict(NO_ICON)
            found = (self.first_download(repo_logo_urls(source_url), "repository")
                     or self.first_download(self.readme_pictures(source_url), "readme")
                     or self.first_download(repo_logo_urls(source_url, REPO_LOGO_FOLDERS, (".png", ".svg")), "repository")
                     or self.first_download(hub_logo_urls(ref), "docker-hub")
                     or self.first_download(favicon_urls(site_url or source_url), "website")
                     or self.first_download(owner_avatar_urls(source_url, ref), "owner"))
            if found:
                return found
            self.missed(key, mark=True)
            return dict(NO_ICON)
        except ICON_ERRORS:
            return dict(NO_ICON)

    def readme_pictures(self, source_url: str) -> list[str]:
        base = repo_raw_base(source_url)
        if not base:
            return []
        for name in ("README.md", "readme.md", "README.MD"):
            try:
                text = self.fetch(f"{base}/{name}", 512 * 1024).decode("utf-8", "replace")
            except ICON_ERRORS:
                continue
            for link in re.findall(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)|<img[^>]+src=[\"']([^\"']+)", text):
                url = next(part for part in link if part)
                if re.search(r"shields\.io|badge|travis|codecov|actions/workflows|\.gif(\?|$)", url, re.I):
                    continue
                return [url if url.startswith(("http://", "https://")) else f"{base}/{url.lstrip('./')}"]
            return []
        return []


ICONS: IconStore | None = None
LOGO_EXTENSIONS = (".png", ".svg", ".webp", ".jpg", ".jpeg")
SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")


def cached_logo(source: Path, key: str, base: Path) -> dict | None:
    target = LAYOUT.cache / "icons" / f"{SAFE_NAME.sub('_', key)}{source.suffix.lower()}"
    try:
        st = source.stat()
        if not (target.is_file() and target.stat().st_size == st.st_size and target.stat().st_mtime >= st.st_mtime):
            shutil.copyfile(source, ensure_parent(target).with_name(target.name + ".new"))
            os.replace(target.with_name(target.name + ".new"), target)
            for old in target.parent.glob(f"{target.stem}.*"):
                if old != target and old.suffix != ".new":
                    old.unlink(missing_ok=True)
    except OSError:
        return None
    return {"icon": os.path.relpath(target, base), "icon_url": "", "icon_source": "logo", "icon_file": source.name}


def logo_file(folder: Path, names: list[str]) -> Path | None:
    return next((folder / f"{name}{ext}" for name in names for ext in LOGO_EXTENSIONS
                 if name and (folder / f"{name}{ext}").is_file()), None)


def stack_logo(stack: Path, base: Path) -> dict | None:
    source = logo_file(stack, ["logo"])
    return cached_logo(source, f"stack-{stack.name}", base) if source else None


def stack_file_icons(stack: Path) -> dict:
    settings = stack_settings(stack)
    return settings.icons if settings.readable else {}


def configured_icon(stack: Path, value: str, base: Path) -> dict | None:
    value = value.strip()
    if not value:
        return None
    if not value.startswith(("http://", "https://")):
        file = (stack / value).resolve()
        if file.is_file() and file.suffix.lower() in LOGO_EXTENSIONS and file.is_relative_to(stack.resolve()):
            found = cached_logo(file, f"stack-{stack.name}-{file.stem}", base)
            return dict(found, icon_source="stack-file") if found else None
    if ICONS:
        found = ICONS.named(value)
    elif value.startswith(("http://", "https://")):
        found = {"icon": "", "icon_url": value}
    else:
        return None
    return dict(found, icon_source="stack-file") if found["icon"] or found["icon_url"] else None


def icon_setting(found: dict) -> str:
    if found.get("icon_source") == "logo":
        return str(found.get("icon_file") or "")
    return str(found.get("icon_url") or "")


AUTO_ICONS = "auto-icons.json"


def auto_icons() -> dict:
    try:
        data = json.loads((LAYOUT.state / AUTO_ICONS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def remember_auto_icons(stack: Path, stack_value: str, containers: dict[str, str]) -> None:
    data = auto_icons()
    entry = data.setdefault(str(stack), {"stack": "", "containers": {}})
    entry["stack"] = stack_value or entry.get("stack", "")
    entry.setdefault("containers", {}).update(containers)
    try:
        ensure_parent(LAYOUT.state / AUTO_ICONS).write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


def save_stack_icons(stack: Path, stack_value: str, containers: dict[str, str]) -> bool:
    current = stack_file_icons(stack)
    if not current:
        return False
    known = current.get("containers", {})
    new_stack = "" if current.get("stack") else stack_value
    new = {name: value for name, value in containers.items() if value and not known.get(name)}
    if not new_stack and not new:
        return False
    if not update_stack_file(stack, {"stack": current.get("stack") or new_stack, "containers": {**known, **new}}):
        return False
    remember_auto_icons(stack, new_stack, new)
    return True


def forget_auto_icons(stack: Path) -> int:
    written = auto_icons().get(str(stack)) or {}
    current = stack_file_icons(stack)
    if not current:
        return 0
    keep_stack = current.get("stack", "")
    if keep_stack and keep_stack == written.get("stack"):
        keep_stack = ""
    ours = written.get("containers") or {}
    keep = {n: v for n, v in current.get("containers", {}).items() if ours.get(n) != v}
    removed = (current.get("stack", "") != keep_stack) + len(current.get("containers", {})) - len(keep)
    if removed:
        update_stack_file(stack, {"stack": keep_stack, "containers": keep}, replace_icons=True)
    return removed


FETCHED_KEYS = ("images", "updates_available", "images_checked_at", "icon", "icon_url", "icon_source", "error_action")


def run_soft_reset(cfg: Config, stacks: list[Path], dry_run: bool) -> int:
    say("\n" + bold("SOFT RESET"))
    if dry_run:
        say(cyan(f"  {SYM['dry']} Dry run - would clear image checks, icons and error-action records "
                 f"of {len(stacks)} stack(s), the icon cache and the icons TugBoat wrote into TugBoat.stack"))
        return 0
    with file_lock(cfg.status_file.with_name(f".{cfg.status_file.name}.lock")):
        db = StatusDB(cfg.status_file)
        for entry in db.data["stacks"].values():
            if isinstance(entry, dict):
                for key in FETCHED_KEYS:
                    entry.pop(key, None)
                for c in entry.get("containers") or []:
                    for key in ("icon", "icon_url", "icon_source", "image_version", "latest_version", "update_available"):
                        c.pop(key, None) if isinstance(c, dict) else None
        db.data.pop("release_check", None)
        db.data["tugboat"] = tugboat_block(None)
        tmp = cfg.status_file.with_name(f".{cfg.status_file.name}.{os.getpid()}.tmp")
        try:
            ensure_parent(tmp).write_text(json.dumps(db.data, indent=2) + "\n", encoding="utf-8")
            os.chmod(tmp, STATUS_FILE_MODE)
            os.replace(tmp, cfg.status_file)
        except OSError as e:
            tmp.unlink(missing_ok=True)
            say_error(f"Could not write {cfg.status_file}: {e.strerror or e}")
            return 2
    removed = sum(forget_auto_icons(stack) for stack in stacks)
    shutil.rmtree(LAYOUT.cache / "icons", ignore_errors=True)
    (LAYOUT.state / AUTO_ICONS).unlink(missing_ok=True)
    (LAYOUT.state / "cron.checked").unlink(missing_ok=True)
    say(f"  {green(SYM['ok'])} Cleared image checks, icons and error-action records of {len(stacks)} stack(s)")
    say(f"  {green(SYM['ok'])} Emptied the icon cache; removed {removed} icon setting(s) TugBoat had written "
        f"into TugBoat.stack (ones you changed are kept)")
    say(dim("  The next health check finds everything again.") + "\n")
    return 0


def container_icons(stack: Path, containers: list[dict], images: list[dict], base: Path) -> list[dict]:
    settings = stack_file_icons(stack).get("containers", {})
    only_one = len(containers) == 1
    by_service = {s: i for i in images if isinstance(i, dict) for s in i.get("services") or []}
    out = []
    for c in containers:
        names = list(dict.fromkeys(n for n in (c.get("name"), c.get("service")) if n))
        found = container_logo(stack, names, only_one, base) or next(
            (f for f in (configured_icon(stack, settings.get(n, ""), base) for n in names) if f), None)
        image = by_service.get(c.get("service"), {})
        found = found or {k: image.get(k, "") for k in ("icon", "icon_url", "icon_source")}
        out.append(dict(c, icon=found.get("icon", ""), icon_url=found.get("icon_url", ""),
                        icon_source=found.get("icon_source", ""), icon_file=found.get("icon_file", ""),
                        **container_version(c, images, image)))
    return out


def container_version(c: dict, images: list[dict], fallback: dict) -> dict:
    use, image = None, fallback
    for entry in images:
        use = next((u for u in entry.get("in_use") or [] if isinstance(u, dict) and u.get("container") == c.get("name")),
                   None)
        if use:
            image = entry
            break
    version = str((use or {}).get("version") or image.get("local_version") or "")
    outdated = image.get("status") in IMAGE_OUTDATED or (use is not None and not use.get("current", True))
    return {"image_version": version, "update_available": bool(outdated),
            "latest_version": str(image.get("remote_version") or "") if outdated else version}


def container_logo(stack: Path, names: list[str], only_one: bool, base: Path) -> dict | None:
    source = logo_file(stack, [*names, *(["logo"] if only_one else [])])
    if source is None:
        return None
    key = f"stack-{stack.name}" if source.stem == "logo" else f"stack-{stack.name}-{source.stem}"
    return cached_logo(source, key, base)


SOURCE_REPO_RE = re.compile(r"^https://(github\.com|gitlab\.com)/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
REPO_LOGO_FOLDERS = (".github", "docs", "assets")
ICON_MISS_SECONDS = 86400
ICON_URL_RETRY_SECONDS = 3600


def repo_raw_base(source_url: str) -> str:
    match = SOURCE_REPO_RE.match(source_url.strip())
    if not match:
        return ""
    host, owner, repo = match.groups()
    return (f"https://raw.githubusercontent.com/{owner}/{repo}/HEAD" if host == "github.com"
            else f"https://gitlab.com/{owner}/{repo}/-/raw/HEAD")


def repo_logo_urls(source_url: str, folders: tuple = ("",), extensions: tuple = LOGO_EXTENSIONS) -> list[str]:
    base = repo_raw_base(source_url)
    return [f"{base}/{folder + '/' if folder else ''}logo{ext}" for folder in folders for ext in extensions] if base else []


def hub_logo_urls(ref: "ImageRef | None") -> list[str]:
    return [HUB_LOGO_URL.format(quote(ref.repo, safe=""))] if ref and ref.registry == DOCKER_HUB else []


def favicon_urls(site: str) -> list[str]:
    host = urlsplit(site.strip()).netloc.lower() if site.strip().startswith(("http://", "https://")) else ""
    if not host or host.endswith(("github.com", "gitlab.com", "docker.com", "docker.io", "ghcr.io", "quay.io")):
        return []
    return [f"https://{host}/favicon.ico"]


def owner_avatar_urls(source_url: str, ref: "ImageRef | None") -> list[str]:
    match = SOURCE_REPO_RE.match(source_url.strip())
    if match and match.group(1) == "github.com":
        return [f"https://github.com/{match.group(2)}.png"]
    if ref and ref.registry == "ghcr.io":
        return [f"https://github.com/{ref.repo.split('/')[0]}.png"]
    return []


def image_icon_names(image: str, entry: dict) -> list[str]:
    ref = parse_image_ref(image)
    repo = ref.repo.split("/") if ref else []
    return icon_names(*repo[-1:], *repo[-2:-1], *entry.get("names", []))


def first_service(stack: Path) -> str:
    for name in COMPOSE_FILES:
        try:
            lines = (stack / name).read_text(encoding="utf-8-sig").splitlines()
        except OSError:
            continue
        inside = False
        for line in lines:
            text = _strip_comment(line).rstrip()
            if not text.strip():
                continue
            if not text[0].isspace():
                inside = text.split(":")[0].strip() == "services"
            elif inside:
                match = re.match(r"""^\s+["']?([\w.-]+)["']?\s*:""", text)
                return match.group(1) if match else ""
        return ""
    return ""


def declared_images(stack: Path, containers: list[dict]) -> dict[str, dict]:
    found: dict[str, dict] = {}

    def add(image: str, service: str, built: bool, spec: dict | None = None) -> None:
        entry = found.setdefault(image, {"services": [], "built": False, "names": [], "icon": ""})
        if service and service not in entry["services"]:
            entry["services"].append(service)
        entry["built"] = entry["built"] or built
        labels = (spec or {}).get("labels")
        entry["icon"] = entry["icon"] or str((labels if isinstance(labels, dict) else {}).get(ICON_LABEL) or "")
        entry["names"] += [n for n in (service, str((spec or {}).get("container_name") or "")) if n]

    rc, out, _ = docker(["compose", "config", "--format", "json"], cwd=stack)
    try:
        services = json.loads(out).get("services") if rc == 0 else None
    except (ValueError, AttributeError):
        services = None
    if isinstance(services, dict):
        for name, spec in services.items():
            if isinstance(spec, dict) and spec.get("image"):
                add(str(spec["image"]), name, "build" in spec, spec)
        return found
    for c in containers:
        if c["image"]:
            add(c["image"], c["service"], False)
    return found


def running_image_ids(containers: list[dict]) -> dict[str, tuple[str, str]]:
    names = [c["name"] for c in containers if c["name"]]
    found: dict[str, tuple[str, str]] = {}
    if not names:
        return found
    _, out, _ = docker(["inspect", "--type", "container", "--format", "{{.Name}}\t{{.Config.Image}}\t{{.Image}}", *names])
    for line in out.splitlines():
        parts = line.strip().split("\t")
        if len(parts) == 3 and all(parts):
            found[parts[0].lstrip("/")] = (parts[1], parts[2])
    return found


def running_version(image_id: str, pulled_id: str, info: dict, ref: "ImageRef | None", cache: dict) -> str:
    if image_id == pulled_id or ref is None:
        return info["local_version"]
    if image_id not in cache:
        try:
            old = local_image(image_id)
        except RegistryError:
            old = None
        cache[image_id] = image_version(old.labels, old.env, ref) if old else ""
    return cache[image_id]


def check_images(stacks: list[Path], snaps: dict[str, dict], quiet: bool = False,
                 db: "StatusDB | None" = None, save_icons: bool | None = None) -> dict[str, dict]:
    busy = IS_TTY and not quiet
    prior = db.known_images() if db else {}
    if busy:
        write(f"  {cyan(SPINNER[0])} {dim('Checking registries for new images...')}")

    def gather(stack: Path) -> tuple[dict[str, dict], dict[str, tuple[str, str]]]:
        containers = snaps.get(stack.name, {}).get("containers") or []
        declared = declared_images(stack, containers)
        for entry in declared.values():
            entry["names"] += [c["name"] for c in containers if c["service"] in entry["services"] and c["name"]]
        return declared, running_image_ids(containers)

    with ThreadPoolExecutor(max_workers=8) as pool:
        gathered = dict(zip((s.name for s in stacks), pool.map(gather, stacks)))
        wanted: dict[str, bool] = {}
        for declared, _ in gathered.values():
            for image, entry in declared.items():
                wanted[image] = wanted.get(image, False) or entry["built"]
        checked = dict(zip(wanted, pool.map(
            lambda image: inspect_image(image, wanted[image], prior.get(image)), wanted)))
    if busy:
        write("\r\033[K")

    result: dict[str, dict] = {}
    paths = {stack.name: stack for stack in stacks}
    base = db.path.parent if db else LAYOUT.data
    versions: dict[str, str] = {}
    for name, (declared, running) in gathered.items():
        in_use: dict[str, set[str]] = {}
        for image, image_id in running.values():
            in_use.setdefault(image, set()).add(image_id)
        images = []
        for image, entry in sorted(declared.items()):
            info = dict(checked[image], image=image, services=sorted(entry["services"]))
            image_id = info.pop("id")
            if info["status"] == "up_to_date" and in_use.get(image, set()) - {image_id}:
                info.update(status="update_available", detail="new image is pulled, containers still run the old one")
            ref = parse_image_ref(image)
            info["in_use"] = [{"container": c, "version": running_version(iid, image_id, info, ref, versions),
                               "current": iid == image_id} for c, (img, iid) in sorted(running.items()) if img == image]
            info.update(NO_ICON, icon_source="")
            names = list(dict.fromkeys(entry["names"]))
            found = container_logo(paths[name], names, sum(len(e["services"]) for e in declared.values()) == 1, base)
            if not found:
                settings = stack_file_icons(paths[name]).get("containers", {})
                found = next((f for f in (configured_icon(paths[name], settings.get(n, ""), base) for n in names) if f),
                             None)
            if not found and ICONS:
                found = ICONS.lookup(entry["icon"] or info["label_icon"], image_icon_names(image, entry),
                                     prior.get(image) or {}, info["source_url"], parse_image_ref(image),
                                     info.get("site_url", ""))
            info.update({k: v for k, v in (found or {}).items() if k in ("icon", "icon_url", "icon_source", "icon_file")})
            images.append({k: info[k] for k in ("image", "services", "status", "local_version", "remote_version",
                                                "local_release_date", "remote_release_date",
                                                "local_digest", "remote_digest", "source_url", "icon", "icon_url",
                                                "icon_source", "detail", "in_use")})
        first = first_service(paths[name]) or min((s for i in images for s in i["services"]), default="")
        containers = container_icons(paths[name], snaps.get(name, {}).get("containers") or [], images, base)
        first_icon = next((c for c in containers if c.get("service") == first), None) or next(
            (i for i in images if first in i["services"]), {})
        stack_icon = (stack_logo(paths[name], base)
                      or configured_icon(paths[name], stack_file_icons(paths[name]).get("stack", ""), base)
                      or {k: first_icon.get(k, "") for k in (*NO_ICON, "icon_source", "icon_file")})
        if save_icons if save_icons is not None else db is not None:
            by_service = {s: i for i in images for s in i["services"]}
            found = {(c["name"] or c["service"]): icon_setting(c if c.get("icon_source") == "logo" else
                                                               by_service.get(c["service"], c))
                     for c in containers if c.get("name") or c.get("service")}
            if not containers:
                found = {s: icon_setting(i) for i in images for s in i["services"]}
            save_stack_icons(paths[name], icon_setting(stack_icon), found)
        result[name] = {
            "images": images,
            "updates_available": sum(i["status"] in IMAGE_OUTDATED for i in images),
            "images_checked_at": now_iso(),
            **{k: stack_icon.get(k, "") for k in (*NO_ICON, "icon_source")},
        }
    return result


def fmt_updates(count: int) -> str:
    return f"{count} image update{'s' if count != 1 else ''}"


def print_image_report(stacks: list[Path], images: dict[str, dict]) -> None:
    rows = [(s.name, i) for s in stacks for i in images.get(s.name, {}).get("images", [])]
    outdated = [(n, i) for n, i in rows if i["status"] in IMAGE_OUTDATED]
    unknown = [(n, i) for n, i in rows if i["status"] == "unknown"]
    width = max((len(n) for n, _ in outdated + unknown), default=0)
    iwidth = max((len(i["image"]) for _, i in outdated + unknown), default=0)
    if outdated:
        rule(f"Image updates ({len(outdated)})")
        for name, i in outdated:
            old, new = i.get("local_version"), i.get("remote_version")
            if not (old and new and old != new):
                old, new = i["local_digest"][7:19], i["remote_digest"][7:19]
            note = i["detail"] or f"{old} {SYM['arrow']} {new}"
            say(f"  {yellow(SYM['up'])} {name:<{width}}  {i['image']:<{iwidth}}  {dim(note)}")
    if unknown:
        rule(f"Images not checked ({len(unknown)})")
        for name, i in unknown:
            say(f"  {yellow(SYM['warn'])} {name:<{width}}  {i['image']:<{iwidth}}  {dim(i['detail'])}")
    if rows and not outdated and not unknown:
        say("\n  " + green(f"{SYM['ok']} All {len(rows)} image(s) are up to date"))


@contextmanager
def file_lock(path: Path, shared: bool = False):
    try:
        handle = open(ensure_parent(path), "ab")
    except OSError:
        yield
        return
    try:
        fcntl.flock(handle, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        handle.close()


STATUS_FILE_MODE = 0o644


def tugboat_block(check: object) -> dict:
    check = check if isinstance(check, dict) else {}
    latest = str(check.get("latest") or "")
    newer = bool(latest) and parse_version(latest) > parse_version(__version__)
    return {"version": __version__, "update_available": newer, "latest_version": latest,
            "release_url": str(check.get("url") or "") if newer else "",
            "release_date": str(check.get("published") or "") if newer else "",
            "checked_at": str(check.get("checked_at") or ""), "check_error": str(check.get("error") or "")}


class StatusDB:

    HEALTH_KEYS = ("health", "summary", "problems", "checked_at", "containers")

    def __init__(self, path: Path):
        self.path = path
        self.data = self._load(warn=True)
        self.written_by = self.data.get("tugboat_version")
        self._changes: dict[str, dict] = {}
        self._top: dict = {}
        self._known: set[str] | None = None
        self._lock = threading.Lock()

    def _load(self, warn: bool) -> dict:
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            loaded = None
        except ValueError:
            loaded = None
            broken = self.path.with_name(self.path.name + ".broken")
            if warn:
                say(yellow(f"{self.path.name} is not valid JSON - starting fresh (old file kept as {broken.name})"))
            try:
                self.path.replace(broken)
            except OSError:
                pass
        except OSError as e:
            loaded = None
            if warn:
                say(yellow(f"{self.path.name} could not be read ({e.strerror or e}) - starting fresh"))
        if isinstance(loaded, dict) and isinstance(loaded.get("stacks"), dict):
            return loaded
        return {"stacks": {}}

    def stack(self, name: str) -> dict:
        entry = self.data["stacks"].get(name)
        return entry if isinstance(entry, dict) else {}

    def _set(self, name: str, values: dict) -> None:
        if not isinstance(self.data["stacks"].get(name), dict):
            self.data["stacks"][name] = {}
        self.data["stacks"][name].update(values)
        self._changes.setdefault(name, {}).update(values)

    def known_images(self) -> dict[str, dict]:
        known: dict[str, dict] = {}
        for entry in self.data["stacks"].values():
            images = entry.get("images") if isinstance(entry, dict) else None
            for image in images if isinstance(images, list) else []:
                if isinstance(image, dict) and image.get("image"):
                    known[str(image["image"])] = image
        return known

    def set_top(self, key: str, value: object) -> None:
        self.data[key] = value
        self._top[key] = value

    def set_health(self, name: str, snapshot: dict, path: Path | None = None) -> None:
        values = {k: snapshot[k] for k in self.HEALTH_KEYS}
        if path is not None:
            values["path"] = str(path)
            images = self.stack(name).get("images")
            values["containers"] = [{k: v for k, v in c.items() if k != "icon_file"} for c in container_icons(
                path, snapshot["containers"], images if isinstance(images, list) else [], self.path.parent)]
        self._set(name, values)

    def set_images(self, name: str, images: dict) -> None:
        keys = ("images", "updates_available", "images_checked_at", "icon", "icon_url", "icon_source")
        images = dict(images, images=[{k: v for k, v in i.items() if k != "icon_file"} for i in images.get("images", [])])
        self._set(name, {k: images[k] for k in keys if k in images})

    def set_icon(self, name: str, icon: dict) -> None:
        self._set(name, icon)

    def set_error_action(self, name: str, record: dict) -> None:
        self._set(name, {"error_action": record})

    def set_action(self, res: StackResult, action: str) -> None:
        values: dict = {"last_action": {
            "action": action,
            "ok": res.ok,
            "result": res.status,
            "at": now_iso(),
            "duration_s": round(res.seconds, 1),
            "errors": [f"{e.step}: {e.message}" for e in res.errors],
            "warnings": [f"{w.step}: {w.message}" for w in res.warnings],
        }}
        if res.backup:
            values["last_backup"] = res.backup
        if action == "update" and res.ok:
            values["last_update"] = now_iso()
        self._set(res.name, values)

    def set_last_backup(self, name: str, folder: str) -> None:
        self._set(name, {"last_backup": folder})

    def forget_missing(self, existing: list[Path]) -> None:
        self._known = {s.name for s in existing}
        for name in [n for n in self.data["stacks"] if n not in self._known]:
            del self.data["stacks"][name]

    def save(self) -> None:
        with self._lock, file_lock(self.path.with_name(f".{self.path.name}.lock")):
            self._save()

    def _save(self) -> None:
        data = self._load(warn=False)
        for name, values in self._changes.items():
            if not isinstance(data["stacks"].get(name), dict):
                data["stacks"][name] = {}
            entry = data["stacks"][name]
            if "checked_at" in values and newer(entry.get("checked_at"), values["checked_at"]):
                values = {k: v for k, v in values.items() if k not in self.HEALTH_KEYS}
            entry.update(values)
        stacks = {n: e for n, e in data["stacks"].items()
                  if isinstance(e, dict) and (self._known is None or n in self._known)}
        data["stacks"] = dict(sorted(stacks.items(), key=lambda kv: kv[0].lower()))
        summary: dict[str, int] = {"stacks": len(stacks)}
        for entry in stacks.values():
            if entry.get("health"):
                summary[entry["health"]] = summary.get(entry["health"], 0) + 1
        summary["updates_available"] = sum(e.get("updates_available") or 0 for e in stacks.values())
        data["summary"] = summary
        data.update(self._top)
        data["tugboat_version"] = __version__
        data["tugboat"] = tugboat_block(data.get("release_check"))
        data["written_at"] = now_iso()
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            ensure_parent(tmp).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            os.chmod(tmp, STATUS_FILE_MODE)
            os.replace(tmp, self.path)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise
        self.data = data
        self._changes = {}
        self._top = {}


HEALTH_STYLE = {
    "healthy":   ("ok", green),
    "starting":  ("warn", yellow),
    "stopped":   ("skip", dim),
    "unhealthy": ("fail", red),
    "unknown":   ("fail", red),
}


PS_FORMAT = "\t".join((
    "{{.Names}}", "{{.State}}", "{{.Status}}", "{{.Image}}", '{{.Label "com.docker.compose.project"}}',
    '{{.Label "com.docker.compose.service"}}', '{{.Label "com.docker.compose.project.working_dir"}}'))
HEALTH_IN_STATUS_RE = re.compile(r"\((healthy|unhealthy|health: starting)\)")
EXIT_IN_STATUS_RE = re.compile(r"^Exited \((-?\d+)\)")


def compose_project_name(folder: str) -> str:
    return re.sub(r"[^a-z0-9_-]", "", folder.lower())


def all_compose_containers() -> list[dict] | None:
    rc, out, _ = docker(["ps", "--all", "--no-trunc", "--filter", "label=com.docker.compose.project",
                         "--format", PS_FORMAT])
    if rc != 0:
        return None
    found = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) != 7:
            continue
        name, state, status, image, project, service, workdir = parts
        health = HEALTH_IN_STATUS_RE.search(status)
        exit_code = EXIT_IN_STATUS_RE.match(status)
        found.append({"name": name.split(",")[0], "service": service, "state": state.lower(),
                      "health": (health.group(1).replace("health: ", "") if health else ""),
                      "exit_code": int(exit_code.group(1)) if exit_code else (0 if state != "exited" else None),
                      "image": image, "status": status, "error": "", "_project": project, "_workdir": workdir})
    return found


def group_by_stack(stacks: list[Path], containers: list[dict]) -> dict[str, list[dict]]:
    by_dir: dict[str, list[dict]] = {}
    by_project: dict[str, list[dict]] = {}
    for c in containers:
        if c["_workdir"]:
            by_dir.setdefault(os.path.realpath(c["_workdir"]), []).append(c)
        by_project.setdefault(c["_project"], []).append(c)
    grouped = {}
    for stack in stacks:
        found = by_dir.get(os.path.realpath(stack)) or [
            c for c in by_project.get(compose_project_name(stack.name), []) if not c["_workdir"]
            or not os.path.isdir(c["_workdir"])]
        grouped[stack.name] = sorted(({k: v for k, v in c.items() if not k.startswith("_")} for c in found),
                                     key=lambda c: c["name"])
    return grouped


def snapshot(containers: list[dict]) -> dict:
    add_errors(containers)
    health, summary, problems = summarize_health(containers)
    return {"health": health, "summary": summary, "problems": problems,
            "containers": containers, "checked_at": now_iso()}


def check_all(stacks: list[Path], fallback: bool = True) -> dict[str, dict]:
    if IS_TTY:
        write(f"  {cyan(SPINNER[0])} {dim(f'Checking {len(stacks)} stack(s)...')}")
    containers = all_compose_containers()
    grouped = group_by_stack(stacks, containers) if containers is not None else {}
    snaps = {name: snapshot(found) for name, found in grouped.items() if found}
    rest = [s for s in stacks if s.name not in snaps] if fallback else []
    if rest:
        with ThreadPoolExecutor(max_workers=min(8, len(rest))) as pool:
            snaps.update(zip((s.name for s in rest), pool.map(check_health, rest)))
    if IS_TTY:
        write("\r\033[K")
    return {s.name: snaps[s.name] for s in stacks if s.name in snaps}


def fmt_age(seconds: float) -> str:
    if seconds < 90:
        return "just now"
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit} ago"
    return ""


def fmt_ago(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        seconds = (datetime.now().astimezone() - datetime.fromisoformat(iso)).total_seconds()
    except ValueError:
        return ""
    return fmt_age(seconds)


def print_health_table(stacks: list[Path], snaps: dict[str, dict], db: StatusDB | None,
                       images: dict[str, dict] | None = None) -> None:
    width = max(len(s.name) for s in stacks)
    swidth = max(len(snaps[s.name]["summary"]) for s in stacks)
    for stack in stacks:
        snap = snaps[stack.name]
        sym, style = HEALTH_STYLE[snap["health"]]
        health = f"{snap['health']:<10}"
        summary = f"{snap['summary']:<{swidth}}"
        extra = []
        last = db.stack(stack.name).get("last_update") if db else None
        if last:
            extra.append(dim(f"updated {fmt_ago(last)}"))
        known = images.get(stack.name, {}) if images is not None else db.stack(stack.name) if db else {}
        if known.get("updates_available"):
            extra.append(yellow(f"{SYM['up']} {fmt_updates(known['updates_available'])}"))
        if snap["problems"]:
            more = f" (+{len(snap['problems']) - 1} more)" if len(snap["problems"]) > 1 else ""
            first = snap["problems"][0]
            extra.append(style((first if len(first) <= 70 else first[:67] + "...") + more))
        tail = dim("  ·  ").join(extra)
        say(f"  {style(SYM[sym])} {stack.name:<{width}}  {style(health)} {dim(summary)}  {tail}".rstrip())


def show_overview(stacks: list[Path], db: StatusDB | None) -> dict[str, dict]:
    snaps = check_all(stacks)
    counts: dict[str, int] = {}
    for snap in snaps.values():
        counts[snap["health"]] = counts.get(snap["health"], 0) + 1
    order = ("healthy", "starting", "unhealthy", "unknown", "stopped")
    parts = [HEALTH_STYLE[h][1](f"{counts[h]} {h}") for h in order if counts.get(h)]
    rule("Stacks")
    print_health_table(stacks, snaps, db)
    say("\n  " + dim(" · ").join(parts))
    if db:
        for stack in stacks:
            db.set_health(stack.name, snaps[stack.name], stack)
        try:
            db.save()
        except OSError:
            pass
    return snaps


def run_healthcheck(selected: list[Path], db: StatusDB | None, image_check: bool,
                    image_max_age: float = 0) -> int:
    say("\n" + dim(" · ").join([bold("HEALTH CHECK"),
                                f"{len(selected)} stack{'s' if len(selected) > 1 else ''}",
                                datetime.now().strftime("%Y-%m-%d %H:%M")]))
    rule("Stacks")
    snaps = check_all(selected)
    images: dict[str, dict] | None = None
    checked: dict[str, dict] = {}
    if image_check:
        same_version = bool(db) and db.written_by == __version__
        images = {s.name: db.stack(s.name) for s in selected
                  if same_version and is_fresh(db.stack(s.name).get("images_checked_at"), image_max_age)}
        due = [s for s in selected if s.name not in images]
        if due:
            checked = check_images(due, snaps, db=db)
            images.update(checked)
    print_health_table(selected, snaps, db, images)
    bad = [(s.name, snaps[s.name]) for s in selected if snaps[s.name]["problems"]]
    if db:
        for stack in selected:
            db.set_health(stack.name, snaps[stack.name], stack)
        for stack in selected:
            logo = stack_logo(stack, db.path.parent)
            if logo and logo["icon"] != db.stack(stack.name).get("icon"):
                db.set_icon(stack.name, logo)
        for name, found in checked.items():
            db.set_images(name, found)

    if bad:
        rule(f"Problems ({len(bad)})")
        for name, snap in bad:
            say(f"\n  {red(SYM['fail'])} {bold(name)}")
            for p in snap["problems"]:
                say(f"      {p}")
    if images is not None:
        print_image_report(selected, images)
        ages = [age_seconds(images[s.name].get("images_checked_at")) or 0 for s in selected]
        if not checked and ages:
            say("\n" + dim(f"  Image versions from {fmt_time(max(ages))} ago - checked again when older than "
                           f"{fmt_time(image_max_age)} (--check-images to check now)"))
    code = 1 if bad else 0
    if db:
        try:
            db.save()
            say("\n" + dim(f"Status written to {db.path}"))
        except OSError as e:
            say()
            say_error(f"Could not write {db.path}: {e.strerror or e}")
            code = code or 2
    say()
    return code


def _fail(res: StackResult, step: str, out: StepOutcome, status: str) -> StackResult:
    res.ok = False
    res.status = status
    res.errors.append(Issue(res.name, step, out.note, out.details, out.output))
    return res


COMPOSE_PROJECT_LABEL = "com.docker.compose.project"
COMPOSE_CREATE = "docker compose up -d --pull missing"
UPDATE_CMD = "docker compose pull && docker compose up -d --remove-orphans"
COMPOSE_REMOVE = "docker compose down --remove-orphans"
STOP_DRY = "would stop each running container with: docker container stop <name>"
OLD_CONTAINERS_DRY = "would remove containers from outside the stack that use the same names"
START_DRY = ("would start each stopped container with: docker container start <name>, and create "
             f"missing ones with: {COMPOSE_CREATE} --force-recreate --no-deps <service>")


def name_conflicts(stack: Path) -> tuple[list[dict], list[str]]:
    rc, out, _ = docker(["compose", "config", "--format", "json"], cwd=stack)
    try:
        config = json.loads(out) if rc == 0 else None
    except ValueError:
        config = None
    if not isinstance(config, dict) or not isinstance(config.get("services"), dict):
        return [], []
    project = str(config.get("name") or "")
    wanted = sorted({str(spec["container_name"]) for spec in config["services"].values()
                     if isinstance(spec, dict) and spec.get("container_name")})
    if not wanted:
        return [], []
    _, out, _ = docker(["inspect", "--type", "container", *wanted])
    try:
        found = json.loads(out)
    except ValueError:
        found = []
    remove: list[dict] = []
    blocked: list[str] = []
    for c in found if isinstance(found, list) else []:
        if not isinstance(c, dict):
            continue
        name = str(c.get("Name") or "").lstrip("/")
        if name not in wanted:
            continue
        labels = (c.get("Config") or {}).get("Labels") or {}
        owner = str(labels.get(COMPOSE_PROJECT_LABEL) or "")
        running = bool((c.get("State") or {}).get("Running"))
        if owner and owner != project:
            blocked.append(f"{name} belongs to the compose project '{owner}'")
        elif not owner:
            remove.append({"name": name, "running": running})
    return remove, blocked


def clear_work(remove: list[dict], blocked: list[str]) -> StepWork:
    def work(emit: Callable[[str], None]) -> tuple[bool, str, list[str]]:
        if blocked:
            return False, "container name used by another stack", blocked
        for c in remove:
            if cancelled():
                return False, "cancelled", []
            if c["running"]:
                emit(f"stopping {c['name']}")
                rc, _, err = docker(["stop", c["name"]], timeout=120)
                if rc != 0:
                    return False, f"could not stop {c['name']}", [_last_line(err, "no error message")]
            emit(f"removing {c['name']}")
            rc, _, err = docker(["rm", c["name"]], timeout=60)
            if rc != 0:
                return False, f"could not remove {c['name']}", [_last_line(err, "no error message")]
        return True, "removed " + ", ".join(c["name"] for c in remove), []
    return work


def clear_old_containers(stack: Path, ui: Runner) -> StepOutcome | None:
    remove, blocked = name_conflicts(stack)
    if not (remove or blocked):
        return None
    return ui.step("Old containers", clear_work(remove, blocked))


def compose_order(stack: Path) -> list[str] | None:
    rc, out, _ = docker(["compose", "config", "--format", "json"], cwd=stack)
    try:
        services = json.loads(out).get("services") if rc == 0 else None
    except (ValueError, AttributeError):
        services = None
    if not isinstance(services, dict):
        return None
    needs = {}
    for name, spec in services.items():
        wanted = spec.get("depends_on") if isinstance(spec, dict) else None
        needs[name] = sorted(wanted) if isinstance(wanted, (list, dict)) else []
    order: list[str] = []
    pending = sorted(needs)
    while pending:
        ready = [name for name in pending if all(d in order or d not in needs for d in needs[name])]
        chosen = (ready or pending)[0]
        order.append(chosen)
        pending.remove(chosen)
    return order


def in_order(containers: list[dict], order: list[str] | None, reverse: bool = False) -> list[dict]:
    rank = {name: i for i, name in enumerate(order or [])}
    return sorted(containers, key=lambda c: (rank.get(c["service"], len(rank)), c["name"]), reverse=reverse)


def container_cmd(verb: str, names: list[str]) -> str:
    steps = "; ".join(f"docker container {verb} {shlex.quote(name)} || rc=1" for name in names)
    return f"rc=0; {steps}; exit $rc"


def unreadable(ui: Runner, label: str, err: str) -> StepOutcome:
    note = f"could not read the stack: {err}"
    ui._line("fail", label, None, red(note))
    return StepOutcome(False, False, note, [], [], 0.0)


def stop_containers(stack: Path, cfg: Config, ui: Runner) -> StepOutcome:
    containers, err = compose_ps(stack)
    if containers is None:
        return unreadable(ui, "Stop", err)
    active = [c for c in containers if c["name"] and c["state"] in ("running", "restarting", "paused")]
    if not active:
        ui.skip("Stop", "no running containers")
        return StepOutcome(True, False, "", [], [], 0.0)
    names = [c["name"] for c in in_order(active, compose_order(stack), reverse=True)]
    return ui.step("Stop", command_work(container_cmd("stop", names), stack), timeout=cfg.command_timeout)


def create_cmd(services: list[str]) -> str:
    if not services:
        return COMPOSE_CREATE
    return f"{COMPOSE_CREATE} --force-recreate --no-deps " + " ".join(shlex.quote(name) for name in services)


def start_containers(stack: Path, cfg: Config, ui: Runner, res: StackResult | None = None,
                     backup: bool = False) -> tuple[str, StepOutcome] | None:
    def before_create() -> StepOutcome | None:
        if not backup or res is None or res.backup:
            return None
        out = take_backup(stack, cfg, ui, res)
        return None if out.ok else out

    old = clear_old_containers(stack, ui)
    if old and not old.ok:
        return "Old containers", old
    containers, err = compose_ps(stack)
    if containers is None:
        return "Start", unreadable(ui, "Start", err)
    declared = compose_order(stack)
    if not containers and declared is None:
        failed = before_create()
        if failed:
            return "Backup", failed
        out = ui.step("Create", command_work(create_cmd([]), stack), timeout=cfg.command_timeout)
        return None if out.ok else ("Create", out)
    existing = {c["service"] for c in containers}
    redo = {name for name in declared or [] if name not in existing}
    redo |= {c["service"] for c in containers if c["state"] == "dead" and c["service"]}
    to_start = [c for c in in_order(containers, declared) if c["name"] and c["state"] in ("exited", "created")]
    started: StepOutcome | None = None
    if to_start:
        command = container_cmd("start", [c["name"] for c in to_start])
        started = ui.step("Start", command_work(command, stack), timeout=cfg.command_timeout)
        if not started.ok:
            after = compose_ps(stack)[0] or []
            redo |= {c["service"] for c in after if c["service"] and c["state"] != "running"}
    if redo:
        failed = before_create()
        if failed:
            return "Backup", failed
        names = [name for name in declared or sorted(redo) if name in redo]
        out = ui.step("Create", command_work(create_cmd(names), stack), timeout=cfg.command_timeout)
        if not out.ok:
            return "Create", out
    elif started is not None and not started.ok:
        return "Start", started
    return None


CREATE_BACKUP_DRY = "would back up the stack folder (and its named volumes) first if containers have to be created"


def start_stack(stack: Path, cfg: Config, ui: Runner, skip_backup: bool = False) -> StackResult:
    res = StackResult(stack.name)
    backup = wants_backup(stack, cfg, skip_backup)
    if ui.dry_run:
        if backup:
            ui.dry("Backup", CREATE_BACKUP_DRY)
        ui.dry("Old containers", OLD_CONTAINERS_DRY)
        ui.dry("Start", START_DRY)
        ui.dry("Health check", f"would wait up to {cfg.health_wait}s for healthy containers")
        res.status = "would start"
        return res
    failed = start_containers(stack, cfg, ui, res, backup)
    if failed:
        return _fail(res, failed[0], failed[1], "start failed")
    out = ui.step("Health check", health_work(stack, cfg, res))
    if out.warn:
        res.warnings.append(Issue(res.name, "Health check", out.note, out.details, out.output))
    elif not out.ok:
        return _fail(res, "Health check", out, "started but unhealthy")
    res.status = "started"
    return res


def stop_stack(stack: Path, cfg: Config, ui: Runner) -> StackResult:
    res = StackResult(stack.name)
    if ui.dry_run:
        ui.dry("Stop", STOP_DRY)
        res.status = "would stop"
        return res
    out = stop_containers(stack, cfg, ui)
    if not out.ok:
        return _fail(res, "Stop", out, "stop failed")
    res.status = "stopped"
    return res


def remove_stack(stack: Path, cfg: Config, ui: Runner) -> StackResult:
    res = StackResult(stack.name)
    if ui.dry_run:
        ui.dry("Remove", f"would run: {COMPOSE_REMOVE}")
        res.status = "would remove"
        return res
    out = ui.step("Remove", command_work(COMPOSE_REMOVE, stack), timeout=cfg.command_timeout)
    if not out.ok:
        return _fail(res, "Remove", out, "remove failed")
    res.status = "removed"
    return res


def restart_stack(stack: Path, cfg: Config, ui: Runner, skip_backup: bool = False) -> StackResult:
    res = StackResult(stack.name)
    backup = wants_backup(stack, cfg, skip_backup)
    if ui.dry_run:
        ui.dry("Stop", STOP_DRY)
        if backup:
            ui.dry("Backup", CREATE_BACKUP_DRY)
        ui.dry("Old containers", OLD_CONTAINERS_DRY)
        ui.dry("Start", START_DRY)
        ui.dry("Health check", f"would wait up to {cfg.health_wait}s for healthy containers")
        res.status = "would restart"
        return res
    out = stop_containers(stack, cfg, ui)
    if not out.ok:
        return _fail(res, "Stop", out, "stop failed, left as is")
    failed = start_containers(stack, cfg, ui, res, backup)
    if failed:
        return _fail(res, failed[0], failed[1], "start failed - stack is stopped")
    out = ui.step("Health check", health_work(stack, cfg, res))
    if out.warn:
        res.warnings.append(Issue(res.name, "Health check", out.note, out.details, out.output))
    elif not out.ok:
        return _fail(res, "Health check", out, "restarted but unhealthy")
    res.status = "restarted"
    return res


def _restart_old(stack: Path, cfg: Config, ui: Runner, res: StackResult, what: str) -> StackResult:
    failed = start_containers(stack, cfg, ui)
    if failed is None:
        res.status = f"{what} failed, old version restarted"
    else:
        _fail(res, "Restart old version", failed[1], f"{what} AND restart failed - stack is DOWN")
    return res


def ask_for_backup(stack: Path, backups: list[tuple[datetime, Path]]) -> Path | None:
    picked = choose(f"Backups of {stack.name}", [
        *(Choice(folder, when.strftime("%Y-%m-%d %H:%M"), dim(fmt_age((datetime.now() - when).total_seconds())))
          for when, folder in backups), Choice(None, "Quit", key="q")])
    return picked[0] if picked else None


def clear_folder(folder: Path, root: Path, excludes: list[str]) -> None:
    for entry in folder.iterdir():
        if cancelled():
            raise InterruptedError("cancelled")
        rel = entry.relative_to(root).as_posix()
        if excludes and excluded(rel, excludes):
            continue
        if entry.is_symlink() or not entry.is_dir():
            entry.unlink()
        elif excludes:
            clear_folder(entry, root, excludes)
            try:
                entry.rmdir()
            except OSError:
                pass
        else:
            shutil.rmtree(entry)


def restore_work(stack: Path, backup: Path, excludes: list[str] | None = None) -> StepWork:
    def work(emit: Callable[[str], None]) -> tuple[bool, str, list[str]]:
        keep = excludes or []

        def ignore(folder: str, names: list[str]) -> list[str]:
            rel = os.path.relpath(folder, backup)
            out = [n for n in names if rel == "." and n == VOLUME_DIR]
            return out + ([n for n in names if excluded(n if rel == "." else f"{rel}/{n}", keep)] if keep else [])
        try:
            emit(f"clearing {stack}" + (" (keeping backup_exclude)" if keep else ""))
            clear_folder(stack, stack, keep)
            emit(f"copying {backup} -> {stack}")
            shutil.copytree(backup, stack, symlinks=True, copy_function=_copy_file, dirs_exist_ok=True, ignore=ignore)
            _copy_dir_owners(backup, stack)
            return True, f"{SYM['arrow']} {backup.name}", []
        except shutil.Error as e:
            failures = e.args[0] if e.args and isinstance(e.args[0], list) else []
            details = [f"{src}: {str(reason).split(']')[-1].split(':')[0].strip()}"
                       for src, _, reason in failures[:10]]
            if len(failures) > 10:
                details.append(f"... and {len(failures) - 10} more")
            note = "cancelled" if cancelled() else f"{len(failures)} file(s) could not be restored"
            return False, note, details
        except OSError as e:
            return False, str(e), []
    return work


def rollback_stack(stack: Path, cfg: Config, backup: Path, safety_backup: bool, ui: Runner) -> StackResult:
    res = StackResult(stack.name)
    if backup_inside_stack(stack, cfg):
        note = f"backup_path {cfg.backup_root(stack.name)} is inside the stack folder"
        ui._line("fail", "Rollback", None, red(note))
        res.ok, res.status = False, "not rolled back"
        res.errors.append(Issue(res.name, "Rollback", note, ["Change backup_path in TugBoat.conf."]))
        return res
    if ui.dry_run:
        ui.dry("Stop", STOP_DRY)
        if safety_backup:
            ui.dry("Safety backup", f"would copy the current state to {cfg.backup_root(stack.name)}/<timestamp>")
        else:
            ui.skip("Safety backup", "skipped")
        ui.dry("Restore", f"would replace the stack folder with {backup}")
        names = [v["name"] for v in backup_volumes_of(backup)]
        if names and not cfg.no_volumes:
            ui.dry("Restore volumes", f"would empty and refill: {', '.join(names)}")
        ui.dry("Old containers", OLD_CONTAINERS_DRY)
        ui.dry("Recreate", f"would run: {COMPOSE_CREATE} --force-recreate --remove-orphans")
        ui.dry("Health check", f"would wait up to {cfg.health_wait}s for healthy containers")
        res.status = "would roll back"
        return res

    out = stop_containers(stack, cfg, ui)
    if not out.ok:
        return _fail(res, "Stop", out, "stop failed, left as is")

    replacing = [] if cfg.no_volumes else backup_volumes_of(backup)
    if safety_backup:
        out = take_backup(stack, cfg, ui, res, "Safety backup", prune=False, replacing=replacing)
        if not out.ok:
            _fail(res, "Safety backup", out, "backup failed")
            return _restart_old(stack, cfg, ui, res, "rollback")
    else:
        ui.skip("Safety backup", "skipped")

    kept = f" - the state before the rollback is in {res.backup}" if res.backup else ""
    out = ui.step("Restore", restore_work(stack, backup, backup_excludes(stack, cfg)))
    if not out.ok:
        return _fail(res, "Restore", out, f"restore failed, stack is stopped{kept}")
    if cfg.no_volumes:
        ui.skip("Restore volumes", "--no-volumes: the current volume data stays")
    elif backup_volumes_of(backup):
        out = ui.step("Restore volumes", volume_restore_work(backup, backup_excludes(stack, cfg)))
        if not out.ok:
            return _fail(res, "Restore volumes", out, f"volumes not (fully) restored, stack is stopped{kept}")

    old = clear_old_containers(stack, ui)
    if old and not old.ok:
        return _fail(res, "Old containers", old, f"rollback failed, stack is stopped{kept}")

    services = compose_order(stack)
    command = create_cmd(services) if services else f"{COMPOSE_CREATE} --force-recreate"
    out = ui.step("Recreate", command_work(f"{command} --remove-orphans", stack), timeout=cfg.command_timeout)
    if not out.ok:
        return _fail(res, "Recreate", out, f"restored, but the containers could not be created{kept}")

    out = ui.step("Health check", health_work(stack, cfg, res))
    if out.warn:
        res.warnings.append(Issue(res.name, "Health check", out.note, out.details, out.output))
    elif not out.ok:
        return _fail(res, "Health check", out, "rolled back but unhealthy")

    res.status = "rolled back"
    return res


def run_list_backups(stacks: list[Path], cfg: Config) -> int:
    for stack in stacks:
        backups = list_backups(stack, cfg)
        rule(f"{stack.name} ({len(backups)})")
        if not backups:
            say(dim("  no backups"))
        for when, folder in backups:
            age = fmt_age((datetime.now() - when).total_seconds())
            volumes = len(backup_volumes_of(folder))
            extra = f", {volumes} volume(s)" if volumes else ""
            say(f"  {folder.name}  {dim(when.strftime('%Y-%m-%d %H:%M') + ', ' + age + extra)}")
    say()
    return 0


def take_backup(stack: Path, cfg: Config, ui: Runner, res: StackResult, label: str = "Backup",
                prune: bool = True, replacing: list[dict] | None = None) -> StepOutcome:
    dest = new_backup_dest(stack, cfg)
    excludes = backup_excludes(stack, cfg)
    out = ui.step(label, backup_work(stack, dest, excludes))
    if not out.ok:
        return out
    if wants_volumes(stack, cfg) or replacing:
        out = ui.step("Volumes", volume_backup_work(stack, dest, excludes, replacing))
        if not out.ok:
            shutil.rmtree(dest, ignore_errors=True)
            return out
    res.backup = str(dest)
    if not prune:
        return out
    if cfg.backup_retention > 0 or cfg.backup_large_mb > 0:
        pruned = ui.step("Prune backups", prune_work(stack, cfg), warn_only=True)
        if not pruned.ok:
            res.warnings.append(Issue(res.name, "Prune backups", pruned.note, pruned.details, pruned.output))
    else:
        ui.skip("Prune backups", "retention 0, keeping all")
    return out


@dataclass(eq=False)
class BackupEntry:
    stack: str
    when: datetime
    path: Path
    volumes: list[dict] = field(default_factory=list)
    size: int | None = None
    files: int = 0

    @property
    def age(self) -> str:
        return fmt_age((datetime.now() - self.when).total_seconds())


def backup_owners(cfg: Config) -> list[str]:
    parts = Path(cfg.backup_path).parts
    at = next((i for i, part in enumerate(parts) if STACK_PLACEHOLDER in part), None)
    if at is None:
        return [""]
    base, token = Path(*parts[:at]), re.escape(STACK_PLACEHOLDER)
    pattern = re.compile(re.escape(parts[at]).replace(token, "(.+)", 1).replace(token, r"\1"))
    matches = [pattern.fullmatch(d.name) for d in base.iterdir()] if base.is_dir() else []
    return sorted(m.group(1) for m in matches if m)


def all_backups(cfg: Config) -> list[BackupEntry]:
    found = [BackupEntry(name, when, folder, backup_volumes_of(folder))
             for name in backup_owners(cfg) for when, folder in list_backups(Path(name), cfg)]
    return sorted(found, key=lambda e: e.when, reverse=True)


def pick_backups(names: list[str], entries: list[BackupEntry], stacks: list[Path]) -> list[BackupEntry]:
    if any(not e.stack for e in entries):
        raise ValueError(f"backup_path has no {STACK_PLACEHOLDER}, so the backups of one stack cannot be told apart")
    known = {e.stack for e in entries} | {s.name for s in stacks}
    picked: set[str] = set()
    for raw in names:
        name = raw.strip().strip("/")
        match = [name] if name in known else [k for k in known if k.lower() == name.lower()]
        if len(match) != 1:
            raise ValueError(f"No stack or backups named '{name}'. "
                             f"With backups: {', '.join(sorted({e.stack for e in entries})) or 'none'}")
        picked.add(match[0])
    return [e for e in entries if e.stack in picked]


def measure_backup(entry: BackupEntry, stop: threading.Event | None = None) -> None:
    size, files = tree_stats(entry.path, stop=stop)
    if not (stop and stop.is_set()):
        entry.files, entry.size = files, size


def total_size(entries: list[BackupEntry]) -> int:
    return sum(e.size or 0 for e in entries)


def fmt_count(count: int) -> str:
    return f"{count} backup{'s' if count != 1 else ''}"


def prunable(entries: list[BackupEntry], keep: int, older_than: float) -> list[BackupEntry]:
    seen: dict[str, int] = {}
    found = []
    for entry in sorted(entries, key=lambda e: e.when, reverse=True):
        seen[entry.stack] = seen.get(entry.stack, 0) + 1
        if seen[entry.stack] > keep and (datetime.now() - entry.when).total_seconds() >= older_than:
            found.append(entry)
    return found


def delete_work(entries: list[BackupEntry], cfg: Config, stacks: list[Path], wait_for: float = 0) -> StepWork:
    def work(emit: Callable[[str], None]) -> tuple[bool, str, list[str]]:
        stack = entries[0].stack
        with ExitStack() as locks:
            for name in [stack] if stack else [s.name for s in stacks]:
                if not locks.enter_context(stack_job(Path(name), wait_for)):
                    return False, f"another job is running on {name} - nothing was deleted", []
            failed: list[str] = []
            removed = 0
            for entry in entries:
                if cancelled():
                    return False, f"cancelled, {removed} of {len(entries)} deleted", failed
                emit(f"deleting {entry.path.name}")
                try:
                    remove_backup(entry.path)
                    removed += 1
                except OSError as e:
                    failed.append(f"{entry.path}: {e.strerror or e}")
            if stack:
                try:
                    cfg.backup_root(stack).rmdir()
                except OSError:
                    pass
        if failed:
            return False, f"{len(failed)} of {fmt_count(len(entries))} could not be deleted", failed
        size = total_size(entries)
        return True, f"deleted {fmt_count(removed)}" + (f", {fmt_size(size)}" if size else ""), []
    return work


def refresh_last_backup(db: StatusDB | None, names: set[str], cfg: Config) -> None:
    if not db:
        return
    changed = False
    for name in names if "" not in names else set(db.data["stacks"]):
        last = db.stack(name).get("last_backup")
        if last and not Path(str(last)).exists():
            left = list_backups(Path(name), cfg)
            db.set_last_backup(name, str(left[0][1]) if left else "")
            changed = True
    if changed:
        try:
            db.save()
        except OSError as e:
            say(yellow(f"{SYM['warn']} Status file not updated: {e.strerror or e}"))


def prune_selection(names: list[str], cfg: Config, stacks: list[Path], args: argparse.Namespace) -> list[BackupEntry]:
    if not names and (args.prune or args.stack):
        raise ValueError("--prune got an empty stack name - nothing was deleted")
    if names and args.all:
        raise ValueError("Give stack names or --all, not both.")
    if not names and args.auto and not args.all:
        raise ValueError("--prune --auto needs stack names, or --all for the backups of every stack")
    if not (args.auto or args.dry_run or sys.stdin.isatty()):
        raise ValueError("Add --auto to delete backups without a terminal")
    if args.keep is not None and args.keep < 0:
        raise ValueError("--keep must be 0 or more")
    if args.older_than is not None and not args.older_than.strip():
        raise ValueError("--older-than needs an age, for example 30d")
    age = parse_duration(args.older_than, 0)
    entries = all_backups(cfg)
    if names:
        entries = pick_backups(names, entries, stacks)
    if args.keep and any(not e.stack for e in entries):
        raise ValueError(f"--keep needs {STACK_PLACEHOLDER} in backup_path: the stacks share one backup folder")
    return prunable(entries, args.keep or 0, age)


def run_prune(names: list[str], cfg: Config, stacks: list[Path], db: StatusDB | None,
              args: argparse.Namespace) -> int:
    try:
        entries = prune_selection(names, cfg, stacks, args)
    except (OSError, ValueError) as e:
        say_error(str(e))
        return 2
    if not entries:
        say(f"\n{green(SYM['ok'])} No backups to delete\n")
        return 0
    if IS_TTY:
        write(f"  {cyan(SPINNER[0])} {dim('Measuring backups...')}")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(measure_backup, entries))
    if IS_TTY:
        write("\r\033[K")
    groups: dict[str, list[BackupEntry]] = {}
    for entry in sorted(entries, key=lambda e: e.stack.lower()):
        groups.setdefault(entry.stack, []).append(entry)
    rule("Backups to delete")
    width = max(len(name or SHARED_BACKUPS) for name in groups)
    for name, found in groups.items():
        say(f"  {name or SHARED_BACKUPS:<{width}}  {fmt_count(len(found)):>11}  {fmt_size(total_size(found)):>9}")
        for entry in found if args.dry_run or args.verbose else []:
            say(dim(f"      {entry.path}  {fmt_size(entry.size or 0)}, {entry.age}"))
    total = f"{fmt_count(len(entries))} ({fmt_size(total_size(entries))})"
    if args.dry_run:
        say("\n" + cyan(f"{SYM['dry']} Dry run - would delete {total}") + "\n")
        return 0
    if not args.auto:
        say()
        owner = ", ".join(groups) if names else "ALL stacks"
        if _prompt(f"Delete {total} of {owner}? This cannot be undone. [y/N] ") not in ("y", "yes"):
            say(dim("Cancelled."))
            return 0
    ui, ok = Runner(args.verbose, False), True
    rule("Deleting")
    try:
        for name, found in groups.items():
            out = ui.step(name or SHARED_BACKUPS,
                          delete_work(found, cfg, stacks, STACK_LOCK_WAIT if args.auto else 0))
            ok = ok and out.ok
            for line in out.details:
                say(f"      {line}")
    finally:
        refresh_last_backup(db, set(groups), cfg)
    say()
    return 0 if ok else 1


SHARED_BACKUPS = "(all stacks)"


def plain(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)


BACKUP_SORTS = (
    ("date", lambda e: e.when, True, "newest first", "oldest first"),
    ("size", lambda e: e.size, True, "largest first", "smallest first"),
    ("app", lambda e: e.stack.lower(), False, "A-Z", "Z-A"),
)


class BackupMenu:

    def __init__(self, entries: list[BackupEntry], cfg: Config, stacks: list[Path], db: StatusDB | None,
                 dry_run: bool = False):
        self.entries, self.cfg, self.stacks, self.db, self.dry_run = list(entries), cfg, stacks, db, dry_run
        self.sort, self.flipped = 0, False
        self.selected: BackupEntry | None = None
        self.opened: BackupEntry | None = None
        self.option = self.top = 0
        self.page = 10
        self.facts: list[tuple[str, str]] = []
        self.question: tuple[str, list[BackupEntry]] | None = None
        self.doomed: list[BackupEntry] = []
        self.notice = ""
        self.picked: BackupEntry | None = None
        self.done = False
        self.home()

    def home(self) -> None:
        self.selected = next(iter(self.rows()), None)
        self.top = 0

    def rows(self) -> list[BackupEntry]:
        _, value, high_first, _, _ = BACKUP_SORTS[self.sort]
        newest = sorted(self.entries, key=lambda e: e.when, reverse=True)
        values = {e: value(e) for e in newest}
        known = sorted((e for e in newest if values[e] is not None), key=values.get, reverse=high_first != self.flipped)
        return known + [e for e in newest if values[e] is None]

    def siblings(self, entry: BackupEntry) -> list[BackupEntry]:
        return [e for e in self.entries if e.stack == entry.stack]

    def restore_stack(self, entry: BackupEntry) -> Path | None:
        return next((s for s in self.stacks if s.name == entry.stack), None)

    def options(self) -> list[tuple[str, str, Callable[[], None]]]:
        entry = self.opened
        found = []
        if self.restore_stack(entry):
            found.append(("r", f"Restore {entry.stack} to this backup", self.restore))
        found.append(("d", "Delete this backup", lambda: self.ask([entry])))
        same = self.siblings(entry)
        if entry.stack and len(same) > 1:
            found.append(("a", f"Delete all {len(same)} backups of {entry.stack}", lambda: self.ask(same)))
        return found + [("b", "Back", self.close)]

    def open(self, entry: BackupEntry) -> None:
        self.opened, self.option = entry, 0
        try:
            names = sorted(e.name + ("/" if e.is_dir() and not e.is_symlink() else "")
                           for e in entry.path.iterdir() if e.name != VOLUME_DIR)
        except OSError as e:
            names = [f"could not be read: {e.strerror or e}"]
        volumes = []
        for volume in entry.volumes:
            try:
                size = fmt_size((entry.path / VOLUME_DIR / str(volume["file"])).stat().st_size)
            except OSError:
                size = "archive missing"
            volumes.append(f"{volume['name']} ({size})")
        self.facts = [("Folder", str(entry.path)), ("Volumes", ", ".join(volumes) or "none"),
                      ("Contents", ", ".join(names) or "empty")]

    def close(self) -> None:
        self.opened = None

    def restore(self) -> None:
        self.picked, self.done = self.opened, True

    def ask(self, entries: list[BackupEntry]) -> None:
        what = f"backup {entries[0].path.name}" if len(entries) == 1 else f"all {fmt_count(len(entries))}"
        owner = f" of {entries[0].stack}" if entries[0].stack else ""
        self.question = (f"Delete {what}{owner}? This cannot be undone. [y/N]", entries)

    def press(self, key: str) -> None:
        self.notice = ""
        if self.question:
            _, entries = self.question
            self.question = None
            if key == "y":
                self.doomed = entries
            else:
                self.notice = dim("Cancelled - nothing was deleted")
        elif self.opened:
            self.press_details(key)
        else:
            self.press_list(key)

    def press_list(self, key: str) -> None:
        rows = self.rows()
        at = rows.index(self.selected) if self.selected in rows else 0
        moves = {"up": at - 1, "down": at + 1, "pgup": at - self.page, "pgdn": at + self.page, "home": 0,
                 "end": len(rows) - 1}
        if key in ("q", "esc"):
            self.done = True
        elif key in moves and rows:
            self.selected = rows[min(max(0, moves[key]), len(rows) - 1)]
        elif key in ("enter", "right") and self.selected:
            self.open(self.selected)
        elif key == "s":
            self.sort, self.flipped = (self.sort + 1) % len(BACKUP_SORTS), False
            self.home()
        elif key == "r":
            self.flipped = not self.flipped
            self.home()

    def press_details(self, key: str) -> None:
        options = self.options()
        if key in ("q", "esc", "left"):
            self.close()
        elif key in ("up", "down"):
            self.option = (self.option + (1 if key == "down" else -1)) % len(options)
        elif key == "enter":
            options[min(self.option, len(options) - 1)][2]()
        else:
            next((run for hotkey, _, run in options if hotkey == key), lambda: None)()

    def delete(self) -> None:
        doomed, self.doomed = self.doomed, []
        if self.dry_run:
            self.notice = cyan(f"{SYM['dry']} Dry run - would delete {fmt_count(len(doomed))}")
            return
        rows = self.rows()
        at = rows.index(self.selected) if self.selected in rows else 0
        try:
            ok, note, details = delete_work(doomed, self.cfg, self.stacks)(lambda line: None)
        finally:
            refresh_last_backup(self.db, {e.stack for e in doomed}, self.cfg)
        self.entries = [e for e in self.entries if e not in doomed or e.path.is_dir()]
        if self.opened not in self.entries:
            self.close()
        rows = self.rows()
        if self.selected not in rows:
            self.selected = rows[min(at, len(rows) - 1)] if rows else None
        text = plain(note + (f": {details[0]}" if details else ""))
        self.notice = green(f"{SYM['ok']} {text}") if ok else red(f"{SYM['fail']} {text}")

    def lines(self, width: int, height: int) -> list[str]:
        body = self.detail_lines(width, height - 2) if self.opened else self.list_lines(height - 2)
        if self.doomed:
            status = yellow(f"Deleting {fmt_count(len(self.doomed))}...")
        else:
            status = yellow(self.question[0]) if self.question else self.notice
        body = body[:max(0, height - 2)]
        return (body + [""] * (height - 2 - len(body)) + [status, dim(self.hint())])[-max(1, height):]

    def hint(self) -> str:
        move, sep = ("↑↓", " · ") if UNICODE else ("up/down", " | ")
        if self.question:
            return sep.join(("y delete", "any other key cancel"))
        if self.opened:
            return sep.join((f"{move} choose", "Enter do it", "q back"))
        return sep.join((f"{move} move", "Enter open", f"s sort ({'/'.join(s[0] for s in BACKUP_SORTS)})", "r reverse",
                         "q back"))

    def list_lines(self, height: int) -> list[str]:
        name, _, _, normal, flipped = BACKUP_SORTS[self.sort]
        rows = self.rows()
        unknown = any(e.size is None for e in rows)
        total = f"{fmt_count(len(rows))}, {fmt_size(total_size(rows))}{' (measuring...)' if unknown else ''}"
        lines = [f"{bold('Backups')}  {total}  {dim(f'sorted by {name}, {flipped if self.flipped else normal}')}", ""]
        if not rows:
            return lines + [dim("  No backups")]
        active = {s.name for s in self.stacks}
        labels = {e: plain(e.stack or SHARED_BACKUPS) for e in rows}
        wide = min(30, max(5, *(len(label) for label in labels.values())))
        lines.append(dim(f"  {'Stack':<{wide}}  {'Date':<16}  {'Age':<8}  {'Size':>9}  Volumes"))
        self.page = max(1, height - len(lines))
        at = rows.index(self.selected) if self.selected in rows else 0
        self.top = max(0, min(max(self.top, at - self.page + 1), at, len(rows) - self.page))
        for entry in rows[self.top:self.top + self.page]:
            size = fmt_size(entry.size) if entry.size is not None else "..."
            gone = "  (no active stack)" if entry.stack and entry.stack not in active else ""
            text = (f"{labels[entry][:wide]:<{wide}}  {entry.when:%Y-%m-%d %H:%M}  {entry.age:<8}  {size:>9}  "
                    f"{len(entry.volumes) or '-'}{gone}")
            lines.append(cyan(f"{SYM['arrow']} ") + bold(text) if entry is self.selected else f"  {text}")
        return lines

    def detail_lines(self, width: int, height: int) -> list[str]:
        entry = self.opened
        size = f"{fmt_size(entry.size)}, {entry.files} file(s)" if entry.size is not None else "measuring..."
        facts = [("Created", f"{entry.when:%Y-%m-%d %H:%M:%S} ({entry.age})"), ("Size", size), *self.facts]
        def row(label: str, text: str) -> str:
            return f"  {dim(f'{label:<10}')}  {text}"
        body: list[str] = []
        for label, value in facts:
            parts = textwrap.wrap(plain(value), max(20, width - 14), break_on_hyphens=False) or [""]
            if len(parts) > 4:
                parts = [*parts[:3], "..."]
            body += [row("" if i else label, part) for i, part in enumerate(parts)]
        if not self.restore_stack(entry):
            why = "no active stack with this name" if entry.stack else f"backup_path has no {STACK_PLACEHOLDER}"
            body.append(row("Restore", dim(f"not possible: {why}")))
        options = self.options()
        at = min(self.option, len(options) - 1)
        menu = [f"{cyan(SYM['arrow']) if i == at else ' '} {cyan(key)}  {bold(text) if i == at else text}"
                for i, (key, text, _) in enumerate(options)]
        title = f"{bold(plain(entry.stack or SHARED_BACKUPS))} {dim(SYM['arrow'])} {entry.path.name}"
        return [title, "", *body[:max(0, height - len(menu) - 3)], "", *menu]


def run_backup_menu(names: list[str], cfg: Config, stacks: list[Path], db: StatusDB | None,
                    dry_run: bool) -> BackupEntry | None:
    entries = all_backups(cfg)
    if names:
        entries = pick_backups(names, entries, stacks)
    menu = BackupMenu(entries, cfg, stacks, db, dry_run)
    stop = threading.Event()
    pool = ThreadPoolExecutor(max_workers=4)
    try:
        with Screen() as screen:
            for entry in entries:
                pool.submit(measure_backup, entry, stop)
            while not menu.done:
                screen.show(menu.lines(*shutil.get_terminal_size((100, 24))))
                if menu.doomed:
                    menu.delete()
                    continue
                key = screen.key(0.3 if any(e.size is None for e in menu.entries) else 1)
                if key:
                    menu.press(key)
    finally:
        stop.set()
        pool.shutdown(wait=True, cancel_futures=True)
    return menu.picked


def update_stack(stack: Path, cfg: Config, do_backup: bool, ui: Runner) -> StackResult:
    res = StackResult(stack.name)

    if do_backup and backup_inside_stack(stack, cfg):
        note = f"backup_path {cfg.backup_root(stack.name)} is inside the stack folder"
        ui._line("fail", "Backup", None, red(note))
        res.ok, res.status = False, "not updated"
        res.errors.append(Issue(res.name, "Backup", note, ["Change backup_path in TugBoat.conf."]))
        return res

    if ui.dry_run:
        ui.dry("Stop", STOP_DRY)
        if do_backup:
            ui.dry("Backup", f"would copy to {cfg.backup_root(stack.name)}/<timestamp>")
            if wants_volumes(stack, cfg):
                ui.dry("Volumes", f"would archive the named volumes into <timestamp>/{VOLUME_DIR}")
            large = (f", or {max(1, cfg.backup_large_retention)} when a backup is over {cfg.backup_large_mb} MB"
                     if cfg.backup_large_mb > 0 else "")
            ui.dry("Prune backups", f"would keep newest {cfg.backup_retention or 'all'}{large}")
        else:
            ui.skip("Backup", "skipped")
        ui.dry("Old containers", OLD_CONTAINERS_DRY)
        ui.dry("Pull & start", f"would run: {UPDATE_CMD}")
        ui.dry("Health check", f"would wait up to {cfg.health_wait}s for healthy containers")
        if cfg.image_prune == "old":
            ui.dry("Prune images", "would delete the stack's previous images that nothing uses any more")
        res.status = "would update"
        return res

    old_images = stack_image_ids(stack) if cfg.image_prune == "old" else set()
    out = stop_containers(stack, cfg, ui)
    if not out.ok:
        return _fail(res, "Stop", out, "stop failed, left as is")

    if do_backup:
        out = take_backup(stack, cfg, ui, res)
        if not out.ok:
            _fail(res, "Backup", out, "backup failed")
            return _restart_old(stack, cfg, ui, res, "backup")
    else:
        ui.skip("Backup", "skipped")

    old = clear_old_containers(stack, ui)
    if old and not old.ok:
        _fail(res, "Old containers", old, "update failed")
        return _restart_old(stack, cfg, ui, res, "update")

    out = ui.step("Pull & start", command_work(UPDATE_CMD, stack), timeout=cfg.command_timeout)
    if not out.ok:
        _fail(res, "Pull & start", out, "update failed")
        return _restart_old(stack, cfg, ui, res, "update")

    out = ui.step("Health check", health_work(stack, cfg, res))
    if out.warn:
        res.warnings.append(Issue(res.name, "Health check", out.note, out.details, out.output))
    elif not out.ok:
        return _fail(res, "Health check", out, "updated but unhealthy")

    if old_images:
        ui.step("Prune images", image_prune_work(old_images, stack), warn_only=True)
    res.status = "updated"
    return res


STACK_FILE = "TugBoat.stack"
STACK_FILE_HEADER = "# TugBoat.stack - this stack's settings. TugBoat adds what is missing; the rest is yours to edit."
STACK_FILE_EXAMPLE = """  # Example - remove the "#" in front of these lines to use it:
  #  - name: restart, then tell me
  #    trigger_on: not_running, unhealthy
  #    cooldown: 1h
  #    actions:
  #      - restart:
  #        retries: 3
  #        retry_delay: 30s
  #      - webhook: "https://example.lan/api/tugboat/errors?stack={stack}&error={error}"
  #      - delay: 5s
  #      - stack: restart other-stack
  #      - script: ./fix.sh
  #      - delay: 120s
  #      - reboot-host: true
  # Steps: restart, webhook, delay, stack (start|stop|restart|update|remove <stack|all>), script, reboot-host
  # A webhook address can use {stack} {host} {health} {trigger} {rule} {summary} {error}"""
STACK_PRIORITY = 1
YAML_KEY_RE = re.compile(r"^([\w.-]+):(?:\s+(.*))?$")
DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([smhd]?)$")
TRIGGERS = {"not_running": "stopped", "stopped": "stopped", "unhealthy": "unhealthy", "unknown": "unknown",
            "starting": "starting"}
ERROR_COOLDOWN = 3600
OTHER_STACK_WAIT = 300


def parse_yaml(text: str):
    lines = []
    for number, raw in enumerate(text.lstrip("﻿").splitlines(), 1):
        body = _strip_comment(raw).rstrip()
        if body.strip():
            lines.append((len(body) - len(body.lstrip(" \t")), body.strip(), number))
    return _yaml_block(lines, 0, lines[0][0])[0] if lines else None


def _yaml_pair(lines: list, i: int, indent: int, match, target: dict, list_item: bool = False) -> int:
    key, value = match.group(1), match.group(2)
    nested = i < len(lines) and (lines[i][0] > indent or (
        not list_item and lines[i][0] == indent and lines[i][1].startswith("-")))
    if value is not None and value.strip():
        target[key] = unquote(value)
    elif nested:
        target[key], i = _yaml_block(lines, i, lines[i][0])
    else:
        target[key] = None
    return i


def _yaml_block(lines: list, i: int, indent: int):
    if lines[i][1].startswith("-"):
        items = []
        while i < len(lines) and lines[i][0] == indent and lines[i][1].startswith("-"):
            rest = lines[i][1][1:].strip()
            i += 1
            match = YAML_KEY_RE.match(rest)
            if not rest:
                item = None
                if i < len(lines) and lines[i][0] > indent:
                    item, i = _yaml_block(lines, i, lines[i][0])
            elif match:
                item = {}
                i = _yaml_pair(lines, i, indent, match, item, list_item=True)
                while i < len(lines) and lines[i][0] > indent and not lines[i][1].startswith("-"):
                    more = YAML_KEY_RE.match(lines[i][1])
                    if not more:
                        raise ValueError(f"line {lines[i][2]}: expected 'key: value'")
                    i = _yaml_pair(lines, i + 1, lines[i][0], more, item)
            else:
                item = unquote(rest)
            items.append(item)
        return items, i
    mapping: dict = {}
    while i < len(lines) and lines[i][0] == indent and not lines[i][1].startswith("-"):
        match = YAML_KEY_RE.match(lines[i][1])
        if not match:
            raise ValueError(f"line {lines[i][2]}: expected 'key: value'")
        i = _yaml_pair(lines, i + 1, indent, match, mapping)
    if i < len(lines) and lines[i][0] >= indent:
        raise ValueError(f"line {lines[i][2]}: unexpected indentation")
    return mapping, i


def parse_duration(value: object, default: float) -> float:
    if value is None or str(value).strip() == "":
        return default
    match = DURATION_RE.match(str(value).strip().lower())
    if not match:
        raise ValueError(f"'{value}' is not a duration (use 30s, 5m, 2h, 30d)")
    return float(match.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]


@dataclass
class ErrorRule:
    triggers: set[str]
    steps: list[tuple[str, str, dict]]
    cooldown: float
    name: str = ""
    trigger_text: str = "not_running, unhealthy"
    cooldown_text: str = ""


@dataclass
class StackSettings:
    enabled: bool = True
    priority: int = STACK_PRIORITY
    backup: str = "default"
    backup_exclude: list = field(default_factory=list)
    backup_volumes: str = "default"
    update: bool = True
    icons: dict = field(default_factory=lambda: {"stack": "", "containers": {}})
    rules: list = field(default_factory=list)
    error: str = ""
    readable: bool = True
    complete: bool = False


@dataclass
class ErrorRun:
    stack: Path
    cfg: Config
    ui: Runner
    stacks: list[Path]
    snap: dict
    trigger: str
    done: list[dict] = field(default_factory=list)
    rule: str = ""


def step_spec(item: object) -> tuple[str, str, dict]:
    if isinstance(item, str):
        name, _, value = item.partition(" ")
        options: dict = {}
    elif isinstance(item, dict) and item:
        name = next(iter(item))
        value = item[name]
        options = {k: v for k, v in item.items() if k != name}
        if isinstance(value, dict):
            options.update(value)
            value = ""
    else:
        raise ValueError("an action is empty")
    name = name.rstrip(":").lower().replace("_", "-")
    if name not in STEP_HANDLERS:
        raise ValueError(f"unknown action '{name}' (known: {', '.join(STEP_HANDLERS)})")
    return name, str(value or "").strip(), options


def parse_rule(entry: object) -> ErrorRule:
    if not isinstance(entry, dict):
        raise ValueError("an on_error entry must be 'name/trigger_on/cooldown/actions' lines")
    if "error_action" in entry:
        body = entry["error_action"] if isinstance(entry["error_action"], dict) else {
            k: v for k, v in entry.items() if k != "error_action"}
    else:
        body = entry
    trigger_text = str(body.get("trigger_on") or "not_running, unhealthy")
    names = [n.strip().lower() for n in trigger_text.split(",")]
    unknown = [n for n in names if n and n not in TRIGGERS]
    if unknown:
        raise ValueError(f"unknown trigger_on '{unknown[0]}' (known: {', '.join(TRIGGERS)})")
    steps = body.get("actions")
    cooldown_text = str(body.get("cooldown") or "")
    return ErrorRule({TRIGGERS[n] for n in names if n},
                     [step_spec(item) for item in (steps if isinstance(steps, list) else [])],
                     parse_duration(cooldown_text, ERROR_COOLDOWN), str(body.get("name") or ""),
                     trigger_text, cooldown_text)


def _read_settings(path: Path) -> StackSettings:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return StackSettings()
    except OSError as e:
        return StackSettings(error=e.strerror or str(e), readable=False)
    try:
        data = parse_yaml(text)
    except ValueError as e:
        return StackSettings(error=str(e), readable=False)
    data = data if isinstance(data, dict) else {}
    block = data.get("stack") if isinstance(data.get("stack"), dict) else {
        "icons": data.get("icons"), "on_error": data.get("actions")}
    settings = StackSettings(complete=isinstance(data.get("stack"), dict)
                             and all(k in block for k in STACK_KEYS))
    try:
        settings.enabled = _parse_bool(str(block.get("enabled", "true")), "enabled")
        settings.priority = int(str(block.get("priority", STACK_PRIORITY)).strip() or STACK_PRIORITY)
        choice = str(block.get("backup") or "default").strip().lower()
        settings.backup = "default" if choice == "default" else str(_parse_bool(choice, "backup")).lower()
        excludes = block.get("backup_exclude")
        settings.backup_exclude = clean_patterns(
            [str(x) for x in excludes if x] if isinstance(excludes, list) else split_list(str(excludes or "")))
        settings.update = _parse_bool(str(block.get("update", "true")), "update")
        choice = str(block.get("backup_volumes") or "default").strip().lower()
        settings.backup_volumes = "default" if choice == "default" else str(_parse_bool(choice, "backup_volumes")).lower()
        icons = block.get("icons") if isinstance(block.get("icons"), dict) else {}
        containers = icons.get("containers") if isinstance(icons.get("containers"), dict) else {}
        settings.icons = {"stack": str(icons.get("stack") or ""),
                          "containers": {str(k): str(v or "") for k, v in containers.items()}}
        entries = block.get("on_error")
        settings.rules = [parse_rule(e) for e in (entries if isinstance(entries, list) else [])]
    except ValueError as e:
        settings.error, settings.readable = str(e), False
    return settings


STACK_KEYS = ("enabled", "priority", "backup", "backup_volumes", "backup_exclude", "update", "icons", "on_error")
_STACK_SETTINGS: dict[str, tuple[object, StackSettings]] = {}


def stack_settings(stack: Path) -> StackSettings:
    path = stack / STACK_FILE
    try:
        st = path.stat()
        key: object = (st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    cached = _STACK_SETTINGS.get(str(path))
    if cached and cached[0] == key and key is not None:
        return cached[1]
    settings = _read_settings(path)
    _STACK_SETTINGS[str(path)] = (key, settings)
    return settings


def load_stack_file(stack: Path) -> list[ErrorRule]:
    settings = stack_settings(stack)
    if settings.error:
        raise ValueError(settings.error)
    return settings.rules


def yaml_value(value: object) -> str:
    text = str(value)
    plain = (text and text == text.strip() and re.fullmatch(r"[\w./@+-][\w ./@+,:-]*", text)
             and ": " not in text and not text.endswith(":"))
    return text if plain else json.dumps(text)


def render_rule(rule_: ErrorRule) -> list[str]:
    lines = [f"    - name: {yaml_value(rule_.name)}", f"      trigger_on: {yaml_value(rule_.trigger_text)}"]
    if rule_.cooldown_text:
        lines.append(f"      cooldown: {yaml_value(rule_.cooldown_text)}")
    lines.append("      actions:")
    for name, value, options in rule_.steps:
        lines.append(f"        - {name}:" + (f" {yaml_value(value)}" if value else ""))
        for k, v in options.items():
            if isinstance(v, dict):
                lines.append(f"          {k}:")
                lines += [f"            {hk}: {yaml_value(hv)}" for hk, hv in v.items() if hv is not None]
            elif v is not None:
                lines.append(f"          {k}: {yaml_value(v)}")
    return lines


def render_stack_file(settings: StackSettings) -> str:
    lines = [STACK_FILE_HEADER, "stack:",
             "  # false: TugBoat leaves this stack alone and drops it from the status file",
             f"  enabled: {'true' if settings.enabled else 'false'}",
             "  # Lower numbers start first and stop last; stacks with the same number run side by side",
             f"  priority: {settings.priority}",
             "  # Back up before an update: true, false, or default (= backup in TugBoat.conf)",
             f"  backup: {settings.backup}",
             "  # Archive the named volumes too: true, false, or default (= backup_volumes in TugBoat.conf)",
             f"  backup_volumes: {settings.backup_volumes}",
             "  # Left out of backups and kept on a rollback, one '- \"pattern\"' per line (\"cache\", \"*.log\", \"volume:NAME\")",
             "  backup_exclude:",
             *(f"    - {json.dumps(p)}" for p in settings.backup_exclude),
             "  # false: --update --all and --auto skip this stack (naming it still updates it)",
             f"  update: {'true' if settings.update else 'false'}",
             "  # An http(s) address, a file in this folder or an icon name; empty = TugBoat finds one",
             "  icons:", f"    stack: {yaml_value(settings.icons.get('stack', ''))}", "    containers:"]
    lines += [f"      {name}: {yaml_value(value)}" for name, value in sorted(settings.icons.get("containers", {}).items())]
    lines += ["  # When the stack is not running or unhealthy: the steps run one at a time until it is healthy again",
              "  on_error:"]
    for rule_ in settings.rules:
        lines += render_rule(rule_)
    if not settings.rules:
        lines += STACK_FILE_EXAMPLE.splitlines()
    return "\n".join(lines) + "\n"


def update_stack_file(stack: Path, icons: dict | None = None, replace_icons: bool = False) -> bool:
    path = stack / STACK_FILE
    settings = stack_settings(stack)
    if not settings.readable:
        return False
    if icons is not None:
        merged = icons if replace_icons else {
            "stack": settings.icons.get("stack") or icons.get("stack", ""),
            "containers": {**icons.get("containers", {}), **{k: v for k, v in settings.icons["containers"].items() if v}}}
        if merged == settings.icons and settings.complete:
            return False
        settings = replace(settings, icons=merged)
    elif settings.complete:
        return False
    tmp = path.with_name(f".{path.name}.{os.getpid()}.new")
    try:
        if path.exists():
            shutil.copy2(path, ensure_parent(LAYOUT.state / "stack-files" / f"{SAFE_NAME.sub('_', stack.name)}.bak"))
        tmp.write_text(render_stack_file(settings), encoding="utf-8")
        owner = (path if path.exists() else stack).stat()
        os.chmod(tmp, path.stat().st_mode if path.exists() else 0o644)
        try:
            os.chown(tmp, owner.st_uid, owner.st_gid)
        except PermissionError:
            pass
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        return False
    _STACK_SETTINGS.pop(str(path), None)
    return True


def ensure_stack_file(stack: Path) -> None:
    update_stack_file(stack)


def by_priority(stacks: list[Path], reverse: bool = False) -> list[list[Path]]:
    waves: dict[int, list[Path]] = {}
    for stack in stacks:
        waves.setdefault(stack_settings(stack).priority, []).append(stack)
    return [waves[p] for p in sorted(waves, reverse=reverse)]


def delay_work(seconds: float) -> StepWork:
    def work(emit: Callable[[str], None]) -> tuple[bool, str, list[str]]:
        return (False, "cancelled", []) if wait_cancelled(seconds) else (True, "", [])
    return work


WEBHOOK_METHODS = ("POST", "PUT", "GET")


def webhook_work(url: str, payload: dict, method: str = "POST", headers: dict | None = None) -> StepWork:
    def work(emit: Callable[[str], None]) -> tuple[bool, str, list[str]]:
        body = None if method == "GET" else json.dumps(payload).encode("utf-8")
        try:
            with _http_open(url, 10, method, {**({"Content-Type": "application/json"} if body else {}),
                                              **(headers or {})}, body) as response:
                return True, f"HTTP {response.status}", []
        except HTTPError as e:
            return False, f"HTTP {e.code}", []
        except (URLError, OSError, HTTPException, ValueError) as e:
            return False, str(getattr(e, "reason", e)), []
    return work


def step_restart(run: ErrorRun, value: str, options: dict) -> tuple[bool, str]:
    retries = max(1, _parse_int(str(options.get("retries") or "1"), "retries"))
    pause = parse_duration(options.get("retry_delay"), 0)
    res = StackResult(run.stack.name, ok=False, status="not tried")
    for attempt in range(1, retries + 1):
        if attempt > 1 and pause and not run.ui.step(f"Wait {fmt_time(pause)}", delay_work(pause)).ok:
            break
        res = restart_stack(run.stack, run.cfg, run.ui)
        if res.ok or cancelled():
            break
    return res.ok, f"{res.status} (try {attempt}/{retries})"


def webhook_values(run: ErrorRun) -> dict[str, str]:
    return {"stack": run.stack.name, "host": platform.node(), "health": run.snap["health"], "trigger": run.trigger,
            "rule": run.rule, "summary": run.snap["summary"], "error": "; ".join(run.snap["problems"])}


def step_webhook(run: ErrorRun, value: str, options: dict) -> tuple[bool, str]:
    if not value.startswith(("http://", "https://")):
        return False, "webhook needs an http(s) address"
    values = webhook_values(run)
    url = re.sub(r"\{(\w+)\}", lambda m: quote(values[m.group(1)], safe="") if m.group(1) in values else m.group(0), value)
    method = str(options.get("method") or "POST").strip().upper()
    if method not in WEBHOOK_METHODS:
        return False, f"webhook method must be {', '.join(WEBHOOK_METHODS)}"
    raw_headers = options.get("headers") if isinstance(options.get("headers"), dict) else {}
    headers = {str(k): re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), str(v))
               for k, v in raw_headers.items() if v is not None}
    payload = {**values, "problems": run.snap["problems"],
               "containers": [{k: c.get(k, "") for k in ("name", "state", "health", "error")}
                              for c in run.snap.get("containers") or [] if c.get("error") or c.get("state") != "running"],
               "steps_done": run.done, "time": now_iso(), "tugboat_version": __version__}
    out = run.ui.step("Webhook", webhook_work(url, payload, method, headers))
    return out.ok, out.note


def step_delay(run: ErrorRun, value: str, options: dict) -> tuple[bool, str]:
    seconds = parse_duration(value, 0)
    return run.ui.step(f"Delay {fmt_time(seconds)}", delay_work(seconds)).ok, ""


def step_stack(run: ErrorRun, value: str, options: dict) -> tuple[bool, str]:
    action, _, target = value.partition(" ")
    actions = {"stop": stop_stack, "start": start_stack, "restart": restart_stack, "remove": remove_stack,
               "update": lambda stack, cfg, ui: update_stack(stack, cfg, wants_backup(stack, cfg), ui)}
    every = target.strip().lower() == "all"
    targets = [s for s in run.stacks if not (action == "update" and not stack_settings(s).update)] if every else [
        s for s in run.stacks if s.name.lower() == target.strip().lower()]
    targets = [s for wave in by_priority(targets, reverse=action in ("stop", "remove")) for s in wave]
    if action not in actions or not targets:
        return False, f"use 'stack: {'|'.join(actions)} <stack name|all>'"
    failed = []
    for stack in targets:
        run.ui.out(f"  {cyan(SYM['arrow'])} {action} {stack.name}")
        with stack_job(stack, OTHER_STACK_WAIT, run.ui) as free:
            if not free or not actions[action](stack, run.cfg, run.ui).ok:
                failed.append(stack.name)
    return not failed, f"failed: {', '.join(failed)}" if failed else f"{action} {target}"


def step_script(run: ErrorRun, value: str, options: dict) -> tuple[bool, str]:
    if not value:
        return False, "script needs a path"
    env = {"TUGBOAT_STACK": run.stack.name, "TUGBOAT_STACK_DIR": str(run.stack),
           "TUGBOAT_HEALTH": run.snap["health"], "TUGBOAT_SUMMARY": run.snap["summary"],
           "TUGBOAT_PROBLEMS": "\n".join(run.snap["problems"]), "TUGBOAT_STATUS_FILE": str(run.cfg.status_file)}
    out = run.ui.step("Script", command_work(value, run.stack, env=env,
                                             run_as_user=owner_run_as(run.stack / STACK_FILE)),
                      timeout=run.cfg.command_timeout)
    return out.ok, out.note


REBOOT_MIN_UPTIME = 600


def host_uptime() -> float | None:
    try:
        return float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def step_reboot(run: ErrorRun, value: str, options: dict) -> tuple[bool, str]:
    if value.lower() not in ("true", "yes", "1", "on"):
        return True, "off"
    if os.geteuid() != 0:
        return False, "rebooting needs root"
    up = host_uptime()
    if up is not None and up < REBOOT_MIN_UPTIME:
        return False, f"the host started {fmt_time(up)} ago - not rebooting again this soon"
    for stack in [s for wave in by_priority(run.stacks, reverse=True) for s in wave]:
        with stack_job(stack, 30, None):
            run.ui.out(f"  {cyan(SYM['arrow'])} stop {stack.name}")
            stop_containers(stack, run.cfg, run.ui)
    out = run.ui.step("Reboot host", command_work("shutdown -r now || systemctl reboot", SCRIPT_DIR, as_root=True))
    return out.ok, out.note or "rebooting"


STEP_HANDLERS = {"restart": step_restart, "webhook": step_webhook, "delay": step_delay, "stack": step_stack,
                 "script": step_script, "reboot-host": step_reboot}


def error_chain(stack: Path, rule_: ErrorRule, snap: dict, cfg: Config, stacks: list[Path],
                verbose: bool, started_at: str) -> tuple[list[str], dict, dict]:
    lines: list[str] = []
    ui = Runner(verbose, False, lines)
    run = ErrorRun(stack, cfg, ui, stacks, snap, snap["health"], rule=rule_.name)
    record = {"started_at": started_at, "trigger": run.trigger, "rule": rule_.name, "recovered": False,
              "steps": run.done}
    with stack_job(stack, 0, None) as free:
        if not free:
            record["skipped"] = True
            ui.skip("Error actions", "another job is running on this stack")
        for name, value, options in rule_.steps if free else []:
            if cancelled():
                break
            try:
                ok, note = STEP_HANDLERS[name](run, value, options)
            except (ValueError, OSError) as e:
                ok, note = False, str(e)
                ui._line("fail", name, None, red(note))
            run.done.append({"step": name, "ok": ok, "note": note})
            if name == "reboot-host" and ok and note != "off":
                break
            run.snap = check_health(stack)
            if run.snap["health"] == "healthy":
                record["recovered"] = True
                break
        if free:
            state = ("ok", "Recovered", dim) if record["recovered"] else ("fail", "Not recovered", red)
            ui._line(state[0], state[1], None, state[2](run.snap["summary"]))
    record["finished_at"] = now_iso()
    return lines, record, run.snap


def due_error_actions(selected: list[Path], db: StatusDB, quiet: bool = False) -> list[tuple[Path, ErrorRule]]:
    due = []
    for stack in selected:
        entry = db.stack(stack.name)
        try:
            rules = load_stack_file(stack)
        except (OSError, ValueError) as e:
            if not quiet:
                say(yellow(f"{SYM['warn']} {stack.name}/{STACK_FILE} ignored: {e}"))
            continue
        rule_ = next((r for r in rules if entry.get("health") in r.triggers and r.steps), None)
        last_action = entry.get("last_action") or {}
        stopped_on_purpose = (entry.get("health") == "stopped" and last_action.get("action") in ("stop", "remove")
                              and last_action.get("ok"))
        if rule_ is None or stopped_on_purpose:
            continue
        last = entry.get("error_action") or {}
        if not last.get("recovered") and not last.get("skipped") and is_fresh(last.get("started_at"), rule_.cooldown):
            if quiet:
                continue
            what = "ran" if last.get("finished_at") else "started"
            say(dim(f"  {stack.name}: error actions {what} {fmt_ago(last.get('started_at'))} without fixing it - "
                    f"next try after {fmt_time(rule_.cooldown)}"))
            continue
        due.append((stack, rule_))
    return due


def run_error_actions(selected: list[Path], db: StatusDB, cfg: Config, stacks: list[Path], verbose: bool) -> int:
    due = due_error_actions(selected, db)
    if due:
        rule(f"Error actions ({len(due)})")
        started = now_iso()
        for stack, _ in due:
            db.set_error_action(stack.name, {"started_at": started, "trigger": db.stack(stack.name).get("health"),
                                             "recovered": False, "steps": []})
        try:
            db.save()
        except OSError:
            pass
        pool = ThreadPoolExecutor(max_workers=min(cfg.parallel_stacks, len(due)))
        waiting = {pool.submit(error_chain, stack, rule_, db.stack(stack.name), cfg, stacks, verbose, started): stack
                   for stack, rule_ in due}
        try:
            while waiting:
                done, _ = wait(set(waiting), timeout=0.2, return_when=FIRST_COMPLETED)
                for future in done:
                    stack = waiting.pop(future)
                    lines, record, snap = future.result()
                    say(f"\n  {bold(stack.name)}")
                    for line in lines:
                        say(line)
                    db.set_health(stack.name, snap)
                    db.set_error_action(stack.name, record)
                    try:
                        db.save()
                    except OSError:
                        pass
        except KeyboardInterrupt:
            stop_active()
            pool.shutdown(wait=True)
            return 130
        pool.shutdown(wait=True)
        say()
    return 1 if any(db.stack(s.name).get("problems") for s in selected) else 0


def print_issue(issue: Issue, style: Callable[[str], str], sym: str) -> None:
    say(f"\n  {style(sym)} {bold(issue.stack)} {dim(SYM['arrow'])} {issue.step}: {style(issue.message)}")
    for d in issue.details:
        say(f"      {d}")
    lines = [line for line in issue.output if line.strip()]
    if lines:
        hidden = len(lines) - ERROR_TAIL_LINES
        if hidden > 0:
            say(dim(f"      ... {hidden} earlier line(s) hidden, use --verbose to see everything"))
        for line in lines[-ERROR_TAIL_LINES:]:
            say(dim(f"      {SYM['bar']} ") + line)


def print_report(results: list[StackResult], pending: list[str], action: str,
                 total_seconds: float, interrupted: bool) -> None:
    rule("Summary")
    width = max([len(r.name) for r in results] + [len(p) for p in pending] + [5])
    swidth = max(len(r.status) for r in results) if results else 0
    for r in results:
        sym = green(SYM["ok"]) if r.ok else red(SYM["fail"])
        padded = f"{r.status:<{swidth}}"
        status = padded if r.ok else red(padded)
        warn = yellow(f"  {len(r.warnings)} warning{'s' if len(r.warnings) > 1 else ''}") if r.warnings else ""
        say(f"  {sym} {r.name:<{width}}  {status}  {dim(f'{fmt_time(r.seconds):>7}')}{warn}")
    for name in pending:
        say(f"  {dim(SYM['skip'])} {dim(f'{name:<{width}}  not run (interrupted)')}")

    n_ok = sum(r.ok for r in results)
    n_fail = len(results) - n_ok
    parts = [green(f"{n_ok} ok")]
    if n_fail:
        parts.append(red(f"{n_fail} failed"))
    if pending:
        parts.append(yellow(f"{len(pending)} not run"))
    say("\n  " + dim(" · ").join(parts) + dim(f"  ·  {action}  ·  {fmt_time(total_seconds)}"))

    errors = [e for r in results for e in r.errors]
    warnings = [w for r in results for w in r.warnings]
    if warnings:
        rule(f"Warnings ({len(warnings)})")
        for w in warnings:
            print_issue(w, yellow, SYM["warn"])
    if errors:
        rule(f"Errors ({len(errors)})")
        for e in errors:
            print_issue(e, red, SYM["fail"])
    if interrupted:
        say("\n" + red("Interrupted - the stack that was running may be stopped."))
    say()


def _on_sigterm(signum, frame) -> None:
    raise KeyboardInterrupt


@dataclass(frozen=True)
class Function:
    text: str
    note: str
    run: "tuple[str, ...] | Callable[[AdvancedMenu], list[str] | None]"
    names: bool = False
    sure: str = ""
    pause: bool = True


class AdvancedMenu:

    def __init__(self, stacks: list[Path], names: list[str], args: argparse.Namespace):
        self.stacks, self.names = stacks, names
        self.switches = {dest: bool(getattr(args, dest)) for dest in ADVANCED_SWITCHES}
        self.parallel = args.parallel
        self.changed = False

    def choices(self) -> list[Choice]:
        found = [Choice(entry, entry.text, dim(entry.note), section=section)
                 for section, entries in ADVANCED for entry in entries]
        for dest, (text, note) in ADVANCED_SWITCHES.items():
            state = green(f"{'on':<6}") if self.switches[dest] else dim(f"{'off':<6}")
            found.append(Choice(dest, text, state + dim(note), section="Options for the functions above"))
        found.append(Choice("parallel", "Stacks at a time", f"{str(self.parallel or 'auto'):<6}"
                            + dim("auto = parallel_stacks"), section=found[-1].section))
        return found + [Choice(None, "Back", key="q", section=" ")]

    def options(self) -> list[str]:
        flags = [f"--{dest.replace('_', '-')}" for dest, on in self.switches.items() if on]
        return flags + ([f"--parallel={self.parallel}"] if self.parallel else [])

    def run(self) -> bool:
        at: object = None
        while True:
            picked = choose("Advanced", self.choices(), start=at)
            if not picked:
                return self.changed
            at = picked[0]
            if at == "parallel":
                self.ask_parallel()
            elif at in self.switches:
                self.switches[at] = not self.switches[at]
            else:
                self.start(at)

    def ask_parallel(self) -> None:
        answer = _ask_text("Stacks at a time (empty = auto): ")
        if answer is not None and answer and not (answer.isdigit() and int(answer) > 0):
            say_error("Give a number of 1 or more")
        elif answer is not None:
            self.parallel = int(answer) if answer else None

    def start(self, entry: Function) -> None:
        if entry.sure and not self.switches["dry_run"] and _prompt(f"{entry.sure} [y/N] ") not in ("y", "yes"):
            say(dim("Cancelled."))
            return
        command = entry.run(self) if callable(entry.run) else list(entry.run)
        if command is None:
            return
        self.changed = True
        if entry.names:
            command += [f"--stack={name}" for name in self.names]
        self.call([*command, *self.options()])
        if entry.pause:
            _ask_text("Enter = back ")

    def call(self, command: list[str]) -> int:
        env = dict(os.environ, **{MENU_ENV: "1"})
        before = signal.signal(signal.SIGINT, lambda *_: None)
        proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *command], env=env)
        try:
            return proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
            proc.wait()
            raise
        finally:
            signal.signal(signal.SIGINT, before)


def menu_prune(menu: AdvancedMenu) -> list[str] | None:
    try:
        entries = all_backups(load_config(config_source()))
    except (OSError, ValueError) as e:
        say_error(str(e))
        return None
    if not entries:
        say(f"{green(SYM['ok'])} No backups to delete")
        return None
    counts: dict[str, int] = {}
    for entry in sorted(entries, key=lambda e: e.stack.lower()):
        counts[entry.stack] = counts.get(entry.stack, 0) + 1
    names: list[str] = list(menu.names)
    if not names:
        picked = choose("Delete backups of", [
            *(Choice(name, plain(name), dim(fmt_count(count))) for name, count in counts.items() if name),
            Choice(ALL, "ALL stacks", dim(fmt_count(len(entries))), key="a"), Choice(None, "Back", key="q")], many=True)
        if not picked:
            return None
        names = [] if ALL in picked else picked
    keep = _ask_text("Keep the newest how many per stack? (empty = none) ")
    age = _ask_text("Only older than, e.g. 30d (empty = any age) ") if keep is not None else None
    if keep is None or age is None:
        return None
    return ["--prune", *(f"--stack={name}" for name in names), *([f"--keep={keep}"] if keep else []),
            *([f"--older-than={age}"] if age else [])]


def edit_settings(menu: AdvancedMenu, only: str = "") -> None:
    at: object = None
    while True:
        path = config_source()
        try:
            raw = parse_config_text(path.read_text(encoding="utf-8"), path.name) if path.is_file() else {}
        except (OSError, ValueError) as e:
            say_error(str(e))
            return
        values = {key: raw.get(key, config_default(key, raw)) for key in CONFIG_DEFAULTS}
        shown = {key: ", ".join(v) if isinstance(v, list) else v for key, v in values.items()}
        brief = {key: v if len(v) <= 20 else v[:17] + "..." for key, v in shown.items()}
        picked = choose(f"{only or 'All'} settings", [
            *(Choice(key, key, f"{brief[key] or '(empty)':<20}  {dim(SETTING_NOTES[key])}", section="" if only else title)
              for title, keys in zip(CONFIG_GROUP_TITLES, CONFIG_GROUPS) if only in ("", title) for key in keys),
            Choice(None, "Back", key="q", section="" if only else " ")], start=at)
        if not picked:
            return
        at = key = picked[0]
        new = ask_setting(key, shown[key])
        if new is not None and run_set_config([key, new], menu.switches["dry_run"]) == 0:
            menu.changed = True


def ask_setting(key: str, value: str) -> str | None:
    say(dim(f"  {CONFIG_HELP[key]}"))
    options = SETTING_CHOICES.get(key) or (("true", "false") if CONFIG_DEFAULTS[key] in ("true", "false") else ())
    if options:
        picked = choose(key, [*(Choice(o, o, dim("now") if o == value.lower() else "") for o in options),
                              Choice(None, "Back", key="q")], start=value.lower())
        return picked[0] if picked else None
    if key in LIST_CONFIG_KEYS:
        say(dim("  Separate several values with commas"))
    say(f"  Now: {value or '(empty)'}   {dim(f'default: {CONFIG_DEFAULTS[key] or chr(45)}')}")
    answer = _ask_text("New value (Enter = keep, - = empty): ")
    return None if not answer else "" if answer == "-" else answer


MENU_ENV = "TUGBOAT_MENU"
CONFIG_GROUP_TITLES = ("General", "Backup", "Docker", "Images", "Icons", "Health check", "TugBoat update")
SETTING_CHOICES = {"healthcheck_mode": HEALTHCHECK_MODES, "live_mode": LIVE_MODES, "image_prune": IMAGE_PRUNE_MODES}
ADVANCED_SWITCHES = {
    "dry_run": ("Dry run", "only show what would happen"),
    "verbose": ("Verbose", "show full command output"),
    "skip_backup": ("Skip backup", "no backup first"),
    "no_volumes": ("No volumes", "leave named volumes out"),
    "no_error_actions": ("No error actions", "health check only reports"),
}
SETTING_NOTES = {
    "stacks_directory": "extra stack folders",
    "require_root": "restart with sudo",
    "status_file": "path of the status JSON",
    "ignore_folders": "stacks to skip",
    "backup": "back up before changes",
    "backup_path": "backup folder",
    "backup_retention": "backups to keep per stack, 0 = all",
    "backup_large_mb": "a backup is large from, MB, 0 = off",
    "backup_large_retention": "large backups to keep per stack",
    "backup_volumes": "include named volumes",
    "backup_exclude": "patterns to leave out",
    "docker_user": "user that runs docker",
    "file_owner": "owner of TugBoat's files",
    "health_wait": "wait for healthy, seconds",
    "command_timeout": "longest command, seconds, 0 = no limit",
    "parallel_stacks": "stacks at a time",
    "error_actions": "run the error actions",
    "image_check": "look for new images",
    "image_check_interval": "minutes between image checks",
    "registry_timeout": "wait for a registry, seconds",
    "image_prune": "images to delete after an update",
    "icons": "find logos",
    "icon_index_days": "days between icon index downloads",
    "healthcheck_mode": "live service or cron job",
    "healthcheck_interval": "minutes between health checks",
    "live_mode": "react to events or check at intervals",
    "live_interval": "seconds between interval checks",
    "manage_cron": "let TugBoat manage its cron job",
    "install_dependencies": "install missing Docker and cron",
    "update_check": "look for new TugBoat releases",
    "update_check_seconds": "seconds between release checks",
    "auto_update": "install new releases by itself",
}
ADVANCED = (
    ("Stacks", (
        Function("Update", "back up, pull new images, start", ("--update",), names=True),
        Function("Update outdated", "only stacks with a new image", ("--update", "--only-outdated"), names=True),
        Function("Start", "create what is missing", ("--start",), names=True),
        Function("Stop", "keep the containers", ("--stop",), names=True),
        Function("Restart", "no new images", ("--restart",), names=True),
        Function("Remove", "delete the containers, keep the files", ("--remove",), names=True),
    )),
    ("Health", (
        Function("Health check", "containers, images, error actions", ("--healthcheck",), names=True),
        Function("Check images now", "ask the registries again", ("--healthcheck", "--check-images"), names=True),
        Function("Quick check", "containers only", ("--healthcheck", "--no-image-check"), names=True),
        Function("Watch live", "show container events, Ctrl+C stops", ("--watch",)),
    )),
    ("Backups", (
        Function("Browse", "sort, restore, delete", ("--backups",), names=True, pause=False),
        Function("List", "print all backups", ("--list-backups",), names=True),
        Function("Rollback", "restore a backup", ("--rollback",), names=True),
        Function("Prune", "delete by stack, count or age", menu_prune),
        Function("Backup settings", "retention, large size, volumes", lambda menu: edit_settings(menu, "Backup")),
    )),
    ("TugBoat", (
        Function("All settings", "change TugBoat.conf", edit_settings),
        Function("Install checks", "set up the live service or cron job", ("--install",)),
        Function("Uninstall checks", "remove the live service and cron job", ("--uninstall",),
                 sure="Remove the live service and cron job?"),
        Function("Check for update", "look for a new TugBoat", ("--check-update",)),
        Function("Update TugBoat", "install the newest release", ("--self-update",)),
        Function("Run fixes", "run fixes.sh again", ("--run-fixes",)),
        Function("Soft reset", "clear found images, icons, errors", ("--soft-reset",),
                 sure="Clear image checks, icons and error records?"),
        Function("Help", "all options with examples", ("--help",)),
        Function("Version", "", ("--version",)),
    )),
)


HELP_SECTIONS = (
    ("Work on stacks", {
        "update": (("--update web db", "update two stacks"),
                   ("--update --all --only-outdated", "update every stack that has a new image"),
                   ("--update web --skip-backup", "update without a backup")),
        "start": (("--start web", ""),),
        "stop": (("--stop web db", ""), ("--stop --all", "stop everything, priority 1 last")),
        "restart": (("--restart web", ""),),
        "remove": (("--remove web", "bring it back later with --start web"),),
        "healthcheck": (("--healthcheck", "check every stack"),
                        ("--healthcheck web --check-images", "ask the registries now")),
    }),
    ("Backups", {
        "backups": (("--backups", "all backups"), ("--backups web", "only those of web")),
        "list_backups": (("--list-backups web", ""),),
        "rollback": (("--rollback web", "pick a backup from a list"),
                     ("--rollback web --auto", "newest backup, no questions"),
                     ("--rollback web --to 12_12_26_10_00_00", "this backup")),
        "prune": (("--prune web", "delete all backups of web, asks first"),
                  ("--prune", "delete all backups of all stacks, asks first"),
                  ("--prune web --dry-run", "only show what would be deleted"),
                  ("--prune web --auto", "no questions, for scripts and cron"),
                  ("--prune --all --auto --older-than 30d", "every stack, backups older than 30 days"),
                  ("--prune web db --auto --keep 3", "keep the 3 newest of each stack")),
        "keep": (("--prune --all --auto --keep 1", "leave only the newest of each stack"),),
        "older_than": (("--prune web --keep 2 --older-than 14d", "older than 14 days, but never the 2 newest"),),
        "to": (("--rollback web --to 12_12_26", "the start of the name is enough"),),
        "skip_backup": (("--rollback web --skip-backup", "no safety backup first"),),
        "no_volumes": (("--rollback web --no-volumes", "restore the files, keep the volume data"),),
    }),
    ("Which stacks, and how", {
        "stack": (("--stop --stack web db", "same as --stop web db"),),
        "all": (("--restart --all", ""),),
        "auto": (("--auto", "update all stacks"), ("--auto --only-outdated", "a nightly update from cron")),
        "only_outdated": (("--update --all --only-outdated", ""),),
        "parallel": (("--update --all -j 2", "two stacks at a time"),),
        "dry_run": (("--update web --dry-run", ""),),
        "verbose": (("--update web -v", ""),),
    }),
    ("Health check", {
        "check_images": (("--healthcheck --check-images", ""),),
        "no_image_check": (("--healthcheck --no-image-check", "only container health, much faster"),),
        "no_error_actions": (("--healthcheck --no-error-actions", ""),),
        "watch": (("--watch -v", "run it by hand and see every event"),),
    }),
    ("Settings and TugBoat itself", {
        "set_config": (("--set-config live_interval 5", ""), ("--set-config backup_retention", "show the value"),
                       ("--set-config ignore_folders old test", "a setting with several values")),
        "install": (("--install", ""),),
        "uninstall": (("--uninstall", ""),),
        "check_update": (("--check-update", ""),),
        "self_update": (("--self-update", ""),),
        "run_fixes": (("--run-fixes", ""),),
        "soft_reset": (("--soft-reset --dry-run", "see what would be cleared"),),
        "version": (("--version", ""),),
        "help": (),
    }),
)
HELP_INTRO = ("Without an action TugBoat shows the overview and a menu: arrows to move, Space to mark, Enter to run; Advanced has "
              "every function and setting. STACK is the name of a stack's folder; give "
              "several with spaces or commas. An action without names asks which stacks, unless --all or --auto is given. "
              "TugBoat restarts itself with sudo when it needs root.")
HELP_SCRIPTS = (
    "Add --auto so nothing is asked, and try the command with --dry-run first. Exit codes: 0 = done, 1 = something "
    "failed or a stack has a problem, 2 = wrong use or settings, 130 = interrupted.",
    (("0 4 * * 0  root  /usr/local/bin/tugboat --prune --all --auto --keep 5 --older-than 30d", "/etc/cron.d line: weekly clean-up"),
     ("tugboat --prune \"$STACK\" --auto || echo \"prune failed\"", "an empty $STACK is refused"),
     ("tugboat --update web --auto && echo updated", "")))


class HelpParser(argparse.ArgumentParser):

    def format_usage(self) -> str:
        return f"Usage: {self.prog} [ACTION] [STACK ...] [OPTIONS]      ({self.prog} --help shows everything)\n"

    @staticmethod
    def names(action: argparse.Action) -> str:
        value = action.metavar
        if isinstance(value, tuple):
            value = f"{value[0]} [{value[1]} ...]"
        elif action.nargs in ("*", "+"):
            value = f"[{value} ...]" if action.nargs == "*" else f"{value} ..."
        return ", ".join(action.option_strings) + (f" {value}" if value else "")

    def format_help(self) -> str:
        width = max(60, min(term_width(), 110))

        def text(value: str, indent: int) -> list[str]:
            return textwrap.wrap(value, width, initial_indent=" " * indent, subsequent_indent=" " * indent,
                                 break_on_hyphens=False, break_long_words=False)

        def shown(examples: tuple, prefix: str = "") -> list[str]:
            pad = max((len(prefix + command) for command, note in examples if note), default=0)
            return [f"      {cyan(f'{prefix + command:<{pad}}')}  {dim(note)}" if note else f"      {cyan(prefix + command)}"
                    for command, note in examples]
        options = {action.dest: action for action in self._actions}
        listed = {dest for _, entries in HELP_SECTIONS for dest in entries}
        other = {dest: () for dest in options if dest not in listed}
        out = [f"{bold(f'{__title__} {__version__}')} - {self.description}", "",
               f"Usage: {self.prog} [ACTION] [STACK ...] [OPTIONS]", "", *text(HELP_INTRO, 2)]
        for title, entries in (*HELP_SECTIONS, *([("Other options", other)] if other else [])):
            out += ["", bold(title.upper())]
            for dest, examples in entries.items():
                out += ["", f"  {bold(self.names(options[dest]))}", *text(str(options[dest].help or ""), 6),
                        *shown(examples, f"{self.prog} ")]
        out += ["", bold("IN SCRIPTS AND CRON"), "", *text(HELP_SCRIPTS[0], 2), *shown(HELP_SCRIPTS[1])]
        return "\n".join(out) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = HelpParser(prog="tugboat", add_help=False,
                        description="manage Docker Compose stacks: update, back up, restore and monitor.")
    mode = parser.add_mutually_exclusive_group()

    def action(name: str, text: str) -> None:
        mode.add_argument(name, nargs="*", metavar="STACK", help=text)

    def switch(name: str, text: str, *short: str, group=mode) -> None:
        group.add_argument(*short, name, action="store_true", help=text)

    action("--update", "Update stacks: stop, back up, pull the new images, start, and wait until they are healthy. When "
                       "the backup or the update fails, the old version is started again.")
    action("--start", "Start the containers. A missing container is created (after a backup); its image is only pulled "
                      "when the host does not have it.")
    action("--stop", "Stop the containers. They are kept.")
    action("--restart", "Stop and start the containers, then check their health. No new images are pulled.")
    action("--remove", f"Remove the containers and networks ({COMPOSE_REMOVE}). Files, volumes and backups stay.")
    action("--healthcheck", "Check the health of the containers and look for new image versions, write the status file "
                            "and run the error actions. All stacks when none are named.")
    action("--backups", "Open the backup menu: browse and sort the backups (date, size, app), open one for its details, "
                        "restore it or delete it. Also shows backups of stacks that are gone.")
    action("--list-backups", "Print the backups of the stacks, newest first. All stacks when none are named.")
    action("--rollback", "Restore a backup of one stack, files and named volumes. The current state is backed up first.")
    action("--prune", "Delete backups for good: every backup of the named stacks, or of all stacks when none are named. "
                      "Narrow it down with --keep and --older-than. Asks first; --auto does not ask, and then needs "
                      "stack names or --all. With --auto it waits for a job that is running on the stack.")
    switch("--install", "Set up the health checks: the live service or the cron job (healthcheck_mode). TugBoat also "
                        "keeps this in line on every run.")
    switch("--uninstall", "Remove the live service and the health check cron job.")
    switch("--watch", f"Keep the status file up to date live and run the health checks. This is what {LIVE_SERVICE} runs.")
    switch("--soft-reset", "Forget what TugBoat found by itself (image checks, icons, error-action records). Settings, "
                           "backups and history stay.")
    switch("--run-fixes", "Run .TugBoat/bin/fixes.sh now. It also runs by itself whenever it changes.")
    mode.add_argument("--set-config", nargs="+", metavar=("SETTING", "VALUE"),
                      help="Change one setting in TugBoat.conf; it is checked before it is saved. With only the name it "
                           "shows the value.")
    switch("--check-update", "Look for a newer TugBoat release on GitHub.")
    switch("--self-update", "Install the newest TugBoat release from GitHub.")

    parser.add_argument("--stack", nargs="+", action="extend", metavar="STACK", default=[],
                        help="Name the stacks here instead of after the action.")
    switch("--all", "Run the action on all stacks. Without an action: update all.", group=parser)
    switch("--auto", "Ask nothing and confirm everything. Takes all stacks when none are named (--prune then also needs "
                     "--all). Without an action: update.", group=parser)
    switch("--only-outdated", "With --update: only the stacks that have a new image version.", group=parser)
    parser.add_argument("-j", "--parallel", type=int, metavar="N",
                        help="Handle this many stacks at the same time (default: parallel_stacks in TugBoat.conf).")
    switch("--skip-backup", "Make no backup first (update, rollback, and start/restart when containers have to be "
                            "created).", group=parser)
    switch("--no-volumes", "Leave named volumes out: not saved in backups, not restored by a rollback.", group=parser)
    parser.add_argument("--to", metavar="BACKUP",
                        help="With --rollback: the backup to restore, by its folder name or the start of it.")
    parser.add_argument("--keep", type=int, metavar="N",
                        help="With --prune: leave the newest N backups of each stack.")
    parser.add_argument("--older-than", metavar="AGE",
                        help="With --prune: only backups older than this (12h, 30d). Together with --keep a backup has to "
                             "match both.")
    images = parser.add_mutually_exclusive_group()
    switch("--check-images", "Ask the registries for new images now, even if image_check_interval has not passed.",
           group=images)
    switch("--no-image-check", "Do not ask the registries for new images.", group=images)
    switch("--no-error-actions", "Do not run the error actions in the stacks' TugBoat.stack files.", group=parser)
    switch("--verbose", "Show the full output of every command while it runs.", "-v", group=parser)
    switch("--dry-run", "Show what would happen, without doing it.", group=parser)
    parser.add_argument("--version", action="version", help="Show the TugBoat version.",
                        version=f"{__title__} {__version__} - {__author__} - {__git__}")
    parser.add_argument("-h", "-help", "--help", action="help", help="Show this help.")
    return parser


def split_names(values: list[str]) -> list[str]:
    return [name.strip() for value in values for name in value.split(",") if name.strip()]


def main() -> int:
    global REGISTRY_TIMEOUT, ICONS
    if sys.version_info < (3, 9):
        say_error(f"{__title__} needs Python 3.9 or newer (this is {sys.version.split()[0]})")
        return 2
    args = build_parser().parse_args()
    signal.signal(signal.SIGTERM, _on_sigterm)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

    try:
        if args.check_update:
            banner()
            return run_check_update()
        if args.set_config:
            return run_set_config(args.set_config, args.dry_run)
        if args.self_update:
            script = Path(__file__).resolve()
            if not args.dry_run and not (os.access(script, os.W_OK) and os.access(script.parent, os.W_OK)):
                ensure_root()
            banner()
            return run_self_update(args.dry_run)
        cfg = load_config(config_source())
        REGISTRY_TIMEOUT = cfg.registry_timeout
        if cfg.require_root and not args.dry_run:
            ensure_root(non_interactive=args.auto or not sys.stdin.isatty())
        banner()
        needed = missing_dependencies(not args.uninstall, (cfg.manage_cron or args.install) and uses_cron(cfg))
        if needed:
            needed = handle_dependencies(needed, cfg, args)
        if "docker" in needed or "compose" in needed:
            say_error("Docker with the Compose plugin is required - install it and run TugBoat again")
            return 2
        user_warning = setup_docker_user(cfg.docker_user)
        if user_warning:
            say(yellow(f"{SYM['warn']} {user_warning}"))
        if not args.dry_run:
            fetch_fixes()
            fixed = run_fixes(args.verbose, force=args.run_fixes)
            if fixed is False:
                say(yellow(f"{SYM['warn']} {LAYOUT.fixes.name} failed - see above; "
                           f"retry with --run-fixes"))
            if fixed is not None:
                cfg = load_config(config_source())
        if args.run_fixes:
            if args.dry_run or fixed is None:
                say(dim(f"Nothing to run: {LAYOUT.fixes}"))
            return 1 if not args.dry_run and fixed is False else 0
        conf_path = config_source()
        try:
            created = not conf_path.is_file()
            added, changed = sync_config(conf_path, write=not args.dry_run)
        except OSError as e:
            say(yellow(f"{SYM['warn']} Config not updated: {e.strerror or e}"))
        else:
            verb = "would be " if args.dry_run else ""
            if created and added:
                say(green(f"{SYM['ok']} Default config {verb}created: {conf_path}"))
            elif added:
                say(green(f"{SYM['ok']} Config: setting(s) {verb}added with defaults: {', '.join(added)}"))
            for key, old, new in changed:
                say(green(f"{SYM['ok']} Config: {key} {verb}moved to the new default: "
                          f"{old or '(empty)'} {SYM['arrow']} {new or '(empty)'}"))
            if (added or changed) and not args.dry_run:
                cfg = load_config(conf_path)
        if not args.dry_run and os.geteuid() == 0:
            try:
                found = find_stacks(cfg.stacks_dirs, cfg.ignore_folders)
            except OSError:
                found = []
            roots = [cfg.backup_root(s.name) for s in found]
            fix_ownership(cfg.file_owner, found, roots)
            atexit.register(lambda: fix_ownership(cfg.file_owner, found, roots))
        if cfg.icons and not args.dry_run:
            ICONS = IconStore(LAYOUT.cache / "icons", cfg.status_file.parent, cfg.icon_index_days)
        if args.uninstall:
            return run_uninstall(cfg, args.dry_run)
        if args.install:
            code = run_install(cfg, args.dry_run)
            if code or args.dry_run:
                return code
            found = find_stacks(cfg.stacks_dirs, cfg.ignore_folders)
            if found:
                run_healthcheck(found, StatusDB(cfg.status_file), cfg.image_check,
                                cfg.image_check_interval * 60)
            return 0
        db: StatusDB | None = None if args.dry_run else StatusDB(cfg.status_file)
        startup_update_check(cfg, args.dry_run, db)
        stacks = find_stacks(cfg.stacks_dirs, cfg.ignore_folders)
        if not args.dry_run:
            for found_stack in stacks:
                ensure_stack_file(found_stack)
        if not args.dry_run and not args.watch and (cfg.manage_cron or os.geteuid() == 0):
            for line in schedule_checks(cfg, False, quick=args.healthcheck is not None)[0]:
                say(line)
    except (OSError, ValueError) as e:
        say_error(str(e))
        return 2

    if args.watch:
        return run_watch(cfg, args.verbose, args.dry_run)

    if args.soft_reset:
        return run_soft_reset(cfg, stacks, args.dry_run)

    action: str | None = None
    raw_names: list[str] = list(args.stack)
    rollback_to: Path | None = None
    if args.prune is None and (args.keep is not None or args.older_than is not None):
        say_error("--keep and --older-than only work with --prune.")
        return 2
    if args.prune is not None:
        return run_prune(split_names([*args.prune, *args.stack]), cfg, stacks, db, args)

    def browse_backups(only: list[str]) -> BackupEntry | None:
        if not (IS_TTY and sys.stdin.isatty()):
            raise ValueError("The backup menu needs a terminal - use --list-backups or --prune")
        return run_backup_menu(only, cfg, stacks, db, args.dry_run)

    if args.backups is not None:
        try:
            chosen_backup = browse_backups(split_names([*args.backups, *args.stack]))
        except (OSError, ValueError) as e:
            say_error(str(e))
            return 2
        if chosen_backup is None:
            return 0
        action, raw_names, rollback_to = "rollback", [chosen_backup.stack], chosen_backup.path

    if not stacks:
        say(yellow(f"No stacks found in {', '.join(map(str, cfg.stacks_dirs))}"))
        return 0

    if args.list_backups is not None:
        wanted = split_names([*args.list_backups, *args.stack])
        try:
            chosen = pick_stacks_by_name(wanted, stacks, cfg) if wanted else stacks
        except ValueError as e:
            say_error(str(e))
            return 2
        return run_list_backups(chosen, cfg)

    for a in ("update", "start", "stop", "restart", "remove", "rollback", "healthcheck"):
        value = getattr(args, a)
        if value is not None:
            action = a
            raw_names = list(value) + raw_names
    names = split_names(raw_names) if rollback_to is None else raw_names
    if action is None and (args.all or args.auto):
        action = "update"

    if names and args.all and rollback_to is None:
        say_error("Give stack names or --all, not both.")
        return 2
    if args.only_outdated and action not in (None, "update"):
        say_error("--only-outdated only works with --update.")
        return 2
    if args.to and action not in (None, "rollback"):
        say_error("--to only works with --rollback.")
        return 2

    if db:
        db.forget_missing(stacks)

    snaps: dict[str, dict] | None = None
    if action is None:
        snaps = show_overview(stacks, db)
        action = ask_for_action()
        while action in ("backups", "advanced"):
            if action == "advanced":
                if AdvancedMenu(stacks, names, args).run():
                    script = str(Path(__file__).resolve())
                    os.execv(sys.executable, [sys.executable, script, *sys.argv[1:]])
                action = ask_for_action()
                continue
            try:
                chosen_backup = browse_backups(names)
            except (OSError, ValueError) as e:
                say_error(str(e))
                chosen_backup = None
            if chosen_backup:
                action, names, rollback_to = "rollback", [chosen_backup.stack], chosen_backup.path
            else:
                action = ask_for_action()
        if action is None:
            say(dim("Nothing selected, exiting."))
            return 0

    if names:
        try:
            selected = pick_stacks_by_name(names, stacks, cfg)
        except ValueError as e:
            say_error(str(e))
            return 2
    elif args.all or args.auto or action == "healthcheck" or len(stacks) == 1:
        selected = stacks
        held = [s for s in selected if action == "update" and not stack_settings(s).update]
        if held:
            say(dim(f"  Not updated (update: false in {STACK_FILE}; name a stack to update it anyway): "
                    f"{', '.join(s.name for s in held)}"))
            selected = [s for s in selected if s not in held]
    else:
        selected = ask_for_stacks(stacks, action, snaps, db)
    if not selected:
        say(dim("Nothing selected, exiting."))
        return 0

    if action == "rollback":
        if len(selected) != 1:
            say_error("Roll back one stack at a time - name it, for example: --rollback web")
            return 2
        backups = list_backups(selected[0], cfg)
        if not backups:
            say_error(f"No backups of '{selected[0].name}' in {cfg.backup_root(selected[0].name)}")
            return 2
        if rollback_to:
            pass
        elif args.to:
            matches = ([d for _, d in backups if d.name == args.to]
                       or [d for _, d in backups if d.name.startswith(args.to)])
            if len(matches) != 1:
                say_error(f"{'No backup' if not matches else 'Several backups'} match '{args.to}'. "
                          f"Available: {', '.join(d.name for _, d in backups)}")
                return 2
            rollback_to = matches[0]
        elif args.auto:
            rollback_to = backups[0][1]
        elif sys.stdin.isatty():
            rollback_to = ask_for_backup(selected[0], backups)
        else:
            say_error("Say which backup with --to NAME (see --list-backups), or use --auto for the newest")
            return 2
        if rollback_to is None:
            say(dim("Nothing selected, exiting."))
            return 0
        if not (args.auto or args.dry_run):
            if not sys.stdin.isatty():
                say_error("Add --auto to confirm a rollback without a terminal")
                return 2
            answer = _prompt(f"Roll back {selected[0].name} to {rollback_to.name}? "
                             f"The current state is backed up first. [y/N] ")
            if answer not in ("y", "yes"):
                say(dim("Cancelled."))
                return 0

    image_check = (cfg.image_check or args.check_images) and not args.no_image_check
    if action == "healthcheck":
        max_age = 0 if args.check_images else cfg.image_check_interval * 60
        check_lock = None
        if not args.dry_run:
            check_lock = acquire_healthcheck_lock()
            if check_lock is None:
                say(yellow(f"{SYM['warn']} Another health check is still running - skipped"))
                return 0
            busy = [s for s in selected if stack_busy(s.name)]
            if busy:
                say(dim(f"  Job running, not checked now: {', '.join(s.name for s in busy)}"))
                selected = [s for s in selected if s not in busy]
            if not selected:
                return 0
        code = run_healthcheck(selected, db, image_check, max_age)
        if db and cfg.error_actions and not args.no_error_actions:
            if check_lock:
                check_lock.close()
            code = run_error_actions(selected, db, cfg, stacks, args.verbose) or (2 if code == 2 else 0)
        return code

    if args.no_volumes:
        cfg = replace(cfg, no_volumes=True)
    do_backup = cfg.backup and not args.skip_backup
    ui = Runner(verbose=args.verbose, dry_run=args.dry_run)

    plan = [bold(action.upper()), f"{len(selected)} stack{'s' if len(selected) > 1 else ''}"]
    if action == "update":
        plan.append(f"backup {'on' if do_backup else yellow('off')}")
        if args.only_outdated:
            plan.append("only outdated")
    if action != "rollback" and len(selected) > 1:
        plan.append(f"{min(max(1, args.parallel or cfg.parallel_stacks), len(selected))} at a time")
    if action == "rollback":
        plan.append(f"to {rollback_to.name}")
        plan.append(f"safety backup {'off' if args.skip_backup else 'on'}")
    if cfg.docker_user:
        plan.append(f"docker as {cfg.docker_user}")
    plan.append(datetime.now().strftime("%Y-%m-%d %H:%M"))
    if args.auto:
        plan.append("auto")
    if args.dry_run:
        plan.append(cyan("DRY RUN"))
    say("\n" + dim(" · ").join(plan))

    if action == "update" and args.only_outdated:
        found = check_images(selected, check_all(selected), db=db)
        if db:
            for name, images in found.items():
                db.set_images(name, images)
        rule("New image versions")
        width = max(len(s.name) for s in selected)
        outdated: list[Path] = []
        for stack in selected:
            states = [i["status"] for i in found[stack.name]["images"]]
            n = sum(s in IMAGE_OUTDATED for s in states)
            if n:
                outdated.append(stack)
                say(f"  {yellow(SYM['up'])} {stack.name:<{width}}  {yellow(fmt_updates(n))}")
            elif "unknown" in states:
                say(f"  {yellow(SYM['warn'])} {stack.name:<{width}}  "
                    f"{yellow('could not be checked - skipped (run --healthcheck for details)')}")
            else:
                say(f"  {dim(SYM['skip'])} {stack.name:<{width}}  {dim('up to date - skipped')}")
        selected = outdated
        if not selected:
            if db:
                try:
                    db.save()
                except OSError:
                    pass
            say("\n" + green(f"{SYM['ok']} Nothing to update.") + "\n")
            return 0

    jobs: dict[str, Callable[[Path, Runner], StackResult]] = {
        "stop": lambda stack, runner: stop_stack(stack, cfg, runner),
        "start": lambda stack, runner: start_stack(stack, cfg, runner, args.skip_backup),
        "remove": lambda stack, runner: remove_stack(stack, cfg, runner),
        "restart": lambda stack, runner: restart_stack(stack, cfg, runner, args.skip_backup),
        "rollback": lambda stack, runner: rollback_stack(stack, cfg, rollback_to, not args.skip_backup, runner),
        "update": lambda stack, runner: update_stack(stack, cfg, wants_backup(stack, cfg, args.skip_backup), runner),
    }

    def run_one(stack: Path, runner: Runner, act: str) -> StackResult:
        begun = time.monotonic()
        with stack_job(stack, None if args.dry_run else STACK_LOCK_WAIT, runner) as free:
            if free:
                res = jobs[act](stack, runner)
            else:
                res = StackResult(stack.name, ok=False, status="another job is still running on this stack")
                res.errors.append(Issue(stack.name, "-", res.status))
        res.seconds = time.monotonic() - begun
        return res

    def record(stack: Path, res: StackResult, act: str) -> bool:
        if not db:
            return False
        try:
            snap = res.health or check_health(stack)
            db.set_health(stack.name, snap, stack)
            db.set_action(res, act)
            if act == "update" and res.ok and (image_check or args.only_outdated) and not CANCEL.is_set():
                db.set_images(stack.name, check_images([stack], {stack.name: snap}, quiet=True, db=db)[stack.name])
            db.save()
        except OSError as e:
            res.warnings.append(Issue(stack.name, "Status file", e.strerror or str(e)))
        except KeyboardInterrupt:
            return True
        return False

    def interrupted_result(stack: Path) -> StackResult:
        res = StackResult(stack.name, ok=False, status="interrupted")
        res.errors.append(Issue(stack.name, "-", "interrupted (Ctrl+C or terminated)"))
        return res

    finished: dict[str, StackResult] = {}
    interrupted = False
    run_start = time.monotonic()
    total = len(selected)
    workers = min(max(1, args.parallel or cfg.parallel_stacks), total)
    if workers > 1:
        say(dim(f"  {workers} stacks at a time"))

    def run_batch(batch: list[Path], act: str, done: dict[str, StackResult], label: str = "") -> bool:
        size = min(workers, len(batch))
        if size == 1:
            for stack in batch:
                rule(f"[{len(done) + 1}/{total}] {stack.name}{label}")
                begun = time.monotonic()
                try:
                    res = run_one(stack, ui, act)
                except KeyboardInterrupt:
                    res = interrupted_result(stack)
                    res.seconds = time.monotonic() - begun
                    done[stack.name] = res
                    record(stack, res, act)
                    return True
                done[stack.name] = res
                if record(stack, res, act):
                    return True
            return False
        running: dict[str, float] = {}

        def job(stack: Path) -> tuple[Path, StackResult, list[str]]:
            lines: list[str] = []
            running[stack.name] = time.monotonic()
            try:
                res = run_one(stack, Runner(args.verbose, args.dry_run, lines), act)
            except Exception as e:
                res = StackResult(stack.name, ok=False, status="crashed")
                res.errors.append(Issue(stack.name, "-", f"{type(e).__name__}: {e}"))
                res.seconds = time.monotonic() - running[stack.name]
            finally:
                running.pop(stack.name, None)
            return stack, res, lines

        def show(stack: Path, res: StackResult, lines: list[str]) -> None:
            if IS_TTY:
                write("\r\033[K")
            if CANCEL.is_set() and not res.ok:
                res.status = "interrupted"
            rule(f"[{len(done) + 1}/{total}] {stack.name}{label}")
            for line in lines:
                say(line)
            done[stack.name] = res

        stopped = False
        pool = ThreadPoolExecutor(max_workers=size)
        waiting = {pool.submit(job, stack) for stack in batch}
        frame = 0
        try:
            while waiting:
                ready, waiting = wait(waiting, timeout=0.1, return_when=FIRST_COMPLETED)
                for future in sorted(ready, key=lambda f: batch.index(f.result()[0])):
                    show(*future.result())
                    stopped = record(*future.result()[:2], act) or stopped
                if stopped:
                    raise KeyboardInterrupt
                if IS_TTY and waiting and running:
                    names = ", ".join(sorted(running))
                    text = f"{len(done)}/{total} done {SYM['bar']} running: {names}"
                    write(f"\r\033[K  {cyan(SPINNER[frame % len(SPINNER)])} {dim(text[:max(10, term_width() - 6)])}")
                    frame += 1
        except KeyboardInterrupt:
            stopped = True
            for future in waiting:
                future.cancel()
            stop_active()
            for future in waiting:
                if not future.cancelled():
                    show(*future.result())
                    record(*future.result()[:2], act)
        finally:
            if IS_TTY:
                write("\r\033[K")
            pool.shutdown(wait=True)
        return stopped

    stopping = action in ("stop", "remove")
    waves = by_priority(selected, reverse=stopping)
    if action in ("restart", "update") and len(waves) > 1:
        say(dim("  Stopping in priority order first"))
        pre: dict[str, StackResult] = {}
        for wave in by_priority(selected, reverse=True):
            interrupted = run_batch(wave, "stop", pre, " (stop)")
            if interrupted:
                break
    for wave in waves if not interrupted else []:
        if len(waves) > 1:
            say(dim(f"  Priority {stack_settings(wave[0]).priority}: {', '.join(s.name for s in wave)}"))
        interrupted = run_batch(wave, action, finished)
        if interrupted:
            break

    results = [finished[s.name] for s in selected if s.name in finished]
    if action == "update" and cfg.image_prune == "all" and not interrupted and any(r.status in ("updated", "would update") for r in results):
        rule("Images")
        if args.dry_run:
            ui.dry("Prune images", f"would run: {PRUNE_ALL_CMD}")
        else:
            prune_all_images(ui)
    pending = [s.name for s in selected if s.name not in finished]
    print_report(results, pending, action, time.monotonic() - run_start, interrupted)
    if db:
        say(dim(f"Status written to {db.path}") + "\n")

    if interrupted:
        return 130
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        say()
        say_error("Interrupted")
        sys.exit(130)
