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

- **Branch:** `dev` (created 2026-12-31 from `master`). No code yet.
- **Current round:** none started — awaiting the lead's first step.
- **Next step:** lead describes the first handbook step; manager drafts
  Round 1 in `SPEC.md` for approval before any worker is created.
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
