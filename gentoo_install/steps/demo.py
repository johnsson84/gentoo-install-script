"""Round 1 demo step: proves the whole flow end to end, runs no commands."""

from __future__ import annotations

from .. import runner
from ..runner import RunResult
from ..wizard import Step, StepContext

DEMO_MARKER = "gentoo-install demo step: flow works end to end (no commands executed)"


class DemoStep(Step):
    id = "demo"
    title = "Demo step"
    description = (
        "Round 1 placeholder. It executes no real commands; it only writes "
        "a marker to the log file so the welcome -> step -> result -> exit "
        "flow can be exercised without root."
    )

    def run(self, ctx: StepContext) -> RunResult:
        # Suspend so a dry-run notice prints on the real terminal; in a
        # normal run this only writes the marker log.
        with ctx.suspended():
            return runner.log_message(DEMO_MARKER, log_dir=ctx.log_dir, dry_run=ctx.dry_run)


def build_default_steps() -> list[Step]:
    return [DemoStep()]


__all__ = ["DEMO_MARKER", "DemoStep", "build_default_steps"]
