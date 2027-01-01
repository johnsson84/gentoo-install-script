"""Shared base for Round 2 placeholder steps.

Placeholders exist so the navigation framework can be exercised end to
end. They execute no real commands at all -- they only write a marker to
the log file (via :func:`gentoo_install.runner.log_message`), exactly like
the Round 1 demo step did. Real handbook work arrives in later rounds.
"""

from __future__ import annotations

from .. import runner
from ..runner import RunResult
from ..wizard import Step, StepContext


class PlaceholderStep(Step):
    """A handbook step whose real work is not implemented yet."""

    def run(self, ctx: StepContext) -> RunResult:
        marker = (
            f"gentoo-install placeholder: {self.title} "
            f"(no commands executed)"
        )
        # Suspend so a dry-run notice prints on the real terminal; in a
        # normal run this only writes the marker to this step's single
        # log file (opened once per step run, never per command).
        with ctx.suspended():
            return runner.log_message(
                marker, log_path=runner.ensure_step_log(ctx, self.id),
                dry_run=ctx.dry_run,
                command=[self.id],
            )


__all__ = ["PlaceholderStep"]
