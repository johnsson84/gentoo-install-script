"""Wizard steps, one module per handbook step.

Round 3: the network step is real (check-only); the other eight are
still placeholders.

The order is the handbook order, from "Configure the network" to
"Finalizing". "About the installation" and "Choosing the media" are not
steps: they are done by booting the live image.
"""

from .base_system import BaseSystemStep
from .bootloader import BootloaderStep
from .disks import DisksStep
from .finalizing import FinalizingStep
from .kernel import KernelStep
from .network import NetworkStep
from .placeholder import PlaceholderStep
from .stage import StageFileStep
from .system import SystemStep
from .tools import ToolsStep

# Step ids in handbook order; the overview menu is built from these.
STEP_IDS: tuple[str, ...] = (
    "network",
    "disks",
    "stage_file",
    "base_system",
    "kernel",
    "system",
    "tools",
    "bootloader",
    "finalizing",
)


def build_default_steps() -> list:
    """The nine handbook steps, in order."""
    return [
        NetworkStep(),
        DisksStep(),
        StageFileStep(),
        BaseSystemStep(),
        KernelStep(),
        SystemStep(),
        ToolsStep(),
        BootloaderStep(),
        FinalizingStep(),
    ]


__all__ = [
    "STEP_IDS",
    "BaseSystemStep",
    "BootloaderStep",
    "DisksStep",
    "FinalizingStep",
    "KernelStep",
    "NetworkStep",
    "PlaceholderStep",
    "StageFileStep",
    "SystemStep",
    "ToolsStep",
    "build_default_steps",
]
