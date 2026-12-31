#!/usr/bin/env python3
"""Thin entry point for the Gentoo installer.

Run from a copied directory with no install step::

    python3 install.py [--dry-run] [--state PATH] [--log-dir PATH] [--plain]

``--dry-run`` never executes a command. ``--plain`` forces the plain-text
UI (the same UI used automatically when ``curses`` is unavailable).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Allow running from a copied directory regardless of cwd.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gentoo_install import state as state_module  # noqa: E402
from gentoo_install.steps import build_default_steps  # noqa: E402
from gentoo_install.ui import build_ui  # noqa: E402
from gentoo_install.wizard import Wizard  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="install.py",
        description="Interactive Gentoo (AMD64) installer. Round 2: navigation only; steps are placeholders.",
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="print commands instead of executing them")
    parser.add_argument("--state", metavar="PATH",
                        help="state file (default: /root/gentoo-install-state.json "
                             "when writable, else alongside the script)")
    parser.add_argument("--log-dir", metavar="PATH",
                        help="log directory (default: /root/gentoo-install-logs "
                             "when writable, else ./logs)")
    parser.add_argument("--plain", action="store_true",
                        help="force the plain-text UI instead of curses")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    state_path = state_module.default_state_path(args.state)
    log_dir = state_module.default_log_dir(args.log_dir)
    ui = build_ui(force_plain=args.plain)
    try:
        wizard = Wizard(
            build_default_steps(), ui,
            state_path=state_path, log_dir=log_dir, dry_run=args.dry_run,
        )
        return wizard.run()
    except KeyboardInterrupt:
        return 130
    finally:
        ui.close()


if __name__ == "__main__":
    raise SystemExit(main())
