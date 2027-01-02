import contextlib
import io
import json
import shlex
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

try:
    import curses as _curses
except ImportError:  # pragma: no cover -- mirrors ui.py's guard
    _curses = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gentoo_install import runner  # noqa: E402
from gentoo_install.runner import CaptureResult, RunResult  # noqa: E402
from gentoo_install.state import State  # noqa: E402
from gentoo_install.steps.disks import (  # noqa: E402
    BACK_TO_PARTITIONING_SUMMARY, BOOT_SIZE_MIB, Disk, DisksStep, DiskLayout,
    EFI_SIZE_MIB, LSBLK_CMD, LUKS_FORMAT_ANNOUNCE, LUKS_OPEN_ANNOUNCE,
    SUBVOLUME_OMISSION_NOTICE, PartitionInfo, PartitionSpec, both_btrfs,
    build_plan, command_list_lines, one_side_btrfs,
    default_layout, drive_menu_item, format_plan, is_partition_of_disk,
    layout_summary_lines, parse_lsblk_json,
    parse_meminfo_kib, parse_mounted_for_disk, parse_mounted_under,
    parse_parted_partition_count, parse_preflight_unmounts, parse_swaps,
    parse_size_mib, parted_print_command, partition_device, root_size_mib,
    split_plan, swap_default_gib, validate_layout,
)
from gentoo_install.ui import (  # noqa: E402
    MenuResult, QUIT_HINT, SECTION_SEPARATOR,
)
from gentoo_install.wizard import StepBack, StepContext  # noqa: E402

SEL = lambda i: MenuResult("select", i)  # noqa: E731

LSBLK_JSON = json.dumps({
    "blockdevices": [
        {"name": "sda", "size": "232.9G", "type": "disk",
         "model": "Samsung SSD 870 EVO", "serial": "S64PNM0T123456A",
         "fstype": "", "mountpoint": "",
         "children": [
             {"name": "sda1", "size": "512M", "type": "part",
              "fstype": "vfat", "mountpoint": "/boot/efi"},
             {"name": "sda2", "size": "232.4G", "type": "part",
              "fstype": "ext4", "mountpoint": "/"},
         ]},
        {"name": "nvme0n1", "size": "512G", "type": "disk",
         "model": "WD Blue SN580", "serial": "2345ABCD",
         "children": []},
        {"name": "sdb1", "size": "2G", "type": "part", "fstype": "ext4"},
    ]
})

MEMINFO_16G = (
    "MemTotal:       16384000 kB\n"
    "MemFree:         8000000 kB\n"
    "MemAvailable:   12000000 kB\n"
)
MEMINFO_8G = "MemTotal:        8388608 kB\nMemFree: 1000000 kB\n"
MEMINFO_4G = "MemTotal:        4194304 kB\n"
MEMINFO_12G = "MemTotal:       12582912 kB\n"


def make_disk(**overrides):
    values = dict(name="sda", size_mib=512 * 1024, size_text="512G",
                  model="Test Disk", serial="SN123")
    values.update(overrides)
    return Disk(**values)


def make_ctx(tmp, ui, *, dry_run=False, state=None):
    return StepContext(dry_run=dry_run, log_dir=Path(tmp),
                       suspended=contextlib.nullcontext, ui=ui,
                       state=state if state is not None else State())


def _parted_print(partitions):
    rows = "\n".join(
        f" {i}      {start}   {end}   {size}   {fs}" + (f"   {name}" if name else "")
        for i, (start, end, size, fs, name) in enumerate(partitions, start=1))
    return (
        "Model: ATA VBOX HARDDISK\n"
        "Disk /dev/sda: 512GB\n"
        "Sector size (logical/physical): 512B/512B\n"
        "Partition Table: gpt\n"
        "Disk Flags:\n\n"
        "Number  Start    End      Size     File system  Name       Flags\n"
        + rows + "\n")


PARTED_PRINT_4 = _parted_print([
    ("1049kB", "2100MB", "2097MB", "fat32", "ESP"),
    ("2100MB", "4200MB", "2100MB", "ext4", "/boot"),
    ("4200MB", "12300MB", "8100MB", "linux-swap(v1)", ""),
    ("12300MB", "512GB", "500GB", "xfs", "/"),
])
PARTED_PRINT_5 = _parted_print([
    ("1049kB", "2100MB", "2097MB", "fat32", "ESP"),
    ("2100MB", "4200MB", "2100MB", "ext4", "/boot"),
    ("4200MB", "12300MB", "8100MB", "linux-swap(v1)", ""),
    ("12300MB", "32700MB", "20GiB", "xfs", "/home"),
    ("32700MB", "512GB", "480GB", "xfs", "/"),
])
PARTED_PRINT_3 = _parted_print([
    ("1049kB", "2100MB", "2097MB", "fat32", "ESP"),
    ("2100MB", "4200MB", "2100MB", "ext4", "/boot"),
    ("4200MB", "512GB", "500GB", "xfs", "/"),
])


class FakeDisksRunner:
    """Recording stand-in for runner.run_command / runner.capture_command.

    No real subprocess is ever spawned: run outcomes come from
    ``run_rc`` (default 0), capture outcomes from the parted/mapper/
    mountpoint fixtures. ``events`` preserves the interleaving of
    runs and captures so tests can assert stage ordering.
    """

    def __init__(self, *, run_rc=None, parted_text=PARTED_PRINT_4,
                 mapper_rc=None, mountpoint_rc=None, capture_rc=None,
                 mount_text="", swaps_text="", initial_mappers=()):
        self.run_rc = {tuple(k): v for k, v in (run_rc or {}).items()}
        self.capture_rc = {tuple(k): v for k, v in (capture_rc or {}).items()}
        self.mapper_rc = dict(mapper_rc or {})
        self.mountpoint_rc = dict(mountpoint_rc or {})
        self.parted_text = parted_text
        self.mount_text = mount_text
        # Fixture text served via DisksStep(swaps_reader=...), not via
        # capture_command: pre-flight reads /proc/swaps directly.
        self.swaps_text = swaps_text
        # Mappers considered open: pre-seeded for pre-flight tests,
        # then luksOpen/close run_commands update this set so the
        # post-luksOpen `test -e` verification sees the right state.
        self._open_mappers = set(initial_mappers)
        self.events = []
        self.announces = []  # (command, announce) per run_command call
        self.log_paths = []  # step log path per run_command/capture_command

    def _log(self, kwargs):
        """The step log path this call was given (recorded for tests)."""
        path = Path(kwargs["log_path"])
        self.log_paths.append(path)
        return path

    def run_command(self, argv, **kwargs):
        command = list(argv)
        self.events.append(("run", command))
        self.announces.append((command, kwargs.get("announce")))
        if command[:2] == ["cryptsetup", "luksOpen"] and len(command) >= 4:
            self._open_mappers.add(command[3])
        elif command[:2] == ["cryptsetup", "close"] and len(command) >= 3:
            self._open_mappers.discard(command[2])
        return RunResult(command=command,
                         returncode=self.run_rc.get(tuple(command), 0),
                         log_path=self._log(kwargs),
                         dry_run=kwargs.get("dry_run", False))

    def capture_command(self, argv, **kwargs):
        command = list(argv)
        self.events.append(("capture", command))
        rc = self.capture_rc.get(tuple(command), 0)
        stdout = ""
        if command == ["mount"]:
            stdout = self.mount_text if rc == 0 else ""
        elif command[0] == "parted" and "print" in command:
            stdout = self.parted_text if rc == 0 else ""
        elif command[0] == "test" and command[1] == "-e" and len(command) >= 3:
            if command[2] in self.mapper_rc:
                rc = self.mapper_rc[command[2]]
            elif tuple(command) not in self.capture_rc:
                name = command[2].rsplit("/", 1)[-1]
                rc = 0 if name in self._open_mappers else 1
        elif command[0] == "mountpoint" and len(command) >= 3:
            rc = self.mountpoint_rc.get(command[2], rc)
        return CaptureResult(command=command, returncode=rc, stdout=stdout,
                             stderr="", log_path=self._log(kwargs),
                             dry_run=kwargs.get("dry_run", False))

    @property
    def run_calls(self):
        return [cmd for kind, cmd in self.events if kind == "run"]

    @property
    def capture_calls(self):
        return [cmd for kind, cmd in self.events if kind == "capture"]


class FakeDisksUI:
    """Plays back queued menu outcomes and prompt answers; records visits."""

    def __init__(self, menus, prompts=()):
        self._menus = list(menus)
        self._prompts = list(prompts)
        self.menus_seen = []   # (plain_title, items, info_lines, selected)
        self.prompts_seen = []

    @contextlib.contextmanager
    def suspended(self):
        yield

    def show_menu(self, art_lines, plain_title, items, **kwargs):
        # Entry: (plain_title, items, info_lines, selected, info_sections,
        # quit_hint) -- the last two added by Round 4 task 7.
        self.menus_seen.append((plain_title, list(items),
                                list(kwargs.get("info_lines", ())),
                                kwargs.get("selected", 0),
                                [list(section)
                                 for section in (kwargs.get("info_sections")
                                                or ())],
                                kwargs.get("quit_hint")))
        return self._menus.pop(0)

    def prompt(self, text, *, default=None):
        self.prompts_seen.append((text, default))
        if not self._prompts:
            raise AssertionError("unexpected prompt: " + text)
        return self._prompts.pop(0)

    def close(self):
        pass


def sections_text(entry):
    """Join every line of a FakeDisksUI recording's info sections.

    ``entry`` is one ``ui.menus_seen`` tuple; index 4 is the recorded
    ``info_sections``. Round 4 task 8: screens rendered as sections
    pass no flat ``info_lines``, so assertions read the sections.
    """
    return "\n".join(line for section in entry[4] for line in section)


class FakeKeysStdscr:
    """Minimal stdscr stand-in: records addstr calls, replays queued keys.

    Mirrors tests.test_ui's FakeStdscr + its getch key queue, kept local
    so this test module stays independent of other test modules.
    """

    def __init__(self, rows, cols, keys=()):
        self._rows, self._cols = rows, cols
        self._keys = list(keys)
        self.calls = []  # (y, x, text, attr)

    def getmaxyx(self):
        return (self._rows, self._cols)

    def erase(self):
        pass

    def refresh(self):
        pass

    def addstr(self, y, x, text, attr=0):
        self.calls.append((y, x, text, attr))

    def getch(self):
        if not self._keys:
            raise AssertionError("no more queued keys")
        return self._keys.pop(0)


class TestParseSizeMib(unittest.TestCase):

    def test_human_suffixes(self):
        self.assertEqual(parse_size_mib("2G"), 2048)
        self.assertEqual(parse_size_mib("512M"), 512)
        self.assertEqual(parse_size_mib("1024K"), 1)
        self.assertEqual(parse_size_mib("1.0T"), 1024 * 1024)
        self.assertEqual(parse_size_mib("232.9G"), 238490)

    def test_plain_numbers_are_bytes(self):
        self.assertEqual(parse_size_mib(512 * 1024**2), 512)
        self.assertEqual(parse_size_mib(0), 0)

    def test_invalid_raises(self):
        with self.assertRaises(ValueError):
            parse_size_mib("lots")


class TestParseLsblkJson(unittest.TestCase):
    def test_whole_disks_only_with_partitions(self):
        disks = parse_lsblk_json(LSBLK_JSON)
        self.assertEqual([d.name for d in disks], ["sda", "nvme0n1"])
        sda, nvme = disks
        self.assertEqual((sda.model, sda.serial), ("Samsung SSD 870 EVO", "S64PNM0T123456A"))
        self.assertEqual(sda.size_mib, 238490)
        self.assertTrue(sda.has_partitions)
        self.assertEqual([p.name for p in sda.partitions], ["sda1", "sda2"])
        self.assertEqual(sda.partitions[0].fstype, "vfat")
        self.assertEqual(nvme.partitions, ())
        self.assertFalse(nvme.has_partitions)

    def test_empty_blockdevices(self):
        self.assertEqual(parse_lsblk_json('{"blockdevices": []}'), [])

    def test_malformed_json_raises(self):
        with self.assertRaises(ValueError):
            parse_lsblk_json("not json")
        with self.assertRaises(ValueError):
            parse_lsblk_json('{"devices": []}')

    def test_drive_menu_item_warns_about_partitions(self):
        item = drive_menu_item(parse_lsblk_json(LSBLK_JSON)[0])
        self.assertIn("/dev/sda", item)
        self.assertIn("Samsung SSD 870 EVO", item)
        self.assertIn("2 existing partitions", item)
        self.assertNotIn("existing partition", drive_menu_item(make_disk()))


class TestMeminfoAndSwapRule(unittest.TestCase):
    def test_parse_memtotal(self):
        self.assertEqual(parse_meminfo_kib(MEMINFO_16G), 16384000)
        self.assertEqual(parse_meminfo_kib(MEMINFO_8G), 8388608)

    def test_missing_memtotal_raises(self):
        with self.assertRaises(ValueError):
            parse_meminfo_kib("MemFree: 1 kB\n")

    def test_swap_rule_boundaries(self):
        self.assertEqual(swap_default_gib(4 * 1024 * 1024), 4)   # <= 8 GiB: RAM
        self.assertEqual(swap_default_gib(8 * 1024 * 1024), 8)   # boundary: RAM
        self.assertEqual(swap_default_gib(12 * 1024 * 1024), 6)  # > 8 GiB: half
        self.assertEqual(swap_default_gib(16 * 1024 * 1024), 8)
        self.assertEqual(swap_default_gib(32 * 1024 * 1024), 16)

    def test_default_layout_uses_ram_and_defaults(self):
        layout = default_layout(make_disk(), parse_meminfo_kib(MEMINFO_16G))
        self.assertEqual((layout.efi.filesystem, layout.efi.size_mib), ("vfat", EFI_SIZE_MIB))
        self.assertEqual((layout.boot.filesystem, layout.boot.size_mib), ("ext4", BOOT_SIZE_MIB))
        self.assertEqual(layout.swap.size_mib, 8 * 1024)
        self.assertTrue(layout.swap.enabled)
        self.assertFalse(layout.home.enabled)
        self.assertIsNone(layout.home.size_mib)
        self.assertEqual(layout.root.filesystem, "xfs")
        self.assertFalse(layout.encrypt)

    def test_default_layout_without_ram_uses_fallback(self):
        self.assertEqual(default_layout(make_disk(), None).swap.size_mib, 4096)


