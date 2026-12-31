"""Wizard: ordered step registry, forward/back navigation, state save/resume.

The wizard drives any :class:`~gentoo_install.ui.BaseUI` backend. Steps are
objects implementing :meth:`Step.run`; the wizard owns navigation and state
persistence, steps own their work. State is saved on every navigation change
and on quit, so killing/restarting the TUI mid-flow resumes at the last step.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path

from . import runner, state as state_module
from .runner import RunResult
from .ui import PLAIN_TITLE, TITLE_ART, MenuResult


@dataclass
class StepContext:
    """What a step needs to run: dry-run flag, log dir, and TUI suspension."""

    dry_run: bool
    log_dir: Path
    suspended: object  # Callable[[], AbstractContextManager[None]]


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
        if self.state.current_index >= len(self.steps):
            self.state.current_index = max(0, len(self.steps) - 1)

    # -- navigation (pure-ish: mutates + persists state) --------------------

    @property
    def current_index(self) -> int:
        return self.state.current_index

    def go_to(self, index: int) -> bool:
        """Move to ``index`` if in range; save state. Returns success."""
        if 0 <= index < len(self.steps) and index != self.state.current_index:
            self.state.current_index = index
            self._save()
            return True
        if 0 <= index < len(self.steps):
            return True  # already there
        return False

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

    def _save(self) -> None:
        # Persistence is best-effort: a read-only state location must not
        # crash the installer mid-flow.
        try:
            state_module.save_state(self.state, self.state_path)
        except OSError:
            pass

    # -- helpers -------------------------------------------------------------

    def _context(self) -> StepContext:
        return StepContext(
            dry_run=self.dry_run,
            log_dir=self.log_dir,
            suspended=self.ui.suspended,
        )

    def _shell_escape(self) -> None:
        runner.run_shell(suspend=self.ui.suspended, dry_run=self.dry_run)

    def _step_indicator(self) -> str:
        return f"Step {self.state.current_index + 1} of {len(self.steps)}"

    # -- screens -------------------------------------------------------------

    def _welcome(self) -> str:
        """Return 'start' or 'quit'."""
        resumed = self.state.current_index > 0 or bool(self.state.completed)
        first = "Continue installation" if resumed else "Start installation"
        info = []
        if resumed:
            info.append(self._step_indicator() + " — resuming where you left off")
        else:
            info.append("Welcome. This wizard walks through the installation step by step.")
        while True:
            outcome = self.ui.show_menu(
                TITLE_ART, PLAIN_TITLE,
                [first, "Shell escape", "Quit"],
                info_lines=info,
            )
            if outcome.kind == "select":
                if outcome.index == 0:
                    return "start"
                if outcome.index == 1:
                    self._shell_escape()
                    continue
                return "quit"  # "Quit" (index 2), or an out-of-range index
            if outcome.kind == "shell":
                self._shell_escape()
                continue
            return "quit"  # quit, back, or anything else leaves the welcome screen

    def _finish(self) -> int:
        while True:
            outcome = self.ui.show_menu(
                TITLE_ART, PLAIN_TITLE,
                ["Exit", "Shell escape"],
                info_lines=["All steps complete."],
            )
            if outcome.kind == "select":
                if outcome.index == 1:
                    self._shell_escape()
                    continue
                return 0  # "Exit" (index 0), or an out-of-range index
            if outcome.kind == "shell":
                self._shell_escape()
                continue
            return 0

    def _step_screen(self, step: Step) -> str:
        """Show one step's menu. Return 'run', 'quit', or 'back' (already moved)."""
        while True:
            outcome = self.ui.show_menu(
                TITLE_ART, PLAIN_TITLE,
                [f"Run: {step.title}", "Shell escape", "Back", "Quit"],
                info_lines=[self._step_indicator(), step.description] if step.description
                            else [self._step_indicator()],
            )
            if outcome.kind == "select":
                if outcome.index == 0:
                    return "run"
                if outcome.index == 1:
                    self._shell_escape()
                    continue
                if outcome.index == 2:
                    self.retreat()
                    return "back"
                return "quit"  # "Quit" (index 3), or an out-of-range index
            if outcome.kind == "shell":
                self._shell_escape()
                continue
            if outcome.kind == "back":
                self.retreat()
                return "back"
            if outcome.kind == "quit":
                return "quit"
            return "run"  # any other outcome runs the step

    def _run_step(self, step: Step) -> str:
        """Run a step and show the result screen. Return next action."""
        self._save()  # record intent to resume at this step
        result = step.run(self._context())
        if result.returncode == 0:
            state_module.mark_completed(self.state, step.id)
            self._save()
        action = self.ui.show_result(result)
        if action == "retry":
            return "retry"
        if action == "back":
            self.retreat()
            return "back"
        if action == "shell":
            self._shell_escape()
            return "retry"  # re-show this step's menu after the shell
        if action == "quit":
            return "quit"
        return "next"  # "continue"

    def run(self) -> int:
        if self._welcome() == "quit":
            self._save()
            return 0
        while 0 <= self.state.current_index < len(self.steps):
            step = self.steps[self.state.current_index]
            action = self._step_screen(step)
            if action == "quit":
                self._save()
                return 0
            if action == "back":
                continue  # _step_screen already retreated (or stayed at first)
            # action == "run"
            outcome = self._run_step(step)
            if outcome == "quit":
                self._save()
                return 0
            if outcome == "retry":
                continue  # re-show the same step's menu
            if outcome == "back":
                continue  # _run_step already retreated
            if not self.advance():  # "next", but already at last step
                break
        return self._finish()


__all__ = ["Step", "StepContext", "Wizard"]
