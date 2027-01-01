"""Command runner with TUI suspension, log teeing, and ``--dry-run``.

Long commands run on the real terminal (the TUI is suspended by the caller
via the ``suspend`` context manager), their combined stdout/stderr is teed
to a timestamped log file, and the exit code is captured in a
:class:`RunResult`. Real commands are preceded on the terminal by a
``>>> <command>`` header (after any ``announce`` text). With
``dry_run=True`` nothing is executed; the command is printed instead and
still recorded in the log, so the result screen can show a log path in
both modes. :func:`view_log` pages a log file with the TUI suspended.
"""

from __future__ import annotations

import contextlib
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TextIO

SuspendFactory = Callable[[], AbstractContextManager[None]]


@dataclass(frozen=True)
class RunResult:
    command: list[str]
    returncode: int
    log_path: Path | None
    dry_run: bool = False
    # Optional human-readable diagnostic/summary shown on the result
    # screen (e.g. what a check-only step verified or what went
    # wrong). ``None`` for steps with nothing extra to report.
    summary: str | None = None


@dataclass(frozen=True)
class CaptureResult:
    """Like :class:`RunResult`, but also carries captured stdout/stderr."""

    command: list[str]
    returncode: int
    stdout: str
    stderr: str
    log_path: Path | None
    dry_run: bool = False