class TestValidation(unittest.TestCase):
    def test_valid_default(self):
        disk = make_disk()
        self.assertEqual(validate_layout(disk, default_layout(disk, None)), [])

    def test_home_enabled_needs_size(self):
        disk = make_disk()
        layout = default_layout(disk, None)
        layout.home.enabled = True
        self.assertTrue(any("/home needs a size" in e for e in
                            validate_layout(disk, layout)))
        layout.home.size_mib = 20 * 1024
        self.assertEqual(validate_layout(disk, layout), [])

    def test_sizes_must_fit_disk(self):
        disk = make_disk(size_mib=4 * 1024)
        layout = default_layout(disk, None)
        layout.swap.size_mib = 3 * 1024  # 2 + 2 + 3 > 4
        self.assertTrue(any("do not fit" in e for e in validate_layout(disk, layout)))

    def test_root_needs_at_least_1gib(self):
        disk = make_disk(size_mib=5 * 1024)
        layout = default_layout(disk, None)  # 2 + 2 + fallback 4 GiB swap
        errors = validate_layout(disk, layout)
        self.assertTrue(any("/" in e and "at least 1 GiB" in e for e in errors))

    def test_root_is_remainder(self):
        disk = make_disk(size_mib=100 * 1024)
        layout = default_layout(disk, None)  # 2 + 2 + 4 fallback swap
        self.assertEqual(root_size_mib(disk, layout), 92 * 1024)

    def test_bad_filesystems_rejected(self):
        disk = make_disk()
        layout = default_layout(disk, None)
        layout.root.filesystem = "ntfs"
        self.assertTrue(any("filesystem" in e for e in validate_layout(disk, layout)))


class TestPlanBuilder(unittest.TestCase):
    def test_partition_device_suffixes(self):
        self.assertEqual(partition_device("sda", 3), "/dev/sda3")
        self.assertEqual(partition_device("nvme0n1", 3), "/dev/nvme0n1p3")
        self.assertEqual(partition_device("mmcblk0", 1), "/dev/mmcblk0p1")

    def _plan(self, *, encrypt=False, swap=True, home=False, root_fs="xfs",
              disk=None):
        disk = disk or make_disk()
        layout = default_layout(disk, parse_meminfo_kib(MEMINFO_16G))
        layout.encrypt = encrypt
        layout.swap.enabled = swap
        layout.root.filesystem = root_fs
        if home:
            layout.home.enabled, layout.home.size_mib = True, 20 * 1024
            layout.home.filesystem = "btrfs"
        return disk, layout, build_plan(disk, layout)

    def test_invalid_layout_raises(self):
        disk = make_disk(size_mib=3 * 1024)
        with self.assertRaises(ValueError):
            build_plan(disk, default_layout(disk, None))

    def test_plain_plan_order_and_commands(self):
        _disk, _layout, plan = self._plan()
        self.assertEqual(plan[0], ["wipefs", "-a", "/dev/sda"])
        self.assertEqual(plan[1], ["parted", "-s", "-a", "optimal",
                                   "/dev/sda", "mklabel", "gpt"])
        mkparts = [c for c in plan if c[5:6] == ["mkpart"]]
        self.assertEqual([(c[6], c[7], c[8], c[9]) for c in mkparts],
                         [("ESP", "fat32", "1MiB", "2049MiB"),
                          ("/boot", "ext4", "2049MiB", "4097MiB"),
                          ("swap", "linux-swap(v1)", "4097MiB", "12289MiB"),
                          ("/", "xfs", "12289MiB", "100%")])
        self.assertIn(["parted", "-s", "-a", "optimal", "/dev/sda",
                       "set", "1", "esp", "on"], plan)
        # Swap activated before filesystems/mounting.
        self.assertLess(plan.index(["mkswap", "/dev/sda3"]),
                        plan.index(["swapon", "/dev/sda3"]))
        self.assertLess(plan.index(["swapon", "/dev/sda3"]),
                        plan.index(["mkfs.vfat", "-F", "32", "/dev/sda1"]))
        self.assertIn(["mkfs.ext4", "-T", "small", "/dev/sda2"], plan)
        self.assertIn(["mkfs.xfs", "/dev/sda4"], plan)
        # Root mounted first, subdirs created, then the rest.
        self.assertEqual(plan[-5:], [
            ["mkdir", "-p", "/mnt/gentoo"],
            ["mount", "/dev/sda4", "/mnt/gentoo"],
            ["mkdir", "-p", "/mnt/gentoo/efi", "/mnt/gentoo/boot"],
            ["mount", "/dev/sda1", "/mnt/gentoo/efi"],
            ["mount", "/dev/sda2", "/mnt/gentoo/boot"],
        ])

    def test_swap_none_omits_swap_commands(self):
        _disk, _layout, plan = self._plan(swap=False)
        flat = " ".join(" ".join(c) for c in plan)
        self.assertNotIn("mkswap", flat)
        self.assertNotIn("swapon", flat)
        self.assertNotIn("linux-swap", flat)

    def test_home_off_and_on(self):
        _d, _l, off = self._plan(home=False)
        self.assertNotIn("/mnt/gentoo/home", " ".join(" ".join(c) for c in off))
        _d, _l, on = self._plan(home=True)
        self.assertIn(["mkfs.btrfs", "/dev/sda4"], on)
        self.assertIn(["mount", "/dev/sda4", "/mnt/gentoo/home"], on)
        self.assertIn(["mkdir", "-p", "/mnt/gentoo/efi", "/mnt/gentoo/boot",
                       "/mnt/gentoo/home"], on)
        # home partition precedes root in the table
        self.assertLess(on.index(["mkfs.btrfs", "/dev/sda4"]),
                        on.index(["mkfs.xfs", "/dev/sda5"]))

    def test_encrypt_loads_dm_crypt_before_first_luksFormat(self):
        _disk, _layout, plan = self._plan(encrypt=True)
        self.assertEqual(plan.count(["modprobe", "dm_crypt"]), 1)
        self.assertLess(plan.index(["modprobe", "dm_crypt"]),
                        plan.index(["cryptsetup", "luksFormat", "/dev/sda4"]))
        _disk, _layout, plain = self._plan(encrypt=False)
        self.assertNotIn(["modprobe", "dm_crypt"], plain)

    def test_encrypt_uses_luks_and_mapper_devices(self):
        _disk, _layout, plan = self._plan(encrypt=True, home=True)
        self.assertIn(["cryptsetup", "luksFormat", "/dev/sda4"], plan)
        self.assertIn(["cryptsetup", "luksOpen", "/dev/sda4", "home"], plan)
        self.assertIn(["mkfs.btrfs", "/dev/mapper/home"], plan)
        self.assertIn(["cryptsetup", "luksFormat", "/dev/sda5"], plan)
        self.assertIn(["cryptsetup", "luksOpen", "/dev/sda5", "root"], plan)
        self.assertIn(["mkfs.xfs", "/dev/mapper/root"], plan)
        self.assertIn(["mount", "/dev/mapper/root", "/mnt/gentoo"], plan)
        self.assertIn(["mount", "/dev/mapper/home", "/mnt/gentoo/home"], plan)
        # /efi and /boot stay unencrypted.
        self.assertIn(["mkfs.vfat", "-F", "32", "/dev/sda1"], plan)
        self.assertIn(["mkfs.ext4", "-T", "small", "/dev/sda2"], plan)
        self.assertNotIn("/dev/mapper/efi", " ".join(" ".join(c) for c in plan))

    def test_encrypt_without_home_encrypts_root_only(self):
        _disk, _layout, plan = self._plan(encrypt=True, home=False)
        self.assertNotIn("mapper/home", " ".join(" ".join(c) for c in plan))
        self.assertIn(["cryptsetup", "luksOpen", "/dev/sda4", "root"], plan)

    def test_format_plan_numbers_commands_and_marks_execution(self):
        disk, layout, plan = self._plan()
        lines = format_plan(disk, layout, plan)
        self.assertIn("execute", lines[0])
        self.assertNotIn("preview", lines[0])
        self.assertEqual(len(lines), len(plan) + 3)
        self.assertTrue(lines[3].startswith("1. wipefs -a /dev/sda"))


class TestDisksStepFetching(unittest.TestCase):
    def test_default_fetch_parses_capture_fixture(self):
        step = DisksStep()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(
                    runner, "capture_command",
                    return_value=CaptureResult(command=list(LSBLK_CMD), returncode=0,
                                               stdout=LSBLK_JSON, stderr="",
                                               log_path=Path(tmp) / "lsblk.log")) as cap:
            disks, error = step._fetch_disks(make_ctx(tmp, FakeDisksUI([])))
        cap.assert_called_once()
        self.assertEqual(list(cap.call_args.args[0]), list(LSBLK_CMD))
        self.assertIsNone(error)
        self.assertEqual([d.name for d in disks], ["sda", "nvme0n1"])

    def test_fetch_error_on_nonzero_capture(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(
                    runner, "capture_command",
                    return_value=CaptureResult(command=list(LSBLK_CMD), returncode=1,
                                               stdout="", stderr="boom",
                                               log_path=Path(tmp) / "x.log")):
            disks, error = DisksStep()._fetch_disks(make_ctx(tmp, FakeDisksUI([])))
        self.assertEqual(disks, [])
        self.assertIn("exited with 1", error)

    def test_dry_run_fetch_shows_dry_run_notice_not_parse_error(self):
        # Dry-run capture returns empty stdout with rc 0 by design;
        # that must not surface as a 'Could not parse lsblk' error.
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(
                    runner, "capture_command",
                    return_value=CaptureResult(command=list(LSBLK_CMD), returncode=0,
                                               stdout="", stderr="",
                                               log_path=Path(tmp) / "lsblk.log",
                                               dry_run=True)) as cap:
            disks, error = DisksStep()._fetch_disks(make_ctx(tmp, FakeDisksUI([]),
                                                            dry_run=True))
        cap.assert_called_once()
        self.assertTrue(cap.call_args.kwargs["dry_run"])
        self.assertEqual(disks, [])
        self.assertIsNotNone(error)
        self.assertIn("dry-run", error.lower())
        self.assertIn("no disks", error.lower())
        self.assertNotIn("Could not parse", error)

    def test_dry_run_drive_screen_shows_notice_and_no_disks(self):
        # Round 4 task 6: the drive screen is a setup screen -- Back
        # (index 2 with no disks) raises StepBack to the step start
        # screen; no result screen (Bug 2 fix).
        ui = FakeDisksUI([SEL(2)])  # no disks: Back is index 2
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(
                    runner, "capture_command",
                    return_value=CaptureResult(command=list(LSBLK_CMD), returncode=0,
                                               stdout="", stderr="",
                                               log_path=Path(tmp) / "lsblk.log",
                                               dry_run=True)):
            with self.assertRaises(StepBack):
                DisksStep().run(make_ctx(tmp, ui, dry_run=True))
        info = ui.menus_seen[0][2]
        self.assertTrue(any("dry-run" in line and "no disks" in line.lower()
                            for line in info), info)
        self.assertTrue(any("No disks listed." in line for line in info))
        self.assertFalse(any("Could not parse" in line for line in info))

    def test_no_ui_fails_without_crashing(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = StepContext(dry_run=True, log_dir=Path(tmp),
                              suspended=contextlib.nullcontext)
            result = DisksStep().run(ctx)
        self.assertEqual(result.returncode, 1)


class TestEditorInteractions(unittest.TestCase):
    def _step(self, swaps_reader=None):
        return DisksStep(
            disk_fetcher=lambda ctx: [make_disk()],
            meminfo_reader=lambda: MEMINFO_16G,
            swaps_reader=swaps_reader if swaps_reader is not None else (lambda: ""))

    def _run_with_fake(self, ui, *, state=None, fake=None, dry_run=False,
                       swaps_reader=None):
        """Run the step with a recording fake runner; return (result, fake, stdout)."""
        fake = fake if fake is not None else FakeDisksRunner()
        if swaps_reader is None:
            swaps_reader = lambda: fake.swaps_text
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(runner, "capture_command", fake.capture_command), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            result = self._step(swaps_reader=swaps_reader).run(
                make_ctx(tmp, ui, state=state if state is not None else State(),
                         dry_run=dry_run))
        return result, fake, buf.getvalue()

    def test_finalize_confirmed_executes_plan_and_records_executed(self):
        # Drive: pick sda. Editor: Finalize (6). Confirm: Yes.
        # Intermediate menu: Mount now (0). No notice screen: the
        # default layout has no btrfs at all (Round 4 task 14).
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        state = State()
        with unittest.mock.patch.object(runner.subprocess, "run") as sub_run, \
                unittest.mock.patch.object(runner.subprocess, "Popen") as popen:
            result, fake, printed = self._run_with_fake(ui, state=state)
        sub_run.assert_not_called()  # all execution went through the fake
        popen.assert_not_called()
        self.assertEqual(result.returncode, 0)
        self.assertIn("executed", result.summary.lower())
        self.assertIn("verified", result.summary.lower())
        # No numbered plan is printed before confirmation any more.
        self.assertNotIn("1. wipefs", printed)
        # The confirmation carries the layout summary as an unboxed
        # section (Round 4 task 8), not flat info lines.
        confirm_info = sections_text(ui.menus_seen[2])
        for expected in ("Disk: /dev/sda", "/efi:", "/boot:", "swap:",
                         "/home:", "/:", "Encrypt?", "Commands:", "WIPES"):
            self.assertIn(expected, confirm_info, confirm_info)
        recorded = state.data["disks"]
        self.assertFalse(recorded["manual"])
        self.assertTrue(recorded["partitioned"])
        self.assertTrue(recorded["executed"])
        self.assertEqual(recorded["disk"], "sda")
        self.assertEqual(recorded["plan"][0], ["wipefs", "-a", "/dev/sda"])
        self.assertEqual(recorded["layout"]["root"]["size_mib"],
                         512 * 1024 - (2048 + 2048 + 8 * 1024))
        self.assertEqual(ui.menus_seen[0][1][0], drive_menu_item(make_disk()))
        # The fake ran exactly the recorded plan, in order.
        self.assertEqual(fake.run_calls, recorded["plan"])

    def test_cycle_root_filesystem_and_efi_size_then_finalize(self):
        # Editor: cycle / (4), set /efi size (0) -> prompt "4", Finalize, Yes, Mount now.
        ui = FakeDisksUI([SEL(0), SEL(4), SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)], prompts=["4"])
        state = State()
        result, _fake, _printed = self._run_with_fake(ui, state=state)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(state.data["disks"]["layout"]["root"]["filesystem"], "btrfs")
        self.assertEqual(state.data["disks"]["layout"]["efi"]["size_mib"], 4096)
        self.assertIn(["mkfs.btrfs", "/dev/sda4"], state.data["disks"]["plan"])

    def test_invalid_size_keeps_value_and_shows_error(self):
        # Set /efi to "bogus" (error shown on redraw), then Back:
        # editor Back -> drive screen -> Back -> StepBack (Round 4
        # task 6: setup screens have no exit path -- Bug 2 fix).
        ui = FakeDisksUI([SEL(0), SEL(0), SEL(9), SEL(3)], prompts=["bogus"])
        with tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(StepBack):
                self._step().run(make_ctx(tmp, ui))
        # drive, editor, redrawn editor, drive again
        self.assertEqual(len(ui.menus_seen), 4)
        self.assertTrue(any("Invalid size" in line for line in ui.menus_seen[2][2]))

    def test_finalize_declined_stays_in_editor(self):
        # Finalize -> confirmation No, then Back: editor -> drive ->
        # StepBack. No notice screen: the default layout has no btrfs
        # at all (Round 4 task 14).
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(1), SEL(9), SEL(3)])
        with tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(StepBack):
                self._step().run(make_ctx(tmp, ui))
        # drive, editor, confirm, editor, drive again
        self.assertEqual(len(ui.menus_seen), 5)

    def test_swap_disable_via_submenu(self):
        # Swap submenu (2) -> Disable (1), Finalize, Yes, Mount now.
        ui = FakeDisksUI([SEL(0), SEL(2), SEL(1), SEL(6), SEL(0), SEL(0), SEL(0)])
        state = State()
        # 3 partitions without swap (ESP, /boot, /): serve a 3-row fixture.
        result, fake, _printed = self._run_with_fake(
            ui, state=state, fake=FakeDisksRunner(parted_text=PARTED_PRINT_3))
        self.assertEqual(result.returncode, 0)
        self.assertFalse(state.data["disks"]["layout"]["swap"]["enabled"])
        self.assertFalse(any("mkswap" in " ".join(c)
                             for c in state.data["disks"]["plan"]))

    def test_enable_home_prompts_for_size_immediately(self):
        # Editor: /home (3) -> Enable (0) -> prompt "20", Finalize, Yes, Mount now.
        ui = FakeDisksUI([SEL(0), SEL(3), SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)], prompts=["20"])
        state = State()
        # /home enabled adds a 5th partition; serve a 5-row fixture.
        result, _fake, _printed = self._run_with_fake(
            ui, state=state, fake=FakeDisksRunner(parted_text=PARTED_PRINT_5))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(ui.prompts_seen), 1)
        self.assertIn("/home size", ui.prompts_seen[0][0])
        self.assertIn("no size set", ui.prompts_seen[0][0])
        home = state.data["disks"]["layout"]["home"]
        self.assertTrue(home["enabled"])
        self.assertEqual(home["size_mib"], 20 * 1024)
        self.assertIn(["mkfs.xfs", "/dev/sda4"],
                      state.data["disks"]["plan"])

    def test_enable_home_cancelled_shows_no_size_set_and_finalize_blocks(self):
        # Editor: /home (3) -> Enable (0) -> prompt cancelled (None),
        # then Finalize (6) is blocked by validation, then Back (9) ->
        # drive screen -> Back -> StepBack (Round 4 task 6).
        ui = FakeDisksUI([SEL(0), SEL(3), SEL(0), SEL(6), SEL(9), SEL(3)],
                         prompts=[None])
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(StepBack):
                self._step().run(make_ctx(tmp, ui, state=state))
        self.assertNotIn("disks", state.data)
        # Redrawn editor (menus_seen[3]) shows the no-size state, not 0 MiB.
        home_row = [item for item in ui.menus_seen[3][1]
                    if item.startswith("/home:")][0]
        self.assertIn("no size set", home_row)
        self.assertNotIn("0 MiB", home_row)
        # Finalize redraw (menus_seen[4]) carries the validation error.
        self.assertTrue(any("/home needs a size" in line
                            for line in ui.menus_seen[4][2]), ui.menus_seen[4][2])

    def test_editor_item_shows_no_size_set_for_unsized_enabled_home(self):
        layout = DiskLayout(home=PartitionSpec("xfs", None, enabled=True))
        items = self._step()._editor_items(make_disk(), layout)
        home_row = [item for item in items if item.startswith("/home:")][0]
        self.assertIn("no size set", home_row)
        self.assertNotIn("0 MiB", home_row)

    def test_editor_shell_escape_stays_in_editor(self):
        # Shell escape row (8), then Back (9) -> drive -> Back -> StepBack.
        ui = FakeDisksUI([SEL(0), SEL(8), SEL(9), SEL(3)])
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_shell", return_value=0) as shell:
            with self.assertRaises(StepBack):
                self._step().run(make_ctx(tmp, ui))
        shell.assert_called_once()

    def test_partition_warning_shown_for_disk_with_partitions(self):
        # Drive: pick sda (0) -> dedicated warning screen: Continue (0)
        # -> editor -> Back (9) -> drive -> Back -> StepBack. The
        # warning screen comes first.
        step = DisksStep(disk_fetcher=lambda ctx: [
            make_disk(partitions=(PartitionInfo("sda1", 512, "512M", "vfat"),))],
            meminfo_reader=lambda: MEMINFO_16G)
        ui = FakeDisksUI([SEL(0), SEL(0), SEL(9), SEL(3)])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(StepBack):
                step.run(make_ctx(tmp, ui))
        self.assertEqual(ui.menus_seen[1][1], ["Continue", "Back"])
        self.assertIn("Warning! This disk already contains partitions.",
                      ui.menus_seen[1][2])
        editor_info = ui.menus_seen[2][2]
        self.assertTrue(any("WARNING" in line and "existing partition"
                            in line for line in editor_info))

    def test_nonempty_warning_back_returns_to_drive_screen(self):
        # Drive: pick sda (0) -> warning: Back (1) -> drive screen again
        # -> Back (3, with one disk) -> StepBack (Round 4 task 6).
        step = DisksStep(disk_fetcher=lambda ctx: [
            make_disk(partitions=(PartitionInfo("sda1", 512, "512M", "vfat"),))],
            meminfo_reader=lambda: MEMINFO_16G)
        ui = FakeDisksUI([SEL(0), SEL(1), SEL(3)])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(StepBack):
                step.run(make_ctx(tmp, ui))
        self.assertEqual(len(ui.menus_seen), 3)  # drive, warning, drive again
        self.assertEqual(ui.menus_seen[1][1], ["Continue", "Back"])


