"""Handbook chapter: Installing base system. Round 2 placeholder -- no commands."""

from __future__ import annotations

from .placeholder import PlaceholderStep


class BaseSystemStep(PlaceholderStep):
    id = "base_system"
    title = "Installing base system"
    description = (
        "Handbook chapter 'Installing base system'. Round 2 placeholder: "
        "it executes no real commands; it only writes a marker to the log "
        "file so navigation can be exercised without root."
    )


__all__ = ["BaseSystemStep"]
