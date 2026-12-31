# SPEC.md — Gentoo Install Script

A user-friendly installer for Gentoo (AMD64), covering the Gentoo Handbook
from **"About the installation"** to **"Finalizing"**
(https://wiki.gentoo.org/wiki/Handbook:AMD64). The lead's primary use case is
installing Gentoo on machines himself.

Rules, roles and the round workflow live in `AGENTS.md`. This file is the
project's memory: decisions, rounds, implementation notes and release records.
A new manager session should be able to pick up from this file alone.

---

## Current state

- **Branch:** `dev` (created 2026-12-31 from `master`).
- **Current round:** Round 2 (navigation: go back / redo steps) —
  drafted, awaiting lead approval.
- **Next step:** lead approves/edits Round 2; then manager delegates a
  coder, then a reviewer, then commits and pushes `dev`.
- **Releases:** none.

## Releases

_(None yet. When the lead declares a release, record here: date, rounds
included, `dev` → `master` merge, and tag name — in chronological order.)_

---

## How rounds are recorded

Each round gets a dated section, in chronological order:

```
## Round N — <title>
- Status: proposed | in progress | coder done | review | fix round | done | blocked
- Handbook section(s): ...
- Lead decisions: ... (dated; superseded decisions kept, marked SUPERSEDED)
- Goal: ...
- Tasks: ...
- Safety / critical commands: ... (must be simulated, or lead permission needed)
- Acceptance criteria: ...
- Implementation notes: ... (what the coder actually did, incl. judgment calls)
- Review verdict: ...
- Manager final check: ...
```

Implementation notes come *after* the decisions they implement. Open
suggestions (not yet agreed) go under "Open suggestions" below and are never
implemented until the lead agrees.

---

## Round 1 — Skeleton: framework, appearance, shell escape

- Status: **done** (2026-12-31)
- Handbook section(s): none yet — framework only, no handbook steps.
- Lead decisions (2026-12-31):
  - Target is the **minimal installation CD** (default handbook media).
    Distribution: the lead puts the script on a USB stick, boots the
    minimal image, **copies the script to `/mnt/installscript` on the live
    image, and runs it from there** — not directly from the USB (FAT32
    has no executable permissions, `.pyc` writes fail, and unmounting the
    stick mid-install would remove the running script). `/mnt/gentoo` is
    reserved for the target system (chroot destination), so the script
    gets its own `/mnt/installscript` folder. No installation step, no
    pip, no extra packages. Copy instructions live in `README.md`.
  - Framework: **Python 3, standard library only** — `curses` for the TUI,
    `subprocess` for handbook commands, JSON for state. `dialog`/`whiptail`
    are not on the minimal image; Textual needs pip + network. Python and
    the ncurses library are believed present via Portage/nano/vim
    dependencies, but **must be verified on a real ISO by the lead**
    (see acceptance criteria). A plain-text `read`-based fallback must
    exist if `curses` is unavailable.
  - Appearance: like the lead's `gentoo-update` tool — centered on screen,
    ASCII-art title, `=`-bordered menu box with reverse-highlighted
    selection, info/preview lines below the box. ASCII art wider than the
    terminal falls back to a plain bold text line (width derived from the
    art itself, not a magic number).
  - Long commands run on the **real terminal** (TUI suspended), then
    control returns to the TUI. On failure the TUI must show the exit code
    and where the output went, and offer retry / back / open-terminal.
  - From any menu the user can drop to a **real shell** (suspend TUI →
    shell prompt → return) for manual fixing. TTY-switching (Alt+F2 etc.)
    is the fallback, not the primary mechanism.
- Goal: a runnable wizard skeleton with no handbook steps: welcome screen,
  a step registry, forward/back navigation, state save/resume, command
  runner with suspend/resume and `--dry-run`, shell escape, and tests.
  A demo step (no real commands) proves the flow end to end.
- Tasks:
  1. Layout: `install.py` (thin entry), `gentoo_install/` package
     (`ui.py`, `wizard.py`, `runner.py`, `state.py`, `steps/`), `tests/`.
     Run from a copied directory; no install step required.
  2. `ui.py`: curses screens (centered box, ASCII-art title, selection
     highlight, preview/info lines) + plain-text fallback when `curses`
     is unavailable. Width-adaptive title (art → text line when too narrow).
  3. `wizard.py`: ordered step registry, forward/back, step indicator
     ("Step N of M"), state save/resume (JSON; location decided by coder
     and recorded in implementation notes — must survive a TUI restart on
     the live image, e.g. under `/root` or alongside the script).
  4. `runner.py`: run a command with the TUI suspended, capture exit code,
     tee output to a log file, `--dry-run` prints instead of executing.
     Result screen on return (success/failure + log path + retry/back/shell).
  5. Shell escape: from any menu, suspend and drop to `$SHELL`; returning
     resumes the wizard at the same step.
  6. One demo step that runs no real commands (e.g. prints a marker via
     `runner` in dry-run) so the whole flow is testable without root.
  7. Tests: unit tests for state (save/load/corrupt), runner (dry-run,
     exit codes, log writing), wizard navigation, and UI rendering where
     feasible — all simulated, no root, no real system commands.
- Safety / critical commands: **none**. Round 1 must run no `sudo`,
  `emerge`, partitioning, mounting, or chroot commands — not even for
  testing. All command execution in tests is simulated/mocked.
- Acceptance criteria:
  - `python3 install.py` starts the TUI on the lead's current Gentoo
    system (dev check) and shows welcome → demo step → result → exit.
  - `--dry-run` never executes a command; `--help` works.
  - Killing/restarting mid-flow resumes at the last step from saved state.
  - Shell escape drops to a prompt and returns to the same step.
  - Full test suite passes; no test touches real system state.
  - **Lead-only check (later, on real hardware/VirtualBox):** confirm
    `python3` and `curses` exist on a fresh minimal install CD and the
    TUI starts there. Manager must not claim this until the lead reports it.
- Implementation notes: Python stdlib only. `install.py` thin entry
  (`--dry-run`, `--state`, `--log-dir`, `--plain`); `gentoo_install/` =
  `ui.py` (curses + plain-text fallback, width-adaptive ASCII-art title),
  `wizard.py` (step registry, forward/back, state save/resume), `runner.py`
  (suspend/resume, log tee, exit-code capture, dry-run, shell escape via
  `s`), `state.py` (atomic JSON save; default `/root/gentoo-install-state.json`
  + `/root/gentoo-install-logs/` when `/root` writable, else alongside the
  script; env/CLI overrides), `steps/demo.py` (no real commands).
  48 tests initially, 60 after fix round 1 (menu index dispatch, runner
  `OSError` → exit 127, narrow-terminal box geometry).
- Review verdict: **PASS** (re-review, 2026-12-31). First reviewer returned
  FAIL on menu index dispatch being ignored in `_welcome`/`_step_screen`/
  `_finish`; fix round 1 addressed it plus runner `OSError` handling and
  narrow-terminal overflow. Re-reviewer probed all three fixes
  independently (22 checks) and re-ran the suite. Minor non-blockers
  noted: out-of-range `select` in `show_result` (unreachable via real
  backends), unknown menu `kind` falls through to run, log-dir `OSError`
  not caught. Deferred: DemoStep visible marker in non-dry-run mode.
  Lead-only ISO check (Python/curses on the minimal CD): confirmed by
  the lead (see next bullet).
- Lead verification (2026-12-31): the program starts fine from the install
  image and the demo step runs. Python/curses presence on the minimal CD
  is therefore confirmed by the lead.
- Manager final check: **passed** (2026-12-31) — 60 tests OK, `--help`
  works, no tracked docs edited by workers, no critical commands run.

---

## Round 2 — Navigation: go back through steps and redo them

- Status: **proposed** (awaiting lead approval, 2026-12-31)
- Handbook section(s): none — navigation framework only.
- Lead decisions (2026-12-31):
  - The wizard must let the user go back through steps and redo a step,
    not just continue from where it left off. (Lead tested Round 1 on
    the install image; the skeleton starts fine there.)
  - Open design decisions for the lead (manager proposals in brackets):
    1. Step overview / jump menu at the welcome screen, listing all steps
       with completed/current markers, plus Continue/Start — or keep only
       the one-step Back button? [Propose: overview menu.]
    2. May the user jump ahead to a step whose predecessors are not
       completed? [Propose: no — only completed steps and the current
       (next) step are selectable; future steps are locked until the
       previous ones are done.]
    3. A "Start over / reset progress" option that clears saved state?
       [Propose: yes, behind a confirmation; clears state only, never
       touches the target system.]
    4. Redoing an earlier step: keep later steps marked completed, or
       invalidate (un-mark) them? [Propose for now: keep them — only one
       demo step exists. Revisit when real handbook steps land.]
- Goal: a user can, at any point, see all steps, jump back to any
  completed/current step, redo it, and continue forward again — including
  from the finish screen. Completed steps are visibly marked.
- Tasks (to be finalised once the design decisions above are confirmed):
  1. Step overview menu (welcome screen) with completed/current markers;
     selecting a step jumps to it (subject to the lock rule).
  2. Finish screen gains a "Back to steps" / review option.
  3. Completed markers on step screens / info lines; Back keeps working
     one step at a time as a shortcut.
  4. Reset/start-over option with confirmation (if approved).
  5. Tests: jump back and redo a completed step, lock rule, finish-screen
     back, reset clears state — all simulated, no root, no real commands.
- Safety / critical commands: **none**. Navigation only; the demo step
  still runs no real commands.
- Acceptance criteria:
  - After completing a step, the user can return to it and run it again
    without restarting the installer.
  - The overview shows which steps are done, which is current, and which
    are locked.
  - The full test suite passes; no test touches real system state.
- Implementation notes: _(pending)_
- Review verdict: _(pending)_
- Manager final check: _(pending)_

---

## Open suggestions — awaiting lead decision

_(None yet. Manager records suggestions here; the lead decides.)_

## Deferred features — do NOT implement unless the lead asks

_(None yet.)_

## Lessons learned

- (2026-12-31) The `gentoo-update` project's `SPEC-example.md` (read and
  deleted) showed a useful pattern — dated lead decisions kept verbatim,
  superseded decisions struck through, implementation notes after decisions,
  hermeticity lessons recorded — but its single file grew unwieldy and its
  release blocks were out of order. This SPEC keeps the pattern, adds a
  "Current state" header, explicit status/safety/acceptance per round, and
  chronological ordering.