class TestEditorViaRealPlainTextUI(unittest.TestCase):
    def test_drive_to_finalize_through_plain_text_ui(self):
        # Drive: "1"; editor: "7" (Finalize); confirmation: "1" (Yes);
        # intermediate menu: "1" (Mount now). No notice screen: the
        # default layout has no btrfs at all (Round 4 task 14).
        answers = iter(["1", "7", "1", "1"])
        from gentoo_install.ui import PlainTextUI
        ui = PlainTextUI(input_func=lambda _prompt: next(answers),
                         print_func=lambda *a, **k: None,
                         size_func=lambda: (24, 80))
        fake = FakeDisksRunner()
        step = DisksStep(disk_fetcher=lambda ctx: [make_disk()],
                         meminfo_reader=lambda: MEMINFO_16G,
                         swaps_reader=lambda: fake.swaps_text)
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(runner, "capture_command", fake.capture_command), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            result = step.run(make_ctx(tmp, ui, state=state))
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("1. wipefs -a /dev/sda", buf.getvalue())
        self.assertEqual(state.data["disks"]["disk"], "sda")
        self.assertTrue(state.data["disks"]["partitioned"])
        self.assertTrue(state.data["disks"]["executed"])

    def test_finalize_confirmation_rendered_as_sections_with_box_below(self):
        # Round 4 task 9 (plain backend): through the real plain-text
        # backend, the confirmation shows the three sections left-
        # aligned and separated by -------- lines (the warning is its
        # own section), with the Yes/No menu box BELOW all sections --
        # the intermediate screen's look.
        from gentoo_install.ui import PLAIN_FOOTER_HINT, PlainTextUI
        # drive, Finalize, Yes, Mount (no notice screen: zero-btrfs
        # layout, Round 4 task 14)
        answers = iter(["1", "7", "1", "1"])
        buf = io.StringIO()
        ui = PlainTextUI(input_func=lambda _prompt: next(answers),
                         print_func=lambda *a, **k: print(*a, file=buf),
                         size_func=lambda: (40, 80))
        fake = FakeDisksRunner()
        step = DisksStep(disk_fetcher=lambda ctx: [make_disk()],
                         meminfo_reader=lambda: MEMINFO_16G,
                         swaps_reader=lambda: fake.swaps_text)
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(runner, "capture_command", fake.capture_command):
            result = step.run(make_ctx(tmp, ui, state=state))
        self.assertEqual(result.returncode, 0)
        lines = buf.getvalue().splitlines()
        footers = [i for i, ln in enumerate(lines)
                   if ln == PLAIN_FOOTER_HINT]
        # Screens: drive, editor, confirmation, intermediate (no notice
        # screen for a zero-btrfs layout -- Round 4 task 14).
        self.assertGreaterEqual(len(footers), 3)
        confirm = lines[footers[1] + 1:footers[2]]
        # The confirmation content: prompt + summary, separator, phase
        # 1 commands, separator, warning, separator, then the menu box.
        self.assertIn("Finalize this layout?", confirm)
        self.assertEqual(confirm.count(SECTION_SEPARATOR), 3)
        plan = build_plan(make_disk(),
                          default_layout(make_disk(),
                                         parse_meminfo_kib(MEMINFO_16G)))
        phase1, phase2 = split_plan(plan)
        self.assertIn(f"Commands: {len(phase1)}", confirm)  # wrapped: unindented
        self.assertNotIn(f"Commands: {len(phase1) + len(phase2)}", confirm)
        i_disk = confirm.index("Disk: /dev/sda (512G)")
        i_sep1 = confirm.index(SECTION_SEPARATOR)
        i_header = confirm.index("Phase 1 commands (wipe, partition, swap, "
                                 "unencrypted filesystems):")
        i_first = confirm.index(f"1. {shlex.join(phase1[0])}")
        seps = [i for i, ln in enumerate(confirm) if ln == SECTION_SEPARATOR]
        self.assertEqual(seps, sorted(seps))
        self.assertLess(i_disk, seps[0])
        self.assertLess(seps[0], i_header)
        self.assertLess(i_header, i_first)
        self.assertLess(i_first, seps[1])
        # The warning is its own section, between the 2nd and 3rd
        # separators (Round 4 task 9).
        i_warn = next(i for i, ln in enumerate(confirm)
                      if ln.startswith("Confirming WIPES"))
        self.assertLess(seps[1], i_warn)
        self.assertLess(i_warn, seps[2])
        # The Yes/No box sits below all sections.
        i_box = next(i for i, ln in enumerate(confirm) if ln.startswith("╔"))
        self.assertLess(seps[2], i_box)
        # Left-aligned sections: every rendered content line sits at the
        # common left margin (the word-safe wrapping drops indentation).
        content = [ln for ln in confirm
                   if ln and not ln.startswith(("╔", "║", "╚"))
                   and ln != PLAIN_FOOTER_HINT and ln != "Confirmation"]
        self.assertTrue(content)
        for ln in content:
            self.assertEqual(ln, ln.lstrip())
        # No LUKS mention with encryption off (task 8 header fix).
        self.assertNotIn("luks", "\n".join(confirm).lower())
        self.assertNotIn("unlock", "\n".join(confirm).lower())


@unittest.skipIf(_curses is None, "curses is not available")
class TestFinalizeConfirmationCursesRendering(unittest.TestCase):
    def test_sections_separated_and_menu_box_below(self):
        # Round 4 task 9 (curses backend): drive through to the
        # confirmation and decline; its three sections are drawn
        # left-aligned at the common margin, separated by --------
        # lines (the warning is its own section), with the double-line
        # Yes/No box below all sections.
        from gentoo_install import ui as ui_mod
        keys = ([ord("\n")]  # drive screen: select sda
                + [_curses.KEY_DOWN] * 6 + [ord("\n")]  # editor: Finalize
                + [ord("\n")]  # confirmation: No (pre-selected)
                + [27, 27])  # editor Back -> drive, drive Back -> StepBack
        stdscr = FakeKeysStdscr(40, 100, keys)
        curses_ui = object.__new__(ui_mod.CursesUI)  # bypass __init__
        curses_ui._stdscr = stdscr
        step = DisksStep(disk_fetcher=lambda ctx: [make_disk()],
                         meminfo_reader=lambda: MEMINFO_16G,
                         swaps_reader=lambda: "")
        state = State()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(StepBack):
                step.run(make_ctx(tmp, curses_ui, state=state))
        texts = [c[2] for c in stdscr.calls]
        # Only the confirmation screen carries sections: exactly three
        # separator lines were drawn, all at the common left margin.
        seps = [i for i, t in enumerate(texts)
                if t == ui_mod.SECTION_SEPARATOR]
        self.assertEqual(len(seps), 3)
        # Section order: prompt + layout summary, separator, phase 1
        # commands, separator, warning, separator, then the menu box.
        i_prompt = texts.index("Finalize this layout?")
        i_disk = texts.index("Disk: /dev/sda (512G)")
        i_header = texts.index("Phase 1 commands (wipe, partition, swap, "
                               "unencrypted filesystems):")
        i_first = texts.index(f"1. wipefs -a /dev/sda")
        self.assertLess(i_prompt, i_disk)
        self.assertLess(i_disk, seps[0])
        self.assertLess(seps[0], i_header)
        self.assertLess(i_header, i_first)
        self.assertLess(i_first, seps[1])
        # The warning is its own section between the 2nd and 3rd
        # separators (wrapped at the terminal width, so find its first
        # wrapped line rather than the full text).
        i_warn = next(i for i in range(seps[1] + 1, seps[2])
                      if texts[i].startswith("Confirming WIPES"))
        self.assertLess(seps[1], i_warn)
        self.assertLess(i_warn, seps[2])
        i_box = next(i for i in range(seps[2] + 1, len(texts))
                     if texts[i].startswith("╔"))
        self.assertLess(seps[2], i_box)
        # All section content shares the one left margin.
        xs = {c[1] for c in stdscr.calls
              if c[2] in ("Finalize this layout?",
                          "Disk: /dev/sda (512G)",
                          ui_mod.SECTION_SEPARATOR,
                          "Phase 1 commands (wipe, partition, swap, "
                          "unencrypted filesystems):")}
        self.assertEqual(xs, {ui_mod.CONTENT_LEFT_MARGIN})
        # "Commands:" counts the phase 1 list (wrapped: unindented).
        plan = build_plan(make_disk(),
                          default_layout(make_disk(),
                                         parse_meminfo_kib(MEMINFO_16G)))
        phase1, phase2 = split_plan(plan)
        self.assertIn(f"Commands: {len(phase1)}", texts)
        self.assertNotIn(f"Commands: {len(phase1) + len(phase2)}", texts)


class TestParsePartedPartitionCount(unittest.TestCase):
    def test_counts_partition_rows_only(self):
        self.assertEqual(parse_parted_partition_count(PARTED_PRINT_4), 4)
        self.assertEqual(parse_parted_partition_count(PARTED_PRINT_5), 5)
        self.assertEqual(parse_parted_partition_count(PARTED_PRINT_3), 3)

    def test_empty_and_header_only_count_zero(self):
        self.assertEqual(parse_parted_partition_count(""), 0)
        self.assertEqual(parse_parted_partition_count(
            "Number  Start    End      Size     File system\n"), 0)

    def test_parted_print_command(self):
        self.assertEqual(parted_print_command(make_disk()),
                         ["parted", "-s", "/dev/sda", "print"])


