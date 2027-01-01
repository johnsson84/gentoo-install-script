"""Wizard: ordered step registry, forward/back navigation, state save/resume.

The wizard drives any :class:`~gentoo_install.ui.BaseUI` backend. Steps are
objects implementing :meth:`Step.run`; the wizard owns navigation and state
persistence, steps own their work. State is saved on every navigation change
and on quit, so killing/restarting the TUI mid-flow resumes at the last step.

Navigation (Round 2): the first screen is the step overview -- the nine
handbook steps in order, each marked ``[completed]`` / ``[current]`` /
``[locked]``, then a display-only ``-------`` separator, then Shell escape
and Exit (plus Reset completely, first visit only, when saved state shows
an install was started before). A step is selectable when it is already
completed or at/before the current step; future steps stay locked until
their predecessors are done, and going forward past the current step is
only possible by completing it (or by jumping to a step that was already
done). Going back from a step, exiting, and resetting all require a
Yes/No confirmation. Redoing an earlier step keeps later steps marked
completed.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path

from . import runner, state as state_module
from .runner import RunResult
from .ui import PLAIN_TITLE, TITLE_ART, MenuResult

SEPARATOR = "-------"


@dataclass
class StepContext:
    """What a step needs to run: dry-run flag, log dir, and TUI suspension.

    ``ui`` and ``state`` are optional so simple steps can be exercised
    without a UI; interactive steps (Round 4a disks) use ``ui`` for their
    own menus/prompts and record choices in ``state.data`` before the
    wizard persists it. Both default to ``None`` for backwards
    compatibility with existing three-argument constructions.

    ``step_log`` is this step run's single log file (``<step>-<timestamp>
    .log`` under ``log_dir``), opened once by the wizard in
    :meth:`Wizard._run_step` and shared by every runner call of the step
    (there are no per-command log files). ``None`` when a step is invoked
    directly without a wizard; :func:`runner.ensure_step_log` then opens
    and caches one on the context.
    """

    dry_run: bool
    log_dir: Path
    suspended: object  # Callable[[], AbstractContextManager[None]]
    ui: object = None
    state: object = None
    step_log: Path | None = None


class Step:
    """Base class for one wizard step."""

    id: str = "step"
    title: str = "Step"
    description: str = ""

    def run(self, ctx: StepContext) -> RunResult:
        raise NotImplementedError


class Wizard:
    def __init__(
        self,
        steps: list[Step],
        ui,
        *,
        state_path: str | Path,
        log_dir: str | Path,
        dry_run: bool = False,
    ) -> None:
        self.steps = list(steps)
        self.ui = ui
        self.state_path = Path(state_path)
        self.log_dir = Path(log_dir)
        self.dry_run = dry_run
        self.state = state_module.load_state(self.state_path)
        # Clamp a restored index into range (e.g. steps changed between runs).
        if self.state.current_index >= len(self.steps) and self.steps:
            self.state.current_index = len(self.steps) - 1

    # -- navigation (pure-ish: mutates + persists state) --------------------

    @property
    def current_index(self) -> int:
        return self.state.current_index

    def is_completed(self, index: int) -> bool:
        return 0 <= index < len(self.steps) and self.steps[index].id in self.state.completed

    def _next_index(self) -> int | None:
        """First step not yet completed, or None when all steps are done."""
        for i in range(len(self.steps)):
            if not self.is_completed(i):
                return i
        return None

    def is_selectable(self, index: int) -> bool:
        """User-jump lock rule: completed, or all predecessors completed.

        A future step stays locked until its predecessors are done, so
        going forward is only possible to a step already done, or by
        completing the preceding steps. This does not depend on
        ``current_index``: quitting from a result screen before the
        pointer advances must not lock the next step.
        """
        if not 0 <= index < len(self.steps):
            return False
        return self.is_completed(index) or all(
            self.is_completed(j) for j in range(index))

    def go_to(self, index: int) -> bool:
        """Low-level in-range move; save state. Returns success.

        Internal use (``advance``/``retreat``). User jumps from the
        overview must go through :meth:`jump_to`, which enforces the
        lock rule.
        """
        if 0 <= index < len(self.steps) and index != self.state.current_index:
            self.state.current_index = index
            self._save()
            return True
        return 0 <= index < len(self.steps)

    def jump_to(self, index: int) -> bool:
        """User-facing jump, subject to the lock rule; False when locked."""
        if not self.is_selectable(index):
            return False
        return self.go_to(index)

    def advance(self) -> bool:
        """Move one step forward; False when already at the last step."""
        if self.state.current_index >= len(self.steps) - 1:
            return False
        return self.go_to(self.state.current_index + 1)

    def retreat(self) -> bool:
        """Move one step back; False when already at the first step."""
        if self.state.current_index <= 0:
            return False
        return self.go_to(self.state.current_index - 1)

    def has_started_before(self) -> bool:
        """True when saved state shows an install was started before.

        Based on progress (completed steps / moved pointer / recorded
        data), not mere file existence -- quitting at the overview saves
        a fresh empty state file.
        """
        return state_module.has_progress(self.state)

    def _reset_state(self) -> None:
        """Clear saved progress only; never touches the target system/logs."""
        self.state = state_module.fresh_state()
        try:
            state_module.clear_state_file(self.state_path)
        except OSError:
            pass

    def _save(self) -> None:
        # Persistence is best-effort: a read-only state location must not
        # crash the installer mid-flow.
        try:
            state_module.save_state(self.state, self.state_path)
        except OSError:
            pass

    # -- helpers -------------------------------------------------------------

    def _context(self, step_log: Path | None = None) -> StepContext:
        return StepContext(
            dry_run=self.dry_run,
            log_dir=self.log_dir,
            suspended=self.ui.suspended,
            ui=self.ui,
            state=self.state,
            step_log=step_log,
        )

    def _shell_escape(self) -> None:
        runner.run_shell(suspend=self.ui.suspended, dry_run=self.dry_run)

    def _step_indicator(self) -> str:
        return f"Step {self.state.current_index + 1} of {len(self.steps)}"

    def _marker(self, index: int) -> str:
        if self.is_completed(index):
            return "[completed]"
        if index == self._next_index():
            return "[current]"
        return "[locked]"

    def _confirm(self, prompt: str, *, detail: str = "") -> bool:
        """Ask Yes/No (default No). Only an explicit Yes returns True.

        ``q``/``b``/other kinds decline (safe default); ``s`` drops to a
        shell and then re-asks.
        """
        info = [prompt] + ([detail] if detail else [])
        while True:
            outcome = self.ui.show_menu(
                (), "Confirmation", ["Yes", "No"],
                info_lines=info, selected=1,
            )
            if outcome.kind == "select":
                return outcome.index == 0
            if outcome.kind == "shell":
                self._shell_escape()
                continue
            return False

    def _confirm_exit(self) -> bool:
        return self._confirm(
            "Exit the installer?", detail="Your progress has been saved.")

    def _confirm_back(self, step: Step) -> bool:
        return self._confirm(
            "Go back to the previous step?",
            detail=f"Current step: {step.title}. "
                   "Completed steps stay marked completed.",
        )

    def _confirm_reset(self) -> bool:
        return self._confirm(
            "Reset completely?",
            detail="This clears saved progress only. "
                   "It does not touch the target system.",
        )

    # -- overview (first screen) --------------------------------------------

    def _overview_items(self, *, show_reset: bool) -> tuple[list[str], tuple[int, ...]]:
        items = [f"{self._marker(i)} {step.title}" for i, step in enumerate(self.steps)]
        non_selectable = tuple(
            i for i in range(len(self.steps)) if not self.is_selectable(i)
        )
        items.append(SEPARATOR)
        non_selectable += (len(self.steps),)  # separator: display-only
        items.append("Shell escape")
        items.append("Exit")
        if show_reset:
            items.append("Reset completely")
        return items, non_selectable

    def _overview(self, *, show_reset: bool) -> int | None:
        """Step-overview screen. Return the chosen step index, or None to exit."""
        while True:
            items, non_selectable = self._overview_items(show_reset=show_reset)
            done = len(self.state.completed)
            nxt = self._next_index()
            info = [f"{done} of {len(self.steps)} steps completed.",
                    (f"Next step: {self.steps[nxt].title}" if nxt is not None
                     else "All steps complete."),
                    "Locked steps unlock as you complete earlier steps. "
                    "Redoing a step keeps later steps marked completed."]
            outcome = self.ui.show_menu(
                TITLE_ART, PLAIN_TITLE, items, info_lines=info,
                selected=nxt if nxt is not None else self.state.current_index,
                non_selectable=non_selectable,
            )
            if outcome.kind == "select":
                index = outcome.index
                if index is None or index in non_selectable:
                    continue  # separator / locked: never selectable
                if index < len(self.steps):
                    if self.jump_to(index):
                        return self.state.current_index
                    continue  # locked (defence in depth; UI should skip it)
                extra = index - len(self.steps) - 1  # 0 shell, 1 exit, 2 reset
                if extra == 0:
                    self._shell_escape()
                    continue
                if extra == 1:
                    if self._confirm_exit():
                        return None
                    continue
                if extra == 2 and show_reset:
                    if self._confirm_reset():
                        self._reset_state()
                        show_reset = False
                    continue
                continue
            if outcome.kind == "shell":
                self._shell_escape()
                continue
            # quit / back / anything else at the first screen is an exit attempt.
            if self._confirm_exit():
                return None

    # -- other screens -------------------------------------------------------

    def _finish(self) -> str:
        """Finish screen. Return 'exit' or 'overview' (back to steps)."""
        while True:
            outcome = self.ui.show_menu(
                TITLE_ART, PLAIN_TITLE,
                ["Back to steps", "Shell escape", "Exit"],
                info_lines=[f"All {len(self.steps)} steps complete."],
            )
            if outcome.kind == "select":
                if outcome.index == 0:
                    return "overview"
                if outcome.index == 1:
                    self._shell_escape()
                    continue
                if outcome.index == 2 and self._confirm_exit():
                    return "exit"
                continue
            if outcome.kind == "shell":
                self._shell_escape()
                continue
            if outcome.kind == "back":
                return "overview"  # review navigation, not destructive
            if outcome.kind == "quit" and self._confirm_exit():
                return "exit"
            # Declined exit confirmation (or unknown kind): stay here.

    def _step_screen(self, step: Step) -> str:
        """Show one step's menu.

        Return 'run', 'quit', 'back' (moved to the previous step), or
        'overview' (confirmed back from the first step).
        """
        while True:
            completed = self.is_completed(self.state.current_index)
            status = ("Status: [completed] — running again redoes this step; "
                      "later completed steps stay marked completed."
                      if completed else "Status: [current]")
            outcome = self.ui.show_menu(
                TITLE_ART, PLAIN_TITLE,
                [f"Run: {step.title}", "Shell escape", "Back", "Exit"],
                info_lines=[self._step_indicator(), step.description, status]
                            if step.description
                            else [self._step_indicator(), status],
            )
            if outcome.kind == "select":
                if outcome.index == 0:
                    return "run"
                if outcome.index == 1:
                    self._shell_escape()
                    continue
                if outcome.index in (2, 3):
                    if outcome.index == 2:
                        if not self._confirm_back(step):
                            continue
                        if self.retreat():
                            return "back"
                        return "overview"  # first step: previous screen
                    if self._confirm_exit():
                        return "quit"
                    continue
                continue
            if outcome.kind == "shell":
                self._shell_escape()
                continue
            if outcome.kind == "back":
                if not self._confirm_back(step):
                    continue
                if self.retreat():
                    return "back"
                return "overview"
            if outcome.kind == "quit":
                if self._confirm_exit():
                    return "quit"
                continue
            # Unknown outcome: stay on this step's menu.

    def _run_step(self, step: Step) -> str:
        """Run a step and show the result screen. Return next action.

        Actions: 'next' (advance), 'retry' (same step), 'back' (previous
        step), 'overview' (confirmed back from the first step), 'quit'.
        """
        self._save()  # record intent to resume at this step
        # One log per step run: opened here, shared by every command,
        # verification and message of this run (no per-command files).
        step_log = runner.StepLog(self.log_dir, step.id).open()
        result = step.run(self._context(step_log))
        if result.returncode == 0:
            state_module.mark_completed(self.state, step.id)
            self._save()
        while True:
            action = self.ui.show_result(result)
            if action == "retry":
                return "retry"
            if action == "back":
                if not self._confirm_back(step):
                    continue  # re-show the result screen
                if self.retreat():
                    return "back"
                return "overview"
            if action == "shell":
                self._shell_escape()
                return "retry"  # re-show this step's menu after the shell
            if action == "quit":
                if self._confirm_exit():
                    return "quit"
                continue
            return "next"  # "continue"

    def run(self) -> int:
        first_overview = True
        while True:
            chosen = self._overview(show_reset=first_overview
                                    and self.has_started_before())
            first_overview = False
            if chosen is None:
                self._save()
                return 0
            finished = not self.steps
            while 0 <= self.state.current_index < len(self.steps):
                step = self.steps[self.state.current_index]
                action = self._step_screen(step)
                if action == "quit":
                    self._save()
                    return 0
                if action == "overview":
                    finished = False
                    break
                if action == "back":
                    continue
                # action == "run"
                outcome = self._run_step(step)
                if outcome == "quit":
                    self._save()
                    return 0
                if outcome == "overview":
                    finished = False
                    break
                if outcome in ("retry", "back"):
                    continue
                finished = not self.advance()  # "next": all done at last step
                if finished:
                    break
            if not finished:
                continue  # back to the overview
            if self._finish() == "exit":
                self._save()
                return 0
            # Finish -> "Back to steps": loop back to the overview.


__all__ = ["SEPARATOR", "Step", "StepContext", "Wizard"]
