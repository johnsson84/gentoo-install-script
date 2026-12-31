"""Handbook chapter: Configure the network. Round 2 placeholder -- no commands."""

from __future__ import annotations

from .placeholder import PlaceholderStep


class NetworkStep(PlaceholderStep):
    id = "network"
    title = "Configure the network"
    description = (
        "Handbook chapter 'Configure the network'. Round 2 placeholder: "
        "it executes no real commands; it only writes a marker to the log "
        "file so navigation can be exercised without root."
    )


__all__ = ["NetworkStep"]