def _sanitize(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")
    return cleaned or "command"


def log_path_for(log_dir: str | Path, command: list[str], *, now: datetime | None = None) -> Path:
    """Pick a unique timestamped log path for ``command`` under ``log_dir``."""
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    base = Path(log_dir) / f"{stamp}-{_sanitize(command[0] if command else 'command')}.log"
    candidate, counter = base, 1
    while candidate.exists():
        candidate = base.with_name(f"{base.stem}-{counter}{base.suffix}")
        counter += 1
    return candidate


def _display(command: list[str]) -> str:
    return shlex.join(command)


def _write_header(log: TextIO, *, command: list[str], dry_run: bool) -> None:
    log.write(f"# gentoo-install log\n")
    log.write(f"# started: {datetime.now().isoformat(timespec='seconds')}\n")
    log.write(f"# command: {_display(command)}\n")
    log.write(f"# dry-run: {str(dry_run).lower()}\n")
    log.flush()


def _suspend_context(suspend: SuspendFactory | None) -> AbstractContextManager[None]:
    return suspend() if suspend is not None else contextlib.nullcontext()


def _print_command_header(log: TextIO, *, command: list[str]) -> None:
    """Print the ``>>> <command>`` header to the real terminal and log.

    Called while suspended, before executing a real (non-dry-run)
    command, so executed commands stay visible afterwards in the log
    and recognisable on the terminal. Dry-run commands print their own
    ``[dry-run]`` notice instead and never get a header. An
    ``announce`` text (cryptsetup prompts) is printed before this.
    """
    line = f">>> {_display(command)}\n"
    sys.stdout.write(line)
    sys.stdout.flush()
    log.write(line)
    log.flush()


def run_command(
    argv: list[str] | tuple[str, ...],
    *,
    log_dir: str | Path,
    dry_run: bool = False,
    suspend: SuspendFactory | None = None,
    announce: str | None = None,
) -> RunResult:
    """Run ``argv``, teeing output to a log file and capturing the exit code.

    Stdout is streamed character-by-character (``read(1)``) so prompts
    without a trailing newline -- e.g. cryptsetup's ``Type 'YES'``
    confirmation -- appear on the real terminal immediately instead of
    waiting for a line boundary. When ``announce`` is given it is
    printed to the real terminal (while suspended) and written to the
    log before the command runs, so the user knows what prompt to
    expect. No input is handled or stored by this function.
    """
    command = list(argv)
    if not command:
        raise ValueError("run_command requires a non-empty argv")
    log_path = log_path_for(log_dir, command)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with _suspend_context(suspend):
        with log_path.open("w", encoding="utf-8", errors="replace") as log:
            _write_header(log, command=command, dry_run=dry_run)
            if announce:
                sys.stdout.write(announce.rstrip("\n") + "\n")
                sys.stdout.flush()
                log.write(announce.rstrip("\n") + "\n")
                log.flush()
            if dry_run:
                line = f"[dry-run] would run: {_display(command)}\n"
                sys.stdout.write(line)
                sys.stdout.flush()
                log.write(line)
                log.flush()
                return RunResult(command=command, returncode=0, log_path=log_path, dry_run=True)
            _print_command_header(log, command=command)
            try:
                proc = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
            except OSError as exc:
                # Missing / non-executable command: report as a failed run
                # (127, shell convention) instead of crashing the wizard,
                # so the result screen can offer retry/back/shell/quit.
                log.write(f"# failed to start command: {exc}\n")
                log.flush()
                return RunResult(command=command, returncode=127,
                                 log_path=log_path, dry_run=False)
            try:
                assert proc.stdout is not None
                # Character-by-character: prompts without a trailing
                # newline must surface immediately, not on line end.
                while True:
                    char = proc.stdout.read(1)
                    if not char:
                        break
                    sys.stdout.write(char)
                    sys.stdout.flush()
                    log.write(char)
                    log.flush()
                returncode = proc.wait()
            except KeyboardInterrupt:
                proc.terminate()
                try:
                    returncode = proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    returncode = proc.wait()
                log.write("\n# interrupted by user\n")
                return RunResult(command=command, returncode=130, log_path=log_path, dry_run=False)
    return RunResult(command=command, returncode=returncode, log_path=log_path, dry_run=False)


def capture_command(
    argv: list[str] | tuple[str, ...],
    *,
    log_dir: str | Path,
    dry_run: bool = False,
    suspend: SuspendFactory | None = None,
) -> CaptureResult:
    """Run ``argv`` capturing stdout/stderr, teeing output to a log file.

    Unlike :func:`run_command` (which streams output to the real terminal
    and returns only an exit code), this variant returns the captured text
    so callers can parse it -- e.g. ``ip -brief addr`` / ``ip route`` in
    the network step. Output is still written to a log file, and with
    ``dry_run=True`` nothing is executed: the command is printed/logged
    instead and an empty capture with exit code 0 is returned.
    """
    command = list(argv)
    if not command:
        raise ValueError("capture_command requires a non-empty argv")
    log_path = log_path_for(log_dir, command)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with _suspend_context(suspend):
        with log_path.open("w", encoding="utf-8", errors="replace") as log:
            _write_header(log, command=command, dry_run=dry_run)
            if dry_run:
                line = f"[dry-run] would run: {_display(command)}\n"
                sys.stdout.write(line)
                sys.stdout.flush()
                log.write(line)
                log.flush()
                return CaptureResult(command=command, returncode=0, stdout="",
                                     stderr="", log_path=log_path, dry_run=True)
            _print_command_header(log, command=command)
            try:
                proc = subprocess.run(command, capture_output=True, text=True)
            except OSError as exc:
                # Missing / non-executable command: report as a failed run
                # (127, shell convention) instead of crashing the wizard.
                log.write(f"# failed to start command: {exc}\n")
                log.flush()
                return CaptureResult(command=command, returncode=127, stdout="",
                                     stderr="", log_path=log_path, dry_run=False)
            except KeyboardInterrupt:
                log.write("\n# interrupted by user\n")
                log.flush()
                return CaptureResult(command=command, returncode=130, stdout="",
                                     stderr="", log_path=log_path, dry_run=False)
            if proc.stdout:
                sys.stdout.write(proc.stdout)
                sys.stdout.flush()
                log.write(proc.stdout)
            if proc.stderr:
                sys.stdout.write(proc.stderr)
                sys.stdout.flush()
                log.write("# stderr:\n" + proc.stderr)
            log.flush()
            return CaptureResult(command=command, returncode=proc.returncode,
                                 stdout=proc.stdout, stderr=proc.stderr,
                                 log_path=log_path, dry_run=False)


def log_message(
    message: str,
    *,
    log_dir: str | Path,
    dry_run: bool = False,
    command: list[str] | tuple[str, ...] | None = None,
) -> RunResult:
    """Record ``message`` in a fresh log file and return a success result.

    Used by placeholder steps that intentionally execute no real command.
    ``command`` only labels the log file/header (e.g. the step id); nothing
    is executed. In dry-run mode the message is also printed, prefixed with
    ``[dry-run]``.
    """
    command = list(command) if command else ["placeholder"]
    log_path = log_path_for(log_dir, command)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        _write_header(log, command=command, dry_run=dry_run)
        log.write(message.rstrip("\n") + "\n")
        log.flush()
    if dry_run:
        sys.stdout.write(f"[dry-run] {message.rstrip()}\n")
        sys.stdout.flush()
    return RunResult(command=command, returncode=0, log_path=log_path, dry_run=dry_run)


SHELL_BANNER = (
    "=== Shell escape: the installer is paused ===",
    "You are now in a real shell. The installer is not running.",
    "Type 'exit' and press Enter to return to the installer.",
)


def run_shell(
    *,
    shell: str | None = None,
    suspend: SuspendFactory | None = None,
    dry_run: bool = False,
) -> int:
    """Drop to a real ``$SHELL`` prompt with the TUI suspended; return its exit code.

    Before spawning the shell, a banner is printed telling the user the
    installer is paused and to type ``exit`` to return -- this applies
    to every shell escape. In dry-run mode no shell is spawned
    (``--dry-run`` never executes a command); a notice is printed instead
    and 0 is returned.
    """
    chosen = shell or os.environ.get("SHELL") or "/bin/sh"
    with _suspend_context(suspend):
        for banner_line in SHELL_BANNER:
            sys.stdout.write(banner_line + "\n")
        sys.stdout.flush()
        if dry_run:
            sys.stdout.write("[dry-run] shell escape skipped (no shell spawned)\n")
            sys.stdout.flush()
            return 0
        try:
            return subprocess.run([chosen]).returncode
        except OSError as exc:
            # Missing / non-executable shell (e.g. a bad $SHELL): report
            # failure with the shell convention instead of crashing.
            sys.stdout.write(f"Failed to start shell {chosen!r}: {exc}\n")
            sys.stdout.flush()
            return 127
        except KeyboardInterrupt:
            return 130


def view_log(
    log_path: str | Path | None,
    *,
    suspend: SuspendFactory | None = None,
    dry_run: bool = False,
    pager: str | list[str] | tuple[str, ...] | None = None,
) -> int:
    """Page ``log_path`` on the real terminal with the TUI suspended.

    Used by the result screen's ``View log`` item: the TUI is
    suspended, the log is shown with a pager (``less`` by default),
    and control returns to the caller when the pager exits. In
    dry-run mode no pager is spawned (``--dry-run`` never executes a
    command); a notice is printed instead and 0 is returned. A missing
    log file or a missing pager reports 1 / 127 instead of raising.
    """
    if log_path is None:
        sys.stdout.write("No log file to view.\n")
        sys.stdout.flush()
        return 1
    path = Path(log_path)
    with _suspend_context(suspend):
        if dry_run:
            sys.stdout.write(f"[dry-run] view log skipped: {path}\n")
            sys.stdout.flush()
            return 0
        if not path.is_file():
            sys.stdout.write(f"Log file not found: {path}\n")
            sys.stdout.flush()
            return 1
        if pager is None:
            argv = ["less", str(path)]
        elif isinstance(pager, str):
            argv = [pager, str(path)]
        else:
            argv = [*pager, str(path)]
        try:
            return subprocess.run(argv).returncode
        except OSError as exc:
            sys.stdout.write(f"Failed to start pager {argv[0]!r}: {exc}\n")
            sys.stdout.flush()
            return 127
        except KeyboardInterrupt:
            return 130


__all__ = [
    "CaptureResult",
    "RunResult",
    "SHELL_BANNER",
    "capture_command",
    "log_message",
    "log_path_for",
    "run_command",
    "run_shell",
    "view_log",
]
