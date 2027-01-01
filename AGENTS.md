# AGENTS.md — Rules & Workflow

These rules were set by the lead (Johan). Only the lead may change or add rules.
They apply to the manager and to every worker/reviewer session. When a rule is
unclear, stop and ask the lead — never guess.

## 1. Roles

- **Lead (Johan):** final decision-maker. Approves scope, defaults and choices,
  and is the only person who may authorize a release (push `dev` → `master`).
- **Manager (this session / its successors):** plans the work, writes and
  maintains `AGENTS.md`, `SPEC.md` and `README.md`, delegates to workers,
  monitors them until they report back, runs the final check, and is the
  **only** agent allowed to commit or push. The manager is the project's memory:
  anything a future manager session would need must be written into `SPEC.md`.
- **Coder worker:** one fresh session per round. Implements exactly the round
  described in `SPEC.md`, nothing more. Works in the working tree only.
- **Reviewer worker:** one fresh session per round, independent of the coder.
  Critically reviews the coder's work against the round spec. Read-only.

## 2. Critical commands — no exceptions

"Critical" means anything that runs as root, changes system state, or could
harm the current system: e.g. `sudo`, `emerge`, `parted`/`fdisk`/`mkfs`,
mounting, chrooting, writing a bootloader, editing live system files, or any
other root/destructive operation. The install script will run as root on a
target machine, but during development such commands must be **assumed or
simulated** (fixtures, dry-runs, unit tests) — never run against the lead's
current system.

- No agent runs a critical command without the lead's explicit permission.
  This includes workers. LM Studio warning about a command is not permission.
- If a command needing root is needed even to *check* something, the manager
  tells the lead what it is and why, and waits for a decision.
- Read-only, harmless inspection (`ls`, `cat`, `git status`, `fdisk -l`,
  `lsblk`) is allowed without asking. When in doubt, treat it as critical.

## 3. Git

- `dev` is the development branch — all work happens here.
- `master` is the stable release branch. It is updated **only** when the lead
  explicitly declares a release; then `dev` is merged into `master` and the
  release is tagged with a fitting name (semver-style, e.g. `v1.0`).
- Only the manager commits and pushes. Coders and reviewers never run
  `git commit`, `git push`, `git checkout`, or branch operations — they edit
  files in the working tree and report back. (Manager's view: a single
  committer keeps history reviewable and makes the reviewer's verdict binding;
  a coder-created commit could not be cleanly undone after a failed review.)
- After each finished round, the manager pushes `dev` to `origin` so the
  lead can clone/pull it. Pushing `master` still requires an explicit
  release declaration from the lead.
- Commit messages and names are the manager's choice, fitted to the round.

## 4. Round workflow

Work proceeds step by step through the Gentoo Handbook (AMD64),
"About the installation" → "Finalizing" — never everything in one go. Each
step the lead defines becomes a **Round** in `SPEC.md`.

### Tasks, live checks, and the 3-attempt loop (clarified by the lead,
2026-12-31)

- A **task** is one coder → reviewer → manager-final-check → commit →
  push-to-`dev` cycle. A round may contain several tasks (e.g. 4a, 4b).
- A task is only **done** when the lead has done a live check after the
  push and confirms it works. The max-3 loop (1 main + 2 fix rounds)
  applies per task, and **resets** once the lead confirms a task in a
  live check.
- A lead report after a live check is **discussion, not a go-ahead**.
  The manager must discuss the findings with the lead first — especially
  when a finding needs a design decision — and only start a coder when
  the lead explicitly says to. Starting such a fix starts a **new task
  within the same round**, with a fresh max-3 loop; the round is only
  finished when the lead says so after a live check.

1. Manager writes the round into `SPEC.md` (goal, handbook section, decisions,
   tasks, safety notes, acceptance criteria) and confirms it with the lead.
2. Manager creates a fresh **coder** session with a precise brief: role,
   these rules, the round, and what to report back. The manager monitors it
   (`wait_for_session`) until it reports done.
3. Manager creates a fresh **reviewer** session, independent of the coder,
   with the round spec and the instruction to review critically. Manager
   monitors until the reviewer reports.
4. If the reviewer finds problems, the manager sets up a fix (new coder
   session) and the reviewer re-reviews. **Maximum 3 attempts per round**
   (1 main + 2 fix rounds). A major issue stops the loop: manager and lead
   discuss, then the round is restarted or redefined — never a 4th blind retry.
5. Manager does the final check against the spec, commits to `dev`, records
   the outcome in `SPEC.md`, pushes `dev` to `origin`, archives the worker
   sessions, and reports to the lead what was done. The task is then
   **awaiting the lead's live check** — not done until the lead confirms.
   If the lead reports issues, the manager discusses them first and only
   starts a new task (fresh max-3 loop, same round) on the lead's explicit
   go-ahead.
6. One worker at a time (the manager's model is heavy). Workers use the
   device's default model unless the lead says otherwise.

## 5. Scope discipline

- Never implement a feature or do anything the lead has not agreed to.
  Suggestions are welcome but are recorded in `SPEC.md` under
  "Open suggestions — awaiting lead decision" and are **not** acted on.
- Some handbook steps get a manager-proposed default; others offer the user
  choices. Which is which is decided with the lead, per round.
- If anything is unclear, discuss it **before** going forward. Better safe
  than sorry. Mid-task, a worker stops and reports the unclear point; the
  manager pauses the round and asks the lead.

## 6. Documentation ownership

- Only the manager edits `AGENTS.md`, `SPEC.md` and `README.md`.
- `SPEC.md` is the single source of truth for what was decided and done:
  dated decisions, superseded decisions marked as such, implementation
  notes, review verdicts, release records, deferred features, and a
  "current state / next step" header so a replacement manager session can
  pick up without losing anything.
- `README.md` describes how to use the finished installer, once there is one.

## 7. Rules changes

Rules may change or be added, but only by the lead. The manager records every
change here, dated, and tells the lead what changed.

- (2027-01-01) Added §8 (UI render tests), lead-approved.

## 8. UI render tests (added by lead, 2027-01-01)

- Every screen that renders long free text must have at least one
  real-backend (FakeStdscr) render test in the test suite. Mocked UI
  fakes that only record arguments cannot catch rendering-geometry
  bugs (the empty omission-notice incident, tasks 11/12: a flat info
  line wider than the terminal was silently dropped by the curses
  backend while every test for that screen mocked the backend at
  argument level).