class TestExecution(unittest.TestCase):
    """Round 4b: Finalize executes the plan, mocked end to end."""

    def _step(self, swaps_reader=None):
        return DisksStep(
            disk_fetcher=lambda ctx: [make_disk()],
            meminfo_reader=lambda: MEMINFO_16G,
            swaps_reader=swaps_reader if swaps_reader is not None else (lambda: ""))

    def _run(self, ui, *, state=None, fake=None, dry_run=False, swaps_reader=None):
        fake = fake if fake is not None else FakeDisksRunner()
        if swaps_reader is None:
            swaps_reader = lambda: fake.swaps_text
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(runner, "capture_command", fake.capture_command), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            result = self._step(swaps_reader=swaps_reader).run(
                make_ctx(tmp, ui, state=state if state is not None else State(),
                         dry_run=dry_run))
        return result, fake, buf.getvalue()

    def _expected_plain_plan(self):
        disk = make_disk()
        return build_plan(disk, default_layout(disk, parse_meminfo_kib(MEMINFO_16G)))

    def test_full_sequence_in_order_with_verifications(self):
        # Finalize -> Yes, then intermediate menu: Mount now.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)])
        state = State()
        result, fake, _printed = self._run(ui, state=state)
        self.assertEqual(result.returncode, 0)
        self.assertTrue(state.data["disks"]["partitioned"])
        self.assertTrue(state.data["disks"]["executed"])
        # Exactly the built plan, in order, nothing skipped or reordered
        # (pre-flight on a clean system runs no umount/close commands).
        self.assertEqual(fake.run_calls, self._expected_plain_plan())
        # Partition verification after the last partitioning command,
        # before swap/filesystems.
        print_idx = fake.events.index(("capture", parted_print_command(make_disk())))
        last_parted = max(i for i, (kind, cmd) in enumerate(fake.events)
                          if kind == "run" and cmd[0] == "parted")
        mkswap_idx = fake.events.index(("run", ["mkswap", "/dev/sda3"]))
        self.assertLess(last_parted, print_idx)
        self.assertLess(print_idx, mkswap_idx)
        # Mount verification after the last mount, in mount order.
        last_mount = max(i for i, (kind, cmd) in enumerate(fake.events)
                         if kind == "run" and cmd[0] == "mount")
        mount_checks = [cmd[2] for kind, cmd in fake.events
                        if kind == "capture" and cmd[0] == "mountpoint"]
        self.assertEqual(mount_checks, ["/mnt/gentoo", "/mnt/gentoo/efi",
                                        "/mnt/gentoo/boot"])
        self.assertTrue(all(i > last_mount for i, (kind, cmd) in enumerate(fake.events)
                            if kind == "capture" and cmd[0] == "mountpoint"))

    def test_encrypt_home_sequence_and_mapper_verification(self):
        # /home (3) -> Enable (0) prompt "20"; encrypt (5); Finalize; Yes;
        # intermediate menu: Mount now.
        ui = FakeDisksUI([SEL(0), SEL(3), SEL(0), SEL(5), SEL(6), SEL(0), SEL(0), SEL(0)],
                         prompts=["20"])
        state = State()
        result, fake, _printed = self._run(
            ui, state=state, fake=FakeDisksRunner(parted_text=PARTED_PRINT_5))
        self.assertEqual(result.returncode, 0)
        self.assertTrue(state.data["disks"]["executed"])
        self.assertEqual(fake.run_calls, state.data["disks"]["plan"])
        self.assertLess(fake.run_calls.index(["modprobe", "dm_crypt"]),
                        fake.run_calls.index(["cryptsetup", "luksFormat", "/dev/sda4"]))
        # Each luksOpen is immediately followed by a mapper-exists check,
        # before the mkfs on that mapper device.
        for name, device in (("home", "/dev/sda4"), ("root", "/dev/sda5")):
            open_idx = fake.events.index(
                ("run", ["cryptsetup", "luksOpen", device, name]))
            self.assertEqual(fake.events[open_idx + 1],
                             ("capture", ["test", "-e", f"/dev/mapper/{name}"]))
        self.assertIn(["mkfs.xfs", "/dev/mapper/home"], fake.run_calls)
        self.assertIn(["mkfs.xfs", "/dev/mapper/root"], fake.run_calls)

    def test_failure_stops_at_failed_stage(self):
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        state = State()
        result, fake, _printed = self._run(
            ui, state=state,
            fake=FakeDisksRunner(run_rc={("mkfs.xfs", "/dev/sda4"): 1}))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(fake.run_calls[-1], ["mkfs.xfs", "/dev/sda4"])
        self.assertFalse(any(cmd[0] == "mount" for cmd in fake.run_calls))
        self.assertIn("filesystems", result.summary)
        self.assertIn("mkfs.xfs /dev/sda4", result.summary)
        self.assertNotIn("disks", state.data)

    def test_wipefs_failure_stops_immediately(self):
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        result, fake, _printed = self._run(
            ui, fake=FakeDisksRunner(run_rc={("wipefs", "-a", "/dev/sda"): 2}))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(fake.run_calls, [["wipefs", "-a", "/dev/sda"]])
        # Only pre-flight captures ran before the failure (mount
        # list + mapper existence checks; /proc/swaps is read via
        # swaps_reader, not captured); no partition verification.
        self.assertEqual(fake.capture_calls,
                         [["mount"], ["test", "-e", "/dev/mapper/root"],
                          ["test", "-e", "/dev/mapper/home"]])
        self.assertIn("partitioning", result.summary)
        self.assertIn("wipefs", result.summary)

    def test_failed_redo_clears_preseeded_executed_claim(self):
        # Pre-seed a stale executed:true (e.g. from a previous run),
        # then fail the first plan command: execution started, so the
        # stale claim must be dropped and must not survive the failure.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        state = State()
        state.data["disks"] = {"manual": False, "disk": "sda",
                               "layout": {}, "plan": [["wipefs", "-a", "/dev/sda"]],
                               "executed": True}
        result, fake, _printed = self._run(
            ui, state=state,
            fake=FakeDisksRunner(run_rc={("wipefs", "-a", "/dev/sda"): 2}))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(fake.run_calls, [["wipefs", "-a", "/dev/sda"]])
        self.assertIn("disks", state.data)
        self.assertNotIn("executed", state.data["disks"])
        self.assertIsNot(state.data["disks"].get("executed"), True)

    def test_successful_completion_clears_stage_guard_flags(self):
        # Tasks 15+16 (intentional cross-step write): the default phase-2
        # completion clears BOTH stage cycle guards (downloaded and
        # extracted), so a fresh /mnt/gentoo may be downloaded and
        # extracted again.
        state = State()
        state.data["stage"] = {"variant": "desktop-openrc",
                               "downloaded": True, "extracted": True,
                               "stage_file": "x.tar.xz"}
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)])
        result, fake, _printed = self._run(ui, state=state)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(state.data["stage"]["extracted"], False)
        self.assertEqual(state.data["stage"]["downloaded"], False)
        # Only those two keys changed; the rest of the stage state survives.
        self.assertEqual(state.data["stage"]["variant"], "desktop-openrc")
        self.assertEqual(state.data["stage"]["stage_file"], "x.tar.xz")

    def test_missing_stage_state_entry_is_not_created(self):
        # Best effort: when the stage step never ran there is no "stage"
        # entry, and clearing must not invent one.
        state = State()
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)])
        result, fake, _printed = self._run(ui, state=state)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("stage", state.data)

    def test_failed_execution_does_not_clear_stage_guard_flags(self):
        # The guards are cleared only on a SUCCESSFUL completion; a failed
        # plan execution leaves the stage state untouched.
        state = State()
        state.data["stage"] = {"downloaded": True, "extracted": True}
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        result, fake, _printed = self._run(
            ui, state=state,
            fake=FakeDisksRunner(run_rc={("wipefs", "-a", "/dev/sda"): 2}))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(state.data["stage"]["extracted"], True)
        self.assertEqual(state.data["stage"]["downloaded"], True)

    def test_partition_count_mismatch_stops_before_swap(self):
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        state = State()
        result, fake, _printed = self._run(
            ui, state=state, fake=FakeDisksRunner(parted_text=PARTED_PRINT_3))
        self.assertEqual(result.returncode, 1)
        self.assertFalse(any(cmd[0] in ("mkswap", "swapon") for cmd in fake.run_calls))
        self.assertIn("partition verification", result.summary)
        self.assertIn("Expected 4", result.summary)
        self.assertIn("found 3", result.summary)
        self.assertNotIn("disks", state.data)

    def test_mount_verification_failure(self):
        # Finalize -> Yes, intermediate menu: Mount now.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)])
        state = State()
        result, fake, _printed = self._run(
            ui, state=state,
            fake=FakeDisksRunner(mountpoint_rc={"/mnt/gentoo/boot": 1}))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(fake.run_calls, self._expected_plain_plan())  # mounts ran
        self.assertIn("mount verification", result.summary)
        self.assertIn("/mnt/gentoo/boot", result.summary)
        # Phase 1 succeeded, so partitioned is recorded; executed is not.
        self.assertTrue(state.data["disks"]["partitioned"])
        self.assertNotIn("executed", state.data["disks"])

    def test_mapper_missing_after_luksOpen_fails(self):
        # Encrypt (5) only, no /home; Finalize; Yes; Mount now.
        # Mapper verification is in phase 2, so the intermediate
        # menu is shown before luksOpen runs.
        ui = FakeDisksUI([SEL(0), SEL(5), SEL(6), SEL(0), SEL(0), SEL(0)])
        state = State()
        result, fake, _printed = self._run(
            ui, state=state,
            fake=FakeDisksRunner(mapper_rc={"/dev/mapper/root": 1}))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(fake.run_calls[-1],
                         ["cryptsetup", "luksOpen", "/dev/sda4", "root"])
        self.assertNotIn(["mkfs.xfs", "/dev/mapper/root"], fake.run_calls)
        self.assertIn("encryption verification", result.summary)
        # Phase 1 succeeded, so partitioned is recorded; phase 2
        # failed, so executed is not.
        self.assertTrue(state.data["disks"]["partitioned"])
        self.assertNotIn("executed", state.data["disks"])

    def test_dry_run_finalize_executes_nothing_and_returns_rc1(self):
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0)])
        state = State()
        fake = FakeDisksRunner()
        with unittest.mock.patch.object(runner.subprocess, "run") as sub_run, \
                unittest.mock.patch.object(runner.subprocess, "Popen") as popen:
            result, fake, printed = self._run(ui, state=state, fake=fake,
                                              dry_run=True)
        sub_run.assert_not_called()
        popen.assert_not_called()
        self.assertEqual(fake.events, [])  # no run_command / capture_command at all
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.dry_run)
        self.assertIn("[dry-run]", result.summary)
        self.assertIn("Nothing was executed", result.summary)
        # No numbered plan printed; the confirmation detail has the
        # layout summary instead (menus_seen[2] is the confirmation,
        # rendered as sections -- Round 4 task 8; no notice screen for
        # the zero-btrfs default layout -- task 14).
        self.assertNotIn("1. wipefs", printed)
        confirm_info = sections_text(ui.menus_seen[2])
        self.assertIn("Disk: /dev/sda", confirm_info)
        self.assertIn("Commands:", confirm_info)
        self.assertNotIn("disks", state.data)

    def test_execute_plan_refuses_to_run_in_dry_run(self):
        # Direct call (bypassing the editor's dry-run branch) must
        # refuse: rc 1, no runner calls, no executed claim recorded.
        disk = make_disk()
        layout = default_layout(disk, parse_meminfo_kib(MEMINFO_16G))
        plan = build_plan(disk, layout)
        state = State()
        fake = FakeDisksRunner()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(runner, "capture_command", fake.capture_command):
            result = self._step()._execute_plan(
                make_ctx(tmp, FakeDisksUI([]), dry_run=True, state=state),
                disk, layout, plan)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.dry_run)
        self.assertIn("[dry-run]", result.summary)
        self.assertEqual(fake.events, [])
        self.assertNotIn("disks", state.data)

    def test_verify_helpers_refuse_to_run_in_dry_run(self):
        fake = FakeDisksRunner()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(runner, "capture_command", fake.capture_command):
            ctx = make_ctx(tmp, FakeDisksUI([]), dry_run=True, state=State())
            step = self._step()
            failures = [
                step._verify_partition_count(ctx, make_disk(), 4),
                step._verify_mapper(ctx, "root"),
                step._verify_mounts(ctx, ["/mnt/gentoo", "/mnt/gentoo/efi"]),
            ]
        self.assertEqual(fake.events, [])
        for failure in failures:
            self.assertIsNotNone(failure)
            self.assertEqual(failure.returncode, 1)
            self.assertTrue(failure.dry_run)
            self.assertIn("[dry-run]", failure.summary)

    def test_per_partition_wipefs_after_partitioning_before_formatting(self):
        _d, _l, plan = TestPlanBuilder()._plan()
        wipes = [c for c in plan if c[:2] == ["wipefs", "-a"]]
        # Disk-level wipe first, then one per new partition device,
        # in partition order.
        self.assertEqual(wipes, [
            ["wipefs", "-a", "/dev/sda"],
            ["wipefs", "-a", "/dev/sda1"],
            ["wipefs", "-a", "/dev/sda2"],
            ["wipefs", "-a", "/dev/sda3"],
            ["wipefs", "-a", "/dev/sda4"],
        ])
        esp_idx = plan.index(["parted", "-s", "-a", "optimal", "/dev/sda",
                              "set", "1", "esp", "on"])
        first_partition_wipe = plan.index(["wipefs", "-a", "/dev/sda1"])
        self.assertLess(esp_idx, first_partition_wipe)
        self.assertLess(plan.index(["wipefs", "-a", "/dev/sda4"]),
                        plan.index(["mkswap", "/dev/sda3"]))
        self.assertLess(plan.index(["wipefs", "-a", "/dev/sda4"]),
                        plan.index(["mkfs.vfat", "-F", "32", "/dev/sda1"]))

    def test_per_partition_wipefs_before_cryptsetup_when_encrypting(self):
        _d, _l, plan = TestPlanBuilder()._plan(encrypt=True, home=True)
        self.assertLess(plan.index(["wipefs", "-a", "/dev/sda5"]),
                        plan.index(["modprobe", "dm_crypt"]))
        self.assertLess(plan.index(["wipefs", "-a", "/dev/sda5"]),
                        plan.index(["cryptsetup", "luksFormat", "/dev/sda4"]))

    def test_split_plan_and_layout_summary(self):
        disk = make_disk()
        layout = default_layout(disk, parse_meminfo_kib(MEMINFO_16G))
        plan = build_plan(disk, layout)
        phase1, phase2 = split_plan(plan)
        self.assertTrue(all(c[0] in ("mkdir", "mount") for c in phase2))
        self.assertFalse(any(c[0] in ("mkdir", "mount") for c in phase1))
        self.assertEqual(phase1 + phase2, plan)
        # Round 4 task 8: the "Commands:" line counts the PHASE 1 list
        # only -- what the confirmation's command section shows.
        lines = "\n".join(layout_summary_lines(disk, layout, phase1))
        for expected in ("Disk: /dev/sda", "/efi:", "/boot:", "swap:",
                         "/home:", "/:", "Encrypt?: no",
                         f"Commands: {len(phase1)}"):
            self.assertIn(expected, lines)
        self.assertNotIn(f"Commands: {len(plan)}", lines)

    def test_command_list_lines_numbers_commands(self):
        lines = command_list_lines("Phase 1 commands:",
                                   [["wipefs", "-a", "/dev/sda"],
                                    ["mkswap", "/dev/sda3"]])
        self.assertEqual(lines, [
            "Phase 1 commands:",
            "  1. wipefs -a /dev/sda",
            "  2. mkswap /dev/sda3",
        ])

    def _encrypted_plan(self):
        disk = make_disk()
        layout = default_layout(disk, parse_meminfo_kib(MEMINFO_16G))
        layout.encrypt = True
        return build_plan(disk, layout)

    def test_finalize_confirmation_lists_phase1_commands(self):
        # Round 4 task 4: the Finalize confirmation carries the layout
        # summary AND the phase 1 command list (wipe -> partition ->
        # swap -> luksFormat -> unencrypted mkfs), never phase 2.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        result, _fake, _printed = self._run(ui, state=State())
        self.assertEqual(result.returncode, 0)
        confirm_info = sections_text(ui.menus_seen[2])
        # Layout summary is still there, above the command list...
        self.assertIn("Disk: /dev/sda", confirm_info)
        phase1, phase2 = split_plan(self._expected_plain_plan())
        self.assertIn("Phase 1 commands", confirm_info)
        positions = []
        for index, cmd in enumerate(phase1):
            line = f"  {index + 1}. " + shlex.join(cmd)
            positions.append(confirm_info.index(line))
        self.assertEqual(positions, sorted(positions))
        # ...under the layout summary, before the Yes/No prompt.
        self.assertLess(confirm_info.index("Disk: /dev/sda"), positions[0])
        # Phase 2 commands (mkdir/mounts) are NOT on the confirmation.
        for cmd in phase2:
            self.assertNotIn(shlex.join(cmd), confirm_info)

    def test_finalize_confirmation_lists_encrypted_phase1_commands(self):
        # Encrypting: phase 1 ends at luksFormat + unencrypted mkfs --
        # no luksOpen, no mapper mkfs on the confirmation.
        ui = FakeDisksUI([SEL(0), SEL(5), SEL(6), SEL(0), SEL(0)])
        result, _fake, _printed = self._run(
            ui, state=State(), fake=FakeDisksRunner(parted_text=PARTED_PRINT_4))
        self.assertEqual(result.returncode, 0)
        confirm_info = sections_text(ui.menus_seen[3])
        phase1, phase2 = split_plan(self._encrypted_plan())
        for cmd in phase1:
            self.assertIn(shlex.join(cmd), confirm_info)
        self.assertIn("cryptsetup luksFormat /dev/sda4", confirm_info)
        for cmd in phase2:
            self.assertNotIn(shlex.join(cmd), confirm_info)

    def test_finalize_confirmation_renders_three_sections(self):
        # Round 4 task 9: the confirmation is rendered via
        # info_sections (no flat info lines): section 1 = prompt +
        # layout summary, section 2 = phase 1 command list, section 3
        # = the confirmation warning as its OWN section. The backends
        # draw the sections left-aligned, separated by -------- lines,
        # with the Yes/No menu box below (see the real backend
        # rendering tests).
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        result, _fake, _printed = self._run(ui, state=State())
        self.assertEqual(result.returncode, 0)
        entry = ui.menus_seen[2]
        self.assertEqual(entry[2], [])  # no flat info lines any more
        sections = entry[4]
        self.assertEqual(len(sections), 3)
        # Section 1: the prompt leads the layout summary, and the
        # summary's "Commands:" line counts the phase 1 list shown in
        # section 2 -- not the whole plan (phase 1 + phase 2).
        phase1, phase2 = split_plan(self._expected_plain_plan())
        self.assertEqual(sections[0][0], "Finalize this layout?")
        self.assertEqual(sections[0][1], "Disk: /dev/sda (512G)")
        self.assertIn(f"  Commands: {len(phase1)}", sections[0])
        self.assertNotIn(f"  Commands: {len(phase1) + len(phase2)}",
                         sections[0])
        # Section 2: the phase 1 header, then the numbered phase 1
        # commands in order -- and nothing else (the warning moved to
        # its own section 3 in Round 4 task 9).
        self.assertEqual(
            sections[1][0],
            "Phase 1 commands (wipe, partition, swap, "
            "unencrypted filesystems):")
        positions = []
        for index, cmd in enumerate(phase1):
            line = f"  {index + 1}. " + shlex.join(cmd)
            self.assertIn(line, sections[1])
            positions.append(sections[1].index(line))
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn(sections[2][0], sections[1])
        # Section 3: the confirmation warning, alone.
        self.assertEqual(len(sections[2]), 1)
        self.assertTrue(sections[2][0].startswith("Confirming WIPES"))
        # Phase 2 commands are not on the confirmation anywhere.
        for cmd in phase2:
            self.assertNotIn(shlex.join(cmd), sections_text(entry))

    def test_finalize_confirmation_plain_header_has_no_luks_mention(self):
        # Round 4 task 8: with encryption off the phase 1 header must
        # not mention LUKS at all -- and neither does anything else on
        # the confirmation screen.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        result, _fake, _printed = self._run(ui, state=State())
        self.assertEqual(result.returncode, 0)
        info = sections_text(ui.menus_seen[2])
        self.assertIn("Phase 1 commands (wipe, partition, swap, "
                      "unencrypted filesystems):", info)
        self.assertNotIn("LUKS", info)
        self.assertNotIn("luks", info)
        self.assertNotIn("unlock", info.lower())

    def test_finalize_confirmation_encrypted_header_mentions_luks(self):
        # Round 4 task 8/9: with encryption on the header lists LUKS
        # format, and "Commands:" counts the (different) phase 1 list.
        # Round 4 task 9: the confirmation has three sections.
        ui = FakeDisksUI([SEL(0), SEL(5), SEL(6), SEL(0), SEL(0)])
        result, _fake, _printed = self._run(
            ui, state=State(), fake=FakeDisksRunner(parted_text=PARTED_PRINT_4))
        self.assertEqual(result.returncode, 0)
        entry = ui.menus_seen[3]
        self.assertEqual(entry[2], [])  # no flat info lines any more
        sections = entry[4]
        self.assertEqual(len(sections), 3)
        self.assertEqual(
            sections[1][0],
            "Phase 1 commands (wipe, partition, swap, LUKS format, "
            "unencrypted filesystems):")
        phase1, phase2 = split_plan(self._encrypted_plan())
        self.assertIn(f"  Commands: {len(phase1)}", sections[0])
        self.assertNotIn(f"  Commands: {len(phase1) + len(phase2)}",
                         sections[0])
        # The encrypted confirmation carries the luksFormat commands but
        # still no phase 2 (luksOpen / mapper mkfs / mounts).
        self.assertIn("cryptsetup luksFormat /dev/sda4", sections_text(entry))
        for cmd in phase2:
            self.assertNotIn(shlex.join(cmd), sections_text(entry))

    def test_intermediate_menu_lists_phase2_commands(self):
        # The intermediate menu keeps the "Phase 1 complete..." info
        # and adds the phase 2 command list, so "Mount now" commits to
        # exactly what is shown. Round 4 task 7: both arrive as
        # unboxed info sections (status block, command block).
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        result, _fake, _printed = self._run(ui, state=State())
        self.assertEqual(result.returncode, 0)
        sections = ui.menus_seen[3][4]
        info = "\n".join(line for section in sections for line in section)
        self.assertIn("Phase 1 complete for /dev/sda", info)
        self.assertIn("Mount now will run these commands:", info)
        _phase1, phase2 = split_plan(self._expected_plain_plan())
        for index, cmd in enumerate(phase2):
            self.assertIn(f"  {index + 1}. " + shlex.join(cmd), info)
        # Phase 1 commands are not repeated on the intermediate menu.
        for cmd in self._expected_plain_plan():
            if cmd[0] in ("wipefs", "parted", "mkswap", "swapon"):
                self.assertNotIn(shlex.join(cmd), info)

    def test_intermediate_menu_lists_encrypted_phase2_commands(self):
        # Encrypting: phase 2 starts with luksOpen, then the encrypted
        # mkfs on the mapper devices, then mkdir/mounts.
        ui = FakeDisksUI([SEL(0), SEL(5), SEL(6), SEL(0), SEL(0)])
        result, _fake, _printed = self._run(
            ui, state=State(), fake=FakeDisksRunner(parted_text=PARTED_PRINT_4))
        self.assertEqual(result.returncode, 0)
        sections = ui.menus_seen[4][4]
        info = "\n".join(line for section in sections for line in section)
        self.assertIn("Phase 1 complete for /dev/sda", info)
        _phase1, phase2 = split_plan(self._encrypted_plan())
        for index, cmd in enumerate(phase2):
            self.assertIn(f"  {index + 1}. " + shlex.join(cmd), info)
        self.assertIn("cryptsetup luksOpen /dev/sda4 root", info)
        self.assertIn("mkfs.xfs /dev/mapper/root", info)

    def test_intermediate_screen_section_order_and_quit_hint(self):
        # Round 4 task 7: the intermediate screen carries exactly two
        # info sections in order -- the status block first, the phase 2
        # command list second (the backends render them separated by
        # ``--------`` lines above the menu box). The menu items and
        # their handling are unchanged (task 6), and the ignored quit
        # key gets the exit-availability hint.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        result, _fake, _printed = self._run(ui, state=State())
        self.assertEqual(result.returncode, 0)
        seen = ui.menus_seen[3]
        self.assertEqual(seen[1], ["Mount now", "Back to partitioning",
                                   "Shell escape"])
        sections = seen[4]
        self.assertEqual(len(sections), 2)
        self.assertTrue(sections[0][0].startswith("Phase 1 complete"))
        self.assertEqual(sections[1][0],
                         "Mount now will run these commands:")
        self.assertEqual(seen[5], QUIT_HINT)
        # No flat info_lines are passed anymore on this screen.
        self.assertEqual(seen[2], [])

    def test_intermediate_info_plain_variant_has_no_luks_mention(self):
        # Round 4 task 7 LUKS fix: without encryption the intermediate
        # menu info must not mention LUKS (or unlocking) at all -- the
        # old text hardcoded "LUKS formatting" regardless of the choice.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        result, _fake, _printed = self._run(ui, state=State())
        self.assertEqual(result.returncode, 0)
        sections = ui.menus_seen[3][4]
        info = "\n".join(line for section in sections for line in section)
        self.assertIn("Phase 1 complete for /dev/sda", info)
        self.assertNotIn("LUKS", info)
        self.assertNotIn("luks", info)
        self.assertNotIn("unlock", info.lower())

    def test_intermediate_info_encrypted_variant_mentions_luks(self):
        # With encryption the status block does mention LUKS formatting
        # and the phase 2 unlock.
        ui = FakeDisksUI([SEL(0), SEL(5), SEL(6), SEL(0), SEL(0)])
        result, _fake, _printed = self._run(
            ui, state=State(), fake=FakeDisksRunner(parted_text=PARTED_PRINT_4))
        self.assertEqual(result.returncode, 0)
        status = "\n".join(ui.menus_seen[4][4][0])
        self.assertIn("LUKS formatting", status)
        self.assertIn("LUKS unlock", status)

    def test_setup_screens_pass_quit_hint(self):
        # Round 4 task 7: every disks setup screen that re-shows itself
        # on the ignored quit key (drive screen, layout editor) passes
        # the exit-availability hint.
        ui = FakeDisksUI([SEL(0), SEL(9), SEL(3)])  # drive, editor, Back, Back
        with self.assertRaises(StepBack):
            self._run(ui, state=State())
        # drive screen -> editor -> drive screen (editor Back) -> StepBack
        self.assertEqual(len(ui.menus_seen), 3)
        for entry in ui.menus_seen:
            self.assertEqual(entry[5], QUIT_HINT)

    def test_whole_step_run_shares_one_step_log(self):
        # Round 4 task 4: one log per step run -- every runner call of
        # the disks step gets the same disks-<timestamp>.log, the file
        # exists, no per-command files are created, and the result's
        # log_path (what View log pages) is the step log.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)])
        fake = FakeDisksRunner()
        # Run inline so the log files are still there for inspection
        # (self._run deletes its temp dir on return).
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(runner, "capture_command", fake.capture_command), \
                contextlib.redirect_stdout(io.StringIO()):
            result = self._step().run(
                make_ctx(tmp, ui, state=State(), dry_run=False))
            self.assertEqual(result.returncode, 0)
            self.assertTrue(fake.log_paths)
            self.assertEqual(set(fake.log_paths), {fake.log_paths[0]})
            step_log = fake.log_paths[0]
            self.assertTrue(step_log.name.startswith("disks-"))
            self.assertTrue(step_log.is_file())
            self.assertEqual(result.log_path, step_log)
            self.assertEqual([p.name for p in step_log.parent.iterdir()],
                             [step_log.name])

    def test_dry_run_writes_one_step_log_and_nothing_else(self):
        # Dry-run stays clean: no command runs, but the dry-run notice
        # is appended to the one step log -- and nothing else is created.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0)])
        fake = FakeDisksRunner()
        # Run inline so the log files are still there for inspection
        # (self._run deletes its temp dir on return).
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(runner, "capture_command", fake.capture_command), \
                contextlib.redirect_stdout(io.StringIO()):
            result = self._step().run(
                make_ctx(tmp, ui, state=State(), dry_run=True))
            self.assertEqual(result.returncode, 1)
            self.assertEqual(fake.events, [])  # no run_command/capture_command
            self.assertTrue(result.log_path.name.startswith("disks-"))
            logs = sorted(p.name for p in result.log_path.parent.glob("*.log"))
            self.assertEqual(logs, [result.log_path.name])
            text = result.log_path.read_text(encoding="utf-8")
            self.assertIn("[dry-run]", text)
        # The confirmation still shows layout summary + phase 1 commands.
        confirm_info = sections_text(ui.menus_seen[2])
        self.assertIn("wipefs -a /dev/sda", confirm_info)

    def test_split_plan_unencrypted_at_first_mkdir(self):
        _d, _l, plan = TestPlanBuilder()._plan()
        phase1, phase2 = split_plan(plan)
        self.assertEqual(phase2[0], ["mkdir", "-p", "/mnt/gentoo"])
        self.assertFalse(any(c[0] == "cryptsetup" for c in phase1 + phase2))
        self.assertIn(["mkfs.xfs", "/dev/sda4"], phase1)
        self.assertEqual(phase1 + phase2, plan)

    def test_split_plan_encrypted_at_first_luksOpen(self):
        _d, _l, plan = TestPlanBuilder()._plan(encrypt=True, home=True)
        phase1, phase2 = split_plan(plan)
        # Phase 1: luksFormat only + unencrypted mkfs; no luksOpen
        # and no mkfs on mapper devices.
        self.assertIn(["cryptsetup", "luksFormat", "/dev/sda4"], phase1)
        self.assertIn(["cryptsetup", "luksFormat", "/dev/sda5"], phase1)
        self.assertIn(["modprobe", "dm_crypt"], phase1)
        self.assertIn(["mkfs.vfat", "-F", "32", "/dev/sda1"], phase1)
        self.assertIn(["mkfs.ext4", "-T", "small", "/dev/sda2"], phase1)
        self.assertFalse(any(c[:2] == ["cryptsetup", "luksOpen"] for c in phase1))
        self.assertFalse(any("/dev/mapper/" in " ".join(c) and c[0].startswith("mkfs.")
                             for c in phase1))
        # Phase 2 starts with luksOpen, then mapper mkfs, then mounts.
        self.assertEqual(phase2[0], ["cryptsetup", "luksOpen", "/dev/sda4", "home"])
        self.assertLess(phase2.index(["cryptsetup", "luksOpen", "/dev/sda5", "root"]),
                        phase2.index(["mkfs.btrfs", "/dev/mapper/home"]))
        self.assertLess(phase2.index(["mkfs.xfs", "/dev/mapper/root"]),
                        phase2.index(["mkdir", "-p", "/mnt/gentoo"]))
        self.assertEqual(phase1 + phase2, plan)

    def test_parse_mounted_under_deepest_first(self):
        text = (
            "sysfs on /sys type sysfs (rw)\n"
            "/dev/sda4 on /mnt/gentoo type xfs (rw)\n"
            "/dev/sda1 on /mnt/gentoo/efi type vfat (rw)\n"
            "/dev/sda2 on /mnt/gentoo/boot type ext4 (rw)\n"
            "/dev/sda5 on /mnt/gentoo/home type xfs (rw)\n"
            "/dev/sdb1 on /mnt/other type ext4 (rw)\n")
        self.assertEqual(parse_mounted_under(text), [
            "/mnt/gentoo/home", "/mnt/gentoo/boot", "/mnt/gentoo/efi",
            "/mnt/gentoo"])
        self.assertEqual(parse_mounted_under("", ), [])

    def test_cryptsetup_announcements_passed_to_runner(self):
        # Encrypt only (no /home); Finalize -> Yes -> Mount now.
        ui = FakeDisksUI([SEL(0), SEL(5), SEL(6), SEL(0), SEL(0), SEL(0)])
        result, fake, _printed = self._run(ui, state=State())
        self.assertEqual(result.returncode, 0)
        announced = {tuple(cmd): ann for cmd, ann in fake.announces}
        fmt = announced[("cryptsetup", "luksFormat", "/dev/sda4")]
        self.assertIsNotNone(fmt)
        self.assertIn("YES", fmt)
        self.assertIn("capital", fmt.lower())
        self.assertIn("passphrase", fmt.lower())
        opened = announced[("cryptsetup", "luksOpen", "/dev/sda4", "root")]
        self.assertIsNotNone(opened)
        self.assertIn("passphrase", opened.lower())
        # Non-cryptsetup commands get no announcement.
        self.assertIsNone(announced[("mkfs.xfs", "/dev/mapper/root")])
        self.assertIsNone(announced[("wipefs", "-a", "/dev/sda")])

    def test_intermediate_menu_back_returns_to_editor(self):
        # Finalize -> Yes -> Back to partitioning (1) -> editor Back
        # (9) -> drive screen -> Back -> StepBack (Round 4 task 6).
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(1), SEL(9), SEL(3)])
        state = State()
        fake = FakeDisksRunner()
        with self.assertRaises(StepBack):
            self._run(ui, state=state, fake=fake)
        self.assertFalse(any(cmd[0] == "mount" for cmd in fake.run_calls))
        self.assertTrue(state.data["disks"]["partitioned"])
        self.assertNotIn("executed", state.data["disks"])
        # The intermediate menu was shown with the three setup-screen
        # options (no Quit -- Round 4 task 6), and the editor was
        # re-shown after Back.
        self.assertEqual(ui.menus_seen[3][1],
                         ["Mount now", "Back to partitioning",
                          "Shell escape"])
        self.assertEqual(len(ui.menus_seen), 6)  # + drive screen again

    def test_intermediate_menu_quit_key_ignored_no_exit_path(self):
        # Round 4 task 6: the intermediate menu is a setup screen with
        # no exit path -- the quit key is ignored and the menu is
        # re-shown. Leaving via Back to partitioning records
        # partitioned only.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), MenuResult("quit"),
                          SEL(1), SEL(9), SEL(3)])
        state = State()
        fake = FakeDisksRunner()
        with self.assertRaises(StepBack):
            self._run(ui, state=state, fake=fake)
        self.assertFalse(any(cmd[0] == "mount" for cmd in fake.run_calls))
        self.assertTrue(state.data["disks"]["partitioned"])
        self.assertNotIn("executed", state.data["disks"])
        # The menu was re-shown after the ignored quit key.
        self.assertEqual(ui.menus_seen[4][1],
                         ["Mount now", "Back to partitioning",
                          "Shell escape"])

    def test_intermediate_menu_shell_escape_then_mount(self):
        # Intermediate: Shell escape (2), then Mount now (0) again.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(2), SEL(0)])
        state = State()
        with unittest.mock.patch.object(runner, "run_shell", return_value=0) as shell:
            result, fake, _printed = self._run(ui, state=state)
        shell.assert_called_once()
        self.assertEqual(result.returncode, 0)
        self.assertTrue(state.data["disks"]["executed"])

    def test_preflight_unmounts_in_reverse_order_then_closes_mappers(self):
        mount_text = (
            "/dev/sda4 on /mnt/gentoo type xfs (rw)\n"
            "/dev/sda1 on /mnt/gentoo/efi type vfat (rw)\n"
            "/dev/sda2 on /mnt/gentoo/boot type ext4 (rw)\n")
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)])
        state = State()
        result, fake, _printed = self._run(
            ui, state=state,
            fake=FakeDisksRunner(mount_text=mount_text,
                                 initial_mappers={"root", "home"}))
        self.assertEqual(result.returncode, 0)
        # Unmounts (deepest first) and LUKS closes precede the first
        # plan command, in that order.
        pre = fake.events.index(("run", ["wipefs", "-a", "/dev/sda"]))
        prefix_runs = [cmd for kind, cmd in fake.events[:pre] if kind == "run"]
        self.assertEqual(prefix_runs, [
            ["umount", "/mnt/gentoo/boot"],
            ["umount", "/mnt/gentoo/efi"],
            ["umount", "/mnt/gentoo"],
            ["cryptsetup", "close", "root"],
            ["cryptsetup", "close", "home"],
        ])
        # Existence was checked (read-only) before each close.
        self.assertIn(("capture", ["test", "-e", "/dev/mapper/root"]),
                      fake.events[:pre])
        self.assertIn(("capture", ["test", "-e", "/dev/mapper/home"]),
                      fake.events[:pre])

    def test_preflight_skips_mappers_not_open(self):
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)])
        result, fake, _printed = self._run(ui, state=State(),
                                           fake=FakeDisksRunner())
        self.assertEqual(result.returncode, 0)
        self.assertFalse(any(cmd[:2] == ["cryptsetup", "close"]
                             for cmd in fake.run_calls))
        self.assertFalse(any(cmd[0] == "umount" for cmd in fake.run_calls))

    def test_preflight_umount_failure_stops_before_partitioning(self):
        mount_text = "/dev/sda4 on /mnt/gentoo type xfs (rw)\n"
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        state = State()
        result, fake, _printed = self._run(
            ui, state=state,
            fake=FakeDisksRunner(mount_text=mount_text,
                                 run_rc={("umount", "/mnt/gentoo"): 1}))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(fake.run_calls, [["umount", "/mnt/gentoo"]])
        self.assertIn("pre-flight", result.summary)
        self.assertNotIn("disks", state.data)

    def test_phase1_back_leaves_luks_unlocked_and_unformatted(self):
        # Encrypt only; Finalize; Yes; Back to partitioning (1);
        # editor Back (9) -> drive -> Back -> StepBack. Phase 1 must
        # format only.
        ui = FakeDisksUI([SEL(0), SEL(5), SEL(6), SEL(0), SEL(1), SEL(9), SEL(3)])
        state = State()
        fake = FakeDisksRunner()
        with self.assertRaises(StepBack):
            self._run(ui, state=state, fake=fake)
        self.assertIn(["cryptsetup", "luksFormat", "/dev/sda4"], fake.run_calls)
        self.assertFalse(any(c[:2] == ["cryptsetup", "luksOpen"]
                             for c in fake.run_calls))
        self.assertFalse(any("/dev/mapper/" in " ".join(c) and c[0].startswith("mkfs.")
                             for c in fake.run_calls))
        self.assertIn(["mkfs.vfat", "-F", "32", "/dev/sda1"], fake.run_calls)
        self.assertTrue(state.data["disks"]["partitioned"])
        self.assertNotIn("executed", state.data["disks"])

    def test_parse_swaps_and_partition_matching(self):
        text = (
            "Filename                Type       Size    Used    Priority\n"
            "/dev/sda3                              partition    8388604    0    -2\n"
            "/dev/sdb1                              partition    1048572    0    -3\n"
            "/swapfile                              file     2097148    0    -2\n")
        self.assertEqual(parse_swaps(text), ["/dev/sda3", "/dev/sdb1", "/swapfile"])
        self.assertEqual(parse_swaps(""), [])
        self.assertTrue(is_partition_of_disk("/dev/sda3", make_disk()))
        self.assertFalse(is_partition_of_disk("/dev/sda", make_disk()))
        self.assertFalse(is_partition_of_disk("/dev/sdb1", make_disk()))
        self.assertFalse(is_partition_of_disk("/dev/mapper/root", make_disk()))
        nvme = make_disk(name="nvme0n1")
        self.assertTrue(is_partition_of_disk("/dev/nvme0n1p3", nvme))
        self.assertFalse(is_partition_of_disk("/dev/nvme0n13", nvme))

    def test_parse_mounted_for_disk_and_preflight_union(self):
        text = (
            "/dev/sda1 on /boot/efi type vfat (rw)\n"
            "/dev/sdb1 on /mnt/other type ext4 (rw)\n"
            "/dev/mapper/root on /mnt/gentoo type xfs (rw)\n"
            "/dev/sda4 on /mnt/gentoo/sub type xfs (rw)\n")
        self.assertEqual(parse_mounted_for_disk(text, make_disk()),
                         ["/mnt/gentoo/sub", "/boot/efi"])
        # Pre-flight union: /mnt/gentoo mounts regardless of device,
        # plus this disk's partitions anywhere; deepest first.
        self.assertEqual(parse_preflight_unmounts(text, make_disk()),
                         ["/mnt/gentoo/sub", "/mnt/gentoo", "/boot/efi"])

    def test_preflight_swapoff_target_disk_only_before_unmounts(self):
        swaps_text = (
            "Filename                Type       Size    Used    Priority\n"
            "/dev/sda3                              partition    8388604    0    -2\n"
            "/dev/sdb1                              partition    1048572    0    -3\n")
        mount_text = "/dev/sda1 on /boot/efi type vfat (rw)\n"
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)])
        result, fake, _printed = self._run(
            ui, state=State(),
            fake=FakeDisksRunner(swaps_text=swaps_text, mount_text=mount_text))
        self.assertEqual(result.returncode, 0)
        pre = fake.events.index(("run", ["wipefs", "-a", "/dev/sda"]))
        prefix_runs = [cmd for kind, cmd in fake.events[:pre] if kind == "run"]
        # Only this disk's swap is deactivated, before unmounting a
        # partition mounted anywhere (not just under /mnt/gentoo).
        self.assertEqual(prefix_runs, [
            ["swapoff", "/dev/sda3"],
            ["umount", "/boot/efi"],
        ])

    def test_preflight_swapoff_failure_stops_before_partitioning(self):
        swaps_text = (
            "Filename                Type       Size    Used    Priority\n"
            "/dev/sda3                              partition    8388604    0    -2\n")
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        state = State()
        result, fake, _printed = self._run(
            ui, state=state,
            fake=FakeDisksRunner(swaps_text=swaps_text,
                                 run_rc={("swapoff", "/dev/sda3"): 1}))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(fake.run_calls, [["swapoff", "/dev/sda3"]])
        self.assertIn("pre-flight", result.summary)
        self.assertNotIn("disks", state.data)

    def test_preflight_swaps_from_proc_swaps_fixture_not_capture(self):
        # Regression: the ``swaps`` binary does not exist on Gentoo,
        # so pre-flight must read /proc/swaps via swaps_reader and
        # feed it to parse_swaps -- never capture a ``swaps`` command.
        swaps_text = (
            "Filename                Type       Size    Used    Priority\n"
            "/dev/sda3                              partition    8388604    0    -2\n"
            "/dev/sdb1                              partition    1048572    0    -3\n"
            "/swapfile                              file     2097148    0    -2\n")
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)])
        result, fake, _printed = self._run(
            ui, state=State(), swaps_reader=lambda: swaps_text)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn(["swaps"], fake.capture_calls)
        pre = fake.events.index(("run", ["wipefs", "-a", "/dev/sda"]))
        prefix_runs = [cmd for kind, cmd in fake.events[:pre] if kind == "run"]
        # Only this disk's partition swap is deactivated; other disks'
        # swap and swapfiles are left alone.
        self.assertEqual(prefix_runs, [["swapoff", "/dev/sda3"]])

    def test_preflight_unreadable_proc_swaps_fails_closed(self):
        # Regression: an unreadable /proc/swaps must stop pre-flight
        # before any plan command, not be treated as "no swap".
        def unreadable():
            raise OSError("No such file or directory: /proc/swaps")
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        state = State()
        result, fake, _printed = self._run(
            ui, state=state, swaps_reader=unreadable)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(fake.run_calls, [])
        self.assertNotIn(["swaps"], fake.capture_calls)
        self.assertIn("pre-flight", result.summary)
        self.assertIn("/proc/swaps", result.summary)
        self.assertNotIn("disks", state.data)

    def test_preview_notice_shown_on_entry_for_4a_state(self):
        state = State()
        state.data["disks"] = {"manual": False, "disk": "sda",
                               "layout": {}, "plan": []}
        ui = FakeDisksUI([SEL(3)])  # one disk: Back is index 3 -> StepBack
        with self.assertRaises(StepBack):
            self._run(ui, state=state)
        info = ui.menus_seen[0][2]
        self.assertTrue(any("executed nothing" in line
                            and "Finalize will now execute" in line
                            for line in info), info)

    def test_preview_notice_shown_when_executed_explicitly_false(self):
        state = State()
        state.data["disks"] = {"manual": False, "disk": "sda",
                               "layout": {}, "plan": [], "executed": False}
        ui = FakeDisksUI([SEL(3)])  # one disk: Back is index 3 -> StepBack
        with self.assertRaises(StepBack):
            self._run(ui, state=state)
        info = ui.menus_seen[0][2]
        self.assertTrue(any("executed nothing" in line
                            and "Finalize will now execute" in line
                            for line in info), info)

    def test_no_preview_notice_when_executed_or_manual(self):
        for disks_state in ({"manual": False, "executed": True},
                            {"manual": True}):
            with self.subTest(disks_state=disks_state):
                state = State()
                state.data["disks"] = dict(disks_state)
                ui = FakeDisksUI([SEL(3)])  # Back -> StepBack
                with self.assertRaises(StepBack):
                    self._run(ui, state=state)
                self.assertFalse(any("previewed" in line
                                     for line in ui.menus_seen[0][2]))


