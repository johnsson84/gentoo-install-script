"""Handbook chapter: The stage file. Round 2 placeholder -- no commands."""

from __future__ import annotations

from .placeholder import PlaceholderStep


class StageFileStep(PlaceholderStep):
    id = "stage_file"
    title = "The stage file"
    description = (
        "Handbook chapter 'The stage file'. Round 2 placeholder: "
        "it executes no real commands; it only writes a marker to the log "
        "file so navigation can be exercised without root."
    )


__all__ = ["StageFileStep"]
