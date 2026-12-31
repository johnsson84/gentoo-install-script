import contextlib
import io
import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gentoo_install import runner  # noqa: E402
from gentoo_install.runner import CaptureResult  # noqa: E402
from gentoo_install.state import State  # noqa: E402
from gentoo_install.steps.disks import (  # noqa: E402
    BOOT_SIZE_MIB, Disk, DisksStep, DiskLayout, EFI_SIZE_MIB, LSBLK_CMD,
    PartitionInfo, PartitionSpec, build_plan, default_layout, drive_menu_item,
    format_plan, parse_lsblk_json, parse_meminfo_kib, parse_size_mib,
    partition_device, root_size_mib, swap_default_gib, validate_layout,
)
from gentoo_install.ui import MenuResult  # noqa: E402
from gentoo_install.wizard import StepContext  # noqa: E402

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
        self.menus_seen.append((plain_title, list(items),
                                list(kwargs.get("info_lines", ())),
                                kwargs.get("selected", 0)))
        return self._menus.pop(0)

    def prompt(self, text, *, default=None):
        self.prompts_seen.append((text, default))
        if not self._prompts:
            raise AssertionError("unexpected prompt: " + text)
        return self._prompts.pop(0)

    def close(self):
        pass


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

    def test_format_plan_numbers_commands_and_marks_preview(self):
        disk, layout, plan = self._plan()
        lines = format_plan(disk, layout, plan)
        self.assertIn("preview only", lines[0])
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
        ui = FakeDisksUI([SEL(2)])  # no disks: Exit is index 2
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(
                    runner, "capture_command",
                    return_value=CaptureResult(command=list(LSBLK_CMD), returncode=0,
                                               stdout="", stderr="",
                                               log_path=Path(tmp) / "lsblk.log",
                                               dry_run=True)):
            result = DisksStep().run(make_ctx(tmp, ui, dry_run=True))
        self.assertEqual(result.returncode, 1)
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
    def _step(self):
        return DisksStep(
            disk_fetcher=lambda ctx: [make_disk()],
            meminfo_reader=lambda: MEMINFO_16G)

    def test_finalize_confirmed_builds_plan_only_and_records_state(self):
        # Drive: pick sda. Editor: Finalize (6). Confirm: Yes.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(0)])
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "run") as sub_run, \
                unittest.mock.patch.object(runner.subprocess, "Popen") as popen, \
                unittest.mock.patch.object(runner, "run_command") as run_cmd, \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            result = self._step().run(make_ctx(tmp, ui, state=state))
        sub_run.assert_not_called()
        popen.assert_not_called()
        run_cmd.assert_not_called()
        self.assertEqual(result.returncode, 0)
        self.assertIn("preview", result.summary)
        self.assertIn("nothing was executed", result.summary)
        self.assertIn("wipefs -a /dev/sda", buf.getvalue())
        self.assertIn("1. wipefs", buf.getvalue())
        recorded = state.data["disks"]
        self.assertFalse(recorded["manual"])
        self.assertEqual(recorded["disk"], "sda")
        self.assertEqual(recorded["plan"][0], ["wipefs", "-a", "/dev/sda"])
        self.assertEqual(recorded["layout"]["root"]["size_mib"],
                         512 * 1024 - (2048 + 2048 + 8 * 1024))
        # The editor warned about... no partitions here, but info shown.
        self.assertEqual(ui.menus_seen[0][1][0], drive_menu_item(make_disk()))

    def test_cycle_root_filesystem_and_efi_size_then_finalize(self):
        # Editor: cycle / (4), set /efi size (0) -> prompt "4", Finalize, Yes.
        ui = FakeDisksUI([SEL(0), SEL(4), SEL(0), SEL(6), SEL(0)], prompts=["4"])
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()):
            result = self._step().run(make_ctx(tmp, ui, state=state))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(state.data["disks"]["layout"]["root"]["filesystem"], "btrfs")
        self.assertEqual(state.data["disks"]["layout"]["efi"]["size_mib"], 4096)
        self.assertIn(["mkfs.btrfs", "/dev/sda4"], state.data["disks"]["plan"])

    def test_invalid_size_keeps_value_and_shows_error(self):
        # Set /efi to "bogus" (error shown on redraw), then Exit.
        ui = FakeDisksUI([SEL(0), SEL(0), SEL(9)], prompts=["bogus"])
        with tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()):
            result = self._step().run(make_ctx(tmp, ui))
        self.assertEqual(result.returncode, 1)  # Exit without finalizing
        self.assertEqual(len(ui.menus_seen), 3)  # drive, editor, redrawn editor
        self.assertTrue(any("Invalid size" in line for line in ui.menus_seen[2][2]))

    def test_finalize_declined_stays_in_editor(self):
        # Finalize -> No, then Exit.
        ui = FakeDisksUI([SEL(0), SEL(6), SEL(1), SEL(9)])
        with tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()):
            result = self._step().run(make_ctx(tmp, ui))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(ui.menus_seen), 4)  # drive, editor, confirm, editor

    def test_swap_disable_via_submenu(self):
        # Swap submenu (2) -> Disable (1), Finalize, Yes.
        ui = FakeDisksUI([SEL(0), SEL(2), SEL(1), SEL(6), SEL(0)])
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()):
            result = self._step().run(make_ctx(tmp, ui, state=state))
        self.assertEqual(result.returncode, 0)
        self.assertFalse(state.data["disks"]["layout"]["swap"]["enabled"])
        self.assertFalse(any("mkswap" in " ".join(c)
                             for c in state.data["disks"]["plan"]))

    def test_enable_home_prompts_for_size_immediately(self):
        # Editor: /home (3) -> Enable (0) -> prompt "20", Finalize, Yes.
        ui = FakeDisksUI([SEL(0), SEL(3), SEL(0), SEL(6), SEL(0)], prompts=["20"])
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()):
            result = self._step().run(make_ctx(tmp, ui, state=state))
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
        # then Finalize (6) is blocked by validation, then Exit (9).
        ui = FakeDisksUI([SEL(0), SEL(3), SEL(0), SEL(6), SEL(9)], prompts=[None])
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()):
            result = self._step().run(make_ctx(tmp, ui, state=state))
        self.assertEqual(result.returncode, 1)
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
        ui = FakeDisksUI([SEL(0), SEL(8), SEL(9)])  # Shell escape row, then Exit
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_shell", return_value=0) as shell:
            result = self._step().run(make_ctx(tmp, ui))
        shell.assert_called_once()
        self.assertEqual(result.returncode, 1)

    def test_partition_warning_shown_for_disk_with_partitions(self):
        step = DisksStep(disk_fetcher=lambda ctx: [
            make_disk(partitions=(PartitionInfo("sda1", 512, "512M", "vfat"),))],
            meminfo_reader=lambda: MEMINFO_16G)
        ui = FakeDisksUI([SEL(0), SEL(9)])
        with tempfile.TemporaryDirectory() as tmp:
            step.run(make_ctx(tmp, ui))
        editor_info = ui.menus_seen[1][2]
        self.assertTrue(any("WARNING" in line and "existing partition"
                            in line for line in editor_info))


