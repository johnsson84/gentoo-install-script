"""Handbook chapter: Preparing the disks (Round 4a plan/editor, 4b execution).

It

* lists whole disks parsed from ``lsblk -J`` (read-only),
* lets the user edit a GPT layout in the UI (curses or plain text),
* builds the handbook-ordered command plan as a pure function, and
* on Finalize, after confirming a layout summary, **executes** the
  plan (Round 4b) via :func:`runner.run_command`, in two phases:
  phase 1 (wipe/partitions, swap, ``luksFormat`` only when
  encrypting, and ``mkfs`` for unencrypted ``/efi``/``/boot`` only),
  then an intermediate Mount now / Back to partitioning menu, then
  phase 2 (``luksOpen`` + ``mkfs`` on ``/dev/mapper/*`` when
  encrypting, then mkdir/mounts). Unlocking happens in phase 2 so
  going back to partitioning leaves LUKS containers unformatted --
  a re-run re-formats them.

Execution stops at the first failing command or failed verification;
``state.data["disks"]`` gains ``partitioned: true`` after phase 1
and ``executed: true`` only after phase 2 succeeds. Retry re-runs
the whole step and Finalize re-executes from the start (re-confirmed)
-- there is no partial-resume. ``--dry-run`` Finalize shows only the
layout summary and phase 1 commands and executes nothing, returning rc
1. Destructive execution is lead-VM-tested only;
tests simulate ``runner`` entirely.
The manual path drops to a shell (banner via :func:`runner.run_shell`)
and, on return, asks whether to mark the step finished; confirming
records ``state.data["disks"]["manual"] = True`` and returns success so
the wizard marks the step completed.
On every successful completion (default phase-2 path AND the manual
path) the step also clears the stage step's ``extracted`` guard in
``state.data["stage"]`` -- an intentional cross-step write (task 15):
a fresh /mnt/gentoo means the stage file may be extracted again.

Read-only data sources are injectable (``disk_fetcher`` /
``meminfo_reader`` / ``swaps_reader`` on :class:`DisksStep`) so tests run on fixtures only:
no real ``lsblk``, ``/proc/meminfo`` or ``/proc/swaps`` access in tests.
Pre-flight reads ``/proc/swaps`` directly (the ``swaps`` binary does
not exist on Gentoo) and feeds it to :func:`parse_swaps`.

Round 4 task 11 (btrfs subvolumes): when BOTH / and /home are btrfs,
phase 2 gives each btrfs device a subvolume dance -- mount it plainly,
``btrfs subvolume create`` its subvolume (``@`` for /, ``@home`` for
/home) inside, unmount, then remount with ``-o subvol=...``. When they
are not both btrfs (the lead's literal condition for the notice), a
notice window (:data:`SUBVOLUME_OMISSION_NOTICE`) is shown at Finalize,
right before the plan-and-commands confirmation, telling the user that
subvolume/snapshot support is being left out; it offers Continue (to the
confirmation) and Back (to the layout editor).

Layout model: sizes are stored in MiB. ``/efi`` (FAT32, 2 GiB) and
``/boot`` (ext4, 2 GiB) are always present; swap defaults from RAM
(<= 8 GiB RAM -> swap = RAM, > 8 GiB -> half of RAM, rounded to the
nearest GiB) and can be resized or disabled (0 GiB); ``/home`` is off
by default and needs a size when enabled; ``/`` gets the remainder.
Partitioning in the plan uses scriptable ``parted -s`` entries
(``mklabel gpt``, ``mkpart`` with the filesystem type, ``set 1 esp
on``) plus ``wipefs -a`` -- pure argv, no stdin script. If ``parted``
turns out to be absent from the live image, Round 4b can swap just the
partitioning entries for an fdisk stdin script without changing the
rest of the plan format.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from .. import runner
from ..runner import RunResult
from ..ui import PLAIN_TITLE, QUIT_HINT, TITLE_ART, MenuResult
from ..wizard import Step, StepBack, StepContext

LSBLK_CMD: tuple[str, ...] = (
    "lsblk", "-J", "-o", "NAME,SIZE,MODEL,SERIAL,TYPE,FSTYPE,MOUNTPOINT",
)
MEMINFO_PATH = Path("/proc/meminfo")
SWAPS_PATH = Path("/proc/swaps")
MIB = 1024 * 1024
EFI_SIZE_MIB = 2048
BOOT_SIZE_MIB = 2048
MIN_SIZE_MIB = 1024
ROOT_MIN_MIB = 1024
RAM_8_GIB_KIB = 8 * 1024 * 1024
FALLBACK_SWAP_MIB = 4096
FILESYSTEMS: tuple[str, ...] = ("xfs", "btrfs")
MOUNT_POINT = "/mnt/gentoo"

_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([KMGTPE]?)B?$", re.IGNORECASE)
_MEMTOTAL_RE = re.compile(r"^MemTotal:\s*(\d+)\s*kB\b", re.MULTILINE)
_PARTITION_SUFFIX_RE = re.compile(r"^(nvme\d+n\d+|mmcblk\d+|loop\d+)$")


# ---------------------------------------------------------------------------
# Pure helpers: sizes, lsblk, meminfo
# ---------------------------------------------------------------------------

def parse_size_mib(value: object) -> int:
    """Convert an ``lsblk`` size to MiB.

    Strings are human sizes (``"232.9G"``, ``"500M"``, ``"1024K"`` --
    suffixes are binary powers of 1024); plain numbers are bytes.
    Raises :class:`ValueError` for unrecognised strings.
    """
    if isinstance(value, bool):
        raise ValueError(f"invalid size: {value!r}")
    if isinstance(value, (int, float)):
        return int(round(value / MIB))
    if isinstance(value, str):
        match = _SIZE_RE.match(value.strip())
        if not match:
            raise ValueError(f"unrecognised size: {value!r}")
        amount = float(match.group(1))
        factor = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3,
                  "T": 1024**4, "P": 1024**5, "E": 1024**6}[match.group(2).upper()]
        return int(round(amount * factor / MIB))
    raise ValueError(f"invalid size: {value!r}")


def format_mib(mib: int) -> str:
    """Human size for a MiB count: whole GiB when divisible, else MiB."""
    if mib % 1024 == 0:
        return f"{mib // 1024} GiB"
    return f"{mib} MiB"


_PARTED_ROW_RE = re.compile(r"^\s*(\d+)\s+(\S+)\s+(\S+)\s+(\S+)")


def parse_parted_partition_count(text: str) -> int:
    """Count partition rows in ``parted -s <disk> print`` output.

    Partition rows start with a number followed by start, end and size
    (`` 1      1049kB   2100MB   2097MB   fat32   ESP   esp``); the
    ``Number Start End Size ...`` header and the ``Disk ...`` / ``Model:``
    lines do not match, so they are not counted.
    """
    return sum(1 for line in text.splitlines() if _PARTED_ROW_RE.match(line))


def parted_print_command(disk: Disk) -> list[str]:
    """Read-only ``parted print`` argv used to verify partitioning."""
    return ["parted", "-s", disk.device, "print"]


def parse_meminfo_kib(text: str) -> int:
    """Return ``MemTotal`` in KiB from ``/proc/meminfo`` text."""
    match = _MEMTOTAL_RE.search(text)
    if not match:
        raise ValueError("MemTotal not found in meminfo text")
    return int(match.group(1))


def swap_default_gib(mem_total_kib: int) -> int:
    """Default swap size in GiB for a RAM total in KiB.

    RAM <= 8 GiB -> swap = RAM; RAM > 8 GiB -> swap = half of RAM,
    rounded to the nearest GiB (at least 1 GiB).
    """
    mem_mib = mem_total_kib // 1024
    swap_mib = mem_mib if mem_mib <= 8 * 1024 else mem_mib // 2
    return max(1, (swap_mib + 512) // 1024)


@dataclass(frozen=True)
class PartitionInfo:
    name: str
    size_mib: int
    size_text: str = ""
    fstype: str = ""
    mountpoint: str = ""


@dataclass(frozen=True)
class Disk:
    """A whole disk from ``lsblk -J`` (partitions are nested children)."""

    name: str
    size_mib: int
    size_text: str = ""
    model: str = ""
    serial: str = ""
    partitions: tuple[PartitionInfo, ...] = ()

    @property
    def device(self) -> str:
        return f"/dev/{self.name}"

    @property
    def has_partitions(self) -> bool:
        return bool(self.partitions)


def partition_device(disk_name: str, index: int) -> str:
    """Device path of partition ``index`` (1-based) on ``disk_name``.

    ``nvme``/``mmcblk``/``loop`` devices take a ``p`` separator
    (``/dev/nvme0n1p1``); others concatenate (``/dev/sda1``).
    """
    if _PARTITION_SUFFIX_RE.match(disk_name):
        return f"/dev/{disk_name}p{index}"
    return f"/dev/{disk_name}{index}"


def _parse_partition(entry: dict) -> PartitionInfo:
    size_raw = entry.get("size")
    return PartitionInfo(
        name=str(entry.get("name", "")),
        size_mib=parse_size_mib(size_raw) if size_raw not in (None, "") else 0,
        size_text=size_raw if isinstance(size_raw, str) else "",
        fstype=str(entry.get("fstype") or ""),
        mountpoint=str(entry.get("mountpoint") or ""),
    )


def parse_lsblk_json(text: str) -> list[Disk]:
    """Parse ``lsblk -J`` JSON into whole disks only.

    Entries whose ``type`` is present and not ``"disk"`` are skipped;
    partitions come from each disk's nested ``children``. Raises
    :class:`ValueError` on malformed JSON or a missing/non-list
    ``blockdevices`` key.
    """
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid lsblk JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("lsblk JSON payload is not an object")
    entries = payload.get("blockdevices")
    if not isinstance(entries, list):
        raise ValueError("lsblk JSON has no 'blockdevices' list")
    disks: list[Disk] = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        if entry.get("type") not in (None, "disk"):
            continue  # partitions / loop / rom / ... are not whole disks
        children = entry.get("children") or []
        disks.append(Disk(
            name=str(entry["name"]),
            size_mib=parse_size_mib(entry.get("size", 0)),
            size_text=entry.get("size") if isinstance(entry.get("size"), str) else "",
            model=str(entry.get("model") or ""),
            serial=str(entry.get("serial") or ""),
            partitions=tuple(_parse_partition(c) for c in children
                             if isinstance(c, dict) and c.get("name")),
        ))
    return disks


def drive_menu_item(disk: Disk) -> str:
    """One-line description of a disk for the selection menu."""
    size = disk.size_text or format_mib(disk.size_mib)
    parts = [f"/dev/{disk.name} — {size}"]
    if disk.model:
        parts.append(disk.model)
    if disk.serial:
        parts.append(f"SN {disk.serial}")
    if disk.partitions:
        count = len(disk.partitions)
        parts.append(f"({count} existing partition{'s' if count != 1 else ''})")
    return " — ".join(parts)


# ---------------------------------------------------------------------------
# Layout model
# ---------------------------------------------------------------------------

@dataclass
class PartitionSpec:
    filesystem: str
    size_mib: int | None = None
    enabled: bool = True


@dataclass
class DiskLayout:
    efi: PartitionSpec = field(default_factory=lambda: PartitionSpec("vfat", EFI_SIZE_MIB))
    boot: PartitionSpec = field(default_factory=lambda: PartitionSpec("ext4", BOOT_SIZE_MIB))
    swap: PartitionSpec = field(default_factory=lambda: PartitionSpec("swap", FALLBACK_SWAP_MIB))
    home: PartitionSpec = field(default_factory=lambda: PartitionSpec("xfs", None, enabled=False))
    root: PartitionSpec = field(default_factory=lambda: PartitionSpec("xfs", None))
    encrypt: bool = False


def default_layout(disk: Disk, mem_total_kib: int | None) -> DiskLayout:
    """Default layout for ``disk``; swap defaults from RAM when known."""
    if mem_total_kib:
        swap_mib = swap_default_gib(mem_total_kib) * 1024
    else:
        swap_mib = FALLBACK_SWAP_MIB
    return DiskLayout(swap=PartitionSpec("swap", swap_mib))


def fixed_size_mib(layout: DiskLayout) -> int:
    """MiB taken by every non-root partition that is enabled."""
    total = (layout.efi.size_mib or 0) + (layout.boot.size_mib or 0)
    if layout.swap.enabled:
        total += layout.swap.size_mib or 0
    if layout.home.enabled:
        total += layout.home.size_mib or 0
    return total


def root_size_mib(disk: Disk, layout: DiskLayout) -> int:
    """``/`` gets whatever is left of the disk (may be <= 0 if invalid)."""
    return disk.size_mib - fixed_size_mib(layout)


def validate_layout(disk: Disk, layout: DiskLayout) -> list[str]:
    """Return a list of problems with ``layout`` for ``disk`` (empty = OK)."""
    errors: list[str] = []
    if disk.size_mib <= 0:
        errors.append("Disk size is unknown (0 MiB); cannot build a layout.")
    for label, spec in (("/efi", layout.efi), ("/boot", layout.boot)):
        if spec.size_mib is None or spec.size_mib < MIN_SIZE_MIB:
            errors.append(f"{label} needs a size of at least 1 GiB.")
    if layout.swap.enabled and (layout.swap.size_mib is None
                                or layout.swap.size_mib < MIN_SIZE_MIB):
        errors.append("Swap needs a size of at least 1 GiB (or disable swap).")
    if layout.home.enabled and (layout.home.size_mib is None
                                or layout.home.size_mib < MIN_SIZE_MIB):
        errors.append("/home needs a size of at least 1 GiB when enabled.")
    if layout.home.filesystem not in FILESYSTEMS:
        errors.append(f"/home filesystem must be one of {', '.join(FILESYSTEMS)}.")
    if layout.root.filesystem not in FILESYSTEMS:
        errors.append(f"/ filesystem must be one of {', '.join(FILESYSTEMS)}.")
    root_mib = root_size_mib(disk, layout)
    if root_mib < ROOT_MIN_MIB:
        errors.append(
            f"Sizes do not fit on /dev/{disk.name}: fixed partitions take "
            f"{format_mib(fixed_size_mib(layout))} of {format_mib(disk.size_mib)}, "
            f"leaving {format_mib(root_mib)} for / (needs at least 1 GiB).")
    return errors


def layout_to_dict(disk: Disk, layout: DiskLayout) -> dict:
    """JSON-serialisable snapshot of ``layout`` for ``disk`` (state)."""
    def spec(s: PartitionSpec, *, enabled: bool | None = None) -> dict:
        return {"filesystem": s.filesystem, "size_mib": s.size_mib,
                "enabled": s.enabled if enabled is None else enabled}

    return {
        "efi": spec(layout.efi),
        "boot": spec(layout.boot),
        "swap": spec(layout.swap),
        "home": spec(layout.home),
        "root": {"filesystem": layout.root.filesystem,
                 "size_mib": root_size_mib(disk, layout), "enabled": True},
        "encrypt": bool(layout.encrypt),
    }


def both_btrfs(layout: DiskLayout) -> bool:
    """True when BOTH / and /home are btrfs (the subvolume case).

    Round 4 task 11 (lead decision A): btrfs subvolumes ``@`` (root)
    and ``@home`` (home) are created only when both root and home use
    btrfs; a home that is off does not count. Layouts where exactly one
    side is btrfs get the omission notice (see :func:`one_side_btrfs`
    and :data:`SUBVOLUME_OMISSION_NOTICE`); layouts where neither side
    is btrfs get no notice (there is no btrfs support to omit).
    """
    return (layout.root.filesystem == "btrfs" and layout.home.enabled
            and layout.home.filesystem == "btrfs")


def one_side_btrfs(layout: DiskLayout) -> bool:
    """True when EXACTLY ONE side of the layout is btrfs.

    Round 4 task 14 (lead decision): the subvolume-omission notice
    (see :data:`SUBVOLUME_OMISSION_NOTICE`) shows exactly when one of
    root/home is btrfs and the other is not; a disabled home counts as
    non-btrfs (equal to home=xfs). Both-btrfs layouts create the
    subvolumes instead (see :func:`both_btrfs`); neither-btrfs layouts
    get no notice.
    """
    root_is_btrfs = layout.root.filesystem == "btrfs"
    home_is_btrfs = bool(layout.home.enabled
                         and layout.home.filesystem == "btrfs")
    return root_is_btrfs != home_is_btrfs


# Notice shown at Finalize when exactly one of root/home is btrfs
# (Round 4 task 11, trigger fixed in task 14): subvolume/snapshot
# support is left out in that case.
SUBVOLUME_OMISSION_NOTICE = (
    "This layout does not use btrfs for both / and /home, so btrfs "
    "subvolume support is being left out: no subvolumes are created "
    "and nothing is mounted with subvol=. When both / and /home are "
    "btrfs, the installer creates subvolume @ for / and @home for "
    "/home -- the basis for btrfs snapshots. Continue keeps this "
    "layout (plain filesystems, no subvolumes); Back returns to the "
    "layout editor."
)


def _btrfs_subvolume_mount_sequence(device: str, mountpoint: str,
                                     subvol: str) -> list[list[str]]:
    """Mount/unmount/remount sequence creating btrfs subvolume ``subvol``.

    Round 4 task 11: mount ``device`` (default subvolume) at
    ``mountpoint``, ``btrfs subvolume create`` the subvolume inside it,
    unmount, then mount again with ``-o subvol=<subvol>``.
    """
    return [
        ["mount", device, mountpoint],
        ["btrfs", "subvolume", "create", f"{mountpoint}/{subvol}"],
        ["umount", mountpoint],
        ["mount", "-o", f"subvol={subvol}", device, mountpoint],
    ]


def _cycle_filesystem(current: str) -> str:
    return FILESYSTEMS[(FILESYSTEMS.index(current) + 1) % len(FILESYSTEMS)] \
        if current in FILESYSTEMS else FILESYSTEMS[0]


# ---------------------------------------------------------------------------
# Plan builder (pure -- builds only, never executes)
# ---------------------------------------------------------------------------

def _partition_table(disk: Disk, layout: DiskLayout) -> list[tuple[str, str, int, str]]:
    """(label, filesystem, size_mib, device) per partition, in order."""
    table: list[tuple[str, str, int, str]] = [
        ("ESP", "fat32", layout.efi.size_mib or 0, partition_device(disk.name, 1)),
        ("/boot", "ext4", layout.boot.size_mib or 0, partition_device(disk.name, 2)),
    ]
    index = 2
    if layout.swap.enabled:
        index += 1
        table.append(("swap", "linux-swap(v1)", layout.swap.size_mib or 0,
                      partition_device(disk.name, index)))
    if layout.home.enabled:
        index += 1
        table.append(("/home", layout.home.filesystem, layout.home.size_mib or 0,
                      partition_device(disk.name, index)))
    index += 1
    table.append(("/", layout.root.filesystem, root_size_mib(disk, layout),
                  partition_device(disk.name, index)))
    return table


def _mkfs_command(filesystem: str, target: str) -> list[str]:
    if filesystem == "vfat":
        return ["mkfs.vfat", "-F", "32", target]
    if filesystem == "ext4":
        return ["mkfs.ext4", "-T", "small", target]
    return [f"mkfs.{filesystem}", target]


def build_plan(disk: Disk, layout: DiskLayout) -> list[list[str]]:
    """Ordered command list for ``(disk, layout)`` in handbook order.

    Pure: builds a plan only, never runs anything. Raises
    :class:`ValueError` when the layout does not validate.
    """
    errors = validate_layout(disk, layout)
    if errors:
        raise ValueError("; ".join(errors))
    plan: list[list[str]] = []
    table = _partition_table(disk, layout)
    by_label = {label: (fs, dev) for label, fs, _size, dev in table}

    # 1. GPT wipe + partitions (scriptable parted entries).
    plan.append(["wipefs", "-a", disk.device])
    plan.append(["parted", "-s", "-a", "optimal", disk.device, "mklabel", "gpt"])
    offset = 1  # first partition starts 1 MiB in (alignment gap)
    for position, (label, filesystem, size_mib, _dev) in enumerate(table, start=1):
        start = f"{offset}MiB"
        if position == len(table):
            end = "100%"
        else:
            end = f"{offset + size_mib}MiB"
            offset = offset + size_mib
        plan.append(["parted", "-s", "-a", "optimal", disk.device, "mkpart",
                     label, filesystem, start, end])
    plan.append(["parted", "-s", "-a", "optimal", disk.device, "set", "1", "esp", "on"])

    # 1b. Clear stale filesystem signatures on every new partition
    # device, after partitioning and before any mkswap/mkfs/cryptsetup
    # (a re-run on a previously used disk would otherwise hit stale
    # signatures from the old layout).
    for _label, _filesystem, _size_mib, device in table:
        plan.append(["wipefs", "-a", device])

    # 2. Swap, activated before any mounting.
    if layout.swap.enabled:
        swap_dev = by_label["swap"][1]
        plan.append(["mkswap", swap_dev])
        plan.append(["swapon", swap_dev])

    def target(label: str) -> str:
        # Encrypted volumes live on /dev/mapper/<name>; the rest on the
        # partition device itself.
        mapper_names = {"/home": "home", "/": "root"}
        if layout.encrypt and label in mapper_names:
            return f"/dev/mapper/{mapper_names[label]}"
        return by_label[label][1]

    # 3. Phase 1 filesystems: LUKS containers are formatted only
    # (luksFormat, no luksOpen, no mkfs on mapper devices) and the
    # unencrypted /efi and /boot filesystems are created. Unlocking
    # and formatting the encrypted volumes happen in phase 2 (see
    # split_plan), so Back to partitioning leaves them unformatted.
    if layout.encrypt:
        plan.append(["modprobe", "dm_crypt"])
        for label in ("/home", "/"):
            if label == "/home" and not layout.home.enabled:
                continue
            plan.append(["cryptsetup", "luksFormat", by_label[label][1]])
        plan.append(_mkfs_command("vfat", target("ESP")))
        plan.append(_mkfs_command("ext4", target("/boot")))
        # Phase 2 (encrypted): open every LUKS container first, then
        # format the mapper devices.
        for label in ("/home", "/"):
            if label == "/home" and not layout.home.enabled:
                continue
            plan.append(["cryptsetup", "luksOpen", by_label[label][1],
                         {"/home": "home", "/": "root"}[label]])
        for label in ("/home", "/"):
            if label == "/home" and not layout.home.enabled:
                continue
            plan.append(_mkfs_command(by_label[label][0], target(label)))
    else:
        plan.append(_mkfs_command("vfat", target("ESP")))
        plan.append(_mkfs_command("ext4", target("/boot")))
        if layout.home.enabled:
            plan.append(_mkfs_command(by_label["/home"][0], target("/home")))
        plan.append(_mkfs_command(by_label["/"][0], target("/")))

    # 4. Mount root first, then the subdirectories, then the rest.
    # When both / and /home are btrfs (Round 4 task 11), each btrfs
    # device gets the subvolume dance instead of a plain mount: mount
    # it plainly, create its subvolume (@ for /, @home for /home)
    # inside, unmount, then remount with subvol=...
    plan.append(["mkdir", "-p", MOUNT_POINT])
    if both_btrfs(layout):
        plan.extend(_btrfs_subvolume_mount_sequence(target("/"),
                                                    MOUNT_POINT, "@"))
    else:
        plan.append(["mount", target("/"), MOUNT_POINT])
    subdirs = [f"{MOUNT_POINT}/efi", f"{MOUNT_POINT}/boot"]
    if layout.home.enabled:
        subdirs.append(f"{MOUNT_POINT}/home")
    plan.append(["mkdir", "-p", *subdirs])
    plan.append(["mount", target("ESP"), f"{MOUNT_POINT}/efi"])
    plan.append(["mount", target("/boot"), f"{MOUNT_POINT}/boot"])
    if layout.home.enabled:
        if both_btrfs(layout):
            plan.extend(_btrfs_subvolume_mount_sequence(
                target("/home"), f"{MOUNT_POINT}/home", "@home"))
        else:
            plan.append(["mount", target("/home"), f"{MOUNT_POINT}/home"])
    return plan


def format_plan(disk: Disk, layout: DiskLayout, plan: list[list[str]]) -> list[str]:
    """Numbered, human-readable rendering of ``plan`` for Finalize."""
    lines = [
        f"Disk plan for /dev/{disk.name} ({disk.size_text or format_mib(disk.size_mib)})"
        f" -- Finalize will execute this plan after confirmation.",
        f"Encryption: {'on (LUKS: /home and /)' if layout.encrypt else 'off'}"
        f"   Swap: {'off' if not layout.swap.enabled else format_mib(layout.swap.size_mib or 0)}"
        f"   /home: {'off' if not layout.home.enabled else f'{layout.home.filesystem}, {format_mib(layout.home.size_mib or 0)}'}",
        "",
    ]
    lines.extend(f"{i}. {shlex.join(cmd)}" for i, cmd in enumerate(plan, start=1))
    return lines


# Announcements printed on the real terminal (while suspended) just
# before a cryptsetup command runs, so the user knows what prompt to
# expect. Passphrases are typed by cryptsetup directly on the real
# terminal; they are never handled or stored anywhere here.
LUKS_FORMAT_ANNOUNCE = (
    "cryptsetup luksFormat: cryptsetup will now ask you to type YES "
    "in capital letters to confirm overwriting the disk, and then to "
    "set a passphrase. Type the passphrase when prompted."
)
LUKS_OPEN_ANNOUNCE = (
    "cryptsetup luksOpen: cryptsetup will now ask for the passphrase "
    "you just set. Type the passphrase when prompted."
)
# Summary prefix used to signal "return to the partitioning editor"
# from _execute_plan (see _layout_editor). Kept as a constant so the
# editor and tests agree on the signal without a new result type.
BACK_TO_PARTITIONING_SUMMARY = "Back to partitioning:"


def parse_mounted_under(text: str, base: str = MOUNT_POINT) -> list[str]:
    """Mountpoints under ``base`` in ``mount`` output, deepest first.

    Parses ``mount`` lines of the form ``<device> on <mountpoint> type
    ...``. Only ``base`` itself and paths below it are returned, in
    unmount order: deepest mountpoints first, and for equal depths
    the last-mounted (latest in the output) first. Duplicates are
    dropped, keeping the first occurrence.
    """
    found: list[tuple[int, str]] = []
    seen: set[str] = set()
    for index, line in enumerate(text.splitlines()):
        parts = line.split()
        if len(parts) < 3 or parts[1] != "on":
            continue
        mountpoint = parts[2]
        if mountpoint != base and not mountpoint.startswith(base + "/"):
            continue
        if mountpoint in seen:
            continue
        seen.add(mountpoint)
        found.append((index, mountpoint))
    found.sort(key=lambda item: (-item[1].count("/"), -item[0]))
    return [mountpoint for _index, mountpoint in found]


def is_partition_of_disk(device: str, disk: Disk) -> bool:
    """True when ``device`` is a partition device of ``disk``.

    ``nvme``/``mmcblk``/``loop`` disks take a ``p`` separator
    (``/dev/nvme0n1p1``); other disks concatenate (``/dev/sda1``).
    The whole-disk device itself, ``/dev/mapper/*`` devices and
    other disks' partitions do not count.
    """
    if _PARTITION_SUFFIX_RE.match(disk.name):
        pattern = rf"^/dev/{re.escape(disk.name)}p\d+$"
    else:
        pattern = rf"^/dev/{re.escape(disk.name)}\d+$"
    return re.match(pattern, device) is not None


def parse_mounted_for_disk(text: str, disk: Disk) -> list[str]:
    """Mountpoints of ``disk``'s partitions in ``mount`` output, deepest first.

    Parses ``<device> on <mountpoint> type ...`` lines and keeps only
    those whose device is a partition of ``disk`` (see
    :func:`is_partition_of_disk`), anywhere on the system -- not just
    under ``/mnt/gentoo``. Deepest mountpoints come first, and for
    equal depths the last-mounted (latest in the output) first.
    Duplicates are dropped, keeping the first occurrence.
    """
    found: list[tuple[int, str]] = []
    seen: set[str] = set()
    for index, line in enumerate(text.splitlines()):
        parts = line.split()
        if len(parts) < 3 or parts[1] != "on":
            continue
        if not is_partition_of_disk(parts[0], disk):
            continue
        mountpoint = parts[2]
        if mountpoint in seen:
            continue
        seen.add(mountpoint)
        found.append((index, mountpoint))
    found.sort(key=lambda item: (-item[1].count("/"), -item[0]))
    return [mountpoint for _index, mountpoint in found]


def parse_preflight_unmounts(text: str, disk: Disk,
                             base: str = MOUNT_POINT) -> list[str]:
    """Mountpoints to unmount before phase 1, deepest first.

    The union of (a) every mount under ``base`` (``/mnt/gentoo``)
    regardless of device, and (b) every mount whose device is a
    partition of ``disk`` anywhere on the system. Deepest first, and
    for equal depths the last-mounted first; duplicates dropped.
    """
    found: list[tuple[int, str]] = []
    seen: set[str] = set()
    for index, line in enumerate(text.splitlines()):
        parts = line.split()
        if len(parts) < 3 or parts[1] != "on":
            continue
        mountpoint = parts[2]
        if mountpoint != base and not mountpoint.startswith(base + "/") \
                and not is_partition_of_disk(parts[0], disk):
            continue
        if mountpoint in seen:
            continue
        seen.add(mountpoint)
        found.append((index, mountpoint))
    found.sort(key=lambda item: (-item[1].count("/"), -item[0]))
    return [mountpoint for _index, mountpoint in found]


def parse_swaps(text: str) -> list[str]:
    """Active swap devices from ``/proc/swaps`` text, in output order.

    ``/proc/swaps`` has the same ``Filename Type Size Used Priority``
    format as the (nonexistent on Gentoo) ``swaps`` command output.

    Each data line starts with the swap device (``/dev/sda3``,
    ``/swapfile``, ...). The ``Filename ...`` header and blank or
    malformed lines are skipped; duplicates are dropped, keeping
    the first occurrence.
    """
    devices: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0] == "Filename":
            continue
        if parts[0] not in seen:
            seen.add(parts[0])
            devices.append(parts[0])
    return devices


def layout_summary_lines(disk: Disk, layout: DiskLayout,
                        phase1: list[list[str]]) -> list[str]:
    """Human-readable layout summary for the Finalize confirmation.

    ``phase1`` is the phase 1 command list -- what the confirmation's
    command section shows. The "Commands:" line counts it (Round 4
    task 8: the phase 1 count, matching the list below the summary),
    not the whole plan (phase 1 + phase 2).
    """
    size = disk.size_text or format_mib(disk.size_mib)
    home = ("off" if not layout.home.enabled else
            f"{layout.home.filesystem}, {format_mib(layout.home.size_mib or 0)}")
    swap = "off" if not layout.swap.enabled else format_mib(layout.swap.size_mib or 0)
    return [
        f"Disk: /dev/{disk.name} ({size})",
        f"  /efi: FAT32, {format_mib(layout.efi.size_mib or 0)}",
        f"  /boot: ext4, {format_mib(layout.boot.size_mib or 0)}",
        f"  swap: {swap}",
        f"  /home: {home}",
        f"  /: {layout.root.filesystem}, {format_mib(root_size_mib(disk, layout))}",
        f"  Encrypt?: {'yes' if layout.encrypt else 'no'}",
        f"  Commands: {len(phase1)}",
    ]


def command_list_lines(header: str, commands: list[list[str]]) -> list[str]:
    """Numbered, indented rendering of ``commands`` under ``header``.

    Pure: shown on the Finalize confirmation (phase 1 commands) and on
    the intermediate Mount now menu (phase 2 commands), so the user
    sees exactly what will run before committing to it.
    """
    return ([header]
            + [f"  {index}. {shlex.join(cmd)}"
               for index, cmd in enumerate(commands, start=1)])


def split_plan(plan: list[list[str]]) -> tuple[list[list[str]], list[list[str]]]:
    """Split ``plan`` into (phase 1, phase 2).

    The boundary is the first ``luksOpen`` when encrypting (so phase 1
    ends after ``luksFormat`` and the unencrypted ``/efi``/``/boot``
    ``mkfs`` commands, with no unlock and no mapper ``mkfs``), and
    the first ``mkdir``/``mount`` otherwise. Plans are built in that
    order, so the first such command is a reliable boundary. Phase 2
    therefore starts with ``luksOpen`` (plus encrypted ``mkfs``)
    when encrypting, and with the root ``mkdir``/``mount`` otherwise.
    """
    for index, command in enumerate(plan):
        if not command:
            continue
        if command[0] in ("mkdir", "mount") or (
                command[0] == "cryptsetup" and len(command) >= 2
                and command[1] == "luksOpen"):
            return list(plan[:index]), list(plan[index:])
    return list(plan), []


# ---------------------------------------------------------------------------
# Step
# ---------------------------------------------------------------------------

class DisksStep(Step):
    id = "disks"
    title = "Preparing the disks"
    description = (
        "Choose a disk and edit a GPT layout, then Finalize to execute "
        "the full plan (destructive: wipes the disk, partitions, "
        "formats and mounts it). The layout summary is confirmed "
        "first; a failure stops immediately. You can also do it "
        "manually in the shell and mark this step finished."
    )

    def __init__(self, *, disk_fetcher=None, meminfo_reader=None,
                 swaps_reader=None) -> None:
        # Injectable read-only data sources (tests use fixtures):
        # disk_fetcher(ctx) -> list[Disk]; meminfo_reader() -> str | int;
        # swaps_reader() -> str | Path (``/proc/swaps`` text, or a path
        # whose contents are read). Default reads SWAPS_PATH.
        self._disk_fetcher = disk_fetcher
        self._meminfo_reader = meminfo_reader
        self._swaps_reader = swaps_reader

    # -- data fetching -----------------------------------------------------

    def _fetch_disks(self, ctx: StepContext) -> tuple[list[Disk], str | None]:
        if self._disk_fetcher is not None:
            try:
                return list(self._disk_fetcher(ctx)), None
            except Exception as exc:  # injected source failed: show, don't crash
                return [], f"Disk listing failed: {exc}"
        capture = runner.capture_command(
            LSBLK_CMD, log_path=self._log_path(ctx), dry_run=ctx.dry_run,
            suspend=ctx.suspended)
        if capture.returncode != 0:
            return [], (f"'lsblk -J' exited with {capture.returncode}; "
                        "could not list disks.")
        if ctx.dry_run or getattr(capture, "dry_run", False):
            # Dry-run capture returns empty stdout with rc 0 by design
            # (nothing was executed); parsing it would be a spurious
            # error. Report a dry-run/no-disks notice instead.
            return [], ("[dry-run] 'lsblk -J' was not executed; "
                        "no disks listed in dry-run mode.")
        try:
            return parse_lsblk_json(capture.stdout), None
        except ValueError as exc:
            return [], f"Could not parse 'lsblk -J' output: {exc}"

    def _fetch_mem_total_kib(self, ctx: StepContext) -> int | None:
        try:
            if self._meminfo_reader is not None:
                raw = self._meminfo_reader()
                return raw if isinstance(raw, int) else parse_meminfo_kib(raw)
            return parse_meminfo_kib(MEMINFO_PATH.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _fetch_swaps_text(self) -> str:
        """Return ``/proc/swaps`` text via the injected reader or SWAPS_PATH.

        Raises on any failure (reader error, unreadable file, bad
        return type) so the caller can fail closed; callers must not
        treat a missing listing as "no swap".
        """
        if self._swaps_reader is not None:
            raw = self._swaps_reader()
            if isinstance(raw, str):
                return raw
            if isinstance(raw, Path):
                return raw.read_text(encoding="utf-8")
            raise TypeError(f"swaps_reader returned unsupported type: {type(raw)!r}")
        return SWAPS_PATH.read_text(encoding="utf-8")

    # -- result / state helpers --------------------------------------------

    @staticmethod
    def _log_path(ctx: StepContext) -> Path:
        """This step run's single log file (``disks-<timestamp>.log``).

        The wizard opens it once per step run; direct invocations get
        one opened and cached on the context
        (:func:`runner.ensure_step_log`). Every command, verification
        and message of the step appends to it -- there are no
        per-command log files.
        """
        return runner.ensure_step_log(ctx, "disks")

    def _result(self, ctx: StepContext, *, returncode: int, message: str,
                summary: str | None) -> RunResult:
        base = runner.log_message(message, log_path=self._log_path(ctx),
                                  dry_run=ctx.dry_run, command=[self.id])
        return RunResult(command=base.command, returncode=returncode,
                         log_path=base.log_path, dry_run=ctx.dry_run,
                         summary=summary)

    def _log_marker(self, ctx: StepContext, message: str) -> None:
        """Append a phase-boundary marker to this step's single log.

        Round 4 task 5: markers make the phase split visible in the
        step log (``View log``). They go through the same
        :func:`runner.log_message` plumbing as every other record, so
        they land in the one ``disks-<timestamp>.log`` of the step.
        """
        runner.log_message(message, log_path=self._log_path(ctx),
                           dry_run=ctx.dry_run, command=[self.id])

    def _record_state(self, ctx: StepContext, data: dict) -> None:
        if ctx.state is not None:
            ctx.state.data["disks"] = data

    @staticmethod
    def _clear_execution_claims(ctx: StepContext) -> None:
        """Drop stale ``executed``/``partitioned`` claims from state.

        Called when execution starts, before any plan command runs, so
        a failed re-execution cannot leave a previous ``executed: true``
        or ``partitioned: true`` behind. Only those two keys are
        removed; other recorded fields are left untouched.
        ``partitioned: true`` is re-recorded only after phase 1
        succeeds and ``executed: true`` only after phase 2 succeeds.
        """
        state = getattr(ctx, "state", None)
        data = getattr(state, "data", None) if state is not None else None
        if isinstance(data, dict):
            disks = data.get("disks")
            if isinstance(disks, dict):
                disks.pop("executed", None)
                disks.pop("partitioned", None)

    # Kept as an alias: older callers/tests used this name.
    _clear_executed_claim = _clear_execution_claims

    @staticmethod
    def _clear_stage_guard_flags(ctx: StepContext) -> None:
        """INTENTIONAL CROSS-STEP WRITE (Round 5 tasks 15+16, lead's model).

        ONE Prepare-the-disks cycle = exactly one download + one
        extraction (lead-approved rule, task 16). Completing THIS step --
        the default phase-2 path or the manual path -- recreates
        /mnt/gentoo, so the stage step's cycle guards in
        ``state.data["stage"]`` (the ``downloaded`` and ``extracted``
        flags) are cleared here: window A offers the download paths again
        and the post-download window offers the extraction again. Best
        effort: if the stage step never ran there is no ``stage`` entry
        to clear, and that is fine. Only these two keys are touched; the
        rest of the stage state is left alone.

        (Renamed from ``_clear_stage_extracted_flag`` in task 16, which
        cleared only the extraction guard.)
        """
        state = getattr(ctx, "state", None)
        data = getattr(state, "data", None) if state is not None else None
        if isinstance(data, dict):
            stage = data.get("stage")
            if isinstance(stage, dict):
                stage["downloaded"] = False
                stage["extracted"] = False

    @staticmethod
    def _announce_for(command: list[str]) -> str | None:
        """Terminal announcement for cryptsetup prompts, else ``None``."""
        if len(command) >= 2 and command[0] == "cryptsetup":
            if command[1] == "luksFormat":
                return LUKS_FORMAT_ANNOUNCE
            if command[1] == "luksOpen":
                return LUKS_OPEN_ANNOUNCE
        return None

    # -- 4b execution --------------------------------------------------------

    @staticmethod
    def _preview_notice(ctx: StepContext) -> str | None:
        """Notice for a leftover 4a preview in state, else ``None``.

        A 4a Finalize recorded ``manual: False`` with no ``executed``
        flag and marked the step completed even though nothing ran.
        Surface that on entry so Finalize is understood to execute now.
        """
        state = getattr(ctx, "state", None)
        data = getattr(state, "data", None) if state is not None else None
        disks = data.get("disks") if isinstance(data, dict) else None
        if isinstance(disks, dict) and disks.get("manual") is False \
                and disks.get("executed") is not True:
            return ("Note: a previous Finalize only previewed this plan "
                    "(Round 4a) and executed nothing. Finalize will now "
                    "execute the plan for real.")
        return None

    @staticmethod
    def _stage_for_command(command: list[str]) -> str:
        """Stage name for a plan command (used in failure summaries)."""
        if not command:
            return "execution"
        if command[0] in ("wipefs", "parted"):
            return "partitioning"
        if command[0] in ("mkswap", "swapon"):
            return "swap"
        if command[0] in ("modprobe", "cryptsetup"):
            return "encryption"
        if command[0].startswith("mkfs."):
            return "filesystems"
        if command[0] in ("mkdir", "mount", "umount"):
            return "mounting"
        if command[0] == "btrfs":
            return "subvolumes"
        return "execution"

    def _execution_failure(self, ctx: StepContext, *, stage: str,
                           command: list[str], returncode: int,
                           log_path, detail: str) -> RunResult:
        """Failure result naming the failed stage/command, preserving its log."""
        summary = (
            f"FAILED at stage '{stage}': {shlex.join(command)} exited with "
            f"{returncode}. {detail} Execution stopped immediately and "
            "nothing was recorded as executed. Retry returns to the step "
            "screen; Finalizing again re-executes the full plan from the "
            "start (re-confirmed) -- there is no partial-resume."
        )
        return RunResult(command=list(command), returncode=returncode,
                         log_path=log_path, dry_run=ctx.dry_run,
                         summary=summary)

    def _dry_run_verification_failure(self, ctx: StepContext, *, stage: str,
                                      command: list[str]) -> RunResult:
        """Refusal result for a verification in dry-run mode.

        Verification helpers must never run for real under
        ``--dry-run``; return a failure instead of capturing anything.
        """
        return self._execution_failure(
            ctx, stage=stage, command=command, returncode=1, log_path=None,
            detail="[dry-run] Verification was not executed in dry-run "
                   "mode; refusing to run it for real.")

    def _verify_partition_count(self, ctx: StepContext, disk: Disk,
                                expected: int) -> RunResult | None:
        """Read-only check: ``parted print`` shows ``expected`` partitions.

        Returns a failure result on mismatch, ``None`` on success.
        """
        command = parted_print_command(disk)
        if ctx.dry_run:
            return self._dry_run_verification_failure(
                ctx, stage="partition verification", command=command)
        capture = runner.capture_command(
            command, log_path=self._log_path(ctx), dry_run=False,
            suspend=ctx.suspended)
        if capture.returncode != 0:
            return self._execution_failure(
                ctx, stage="partition verification", command=command,
                returncode=capture.returncode, log_path=capture.log_path,
                detail="Could not read the partition table to verify it.")
        found = parse_parted_partition_count(capture.stdout)
        if found != expected:
            return self._execution_failure(
                ctx, stage="partition verification", command=command,
                returncode=1, log_path=capture.log_path,
                detail=f"Expected {expected} partition(s) on "
                       f"/dev/{disk.name}, found {found}.")
        return None

    def _verify_mapper(self, ctx: StepContext, name: str) -> RunResult | None:
        """Read-only check: ``/dev/mapper/<name>`` exists after luksOpen."""
        path = f"/dev/mapper/{name}"
        command = ["test", "-e", path]
        if ctx.dry_run:
            return self._dry_run_verification_failure(
                ctx, stage="encryption verification", command=command)
        capture = runner.capture_command(
            command, log_path=self._log_path(ctx), dry_run=False,
            suspend=ctx.suspended)
        if capture.returncode != 0:
            return self._execution_failure(
                ctx, stage="encryption verification", command=command,
                returncode=capture.returncode, log_path=capture.log_path,
                detail=f"{path} does not exist after luksOpen.")
        return None

    def _verify_mounts(self, ctx: StepContext,
                       mountpoints: list[str]) -> RunResult | None:
        """Read-only check: every expected mountpoint is mounted.

        Checks in plan order and stops at the first unmounted point.
        """
        if ctx.dry_run:
            return self._dry_run_verification_failure(
                ctx, stage="mount verification",
                command=["mountpoint", "-q", mountpoints[0]]
                        if mountpoints else ["mountpoint", "-q"])
        for mountpoint in mountpoints:
            command = ["mountpoint", "-q", mountpoint]
            capture = runner.capture_command(
                command, log_path=self._log_path(ctx), dry_run=False,
                suspend=ctx.suspended)
            if capture.returncode != 0:
                return self._execution_failure(
                    ctx, stage="mount verification", command=command,
                    returncode=capture.returncode, log_path=capture.log_path,
                    detail=f"{mountpoint} is not mounted.")
        return None

    # -- pre-flight --------------------------------------------------------

    def _preflight(self, ctx: StepContext, disk: Disk) -> RunResult | None:
        """Clean up leftovers from a previous run before phase 1.

        In order, stopping on the first failure: ``swapoff`` any
        active swap device that is a partition of ``disk`` (parsed
        from ``/proc/swaps`` via :func:`parse_swaps` -- the ``swaps``
        binary does not exist on Gentoo; a leftover swap is what
        makes a re-run fail with "device busy" even with nothing
        mounted),
        then unmount every mount under ``/mnt/gentoo`` and every
        mount whose device is a partition of ``disk`` anywhere on
        the system (deepest first, via
        :func:`parse_preflight_unmounts`), then close open LUKS
        mappers ``root``/``home`` -- but only after a read-only
        existence check (``test -e /dev/mapper/<name>``). Returns a
        failure result on the first problem, ``None`` when clean.
        Assumes non-dry-run (``_execute_plan`` guards dry-run first).
        """
        try:
            swaps_text = self._fetch_swaps_text()
        except Exception:
            return self._execution_failure(
                ctx, stage="pre-flight", command=["cat", str(SWAPS_PATH)],
                returncode=1, log_path=None,
                detail=f"Could not read {SWAPS_PATH} to check for a "
                       "leftover swap on the target disk; refusing "
                       "to continue.")
        for device in parse_swaps(swaps_text):
            if not is_partition_of_disk(device, disk):
                continue
            command = ["swapoff", device]
            result = runner.run_command(
                list(command), log_path=self._log_path(ctx), dry_run=False,
                suspend=ctx.suspended)
            if result.returncode != 0:
                return self._execution_failure(
                    ctx, stage="pre-flight", command=command,
                    returncode=result.returncode, log_path=result.log_path,
                    detail=f"Could not deactivate swap device {device} "
                           "from a previous run; execution stopped "
                           "before partitioning.")
        capture = runner.capture_command(
            ["mount"], log_path=self._log_path(ctx), dry_run=False,
            suspend=ctx.suspended)
        if capture.returncode != 0:
            return self._execution_failure(
                ctx, stage="pre-flight", command=["mount"],
                returncode=capture.returncode, log_path=capture.log_path,
                detail="Could not list current mounts to check for "
                       "existing /mnt/gentoo mounts; refusing to continue.")
        for mountpoint in parse_preflight_unmounts(capture.stdout, disk):
            command = ["umount", mountpoint]
            result = runner.run_command(
                list(command), log_path=self._log_path(ctx), dry_run=False,
                suspend=ctx.suspended)
            if result.returncode != 0:
                return self._execution_failure(
                    ctx, stage="pre-flight", command=command,
                    returncode=result.returncode, log_path=result.log_path,
                    detail=f"Could not unmount {mountpoint} from a "
                           "previous run; execution stopped before "
                           "partitioning.")
        for name in ("root", "home"):
            check = ["test", "-e", f"/dev/mapper/{name}"]
            capture = runner.capture_command(
                check, log_path=self._log_path(ctx), dry_run=False,
                suspend=ctx.suspended)
            if capture.returncode != 0:
                continue  # mapper not open: nothing to close
            command = ["cryptsetup", "close", name]
            result = runner.run_command(
                list(command), log_path=self._log_path(ctx), dry_run=False,
                suspend=ctx.suspended)
            if result.returncode != 0:
                return self._execution_failure(
                    ctx, stage="pre-flight", command=command,
                    returncode=result.returncode, log_path=result.log_path,
                    detail=f"Could not close the open LUKS mapper "
                           f"{name!r} from a previous run; execution "
                           "stopped before partitioning.")
        return None

    def _run_phase1(self, ctx: StepContext, disk: Disk,
                    phase1: list[list[str]]) -> RunResult | None:
        """Run phase 1 (wipe/partitions, swap, luksFormat, unencrypted mkfs).

        Cryptsetup commands get a terminal ``announce`` so the user
        knows what prompt to expect. Verifies the partition count
        after the last partitioning command. Phase 1 never unlocks a
        LUKS container (no ``luksOpen``) and never formats a mapper
        device -- both happen in phase 2. Returns a failure result
        on the first problem, ``None`` on success.
        """
        expected_partitions = sum(
            1 for cmd in phase1 if cmd and cmd[0] == "parted" and "mkpart" in cmd)
        partitioning_indices = [i for i, cmd in enumerate(phase1)
                               if cmd and cmd[0] in ("wipefs", "parted")]
        partitioning_end = partitioning_indices[-1] if partitioning_indices else -1
        for index, command in enumerate(phase1):
            result = runner.run_command(
                list(command), log_path=self._log_path(ctx), dry_run=False,
                suspend=ctx.suspended,
                announce=self._announce_for(command))
            if result.returncode != 0:
                return self._execution_failure(
                    ctx, stage=self._stage_for_command(command),
                    command=command, returncode=result.returncode,
                    log_path=result.log_path,
                    detail="The command failed; later stages were not run.")
            if index == partitioning_end:
                failure = self._verify_partition_count(ctx, disk, expected_partitions)
                if failure is not None:
                    return failure
        return None

    def _run_phase2(self, ctx: StepContext, phase2: list[list[str]]) -> RunResult | None:
        """Run phase 2 (luksOpen, encrypted mkfs, mkdir/mounts).

        Cryptsetup ``luksOpen`` commands get a terminal ``announce``
        and each mapper device is verified (``test -e``) immediately
        after its ``luksOpen``, before any mapper ``mkfs`` runs.
        Mounts are verified at the end. Returns a failure result on
        the first problem, ``None`` on success.
        """
        # The mountpoint is the LAST argv element of every mount command:
        # plain mounts are ``mount <device> <mountpoint>``, the task 11
        # subvolume remounts are ``mount -o subvol=... <device>
        # <mountpoint>`` -- in both forms the mountpoint is last.
        mountpoints = [cmd[-1] for cmd in phase2
                       if cmd and cmd[0] == "mount" and len(cmd) >= 3]
        mounts_done = 0
        for command in phase2:
            result = runner.run_command(
                list(command), log_path=self._log_path(ctx), dry_run=False,
                suspend=ctx.suspended,
                announce=self._announce_for(command))
            if result.returncode != 0:
                return self._execution_failure(
                    ctx, stage=self._stage_for_command(command),
                    command=command, returncode=result.returncode,
                    log_path=result.log_path,
                    detail="The command failed; later stages were not run.")
            if command[0] == "cryptsetup" and len(command) >= 4 and command[1] == "luksOpen":
                failure = self._verify_mapper(ctx, command[3])
                if failure is not None:
                    return failure
            if command[0] == "mount":
                mounts_done += 1
                if mounts_done == len(mountpoints):
                    failure = self._verify_mounts(ctx, mountpoints)
                    if failure is not None:
                        return failure
        return None

    def _intermediate_menu(self, ctx: StepContext, disk: Disk,
                           phase2: list[list[str]], *,
                           encrypt: bool) -> str:
        """Setup screen shown after phase 1: mount / back / shell.

        Round 4 task 6 navigation model: this is a SETUP screen --
        "Back to partitioning" goes one screen back within the step
        (to the layout editor), Shell escape is available, and there
        is NO exit-installer option (the quit key is ignored and the
        menu re-shown, with a hint that exit lives only on the main
        menu and the step start screens).

        Round 4 task 7 (visual pass): the screen is laid out as
        separated unboxed sections -- status info block, ``--------``
        separator, phase 2 command list, ``--------`` separator, menu
        box -- via ``info_sections``. The status text matches the
        chosen layout: with encryption it mentions LUKS formatting and
        unlock; without encryption it does NOT mention LUKS at all.

        The command section lists the phase 2 commands
        (``luksOpen`` -> encrypted ``mkfs`` -> ``mkdir`` -> mounts when
        encrypting, plain ``mkdir``/mounts otherwise), so "Mount now"
        commits to exactly what is shown. Returns ``"mount"`` or
        ``"back"``. Shell escapes re-show the menu. Without a UI,
        proceed to mounting (direct ``_execute_plan`` callers in tests).
        """
        if getattr(ctx, "ui", None) is None:
            return "mount"
        if encrypt:
            status = [
                f"Phase 1 complete for /dev/{disk.name}: partitioning, "
                "swap, LUKS formatting and unencrypted filesystems are "
                "done.",
                "Mount now runs phase 2 (LUKS unlock, encrypted "
                "filesystems, mkdir/mount). Back to partitioning "
                "returns to the layout editor without recording "
                "executed (LUKS containers stay unformatted).",
            ]
        else:
            status = [
                f"Phase 1 complete for /dev/{disk.name}: partitioning, "
                "swap and filesystems are done.",
                "Mount now runs phase 2 (mkdir/mount). Back to "
                "partitioning returns to the layout editor without "
                "recording executed.",
            ]
        sections = [
            status,
            command_list_lines("Mount now will run these commands:", phase2),
        ]
        while True:
            outcome = ctx.ui.show_menu(
                (), "Mount now?", ["Mount now", "Back to partitioning",
                                   "Shell escape"],
                info_sections=sections, selected=0, quit_hint=QUIT_HINT)
            if outcome.kind == "select" and outcome.index is not None:
                if outcome.index == 0:
                    return "mount"
                if outcome.index == 1:
                    return "back"
                if outcome.index == 2:
                    self._shell_escape(ctx)
                continue
            if outcome.kind == "shell":
                self._shell_escape(ctx)
                continue
            if outcome.kind == "back":
                return "back"
            # quit key: setup screens have no exit path -- re-show.
            continue

    def _execute_plan(self, ctx: StepContext, disk: Disk,
                      layout: DiskLayout, plan: list[list[str]]) -> RunResult:
        """Execute ``plan`` in two phases; rc 0 only after both succeed.

        Pre-flight deactivates leftover swap and unmounts existing
        mounts of this disk (plus any ``/mnt/gentoo`` mount), then
        closes open ``root``/``home`` LUKS mappers. Phase 1 (wipe,
        partitions, swap, ``luksFormat`` only, unencrypted ``mkfs``)
        then runs, after which ``partitioned: true`` is recorded and
        the intermediate Mount now / Back to partitioning / Shell
        escape setup menu is shown. Phase boundary marker lines are
        appended to the step log when phase 1 completes and when
        phase 2 starts. Phase 2 (``luksOpen``, encrypted
        ``mkfs``, then mkdir/mounts) runs only on "Mount now";
        ``executed: true`` is recorded only after phase 2 (including
        mount verification) succeeds. "Back to partitioning" returns
        a result whose summary starts with
        :data:`BACK_TO_PARTITIONING_SUMMARY` so the editor loops back
        to the layout editor. Each command runs via
        :func:`runner.run_command` with the TUI suspended, so
        ``cryptsetup`` prompts appear on the real terminal and
        passphrases are never stored. In ``--dry-run`` mode this
        refuses to execute anything (rc 1, without calling the
        runner). Any stale ``executed``/``partitioned`` claim is
        dropped before the first plan command runs.
        """
        if ctx.dry_run:
            return self._result(
                ctx, returncode=1,
                message="gentoo-install disks: [dry-run] plan for "
                        f"/dev/{disk.name} ({len(plan)} commands) shown "
                        "only, nothing executed.",
                summary="[dry-run] _execute_plan refused to run in "
                        f"dry-run mode: the plan for /dev/{disk.name} "
                        f"({len(plan)} commands) was not executed and "
                        "nothing was recorded as executed.")
        self._clear_execution_claims(ctx)
        failure = self._preflight(ctx, disk)
        if failure is not None:
            return failure
        phase1, phase2 = split_plan(plan)
        failure = self._run_phase1(ctx, disk, phase1)
        if failure is not None:
            return failure
        # Phase boundary (task 5): recorded as soon as phase 1 has
        # succeeded, before the intermediate menu is shown.
        self._log_marker(
            ctx, f"=== phase boundary: phase 1 complete for "
                 f"/dev/{disk.name} ===")
        self._record_state(ctx, {
            "manual": False, "disk": disk.name,
            "layout": layout_to_dict(disk, layout),
            "plan": [list(cmd) for cmd in plan], "partitioned": True,
        })
        choice = self._intermediate_menu(ctx, disk, phase2,
                                         encrypt=layout.encrypt)
        if choice == "back":
            # Round 4 task 13: the phase 2 description adapts to the
            # layout, same pattern as _intermediate_menu. Without
            # encryption, phase 2 is only mkdir/mount -- the summary
            # must not mention LUKS, unlock or encrypted filesystems.
            if layout.encrypt:
                phase2_desc = ("(unlock, encrypted filesystems and "
                               "mounts) did not run and executed was "
                               "not recorded; LUKS containers stay "
                               "unformatted.")
            else:
                phase2_desc = ("(mkdir/mount) did not run and executed "
                               "was not recorded.")
            return self._result(
                ctx, returncode=1,
                message="gentoo-install disks: phase 1 complete for "
                        f"/dev/{disk.name}; returning to partitioning.",
                summary=(BACK_TO_PARTITIONING_SUMMARY + " Phase 1 "
                         f"completed for /dev/{disk.name} and "
                         "partitioned: true was recorded, but phase 2 "
                         f"{phase2_desc}"))
        # Phase boundary (task 5): the user chose "Mount now", so
        # phase 2 is about to start; recorded before its first command.
        self._log_marker(ctx, "=== phase boundary: phase 2 starting ===")
        failure = self._run_phase2(ctx, phase2)
        if failure is not None:
            return failure
        self._record_state(ctx, {
            "manual": False, "disk": disk.name,
            "layout": layout_to_dict(disk, layout),
            "plan": [list(cmd) for cmd in plan], "partitioned": True,
            "executed": True,
        })
        # Intentional cross-step write (tasks 15+16): a successful plan
        # execution recreated /mnt/gentoo, so the stage step's cycle
        # guards are lifted (see _clear_stage_guard_flags).
        self._clear_stage_guard_flags(ctx)
        return self._result(
            ctx, returncode=0,
            message="gentoo-install disks: plan executed for "
                    f"/dev/{disk.name} ({len(plan)} commands, partitioning "
                    "and mounts verified).",
            summary=f"Plan executed successfully for /dev/{disk.name} "
                    f"({len(plan)} commands). Partitioning and mounts were "
                    "verified; recorded partitioned: true and "
                    "executed: true in state.")

    def _shell_escape(self, ctx: StepContext) -> None:
        runner.run_shell(suspend=ctx.suspended, dry_run=ctx.dry_run)

    def _subvolume_omission_notice(self, ctx: StepContext) -> bool:
        """Omission notice for a one-side-btrfs layout (task 11, task 14).

        Shown when the user chooses Finalize and exactly one of root/home
        is btrfs (home off counts as non-btrfs): subvolume/snapshot
        support is left out. Returns True for Continue (proceed to the
        plan-and-commands confirmation),
        False for Back (return to the layout editor). Shell escapes
        re-show the notice. Like the other warning screens, Back is the
        pre-selected item.
        """
        info = [SUBVOLUME_OMISSION_NOTICE]
        while True:
            outcome = ctx.ui.show_menu(
                (), "Notice", ["Continue", "Back"], info_lines=info,
                selected=1)
            if outcome.kind == "select" and outcome.index is not None:
                return outcome.index == 0
            if outcome.kind == "shell":
                self._shell_escape(ctx)
                continue
            return False

    def _confirm(self, ctx: StepContext, prompt: str, *, detail: str = "",
                 info_sections: list | None = None) -> bool:
        """Yes/No confirmation (default No); shell escapes re-ask.

        ``detail`` may contain newlines; each line becomes its own
        info line so multi-line summaries (e.g. the layout summary)
        render correctly in both UI backends.

        Round 4 task 8: ``info_sections`` instead renders the screen
        as unboxed left-aligned sections separated by ``--------``
        lines -- the structured look of the intermediate menu -- with
        the Yes/No menu box BELOW all sections. ``prompt`` becomes the
        first line of the first section. When ``info_sections`` is
        given, ``detail`` is ignored.
        """
        if info_sections:
            sections = [list(section) for section in info_sections]
            sections[0] = [prompt] + sections[0]
            info: list[str] = []
        else:
            sections = None
            info = [prompt] + (detail.splitlines() if detail else [])
        while True:
            outcome = ctx.ui.show_menu(
                (), "Confirmation", ["Yes", "No"], info_lines=info,
                info_sections=sections, selected=1)
            if outcome.kind == "select":
                return outcome.index == 0
            if outcome.kind == "shell":
                self._shell_escape(ctx)
                continue
            return False

    # -- manual path ---------------------------------------------------------

    def _manual_flow(self, ctx: StepContext) -> RunResult | None:
        """Shell escape, then ask to mark finished. None = go back."""
        self._shell_escape(ctx)
        if self._confirm(ctx, "Mark this step as finished?",
                         detail="Use this after partitioning/formatting/mounting "
                                "by hand in the shell. Later steps will not "
                                "know the layout you made."):
            self._record_state(ctx, {"manual": True})
            # Intentional cross-step write (tasks 15+16): disks done by
            # hand means a fresh /mnt/gentoo, so the stage step's cycle
            # guards are lifted too (see _clear_stage_guard_flags).
            self._clear_stage_guard_flags(ctx)
            return self._result(
                ctx, returncode=0,
                message="gentoo-install disks: done manually by the user "
                        "(state.data['disks']['manual'] = true).",
                summary="Disks done manually. Recorded manual: true in "
                        "state; no plan was built or executed.")
        return None

    def _nonempty_warning(self, ctx: StepContext, disk: Disk) -> bool:
        """Warning screen for a disk that already has partitions.

        Returns True to Continue to the layout editor, False for
        Back (return to the drive screen). Shell escapes re-show
        the warning.
        """
        info = [
            "Warning! This disk already contains partitions.",
            f"/dev/{disk.name} has {len(disk.partitions)} existing "
            "partition(s). Finalizing the plan will wipe the disk, "
            "repartition it and clear stale signatures with wipefs -a "
            "on every partition device.",
        ]
        while True:
            outcome = ctx.ui.show_menu(
                (), "Warning", ["Continue", "Back"], info_lines=info,
                selected=1)
            if outcome.kind == "select" and outcome.index is not None:
                return outcome.index == 0
            if outcome.kind == "shell":
                self._shell_escape(ctx)
                continue
            return False

    # -- drive selection -----------------------------------------------------

    def _drive_screen(self, ctx: StepContext, disks: list[Disk],
                      error: str | None,
                      preview_notice: str | None = None) -> RunResult:
        """Disk chooser: the step's first SETUP screen (Round 4 task 6).

        No exit-installer option: Back (item or ``b`` key) goes one
        screen back within the step -- and since this is the first
        setup screen, that is the step's START screen, signalled by
        raising :class:`~gentoo_install.wizard.StepBack` (no result
        screen is shown then; this fixes Bug 2, where exiting from
        here landed on a result screen with exit code 1). The quit
        key is ignored and the menu re-shown.
        """
        manual_index = len(disks)
        while True:
            items = [drive_menu_item(d) for d in disks] + [
                "Do it manually", "Shell escape", "Back"]
            info = ["Select a disk to build a layout for (Finalize executes the plan).",
                    "Disks with existing partitions will be wiped by the plan."]
            if preview_notice:
                info.append(preview_notice)
            if ctx.dry_run:
                info.append("[dry-run] 'lsblk -J' is printed, not executed.")
            if error:
                info.append(error)
            if not disks:
                info.append("No disks listed.")
            outcome = ctx.ui.show_menu(
                TITLE_ART, PLAIN_TITLE, items, info_lines=info,
                quit_hint=QUIT_HINT)
            if outcome.kind == "select" and outcome.index is not None:
                if outcome.index < len(disks):
                    chosen = disks[outcome.index]
                    if chosen.has_partitions and not self._nonempty_warning(ctx, chosen):
                        continue  # Back: return to the drive screen
                    result = self._layout_editor(ctx, chosen,
                                                 preview_notice=preview_notice)
                    if result is None:
                        continue  # editor Back: drive screen again
                    return result
                if outcome.index == manual_index:
                    manual = self._manual_flow(ctx)
                    if manual is not None:
                        return manual
                    continue  # declined: back to the drive screen
                if outcome.index == manual_index + 1:
                    self._shell_escape(ctx)
                    continue
                if outcome.index == manual_index + 2:
                    # Back from the first setup screen: the step's
                    # start screen, without a finish screen.
                    raise StepBack
                continue
            if outcome.kind == "shell":
                self._shell_escape(ctx)
                continue
            if outcome.kind == "back":
                raise StepBack  # first setup screen: Back -> start screen
            # quit key: setup screens have no exit path -- re-show.
            continue

    # -- layout editor ---------------------------------------------------------

    def _editor_items(self, disk: Disk, layout: DiskLayout) -> list[str]:
        # Round 4 task 6: the editor is a setup screen -- the last
        # item is Back (one screen back within the step: the drive
        # screen), not an exit-installer option.
        return [
            f"/efi: FAT32, {format_mib(layout.efi.size_mib or 0)}  "
            f"(Enter: size in GiB)",
            f"/boot: ext4, {format_mib(layout.boot.size_mib or 0)}  "
            f"(Enter: size in GiB)",
            ("swap: off (Enter: size / disable)"
             if not layout.swap.enabled else
             f"swap: {format_mib(layout.swap.size_mib or 0)}  "
             f"(Enter: size / disable)"),
            (" /home: off (Enter: enable / size / filesystem)"
             if not layout.home.enabled else
             (f"/home: {layout.home.filesystem}, no size set  "
              f"(Enter: enable / size / filesystem)"
              if layout.home.size_mib is None else
              f"/home: {layout.home.filesystem}, "
              f"{format_mib(layout.home.size_mib)}  "
              f"(Enter: enable / size / filesystem)" )),
            f"/: {layout.root.filesystem}, "
            f"{format_mib(root_size_mib(disk, layout))} (rest of disk, "
            f"Enter: cycle filesystem)",
            f"Encrypt?: {'yes' if layout.encrypt else 'no'}  "
            f"(Enter: toggle; /efi and /boot stay unencrypted)",
            "Finalize (show plan and execute)",
            "Do it manually",
            "Shell escape",
            "Back",
        ]

    def _prompt_size_gib(self, ctx: StepContext, label: str,
                         current_mib: int | None, *, allow_zero: bool = False
                         ) -> tuple[int | None, str | None]:
        """Prompt for a size in GiB. Returns (size_mib, error); (None, None)
        means cancelled/unchanged, (0, None) means disable (allow_zero)."""
        default = str(current_mib // 1024) if current_mib and current_mib % 1024 == 0 else None
        current = format_mib(current_mib) if current_mib is not None else "no size set"
        answer = ctx.ui.prompt(
            f"{label} size in GiB (current: {current}"
            f"{'; 0 disables' if allow_zero else ''}):", default=default)
        if answer is None or answer == "":
            return None, None
        try:
            gib = int(answer)
        except ValueError:
            return None, f"Invalid size {answer!r}: enter a whole number of GiB."
        if gib < 0 or (gib == 0 and not allow_zero):
            return None, (f"Invalid size {gib}: enter at least 1 GiB"
                          + (" or 0 to disable" if allow_zero else "") + ".")
        if gib == 0:
            return 0, None
        return gib * 1024, None

    def _submenu(self, ctx: StepContext, title: str, items: list[str]) -> int | None:
        """Pick a sub-menu option; None on back/quit (shell escapes re-show)."""
        while True:
            outcome = ctx.ui.show_menu((), title, items)
            if outcome.kind == "select":
                return outcome.index
            if outcome.kind == "shell":
                self._shell_escape(ctx)
                continue
            return None

    def _edit_swap(self, ctx: StepContext, layout: DiskLayout,
                   default_swap_mib: int, errors: list[str]) -> list[str]:
        choice = self._submenu(ctx, "Swap", [
            "Set swap size (GiB)… (0 = disable)",
            "Disable swap",
            f"Enable swap with default size ({format_mib(default_swap_mib)})",
            "Cancel",
        ])
        if choice == 0:
            size, error = self._prompt_size_gib(
                ctx, "swap", layout.swap.size_mib, allow_zero=True)
            if error:
                return [error]
            if size == 0:
                layout.swap.enabled = False
            elif size is not None:
                layout.swap.size_mib, layout.swap.enabled = size, True
        elif choice == 1:
            layout.swap.enabled = False
        elif choice == 2:
            layout.swap.size_mib, layout.swap.enabled = default_swap_mib, True
        return errors

    def _edit_home(self, ctx: StepContext, layout: DiskLayout) -> list[str]:
        choice = self._submenu(ctx, "/home", [
            f"{'Disable' if layout.home.enabled else 'Enable'} /home",
            "Set /home size (GiB)…",
            f"Cycle filesystem ({layout.home.filesystem} → "
            f"{_cycle_filesystem(layout.home.filesystem)})",
            "Cancel",
        ])
        if choice == 0:
            if layout.home.enabled:
                layout.home.enabled = False
            else:
                # Enabling requires a size: prompt for it immediately
                # rather than leaving an enabled-but-unsized /home. If
                # the prompt is cancelled or invalid, /home stays
                # enabled with no size set -- the editor shows that
                # state and Finalize validation blocks until a size
                # is set (see validate_layout).
                layout.home.enabled = True
                size, error = self._prompt_size_gib(
                    ctx, "/home", layout.home.size_mib)
                if error:
                    return [error]
                if size is not None:
                    layout.home.size_mib = size
        elif choice == 1:
            size, error = self._prompt_size_gib(
                ctx, "/home", layout.home.size_mib)
            if error:
                return [error]
            if size is not None:
                layout.home.size_mib = size
        elif choice == 2:
            layout.home.filesystem = _cycle_filesystem(layout.home.filesystem)
        return []

    def _layout_editor(self, ctx: StepContext, disk: Disk,
                       preview_notice: str | None = None) -> RunResult | None:
        """Layout editor: a SETUP screen (Round 4 task 6).

        Returns the run result, or ``None`` when the user chose Back
        (item or ``b`` key): one screen back within the step, to the
        drive screen. There is no exit-installer option; the quit key
        is ignored and the menu re-shown.
        """
        layout = default_layout(disk, self._fetch_mem_total_kib(ctx))
        default_swap_mib = layout.swap.size_mib or FALLBACK_SWAP_MIB
        errors: list[str] = []
        selected = 0
        while True:
            items = self._editor_items(disk, layout)
            info = [f"Disk: /dev/{disk.name} ({disk.size_text or format_mib(disk.size_mib)})"
                    + (f" — {disk.model}" if disk.model else ""),
                    "/ gets the remainder; Finalize executes the plan (destructive)."]
            if preview_notice:
                info.append(preview_notice)
            if disk.partitions:
                info.append(f"WARNING: /dev/{disk.name} has {len(disk.partitions)} "
                            f"existing partition(s) — finalizing the plan would wipe it.")
            info.extend(errors)
            outcome = ctx.ui.show_menu(
                TITLE_ART, PLAIN_TITLE, items, info_lines=info, selected=selected,
                quit_hint=QUIT_HINT)
            if outcome.kind == "select" and outcome.index is not None:
                selected = outcome.index
                errors = []
                if outcome.index == 0:
                    size, error = self._prompt_size_gib(
                        ctx, "/efi", layout.efi.size_mib)
                    if error:
                        errors = [error]
                    elif size is not None:
                        layout.efi.size_mib = size
                elif outcome.index == 1:
                    size, error = self._prompt_size_gib(
                        ctx, "/boot", layout.boot.size_mib)
                    if error:
                        errors = [error]
                    elif size is not None:
                        layout.boot.size_mib = size
                elif outcome.index == 2:
                    errors = self._edit_swap(ctx, layout, default_swap_mib, errors)
                elif outcome.index == 3:
                    errors = self._edit_home(ctx, layout)
                elif outcome.index == 4:
                    layout.root.filesystem = _cycle_filesystem(layout.root.filesystem)
                elif outcome.index == 5:
                    layout.encrypt = not layout.encrypt
                elif outcome.index == 6:
                    errors = validate_layout(disk, layout)
                    if errors:
                        continue
                    plan = build_plan(disk, layout)
                    # Round 4 task 11, condition fixed in task 14:
                    # when EXACTLY ONE of root/home is btrfs, the
                    # subvolume-omission notice is shown right before
                    # the plan-and-commands confirmation. Neither side
                    # btrfs (no btrfs support to omit) and both-btrfs
                    # (subvolumes are created) show no notice. Back
                    # returns to the layout editor (no confirmation).
                    if one_side_btrfs(layout):
                        if not self._subvolume_omission_notice(ctx):
                            errors = []  # Back: re-show the editor
                            continue
                    # No plan printing before confirmation: the layout
                    # menu is already the plan, and anything printed
                    # while suspended is overwritten by the TUI redraw.
                    # Finalize is confirmation-only, rendered as three
                    # unboxed sections (Round 4 task 9, building on task
                    # 8's structured look of the intermediate menu): the
                    # layout summary (section 1), the phase 1 command
                    # list (section 2) and the confirmation warning as
                    # its OWN section (section 3); the Yes/No menu box
                    # sits below the sections.
                    phase1, _phase2 = split_plan(plan)
                    summary_lines = layout_summary_lines(disk, layout, phase1)
                    # The header adapts to the layout: no LUKS mention
                    # when encryption is off.
                    if layout.encrypt:
                        header = ("Phase 1 commands (wipe, partition, "
                                  "swap, LUKS format, unencrypted "
                                  "filesystems):")
                    else:
                        header = ("Phase 1 commands (wipe, partition, "
                                  "swap, unencrypted filesystems):")
                    command_lines = command_list_lines(header, phase1)
                    if ctx.dry_run:
                        warning = ("[dry-run] Finalize in dry-run mode "
                                   "executes nothing -- the layout summary "
                                   "and phase 1 commands above are all "
                                   "that is shown; the step will not be "
                                   "marked completed.")
                    else:
                        warning = (f"Confirming WIPES /dev/{disk.name} and "
                                   "executes every command on the real "
                                   "terminal. If encrypting, cryptsetup "
                                   "prompts for the passphrase there "
                                   "(never in the TUI, never stored). A "
                                   "failure stops immediately; retrying "
                                   "re-executes the full plan from the "
                                   "start.")
                    sections = [summary_lines, command_lines, [warning]]
                    if self._confirm(ctx, "Finalize this layout?",
                                     info_sections=sections):
                        if ctx.dry_run:
                            return self._result(
                                ctx, returncode=1,
                                message="gentoo-install disks: [dry-run] "
                                        "layout summary shown, nothing executed.",
                                summary="[dry-run] Finalize showed the "
                                        "layout summary for "
                                        f"/dev/{disk.name} ({len(plan)} "
                                        "commands) only. Nothing was executed "
                                        "and the step was not marked completed.")
                        result = self._execute_plan(ctx, disk, layout, plan)
                        if result.summary and result.summary.startswith(
                                BACK_TO_PARTITIONING_SUMMARY):
                            errors = []  # Back to partitioning: re-show editor
                            continue
                        return result
                    errors = []
                elif outcome.index == 7:
                    manual = self._manual_flow(ctx)
                    if manual is not None:
                        return manual
                elif outcome.index == 8:
                    self._shell_escape(ctx)
                elif outcome.index == 9:
                    # Back: drive screen (within the step).
                    return None
                continue
            if outcome.kind == "shell":
                self._shell_escape(ctx)
                continue
            if outcome.kind == "back":
                return None  # Back: drive screen (within the step)
            # quit key: setup screens have no exit path -- re-show.
            continue

    # -- entry point -----------------------------------------------------------

    def run(self, ctx: StepContext) -> RunResult:
        if ctx.ui is None:
            return self._result(
                ctx, returncode=1,
                message="gentoo-install disks: no UI available for the editor.",
                summary="The disks editor needs a UI; nothing was done.")
        disks, error = self._fetch_disks(ctx)
        return self._drive_screen(ctx, disks, error,
                                  preview_notice=self._preview_notice(ctx))


__all__ = [
    "BACK_TO_PARTITIONING_SUMMARY",
    "BOOT_SIZE_MIB",
    "SUBVOLUME_OMISSION_NOTICE",
    "Disk",
    "DiskLayout",
    "EFI_SIZE_MIB",
    "FILESYSTEMS",
    "LSBLK_CMD",
    "LUKS_FORMAT_ANNOUNCE",
    "LUKS_OPEN_ANNOUNCE",
    "MEMINFO_PATH",
    "MOUNT_POINT",
    "SWAPS_PATH",
    "PartitionInfo",
    "PartitionSpec",
    "DisksStep",
    "both_btrfs",
    "build_plan",
    "one_side_btrfs",
    "command_list_lines",
    "default_layout",
    "is_partition_of_disk",
    "drive_menu_item",
    "fixed_size_mib",
    "format_mib",
    "format_plan",
    "layout_summary_lines",
    "layout_to_dict",
    "parse_lsblk_json",
    "parse_meminfo_kib",
    "parse_mounted_for_disk",
    "parse_mounted_under",
    "parse_parted_partition_count",
    "parse_preflight_unmounts",
    "parse_swaps",
    "parse_size_mib",
    "parted_print_command",
    "partition_device",
    "root_size_mib",
    "split_plan",
    "swap_default_gib",
    "validate_layout",
]
