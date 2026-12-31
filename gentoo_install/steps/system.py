"""Handbook chapter: Configuring the system. Round 2 placeholder -- no commands."""

from __future__ import annotations

from .placeholder import PlaceholderStep


class SystemStep(PlaceholderStep):
    id = "system"
    title = "Configuring the system"
    description = (
        "Handbook chapter 'Configuring the system'. Round 2 placeholder: "
        "it executes no real commands; it only writes a marker to the log "
        "file so navigation can be exercised without root."
    )


__all__ = ["SystemStep"]