class TestEditorViaRealPlainTextUI(unittest.TestCase):
    def test_drive_to_finalize_through_plain_text_ui(self):
        # Drive: "1"; editor: "7" (Finalize); confirmation: "1" (Yes).
        answers = iter(["1", "7", "1"])
        from gentoo_install.ui import PlainTextUI
        ui = PlainTextUI(input_func=lambda _prompt: next(answers),
                         print_func=lambda *a, **k: None,
                         size_func=lambda: (24, 80))
        step = DisksStep(disk_fetcher=lambda ctx: [make_disk()],
                         meminfo_reader=lambda: MEMINFO_16G)
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            result = step.run(make_ctx(tmp, ui, state=state))
        self.assertEqual(result.returncode, 0)
        self.assertIn("1. wipefs -a /dev/sda", buf.getvalue())
        self.assertEqual(state.data["disks"]["disk"], "sda")


class TestManualPath(unittest.TestCase):
    def _step(self):
        return DisksStep(disk_fetcher=lambda ctx: [make_disk()],
                         meminfo_reader=lambda: MEMINFO_16G)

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

    def test_manual_declined_returns_to_drive_screen(self):
        # Manual -> No -> drive screen again -> Exit.
        ui = FakeDisksUI([SEL(1), SEL(1), SEL(3)])
        state = State()
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner, "run_shell", return_value=0):
            result = self._step().run(make_ctx(tmp, ui, state=state))
        self.assertEqual(result.returncode, 1)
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