class TestBackToPartitioningSummary(unittest.TestCase):
    """Round 4 task 13: the Back-to-partitioning summary adapts to the
    layout, same pattern as the intermediate menu."""

    def _step(self):
        return DisksStep(
            disk_fetcher=lambda ctx: [make_disk()],
            meminfo_reader=lambda: MEMINFO_16G,
            swaps_reader=lambda: "")

    def _back_result(self, *, encrypt: bool):
        """Drive ``_execute_plan`` to the "Back to partitioning" choice.

        The only menu ``_execute_plan`` shows itself is the intermediate
        one; ``SEL(1)`` is "Back to partitioning".
        """
        disk = make_disk()
        layout = default_layout(disk, parse_meminfo_kib(MEMINFO_16G))
        layout.encrypt = encrypt
        plan = build_plan(disk, layout)
        state = State()
        ui = FakeDisksUI([SEL(1)])
        fake = FakeDisksRunner()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(runner, "capture_command", fake.capture_command):
            return self._step()._execute_plan(
                make_ctx(tmp, ui, state=state), disk, layout, plan)

    def test_encrypted_layout_summary_mentions_luks_and_unlock(self):
        result = self._back_result(encrypt=True)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.summary.startswith(
            BACK_TO_PARTITIONING_SUMMARY))
        self.assertIn("partitioned: true was recorded", result.summary)
        self.assertIn("LUKS", result.summary)
        self.assertIn("unlock", result.summary)

    def test_unencrypted_layout_summary_has_no_luks_wording(self):
        result = self._back_result(encrypt=False)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.summary.startswith(
            BACK_TO_PARTITIONING_SUMMARY))
        self.assertIn("partitioned: true was recorded", result.summary)
        lowered = result.summary.lower()
        self.assertNotIn("luks", lowered)
        self.assertNotIn("unlock", lowered)
        self.assertNotIn("encrypt", lowered)
        # Phase 2 is described as mkdir/mount only.
        self.assertIn("mkdir/mount", result.summary)


