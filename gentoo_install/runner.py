"""Command runner with TUI suspension, step logging, and ``--dry-run``.

Long commands run on the real terminal (the TUI is suspended by the caller
via the ``suspend`` context manager), their output and exit code are
appended to the current step's log file, and the exit code is captured in
a :class:`RunResult`. There is **one log per handbook step**: the wizard
opens a :class:`StepLog` once per step run (``<step>-<timestamp>.log``
under the logs dir) and passes its path to every runner call, so all
commands, outputs, exit codes and messages of one step land in one file
-- there are no per-command log files. Real commands are preceded on the
terminal by a ``>>> <command>`` header (after any ``announce`` text); the
same header, a timestamp, the output and the exit code are appended to
the step log. With ``dry_run=True`` nothing is executed; the notice is
appended to the step log and printed instead. :func:`view_log` pages a
log file with the TUI suspended.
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


class StepLog:
    """One log file per step run: ``<step>-<timestamp>.log`` under ``log_dir``.

    The wizard opens a :class:`StepLog` once per step run and every
    command, verification and message of that step appends to the same
    file (via :func:`run_command`, :func:`capture_command` and
    :func:`log_message`). There are no per-command log files.
    """

    def __init__(self, log_dir: str | Path, step_id: str,
                 *, now: datetime | None = None) -> None:
        self.step_id = _sanitize(step_id)
        stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
        base = Path(log_dir) / f"{self.step_id}-{stamp}.log"
        candidate, counter = base, 1
        while candidate.exists():
            candidate = base.with_name(f"{base.stem}-{counter}{base.suffix}")
            counter += 1
        self.path = candidate

    def open(self) -> Path:
        """Create the log file with its header (once per step run)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8", errors="replace") as log:
            log.write("# gentoo-install step log\n")
            log.write(f"# step: {self.step_id}\n")
            log.write("# started: "
                      f"{datetime.now().isoformat(timespec='seconds')}\n")
        return self.path

    def append(self, text: str) -> None:
        """Append ``text`` to the step log (best effort on the directory)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", errors="replace") as log:
            log.write(text)


def ensure_step_log(ctx, step_id: str) -> Path:
    """Resolve the step log path for ``ctx``, opening one if needed.

    The wizard sets ``ctx.step_log`` once per step run; that path is
    used as-is. Steps invoked directly without a wizard (tests) get a
    fresh :class:`StepLog` in ``ctx.log_dir`` on first use, cached on
    the context so the whole step run shares one file.
    """
    path = getattr(ctx, "step_log", None)
    if path is not None:
        return Path(path)
    step_log = StepLog(ctx.log_dir, step_id)
    step_log.open()
    try:
        ctx.step_log = step_log.path
    except AttributeError:
        pass
    return step_log.path


def _display(command: list[str]) -> str:
    return shlex.join(command)


def _timestamp() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _suspend_context(suspend: SuspendFactory | None) -> AbstractContextManager[None]:
    return suspend() if suspend is not None else contextlib.nullcontext()


def _append_log(log_path: Path, text: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8", errors="replace") as log:
        log.write(text)


def run_command(
    argv: list[str] | tuple[str, ...],
    *,
    log_path: str | Path,
    dry_run: bool = False,
    suspend: SuspendFactory | None = None,
    announce: str | None = None,
    cwd: str | Path | None = None,
    log_output: bool = True,
) -> RunResult:
    """Run ``argv``, appending output and exit code to the step log.

    ``log_path`` is the current step's log file (see :class:`StepLog`);
    the ``>>> <command>`` header, a timestamp, the streamed output and
    the exit code are appended to it -- no per-command log files are
    created. Stdout is streamed character-by-character (``read(1)``) so
    prompts without a trailing newline -- e.g. cryptsetup's ``Type
    'YES'`` confirmation -- appear on the real terminal immediately
    instead of waiting for a line boundary. When ``announce`` is given
    it is printed to the real terminal (while suspended) and appended
    to the step log before the command runs, so the user knows what
    prompt to expect. With ``dry_run=True`` nothing is executed: the
    notice is appended to the step log and printed instead. No input is
    handled or stored by this function. ``cwd`` (optional) runs the
    command in that working directory (Round 5: ``links`` must download
    into ``/mnt/gentoo``); ``None`` keeps the installer's own directory.

    ``log_output`` (default ``True``) tees the streamed command output
    into the step log, as usual. With ``log_output=False`` the ``>>>``
    header, timestamp and exit code are STILL logged, but the streamed
    output goes to the terminal only -- the opt-in for noisy tools whose
    progress output would clutter the log (stage download / tar,
    Round 5 task 15).
    """
    command = list(argv)
    if not command:
        raise ValueError("run_command requires a non-empty argv")
    log_path = Path(log_path)
    with _suspend_context(suspend):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8", errors="replace") as log:
            if announce:
                text = announce.rstrip("\n") + "\n"
                sys.stdout.write(text)
                sys.stdout.flush()
                log.write(text)
                log.flush()
            if dry_run:
                line = f"[dry-run] would run: {_display(command)}\n"
                sys.stdout.write(line)
                sys.stdout.flush()
                log.write(line)
                log.write(f"# {_timestamp()}\n")
                log.write("# nothing executed (dry-run)\n")
                log.flush()
                return RunResult(command=command, returncode=0, log_path=log_path, dry_run=True)
            header = f">>> {_display(command)}\n"
            sys.stdout.write(header)
            sys.stdout.flush()
            log.write(header)
            log.write(f"# {_timestamp()}\n")
            log.flush()
            try:
                proc = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    cwd=None if cwd is None else str(cwd),
                )
            except OSError as exc:
                # Missing / non-executable command: report as a failed run
                # (127, shell convention) instead of crashing the wizard,
                # so the result screen can offer retry/back/shell/quit.
                log.write(f"# failed to start command: {exc}\n")
                log.write("# exit code: 127\n")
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
                    if log_output:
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
                log.write("# exit code: 130\n")
                log.flush()
                return RunResult(command=command, returncode=130, log_path=log_path, dry_run=False)
            log.write(f"# exit code: {returncode}\n")
            log.flush()
    return RunResult(command=command, returncode=returncode, log_path=log_path, dry_run=False)


def capture_command(
    argv: list[str] | tuple[str, ...],
    *,
    log_path: str | Path,
    dry_run: bool = False,
    suspend: SuspendFactory | None = None,
) -> CaptureResult:
    """Run ``argv`` capturing stdout/stderr, appending to the step log.

    Unlike :func:`run_command` (which streams output to the real terminal
    and returns only an exit code), this variant returns the captured text
    so callers can parse it -- e.g. ``ip -brief addr`` / ``ip route`` in
    the network step. The ``>>> <command>`` header, timestamp, captured
    output and exit code are appended to ``log_path`` (the current step's
    log -- no per-command files). With ``dry_run=True`` nothing is
    executed: the notice is appended to the step log and printed instead
    and an empty capture with exit code 0 is returned.
    """
    command = list(argv)
    if not command:
        raise ValueError("capture_command requires a non-empty argv")
    log_path = Path(log_path)
    with _suspend_context(suspend):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8", errors="replace") as log:
            if dry_run:
                line = f"[dry-run] would run: {_display(command)}\n"
                sys.stdout.write(line)
                sys.stdout.flush()
                log.write(line)
                log.write(f"# {_timestamp()}\n")
                log.write("# nothing executed (dry-run)\n")
                log.flush()
                return CaptureResult(command=command, returncode=0, stdout="",
                                     stderr="", log_path=log_path, dry_run=True)
            header = f">>> {_display(command)}\n"
            sys.stdout.write(header)
            sys.stdout.flush()
            log.write(header)
            log.write(f"# {_timestamp()}\n")
            log.flush()
            try:
                proc = subprocess.run(command, capture_output=True, text=True)
            except OSError as exc:
                # Missing / non-executable command: report as a failed run
                # (127, shell convention) instead of crashing the wizard.
                log.write(f"# failed to start command: {exc}\n")
                log.write("# exit code: 127\n")
                log.flush()
                return CaptureResult(command=command, returncode=127, stdout="",
                                     stderr="", log_path=log_path, dry_run=False)
            except KeyboardInterrupt:
                log.write("\n# interrupted by user\n")
                log.write("# exit code: 130\n")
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
            log.write(f"# exit code: {proc.returncode}\n")
            log.flush()
            return CaptureResult(command=command, returncode=proc.returncode,
                                 stdout=proc.stdout, stderr=proc.stderr,
                                 log_path=log_path, dry_run=False)


def log_message(
    message: str,
    *,
    log_path: str | Path,
    dry_run: bool = False,
    command: list[str] | tuple[str, ...] | None = None,
) -> RunResult:
    """Append ``message`` (with a timestamp) to the step log.

    Used for step-level records (summaries, dry-run notices, placeholder
    markers) that are not tied to a command. ``command`` only labels the
    returned :class:`RunResult` (e.g. the step id); nothing is executed.
    In dry-run mode the message is also printed, prefixed with
    ``[dry-run]``.
    """
    command = list(command) if command else ["placeholder"]
    log_path = Path(log_path)
    _append_log(log_path, f"# {_timestamp()}\n" + message.rstrip("\n") + "\n")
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
    "StepLog",
    "capture_command",
    "ensure_step_log",
    "log_message",
    "run_command",
    "run_shell",
    "view_log",
]
