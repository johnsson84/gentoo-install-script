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
- **Current round:** Round 4 ("Preparing the disks") — section was
  closed for now by the lead (2027-01-01), then **reopened for live-
  check fixes**: task 13 (adaptive Back-to-partitioning summary +
  plain-backend EOF abort) — EOF fix LIVE-CONFIRMED by the lead;
  summary fix is unit-tested but never shown to the user (see open
  suggestion). Task 14 (btrfs notice condition: one-side-btrfs only,
  lead decision 2027-01-01) — **pushed, awaiting the lead's live
  check**. Tasks 4–12 remain live-confirmed as a section. Fresh
  max-3 loop per task. (Workflow clarified 2026-12-31: a lead report
  is discussion, not a go-ahead; a fix starts a new task within the
  same round, fresh max-3 loop, only on explicit go-ahead.)
- **Rules change recorded:** AGENTS.md §8 "UI render tests" added
  (lead-approved 2027-01-01): every screen that renders long free
  text needs at least one real-backend (FakeStdscr) render test.
- **Open questions:** none outstanding — the lead answered both
  (phase-boundary markers: implement + test = task 5; View log on
  finish screens: kept, finish-screen items defined in task 6).
- **Live check of tasks 13 & 14 (lead, 2027-01-01): BOTH
  LIVE-CONFIRMED.** Task 13: EOF fix confirmed (screenshot:
  `--plain < /dev/null` prints "Input ended (EOF): leaving the
  installer." and exits immediately — no spin); Back-to-partitioning
  path live-tested (four screenshots: editor → confirmation →
  intermediate menu with adaptive no-LUKS text → editor); the
  manager finding that the summary text is never shown to the user
  was decided by the lead as **option (a): leave internal-only**
  (2027-01-01). NEW FINDING (lead): the btrfs subvolume-omission notice
  appears even when the layout uses no btrfs at all (e.g. default
  xfs root + home off). Root cause: the implemented condition is
  `not both_btrfs(layout)` — the literal "notice if not both are
  choosen for btrfs" — which also fires for the ZERO-btrfs case.
  Lead says the notice must not appear for xfs. **Lead decision
  (2027-01-01):** the notice shows exactly when ONE of root/home is
  btrfs — (root=btrfs, home=xfs), (root=xfs, home=btrfs) and
  (root=btrfs, home=off) all show it; "home off" is treated as
  equal to "home=xfs" (non-btrfs). (root=xfs, home=xfs/off) shows
  NO notice; (root=btrfs, home=btrfs) shows no notice and creates
  subvolumes. Rationale (lead): the notice explains the subvolume
  requirement — both sides must be btrfs for subvolumes. Corrected
  condition supersedes the implemented `not both_btrfs` literal
  reading (see task 11 record). Implemented as Round 4 task 14
  (2027-01-01): `one_side_btrfs()` helper; review PASS + 1 fix
  attempt (restored lost Back-pre-selection assertions); 317 tests;
  **LIVE-CONFIRMED by the lead (2027-01-01): all four check items
  work** (default xfs → no notice; each one-side-btrfs layout →
  notice; Back pre-selected; both-btrfs → subvolumes, no notice).
- **Current round:** Round 5 ("The stage file") — main implementation
  live-checked by the lead (time OK, log OK, graceful failure OK);
  his live check produced **task 16** (download lock, delete-item
  removal, resume path — lead's rule set confirmed 2027-01-02).
  Task 16 — implemented, reviewer found 1 MAJOR (F1: resume
  clobbered the persisted stage_file), fix attempt 1 resolved it,
  re-review PASS (1 main + 1 fix attempt), pushed to `dev`
  (2027-01-02). Suite: 415 tests. **Live-checked by the lead
  (2027-01-02):** items 1–2 confirmed (download lock, fresh cycle);
  two findings (main menu showed a step as completed the lead had
  not finished in this session; make.conf unreachable after backing
  out mid-step) — manager diagnosed both as state-model
  consequences, not code bugs; the lead answered with the **task 17
  navigation model**, which supersedes them in practice.
- **Task 17 ("The stage file" two-back navigation model + staged
  Continue + Ctrl+C resume): lead gave the go-ahead (2027-01-02);
  implemented (1 main attempt, no fix rounds), reviewer PASS, manager
  final check passed, pushed to `dev`, AWAITING the lead's live
  check.** Suite: 428 tests. Full record in the Round 5 task 17
  section below.
- **After task 17 is live-confirmed:** WAIT for the lead's next
  chapter write-up (Installing base system → Configuring the kernel
  → Configuring the system → Installing tools → Configuring the
  bootloader → Finalizing). Coder only on explicit go-ahead.
- ~~WAIT for the lead's reply about the next chapter — he is reading the
  handbook and will write what he thinks should happen; the manager
  checks it and gives his take, then waits for a go-ahead before
  opening Round 5 ("The stage file"). Do NOT start Round 5 work
  unprompted. Open suggestions status: LUKS
  text + EOF spin approved (task 13); left-margin closed as matches
  intent; unknown-action fallback on hold (lead: keep for now —
  manager clarified it is unrelated to placeholder steps; lead may
  revisit); RESOLVED (lead, 2027-01-01, option (a)): the
  Back-to-partitioning result summary stays internal-only (it is
  intercepted in the editor loop and never shown; the adaptive text
  lives in the intermediate menu, which IS shown) — closed, no
  change (see Open
  suggestions). **Reminders:** if encryption was used,
  `sys-fs/cryptsetup` (+ `btrfs-progs` if btrfs) must be installed
  *inside the chroot* before the initramfs; if a manual disk config
  was used, later steps must tolerate an unknown layout.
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

- Status: **done** (2026-12-31)
- Handbook section(s): none — navigation framework only.
- Lead decisions (2026-12-31):
  - The wizard must let the user go back through steps and redo a step,
    not just continue from where it left off. (Lead tested Round 1 on
    the install image; the skeleton starts fine there.)
  - Start screen (welcome/overview): the lead supplied the ASCII art
    verbatim and the menu below. "About the installation" and "Choosing
    the media" are **not** steps — they are already done by booting the
    live image. The menu is exactly the 9 handbook steps in order, then
    a `-------` separator, then the extra options (escape to terminal,
    exit):

    ```
       ______           __                 ____           __        ____   _____           _       __
      / ____/__  ____  / /_____  ____     /  _/___  _____/ /_____ _/ / /  / ___/__________(_)___  / /_
     / / __/ _ \/ __ \/ __/ __ \/ __ \    / // __ \/ ___/ __/ __ `/ / /   \__ \/ ___/ ___/ / __ \/ __/
    / /_/ /  __/ / / / /_/ /_/ / /_/ /  _/ // / / (__  ) /_/ /_/ / / /   ___/ / /__/ /  / / /_/ / /_
    \____/\___/_/ /_/\__/\____/\____/  /___/_/ /_/____/\__/\__,_/_/_/   /____/\___/_/  /_/ .___/\__/
                                                                                         /_/
    ```

    ```
    Configure the network
    Preparing the disks
    The stage file
    Installing base system
    Configuring the kernel
    Configuring the system
    Installing tools
    Configuring the bootloader
    Finalizing
    -------
    Shell escape
    Exit
    ```

    The art replaces the Round 1 title (same width-adaptive fallback to a
    plain text line when the terminal is too narrow). The separator is
    display-only: it is not a selectable menu item and navigation skips
    it, like the settings separator in the lead's other project.
  - Locking (lead, 2026-12-31): only completed steps and the current/next
    step are selectable. No going forward to a step that is not already
    done — future steps stay locked until their predecessors are done.
  - Going back (lead, 2026-12-31): within every step, going back to the
    previous step is possible **with a confirmation**. Redoing an earlier
    step keeps later steps marked completed (so you can go forward through
    already-done steps again).
  - Restarting the whole install (lead, 2026-12-31): exiting requires a
    confirmation. On the first screen, when an install has been started
    before (saved state exists), there is additionally a "Reset
    completely" option — also with a confirmation. Reset clears saved
    state only, never touches the target system. There is no reset
    option mid-flow; you exit first, then reset on the first screen.
- Goal: the start screen is the 9-step overview above; a user can jump
  back to any completed/current step and redo it, and continue forward
  again — including from the finish screen. Completed steps are visibly
  marked. All 9 steps exist as placeholders running no real commands yet.
- Tasks:
  1. Replace the title art with the lead-supplied art verbatim; keep the
     width-adaptive fallback (width derived from the art).
  2. Welcome screen becomes the step overview: the 9 steps in order,
     completed/current/locked markers, then a `-------` separator
     (display-only), then Shell escape and Exit. Selecting a step jumps
     to it (subject to the lock rule: only completed + current/next).
  3. Create placeholder step modules for all 9 handbook steps (titles +
     descriptions from the handbook chapter names; running one runs no
     real commands, like the Round 1 demo step). Replace the single
     demo step.
  4. Back from any step goes to the previous step **with a
     confirmation** (Yes/No). Going forward is only possible to a step
     that is already done, or by completing the current step.
  5. Finish screen gains a "Back to steps" / review option.
  6. Completed markers on step screens / info lines.
  7. Exit requires a confirmation. On the first screen only, when saved
     state shows an install has been started before, show a "Reset
     completely" option (with a confirmation) that clears saved state
     only. No reset option mid-flow.
  8. Tests: jump back and redo a completed step, lock rule, finish-screen
     back, separator not selectable, back/exit/reset confirmations
     (confirm and decline), reset clears state, art embedded verbatim —
     all simulated, no root, no real commands.
- Safety / critical commands: **none**. Navigation only; the 9 placeholder
  steps run no real commands.
- Acceptance criteria:
  - After completing a step, the user can return to it and run it again
    without restarting the installer.
  - The overview shows which steps are done, which is current, and which
    are locked.
  - The full test suite passes; no test touches real system state.
- Implementation notes: Lead art embedded verbatim (width derived from
  it, 99 cols). First screen = 9-step overview with `[completed]` /
  `[current]` (first uncompleted) / `[locked]` markers, `-------`
  separator (display-only, non-selectable), Shell escape, Exit. Locking
  is completion-prefix based (selectable iff completed or all
  predecessors completed) — not pointer-based. Confirmations via a
  single `_confirm()` helper (Yes/No, default No). Back from any step
  (confirmed) goes to the previous step; back from the first step goes
  to the overview. Exit always confirmed. "Reset completely" only on
  the first overview visit when `state.has_progress()`, confirmed,
  clears the state file only. Finish screen has "Back to steps".
  9 placeholder steps (each only `runner.log_message`, no commands).
  86 tests (was 60).
- Review verdict: **PASS** (2026-12-31). Reviewer re-ran the suite and
  probed locking, confirmations, reset and finish-screen back
  independently. Minors noted: after reset, exit re-saves an empty
  state file (harmless); unguarded `show_result` index (Round 1
  carryover, unreachable); plain-text separator occupies a number in
  the prompt range but is rejected on entry.
- Manager final check: **passed** (2026-12-31) — 86 tests OK; dev
  artifacts (`.gentoo-install-state.json`, `logs/`) cleaned; no tracked
  docs edited by workers; no critical commands run.
- Lead manual art tweaks (2026-12-31, commits `24eba70`, `42ae978`):
  the lead adjusted `TITLE_ART` spacing himself (line 4 de-indented,
  last line re-indented, inter-word gaps tightened; width now 98).
  Manager synced the test's expected copy and this SPEC's art block to
  his version — his art is the source of truth. 88 tests OK.
- Fix round 1 (2026-12-31, lead-reported): the ASCII art was distorted
  because `_draw` centered each art line individually instead of drawing
  it as one block. Fixed to a single computed left edge (leading spaces
  preserved); plain-title fallback still centered. Re-review PASS;
  88 tests OK.

---

## Round 3 — Configure the network: DHCP check + ping check

- Status: **done** (2026-12-31)
- Handbook section(s): Handbook:AMD64/Installation/Networking
  ("Automatic network configuration" / "Testing the network").
- Lead decisions (2026-12-31):
  - This step is **verification only**: a simple DHCP check and a ping
    check that the network has started up correctly and works. No final
    network configuration here — that comes later (probably under
    "Installing tools").
  - DNS check (lead, 2026-12-31): yes, add `ping -c 3 gentoo.org`
    after the IP ping, but only the IP ping gates the step; a DNS
    failure is reported as a warning in the result/log, not a block.
  - "DHCP check" (lead, 2026-12-31): accept IPv4 address + default
    route as evidence that auto-configuration worked (the live media
    uses NetworkManager by default); the step reports the interface,
    IP and gateway found. No `nmcli`/`dhcpcd` status probing.
  - Failure handling (lead, 2026-12-31): check-only. Never start or
    restart `dhcpcd`/NetworkManager; send the user to the shell
    (e.g. `nmtui`) to fix manually, then retry.
  - Ethernet by default (lead, 2026-12-31): Wi-Fi can be a struggle on
    laptops, so this step assumes an ethernet cable. A Wi-Fi option
    comes later — see Deferred features.
- Goal: replace the "Configure the network" placeholder with a real,
  read-only check step. On success the user sees which interface got an
  address and that the internet is reachable; on failure the result
  screen shows what was missing and offers retry / back / shell.
- Tasks:
  1. `steps/network.py`: real `NetworkStep` (replace the placeholder
     for this step only; the other 8 stay placeholders).
  2. Checks, in order, TUI suspended for the ping (real terminal):
     `ip -brief addr` / `ip addr` (parse IPv4 addresses per interface),
     `ip route` (default route present?), then `ping -c 3 -W 3 1.1.1.1`
     (exit code gates the step), then `ping -c 3 -W 3 gentoo.org`
     (DNS check; warning only, never blocks). Pure parsing functions
     for the `ip` output, unit-tested against fixture text. Ethernet
     interfaces are the expectation; no Wi-Fi handling in this round.
  3. No configuration: no `dhcpcd`/`nmcli`/`nmtui` invocation by the
     script, no edits to `/etc` or any system file. The step description
     / failure hint tells the user to fix manually in the shell
     (check cable, `nmtui`) and then retry.
  4. `--dry-run`: commands are printed/logged by the runner, never
     executed (existing runner behaviour).
  5. Tests: parsing fixtures (no address, address but no default route,
     address + default route), ping success/failure, DNS warning does
     not block, dry-run executes nothing — all simulated/mocked. No
     test runs real `ip`/`ping`.
- Safety / critical commands: `ip addr` / `ip route` are read-only;
  `ping` sends outbound probe packets. Workers must **simulate** all of
  them (mocked subprocess/runner) and never run real `ip`/`ping` during
  development. Real verification is lead-only, on the install image.
  No root-only or state-changing commands at all in this round.
- Acceptance criteria:
  - On the install image with a working DHCP connection, the step passes
    and shows interface/IP/gateway.
  - With the cable unplugged / no lease, the step fails cleanly with a
    useful diagnostic, no crash, and retry/back/shell all work.
  - Full test suite passes; no test touches the real network.
- Implementation notes: Real `NetworkStep` (only this step; other 8
  stay placeholders). Checks in order: `ip -brief addr` → `ip route` →
  `ping -c 3 -W 3 1.1.1.1` (gates) → `ping -c 3 -W 3 gentoo.org` (DNS
  warning only). New `runner.capture_command()` (suspend, log, OSError→
  127, dry-run-aware) for the `ip` checks; pings stream via
  `runner.run_command`. Pure parsers handle both `-brief` and full
  `ip addr` output. Success/failure/DNS-warning summaries surface on
  the result screen via new optional `RunResult.summary` (default None).
  Check-only: only `ip`/`ping` invoked; no `dhcpcd`/`nmcli`/`nmtui`, no
  `/etc` edits. 119 tests (was 88).
- Review verdict: **PASS** (re-review, 2026-12-31). First reviewer
  returned PASS with 3 should-fixes (summary used first dict interface
  not route interface; parser docstring overclaimed full `ip addr`
  tolerance; diagnostics only in log, not result screen) — all fixed
  in fix round 1 and independently probed. Minors left: dry-run test
  asserts log not summary; fallback summary trailing "on <route dev>"
  when route interface has no address (cosmetic).
- Manager final check: **passed** (2026-12-31) — 119 tests OK; no
  tracked docs edited by workers; no real `ip`/`ping` run during
  development.

---

## Round 4 — Preparing the disks

- Status: **done** (2026-12-31) — 4a and 4b both committed.
- Handbook section(s): Handbook:AMD64/Installation/Disks
  ("Partitioning the disk with GPT for UEFI", "Creating file systems",
  "Mounting the root partition").
- Lead decisions (2026-12-31):
  - Two approaches: a **default path** with user-editable values, and a
    **manual approach** (escape to shell, do it by hand, then mark the
    step finished). Multi-disk / volgroup layouts belong to manual.
  - Default path is **EFI only** (GPT). Layout, in order:

    | Partition | Default | Notes |
    |---|---|---|
    | `/efi` | FAT32, 2 GiB | EFI System Partition |
    | `/boot` | ext4 `-T small`, 2 GiB | separate, unencrypted |
    | swap | half of RAM, or none | user chooses |
    | `/home` | optional, user size, xfs or btrfs | default off — the
      lead's current system has no separate `/home` |
    | `/` | rest of disk, xfs or btrfs | default xfs (as on the lead's
      current system) |

    - **Encrypt?** If chosen, both `/home` (if present) and `/` are
      LUKS-encrypted as `/dev/mapper/home` and `/dev/mapper/root`;
      `/efi` and `/boot` stay unencrypted.
  - The user is shown a list of drives with specs (name, size, model,
    serial) and selects one. The layout is shown as an editable,
    scrollable menu; when satisfied the user picks **Finalize** with a
    confirmation showing the full plan.
  - **Shell-escape prompt (applies to every shell escape in the
    installer):** before dropping to a shell, print a clear banner
    telling the user to type `exit` to return to the installer, so it
    never looks like a crash.
  - Split (lead, 2026-12-31): **4a** = drive list + layout editor +
    plan preview, no destructive execution. **4b** = execute the
    approved plan. The lead tests 4b himself in a VM and reports back
    for potential fixes; **destructive commands are never tested by
    workers or the manager** — a mistake there could be fatal to his
    system.
  - Mounting (lead, 2026-12-31): root first to `/mnt/gentoo`, then
    create `efi`, `boot`, `home` under it, then mount the additional
    partitions. If encrypted, `/dev/mapper/root` is formatted and
    mounted to `/mnt/gentoo`. Swap is activated **before** chrooting
    (handbook order: `swapon` in the live environment, then mounting,
    then stage/chroot). `arch-chroot` is available on the Gentoo live
    media.
  - Encryption passphrase (lead, 2026-12-31): the user wants the same
    passphrase for both volumes if `/home` is enabled, but
    `cryptsetup` running on the real terminal will prompt for each
    volume anyway. **Reminder for later rounds:** `sys-fs/cryptsetup`
    (and `sys-fs/btrfs-progs` if btrfs is used) must be installed
    *inside the chroot* before the initramfs is created, and an
    initramfs must be built to decrypt/mount the encrypted root.
    Encryption is recorded in state; the manager must remind the lead
    at the stage/base/kernel rounds.
  - Swap default (lead, 2026-12-31): RAM ≤ 8 GiB → swap = RAM;
    RAM > 8 GiB → swap = half of RAM. The user can set their own size
    or disable swap. If swap is disabled, a swap *file* may be offered
    later in "Finalizing" — **on hold** until then.
  - `mkfs.xfs` / `mkfs.btrfs` plain (lead, 2026-12-31).
  - Manual completion (lead, 2026-12-31): records `manual: true` in
    state and later steps tolerate not knowing the layout. **The
    manager must remind the lead at later steps** whenever a manual
    disk config is active and action is needed (e.g. stage, fstab).
- Goal (4a): drive selection, editable layout menu, plan generation
  and dry-run preview — with zero destructive execution. (4b: execute
  the approved plan exactly as previewed, lead-VM-tested.)
- Tasks 4a:
  1. Drive list: parse `lsblk -J` (whole disks only: name, size,
     model, serial, existing partitions) with pure, fixture-tested
     parsers. Warn when the chosen disk has existing partitions.
  2. Layout editor UI (both curses and plain-text backends): rows for
     `/efi`, `/boot`, swap, `/home`, `/`, Encrypt?, Finalize, plus
     Shell escape / Exit; arrow keys scroll, Enter edits a value
     (cycle for filesystem/toggle, number entry for sizes), `/` size
     is computed as the remainder. Validation: sizes fit the disk,
     `/home` needs a size when enabled.
  3. RAM detection for the swap default (parse `/proc/meminfo`
     `MemTotal`, fixture-tested): ≤ 8 GiB → swap = RAM; > 8 GiB →
     half of RAM. User can override or disable.
  4. Plan builder: pure function from (disk, layout) → ordered list of
     commands in handbook order (GPT wipe + partitions with types,
     `mkswap` + `swapon`, optional `cryptsetup luksFormat`/`luksOpen`
     + `mkfs` on `/dev/mapper/*`, `mkfs.*` for the rest, `mkdir`
     `/mnt/gentoo` + mount root, `mkdir /mnt/gentoo/{efi,boot,home}`,
     mount additional partitions). Finalize shows the full plan and
     requires confirmation. 4a only *builds* the plan — it never runs
     it.
  5. Shell-escape banner: `runner.run_shell` prints the "type `exit`
     to return to the installer" banner before spawning the shell.
  6. Manual path: step screen offers "Do it manually" → shell escape;
     on return, ask "Mark this step as finished?" (confirmation).
  7. Tests: parsers (lsblk JSON, meminfo, layout validation, plan
     builder incl. encrypt on/off, swap none, /home off/on), editor
     interactions, dry-run plan only — no destructive commands ever
     in tests.
- Tasks 4b:
  1. Finalize now **executes** the finalized plan (replacing the 4a
     preview-only return). Show the plan, confirm, then run each
     command in order via `runner.run_command` (TUI suspended,
     output streamed to the real terminal). Return rc 0 **only**
     after every stage succeeds; on first failure stop immediately,
     return a failure result naming the failed stage/command, and let
     the existing result screen offer retry/back/shell. Retry means
     going back to the step screen and Finalizing again (full
     re-execution from the start, re-confirmed) — no partial-resume.
  2. Record `state.data["disks"]` with `executed: true` (plus
     disk/layout/plan) only on success. On entry, if state shows a
     4a preview (`manual: false`, no `executed` flag), show a notice
     that the preview did not execute anything and Finalize will now
     execute. The lead resets state before VM testing 4b.
  3. Stage verification (read-only, via `capture_command`): after
     partitioning, verify the partition count matches the plan
     (parse `parted -s <disk> print`); after mounting, verify
     `mountpoint -q /mnt/gentoo` and the submounts. Other stages
     rely on exit codes. `swapon` before mounting; root mounted
     before the `efi`/`boot`/`home` subfolders are created/mounted.
  4. Encryption: `modprobe dm_crypt` before `luksFormat` (only when
     encrypting); passphrase prompted on the real terminal by
     `cryptsetup luksFormat` (never typed into the TUI, never
     stored). Verify each `/dev/mapper/<name>` exists after
     `luksOpen`.
  5. `--dry-run`: Finalize prints the plan and executes nothing,
     returns rc 1 with a dry-run summary (not completed).
  6. Manual path unchanged (shell escape → confirm → `manual: true`).
  7. Tests: mocked `run_command`/`capture_command` — full sequence
     in order, failure stops at the failed stage, executed flag set
     only on success, dry-run executes nothing, verifications parse
     fixture output. No real destructive command in any test.
- Acceptance criteria (4b): on a VM, a confirmed Finalize executes
  the exact plan shown, verifies partitioning and mounts, and only
  then marks the step completed; a failure stops cleanly with a
  useful summary. Tests stay simulation-only and pass.
- Safety / critical commands: **4a: none** (read-only `lsblk`,
  `/proc/meminfo`). **4b: destructive** — `fdisk`, `mkfs.*`, `mkswap`,
  `cryptsetup`, `mount`, `swapon`. Workers must simulate 4b entirely
  (mocked runner, fixture outputs); the manager must not run 4b
  commands against any real disk, and the lead tests 4b in a VM first.
- Acceptance criteria (4a): the layout menu is editable and validated;
  the plan preview matches the approved layout exactly; `--dry-run`
  never executes anything; shell escape shows the exit banner.
- Implementation notes (4a): Drive list from `lsblk -J` (whole disks
  only, pure parser); layout editor in both backends (Enter edits:
  cycle for fs/toggle, size prompt, `/` = remainder, validation);
  swap rule ≤8 GiB → RAM, >8 GiB → half; pure `build_plan` producing
  the handbook-ordered command list (parted-based partitioning);
  shell-escape banner in `runner.run_shell`; manual path records
  `state.data["disks"] = {"manual": True}`. 173 tests (was 119).
  Known 4a limitation: a confirmed Finalize preview returns rc 0, so
  the wizard marks `disks` completed and unlocks later steps even
  though nothing ran — **4b must require fresh execution before
  trusting completion, and the lead must reset state before VM
  testing 4b.**
- Review verdict: **PASS** (re-review, 2026-12-31) after fix round 1
  (/home enable prompts for size, `--dry-run` drive screen no parse
  error, `CursesUI.prompt` tests). First reviewer PASS with the
  4b-readiness blocker noted above.
- Manager final check: **passed** (2026-12-31) — 173 tests OK; no
  tracked docs edited by workers; nothing destructive executed.
- Implementation notes (4b): Finalize executes the 4a plan in order
  via `runner.run_command`, stopping on first failure; stage
  verification via `capture_command` (partition count after
  partitioning, `/dev/mapper/*` after `luksOpen`, `mountpoint -q`
  after mounting); `modprobe dm_crypt` before `luksFormat` when
  encrypting; `executed: true` recorded only on full success (and
  cleared at execution start so a failed redo leaves no stale claim).
  Dry-run returns rc 1 executing nothing. 191 tests (was 173).
- Review verdict (4b): **PASS** (re-review, 2026-12-31) after fix
  round 1 (stale `executed` flag, preview-notice edge, dry-run
  guards). First reviewer PASS with the stale-flag should-fix.
- Manager final check (4b): **passed** (2026-12-31) — 191 tests OK;
  no tracked docs edited by workers; nothing destructive executed
  during development.

### Round 4 fix round 2 — lead VM-test findings (2026-12-31)

- Status: **done** (2026-12-31) — re-review PASS, committed.
- Lead report (VM, mostly working):
  1. Finalize shows only a confirmation, not the plan. Fix: drop the
     pre-confirmation plan printing; Finalize is just Yes/No, and the
     confirmation detail shows a layout summary (disk, /efi, /boot,
     swap, /home, /, Encrypt?, command count) — the layout menu is
     already the plan.
  2. Re-running on a partitioned disk warns about stale signatures.
     Fix: selecting a non-empty disk shows a dedicated warning screen
     — "Warning! This disk already contains partitions." — with
     Continue / Back options. The plan also wipes each partition
     device (`wipefs -a <partition>`) after partitioning, before any
     `mkswap`/`mkfs`/`cryptsetup`.
  3. Encryption prompts are invisible/unclear: `runner.run_command`
     reads stdout line-by-line, so prompts without a trailing newline
     (cryptsetup's "Type 'yes' in capital letters") never appear.
     Fix: stream stdout character-by-character so prompts appear
     immediately, and announce cryptsetup steps on the real terminal
     ("cryptsetup will ask you to type YES, then set a passphrase" /
     "enter the passphrase you just set") before `luksFormat` /
     `luksOpen` run.
  4. Re-running after a successful run fails with "disk is busy"
     (previous mounts still active). Fix: split execution into
     phase 1 (wipe, partition, swap, encrypt, format) and phase 2
     (mounts). After phase 1 succeeds, show an intermediate result
     menu: "Mount now" / "Back to partitioning" / Shell escape /
     Quit. Before phase 1, unmount any existing mounts under
     `/mnt/gentoo` for this disk (reverse order, stop on failure)
     and close open LUKS mappers (`root`/`home`) if present.
     `partitioned: true` is recorded after phase 1; `executed: true`
     only after phase 2 succeeds.
- Tasks:
  1. Remove the suspended plan printing before confirmation; enrich
     the confirmation detail with the layout summary.
  2. Non-empty-disk warning screen (Continue / Back) on selection;
     `wipefs -a` per partition device in the plan.
  3. `runner.run_command` streams stdout char-by-char; add an
     `announce` parameter printed (while suspended) before the
     command runs; use it for cryptsetup steps with clear prompts.
  4. Split `_execute_plan` into phase 1 / phase 2 with the
     intermediate mount menu; pre-flight unmount + LUKS close;
     `partitioned`/`executed` state flags as above.
  5. Tests (mocked runner/capture only): no plan printing before
     confirmation, warning screen Continue/Back, per-partition
     wipefs in plan order, char-by-char streaming (prompt without
     newline surfaces), announcements, phase split + intermediate
     menu choices, pre-flight unmount/close order, dry-run still
     executes nothing.
- Safety: still simulated only. The lead re-tests 4b in the VM.

### Round 4 — task 3: unlock in phase 2, visibility, busy-disk pre-flight

- Status: **pushed** (2027-01-01) — awaiting lead live check.
- Lead report (live check, 2027-01-01): first run went through, but
  (a) encrypted partitions unlock in phase 1, (b) executed commands
  are hard to see afterwards, (c) re-running without rebooting fails
  with "device busy" even though nothing is mounted. Discussed with
  the lead; design agreed 2027-01-01.
- Decisions (lead, 2027-01-01):
  - **Unlock in phase 2:** phase 1 = wipe, partition, swap,
    `luksFormat` only (no `luksOpen`, no `mkfs` on mapper devices),
    `mkfs` for unencrypted `/efi`/`/boot` only. Phase 2 = `luksOpen`
    (with announcement) → `mkfs` on `/dev/mapper/*` → mount root →
    subfolders → mount the rest. (Back-to-partitioning after phase 1
    leaves LUKS containers unformatted; a re-run re-formats them.)
  - **Visibility:** live `>>> <command>` headers on the real terminal
    before every executed command, *and* a **View log** option on the
    result screen (pager, TUI suspended). Shell history is not a
    record — each shell escape is a fresh process. Logging is the
    record; the log path is already shown on the result screen.
  - **Busy disk:** pre-flight must also `swapoff` any active swap
    device belonging to the target disk (the likely cause: swap from
    the first run stays active, so partitioning fails even with no
    mounts) and unmount this disk's partitions mounted *anywhere*,
    not just under `/mnt/gentoo`. Stop on first pre-flight failure.
- Tasks:
  1. Split the plan at the first `luksOpen` (encrypted) or first
     `mkdir`/`mount` (unencrypted): phase 1 ends after unencrypted
     `mkfs`; phase 2 starts with `luksOpen` (+ mapper verification),
     then encrypted `mkfs`, then mounts. Keep `modprobe dm_crypt`
     in phase 1 (before `luksFormat`).
  2. `runner.run_command` and `runner.capture_command` print a
     `>>> <command>` header while suspended before executing
     (dry-run already prints its own notice). Cryptsetup
     `announce` text still prints before its header.
  3. Result screen gains a **View log** item when `log_path` is set
     (both success and failure): suspends the TUI, pages the log
     (e.g. `less`), then returns to the result menu. Implement via
     a `runner` helper so it is testable; dry-run never spawns it.
  4. Pre-flight: parse `swaps` output and `swapoff` active swap
     devices of the target disk; unmount any mountpoint whose
     device is a partition of the target disk (deepest first).
     Keep existing `/mnt/gentoo` unmount and LUKS-close behaviour.
  5. Tests (mocked runner/capture only): phase split for encrypt
     on/off, mapper verification in phase 2, command headers +
     announcements, View log shown only when a log path exists and
     returns to the result menu, pre-flight swapoff/unmount-anywhere
     order and failure stop, dry-run executes nothing.
- Safety: simulated only. The lead VM-tests after the push.
- Implementation notes: Phase 1 ends after unencrypted `mkfs`
  (`luksFormat` only); phase 2 starts with `luksOpen` + mapper
  verification, then mapper `mkfs`, then mounts. `>>> <command>`
  headers print while suspended (announce first); result screen has
  **View log** (pager via `runner.view_log`). Pre-flight reads
  `/proc/swaps` directly (the `swaps` binary does not exist on
  Gentoo), `swapoff`s this disk's swap, and unmounts this disk's
  partitions anywhere. 227 tests.
- Review verdict: **PASS** (re-review, 2027-01-01) after fix round 1
  (`/proc/swaps` blocker). First reviewer FAIL on the `swaps`
  binary, everything else verified.
- Manager final check: **passed** (2027-01-01) — 227 tests OK;
  nothing destructive executed during development.

### Round 4 — task 4: commands on screens + one log per step

- Status: **pushed** (2027-01-01), awaiting the lead's live check.
  The lead's live check of task 3 confirmed it works; this is a new
  task within Round 4 with a fresh max-3 loop.
- Lead decisions (2027-01-01):
  - **Finalize confirmation** shows the plan/layout summary *and* the
    **phase 1 commands** underneath (wipe → partition → swap →
    `luksFormat` → unencrypted `mkfs`), then Yes/No.
  - **Intermediate menu** keeps the "Phase 1 complete…" info *and*
    lists the **phase 2 commands** (`luksOpen` → encrypted `mkfs` →
    `mkdir` → mounts) so "Mount now" commits to exactly what is shown.
  - **One log per handbook step** (network = one log, disks = one
    log, …): every command, output, exit code, verification and
    phase boundary appends to that step's log file. Per-command log
    files are removed. On every result/finish screen **View log**
    shows the current step log so the user never has to escape to
    shell to find it.
- Tasks:
  1. Finalize confirmation detail gains the phase 1 command list
     (from the split plan), under the layout summary.
  2. Intermediate menu info gains the phase 2 command list.
  3. Runner/wizard: a step log opened once per step run
     (`<step>-<timestamp>.log` under the logs dir); `run_command`,
     `capture_command` and `log_message` append to it
     (`>>> command`, timestamp, output, exit code) instead of
     creating per-command files; `RunResult.log_path` points at the
     step log; View log pages it. Network step included. Dry-run
     appends its notices and executes nothing.
  4. Tests (mocked/fixtures): command lists on both screens, step
     log receives everything in order, no per-command files created,
     View log uses the step log, network step logs, dry-run clean.
- Safety: simulated only. The lead live-checks after the push.
- Implementation notes: `runner.StepLog` opens one
  `<step>-<timestamp>.log` per step run (wizard `_run_step` passes it
  via `StepContext.step_log`); `run_command`/`capture_command`/
  `log_message` take a required `log_path` and append
  (`>>> command`, timestamp, output, `# exit code: N`); per-command
  `log_path_for` removed; `RunResult.log_path` is the step log, so
  View log pages it (ui.py unchanged). `disks.py` gains pure
  `command_list_lines()`; Finalize confirmation = layout summary →
  phase 1 commands → Yes/No; intermediate menu adds "Mount now will
  run these commands:" with the phase 2 list. Network step and
  placeholders use the step log. Dry-run appends notices, executes
  nothing. 243 tests (+16).
- Coder judgment calls (flagged, accepted): phase 1 commands also
  shown in dry-run Finalize confirmation; runner API `log_dir=` →
  required `log_path=` (internal only); `_intermediate_menu` takes
  `phase2`; test_install log-count 4 → 1 (consequence of removing
  per-command logs).
- Review verdict: **PASS** (2027-01-01, first attempt) — SPEC
  compliance, scope, rules, test quality and regressions all
  verified. Two MINOR findings (not blockers): (1) no explicit
  phase-boundary marker in the step log after phase 1 success —
  raised with the lead as an open question; (2) wizard opens the
  step log unconditionally, so an unwritable logs dir now raises
  OSError at step start (extends the known Round 1 minor).
- Manager final check: **passed** (2027-01-01) — 243 tests OK;
  AGENTS.md/SPEC.md/README.md untouched by workers; dev artifacts
  cleaned; nothing destructive executed.
- Live check (lead, 2027-01-01): commands show on both screens and
  phase 1 completion works, but the check produced findings — LUKS
  text shown without encryption chosen (bug), shell escape from the
  finish screen returns to the wrong screen (bug), exit from a
  setup screen lands on a result screen with code 1 (bug), and the
  lead wants visual separation of plan/commands/menu. Findings are
  handled by tasks 5–7 below; task 4 stays awaiting final
  confirmation.

### Round 4 — task 5: phase-boundary log markers

- Status: **pushed** (2027-01-01), awaiting the lead's live check.
  Approved by the lead ("we test 'a'"). Fresh max-3 loop.
- Decision (lead, 2027-01-01): explicit phase-boundary markers go
  into the step log.
- Tasks:
  1. After phase 1 of "Prepare the disks" succeeds (before the
     intermediate menu), append a marker line to the step log, e.g.
     `=== phase boundary: phase 1 complete for /dev/<disk> ===`;
     when phase 2 starts, append `=== phase boundary: phase 2
     starting ===`. Use the existing `log_message` plumbing (same
     step log).
  2. Tests: phase 1 success writes the phase-1-complete marker in
     order (after the last phase 1 command, before phase 2 output);
     choosing "Mount now" writes the phase-2-starting marker before
     phase 2 commands; back/quit paths write no false markers; the
     whole step still shares the one step log.
- Safety: simulated only; lead live-checks after the push.
- Implementation notes: `disks.py` gains a small `_log_marker`
  helper (same log_path/dry_run plumbing as `_result`); markers are
  written after phase 1 success and when phase 2 starts. 249 tests
  (+6).
- Review verdict: **PASS** (2027-01-01, first attempt, no findings).
- Manager final check: **passed** (2027-01-01) — 249 tests OK;
  docs untouched by workers; artifacts cleaned; nothing destructive.

### Round 4 — task 6: navigation model (start / setup / finish)

- Status: **pushed** (2027-01-01), awaiting the lead's live check.
  Approved by the lead ("you can start the next task"). Fresh
  max-3 loop. Done after task 5 (task 7 does the visual pass
  after this one).
- Design (lead, 2027-01-01):
  - Every step has: a **start screen**, optional **setup screen(s)**,
    and a **finish screen**. Only the last screen of a step is a
    real finish screen. The phase 1→2 middle screen in "Prepare the
    disks" is a **setup screen**, not a finish screen.
  - **Exit installer** exists ONLY on the main menu and on step
    start screens. Exit asks for confirmation and saves state (the
    restart flow offers reset — existing behaviour).
  - Step **start screens**: Back → previous step (existing
    confirmation rule), Escape to shell, Exit installer, and the
    step's own action (start/run).
  - **Setup screens** (everything after the start screen up to the
    finish screen): Back → one screen back **within the current
    step only**; Escape to shell; NO exit-installer option.
  - **Finish screens**: View log (when a step log exists), Back →
    this step's **start screen**, **Continue → next step's start
    screen**, Escape to shell; NO exit-installer option.
  - **Escape to shell on every screen**; after `exit` in the shell
    the installer returns to **exactly the screen the user left**
    (fixes Bug 1: today the finish screen returns to the step start
    screen).
  - Bug 2 (exit from the disk-chooser screen landing on a result
    screen with code 1) is fixed by this model: setup screens have
    no exit path.
- Tasks:
  1. Wizard/step navigation reworked to the start/setup/finish model
    for the network step, disks step and placeholders, preserving
    existing per-step logic and the no-forward-unless-done rule.
  2. Shell-escape resume returns to the originating screen.
  3. Finish screen items: View log / Back to step start / Continue
    to next step's start / Escape to shell.
  4. Tests: exit availability per screen type, back semantics
    (within-step vs cross-step), shell-escape returns to the same
    screen (start, setup, finish), finish screen items, no exit
    path from setup/finish screens.
- Safety: navigation only; simulated; lead live-checks after push.
- Implementation notes: wizard owns step start screens; new
  `StepBack` exception lets a step's first setup screen go back to
  the start screen without a finish screen (disks drive screen);
  Exit items removed from result screens, intermediate menu and
  all-complete screen; quit key ignored on setup/finish screens
  (menu re-shown); shell escape re-shows the originating screen
  (Bug 1); drive-screen exit no longer lands on an rc-1 result
  (Bug 2). 255 tests (+6 `TestNavigationModel`).
- Review verdict: **PASS** (2027-01-01, first attempt). Minor
  non-blocking notes: (1) plain-text EOF spin on the finish screen
  (pre-existing; could treat EOF distinctly later); (2)
  `_run_step` unknown-action fallback treats as Continue
  (pre-existing; "restart" would be safer — candidate for a later
  round); (3) `q` on setup/finish screens re-shows the menu with no
  hint (task 7 could add a hint line); (4) Retry goes to the step
  start screen, not a direct re-run (acceptable).
- Manager final check: **passed** (2027-01-01) — 255 tests OK;
  docs untouched by workers; artifacts cleaned; nothing destructive.
- Note: more special middle screens may appear in later rounds; the
  model above is the default rule for them until the lead decides
  otherwise.

### Round 4 — task 7: visual pass (menu box, separators, alignment, LUKS text)

- Status: **finalised** (2027-01-01) — approved by the lead.
  Fresh max-3 loop. Do after task 6 (same files).
- Design (lead, 2027-01-01):
  - **Menu box**: double-line border (╔═╗/╚═╝ style) — the menu is
    the only box.
  - Info/plan/command text is NOT boxed. Instead: sections separated
    by `--------` separator lines and **left-aligned to a common
    left margin**. The wider the content lines, the further left the
    block starts; menus (narrower) keep their own centred geometry.
    Text wraps at the available width but **never mid-word**.
  - The phase 1→2 screen shows: status info block, separator,
    commands block, separator, menu box — each visually separated.
  - **LUKS text fix**: the intermediate menu info must match the
    chosen layout — with encryption: "…LUKS formatting…"; without:
    no LUKS mention (bug: text at disks.py `_intermediate_menu`
    hardcodes "LUKS formatting").
- Tasks:
  1. UI backends (curses + plain): double-lined menu box; helper for
    boxed-free info sections with `--------` separators and common
    left alignment; word-safe wrapping.
  2. disks.py: intermediate menu restructured into the separated
    sections; info text conditional on encryption choice.
  3. Tests: separator presence/order, left alignment consistency,
    no mid-word breaks, encrypted vs plain info text, menu box
    rendering unchanged in item handling.
- Safety: display only; simulated; lead live-checks after push.
- Status: **pushed** (2027-01-01), awaiting the lead's live check.
- Implementation notes: `ui.py` gains `SECTION_SEPARATOR`,
  `CONTENT_LEFT_MARGIN = 0`, `QUIT_HINT`, `wrap_word_safe`,
  `section_lines`, double-line `menu_box_top/bottom` in both
  backends; `show_menu` gains `info_sections`/`quit_hint`. Plain
  backend box padding fixed (borders and item lines now equal
  length). `disks.py` `_intermediate_menu` takes `encrypt` and
  builds status + command sections; plain variant has no LUKS
  mention (bug fixed). Quit hint on setup/finish screens and the
  all-complete screen. 282 tests (+27).
- Review verdict: **PASS** (2027-01-01, first attempt, no fix
  round). Notes: left margin 0 is a literal reading of "common left
  margin" — the lead should eyeball whether the dynamic-margin
  reading ("the wider the lines, the further left") was meant;
  pre-existing LUKS text in the Back-to-partitioning result summary
  recorded under Open suggestions.
- Manager final check: **passed** (2027-01-01) — 282 tests OK;
  docs untouched by workers; artifacts cleaned; nothing destructive.
- Live check (lead, 2027-01-01): menus and per-screen options good;
  the LUKS fix verified (no-encryption run shows no LUKS text on the
  intermediate screen). Finding: the Finalize confirmation screen
  looks messy next to the intermediate screen — handled by task 8.

### Round 4 — task 8: Finalize confirmation screen structure

- Status: **finalised** (2027-01-01) — approved by the lead after
  discussion (his points 1–4). Fresh max-3 loop.
- Lead decisions (2027-01-01):
  - The Finalize confirmation screen gets the same structured
    treatment as the intermediate screen: left-aligned sections with
    `--------` separators; the Yes/No menu box moves BELOW the
    sections (consistency with the intermediate screen).
  - The phase 1 command list header adapts to the layout: no
    "LUKS format" in the header when encryption is off (hardcoded
    text at disks.py ~1583 today).
  - The summary line "Commands: N" shows only what this screen
    commits to — the **phase 1 count** (e.g. 16), matching the list
    below it — not the whole plan count (phase 1 + phase 2).
- Tasks:
  1. disks.py Finalize confirmation: render via `info_sections`
     (layout summary section, phase 1 commands section), menu box
     below; header adapts to encryption; "Commands:" counts phase 1
     only.
  2. Tests: section order/separators on the confirmation screen,
     header text encrypted vs plain, Commands count = phase 1 count,
     box below sections; existing tests updated, none weakened.
- Safety: display only; simulated; lead live-checks after push.
- Status: **pushed** (2027-01-01), awaiting the lead's live check.
- Implementation notes: `layout_summary_lines` now takes `phase1`
  (Commands count = phase 1 only); `_confirm` gained an optional
  `info_sections` parameter (manual-flow path unchanged); the
  Finalize confirmation renders two sections — prompt + layout
  summary, then phase 1 commands with the WIPES/dry-run warning as
  the last line — header adapts to encryption. 287 tests (+5).
- Review verdict: **PASS** (2027-01-01, first attempt). Judgment
  calls noted: warning line inside the commands section (2
  separators total); summary line indentation collapsed to margin 0
  by task 7's word-safe wrapping (consistent with the intermediate
  screen).
- Manager final check: **passed** (2027-01-01) — 287 tests OK;
  docs untouched by workers; artifacts cleaned; nothing destructive.

### Round 4 — task 9: warning section + menu highlight/padding

- Status: **finalised** (2027-01-01) — approved by the lead
  ("just add another --------------------------"; highlight question
  answered). Fresh max-3 loop.
- Lead decisions (2027-01-01):
  - The "Confirming WIPES…" warning on the Finalize confirmation
    screen becomes its **own section** with its own `--------`
    separator (three sections: prompt + layout summary, phase 1
    commands, warning).
  - Menu highlight: only the **item text** is reverse-highlighted;
    the box padding stays in the normal attribute (the whole row is
    no longer greyed).
  - **Equal space left and right** of each menu item inside the box
    (items centred; padding symmetric).
- Tasks:
  1. disks.py: warning as a third section on the confirmation
     screen.
  2. ui.py curses backend: reverse attr on the item text only;
     symmetric padding (centred items) in the menu box.
  3. Tests: three sections/separators on the confirmation screen;
     highlight covers only the text; padding symmetric on both sides
     of every row; existing tests adapted, none weakened.
- Safety: display only; simulated; lead live-checks after push.
- Status: **pushed** (2027-01-01), awaiting the lead's live check.
- Implementation notes: disks.py confirmation passes three sections
  (summary, commands, warning); ui.py curses: new
  `center_in_width` centres every menu row, selected row draws the
  reverse attr on the text cells only (padding/borders normal);
  blocked rows keep whole-row dim. 293 tests (+6).
- Review verdict: **PASS** (2027-01-01, first attempt). Notes: odd
  padding remainder goes to the right side; blocked rows keep
  whole-row dim (only the reverse highlight was scoped to text-only
  — lead may want dim text-only too); `center_in_width` not in
  `__all__` (harmless).
- Manager final check: **passed** (2027-01-01) — 293 tests OK;
  docs untouched by workers; artifacts cleaned; nothing destructive.
- Live check (lead, 2027-01-01): task 9 good, but the main menu's
  locked rows still dim the row sides — handled by task 10.

### Round 4 — task 10: menu row sides always white

- Status: **finalised** (2027-01-01) — lead live-check finding.
  Fresh max-3 loop.
- Lead decision (2027-01-01): on menu rows the **sides** (padding
  and the `║` side-border characters of the row) must always be
  white/normal. Locked items: only the **item text** dimmed, still
  non-selectable. Unlocked items: white text, selectable (the
  navigated row keeps the reverse text highlight as selection
  feedback).
- Cause: the curses `_draw` blocked-row branch draws the whole row
  string (borders + padding included) with `A_DIM`.
- Tasks:
  1. ui.py curses `_draw`: draw every menu row's structure (borders
     + padding) in the normal attribute; apply `A_DIM` only to the
     item text cells on locked rows (same overlay technique as the
     selected row's reverse highlight).
  2. Tests: locked rows — border/padding cells attr 0, text cells
     A_DIM; all rows — border cells attr 0; existing tests adapted,
     none weakened.
- Safety: display only; simulated; lead live-checks after push.
- Status: **live-confirmed** (lead, 2027-01-01, via the
  "prepare disks section done for now" declaration).
- Implementation notes: ui.py curses `_draw` blocked branch now draws
  the row structure (borders + padding) in the normal attribute and
  overlays `A_DIM` on only the item text cells, using the same
  floor-left offset as the selected row's reverse highlight.
  295 tests (+2 net).
- Review verdict: **PASS** (2027-01-01, first attempt). Minor note:
  the dim offset is not pinned relative to the selected row's reverse
  offset in tests (optional hardening for a later round).
- Manager final check: **passed** (2027-01-01) — 295 tests OK;
  docs untouched by workers; artifacts cleaned; nothing destructive.

---

- Implementation notes: Finalize is confirmation-only with a layout
  summary in the detail; non-empty disks get a Continue/Back warning
  screen and the plan wipes each partition device; `run_command`
  streams stdout char-by-char with an `announce` parameter used for
  cryptsetup steps; execution is split into phase 1 (partition/
  format/encrypt) → intermediate Mount now / Back menu → phase 2
  (mounts), with pre-flight unmount + LUKS close. `partitioned`
  recorded after phase 1, `executed` only after phase 2. 207 tests.
- Review verdict: **PASS** (re-review, 2026-12-31).
- Manager final check: **passed** (2026-12-31) — 207 tests OK; no
  tracked docs edited by workers; nothing destructive executed.

---

## Open suggestions — awaiting lead decision

- **(2027-01-01, from task 7 review)** The Back-to-partitioning
  result summary in `disks.py` still says "phase 2 (unlock,
  encrypted filesystems and mounts)" regardless of the layout —
  same class of LUKS-text bug as the fixed intermediate menu, but
  on the result screen. **RESOLVED (lead, 2027-01-01): fix
  approved — task 13.**
- **(2027-01-01)** Alignment interpretation: sections are rendered
  at left margin 0 (always left). **RESOLVED (lead, 2027-01-01):
  option (a) — margin 0, always left — confirmed; closed, no
  change.**
- **(2027-01-01, from task 6 review)** `_run_step` unknown-action
  fallback treats the action as Continue; "restart" would be the
  safer default for the no-forward-unless-done rule. Pre-existing.
  **ON HOLD (lead, 2027-01-01: "we have to have that for the
  moment"). Note: the lead understood this to be about placeholder
  steps; the manager clarified it is a defensive default for
  unrecognised action strings (unreachable with today's menus).
  Lead may revisit.**
- **(2027-01-01, from task 6 review)** Plain-text backend EOF spin:
  exhausted stdin loops on screens where quit is ignored
  (pre-existing). **RESOLVED (lead, 2027-01-01: fix approved —
  task 13).**
- **(2027-01-01, manager finding, Round 5 coder note)** install.py's
  argparse description still says "Round 2: navigation only; steps are
  placeholders" — stale since Round 3. Pre-existing minor; cleanup in
  a later docs/polish task (not blocking Round 5).
- **(2027-01-01, manager finding during task 13 live check)** The
  Back-to-partitioning result summary (task 13 fix 1's text) is
  never shown to the user: the editor loop intercepts it and
  re-shows the layout editor directly; `_result` logs the message
  but not the summary. The fix is correct and unit-tested, but it
  has no live-visible effect. Options: (a) leave as internal-only;
  (b) log the summary into the step log (visible via View log);
  (c) surface it on the editor after returning. **RESOLVED (lead,
  2027-01-01): option (a) — leave internal-only; closed, no
  change.**

## Deferred features — do NOT implement unless the lead asks

- **systemd stage files** (lead, 2027-01-01, Round 5): out of scope —
  OpenRC only; a systemd install is manual or the user does not use the
  script. (current-stage3-amd64-systemd/ etc. exist on mirrors.)
- **nomultilib / hardened stage variants** (lead, 2027-01-01,
  Round 5): out of scope — the plain amd64 openrc stages are the
  multilib ones the lead wants.
- **MBR / legacy-BIOS partitioning** (lead, 2027-01-01, disks audit):
  out of scope — GPT only. Handbook chapter 4 not implemented.
- **BIOS boot partition** (lead, 2027-01-01, disks audit): out of
  scope (only needed for GPT disk + legacy BIOS firmware).
- **Extra filesystem choices (f2fs, ntfs)** (lead, 2027-01-01,
  disks audit): none — vfat/ext4/xfs/btrfs only.
- **Separate /tmp partition** (lead, 2027-01-01, disks audit):
  not offered; manual path covers anyone who wants it. A tmpfs /tmp
  would be an fstab/systemd choice in a later round, not a layout one.
- **Wi-Fi option for "Configure the network"** (lead, 2026-12-31):
  Round 3 assumes an ethernet cable. A Wi-Fi option (e.g. via `nmtui`)
  comes later.
- **Swap file when swap partition is disabled** (lead, 2026-12-31):
  may be offered later in "Finalizing". On hold until then.

### Round 4 — task 11: btrfs subvolumes + omission notice

- Status: **finalised** (2027-01-01) — approved by the lead
  ("We go with A… So you can proceed with this."). Fresh max-3 loop.
- Lead decisions (2027-01-01):
  - **Both root and home btrfs:** the installer creates subvolumes
    `@` (root) and `@home` (home) and proceeds as now.
  - **Not both btrfs (lead's literal condition: "notice if not both
    are choosen for btrfs"):** no subvolumes; plain btrfs filesystem
    on any btrfs side; at Finalize a **notice window** appears right
    before the plan-and-commands confirmation, telling the user that
    subvolume/snapshot support is being left out. Notice has
    Continue/Back (Back returns to the layout editor).
    **PARTLY SUPERSEDED (lead, 2027-01-01, live-check finding):**
    the implemented trigger `not both_btrfs(layout)` was too broad —
    it also fired for the zero-btrfs case (lead: notice must NOT
    appear for xfs layouts). New decision: the notice shows exactly
    when ONE of root/home is btrfs (home off = non-btrfs); zero or
    two btrfs sides → no notice. Implementation lands as task 14.
  - Subvolume commands must appear in the phase 2 command list in
    the both-btrfs case (mount root → create `@` → remount
    `subvol=@`; mount home → create `@home` → remount
    `subvol=@home`), encrypted variant after luksOpen+mkfs.
  - Separate /tmp: not offered (see Deferred features).
- Tasks:
  1. disks.py: notice window at Finalize when not both btrfs;
     subvolume flow in phase 2 when both btrfs; command lists show
     the subvolume commands.
  2. Tests: notice presence/absence per layout; subvolume command
     order (plain + encrypted); no subvolume commands otherwise;
     existing tests adapted, none weakened.
- Safety: plan/display only for workers; mount/umount/mkfs remain
  lead-live-tested. **Reminder for the fstab round:** subvol= entries
  needed in /etc/fstab when subvolumes exist.
- Status: **pushed** (2027-01-01), awaiting the lead's live check.
- Implementation notes: `both_btrfs()` + `SUBVOLUME_OMISSION_NOTICE`
  exported; `_btrfs_subvolume_mount_sequence()` emits the 4-command
  dance per device; `build_plan` swaps the root/home mounts for the
  dance only in the both-btrfs case (encrypted variant via
  `target()` → mapper devices, phase 2); notice window hooks the
  Finalize branch right before the confirmation; phase 2 mount
  verification reads `cmd[-1]`. 307 tests (+12).
- Review verdict: **PASS** (2027-01-01, first attempt). Judgment
  calls for the lead's live check: notice default selection is Back;
  notice text not tailored per layout; notice shown in dry-run.
- Manager final check: **passed** (2027-01-01) — 307 tests OK;
  docs untouched by workers; artifacts cleaned; nothing destructive.

### Round 4 — task 12: wrap flat info lines (empty notice fix)

- Status: **finalised** (2027-01-01) — approved by the lead
  ("We fix this the way you propose"). Fresh max-3 loop.
- Live-check finding (lead, 2027-01-01, task 11): the subvolume
  omission notice appeared EMPTY in curses. Root cause: the notice is
  one ~350-char string passed via `info_lines`; the curses backend
  draws flat info lines one-string-per-line at
  `x = (cols - len(line)) // 2`, so a line wider than the terminal
  gets a negative x and `_addstr`'s guard silently skips it. Any flat
  info line wider than the terminal would vanish in curses.
- Lead-approved fix (2027-01-01):
  1. Curses backend: word-safe-wrap each flat `info_lines` entry at
     the available width (reuse `wrap_word_safe`) and draw the wrapped
     lines centred below the box.
  2. Regression tests: the notice renders in curses (non-empty,
     wrapped, never mid-word); a deliberately over-long flat info line
     is visible, not dropped.
  3. No visual change on screens whose info lines are short (wrap is
     a no-op there). Flat look stays centred (not sections) unless the
     lead says otherwise.
- Tasks:
  1. ui.py `CursesUI._draw`: wrap flat info lines word-safely before
     drawing (geometry/footers account for the wrapped line count).
  2. Tests as above; existing tests adapted, none weakened.
- Safety: display only; simulated; lead live-checks after push.
- Status: **pushed** (2027-01-01), awaiting the lead's live check.
- Implementation notes: `CursesUI._draw` word-safe-wraps each flat
  `info_lines` entry at `max(1, cols)` via `wrap_word_safe`; short
  lines pass through byte-identical; geometry and footer track the
  wrapped count. 311 tests (+4).
- Review verdict: **PASS** (2027-01-01, first attempt). Notes: a
  single word wider than the terminal still vanishes (documented
  trade-off of word-safe wrapping); the footer/hint is not wrapped
  (pre-existing, out of scope).
- Manager final check: **passed** (2027-01-01) — 311 tests OK;
  docs untouched by workers; artifacts cleaned; nothing destructive.

### Round 4 — closing audit of "Preparing the disks" (2027-01-01)

- Manager audited the handbook chapter against `disks.py`: everything
  the chapter requires for the agreed scope is implemented (GPT
  partitioning, ESP FAT32, ext4 -T small boot, xfs/btrfs root, swap
  mkswap/swapon, LUKS per lead decisions, mount order, wipefs,
  pre-flight, manual path). Deviations from the handbook are lead
  decisions (swap rule, ESP 2 GiB, /boot partition, plain mkfs.xfs,
  parted instead of fdisk).
- Lead decisions (2027-01-01): GPT only (no MBR/legacy, no BIOS boot
  partition); no extra filesystems; fstab/crypttab/initramfs belong
  to later rounds.
- Lead decisions (2027-01-01, follow-up): btrfs subvolumes follow
  option **(A)** — created only when BOTH root and home are btrfs
  (`@` for root, `@home` for home); otherwise a notice window at
  Finalize warns that subvolume/snapshot support is left out
  (lead's literal condition: notice when both are not chosen for
  btrfs). Separate /tmp partition: **not offered** (lead confirmed).
  Implemented as task 11 below.

### Round 5 — The stage file (PUSHED, awaiting lead live check — 2027-01-01)

- Status: **pushed to `dev`, awaiting the lead's live check** — lead
  go-ahead given ("Yes it seems to be ready, you can start",
  2027-01-01). Fresh max-3 loop used: **1 main + 1 fix attempt.**
  Design agreed in discussion; implementation per the final agreed
  design below.
- Final agreed design:
  - Step entry (Run): verify /mnt/gentoo is mounted (read-only
    check); time sync via `chronyd -q` (lead tests live; fallback
    discussed only if chronyd missing); show before/after date, log.
  - Setup window A (stage file & mirror): stage variant toggle
    (desktop-openrc DEFAULT ↔ openrc), mirror cycle through THREE
    defined mirrors — Sweden/Europe `https://ftp.lysator.liu.se/
    gentoo/` (DEFAULT, lead's), USA `https://gentoo.osuosl.org/`
    (OSU OSL), Asia `https://mirrors.aliyun.com/gentoo/` (Alibaba)
    — all three verified 2027-01-01 to serve identical pointer files
    (latest-stage3-amd64-openrc.txt / -desktop-openrc.txt; current
    file 20261231T001550Z, openrc 277937180 bytes ≈ 265 MiB,
    desktop 910851796 bytes ≈ 869 MiB); info section shows the
    discovered filename + size; items: "Download stage file" (auto:
    fetch pointer file, parse, wget → curl → Python urllib fallback,
    save to /mnt/gentoo), "Do it manually (links)" (boxed instructions
    first: pick mirror → releases/amd64/autobuilds/ → variant dir →
    press d → q; links launched FROM /mnt/gentoo; after exit verify:
    0 files → back with message, 1 → proceed, several → show and
    return to window A), shell escape, back.
  - Post-download window: "Extract stage file" (exact handbook tar
    command, streamed) / "Delete stage file and download a new"
    (removes the file, returns to window A) / shell escape / back.
  - Setup window B (make.conf): edit /mnt/gentoo/etc/portage/make.conf
    IN PLACE, never overwrite: COMMON_FLAGS gets -march=native
    (insert into an existing active line if present, else append);
    MAKEOPTS set to the computed value; RUSTFLAGS (lead's exact
    string) + MAKEOPTS lines appended when absent or only
    commented-out. Window shows the computed values first.
  - Finish screen: standard (View log, Continue, ...); step completion
    unlocks "Installing base system".
  - State: stage choices recorded for resume; one log per step;
    dry-run executes nothing; systemd-filename warning (out-of-scope
    stage detected → warn, continue) recorded under the lead's blanket
    approval — veto available.
- Lead decisions (2027-01-01, write-up + answers):
  - OpenRC default; systemd install = manual or don't use the script
    (systemd stage files out of scope — record as deferred).
  - Multilib (plain amd64 stage = the multilib one; nomultilib is a
    separate variant, out of scope). Lead confirmed (answer 7).
  - Stage-file verification (gpg/DIGESTS/sha256) SKIPPED (lead;
    manual option remains) — deliberate handbook deviation. Confirmed
    (answer 7).
  - Time sync: `chronyd -q` (handbook method). Lead assumes chronyd
    is on the minimal image; he will test live — if it works it works;
    if chronyd is missing, a fallback (built-in Python SNTP → date -s)
    would be discussed as a fix task. (Answer 3.)
  - Default stage variant: **desktop-openrc** (answer 4).
  - MAKEOPTS rule FINAL (answer 1): -j == -l always. Value = T-1 when
    RAM can max all threads (R >= 2*T, i.e. floor(R/2) >= T), else
    floor(R/2) (2 GiB per job, handbook rule). Examples: 8 threads /
    16 GB -> -j7 -l7; 32 threads / 12 GB -> -j6 -l6.
  - Extraction: separate user-chosen item after download; post-download
    items: "Extract stage file" / "Delete stage file and download a
    new" (re-initiate the download) / shell escape / back (answer 5;
    manager agrees — fits the established pattern and covers wrong
    variant/mirror).
  - make.conf: **edit in place, never overwrite** (answer 6): ensure
    COMMON_FLAGS contains -march=native (edit the existing line if it
    exists but misses it; add the line if absent); ensure MAKEOPTS is
    the computed value; add RUSTFLAGS (lead's exact string) and MAKEOPTS
    lines when entirely absent.
  - Navigation: start window, one or more setup windows, result window
    with View log; standard defaults (back/shell-escape) apply.
  - Download/mirror approach SETTLED (lead, 2027-01-01): BOTH paths —
    auto via the stable autobuilds pointer files (three defined
    mirrors: Sweden default, USA, Asia) + links-manual safety net
    (lead: "Your suggestion is good with both options"; three-mirror
    idea his, manager agreed it is worth it). No custom-URL option —
    three mirrors + the manual links path cover everything.
- Manager research (verified 2027-01-01):
  - Handbook chapter structure matches the lead's four actions;
    make.conf ("Configuring compile options") IS part of this chapter.
  - Mirror autobuilds layout identical on all official mirrors;
    `latest-stage3-amd64-openrc.txt` / `-desktop-openrc.txt` pointer
    files give the current filename + size in one parseable line
    (e.g. `20261231T001550Z/stage3-amd64-openrc-20261231T001550Z.tar.xz
    277937180`). Sizes: openrc ≈ 265 MiB, desktop-openrc ≈ 869 MiB.
  - Open questions sent to the lead: (1) MAKEOPTS -l rule exactness;
    (2) mirror choice UX; (3) time-sync mechanism (chronyd vs built-in
    Python SNTP) + live-image tool check (`command -v chronyd wget
    curl links`); (4) default variant desktop vs plain; (5) extraction
    automatic vs separate action; (6) make.conf append vs fresh +
    window B contents; (7) record skip-verification / systemd deferred
    / multilib=default.
- Planned defensive detail: step verifies /mnt/gentoo is mounted before
  downloading (covers the manual-disk path); state records the stage
  choices for resume; one log per step; dry-run executes nothing.
- Worker cycle (2027-01-01):
  - Coder (session `6e45971e`, archived after commit): implemented
    the real step — `gentoo_install/steps/stage.py` (~1080 lines),
    `gentoo_install/runner.py` (+`cwd` kwarg on `run_command`),
    `tests/test_stage.py` (new, 73 tests), adapted
    `tests/test_wizard.py` + `tests/test_network.py` (placeholder
    count 7→6), `tests/test_runner.py` (+2 cwd tests). Suite:
    **392 tests, all passing** (baseline was 317).
  - Reviewer (session `e6dc9279`, archived after commit):
    **overall PASS, no BLOCKERs, no open MINORs** — all ten reviewed
    areas verified adversarially against the agreed design. Its one
    MINOR (missing suite test for the runner `cwd` passthrough) was
    resolved by fix coder (`40589bd6`, archived after commit) and
    re-reviewed: **MINOR RESOLVED, Round 5 overall PASS, nothing open.**
- Manager final check: **passed** (2027-01-01) — diff inspected
  (`stage.py` new, `runner.py` additive `cwd` passthrough only,
  test files per plan); 392 tests OK; no `__pycache__`/state/log
  artifacts; MAKEOPTS rule re-verified against the lead's own
  examples (8t/16 GiB→7, 32t/12 GiB→6, guard ≥1); AGENTS.md/
  README.md untouched by workers.
- Live-check items for the lead (Round 5):
  1. **chronyd presence on the live image** — `chronyd -q` runs on
     the step entry; if chronyd is missing the step fails with rc 127
     by design (fallback would be discussed as a fix task).
  2. Pointer fetch on slow networks blocks window A entry (TUI
     suspended) — intended behaviour.
  3. Auto-download two different variants (toggle desktop↔plain and
     download both) leaves two archives; the manual-links path then
     reports "several" stage files.
  4. Deleting the stage file via shell escape, then choosing
     "Extract stage file" — should fail gracefully.
  5. make.conf in-place edit: stock stage3 has a single active
     MAKEOPTS line; only the first active line is edited — worth one
     glance on the extracted system.
  6. NITs recorded (not blocking): links exit code ignored in the
     manual path (shows "Nothing was downloaded" instead of "links
     not found"); CRLF→LF normalisation of make.conf; em-dash in
     menu labels assumes UTF-8 terminal.
- Lead live-check report (2027-01-02) — findings IN DISCUSSION:
  - (5) make.conf edited correctly — CONFIRMED working.
  - (2) OK; (4) not tested yet (next live run).
  - (1) FINDING: chronyd exists on the live image, but date after
    the step is one hour behind the lead's actual time (23:20 vs
    00:20, Stockholm = UTC+1 in winter). Manager analysis: exactly
    one hour = UTC-vs-CET display (live image shows UTC by default)
    OR chronyd not adjusting at all — the implemented command is
    bare `chronyd -q` (no server argument; the handbook uses
    `chronyd -q 'server 0.gentoo.pool.ntp.org iburst'`), which only
    syncs if the live image has a chrony config with servers.
    Diagnostic for next live run: `TZ='Europe/Stockholm' date` after
    the step (correct local time shown => clock right, display UTC).
    **DECIDED (lead, 2027-01-02, "we can go on your proposal"):**
    pass the handbook's explicit server argument
    (`chronyd -q 'server 0.gentoo.pool.ntp.org iburst'`) so the sync
    is deterministic, and leave the live image on UTC with a note in
    the time-sync window ("live image runs UTC; the installed
    system's timezone is set in Configuring the system"). No live
    timezone change.
  - **DECIDED (lead, 2027-01-02):** re-extraction guard follows the
    LEAD'S model, manager agrees: extraction is possible once per
    fresh /mnt/gentoo. After a successful extraction the post-download
    window no longer offers "Extract stage file"; the only way to
    extract again is to re-run Prepare the disks, which recreates a
    fresh /mnt/gentoo. Manager's earlier proposal (a) (re-offer after
    delete+new download) was rejected as pointless: the lead spotted
    that delete→download→extract overwrites the same tree and is
    equivalent to unguarded re-extraction. Consequence accepted by
    the lead: re-running Prepare disks re-runs phase 1 (partitioning,
    wipe warning) — safe this early, target disk holds only the stage
    tree; in manual-disk mode the flag also clears (harmless: tar
    overwrite semantics unchanged). Mechanism: disks step clears the
    stage extraction flag on successful completion (cross-step state
    write, documented).
  - **DECIDED (lead, 2027-01-02, point 2):** download progress and
    extraction progress must NOT clutter the step log (currently only
    this step's log is affected; low priority but approved). Fix:
    opt-in flag on run_command (e.g. `log_output=False`) used by the
    stage download and tar commands only — command line + exit status
    + short summary (download: file size/duration) still logged;
    progress/verbose output stays on the terminal only. No global
    change.
  - All three fixes bundled as ONE task (Round 5 fix task, fresh
    max-3 loop). **Lead started it ("start", 2027-01-02).**

### Round 5 — task 15: live-check fixes (chronyd server arg,
### re-extraction guard, log clutter)

- Status: **pushed to `dev`, awaiting the lead's live check** — lead
  go-ahead given ("start", 2027-01-02). Fresh max-3 loop used:
  **1 main attempt, 0 fix attempts** (reviewer PASS first time).
  Scope = the three DECIDED fixes in the lead live-check report
  block above, nothing else (NITs stay recorded, not in scope).
- Scope:
  1. stage.py `CHRONYD_CMD` gains the handbook's explicit server
     argument (`server 0.gentoo.pool.ntp.org iburst`); the time-sync
     window gains a note line: live image runs UTC, the installed
     system's timezone is set in "Configuring the system".
  2. Re-extraction guard (lead's model): successful extraction sets an
     `extracted` flag in the stage state; the post-download window then
     hides "Extract stage file" and shows a guidance line (re-run
     Prepare the disks for a fresh /mnt/gentoo to extract again); the
     disks step clears the flag on every successful completion
     (default and manual paths — documented cross-step write).
  3. runner.py `run_command` gains an opt-in `log_output` flag
     (default True = current behaviour); the stage download (wget/curl)
     and tar extraction commands pass `log_output=False`: command line
     + exit status + short summary (download: size/duration) still
     logged, progress/verbose output terminal-only.
  4. Tests for all three (menu-shape/flag lifecycle, render test per
     AGENTS.md §8 where a screen changes, log-content assertions);
     suite stays green.
- Acceptance: suite green (record count); no artifacts; diff limited to
  stage.py, runner.py, disks.py + tests; nothing else changed.
- Worker cycle (2027-01-02):
  - Coder (session `23863ee4`, archived after commit): implemented
    all three fixes + tests. Suite **392 → 406** (+14: 8 stage,
    4 disks, 2 runner), all passing.
  - Reviewer (session `854a9993`, archived after commit):
    **overall PASS, no open findings, no fix attempt needed.**
    Verified per-fix with file:line evidence; confirmed the coder's
    six notes (flag inheritance at step entry, dry-run records no
    claims, label-based dispatch, disks clear on both rc-0 paths
    only, download summary covers all three download routes, no
    scope creep); confirmed the adapted test was not weakened; the
    §8 render test drives the real CursesUI and would catch the
    task-11/12 dropping failure mode.
- Manager final check: **passed** (2027-01-02) — diff stat matches
  the expected seven files; 406 tests OK; no artifacts; key spots
  spot-checked (CHRONYD_CMD stage.py:90, UTC_NOTE :95, log_output
  runner.py:148, flag set stage.py:1009 / seeded :432 /
  _prior_extracted :496, disks clear :906 called at :1387 and
  :1469 — both rc-0 paths only).
- Cosmetic NITs recorded (reviewer; no action, lead may revisit):
    1. The guarded post-download menu pre-highlights "Delete stage
       file and download a new" (selected=0 pattern) — mildly
       destructive action as default selection; harmless.
    2. The guarded window still shows the "Extraction command:
       tar xpvf ..." info line while extraction is hidden —
       informative, mildly confusing.
- Live-check items for the lead (task 15):
  1. Time sync now uses the explicit handbook server argument — the
     clock should be right; remember the live image DISPLAYS UTC by
     design (the new note line says so); compare against your phone,
     not the wall clock, if the live image shows UTC.
  2. Re-extraction guard: after a successful extraction "Extract
     stage file" disappears from the post-download window (guidance
     line instead); after re-running Prepare the disks (successful
     completion, default or manual path) extraction is offered again.
     Note: this changes old live-check item 4 — with the guard, the
     delete-then-extract graceful-failure path only applies before
     the first successful extraction.
  3. Stage step log: no more wget progress / tar file-list spam —
     only command lines, exit codes and the new download summary
     (size + duration).
  4. The two cosmetic NITs above — glance at them; if they bother
     you they become part of the next task (not started unprompted).
- Lead live-check results for task 15 (2027-01-02):
  - (1) CONFIRMED: correct time against UTC; the lead accepts the
    UTC display resolving later via /etc/localtime in "Configuring
    the system" (manager confirmed: that round writes /etc/timezone
    + the localtime link per the handbook).
  - (3) CONFIRMED: the step log is clean now.
  - (4) CONFIRMED (old item): deleting the stage file via shell
    before extracting gives the graceful "corrupt or incomplete"
    error with a retry that restarts the step.
  - (2) PARTIAL + NEW REQUIREMENT (lead): the extract guard works,
    BUT he also wants downloads blocked in the same state — "Only
    one download and extract per prepare disks step." RESOLVED into
    **task 16** below after discussion (lead confirmed the rule set:
    "Yes this seems about right. Start the next task").

### Round 5 — task 16: download lock, delete-item removal, resume path

- Status: **pushed to `dev`, awaiting the lead's live check** — lead
  go-ahead given ("Yes this seems about right. Start the next task",
  2027-01-02). Fresh max-3 loop used: **1 main + 1 fix attempt**.
- Lead decision (2027-01-02, confirmed rule set): one prepare-disks
  cycle = exactly one download + one extraction. The variant choice is
  locked per cycle; changing it (openrc <-> desktop-openrc) requires
  re-running Prepare the disks (lead: fine this early; also avoids the
  tar superset/subset hazard he identified — desktop-over-openrc is
  safe, openrc-over-desktop would leave a mixed tree).
- Scope (6 items):
  1. **Download lock:** a persisted `downloaded` flag in the stage
     state, set on the first SUCCESSFUL download completion (auto path
     and manual-links path when exactly one file is found). Failed
     downloads do NOT set it (retry stays possible); dry-run sets
     nothing. While set, window A hides both download paths, the
     variant toggle and the mirror cycle, and shows a guidance note
     (one download+extract per Prepare-the-disks run; re-run Prepare
     the disks to change the variant/start over).
  2. **Extract lock:** unchanged (task 15).
  3. **"Delete stage file and download a new" removed entirely**
     (lead: pointless under the new rule) — item gone from the
     post-download window in ALL states; the dead handler goes with
     it. Post-window menu: 3 items unguarded [Extract, Shell, Back],
     2 guarded [Shell, Back].
  4. **Resume path (manager addition, lead-approved):** flags are
     monotonic (extracted implies downloaded). Guarded window A offers
     ONE context-appropriate "Continue" item: -> post-download window
     when downloaded but not extracted; -> window B (make.conf) when
     extracted but make.conf not written; no Continue item when the
     step is complete. This fixes the resume dead-end (extract -> quit
     before make.conf -> restart could never complete the step).
  5. **Wording fix:** the extract-failure summary currently advises
     "delete it and download a new one, then retry" — false under the
     new rule; it must guide to re-running Prepare the disks instead.
  6. **Disks clearing:** the disks step's cross-step write clears BOTH
     flags on every successful completion path (default + manual),
     not on failure paths (extend task 15's mechanism, documented).
- Test obligations: flag lifecycle (set on auto/manual success, not on
  failure, not on dry-run); window A guarded states per flag state;
  menu-shape adaptations (post window 4->3 / 3->2 items; these are
  spec changes, not weakenings); disks clears both flags; extract
  failure wording; §8 real-backend render test for the guarded window
  A (long guidance text); suite green.
- Acceptance: suite green (record count); no artifacts; diff limited to
  stage.py, disks.py (+ runner.py only if truly needed) and tests.
- Worker cycle (2027-01-02):
  - Coder (session `1ce4229d`, archived after commit): implemented
    all six scope items. Suite **406 → 415** (+11 new, -2 deleted
    with the removed feature), all passing.
  - Reviewer (session `d58e39c6`, archived after commit): first pass
    found **F1 (MAJOR)** — the step-entry seed rebuilt `stage_state`
    with `stage_file: None`, clobbering the persisted filename, so
    the new "downloaded, not extracted" resume state could not extract
    (defensive branch reached; false dry-run text in a real run).
    Fix attempt 1 (coder `5525ccf7`, archived after commit): seed
    `stage_file` from persisted state (`_prior_stage_file`), truthful
    three-way post-window name line, end-to-end resume test; N2 folded
    in (unused alias removed, stale comment fixed). Re-review (same
    session): **F1 RESOLVED, N2 RESOLVED, no new findings, overall
    PASS — nothing open.** N3 (dry-run after a real run shows the
    guarded window A) remains a recorded observation only — correct
    state reflection, dry-run sets nothing.
- Manager final check: **passed** (2027-01-02) — diff limited to the
  expected files; 415 tests OK; no artifacts; F1 fix spot-checked
  (stage.py:445 seed, :552 accessor, :1029 defensive branch; alias
  gone from disks.py).
- Live-check items for the lead (task 16):
  1. Download lock: after the first successful download, window A is
     guarded (no download paths/variant/mirror; guidance note +
     Continue). A FAILED download does not lock (retry stays open).
  2. Re-run Prepare the disks (successful completion) -> fresh cycle:
     download offered again, new variant choice allowed.
  3. **The F1 resume scenario (reviewer's key one): download -> quit
     before extracting -> restart -> Continue -> the post window must
     show the REAL filename and extraction must proceed.**
  4. make.conf flow and log cleanliness unchanged (regression glance).
- Live-check outcome (lead, 2027-01-02): items 1–2 confirmed; two
  findings raised (see Current state) — superseded in practice by the
  task-17 navigation model, which the lead confirmed the same day.

### Round 5 — task 17: two-back navigation model for "The stage
### file" + staged Continue + Ctrl+C resume

- Status: **pushed to `dev`, awaiting the lead's live check** — lead
  go-ahead given ("I think it seems fine so start the task",
  2027-01-02). Fresh max-3 loop used: **1 main attempt, 0 fix
  rounds** (review PASS first time). Origin: the lead's two
  live-check findings on task 16 ("completed" marker, unreachable
  make.conf) plus his proposed two-back solution; the lead confirmed
  the manager's two open points (setup screens lose Back entirely;
  a Continue item prevents dead ends) and refined them (below).
- Lead-confirmed model (stage step ONLY; network/disks unchanged):
  1. **Two-back model.** Start screen unchanged (Run / Shell escape /
     Back → previous step with confirmation / Exit installer). Setup
     screens (guarded window A, post-download window, window B) have
     **no Back option** — forward-only within the step plus shell
     escape; `b`/Esc ignored (re-show, like the quit key). The finish
     screen's Back is renamed **"re-run: The stage file"** (same
     behaviour: → this step's start screen). `show_result` is
     wizard-level and shared, so the rename must be **scoped to the
     stage step for now**; mechanism is the coder's judgment, the
     reviewer verifies the scope. Promote to all steps later, once
     proven (lead: future steps get the two-back model as standard,
     extra backs per-step only if necessary).
  2. **StepBack is no longer raised** from this step's screens (the
     wizard keeps its catch for the other steps).
  3. **Staged Continue** on the guarded window A — the lead's
     refinement of the manager's proposal (a): Continue leads to the
     next INCOMPLETE part of the step, not always the finish screen:
     - nothing done yet → normal window A items (download/manual/
       shell); no Continue needed;
     - downloaded, not extracted → Continue → post-download window;
     - extracted, make.conf not written → Continue → window B;
     - ALL complete → Continue → finish screen stating the step is
       already complete (then normal finish-screen behaviour:
       Continue → next step).
     Lead: this staged-resume pattern may become standard for future
     steps; recorded as a pattern, per-step fit decided in those
     rounds.
  4. **Ctrl+C resume guarantee (lead requirement):** Ctrl+C cancels
     the installer; on restart, "Run" from the start window must
     resume at the correct sub-step. Known risk: `_record_state` is
     in-memory only — mid-step flag updates (downloaded/extracted/
     make_conf_written) would be lost if the process dies before the
     next wizard `_save()`. The step must **persist its flags
     immediately on every change** (mechanism the coder's judgment,
     e.g. a save callback through ctx). Existing Ctrl+C behaviour to
     keep: menus → quit-confirm; running command → interrupted
     (rc 130), clean terminal state.
  5. **Honest status line (manager consequence, flagged to the lead):**
     the start screen's completed-status text ("running again redoes
     this step") becomes false for the stage step under the new
     model — re-entering a completed stage step only offers Continue.
     The status line must become truthful per step (e.g. a Step
     attribute); network/disks keep the redo wording.
- Test obligations: adapt existing tests that assert a Back option on
  a stage setup screen (SPEC change, not a weakening); new: staged
  Continue for each flag state incl. all-complete → finish screen;
  rename label scoped to the stage step; persist-immediately-on-
  change (simulate a kill mid-step, restart, resume at the right
  sub-step); truthful status line; suite green, record count. §8
  real-backend render tests for any new long-free-text rendering.
- Acceptance: suite green (record count); diff limited to stage.py,
  wizard.py, ui.py (only if the rename plumbing needs it) and tests;
  no artifacts; manager final check, commit to `dev`, push to origin.
- Live-check items for the lead (after push):
  1. Enter the stage step fresh → window A; no Back on any setup
     screen; finish screen shows "re-run: The stage file".
  2. Ctrl+C mid-step at several points (menu, during download,
     during extract) → clean exit; restart → "Run" resumes at the
     correct sub-step (no re-download offered after a successful one).
  3. Complete the step, re-enter it → Continue → finish screen
     "already complete" → Continue → next step.
  4. Network/disks steps unchanged (regression glance).
- Worker cycle (2027-01-02):
  - Coder (session `7012606e`, archived after commit): implemented
    all scope items. Baseline 415 verified at HEAD before changes;
    after: **428 tests, all passing** (+13 new; 3 tests renamed in
    place to match the new model — spec changes, reviewer verified
    they are not weakenings). Diff limited to stage.py, wizard.py,
    ui.py (rename plumbing only) and the three test files; runner.py
    untouched. Judgment calls (all reviewer-sound): unguarded window
    A also lost Back (required by the no-StepBack rule); links-
    instructions + systemd-warning dialogs kept their Back (modal
    sub-dialogs, not setup windows); guarded post-download window
    kept as defensive code (see M1); wording of the new texts is the
    coder's.
  - Reviewer (session `1ad2681d`, archived after commit): **PASS,
    first attempt** — all five spec requirements verified in the code
    with file:line evidence (Back removal on all four screens; staged
    Continue branches; save-callback wiring at all seven flag-mutation
    sites + atomic save + genuine kill-simulation resume tests;
    per-step status line; no regressions). Findings, none blocking:
    - **M1 (recorded):** the guarded post-download window
      (EXTRACTION_GUARD_NOTE path) is now unreachable via the UI
      (staged Continue routes an extracted cycle to window B) and has
      zero test coverage. Kept as documented defensive code; a future
      round should delete or cover it.
    - N1: StageRunResult not in stage.py `__all__` (harmless).
    - N2: shared footer hints still say "b: back" on screens where b
      is ignored (pre-existing global strings; per-screen footers out
      of scope — docs/polish task later).
    - N3: one chronyd test assertion re-based (justified by the
      re-base; load-bearing part still pinned).
- Manager final check: **passed** (2027-01-02) — 428 tests OK run
  independently; diff limited to the six allowed files; no artifacts;
  ui.py/wizard.py diffs inspected directly (rename plumbing and
  status-line scoping exactly as specced).

### Round 4 — task 13: adaptive Back-to-partitioning summary +
### plain-backend EOF abort

- Status: **live-confirmed** (lead, 2027-01-01): EOF fix confirmed
  by screenshot; Back-to-partitioning path live-tested; summary text
  stays internal-only per the lead's option (a) decision. Lead
  go-ahead given for both fixes ("1. yes do this." / "I guess we
  could do what you propose"). Fresh max-3 loop.
- Lead decisions (2027-01-01):
  1. **Back-to-partitioning result summary** must adapt to the
     layout, same pattern as the already-fixed intermediate menu:
     encryption on → keep the current LUKS wording; encryption off →
     no mention of LUKS/unlock (phase 2 in that case is only
     mkdir/mount).
  2. **Plain-backend EOF spin**: treating EOF as a hard abort is
     approved ("we could do what you propose"). Exhausted stdin must
     end the program cleanly instead of looping forever on screens
     where quit is ignored.
  3. Left-margin interpretation closed as matches intent (option a).
  4. Unknown-action fallback: ON HOLD per lead (see Open
     suggestions); not in task 13 scope.
- Tasks:
  1. disks.py: the "Back to partitioning" summary built in
     `_execute_plan` becomes conditional on `layout.encrypt`
     (encrypted: unchanged wording; unencrypted: phase 2 described
     as mkdir/mount only, no LUKS/unlock text).
  2. ui.py/wizard.py: plain backend signals EOF as a distinct,
     clean abort (not "quit" that setup/finish screens ignore);
     the wizard ends with a clear message and an appropriate exit
     code. Curses backend behaviour unchanged; plain happy path
     unchanged.
  3. Tests: summary text per layout (encrypted mentions LUKS,
     unencrypted does not); EOF on an exhausted-input plain backend
     terminates on a quit-ignored screen (no spin); existing tests
     adapted, none weakened.
- Safety: display/backend behaviour only; nothing destructive; lead
  live-checks after push.
- Review verdict: **PASS** (2027-01-01, first attempt, reviewer
  0a2c30db). Both fixes verified; reviewer additionally audited the
  whole spin class (every while-True input loop goes through
  show_menu; the only prompt() caller never retries on None) and
  byte-compared the encrypted wording against HEAD (identical).
  One NIT recorded: disks.py module docstring line 15 still says
  "leaves LUKS containers unformatted" as a general statement —
  accurate for the encrypted path, stale as a general claim; docs
  pass later.
- Manager final check: **passed** (2027-01-01) — diff inspected
  directly; 316 tests OK; no __pycache__/state/logs artifacts;
  unknown-action fallback untouched; AGENTS.md/README.md untouched
  by the worker.
- Implementation notes: disks.py `phase2_desc` conditional on
  `layout.encrypt` (encrypted wording byte-identical to before;
  unencrypted = "(mkdir/mount) did not run and executed was not
  recorded."). ui.py adds `UIAborted` (exported); `PlainTextUI.
  show_menu` raises it on EOFError; `prompt()` deliberately unchanged
  (None is the established cancel signal for `_prompt_size_gib`).
  wizard.py `run()` wraps `_run()` and catches UIAborted: save state,
  print "Input ended (EOF): leaving the installer.", exit 1. Curses
  backend untouched. Tests 311 → 316 (+5: 2 summary-per-layout,
  2 UIAborted-raise, 1 wizard EOF-abort; bounded-EOF guards fail
  fast on regression instead of hanging).
- Live-check items for the lead: (a) `python3 install.py --plain <
  /dev/null` exits immediately with the EOF message and rc 1;
  (b) unencrypted layout Back-to-partitioning summary has no LUKS
  wording; encrypted unchanged.

### Round 4 — task 14: btrfs notice condition (one-side-btrfs only)

- Status: **live-confirmed** (lead, 2027-01-01): all four check
  items work (default xfs → no notice; each one-side-btrfs layout →
  notice; Back pre-selected; both-btrfs → subvolumes, no notice).
  Lead go-ahead given: "you can proceed with the notice fix".
  Fresh max-3 loop. Used 1 main + 1 fix attempt.
- Lead decision (2027-01-01): the subvolume-omission notice shows
  exactly when ONE of root/home is btrfs; "home off" counts as
  non-btrfs (equal to home=xfs). Notice cases: (btrfs, xfs),
  (xfs, btrfs), (btrfs, off). No-notice cases: (xfs, xfs/off),
  (btrfs, btrfs) — the latter creates subvolumes `@`/`@home`.
  Rationale: the notice explains the subvolume requirement (both
  sides btrfs); it is noise when no btrfs is chosen at all.
- Planned tasks:
  1. disks.py: replace the notice trigger `not both_btrfs(layout)`
     with the one-side-btrfs condition (a small helper, e.g.
     `one_side_btrfs(layout)`; update the `both_btrfs` docstring).
  2. Tests: all six layout combinations asserted (notice present /
     absent); flip existing tests that expected the notice for
     zero-btrfs layouts to the new decision (spec change, not a
     weakening); suite stays green.
  3. Notice text unchanged unless the lead asks (it stays truthful
     for all three notice cases).
- Safety: condition + tests only; nothing destructive; lead live-checks
  after push.
- Review verdict: **PASS** (2027-01-01, reviewer 492552bf, first
  attempt) with one MINOR: the deleted default-layout notice test was
  the only place asserting the notice menu shape (`["Continue",
  "Back"]`) and Back-pre-selection (`entry[3] == 1`).
- Fix attempt 1 (2027-01-01, coder 3f329b26): restored both
  assertions in `test_notice_shown_for_every_one_side_btrfs_layout`
  (all three one-side-btrfs layouts via subTest; test-only change).
  Reviewer re-review (same session): **MINOR RESOLVED, task 14
  overall PASS, nothing open.**
- Manager final check: **passed** (2027-01-01) — diff inspected
  directly (`one_side_btrfs` XOR helper, trigger swap, docstrings,
  `__all__`; `both_btrfs` body and build_plan subvolume paths
  untouched); 317 tests OK; no artifacts; AGENTS.md/README.md
  untouched by workers.
- Implementation notes: `one_side_btrfs(layout)` in disks.py
  (exported); Finalize trigger `if one_side_btrfs(layout):`; tests
  316 → 317 (+1 helper truth table; two tests renamed/repurposed in
  place, ~20 flow tests re-based, no coverage deleted after fix 1).
- Live-check items for the lead: default xfs layout (home off) →
  Finalize goes straight to confirmation, NO notice; notice appears
  for each one-side-btrfs layout (btrfs+xfs, xfs+btrfs, btrfs+off);
  Back is pre-selected on the notice; both-btrfs still creates
  subvolumes (no notice).

## Lessons learned

- (2027-01-01) Mocked UI fakes cannot catch rendering-geometry bugs:
  the task 11 omission notice rendered EMPTY in curses because the
  pre-existing `CursesUI._draw` flat-info path drops lines wider than
  the terminal (negative x, silently skipped by `_addstr`'s guard),
  while every test for that screen mocked the backend at argument
  level (FakeDisksUI records, never renders). Lesson: any screen that
  shows long free text needs at least one real-backend (FakeStdscr)
  render test; task 12 added exactly that for the notice.
- (2027-01-01) During task 11 the reviewer worker ran `git stash pop -q`
  / `git stash list`, tripping LM Studio's auto-review warning. The lead
  reviewed it and decided (option 2): stash-type git operations count as
  harmless inspection — **AGENTS.md §3 unchanged**; workers remain barred
  from commit/push/checkout/branch operations. No harm occurred (no stash
  entry existed; tree verified intact).

- (2026-12-31) The `gentoo-update` project's `SPEC-example.md` (read and
  deleted) showed a useful pattern — dated lead decisions kept verbatim,
  superseded decisions struck through, implementation notes after decisions,
  hermeticity lessons recorded — but its single file grew unwieldy and its
  release blocks were out of order. This SPEC keeps the pattern, adds a
  "Current state" header, explicit status/safety/acceptance per round, and
  chronological ordering.