class TestBtrfsSubvolumesPlan(unittest.TestCase):
    """Round 4 task 11: subvolume dance in the phase 2 command list.

    Both root and home btrfs -> subvolumes ``@`` (root) and ``@home``
    (home), created with the mount/create/umount/remount sequence; any
    other combination -> no subvolume commands at all (the omission
    notice covers the UI side; see TestSubvolumeOmissionNotice).
    """

    def _layout(self, *, root_fs="xfs", home_fs=None, home_enabled=False,
                encrypt=False):
        disk = make_disk()
        layout = default_layout(disk, parse_meminfo_kib(MEMINFO_16G))
        layout.root.filesystem = root_fs
        if home_enabled:
            layout.home = PartitionSpec(home_fs or "xfs", 20480, enabled=True)
        else:
            layout.home.enabled = False
        layout.encrypt = encrypt
        return disk, layout

    def test_both_btrfs_helper_truth_table(self):
        self.assertFalse(both_btrfs(self._layout()[1]))  # xfs, home off
        self.assertFalse(both_btrfs(self._layout(root_fs="btrfs")[1]))
        self.assertFalse(
            both_btrfs(self._layout(home_fs="btrfs", home_enabled=True)[1]))
        self.assertFalse(
            both_btrfs(self._layout(root_fs="btrfs", home_fs="xfs",
                                     home_enabled=True)[1]))
        self.assertTrue(
            both_btrfs(self._layout(root_fs="btrfs", home_fs="btrfs",
                                     home_enabled=True)[1]))

    def test_one_side_btrfs_helper_truth_table(self):
        # Round 4 task 14 (lead decision): the notice trigger is
        # "exactly one of root/home is btrfs"; home off counts as
        # non-btrfs (equal to home=xfs). All six combinations:
        #   (btrfs, xfs/off) -> True   (notice)
        #   (xfs, btrfs)     -> True   (notice)
        #   (xfs, xfs/off)   -> False  (no notice)
        #   (btrfs, btrfs)   -> False  (subvolumes instead)
        self.assertFalse(one_side_btrfs(self._layout()[1]))  # xfs, home off
        self.assertTrue(one_side_btrfs(self._layout(root_fs="btrfs")[1]))
        self.assertTrue(
            one_side_btrfs(self._layout(home_fs="btrfs", home_enabled=True)[1]))
        self.assertTrue(
            one_side_btrfs(self._layout(root_fs="btrfs", home_fs="xfs",
                                         home_enabled=True)[1]))
        self.assertFalse(
            one_side_btrfs(self._layout(root_fs="xfs", home_fs="xfs",
                                         home_enabled=True)[1]))
        self.assertFalse(
            one_side_btrfs(self._layout(root_fs="btrfs", home_fs="btrfs",
                                         home_enabled=True)[1]))

    def test_plain_both_btrfs_phase2_sequence(self):
        disk, layout = self._layout(root_fs="btrfs", home_fs="btrfs",
                                     home_enabled=True)
        plan = build_plan(disk, layout)
        phase1, phase2 = split_plan(plan)
        self.assertEqual(phase1 + phase2, plan)
        self.assertEqual(phase2, [
            ["mkdir", "-p", "/mnt/gentoo"],
            ["mount", "/dev/sda5", "/mnt/gentoo"],
            ["btrfs", "subvolume", "create", "/mnt/gentoo/@"],
            ["umount", "/mnt/gentoo"],
            ["mount", "-o", "subvol=@", "/dev/sda5", "/mnt/gentoo"],
            ["mkdir", "-p", "/mnt/gentoo/efi", "/mnt/gentoo/boot",
             "/mnt/gentoo/home"],
            ["mount", "/dev/sda1", "/mnt/gentoo/efi"],
            ["mount", "/dev/sda2", "/mnt/gentoo/boot"],
            ["mount", "/dev/sda4", "/mnt/gentoo/home"],
            ["btrfs", "subvolume", "create", "/mnt/gentoo/home/@home"],
            ["umount", "/mnt/gentoo/home"],
            ["mount", "-o", "subvol=@home", "/dev/sda4",
             "/mnt/gentoo/home"],
        ])
        # Phase 1 is untouched by the subvolume dance.
        self.assertIn(["mkfs.btrfs", "/dev/sda4"], phase1)
        self.assertIn(["mkfs.btrfs", "/dev/sda5"], phase1)

    def test_encrypted_both_btrfs_phase2_sequence(self):
        disk, layout = self._layout(root_fs="btrfs", home_fs="btrfs",
                                     home_enabled=True, encrypt=True)
        plan = build_plan(disk, layout)
        phase1, phase2 = split_plan(plan)
        self.assertEqual(phase1 + phase2, plan)
        # The dance runs on the /dev/mapper devices, after luksOpen and
        # the encrypted mkfs (lead decision: same dance as plain).
        self.assertEqual(phase2, [
            ["cryptsetup", "luksOpen", "/dev/sda4", "home"],
            ["cryptsetup", "luksOpen", "/dev/sda5", "root"],
            ["mkfs.btrfs", "/dev/mapper/home"],
            ["mkfs.btrfs", "/dev/mapper/root"],
            ["mkdir", "-p", "/mnt/gentoo"],
            ["mount", "/dev/mapper/root", "/mnt/gentoo"],
            ["btrfs", "subvolume", "create", "/mnt/gentoo/@"],
            ["umount", "/mnt/gentoo"],
            ["mount", "-o", "subvol=@", "/dev/mapper/root",
             "/mnt/gentoo"],
            ["mkdir", "-p", "/mnt/gentoo/efi", "/mnt/gentoo/boot",
             "/mnt/gentoo/home"],
            ["mount", "/dev/sda1", "/mnt/gentoo/efi"],
            ["mount", "/dev/sda2", "/mnt/gentoo/boot"],
            ["mount", "/dev/mapper/home", "/mnt/gentoo/home"],
            ["btrfs", "subvolume", "create", "/mnt/gentoo/home/@home"],
            ["umount", "/mnt/gentoo/home"],
            ["mount", "-o", "subvol=@home", "/dev/mapper/home",
             "/mnt/gentoo/home"],
        ])

    def test_no_subvolume_commands_unless_both_btrfs(self):
        # The lead's literal condition: subvolumes only when BOTH root
        # and home are btrfs. Every other combination gets plain mounts
        # and no btrfs/umount/subvol commands anywhere in the plan.
        combos = [
            {"root_fs": "xfs"},                                    # off
            {"root_fs": "btrfs"},                                    # root only
            {"root_fs": "xfs", "home_fs": "btrfs", "home_enabled": True},
            {"root_fs": "btrfs", "home_fs": "xfs", "home_enabled": True},
            {"root_fs": "xfs", "home_fs": "xfs", "home_enabled": True},
        ]
        for encrypt in (False, True):
            for combo in combos:
                with self.subTest(encrypt=encrypt, **combo):
                    disk, layout = self._layout(**combo, encrypt=encrypt)
                    self.assertFalse(both_btrfs(layout))
                    plan = build_plan(disk, layout)
                    self.assertFalse(
                        any(c[0] == "btrfs" for c in plan), plan)
                    self.assertFalse(
                        any(c[0] == "umount" for c in plan), plan)
                    self.assertFalse(
                        any("subvol=" in part for c in plan for part in c),
                        plan)

    def test_both_btrfs_plan_has_the_dance_and_nothing_else_new(self):
        # Positive control for the negative test above: only the root
        # and home mounts are replaced by 4-command dances; everything
        # else (ESP, /boot, swap, mkdirs) is unchanged.
        disk, layout = self._layout(root_fs="btrfs", home_fs="btrfs",
                                     home_enabled=True)
        plan = build_plan(disk, layout)
        dances = [c for c in plan if c[0] == "btrfs"]
        self.assertEqual(dances, [
            ["btrfs", "subvolume", "create", "/mnt/gentoo/@"],
            ["btrfs", "subvolume", "create", "/mnt/gentoo/home/@home"],
        ])
        self.assertEqual([c for c in plan if c[0] == "umount"],
                         [["umount", "/mnt/gentoo"],
                          ["umount", "/mnt/gentoo/home"]])
        subvol_mounts = [c for c in plan
                         if c[0] == "mount" and len(c) > 3]
        self.assertEqual(subvol_mounts, [
            ["mount", "-o", "subvol=@", "/dev/sda5", "/mnt/gentoo"],
            ["mount", "-o", "subvol=@home", "/dev/sda4",
             "/mnt/gentoo/home"],
        ])


