"""Handbook chapter: The stage file (Round 5).

The real "The stage file" step. On entry it verifies ``/mnt/gentoo`` is
mounted (read-only check: :file:`/proc/mounts` parsed in Python -- no
commands), then syncs the clock with ``chronyd -q`` (a product command
through the runner, TUI suspended) showing the date before and after.

Setup window A lets the user choose the stage variant (``desktop-openrc``
[default] or ``openrc``) and cycles through exactly three defined
mirrors (:data:`MIRRORS`). The info section shows the stage file the
current choice discovers: the mirror's pointer file
``<mirror>/releases/amd64/autobuilds/latest-stage3-amd64-<variant>.txt``
is fetched over HTTPS (stdlib :mod:`urllib`) at window entry and whenever
the selection changes, parsed (:func:`parse_pointer_text`) and shown with
a human-readable size.

"Download stage file" fetches
``<mirror>/releases/amd64/autobuilds/<pointer-path>`` into
``/mnt/gentoo`` with the first tool that exists (wget, then curl, then an
in-process urllib fallback; :func:`download_tool`). "Do it manually
(links)" first shows boxed instructions, then launches
``links https://www.gentoo.org/downloads/mirrors/`` with
cwd=``/mnt/gentoo`` and verifies the download afterwards (exactly one
``stage3-*.tar.xz`` proceeds; zero or several fail; a ``systemd``
filename warns but may be continued -- lead-approved).

The post-download window offers the handbook extraction command
(``tar xpvf ... --xattrs-include='*.*' --numeric-owner -C
/mnt/gentoo``). ONE Prepare-the-disks cycle = exactly one download +
one extraction (lead-approved rule, task 16): a successful download
sets the persisted ``downloaded`` flag and a successful extraction sets
``extracted``. While the download flag is set, setup window A hides the
download paths, the variant toggle and the mirror cycle, and shows the
guidance note (:data:`DOWNLOAD_GUARD_NOTE`) with one context-appropriate
"Continue" item (resume path). Both flags are cleared by the disks step
on successful completion (cross-step write, see disks.py). Setup window B
shows the computed :make.conf values and writes them **in place**
(:func:`edit_makeconf`): ``COMMON_FLAGS`` gets ``-march=native``,
``MAKEOPTS`` is set to the lead-approved value (:func:`makeopts_value`:
``-j`` == ``-l`` always; ``T-1`` when ``floor(RAM/2) >= T``, else
``floor(RAM/2)``, at least 1), and ``RUSTFLAGS`` is appended when
absent. Writing make.conf finishes the step (rc 0), which unlocks
"Installing base system".

Choices are recorded for resume in ``state.data["stage"]`` (variant,
mirror base URL, stage filename, make.conf written, the ``downloaded``
and ``extracted`` cycle flags). ``--dry-run``
appends the established notices and executes NOTHING: no chronyd, no
downloads, no tar, no make.conf write.

systemd stage files and nomultilib/hardened variants are out of scope
(lead decisions, see SPEC.md "Deferred features"); only the plain amd64
openrc stage variants are offered here.

Round 5 task 17 navigation model (THIS step only; network/disks keep the
classic model): the setup screens (window A in both modes, the
post-download window and window B) are FORWARD-ONLY -- no Back item, and
``b``/Esc is ignored like the quit key (the screen is re-shown). The
finish screen's Back is renamed "re-run: The stage file"
(:data:`RERUN_BACK_LABEL`; the rename is scoped to this step via the
result's ``back_label`` attribute -- :class:`StageRunResult`). The
start screen's completed-status line is overridden (:class:`Step.completed_status`)
because re-entering a completed step only offers Continue. The guarded
window A's "Continue" is STAGED: it leads to the next INCOMPLETE part of
the step (post-download window, window B, or -- when everything is done
-- the already-complete finish screen, :data:`STAGE_ALREADY_COMPLETE_SUMMARY`).
The step's flags (downloaded/extracted/make_conf_written/stage_file) are
persisted to disk IMMEDIATELY on every change (:meth:`StageFileStep._record_state`
calls the wizard's ``StepContext.save`` callback), so Ctrl+C at any point
loses nothing and a restart + "Run" resumes at the correct sub-step.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .. import runner
from ..runner import RunResult
from ..ui import QUIT_HINT
from ..wizard import Step, StepContext
from .disks import parse_meminfo_kib

MOUNT_POINT = "/mnt/gentoo"
MOUNTS_PATH = "/proc/mounts"
MEMINFO_PATH = "/proc/meminfo"

# Exactly three defined mirrors (lead-approved Round 5 design; all three
# verified 2027-01-01 to serve identical pointer files). Easily editable:
# (label, base URL). Sweden/Europe first = the default.
MIRRORS: tuple[tuple[str, str], ...] = (
    ("Sweden/Europe", "https://ftp.lysator.liu.se/gentoo/"),
    ("USA", "https://gentoo.osuosl.org/"),
    ("Asia", "https://mirrors.aliyun.com/gentoo/"),
)

# Stage variants offered by the toggle; the first is the default
# (lead decision 2027-01-01: desktop-openrc).
VARIANTS: tuple[str, ...] = ("desktop-openrc", "openrc")
DEFAULT_VARIANT = "desktop-openrc"

# The handbook's explicit server argument, as ONE argv element: the
# argv list passes through subprocess without shell splitting, so the
# spaces inside the element are fine (lead decision, 2027-01-02).
CHRONYD_CMD: tuple[str, ...] = (
    "chronyd", "-q", "server 0.gentoo.pool.ntp.org iburst")

# Note shown with the pre/post-sync dates (lead decision, 2027-01-02):
# the live image stays on UTC; no live timezone change is made.
UTC_NOTE = ("Note: the live image runs UTC; the installed system's "
            "timezone is set later in 'Configuring the system'.")

# Guidance line of the guarded post-download window (task 15): once the
# stage tree is extracted, the only way to extract again is a fresh
# /mnt/gentoo -- i.e. re-running "Preparing the disks".
EXTRACTION_GUARD_NOTE = (
    "The stage file was already extracted. To extract again, re-run "
    "'Preparing the disks' -- it recreates a fresh /mnt/gentoo."
)
# Guidance note of the guarded window A (task 16): once the stage file
# has been downloaded, the download paths, the variant toggle and the
# mirror cycle are hidden -- one download and one extraction per
# Prepare-the-disks run.
DOWNLOAD_GUARD_NOTE = (
    "The stage file for this /mnt/gentoo has already been downloaded. "
    "One download and one extraction per 'Preparing the disks' run -- "
    "to change the stage variant or start over, re-run 'Preparing the "
    "disks'."
)
LINKS_URL = "https://www.gentoo.org/downloads/mirrors/"
STAGE_GLOB = "stage3-*.tar.xz"

MARCH_FLAG = "-march=native"
COMMON_FLAGS_LINE = f'COMMON_FLAGS="{MARCH_FLAG} -O2 -pipe"'
RUSTFLAGS_LINE = 'RUSTFLAGS="${RUSTFLAGS} -C target-cpu=native"'

NOT_MOUNTED_SUMMARY = (
    "/mnt/gentoo is not mounted. Mount the target first -- complete the "
    "'Preparing the disks' step -- then run this step again."
)

# Task 17: the finish screen's Back item is renamed for THIS step only
# (the wizard's show_result is shared by all steps; the scoping rides on
# the result's ``back_label`` attribute -- see StageRunResult).
RERUN_BACK_LABEL = "re-run: The stage file"

# Finish-screen summary when the staged Continue (task 17) lands on an
# already-complete step: the finish screen states that the step is
# already complete, then normal finish-screen behaviour applies
# (Continue -> next step).
STAGE_ALREADY_COMPLETE_SUMMARY = (
    "The stage file step is already complete: the stage tree is "
    "extracted and make.conf has been written. Continue to move on; to "
    "start a fresh cycle, re-run 'Preparing the disks'."
)


@dataclass(frozen=True)
class StageRunResult(RunResult):
    """A stage-step result whose finish-screen Back is renamed (task 17).

    :func:`~gentoo_install.ui.result_items` reads the optional
    ``back_label`` attribute to rename the finish screen's Back item;
    the action stays ``"back"`` (-> this step's start screen). Scoped to
    this step: plain :class:`~gentoo_install.runner.RunResult` results of
    every other step keep showing "Back".
    """

    back_label: str = RERUN_BACK_LABEL


# ---------------------------------------------------------------------------
# Pure helpers (fixture-tested; no commands, no network)
# ---------------------------------------------------------------------------

def parse_pointer_text(text: str) -> tuple[str, str, int] | None:
    """Parse a mirror's ``latest-stage3-amd64-<variant>.txt`` pointer file.

    Returns ``(relpath, filename, size_bytes)`` of the **last** matching
    line, or ``None`` when no usable line exists. A usable line has at
    least two whitespace-separated fields whose second field is a positive
    integer (the file size in bytes) and whose first field is a path
    ending in ``.tar.xz`` (the ``<timestamp>/stage3-...tar.xz`` relative
    path inside ``releases/amd64/autobuilds/``). Comment lines (``#``)
    and PGP signature lines (anything not matching that shape, e.g.
    ``.asc``/``.gpgsig`` entries) are ignored; malformed input yields
    ``None`` instead of raising.
    """
    found: tuple[str, str, int] | None = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        relpath, size_text = parts[0], parts[1]
        if not relpath.endswith(".tar.xz") or not size_text.isdigit():
            continue
        found = (relpath, relpath.rsplit("/", 1)[-1], int(size_text))
    return found


def pointer_url(mirror_base: str, variant: str) -> str:
    """The mirror's stage pointer file URL for ``variant``."""
    return (mirror_base.rstrip("/") + "/releases/amd64/autobuilds/"
            + f"latest-stage3-amd64-{variant}.txt")


def stage_download_url(mirror_base: str, pointer_relpath: str) -> str:
    """Full download URL of the stage file a pointer line refers to."""
    return (mirror_base.rstrip("/") + "/releases/amd64/autobuilds/"
            + pointer_relpath.lstrip("/"))


def makeopts_value(threads: int, ram_gib: int) -> int:
    """The lead-approved MAKEOPTS ``-j``/``-l`` value (Round 5, FINAL).

    ``-j`` == ``-l`` always. The value is ``threads - 1`` when RAM could
    max all threads (``floor(RAM/2) >= threads``), else ``floor(RAM/2)``
    (the handbook's 2 GiB per job). Guarded to at least 1. Examples:
    8 threads / 16 GiB -> 7; 32 threads / 12 GiB -> 6.
    """
    half = ram_gib // 2
    value = threads - 1 if half >= threads else half
    return max(1, value)


def ram_gib_from_meminfo(text: str) -> int:
    """``MemTotal`` from ``/proc/meminfo`` text, rounded to nearest GiB."""
    return round(parse_meminfo_kib(text) / (1024 * 1024))


def is_mounted(mounts_text: str, mountpoint: str = MOUNT_POINT) -> bool:
    """True when ``/proc/mounts``-format ``text`` mounts ``mountpoint``.

    Checks the mount-point field (second column) for an exact match;
    submounts under it do not count.
    """
    for line in mounts_text.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[1] == mountpoint:
            return True
    return False


def human_size(num_bytes: int) -> str:
    """Human-readable size: GiB at >= 1 GiB, else MiB (one decimal)."""
    if num_bytes >= 1024 ** 3:
        return f"{num_bytes / 1024 ** 3:.1f} GiB"
    return f"{num_bytes / 1024 ** 2:.1f} MiB"


def download_tool() -> str:
    """First available downloader: ``wget``, then ``curl``, then ``urllib``.

    Uses :func:`shutil.which`; the ``urllib`` fallback is in-process
    Python (no external tool).
    """
    if shutil.which("wget"):
        return "wget"
    if shutil.which("curl"):
        return "curl"
    return "urllib"


def find_stage_files(directory: str | Path) -> list[str]:
    """Sorted ``stage3-*.tar.xz`` file names directly in ``directory``."""
    try:
        return sorted(p.name for p in Path(directory).glob(STAGE_GLOB)
                     if p.is_file())
    except OSError:
        return []


def classify_manual_download(names: list[str]) -> str:
    """Classify stage files found in the target after the manual path.

    ``"none"`` (zero files), ``"ok"`` (exactly one) or ``"several"``
    (more than one -- the user should remove the extras via shell; retry
    re-checks).
    """
    if not names:
        return "none"
    if len(names) == 1:
        return "ok"
    return "several"


def is_systemd_stagefile(name: str) -> bool:
    """True for systemd stage files (out of scope, but continuable)."""
    return "systemd" in name


def edit_makeconf(text: str, *, jobs: str) -> str:
    """Edit ``make.conf`` text IN PLACE (pure); never overwrite the file.

    ``jobs`` is the computed MAKEOPTS value (e.g. ``"-j7 -l7"``). Rules
    (lead-approved Round 5 design):

    * ``COMMON_FLAGS``: an existing active assignment keeps its value but
      gains ``-march=native`` at the front when missing; when absent (or
      only commented out) ``COMMON_FLAGS="-march=native -O2 -pipe"`` is
      appended.
    * ``MAKEOPTS``: an existing active assignment's value is replaced
      with ``jobs``; when absent/commented out the line is appended.
    * ``RUSTFLAGS``: appended (``${RUSTFLAGS} -C target-cpu=native``)
      when absent/commented out; an existing active assignment is left
      alone.

    Commented-out lines are never touched; everything else is preserved
    byte-for-byte, and the result ends with exactly one trailing newline
    (a missing one is added; an existing one is kept).
    """
    lines = text.split("\n")
    appended: list[str] = []

    # (a) COMMON_FLAGS: ensure -march=native.
    idx = _active_line_index(lines, "COMMON_FLAGS")
    if idx is None:
        appended.append(COMMON_FLAGS_LINE)
    else:
        line = lines[idx]
        if MARCH_FLAG not in line:
            match = _assignment_head(line, "COMMON_FLAGS")
            rest = line[match.end():].lstrip()
            lines[idx] = match.group(0) + (
                f"{MARCH_FLAG} {rest}" if rest else MARCH_FLAG)

    # (b) MAKEOPTS: set to the computed value.
    idx = _active_line_index(lines, "MAKEOPTS")
    if idx is None:
        appended.append(f'MAKEOPTS="{jobs}"')
    else:
        line = lines[idx]
        indent = line[: len(line) - len(line.lstrip())]
        lines[idx] = f'{indent}MAKEOPTS="{jobs}"'

    # (c) RUSTFLAGS: append only when absent/commented out.
    if _active_line_index(lines, "RUSTFLAGS") is None:
        appended.append(RUSTFLAGS_LINE)

    if appended:
        if lines and lines[-1] == "":
            lines.pop()  # text ended with a newline: no extra blank line
        lines.extend(appended)
    new_text = "\n".join(lines)
    if lines and not new_text.endswith("\n"):
        new_text += "\n"
    return new_text


def _assignment_head(line: str, key: str) -> re.Match:
    """Match ``line``'s ``<indent>KEY = <optional quote>`` head (must match)."""
    match = re.match(rf"^(\s*{re.escape(key)}\s*=\s*)(['\"]?)", line)
    if match is None:  # pragma: no cover -- callers only pass active lines
        raise ValueError(f"not an active {key} assignment: {line!r}")
    return match


def _active_line_index(lines: list[str], key: str) -> int | None:
    """Index of the first ACTIVE (non-commented) ``key=`` line, else None."""
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
    for index, line in enumerate(lines):
        if pattern.match(line):
            return index
    return None


def _default_pointer_fetcher(url: str) -> str:
    """Fetch a pointer file over HTTPS with the stdlib (product path)."""
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read().decode("utf-8", errors="replace")


def download_with_urllib(url: str, dest: Path) -> None:
    """In-process download fallback (no external tool); streams to ``dest``."""
    with urllib.request.urlopen(url, timeout=60) as response:
        with dest.open("wb") as out:
            shutil.copyfileobj(response, out)


def _size_text(path: Path) -> str:
    """Human-readable size of a just-downloaded file (best effort)."""
    try:
        return human_size(path.stat().st_size)
    except OSError:
        return "size unknown"


def _read_proc_mounts() -> str:
    return Path(MOUNTS_PATH).read_text(encoding="utf-8", errors="replace")


def _read_meminfo() -> str:
    return Path(MEMINFO_PATH).read_text(encoding="utf-8", errors="replace")


def _cpu_count() -> int:
    return os.cpu_count() or 1


def _print_suspended(lines, suspended) -> None:
    """Print ``lines`` on the real terminal while the TUI is suspended."""
    with suspended():
        for line in lines:
            sys.stdout.write(line + "\n")
        sys.stdout.flush()


# ---------------------------------------------------------------------------
# The step
# ---------------------------------------------------------------------------

class StageFileStep(Step):
    id = "stage_file"
    title = "The stage file"
    # Task 17 (honest status line): re-entering a completed stage step
    # offers only Continue -- the download/extract/write cycle is not
    # redone (the flags persist until 'Preparing the disks' is re-run).
    # The wizard's default "running again redoes this step" wording
    # would be false here.
    completed_status = (
        "Status: [completed] — re-entering offers only Continue; the "
        "download/extract/write cycle is not redone; later completed "
        "steps stay marked completed.")
    description = (
        "Sync the clock (chronyd -q), then get the stage3 archive into "
        "/mnt/gentoo: download it from a defined mirror, or browse the "
        "mirrors manually with links. The archive is extracted with the "
        "handbook tar command, and the target's make.conf is edited in "
        "place (COMMON_FLAGS -march=native, MAKEOPTS, RUSTFLAGS)."
    )

    def __init__(self, *, mounts_reader=None, meminfo_reader=None,
                 cpu_count_fn=None, pointer_fetcher=None, stage_dir=None):
        # Injectable read-only data sources / fetchers (tests use
        # fixtures; see DisksStep's injectable readers):
        #   mounts_reader() -> str      (/proc/mounts text)
        #   meminfo_reader() -> str     (/proc/meminfo text)
        #   cpu_count_fn() -> int       (thread count)
        #   pointer_fetcher(url) -> str (pointer file text; raises on failure)
        #   stage_dir: str | Path       (target directory, default /mnt/gentoo)
        self._mounts_reader = mounts_reader or _read_proc_mounts
        self._meminfo_reader = meminfo_reader or _read_meminfo
        self._cpu_count_fn = cpu_count_fn or _cpu_count
        self._pointer_fetcher = pointer_fetcher or _default_pointer_fetcher
        self._stage_dir = (Path(stage_dir) if stage_dir is not None
                           else Path(MOUNT_POINT))

    # -- entry point -------------------------------------------------------

    def run(self, ctx: StepContext) -> RunResult:
        log_path = runner.ensure_step_log(ctx, self.id)
        if ctx.ui is None:
            return self._result(
                ctx, returncode=1,
                message="gentoo-install stage: no UI available.",
                summary="The stage file step needs a UI; nothing was done.")

        # 1. The target must be mounted (read-only /proc/mounts check --
        #    no commands). This also covers the manual-disk path.
        try:
            mounts_text = self._mounts_reader()
        except OSError as exc:
            return self._result(
                ctx, returncode=1,
                message=f"gentoo-install stage: could not read "
                        f"{MOUNTS_PATH}: {exc}",
                summary=[f"Could not read {MOUNTS_PATH}: {exc}",
                         NOT_MOUNTED_SUMMARY])
        if not is_mounted(mounts_text, MOUNT_POINT):
            return self._result(
                ctx, returncode=1,
                message="gentoo-install stage: /mnt/gentoo is not mounted.",
                summary=[NOT_MOUNTED_SUMMARY])

        # 2. Time sync: show the date before and after chronyd -q.
        sync_failure = self._time_sync(ctx, log_path)
        if sync_failure is not None:
            return sync_failure

        # 3. Window A -> (download | manual) -> post-download -> window B.
        selection = {"variant": DEFAULT_VARIANT, "mirror": 0}
        stage_state: dict = {"variant": DEFAULT_VARIANT,
                             "mirror_base": MIRRORS[0][1],
                             # The stage-file NAME is inherited from any
                             # earlier run of this step (same mechanism
                             # as the flags below), so the resume path
                             # (guarded window A -> Continue -> post-
                             # download window) can see the archive that
                             # is already on disk instead of losing its
                             # name at every step entry.
                             "stage_file": self._prior_stage_file(ctx),
                             "make_conf_written":
                                 self._prior_make_conf_written(ctx),
                             # Lead-approved rule (task 16): ONE
                             # Prepare-the-disks cycle = exactly one
                             # download + one extraction. Both flags are
                             # inherited from any earlier run of this
                             # step (so the guards survive step re-entry
                             # and the resume path works across restarts)
                             # and cleared by the disks step on successful
                             # completion. They are monotonic: an
                             # extracted cycle is always a downloaded one.
                             "extracted": self._prior_extracted(ctx),
                             "downloaded": self._prior_downloaded(ctx)}
        self._record_state(ctx, stage_state)
        window = "A"
        while True:
            if window == "A":
                action = self._window_a(ctx, selection, stage_state, log_path)
                if action == "download":
                    failure = self._auto_download(
                        ctx, selection, log_path, stage_state)
                    if failure is not None:
                        return failure
                    window = "post"
                elif action == "continue":
                    # Staged Continue (task 17, the lead's refinement of
                    # the task-16 resume path): Continue leads to the next
                    # INCOMPLETE part of the step -- window B when the
                    # stage tree is extracted but make.conf is not written
                    # yet, the post-download window when it is not
                    # extracted yet, or the already-complete finish screen
                    # when ALL parts are done.
                    if stage_state.get("extracted") \
                            and stage_state.get("make_conf_written"):
                        return self._result(
                            ctx, returncode=0,
                            message="gentoo-install stage: the stage file "
                                    "step is already complete.",
                            summary=[STAGE_ALREADY_COMPLETE_SUMMARY])
                    if stage_state.get("extracted"):
                        window = "B"
                    else:
                        window = "post"
                else:  # "manual"
                    outcome = self._manual_flow(
                        ctx, selection, stage_state, log_path)
                    if isinstance(outcome, RunResult):
                        return outcome
                    if outcome == "back":
                        continue
                    window = "post"
            elif window == "post":
                # The post-download window is forward-only now (task 17):
                # it returns "extract" or nothing else; any other outcome
                # just re-shows it.
                action = self._post_download_window(
                    ctx, stage_state, log_path)
                if action == "extract":
                    failure = self._extract(ctx, stage_state, log_path)
                    if failure is not None:
                        return failure
                    window = "B"
            else:  # window B (make.conf): the step ends here -- the setup
                # screens are forward-only now (task 17), window B has no
                # Back item and always returns the step's final result.
                return self._window_b(ctx, stage_state, log_path)

    # -- helpers -------------------------------------------------------------

    def _log_path(self, ctx: StepContext) -> Path:
        return runner.ensure_step_log(ctx, self.id)

    def _result(self, ctx: StepContext, *, returncode: int, message: str,
                 summary) -> RunResult:
        base = runner.log_message(message, log_path=self._log_path(ctx),
                                  dry_run=ctx.dry_run, command=[self.id])
        summary_text = "\n".join(summary) if isinstance(summary, list) \
            else summary
        # StageRunResult carries the task-17 back_label, so every finish
        # screen of THIS step shows "re-run: The stage file" instead of
        # "Back" (the rename is scoped to this step).
        return StageRunResult(command=base.command, returncode=returncode,
                              log_path=base.log_path, dry_run=ctx.dry_run,
                              summary=summary_text)

    def _record_state(self, ctx: StepContext, stage_state: dict) -> None:
        # Task 17 (Ctrl+C resume guarantee): the flags are persisted to
        # disk IMMEDIATELY on every change -- the wizard's save callback
        # (StepContext.save) writes the state file right now. Without it
        # a kill between two wizard-level saves would lose mid-step
        # progress (the flags used to live in memory only).
        if ctx.state is not None:
            ctx.state.data["stage"] = dict(stage_state)
        save = getattr(ctx, "save", None)
        if save is not None:
            save()

    @staticmethod
    def _prior_flag(ctx: StepContext, key: str) -> bool:
        """A persisted boolean flag from earlier runs of this step."""
        if ctx.state is None:
            return False
        prior = ctx.state.data.get("stage")
        return bool(isinstance(prior, dict) and prior.get(key))

    @staticmethod
    def _prior_extracted(ctx: StepContext) -> bool:
        """The persisted ``extracted`` flag from earlier stage runs."""
        return StageFileStep._prior_flag(ctx, "extracted")

    @staticmethod
    def _prior_downloaded(ctx: StepContext) -> bool:
        """The persisted ``downloaded`` flag (monotonic: task 16).

        ``extracted`` implies ``downloaded``, so a persisted state with
        only ``extracted`` (e.g. written by an older version of the
        script) still seeds the download lock.
        """
        return (StageFileStep._prior_flag(ctx, "downloaded")
                or StageFileStep._prior_flag(ctx, "extracted"))

    @staticmethod
    def _prior_make_conf_written(ctx: StepContext) -> bool:
        """The persisted ``make_conf_written`` flag (resume path, task 16)."""
        return StageFileStep._prior_flag(ctx, "make_conf_written")

    @staticmethod
    def _prior_stage_file(ctx: StepContext) -> str | None:
        """The persisted stage-file NAME from earlier runs (resume path).

        Seeded at step entry like the flags, so a restart after a
        successful download still knows the archive's name in the post-
        download window. Returns None when nothing usable is recorded.
        """
        if ctx.state is None:
            return None
        prior = ctx.state.data.get("stage")
        name = prior.get("stage_file") if isinstance(prior, dict) else None
        return name if isinstance(name, str) and name else None

    def _shell_escape(self, ctx: StepContext) -> None:
        runner.run_shell(suspend=ctx.suspended, dry_run=ctx.dry_run)

    def _time_sync(self, ctx: StepContext,
                   log_path: Path) -> RunResult | None:
        """Show the date, run ``chronyd -q``, show the date after.

        A chronyd failure (missing binary, network) fails the step
        gracefully through the established error handling -- never a
        crash. Returns None on success (or in dry-run, where the runner
        prints its notice instead of executing).
        """
        before = datetime.now().isoformat(sep=" ", timespec="seconds")
        _print_suspended([f"Date before time sync: {before}"], ctx.suspended)
        result = runner.run_command(CHRONYD_CMD, log_path=log_path,
                                    dry_run=ctx.dry_run,
                                    suspend=ctx.suspended)
        after = datetime.now().isoformat(sep=" ", timespec="seconds")
        _print_suspended([f"Date after time sync: {after}", UTC_NOTE],
                         ctx.suspended)
        runner.log_message(
            f"chronyd -q exited with {result.returncode}; "
            f"date before: {before}; date after: {after}",
            log_path=log_path, dry_run=ctx.dry_run, command=[self.id])
        if result.returncode != 0:
            return self._result(
                ctx, returncode=result.returncode,
                message="gentoo-install stage: chronyd -q failed "
                        f"(exit code {result.returncode}).",
                summary=[
                    f"Time sync failed: chronyd -q exited with "
                    f"{result.returncode}.",
                    "Check the network/DNS in the shell (or run chronyd "
                    "manually), then retry. The step log and the exit "
                    "code are shown on the result screen.",
                ])
        return None

    # -- window A (stage file & mirror) --------------------------------------

    def _window_a(self, ctx: StepContext, selection: dict,
                   stage_state: dict, log_path: Path) -> str:
        """Setup window A: variant, mirror, download, manual, shell.

        Returns ``"download"``, ``"manual"`` or ``"continue"`` (guarded
        window A, task 16).

        Round 5 task 17 (two-back model): the setup screens are
        FORWARD-ONLY -- there is no Back item, and ``b``/Esc is ignored
        like the quit key (the screen is re-showed). StepBack is no
        longer raised from this step's screens; the only ways back are
        completing the step (finish screen: "re-run: The stage file")
        or leaving the installer.

        Guarded mode (task 16): while the ``downloaded`` flag is set the
        variant toggle, the mirror cycle and BOTH download paths are
        hidden; the window shows only the guidance note
        (:data:`DOWNLOAD_GUARD_NOTE`) and the staged "Continue" item
        (task 17: ALWAYS present -- it leads to the next incomplete part
        of the step, or to the already-complete finish screen).
        """
        guarded = bool(stage_state.get("downloaded"))
        pointer = None
        pointer_error = None
        if not ctx.dry_run and not guarded:
            pointer, pointer_error = self._fetch_pointer(
                ctx, selection, log_path)
        while True:
            if guarded:
                sections = [[DOWNLOAD_GUARD_NOTE]]
                items = self._window_a_guarded_items()
            else:
                sections = self._window_a_sections(
                    ctx, selection, pointer, pointer_error)
                items = self._window_a_items(selection)
            outcome = ctx.ui.show_menu(
                (), self.title, items,
                info_sections=sections, quit_hint=QUIT_HINT)
            if outcome.kind == "select" and outcome.index is not None:
                if guarded:
                    # Dispatch by label (robust against item drift).
                    label = (items[outcome.index]
                             if 0 <= outcome.index < len(items) else None)
                    if label == "Continue":
                        return "continue"
                    if label == "Shell escape":
                        self._shell_escape(ctx)
                        continue
                    continue  # task 17: no Back item -- re-show.
                index = outcome.index
                if index == 0:  # stage variant toggle
                    selection["variant"] = self._other_variant(
                        selection["variant"])
                    stage_state["variant"] = selection["variant"]
                    self._record_state(ctx, stage_state)
                    if not ctx.dry_run:
                        pointer, pointer_error = self._fetch_pointer(
                            ctx, selection, log_path)
                    continue
                if index == 1:  # mirror cycle
                    selection["mirror"] = (selection["mirror"] + 1) \
                        % len(MIRRORS)
                    stage_state["mirror_base"] = \
                        MIRRORS[selection["mirror"]][1]
                    self._record_state(ctx, stage_state)
                    if not ctx.dry_run:
                        pointer, pointer_error = self._fetch_pointer(
                            ctx, selection, log_path)
                    continue
                if index == 2:
                    return "download"
                if index == 3:
                    return "manual"
                if index == 4:
                    self._shell_escape(ctx)
                    continue
                continue  # task 17: no Back item -- re-show.
            if outcome.kind == "shell":
                self._shell_escape(ctx)
                continue
            # quit / back / unknown: forward-only setup screen (task 17)
            # -- re-show (b/Esc is ignored like the quit key).
            continue

    @staticmethod
    def _other_variant(variant: str) -> str:
        index = VARIANTS.index(variant) if variant in VARIANTS else 0
        return VARIANTS[(index + 1) % len(VARIANTS)]

    @staticmethod
    def _window_a_guarded_items() -> list[str]:
        """Guarded window A menu (tasks 16 + 17).

        The staged "Continue" is ALWAYS present (task 17): it leads to
        the next incomplete part of the step -- the post-download window
        (stage tree not extracted yet), window B (extracted, make.conf
        not written yet) or, when the step is complete, the
        already-complete finish screen. There is NO Back item (two-back
        model, task 17).
        """
        return ["Continue", "Shell escape"]

    @staticmethod
    def _window_a_items(selection: dict) -> list[str]:
        variant = selection["variant"]
        label, base = MIRRORS[selection["mirror"]]
        # Task 17: no Back item -- the setup screens are forward-only.
        return [
            f"Stage variant: {variant}"
            + (" [default]" if variant == DEFAULT_VARIANT else ""),
            f"Mirror: {label} — {base}"
            + (" [default]" if selection["mirror"] == 0 else ""),
            "Download stage file",
            "Do it manually (links)",
            "Shell escape",
        ]

    @staticmethod
    def _window_a_sections(ctx: StepContext, selection: dict,
                            pointer, pointer_error) -> list:
        label, base = MIRRORS[selection["mirror"]]
        sections = [[
            f"Mirror: {label} — {base} "
            f"({selection['mirror'] + 1} of {len(MIRRORS)})",
            f"Stage variant: {selection['variant']}",
            "Select the variant or the mirror to change the discovered "
            "stage file; the info section below shows what it resolves to.",
        ]]
        if ctx.dry_run:
            sections.append([
                "[dry-run] pointer file not fetched; nothing is "
                "downloaded in dry-run.",
            ])
        elif pointer_error is not None:
            sections.append([
                f"Could not fetch the stage file pointer: {pointer_error}",
                "The manual path ('Do it manually (links)') remains "
                "available; fix the network in the shell and re-enter "
                "this window to retry.",
            ])
        elif pointer is not None:
            relpath, filename, size = pointer
            sections.append([
                f"Stage file: {filename}",
                f"Size: {human_size(size)}",
                f"Download: {stage_download_url(base, relpath)}",
            ])
        else:  # pragma: no cover -- defensive
            sections.append(["Stage file: (unknown)"])
        return sections

    def _fetch_pointer(self, ctx: StepContext, selection: dict,
                       log_path: Path):
        """Fetch + parse the pointer file for the current selection.

        Returns ``(parsed, error)``: ``parsed`` is the
        ``(relpath, filename, size)`` tuple or None; ``error`` is a
        human-readable message (shown in window A's info section) or
        None. Never raises.
        """
        base = MIRRORS[selection["mirror"]][1]
        url = pointer_url(base, selection["variant"])
        try:
            # Suspend the TUI while the (blocking) fetch runs, like every
            # other product operation.
            with ctx.suspended():
                text = self._pointer_fetcher(url)
        except Exception as exc:  # URLError/OSError/injected failures: show, don't crash
            runner.log_message(f"pointer file fetch failed: {url}: {exc}",
                               log_path=log_path, dry_run=ctx.dry_run,
                               command=[self.id])
            return None, f"{type(exc).__name__}: {exc}"
        parsed = parse_pointer_text(text)
        if parsed is None:
            runner.log_message(
                f"pointer file contained no usable stage3 line: {url}",
                log_path=log_path, dry_run=ctx.dry_run, command=[self.id])
            return None, f"no stage3 line found in {url}"
        relpath, filename, size = parsed
        runner.log_message(
            f"pointer file OK: {url} -> {filename} ({human_size(size)})",
            log_path=log_path, dry_run=ctx.dry_run, command=[self.id])
        return parsed, None

    # -- auto download ---------------------------------------------------------

    def _auto_download(self, ctx: StepContext, selection: dict,
                       log_path: Path, stage_state: dict) -> RunResult | None:
        """Download the stage file into the target; None = success.

        Uses the first tool that exists (wget, curl, then the in-process
        urllib fallback; :func:`download_tool`). wget/curl run through
        the runner (TUI suspended, streamed); the urllib fallback is
        in-process. Dry-run appends a notice and executes nothing.
        """
        base = MIRRORS[selection["mirror"]][1]
        if ctx.dry_run:
            runner.log_message(
                "stage file download skipped; the pointer file would be "
                f"{pointer_url(base, selection['variant'])}",
                log_path=log_path, dry_run=True, command=[self.id])
            return None
        pointer, error = self._fetch_pointer(ctx, selection, log_path)
        if pointer is None:
            return self._result(
                ctx, returncode=1,
                message="gentoo-install stage: could not fetch the stage "
                        "file pointer.",
                summary=[f"Could not fetch the pointer file: {error}.",
                         "Use 'Do it manually (links)', or fix the network "
                         "in the shell and retry."])
        relpath, filename, _size = pointer
        url = stage_download_url(base, relpath)
        dest = self._stage_dir / filename
        tool = download_tool()
        runner.log_message(f"download tool: {tool}; url: {url}; "
                           f"destination: {dest}",
                           log_path=log_path, dry_run=ctx.dry_run,
                           command=[self.id])
        if tool == "wget":
            argv = ["wget", "-O", str(dest), url]
        elif tool == "curl":
            argv = ["curl", "-f", "-L", "-o", str(dest), url]
        else:
            argv = None
        started = time.monotonic()
        if argv is not None:
            # log_output=False (task 15): wget/curl progress output stays
            # on the terminal only; a short size/duration summary is
            # logged after a successful download instead.
            result = runner.run_command(argv, log_path=log_path,
                                        dry_run=False, suspend=ctx.suspended,
                                        log_output=False)
            if result.returncode != 0:
                return self._result(
                    ctx, returncode=result.returncode,
                    message=f"gentoo-install stage: {tool} exited with "
                            f"{result.returncode} while downloading "
                            f"{url}.",
                    summary=[f"The download failed ({tool} exit code "
                             f"{result.returncode}).",
                             "Retry, switch the mirror, or use 'Do it "
                             "manually (links)'."])
        else:
            try:
                with ctx.suspended():
                    download_with_urllib(url, dest)
            except Exception as exc:
                return self._result(
                    ctx, returncode=1,
                    message=f"gentoo-install stage: urllib download of "
                            f"{url} failed: {exc}",
                    summary=[f"The in-process download failed: {exc}.",
                             "Retry, switch the mirror, or use 'Do it "
                             "manually (links)'."])
        elapsed = time.monotonic() - started
        stage_state["stage_file"] = filename
        # Task 16: the download lock. Only a SUCCESSFUL completion sets
        # the flag (failure paths returned above; dry-run returned
        # earlier), so a retry stays possible until a file really landed.
        stage_state["downloaded"] = True
        self._record_state(ctx, stage_state)
        runner.log_message(
            f"stage file downloaded: {dest} "
            f"({_size_text(dest)}; took {elapsed:.1f} s)",
            log_path=log_path, dry_run=ctx.dry_run, command=[self.id])
        return None

    # -- manual path (links) ----------------------------------------------------

    def _manual_flow(self, ctx: StepContext, selection: dict,
                     stage_state: dict, log_path: Path):
        """The 'Do it manually (links)' path.

        Returns ``"back"`` (window A), ``"ok"`` (proceed to the
        post-download window) or a failure :class:`RunResult`.
        """
        if not self._links_instructions(ctx, selection):
            return "back"
        result = runner.run_command(
            ["links", LINKS_URL], log_path=log_path,
            dry_run=ctx.dry_run, suspend=ctx.suspended,
            cwd=self._stage_dir)
        runner.log_message(f"links exited with {result.returncode}",
                           log_path=log_path, dry_run=ctx.dry_run,
                           command=[self.id])
        if ctx.dry_run:
            # Nothing was downloaded; verification is skipped (dry-run
            # executes nothing and must not fail on the missing file).
            return "ok"
        names = find_stage_files(self._stage_dir)
        status = classify_manual_download(names)
        if status == "none":
            return self._result(
                ctx, returncode=1,
                message="gentoo-install stage: nothing was downloaded to "
                        f"{MOUNT_POINT}.",
                summary=["Nothing was downloaded: no stage3-*.tar.xz file "
                         f"was found in {MOUNT_POINT} after links exited.",
                         "Retry and download the stage file with links "
                         "(press d on the stage3-*.tar.xz file), or use "
                         "the automatic download path."])
        if status == "several":
            return self._result(
                ctx, returncode=1,
                message="gentoo-install stage: several stage files were "
                        f"downloaded to {MOUNT_POINT}.",
                summary=[f"Found {len(names)} stage3-*.tar.xz files: "
                         + ", ".join(names),
                         "Remove the extras via shell escape, then retry "
                         "(retry re-checks)."])
        name = names[0]
        if is_systemd_stagefile(name):
            if not self._systemd_warning(ctx):
                return "back"
        stage_state["stage_file"] = name
        # Task 16: the download lock -- classify found exactly one stage
        # file, so the download half of the cycle is done. (Failure
        # statuses returned above; dry-run returned earlier.)
        stage_state["downloaded"] = True
        self._record_state(ctx, stage_state)
        runner.log_message(f"manual path: stage file found: {name}",
                           log_path=log_path, dry_run=ctx.dry_run,
                           command=[self.id])
        return "ok"

    def _links_instructions(self, ctx: StepContext, selection: dict) -> bool:
        """Boxed instruction screen before launching links.

        True = open links, False = Back (window A). Back is NOT
        pre-selected here (the instructions are informational, not a
        warning); the quit key is ignored (``QUIT_HINT``).
        """
        variant = selection["variant"]
        sections = [[
            "How to download the stage file manually with links:",
            "1. Choose a mirror on the list (the three defined mirrors "
            "are shown on the previous screen).",
            "2. Navigate to releases/amd64/autobuilds/.",
            f"3. Enter current-stage3-amd64-{variant}/.",
            "4. Press d on the stage3-*.tar.xz file to download it "
            f"(it lands in {MOUNT_POINT}).",
            "5. Press q to quit links when done.",
        ]]
        while True:
            outcome = ctx.ui.show_menu(
                (), "Do it manually (links)",
                ["Open links and download the stage file", "Back"],
                info_sections=sections, selected=0, quit_hint=QUIT_HINT)
            if outcome.kind == "select" and outcome.index is not None:
                if outcome.index == 0:
                    return True
                return False
            if outcome.kind == "shell":
                self._shell_escape(ctx)
                continue
            if outcome.kind == "back":
                return False
            # quit / unknown: setup screen -- re-show.
            continue

    def _systemd_warning(self, ctx: StepContext) -> bool:
        """systemd stage file warning (out of scope; lead-approved).

        True = Continue, False = Back (window A). Back is pre-selected,
        like the disks notice window.
        """
        info = [
            "WARNING: the downloaded stage file is a systemd stage file.",
            "systemd stage files are out of scope for this script (it "
            "targets OpenRC). You can continue, but the rest of the "
            "installation expects the OpenRC stage files.",
        ]
        while True:
            outcome = ctx.ui.show_menu(
                (), "Warning", ["Continue", "Back"], info_lines=info,
                selected=1, quit_hint=QUIT_HINT)
            if outcome.kind == "select" and outcome.index is not None:
                return outcome.index == 0
            if outcome.kind == "shell":
                self._shell_escape(ctx)
                continue
            return False

    # -- post-download window ---------------------------------------------------

    def _post_download_window(self, ctx: StepContext, stage_state: dict,
                               log_path: Path) -> str:
        """Post-download window: extract / shell (task 16 + 17 shape).

        Returns ``"extract"`` -- the ONLY exit now: under the two-back
        model (task 17) the setup screens are forward-only, so there is
        no Back item and ``b``/Esc is ignored like the quit key (the
        screen is re-showed). Extraction failures are handled by the
        caller via :meth:`_extract`, which returns the established
        failure :class:`RunResult`.

        The "Delete stage file and download a new" item is GONE entirely
        (lead decision, task 16: pointless under the one-download +
        one-extraction rule -- changing the stage variant or starting over
        means re-running "Preparing the disks"). Menu shape: 2 items
        unguarded [Extract stage file, Shell escape], 1 guarded
        [Shell escape].

        Re-extraction guard (task 15, lead's model): once the ``extracted``
        flag is set, "Extract stage file" is NOT offered -- a guidance
        line tells the user that extracting again requires re-running
        "Preparing the disks" (which recreates a fresh /mnt/gentoo and
        clears the flag). Under task 17's forward-only navigation this
        guarded shape is defensive: the staged Continue routes an
        extracted cycle to window B, never back here.
        """
        name = stage_state.get("stage_file")
        shown = f"{self._stage_dir}/{name}" if name else "<stage file>"
        if name:
            name_line = f"Stage file: {name}"
        elif ctx.dry_run:
            name_line = "[dry-run] no stage file was downloaded (dry-run)."
        else:
            # Defensive only: in a real run the name is always known
            # (the download paths set it; the entry seed inherits the
            # persisted one), so this branch must never produce dry-run
            # text in a real run.
            name_line = "Stage file: <unknown>"
        info = [
            name_line,
            f"Extraction command: tar xpvf {shown} "
            "--xattrs-include='*.*' --numeric-owner "
            f"-C {self._stage_dir}",
        ]
        extracted = bool(stage_state.get("extracted"))
        if extracted:
            info.append(EXTRACTION_GUARD_NOTE)
            items = ["Shell escape"]
        else:
            items = ["Extract stage file",
                     "Shell escape"]
        while True:
            outcome = ctx.ui.show_menu(
                (), "Stage file downloaded", items, info_lines=info,
                selected=0, quit_hint=QUIT_HINT)
            if outcome.kind == "select" and outcome.index is not None:
                # Dispatch by label: the item list is guarded (1 item)
                # or unguarded (2 items), so fixed indices would drift.
                label = (items[outcome.index]
                         if 0 <= outcome.index < len(items) else None)
                if label == "Extract stage file":
                    return "extract"
                if label == "Shell escape":
                    self._shell_escape(ctx)
                    continue
                continue  # task 17: no Back item -- re-show.
            if outcome.kind == "shell":
                self._shell_escape(ctx)
                continue
            # quit / back / unknown: forward-only setup screen (task 17)
            # -- re-show.
            continue

    def _extract(self, ctx: StepContext, stage_state: dict,
                  log_path: Path) -> RunResult | None:
        """Run the exact handbook extraction command; None = success.

        Dry-run appends a notice and executes nothing.
        """
        name = stage_state.get("stage_file")
        if ctx.dry_run:
            runner.log_message("tar extraction skipped; nothing was "
                               "extracted.",
                               log_path=log_path, dry_run=True,
                               command=[self.id])
            return None
        if not name:  # pragma: no cover -- defensive: always set before
            return self._result(  # the post-download window in real runs
                ctx, returncode=1,
                message="gentoo-install stage: no stage file is known.",
                summary=["Download the stage file first (window A)."])
        dest = Path(self._stage_dir) / name
        argv = ["tar", "xpvf", str(dest), "--xattrs-include=*.*",
                "--numeric-owner", "-C", str(self._stage_dir)]
        # log_output=False (task 15): tar's progress chatter stays on
        # the terminal only; command + exit status are still logged.
        result = runner.run_command(argv, log_path=log_path,
                                    dry_run=False, suspend=ctx.suspended,
                                    log_output=False)
        if result.returncode != 0:
            return self._result(
                ctx, returncode=result.returncode,
                message=f"gentoo-install stage: tar exited with "
                        f"{result.returncode} while extracting {dest}.",
                summary=[f"The extraction failed (tar exit code "
                         f"{result.returncode}).",
                         "The stage file may be corrupt or incomplete -- "
                         "re-run 'Preparing the disks' to start a fresh "
                         "cycle (fresh /mnt/gentoo), then download and "
                         "extract again."])
        runner.log_message(f"stage file extracted into {self._stage_dir}",
                           log_path=log_path, dry_run=ctx.dry_run,
                           command=[self.id])
        # Lead's model (task 15): the extraction guard is set here and
        # lifted only by a successful "Preparing the disks" run, which
        # clears this flag (see disks.py's _clear_stage_guard_flags).
        stage_state["extracted"] = True
        self._record_state(ctx, stage_state)
        return None

    # -- window B (make.conf) ----------------------------------------------------

    def _window_b(self, ctx: StepContext, stage_state: dict,
                  log_path: Path) -> RunResult:
        """Setup window B: show the make.conf values, then write them.

        Returns the final success :class:`RunResult` after "Write
        make.conf" (the step is finished; rc 0 unlocks "Installing base
        system") or a failure :class:`RunResult` when the values cannot
        be computed. Under the two-back model (task 17) window B is
        forward-only: no Back item, ``b``/Esc ignored (re-show) -- the
        step always ends here with a result.
        """
        try:
            threads = int(self._cpu_count_fn())
            ram_gib = ram_gib_from_meminfo(self._meminfo_reader())
        except (ValueError, OSError, TypeError) as exc:
            return self._result(
                ctx, returncode=1,
                message=f"gentoo-install stage: could not detect CPU/RAM "
                        f"for MAKEOPTS: {exc}",
                summary=[f"Could not detect the thread count or RAM: {exc}.",
                         "make.conf was not written."])
        if threads < 1:
            threads = 1
        jobs = makeopts_value(threads, ram_gib)
        jobs_value = f"-j{jobs} -l{jobs}"
        makeconf = Path(self._stage_dir) / "etc" / "portage" / "make.conf"
        sections = [[
            f"CPU threads: {threads}",
            f"RAM: {ram_gib} GiB",
            f"MAKEOPTS will be: MAKEOPTS=\"{jobs_value}\"",
            f"COMMON_FLAGS will contain {MARCH_FLAG} (appended line when "
            f"absent: {COMMON_FLAGS_LINE})",
            f"RUSTFLAGS appended when absent: {RUSTFLAGS_LINE}",
            f"File: {makeconf} (edited in place, never overwritten)",
        ]]
        while True:
            outcome = ctx.ui.show_menu(
                (), "make.conf",
                ["Write make.conf", "Shell escape"],
                info_sections=sections, selected=0, quit_hint=QUIT_HINT)
            if outcome.kind == "select" and outcome.index is not None:
                if outcome.index == 0:
                    failure = self._write_makeconf(
                        ctx, makeconf, jobs_value, log_path)
                    if failure is not None:
                        return failure
                    written = not ctx.dry_run
                    if written:
                        # Only a real write may claim the flag; dry-run
                        # writes nothing and must not record a false claim.
                        stage_state["make_conf_written"] = True
                        self._record_state(ctx, stage_state)
                    if written:
                        summary = [
                            f"Stage file extracted into {self._stage_dir}.",
                            f"make.conf written: MAKEOPTS=\"{jobs_value}\" "
                            f"({threads} threads, {ram_gib} GiB RAM).",
                            "'Installing base system' is now unlocked.",
                        ]
                    else:
                        summary = [
                            "[dry-run] nothing was executed: no download, "
                            "no extraction, no make.conf write.",
                            f"make.conf would contain: MAKEOPTS=\""
                            f"{jobs_value}\" ({threads} threads, "
                            f"{ram_gib} GiB RAM).",
                        ]
                    if written:
                        message = ("gentoo-install stage: stage file "
                                   "extracted and make.conf written.")
                    else:
                        message = ("gentoo-install stage: [dry-run] flow "
                                   "completed; nothing was written.")
                    return self._result(
                        ctx, returncode=0, message=message,
                        summary=summary)
                if outcome.index == 1:
                    self._shell_escape(ctx)
                    continue
                continue  # task 17: no Back item -- re-show.
            if outcome.kind == "shell":
                self._shell_escape(ctx)
                continue
            # quit / back / unknown: forward-only setup screen (task 17)
            # -- re-show.
            continue

    def _write_makeconf(self, ctx: StepContext, makeconf: Path,
                        jobs_value: str, log_path: Path) -> RunResult | None:
        """Write make.conf IN PLACE (never overwrite); None = written.

        Dry-run appends a notice and writes nothing.
        """
        if ctx.dry_run:
            runner.log_message(
                f"make.conf not written; it would contain "
                f"MAKEOPTS=\"{jobs_value}\" plus the COMMON_FLAGS/"
                f"RUSTFLAGS lines.",
                log_path=log_path, dry_run=True, command=[self.id])
            return None
        try:
            text = makeconf.read_text(encoding="utf-8", errors="replace") \
                if makeconf.is_file() else ""
            new_text = edit_makeconf(text, jobs=jobs_value)
            makeconf.parent.mkdir(parents=True, exist_ok=True)
            makeconf.write_text(new_text, encoding="utf-8")
        except OSError as exc:
            return self._result(
                ctx, returncode=1,
                message=f"gentoo-install stage: could not write "
                        f"{makeconf}: {exc}",
                summary=[f"make.conf was not written: {exc}.",
                         "Check the target is mounted and retry."])
        runner.log_message(f"make.conf written: {makeconf}",
                           log_path=log_path, dry_run=ctx.dry_run,
                           command=[self.id])
        return None


__all__ = [
    "CHRONYD_CMD",
    "DEFAULT_VARIANT",
    "DOWNLOAD_GUARD_NOTE",
    "EXTRACTION_GUARD_NOTE",
    "LINKS_URL",
    "MARCH_FLAG",
    "MIRRORS",
    "MOUNT_POINT",
    "RERUN_BACK_LABEL",
    "STAGE_ALREADY_COMPLETE_SUMMARY",
    "STAGE_GLOB",
    "VARIANTS",
    "StageFileStep",
    "classify_manual_download",
    "download_tool",
    "download_with_urllib",
    "edit_makeconf",
    "find_stage_files",
    "human_size",
    "is_mounted",
    "is_systemd_stagefile",
    "makeopts_value",
    "parse_pointer_text",
    "pointer_url",
    "ram_gib_from_meminfo",
    "UTC_NOTE",
    "stage_download_url",
]