class TestSubvolumeOmissionNotice(unittest.TestCase):
    """Round 4 tasks 11/14: the notice window at Finalize.

    Shown right before the plan-and-commands confirmation when EXACTLY
    ONE of root/home is btrfs (home off counts as non-btrfs -- task 14
    lead decision); absent when both are btrfs (subvolumes are created)
    and absent when NEITHER is btrfs (nothing is omitted).
    Fully mocked like TestExecution: no real command is ever spawned.
    """

    def _step(self):
        return DisksStep(
            disk_fetcher=lambda ctx: [make_disk()],
            meminfo_reader=lambda: MEMINFO_16G,
            swaps_reader=lambda: "")

    def _run(self, ui, *, state=None, fake=None, patches=()):
        fake = fake if fake is not None else FakeDisksRunner()
        stack = contextlib.ExitStack()
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(unittest.mock.patch.object(
            runner, "run_command", fake.run_command))
        stack.enter_context(unittest.mock.patch.object(
            runner, "capture_command", fake.capture_command))
        for patcher in patches:
            stack.enter_context(patcher)
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        try:
            result = self._step().run(
                make_ctx(tmp, ui, state=state if state is not None else State()))
        finally:
            stack.close()
        return result, fake

    @staticmethod
    def _notice_entries(ui):
        return [entry for entry in ui.menus_seen if entry[0] == "Notice"]

    def test_no_notice_for_zero_btrfs_layouts(self):
        # Round 4 task 14 (lead decision): the old trigger
        # `not both_btrfs(layout)` also fired for layouts with NO btrfs
        # at all; now Finalize goes straight to the confirmation for
        # (xfs root, home off) and (xfs root, xfs home).
        flows = {
            "xfs-root-home-off": ([], ()),
            "xfs-root-xfs-home": ([SEL(3), SEL(0)], ["20"]),
        }
        for name, (editor_keys, prompts) in flows.items():
            with self.subTest(layout=name):
                # Editor: [editor keys] -> Finalize (6) -> confirm No
                # (1) -> editor Back (9) -> drive Back (3) -> StepBack.
                ui = FakeDisksUI(
                    [SEL(0)] + editor_keys + [SEL(6), SEL(1), SEL(9), SEL(3)],
                    prompts=prompts)
                with self.assertRaises(StepBack):
                    self._run(ui)
                # No notice screen at all...
                self.assertEqual(self._notice_entries(ui), [])
                # ...and the confirmation is shown right after Finalize.
                titles = [entry[0] for entry in ui.menus_seen]
                self.assertIn("Confirmation", titles)

    def test_notice_shown_for_every_one_side_btrfs_layout(self):
        # Round 4 task 14 (lead decision): the notice appears exactly
        # when ONE of root/home is btrfs (home off counts as non-btrfs):
        # root btrfs + home off, root btrfs + home xfs and root xfs +
        # home btrfs all get it; zero-btrfs layouts get no notice
        # (test_no_notice_for_zero_btrfs_layouts) and both-btrfs skips
        # it (covered by the execution tests).
        flows = {
            "root-only-btrfs": ([SEL(4)], ()),            # cycle / once
            "root-btrfs-home-xfs": ([SEL(4), SEL(3), SEL(0)], ["20"]),
            "home-only-btrfs": ([SEL(3), SEL(0), SEL(3), SEL(2)], ["20"]),
        }
        for name, (editor_keys, prompts) in flows.items():
            with self.subTest(layout=name):
                # Editor: [editor keys] -> Finalize (6) -> notice Back
                # (1) -> editor Back (9) -> drive Back (3) -> StepBack.
                ui = FakeDisksUI(
                    [SEL(0)] + editor_keys + [SEL(6), SEL(1), SEL(9), SEL(3)],
                    prompts=prompts)
                with self.assertRaises(StepBack):
                    self._run(ui)
                notices = self._notice_entries(ui)
                self.assertEqual(len(notices), 1, name)
                entry = notices[0]
                # Menu shape: Continue first, Back second -- and Back is
                # the pre-selected (safe default) item (restored from the
                # old test_notice_shown_for_default_layout assertions).
                self.assertEqual(entry[1], ["Continue", "Back"], name)
                self.assertEqual(entry[3], 1, name)  # Back pre-selected
                self.assertIn(SUBVOLUME_OMISSION_NOTICE, entry[2])
                # Back from the notice returns to the layout editor --
                # no confirmation screen was shown.
                titles = [entry[0] for entry in ui.menus_seen]
                self.assertNotIn("Confirmation", titles)
                i_notice = titles.index("Notice")
                self.assertIn("Finalize (show plan and execute)",
                              ui.menus_seen[i_notice + 1][1])

    def test_notice_back_returns_to_editor_without_confirmation(self):
        # Root-only-btrfs layout: Finalize -> notice Back -> editor
        # re-shown -> Back -> drive -> Back -> StepBack. No command
        # ever runs.
        ui = FakeDisksUI([SEL(0), SEL(4), SEL(6), SEL(1), SEL(9), SEL(3)])
        fake = FakeDisksRunner()
        with self.assertRaises(StepBack):
            self._run(ui, fake=fake)
        self.assertEqual(len(self._notice_entries(ui)), 1)
        self.assertFalse(any(cmd[0] in ("btrfs", "umount", "wipefs")
                             for cmd in fake.run_calls))

    def test_notice_shell_escape_reshows_notice(self):
        # Root-only-btrfs layout: shell escape on the notice runs the
        # shell and re-shows it; Continue then proceeds through
        # confirmation and mounting.
        ui = FakeDisksUI([SEL(0), SEL(4), SEL(6), MenuResult("shell"),
                          SEL(0), SEL(0), SEL(0)])
        with unittest.mock.patch.object(runner, "run_shell",
                                        return_value=0) as shell:
            result, fake = self._run(ui)
        shell.assert_called_once()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(self._notice_entries(ui)), 2)
        self.assertTrue(any(cmd[0] == "mount" for cmd in fake.run_calls))


class TestBtrfsSubvolumeExecution(unittest.TestCase):
    """Round 4 task 11: executing a both-btrfs layout, fully mocked."""

    def _step(self):
        return DisksStep(
            disk_fetcher=lambda ctx: [make_disk()],
            meminfo_reader=lambda: MEMINFO_16G,
            swaps_reader=lambda: "")

    def _run(self, ui, *, fake=None, state=None):
        fake = fake if fake is not None else FakeDisksRunner()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(runner, "capture_command", fake.capture_command), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            result = self._step().run(
                make_ctx(tmp, ui, state=state if state is not None else State()))
        return result, fake, buf.getvalue()

    # Editor walk to a both-btrfs layout: /home (3) -> Enable (0),
    # prompt "20"; /home (3) -> cycle filesystem (2) -> btrfs;
    # root cycle (4) -> btrfs; Finalize (6); confirm Yes (0);
    # intermediate Mount now (0). No notice screen appears.
    BOTH_BTRFS_EDITOR = [SEL(0), SEL(3), SEL(0), SEL(3), SEL(2), SEL(4)]

    def test_plain_both_btrfs_full_run_order_and_mount_verification(self):
        ui = FakeDisksUI(self.BOTH_BTRFS_EDITOR + [SEL(6), SEL(0), SEL(0)],
                         prompts=["20"])
        state = State()
        result, fake, _printed = self._run(
            ui, state=state,
            fake=FakeDisksRunner(parted_text=PARTED_PRINT_5))
        self.assertEqual(result.returncode, 0)
        self.assertTrue(state.data["disks"]["executed"])
        self.assertEqual(fake.run_calls, state.data["disks"]["plan"])
        plan = state.data["disks"]["plan"]
        # The dance is in the executed plan, in order, and the plan the
        # editor confirmed is exactly the built both-btrfs plan.
        disk = make_disk()
        layout = default_layout(disk, parse_meminfo_kib(MEMINFO_16G))
        layout.home = PartitionSpec("btrfs", 20480, enabled=True)
        layout.root.filesystem = "btrfs"
        self.assertEqual(plan, build_plan(disk, layout))
        # No notice screen: both are btrfs.
        self.assertFalse(any(entry[0] == "Notice"
                             for entry in ui.menus_seen))
        # The intermediate menu shows the phase 2 list -- including the
        # subvolume dance -- so "Mount now" commits to exactly it.
        intermediate = next(entry for entry in ui.menus_seen
                            if entry[0] == "Mount now?")
        info = "\n".join(line for section in intermediate[4]
                          for line in section)
        self.assertIn(shlex.join(["btrfs", "subvolume", "create",
                                  "/mnt/gentoo/@"]), info)
        self.assertIn(shlex.join(["mount", "-o", "subvol=@home",
                                  "/dev/sda4", "/mnt/gentoo/home"]), info)
        # Mount verification checks every mount command's target, in
        # mount order -- including the subvol remounts (the mountpoint
        # is the LAST argv element of an optioned mount command).
        mount_checks = [cmd[2] for kind, cmd in fake.events
                        if kind == "capture" and cmd[0] == "mountpoint"]
        self.assertEqual(mount_checks, [
            "/mnt/gentoo", "/mnt/gentoo", "/mnt/gentoo/efi",
            "/mnt/gentoo/boot", "/mnt/gentoo/home", "/mnt/gentoo/home"])

    def test_encrypted_both_btrfs_full_run_uses_mapper_devices(self):
        # Same walk plus the encryption toggle (5) before Finalize.
        ui = FakeDisksUI(self.BOTH_BTRFS_EDITOR + [SEL(5), SEL(6),
                                                    SEL(0), SEL(0)],
                         prompts=["20"])
        state = State()
        result, fake, _printed = self._run(
            ui, state=state,
            fake=FakeDisksRunner(parted_text=PARTED_PRINT_5))
        self.assertEqual(result.returncode, 0)
        self.assertTrue(state.data["disks"]["executed"])
        self.assertEqual(fake.run_calls, state.data["disks"]["plan"])
        plan = state.data["disks"]["plan"]
        # The dance runs on the mapper devices, after luksOpen+mkfs.
        self.assertIn(["btrfs", "subvolume", "create", "/mnt/gentoo/@"],
                      plan)
        self.assertIn(["mount", "-o", "subvol=@", "/dev/mapper/root",
                       "/mnt/gentoo"], plan)
        self.assertIn(["btrfs", "subvolume", "create",
                       "/mnt/gentoo/home/@home"], plan)
        self.assertIn(["mount", "-o", "subvol=@home", "/dev/mapper/home",
                       "/mnt/gentoo/home"], plan)
        # The subvolume commands sit after the luksOpen/mkfs block.
        self.assertLess(plan.index(["cryptsetup", "luksOpen", "/dev/sda5",
                                    "root"]),
                        plan.index(["mount", "-o", "subvol=@",
                                    "/dev/mapper/root", "/mnt/gentoo"]))

    def test_subvolume_create_failure_stops_with_subvolumes_stage(self):
        # A failing 'btrfs subvolume create' stops execution; the
        # failure summary names the 'subvolumes' stage and nothing is
        # recorded as executed.
        # ...Finalize (6) -> confirm Yes (0) -> intermediate Mount now
        # (0); phase 2 then fails at the first subvolume create.
        ui = FakeDisksUI(self.BOTH_BTRFS_EDITOR + [SEL(6), SEL(0), SEL(0)],
                         prompts=["20"])
        state = State()
        result, fake, _printed = self._run(
            ui, state=state,
            fake=FakeDisksRunner(
                parted_text=PARTED_PRINT_5,
                run_rc={("btrfs", "subvolume", "create",
                        "/mnt/gentoo/@"): 1}))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(fake.run_calls[-1],
                         ["btrfs", "subvolume", "create", "/mnt/gentoo/@"])
        self.assertIn("subvolumes", result.summary)
        # Phase 1 succeeded (partitioned recorded), phase 2 did not.
        self.assertTrue(state.data["disks"]["partitioned"])
        self.assertNotIn("executed", state.data["disks"])


class TestPhaseBoundaryMarkers(unittest.TestCase):
    """Round 4 task 5: phase-boundary markers go into the step log.

    Fully mocked like :class:`TestExecution`: no real command is ever
    spawned. ``runner.log_message`` is wrapped (not replaced) so the
    markers are still written to a real step log file in the temp dir,
    while a ``("logmsg", message)`` event is recorded in
    ``fake.events`` to assert ordering against run/capture events.
    """

    MARKER_P1 = "=== phase boundary: phase 1 complete for /dev/sda ==="
    MARKER_P2 = "=== phase boundary: phase 2 starting ==="

    def _step(self):
        return DisksStep(
            disk_fetcher=lambda ctx: [make_disk()],
            meminfo_reader=lambda: MEMINFO_16G,
            swaps_reader=lambda: "")

    def _expected_plan(self):
        disk = make_disk()
        return build_plan(disk, default_layout(disk, parse_meminfo_kib(MEMINFO_16G)))

    def _run(self, ui, *, fake=None, state=None):
        fake = fake if fake is not None else FakeDisksRunner()
        real_log_message = runner.log_message
        marker_log_paths = []

        def recording_log_message(message, **kwargs):
            fake.events.append(("logmsg", message))
            marker_log_paths.append(Path(kwargs["log_path"]))
            return real_log_message(message, **kwargs)

        # Run inline so the temp log files can be inspected before the
        # temp dir is deleted on return.
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(runner, "capture_command", fake.capture_command), \
                unittest.mock.patch.object(runner, "log_message", recording_log_message), \
                contextlib.redirect_stdout(io.StringIO()):
            result = self._step().run(
                make_ctx(tmp, ui, state=state if state is not None else State()))
            log_files = sorted(Path(tmp).glob("*.log"))
            log_texts = {p.name: p.read_text(encoding="utf-8") for p in log_files}
        return result, fake, log_files, log_texts, marker_log_paths

    def test_phase1_complete_marker_after_last_phase1_command(self):
        # drive -> Finalize -> Yes -> Mount now.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)])
        result, fake, _logs, _texts, _paths = self._run(ui)
        self.assertEqual(result.returncode, 0)
        phase1, phase2 = split_plan(self._expected_plan())
        self.assertIn(("logmsg", self.MARKER_P1), fake.events)
        idx = fake.events.index(("logmsg", self.MARKER_P1))
        runs_before = [cmd for kind, cmd in fake.events[:idx] if kind == "run"]
        runs_after = [cmd for kind, cmd in fake.events[idx:] if kind == "run"]
        # The marker comes after every phase 1 command (pre-flight runs
        # nothing on a clean system) and before any phase 2 command.
        self.assertEqual(runs_before, phase1)
        self.assertEqual(runs_after, phase2)

    def test_mount_now_writes_phase2_marker_before_phase2_commands(self):
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)])
        result, fake, _logs, _texts, _paths = self._run(ui)
        self.assertEqual(result.returncode, 0)
        _phase1, phase2 = split_plan(self._expected_plan())
        self.assertIn(("logmsg", self.MARKER_P2), fake.events)
        idx1 = fake.events.index(("logmsg", self.MARKER_P1))
        idx2 = fake.events.index(("logmsg", self.MARKER_P2))
        self.assertLess(idx1, idx2)
        # No command runs between the two markers (only the menu in
        # between), and the phase-2 marker precedes every phase 2
        # command.
        self.assertNotIn("run", [kind for kind, _ in fake.events[idx1 + 1:idx2]])
        runs_after = [cmd for kind, cmd in fake.events[idx2:] if kind == "run"]
        self.assertEqual(runs_after, phase2)

    def test_back_path_writes_no_phase2_marker(self):
        # Finalize -> Yes -> Back to partitioning (1) -> editor Back
        # (9) -> drive -> Back -> StepBack (Round 4 task 6).
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(1), SEL(9), SEL(3)])
        fake = FakeDisksRunner()
        with self.assertRaises(StepBack):
            self._run(ui, fake=fake)
        self.assertIn(("logmsg", self.MARKER_P1), fake.events)
        self.assertNotIn(("logmsg", self.MARKER_P2), fake.events)
        _phase1, phase2 = split_plan(self._expected_plan())
        self.assertFalse(any(cmd in phase2 for cmd in fake.run_calls))

    def test_quit_key_writes_no_phase2_marker(self):
        # Round 4 task 6: the intermediate menu has no exit path --
        # the quit key is ignored and the menu re-shown; leaving via
        # Back writes no phase 2 marker either.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), MenuResult("quit"),
                          SEL(1), SEL(9), SEL(3)])
        fake = FakeDisksRunner()
        with self.assertRaises(StepBack):
            self._run(ui, fake=fake)
        self.assertIn(("logmsg", self.MARKER_P1), fake.events)
        self.assertNotIn(("logmsg", self.MARKER_P2), fake.events)
        _phase1, phase2 = split_plan(self._expected_plan())
        self.assertFalse(any(cmd in phase2 for cmd in fake.run_calls))

    def test_phase1_failure_writes_no_markers(self):
        # A phase 1 failure must not produce a "phase 1 complete"
        # marker, and of course never a phase 2 one.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0)])
        result, fake, _logs, _texts, _paths = self._run(
            ui, fake=FakeDisksRunner(
                run_rc={("wipefs", "-a", "/dev/sda"): 2}))
        self.assertEqual(result.returncode, 2)
        self.assertNotIn(("logmsg", self.MARKER_P1), fake.events)
        self.assertNotIn(("logmsg", self.MARKER_P2), fake.events)

    def test_markers_share_the_one_step_log_file(self):
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0), SEL(0), SEL(0)])
        result, fake, log_files, log_texts, marker_paths = self._run(ui)
        self.assertEqual(result.returncode, 0)
        # Exactly one step log file for the whole run...
        self.assertEqual(len(log_files), 1)
        step_log = log_files[0]
        self.assertEqual(result.log_path, step_log)
        # ...and every runner call, marker write and result record
        # targets that same file.
        self.assertEqual(set(fake.log_paths) | set(marker_paths), {step_log})
        text = log_texts[step_log.name]
        self.assertIn(self.MARKER_P1 + "\n", text)
        self.assertIn(self.MARKER_P2 + "\n", text)
        # In-file order: phase 1 marker before phase 2 marker.
        self.assertLess(text.index(self.MARKER_P1), text.index(self.MARKER_P2))


class TestManualPath(unittest.TestCase):
    def _step(self):
        return DisksStep(disk_fetcher=lambda ctx: [make_disk()],
                         meminfo_reader=lambda: MEMINFO_16G,
                         swaps_reader=lambda: "")

    def test_manual_confirmed_records_manual_and_succeeds(self):
        # Drive: Do it manually (1). Confirm: Yes (0).
        ui = FakeDisksUI([SEL(1), SEL(0)])
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_shell", return_value=0) as shell:
            result = self._step().run(make_ctx(tmp, ui, state=state))
        shell.assert_called_once()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(state.data["disks"], {"manual": True})

    def test_manual_completion_clears_stage_guard_flags(self):
        # Tasks 15+16: the manual path is a successful completion too, so
        # it clears BOTH stage cycle guards as well.
        state = State()
        state.data["stage"] = {"downloaded": True, "extracted": True,
                               "stage_file": "x.tar.xz"}
        ui = FakeDisksUI([SEL(1), SEL(0)])
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_shell", return_value=0):
            result = self._step().run(make_ctx(tmp, ui, state=state))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(state.data["disks"], {"manual": True})
        self.assertEqual(state.data["stage"]["extracted"], False)
        self.assertEqual(state.data["stage"]["downloaded"], False)
        self.assertEqual(state.data["stage"]["stage_file"], "x.tar.xz")

    def test_manual_declined_returns_to_drive_screen(self):
        # Manual -> No -> drive screen again -> Back (3) -> StepBack
        # (Round 4 task 6: setup screens have no exit path).
        ui = FakeDisksUI([SEL(1), SEL(1), SEL(3)])
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_shell", return_value=0):
            with self.assertRaises(StepBack):
                self._step().run(make_ctx(tmp, ui, state=state))
        self.assertNotIn("disks", state.data)
        self.assertEqual(len(ui.menus_seen), 3)  # drive, confirm, drive again

    def test_dry_run_manual_spawns_no_shell(self):
        ui = FakeDisksUI([SEL(1), SEL(0)])
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "run") as sub_run:
            result = self._step().run(make_ctx(tmp, ui, dry_run=True, state=state))
        sub_run.assert_not_called()
        self.assertEqual(result.returncode, 0)
        self.assertTrue(state.data["disks"]["manual"])


if __name__ == "__main__":
    unittest.main()
