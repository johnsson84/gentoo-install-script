import contextlib
import io
import shutil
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
from gentoo_install import state as state_module  # noqa: E402
from gentoo_install.runner import RunResult  # noqa: E402
from gentoo_install.state import State  # noqa: E402
from gentoo_install.steps import stage as stage_mod  # noqa: E402
from gentoo_install.steps.stage import (  # noqa: E402
    CHRONYD_CMD, LINKS_URL, MIRRORS, MOUNT_POINT, RERUN_BACK_LABEL,
    STAGE_ALREADY_COMPLETE_SUMMARY,
    StageFileStep, StageRunResult, classify_manual_download, download_tool,
    edit_makeconf, find_stage_files, human_size, is_mounted,
    is_systemd_stagefile, makeopts_value, parse_pointer_text, pointer_url,
    ram_gib_from_meminfo, stage_download_url,
)
from gentoo_install.ui import (  # noqa: E402
    MenuResult, QUIT_HINT, SECTION_SEPARATOR,
)
from gentoo_install.wizard import StepContext  # noqa: E402

SEL = lambda i: MenuResult("select", i)  # noqa: E731


class QuietTestCase(unittest.TestCase):
    """Keeps step stdout noise (date prints, dry-run notices) off the console.

    The step prints the pre/post-sync date and dry-run notices on the
    real terminal while the TUI is suspended; tests that do not assert
    on stdout still should not litter the suite output. Tests that DO
    assert on output nest their own redirect_stdout inside this one.
    """

    def setUp(self):
        self._quiet = io.StringIO()
        self._redirect = contextlib.redirect_stdout(self._quiet)
        self._redirect.__enter__()
        self.addCleanup(self._redirect.__exit__, None, None, None)

MOUNTS_MOUNTED = (
    "sysfs /sys sysfs rw,relatime 0 0\n"
    "rootfs / rootfs rw 0 0\n"
    "/dev/nvme0n1p3 /mnt/gentoo ext4 rw,relatime 0 0\n"
    "/dev/nvme0n1p1 /mnt/gentoo/efi vfat rw,relatime 0 0\n"
    "tmpfs /dev/shm tmpfs rw,relatime 0 0\n"
)
MOUNTS_NOT_MOUNTED = (
    "sysfs /sys sysfs rw,relatime 0 0\n"
    "rootfs / rootfs rw 0 0\n"
    "/dev/nvme0n1p1 /mnt/gentoo/efi vfat rw,relatime 0 0\n"  # submount only
    "tmpfs /dev/shm tmpfs rw,relatime 0 0\n"
)

# Real pointer-file shape: comments, the stage3 line, PGP-style extras.
POINTER_TEXT = (
    "# latest-stage3-amd64-openrc.txt\n"
    "20261231T001550Z/stage3-amd64-openrc-20261231T001550Z.tar.xz "
    "277937180\n"
    "20261231T001550Z/stage3-amd64-openrc-20261231T001550Z.tar.xz.asc "
    "836\n"
)
POINTER_TEXT_DESKTOP = (
    "# latest-stage3-amd64-desktop-openrc.txt\n"
    "20261231T001550Z/stage3-amd64-desktop-openrc-20261231T001550Z"
    ".tar.xz 910851796\n"
)
POINTER_TEXT_TWO_LINES = (
    "20260101T000000Z/stage3-amd64-openrc-20260101T000000Z.tar.xz 111\n"
    "20261231T001550Z/stage3-amd64-openrc-20261231T001550Z.tar.xz "
    "277937180\n"
)

MEMINFO_16G = "MemTotal:       16777216 kB\nMemFree: 1000000 kB\n"
MEMINFO_12G = "MemTotal:       12582912 kB\n"
MEMINFO_15 = "MemTotal:       15663104 kB\n"  # 14.94 GiB -> rounds to 15


class FakeStageRunner:
    """Records run_command calls; never spawns anything.

    ``rc`` maps command[0] -> exit code (default 0). ``create_files``
    makes wget/curl success create their destination file, so the
    download->delete flow can be exercised against a tmp directory.
    """

    def __init__(self, *, rc=None, create_files=False):
        self.rc = dict(rc or {})
        self.calls = []  # (argv, kwargs) per run_command call
        self.create_files = create_files

    def run_command(self, argv, **kwargs):
        command = list(argv)
        self.calls.append((command, kwargs))
        rc = self.rc.get(command[0], 0)
        if self.create_files and rc == 0 and command[0] in ("wget", "curl"):
            flag = "-O" if command[0] == "wget" else "-o"
            dest = Path(command[command.index(flag) + 1])
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"x" * 10)
        return RunResult(command=command, returncode=rc,
                         log_path=Path(kwargs["log_path"]),
                         dry_run=kwargs.get("dry_run", False))

    @property
    def argvs(self):
        return [command for command, _kwargs in self.calls]

    def find(self, program):
        """(argv, kwargs) of the first call running ``program``, or None."""
        for command, kwargs in self.calls:
            if command[0] == program:
                return command, kwargs
        return None


class MenusExhausted(Exception):
    """Test harness: the queued menus ran out (task 17).

    It stands in for the process being killed at exactly that point: the
    Ctrl+C-resume tests raise it ON PURPOSE (everything the step
    persisted through ``ctx.save`` must already be on disk when it
    fires). For every other test it is an error, exactly like the
    AssertionError it replaces -- an over-driven test fails loudly.
    """


class FakeStageUI:
    """Plays back queued menu outcomes; records every menu visit."""

    def __init__(self, menus=()):
        self._menus = list(menus)
        self.menus_seen = []  # (plain_title, items, info_lines, selected,
        #                        info_sections, quit_hint)

    @contextlib.contextmanager
    def suspended(self):
        yield

    def show_menu(self, art_lines, plain_title, items, **kwargs):
        self.menus_seen.append((plain_title, list(items),
                                list(kwargs.get("info_lines", ())),
                                kwargs.get("selected", 0),
                                [list(section)
                                 for section in (kwargs.get("info_sections")
                                                or ())],
                                kwargs.get("quit_hint")))
        if not self._menus:
            raise MenusExhausted("more menus shown than queued: "
                                + plain_title)
        return self._menus.pop(0)

    def prompt(self, text, *, default=None):
        raise AssertionError("unexpected prompt: " + text)

    def close(self):
        pass


def sections_text(entry):
    """Join every line of a FakeStageUI recording's info sections."""
    return "\n".join(line for section in entry[4] for line in section)


class FakeKeysStdscr:
    """Minimal stdscr stand-in: records addstr calls, replays queued keys."""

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


def make_step(tmp, *, mounts_text=MOUNTS_MOUNTED, meminfo=MEMINFO_16G,
              threads=8, pointer_text=POINTER_TEXT, pointer_raises=None,
              stage_dir=None, mounts_raises=None):
    """A StageFileStep wired entirely to fixtures (no real I/O)."""
    fetched_urls = []

    def pointer_fetcher(url):
        fetched_urls.append(url)
        if pointer_raises is not None:
            raise pointer_raises
        return pointer_text

    def mounts_reader():
        if mounts_raises is not None:
            raise mounts_raises
        return mounts_text

    return StageFileStep(
        mounts_reader=mounts_reader,
        meminfo_reader=lambda: meminfo,
        cpu_count_fn=lambda: threads,
        pointer_fetcher=pointer_fetcher,
        stage_dir=stage_dir if stage_dir is not None else Path(tmp),
    ), fetched_urls


def make_ctx(tmp, ui, *, dry_run=False, state=None):
    return StepContext(dry_run=dry_run, log_dir=Path(tmp),
                       suspended=contextlib.nullcontext, ui=ui,
                       state=state if state is not None else State())


class TestParsePointerText(QuietTestCase):
    def test_real_format_with_comment_and_pgp_line(self):
        # The .asc (PGP) line must be ignored; the stage3 line parsed.
        self.assertEqual(
            parse_pointer_text(POINTER_TEXT),
            ("20261231T001550Z/stage3-amd64-openrc-20261231T001550Z"
             ".tar.xz",
             "stage3-amd64-openrc-20261231T001550Z.tar.xz", 277937180))

    def test_desktop_variant_size(self):
        parsed = parse_pointer_text(POINTER_TEXT_DESKTOP)
        self.assertEqual(parsed[1],
                         "stage3-amd64-desktop-openrc-20261231T001550Z"
                         ".tar.xz")
        self.assertEqual(parsed[2], 910851796)

    def test_last_matching_line_wins(self):
        parsed = parse_pointer_text(POINTER_TEXT_TWO_LINES)
        self.assertEqual(parsed[2], 277937180)
        self.assertIn("20261231T001550Z", parsed[0])

    def test_malformed_input_returns_none(self):
        for text in ("", "garbage", "onefield\n", "# only a comment\n",
                     "path/to/file.txt 123\n",
                     "path/stage3-amd64-openrc-x.tar.xz notanumber\n",
                     "path/stage3-amd64-openrc-x.tar.gz 123\n"):
            with self.subTest(text=text):
                self.assertIsNone(parse_pointer_text(text))


class TestUrls(QuietTestCase):
    def test_pointer_url_both_variants(self):
        base = "https://ftp.lysator.liu.se/gentoo/"
        self.assertEqual(
            pointer_url(base, "openrc"),
            base + "releases/amd64/autobuilds/"
                  "latest-stage3-amd64-openrc.txt")
        self.assertEqual(
            pointer_url(base, "desktop-openrc"),
            base + "releases/amd64/autobuilds/"
                  "latest-stage3-amd64-desktop-openrc.txt")

    def test_pointer_url_tolerates_missing_trailing_slash(self):
        self.assertEqual(
            pointer_url("https://gentoo.osuosl.org", "openrc"),
            "https://gentoo.osuosl.org/releases/amd64/autobuilds/"
            "latest-stage3-amd64-openrc.txt")

    def test_stage_download_url(self):
        base = "https://mirrors.aliyun.com/gentoo/"
        relpath = "20261231T001550Z/stage3-amd64-openrc-20261231T001550Z.tar.xz"
        self.assertEqual(
            stage_download_url(base, relpath), base
            + "releases/amd64/autobuilds/" + relpath)
        # A leading slash on the relpath must not double up.
        self.assertEqual(
            stage_download_url(base, "/" + relpath),
            stage_download_url(base, relpath))


class TestMakeoptsValue(QuietTestCase):
    def test_lead_examples(self):
        self.assertEqual(makeopts_value(8, 16), 7)   # -j7 -l7
        self.assertEqual(makeopts_value(32, 12), 6)  # -j6 -l6

    def test_j_equals_l_value_used_for_both(self):
        # The rule computes ONE value; the step formats "-jN -lN".
        value = makeopts_value(8, 16)
        self.assertEqual(f"-j{value} -l{value}", "-j7 -l7")

    def test_boundary_ram_maxes_all_threads(self):
        # floor(RAM/2) == threads -> RAM could max all threads -> T-1.
        self.assertEqual(makeopts_value(8, 16), 7)
        self.assertEqual(makeopts_value(16, 32), 15)
        self.assertEqual(makeopts_value(64, 128), 63)

    def test_small_ram_uses_half(self):
        self.assertEqual(makeopts_value(9, 16), 8)  # floor(16/2)=8 < 9
        self.assertEqual(makeopts_value(4, 7), 3)   # floor(7/2)=3 < 4
        self.assertEqual(makeopts_value(128, 8), 4)

    def test_at_least_one(self):
        self.assertEqual(makeopts_value(4, 1), 1)   # floor(1/2)=0 -> 1
        self.assertEqual(makeopts_value(1, 16), 1)  # T-1=0 -> 1
        self.assertEqual(makeopts_value(1, 1), 1)
        self.assertEqual(makeopts_value(1, 0), 1)
        self.assertEqual(makeopts_value(0, 16), 1)


class TestRamGibFromMeminfo(QuietTestCase):
    def test_exact_gib(self):
        self.assertEqual(ram_gib_from_meminfo(MEMINFO_16G), 16)
        self.assertEqual(ram_gib_from_meminfo(MEMINFO_12G), 12)

    def test_rounds_to_nearest_gib(self):
        self.assertEqual(ram_gib_from_meminfo(MEMINFO_15), 15)  # 14.94

    def test_missing_memtotal_raises(self):
        with self.assertRaises(ValueError):
            ram_gib_from_meminfo("MemFree: 100 kB\n")


class TestEditMakeconf(QuietTestCase):
    def test_absent_file_gets_the_three_lines(self):
        result = edit_makeconf("", jobs="-j7 -l7")
        self.assertEqual(result.splitlines(), [
            'COMMON_FLAGS="-march=native -O2 -pipe"',
            'MAKEOPTS="-j7 -l7"',
            'RUSTFLAGS="${RUSTFLAGS} -C target-cpu=native"',
        ])
        self.assertTrue(result.endswith("\n"))

    def test_existing_active_common_flags_gains_march_at_front(self):
        text = ('COMMON_FLAGS="-O2 -pipe"\n'
                'MAKEOPTS="-j1"\n'
                'CHOST="x86_64-pc-linux-gnu"\n')
        result = edit_makeconf(text, jobs="-j7 -l7")
        self.assertTrue(result.startswith(
            'COMMON_FLAGS="-march=native -O2 -pipe"'))
        # Unrelated content preserved byte-for-byte.
        self.assertIn('CHOST="x86_64-pc-linux-gnu"', result)

    def test_existing_common_flags_with_march_untouched(self):
        text = 'COMMON_FLAGS="-march=native -O2 -pipe"\n'
        result = edit_makeconf(text, jobs="-j7 -l7")
        self.assertIn('COMMON_FLAGS="-march=native -O2 -pipe"\n', result)

    def test_existing_active_makeopts_value_replaced(self):
        text = 'MAKEOPTS="-j1"\n'
        result = edit_makeconf(text, jobs="-j7 -l7")
        self.assertIn('MAKEOPTS="-j7 -l7"', result)
        self.assertNotIn('-j1', result)

    def test_commented_only_lines_stay_comments_and_lines_appended(self):
        text = '#MAKEOPTS="-j1"\n#RUSTFLAGS="x"\n#COMMON_FLAGS="-O2"\n'
        result = edit_makeconf(text, jobs="-j7 -l7")
        self.assertEqual(result.splitlines()[:3], [
            '#MAKEOPTS="-j1"', '#RUSTFLAGS="x"', '#COMMON_FLAGS="-O2"',
        ])
        self.assertEqual(result.splitlines()[3:], [
            'COMMON_FLAGS="-march=native -O2 -pipe"',
            'MAKEOPTS="-j7 -l7"',
            'RUSTFLAGS="${RUSTFLAGS} -C target-cpu=native"',
        ])

    def test_existing_active_rustflags_left_alone(self):
        text = 'RUSTFLAGS="-C target-cpu=x"\n'
        result = edit_makeconf(text, jobs="-j7 -l7")
        self.assertIn('RUSTFLAGS="-C target-cpu=x"', result)
        self.assertEqual(result.count("RUSTFLAGS"), 1)

    def test_unrelated_content_preserved_byte_for_byte(self):
        text = ('# comment\nUSE="-X"\n\nEMERGE_DEFAULT_ARGS="--verbose"\n')
        result = edit_makeconf(text, jobs="-j2 -l2")
        for line in text.splitlines():
            self.assertIn(line, result.splitlines())

    def test_trailing_newline_behaviour(self):
        # No trailing newline in input -> one added; existing kept.
        self.assertTrue(edit_makeconf("MAKEOPTS=\"-j1\"", jobs="-j1 -l1")
                        .endswith("\n"))
        text = 'MAKEOPTS="-j1"\n'
        result = edit_makeconf(text, jobs="-j7 -l7")
        self.assertFalse(result.endswith("\n\n"))

    def test_indented_active_line_keeps_indent(self):
        text = '   MAKEOPTS="-j1"\n'
        result = edit_makeconf(text, jobs="-j7 -l7")
        self.assertIn('   MAKEOPTS="-j7 -l7"', result)


class TestMountCheck(QuietTestCase):
    def test_mounted(self):
        self.assertTrue(is_mounted(MOUNTS_MOUNTED, MOUNT_POINT))

    def test_not_mounted(self):
        self.assertFalse(is_mounted(MOUNTS_NOT_MOUNTED, MOUNT_POINT))

    def test_submount_does_not_count(self):
        text = "/dev/sda1 /mnt/gentoo/efi vfat rw 0 0\n"
        self.assertFalse(is_mounted(text, MOUNT_POINT))

    def test_empty(self):
        self.assertFalse(is_mounted("", MOUNT_POINT))


class TestStageFileDiscovery(QuietTestCase):
    def test_find_stage_files_sorted_glob(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(find_stage_files(tmp), [])
            for name in ("stage3-amd64-openrc-b.tar.xz",
                         "stage3-amd64-openrc-a.tar.xz",
                         "not-a-stage.txt"):
                (Path(tmp) / name).write_text("x")
            self.assertEqual(
                find_stage_files(tmp),
                ["stage3-amd64-openrc-a.tar.xz",
                 "stage3-amd64-openrc-b.tar.xz"])

    def test_find_stage_files_missing_directory(self):
        self.assertEqual(
            find_stage_files("/nonexistent-gentoo-stage-dir"), [])

    def test_classify_manual_download(self):
        self.assertEqual(classify_manual_download([]), "none")
        self.assertEqual(classify_manual_download(["one.tar.xz"]), "ok")
        self.assertEqual(
            classify_manual_download(["a.tar.xz", "b.tar.xz"]), "several")

    def test_is_systemd_stagefile(self):
        self.assertTrue(is_systemd_stagefile(
            "stage3-amd64-systemd-20261231T001550Z.tar.xz"))
        self.assertFalse(is_systemd_stagefile(
            "stage3-amd64-openrc-20261231T001550Z.tar.xz"))


class TestDownloadToolOrder(QuietTestCase):
    def test_wget_first(self):
        with unittest.mock.patch.object(
                shutil, "which", lambda name: f"/usr/bin/{name}"):
            self.assertEqual(download_tool(), "wget")

    def test_curl_when_no_wget(self):
        def which(name):
            return None if name == "wget" else f"/usr/bin/{name}"
        with unittest.mock.patch.object(shutil, "which", which):
            self.assertEqual(download_tool(), "curl")

    def test_urllib_when_nothing(self):
        with unittest.mock.patch.object(shutil, "which", lambda name: None):
            self.assertEqual(download_tool(), "urllib")


class TestHumanSize(QuietTestCase):
    def test_mib_and_gib(self):
        self.assertEqual(human_size(277937180), "265.1 MiB")
        self.assertEqual(human_size(910851796), "868.7 MiB")
        self.assertEqual(human_size(2 * 1024 ** 3), "2.0 GiB")


class TestStepEntryGuards(QuietTestCase):
    def test_unmounted_target_fails_before_any_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = FakeStageUI()
            fake = FakeStageRunner()
            step, _urls = make_step(tmp, mounts_text=MOUNTS_NOT_MOUNTED)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui))
            self.assertEqual(result.returncode, 1)
            self.assertIn("not mounted", result.summary)
            self.assertIn("Preparing the disks", result.summary)
            self.assertEqual(fake.calls, [])  # no chronyd, nothing
            self.assertEqual(ui.menus_seen, [])

    def test_mounts_read_failure_fails_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = FakeStageUI()
            step, _urls = make_step(tmp,
                                    mounts_raises=OSError("no proc"))
            result = step.run(make_ctx(tmp, ui))
            self.assertEqual(result.returncode, 1)
            self.assertIn("no proc", result.summary)

    def test_no_ui_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            step, _urls = make_step(tmp)
            ctx = StepContext(dry_run=False, log_dir=Path(tmp),
                              suspended=contextlib.nullcontext)
            result = step.run(ctx)
            self.assertEqual(result.returncode, 1)

    def test_chronyd_failure_fails_with_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = FakeStageUI()
            fake = FakeStageRunner(rc={"chronyd": 1})
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui))
            self.assertEqual(result.returncode, 1)
            self.assertIn("chronyd", result.summary)
            self.assertIn("exited with 1", result.summary)
            self.assertEqual(len(fake.argvs), 1)  # only chronyd, once
            self.assertEqual(fake.argvs[0], list(CHRONYD_CMD))
            self.assertEqual(ui.menus_seen, [])  # window A never shown


class TestTimeSyncNote(QuietTestCase):
    """Task 15 FIX 1: the handbook's server argument + the UTC note."""

    def test_chronyd_command_carries_the_handbook_server_argument(self):
        # Lead decision (2027-01-02): the explicit server argument is
        # passed as ONE argv element (no shell splitting involved).
        self.assertEqual(
            CHRONYD_CMD,
            ("chronyd", "-q", "server 0.gentoo.pool.ntp.org iburst"))

    def test_utc_note_printed_with_the_after_date_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Task 17: the setup screens are forward-only -- there is no
            # Back/StepBack exit anymore, so the drive ends with the
            # natural cycle end (download -> extract -> write make.conf).
            ui = FakeStageUI([SEL(2), SEL(0), SEL(0)])
            fake = FakeStageRunner()
            step, _urls = make_step(tmp)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                with unittest.mock.patch.object(runner, "run_command",
                                               fake.run_command):
                    step.run(make_ctx(tmp, ui))
            out = buf.getvalue()
            self.assertIn("Date before time sync:", out)
            self.assertIn("Date after time sync:", out)
            self.assertIn("Note: the live image runs UTC", out)
            self.assertIn("'Configuring the system'", out)
            # The server argument reaches the runner as one element, and
            # chronyd ran exactly once (at step entry).
            self.assertEqual(fake.argvs[0], list(CHRONYD_CMD))
            self.assertEqual([a[0] for a in fake.argvs].count("chronyd"), 1)


class TestExtractionGuard(QuietTestCase):
    """Task 15 FIX 2 (lead's model): extraction once per fresh /mnt/gentoo."""

    def test_extraction_sets_flag_and_post_window_shown_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            # Task 17: forward-only -- the natural cycle end is download
            # -> extract -> write make.conf. The post-download window is
            # shown exactly ONCE (unguarded: it offers the extraction);
            # under the two-back model there is no guarded revisit (the
            # staged Continue routes an extracted cycle to window B, never
            # back to the post window), and no menu has a Back item.
            ui = FakeStageUI([SEL(2), SEL(0), SEL(0)])
            fake = FakeStageRunner(create_files=True)
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui, state=state))
            self.assertEqual(result.returncode, 0)
            self.assertEqual(state.data["stage"]["extracted"], True)
            # Task 16: the download lock is set with the extraction.
            self.assertEqual(state.data["stage"]["downloaded"], True)
            posts = [entry for entry in ui.menus_seen
                     if entry[0] == "Stage file downloaded"]
            self.assertEqual(len(posts), 1)
            # The single visit offers the extraction and has NO Back item
            # (task 17); the delete item is gone everywhere (task 16).
            self.assertEqual(posts[0][1], ["Extract stage file",
                                           "Shell escape"])
            self.assertNotIn(stage_mod.EXTRACTION_GUARD_NOTE, posts[0][2])

    def test_guard_inherited_from_persisted_state_on_re_entry(self):
        # A previous stage run left extracted: true (e.g. the installer
        # was restarted); window A is guarded from the first visit (task
        # 16, monotonic seeding: extracted implies downloaded). Nothing is
        # downloaded or extracted in this run. Task 17: the staged
        # Continue routes the extracted-but-unwritten cycle STRAIGHT to
        # window B -- the post-download window is not shown at all -- and
        # the cycle ends with the make.conf write.
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            state.data["stage"] = {"variant": "openrc", "extracted": True,
                                   "stage_file": None,
                                   "make_conf_written": False}
            # Guarded window A [Continue, Shell escape]: SEL(0)=Continue
            # -> window B (extracted, make.conf pending): SEL(0)=Write
            # make.conf -> done (rc 0).
            ui = FakeStageUI([SEL(0), SEL(0)])
            fake = FakeStageRunner(create_files=True)
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui, state=state))
            self.assertEqual(result.returncode, 0)
            window_a = ui.menus_seen[0]
            self.assertEqual(window_a[1], ["Continue", "Shell escape"])
            self.assertIn(stage_mod.DOWNLOAD_GUARD_NOTE,
                          sections_text(window_a))
            # The staged Continue skipped the post-download window AND
            # window B was reached directly: no extraction was offered.
            self.assertFalse(any(entry[0] == "Stage file downloaded"
                                 for entry in ui.menus_seen))
            win_b = next(entry for entry in ui.menus_seen
                         if entry[0] == "make.conf")
            self.assertEqual(win_b[1][0], "Write make.conf")
            # F1 (kept): a real run never shows a dry-run notice, even
            # when the persisted state records no stage-file name.
            for entry in ui.menus_seen:
                self.assertNotIn("[dry-run]", "\n".join(entry[2]))
            # tar never ran: the guard suppressed the offer.
            self.assertIsNone(fake.find("tar"))
            # The flags survive the run (downloaded was seeded from
            # extracted -- the monotonic rule, task 16); the write added
            # the make.conf flag.
            self.assertEqual(state.data["stage"]["extracted"], True)
            self.assertEqual(state.data["stage"]["downloaded"], True)
            self.assertEqual(state.data["stage"]["make_conf_written"], True)

    def test_no_extract_item_when_state_has_no_flag(self):
        # Baseline menu shape (tasks 16 + 17): a fresh state offers the
        # extraction and the post window has 2 items [Extract, Shell
        # escape] -- the delete item (task 16) and the Back item (task
        # 17) are gone. The drive ends with the natural cycle end.
        with tempfile.TemporaryDirectory() as tmp:
            ui = FakeStageUI([SEL(2), SEL(0), SEL(0)])
            fake = FakeStageRunner(create_files=True)
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui))
            self.assertEqual(result.returncode, 0)
            post = next(entry for entry in ui.menus_seen
                        if entry[0] == "Stage file downloaded")
            self.assertEqual(post[1], [
                "Extract stage file",
                "Shell escape"])
            self.assertNotIn(stage_mod.EXTRACTION_GUARD_NOTE, post[2])


class TestDownloadGuard(QuietTestCase):
    """Task 16: ONE Prepare-the-disks cycle = one download + one extract.

    The ``downloaded`` flag is set only on a SUCCESSFUL download (auto
    path, or the manual-links path with exactly one file); failed
    downloads and dry-run set nothing; the flag is seeded from persisted
    state (monotonic: extracted implies downloaded) and locks window A.
    """

    def _drive(self, tmp, menus, *, dry_run=False, rc=None, files=(),
               state=None):
        for name in files:
            (Path(tmp) / name).write_text("x")
        ui = FakeStageUI(menus)
        fake = FakeStageRunner(rc=rc, create_files=True)
        step, _urls = make_step(tmp)
        with unittest.mock.patch.object(runner, "run_command",
                                       fake.run_command), \
                unittest.mock.patch.object(
                    shutil, "which", lambda name: f"/usr/bin/{name}"):
            # Task 17: the step always ends with a real result now -- the
            # setup screens are forward-only (no Back/StepBack exit).
            result = step.run(make_ctx(tmp, ui, dry_run=dry_run,
                                       state=state))
        return ui, fake, result

    # -- flag lifecycle -------------------------------------------------

    def test_auto_download_success_sets_downloaded_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            # Window A: download; post: extract; window B: write -> done.
            _ui, _fake, result = self._drive(
                tmp, [SEL(2), SEL(0), SEL(0)], state=state)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(state.data["stage"]["downloaded"], True)

    def test_manual_success_sets_downloaded_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            # Window A: manual; instructions: open; post: extract; B: write.
            _ui, _fake, result = self._drive(
                tmp, [SEL(3), SEL(0), SEL(0), SEL(0)], state=state,
                files=["stage3-amd64-openrc-20261231T001550Z.tar.xz"])
            self.assertEqual(result.returncode, 0)
            self.assertEqual(state.data["stage"]["downloaded"], True)

    def test_failed_download_does_not_set_the_flag(self):
        # The retry must stay possible: a failed wget leaves the flag off,
        # so window A still offers the download paths.
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            _ui, _fake, result = self._drive(
                tmp, [SEL(2)], state=state, rc={"wget": 8})
            self.assertEqual(result.returncode, 8)
            self.assertFalse(state.data["stage"]["downloaded"])

    def test_failed_manual_paths_do_not_set_the_flag(self):
        # "none" and "several" are failures: no flag, retry stays open.
        for files in ([], ["stage3-amd64-openrc-a.tar.xz",
                           "stage3-amd64-openrc-b.tar.xz"]):
            with tempfile.TemporaryDirectory() as tmp, \
                    self.subTest(files=files):
                state = State()
                _ui, _fake, result = self._drive(
                    tmp, [SEL(3), SEL(0)], state=state, files=files)
                self.assertEqual(result.returncode, 1)
                self.assertFalse(state.data["stage"]["downloaded"])

    def test_dry_run_sets_no_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            ui, _fake, result = self._drive(
                tmp, [SEL(2), SEL(0), SEL(0)], state=state, dry_run=True)
            self.assertEqual(result.returncode, 0)
            self.assertFalse(state.data["stage"]["downloaded"])
            self.assertFalse(state.data["stage"]["extracted"])
            self.assertFalse(state.data["stage"]["make_conf_written"])
            # F1 gate: the dry-run notice stays dry-run-only -- in a
            # dry-run the post window still shows it (nothing was really
            # downloaded), while real runs never show it (F1 fix).
            post = next(entry for entry in ui.menus_seen
                        if entry[0] == "Stage file downloaded")
            self.assertIn("[dry-run] no stage file was downloaded "
                          "(dry-run).", post[2])

    # -- seeding on step entry (restart) ----------------------------------

    def test_persisted_downloaded_flag_locks_window_a_on_entry(self):
        # Restart after a successful download: window A is guarded from
        # its first visit -- no download paths, no variant/mirror items,
        # the guidance note shows, and no pointer file is fetched (the
        # variant choice is locked per cycle).
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            state.data["stage"] = {"downloaded": True, "extracted": False,
                                   "make_conf_written": False,
                                   # The F1 resume state: a real restart
                                   # after a successful download also
                                   # persisted the archive's name, so the
                                   # post window knows it (task 17: the
                                   # drive ends with the full cycle).
                                   "stage_file":
                                       "stage3-amd64-openrc-20261231T"
                                       "001550Z.tar.xz"}
            # Task 17: guarded window A [Continue, Shell escape] ->
            # Continue -> post window: extract -> window B: write.
            ui = FakeStageUI([SEL(0), SEL(0), SEL(0)])
            step, urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           FakeStageRunner().run_command):
                result = step.run(make_ctx(tmp, ui, state=state))
            self.assertEqual(result.returncode, 0)
            self.assertEqual(urls, [])  # guarded mode fetches no pointer
            self.assertEqual(ui.menus_seen[0][1],
                             ["Continue", "Shell escape"])
            self.assertIn(stage_mod.DOWNLOAD_GUARD_NOTE,
                          sections_text(ui.menus_seen[0]))

    def test_extracted_only_state_seeds_downloaded(self):
        # Monotonic rule: a persisted state with only extracted: true
        # (e.g. written before task 16) still seeds the download lock.
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            state.data["stage"] = {"extracted": True}
            # Task 17: guarded window A -> Continue -> window B (staged:
            # extracted, make.conf pending) -> write.
            ui = FakeStageUI([SEL(0), SEL(0)])
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           FakeStageRunner().run_command):
                result = step.run(make_ctx(tmp, ui, state=state))
            self.assertEqual(result.returncode, 0)
            self.assertEqual(ui.menus_seen[0][1],
                             ["Continue", "Shell escape"])
            self.assertEqual(state.data["stage"]["downloaded"], True)

    # -- guarded window A states and the resume path -------------------------

    def test_continue_goes_to_post_window_when_not_extracted(self):
        # End-to-end resume (F1): restart after a successful download.
        # The persisted stage_file must survive step entry, the post
        # window must show the REAL name (never the dry-run notice in a
        # real run), and "Extract stage file" must proceed with the real
        # filename (the fake runner receives the tar argv with it).
        name = "stage3-amd64-openrc-20261231T001550Z.tar.xz"
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            state.data["stage"] = {"downloaded": True, "extracted": False,
                                   "make_conf_written": False,
                                   "stage_file": name}
            # Task 17: guarded window A: SEL(0)=Continue -> unguarded
            # post [Extract, Shell escape]: SEL(0)=Extract (tar, rc 0) ->
            # window B [Write make.conf, Shell escape]: SEL(0)=write.
            ui, fake, _result = self._drive(
                tmp, [SEL(0), SEL(0), SEL(0)],
                state=state)
            self.assertEqual(ui.menus_seen[0][1],
                             ["Continue", "Shell escape"])
            # The download paths, variant toggle and mirror cycle are gone.
            for _title, items, _info, _sel, _secs, _hint in ui.menus_seen:
                self.assertNotIn("Download stage file", items)
                self.assertNotIn("Do it manually (links)", items)
                self.assertNotIn("Delete stage file and download a new",
                                 items)
                self.assertFalse(any(item.startswith("Stage variant")
                                     for item in items))
                self.assertFalse(any(item.startswith("Mirror:")
                                     for item in items))
            post = next(entry for entry in ui.menus_seen
                        if entry[0] == "Stage file downloaded")
            self.assertEqual(post[1][0], "Extract stage file")
            # F1: the REAL filename is shown, and the dry-run notice
            # never appears in a real run.
            self.assertIn(f"Stage file: {name}", post[2])
            self.assertIn(f"tar xpvf {tmp}/{name}", "\n".join(post[2]))
            self.assertNotIn("[dry-run]", "\n".join(post[2]))
            # Extraction proceeds with the real name: tar gets the real
            # argv; nothing was downloaded in this run.
            tar_cmd = fake.find("tar")
            self.assertIsNotNone(tar_cmd)
            self.assertEqual(tar_cmd[0][2], str(Path(tmp) / name))
            self.assertEqual(tar_cmd[0][-1], str(Path(tmp)))
            self.assertIsNone(fake.find("wget"))
            self.assertEqual(state.data["stage"]["extracted"], True)

    def test_continue_goes_to_window_b_when_extracted_not_written(self):
        # The resume dead-end fix (task 16): extract -> quit before
        # make.conf -> restart -> Continue must land in window B.
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            state.data["stage"] = {"downloaded": True, "extracted": True,
                                   "make_conf_written": False}
            # Task 17: guarded window A: SEL(0)=Continue -> window B
            # (staged) -> SEL(0)=Write make.conf -> done. Under the
            # forward-only model the write is the ONLY exit from window B.
            ui, fake, result = self._drive(
                tmp, [SEL(0), SEL(0)],
                state=state)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(ui.menus_seen[0][1],
                             ["Continue", "Shell escape"])
            win_b = next(entry for entry in ui.menus_seen
                         if entry[0] == "make.conf")
            self.assertEqual(win_b[1][0], "Write make.conf")
            # Window B was reached directly: no extraction ran in this run;
            # the make.conf write completed the cycle (task 17: the write
            # is window B's only exit).
            self.assertIsNone(fake.find("tar"))
            self.assertTrue((Path(tmp) / "etc" / "portage"
                            / "make.conf").exists())

    def test_continue_item_when_complete_leads_to_already_complete_finish(
            self):
        # Task 17 (staged Continue): the Continue item is ALWAYS present
        # on the guarded window A -- once the step is complete it leads to
        # the already-complete finish screen (rc 0; then normal
        # finish-screen behaviour: Continue -> next step). The menu has
        # NO Back item (two-back model).
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            state.data["stage"] = {"downloaded": True, "extracted": True,
                                   "make_conf_written": True}
            # Guarded window A [Continue, Shell escape]: SEL(0)=Continue.
            ui, _fake, result = self._drive(tmp, [SEL(0)], state=state)
            self.assertEqual(ui.menus_seen[0][1], ["Continue",
                                                   "Shell escape"])
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.summary,
                             STAGE_ALREADY_COMPLETE_SUMMARY)
            # The finish screen's Back is renamed, scoped to this step.
            self.assertEqual(result.back_label, RERUN_BACK_LABEL)

    def test_delete_item_absent_from_every_menu(self):
        # Tasks 16 + 17: the delete item is gone in ALL states, guarded
        # or not, and NO stage setup menu has a Back item anymore.
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            # Full cycle (task 17, forward-only): download -> extract ->
            # window B: Write make.conf.
            ui, _fake, _result = self._drive(
                tmp, [SEL(2), SEL(0), SEL(0)],
                state=state)
            shapes = [items for _t, items, _i, _s, _secs, _h
                      in ui.menus_seen]
            self.assertEqual(shapes[0], [
                "Stage variant: desktop-openrc [default]",
                "Mirror: Sweden/Europe — "
                "https://ftp.lysator.liu.se/gentoo/ [default]",
                "Download stage file",
                "Do it manually (links)",
                "Shell escape"])
            posts = [items for _t, items, _i, _s, _secs, _h
                     in ui.menus_seen if _t == "Stage file downloaded"]
            # Task 17: the post window is shown once (unguarded); the
            # guarded revisit of the old Back-driven flows is gone.
            self.assertEqual(posts, [["Extract stage file",
                                      "Shell escape"]])
            for items in shapes:
                self.assertNotIn("Delete stage file and download a new",
                                 items)
                self.assertNotIn("Back", items)


class TestTask17Navigation(QuietTestCase):
    """Round 5 task 17: the two-back navigation model (stage step only).

    The setup screens (window A in both modes, the post-download window,
    window B) are forward-only: no Back item, and ``b``/Esc is ignored
    like the quit key (the screen is re-shown). The finish screen's Back
    is renamed, scoped to this step. StepBack is never raised from this
    step anymore (the wizard keeps its catch for the other steps).
    """

    def test_window_a_ignores_back_and_quit_keys(self):
        # b/Esc and q are ignored on window A (the screen is re-shown);
        # the drive ends with the natural cycle end. No menu has a Back
        # item anymore.
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            ui = FakeStageUI([MenuResult("back"), MenuResult("quit"),
                              SEL(2), SEL(0), SEL(0)])
            fake = FakeStageRunner(create_files=True)
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui, state=state))
            self.assertEqual(result.returncode, 0)
            # Window A was re-shown for every ignored key (two visits),
            # then the selection ended the drive.
            window_a = [entry for entry in ui.menus_seen
                       if entry[0] == "The stage file"]
            self.assertEqual(len(window_a), 3)
            for entry in window_a:
                self.assertNotIn("Back", entry[1])

    def test_post_window_ignores_back_key(self):
        # The post-download window has no Back item; the b/Esc key is
        # ignored (re-shown); "Extract stage file" is the only exit.
        with tempfile.TemporaryDirectory() as tmp:
            ui = FakeStageUI([SEL(2), MenuResult("back"),
                              MenuResult("back"), SEL(0), SEL(0)])
            fake = FakeStageRunner(create_files=True)
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui))
            self.assertEqual(result.returncode, 0)
            posts = [entry for entry in ui.menus_seen
                     if entry[0] == "Stage file downloaded"]
            self.assertEqual(len(posts), 3)  # re-shown twice, then exit
            for entry in posts:
                self.assertEqual(entry[1], ["Extract stage file",
                                            "Shell escape"])

    def test_every_stage_result_carries_the_rerun_back_label(self):
        # The rename is scoped to THIS step: success AND failure results
        # both carry back_label="re-run: The stage file", and the shared
        # finish-screen logic maps it to the "back" action. Plain
        # RunResults (every other step) keep "Back" -- asserted in
        # test_ui.test_back_label_renames_the_finish_screen_back_item
        # and test_wizard.test_finish_screen_items_have_no_exit.
        from gentoo_install import ui as ui_mod
        with tempfile.TemporaryDirectory() as tmp:
            # Success result.
            ui = FakeStageUI([SEL(2), SEL(0), SEL(0)])
            fake = FakeStageRunner(create_files=True)
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui))
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.back_label, RERUN_BACK_LABEL)
            items, actions = ui_mod.result_items(result)
            self.assertIn(RERUN_BACK_LABEL, items)
            self.assertEqual(actions[items.index(RERUN_BACK_LABEL)],
                             "back")
            self.assertNotIn("Back", items)
            # Failure result (failed download) carries it too.
            ui = FakeStageUI([SEL(2)])
            fake = FakeStageRunner(rc={"wget": 8})
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui))
            self.assertEqual(result.returncode, 8)
            self.assertEqual(result.back_label, RERUN_BACK_LABEL)
            items, _actions = ui_mod.result_items(result)
            self.assertIn(RERUN_BACK_LABEL, items)
            self.assertNotIn("Back", items)

    def test_completed_status_line_is_overridden_for_this_step(self):
        # Task 17 (honest status line): re-entering a completed stage
        # step offers only Continue -- the line must not claim the step
        # is redone. The base Step default (network/disks keep) still
        # says "running again redoes this step".
        from gentoo_install.wizard import Step
        self.assertNotIn("redoes this step", StageFileStep.completed_status)
        self.assertIn("only Continue", StageFileStep.completed_status)
        self.assertIn("running again redoes this step",
                      Step.completed_status)


class TestTask17Persistence(QuietTestCase):
    """Task 17: the stage flags hit the disk IMMEDIATELY on every change
    (the Ctrl+C resume guarantee).

    A "kill" is simulated by :class:`MenusExhausted` -- the process dies
    exactly when the next menu would be shown; everything the step
    persisted through ``ctx.save`` must already be on disk at that point,
    and a restart (state loaded from disk) resumes at the correct sub-
    step.
    """

    def _ctx_with_disk_save(self, tmp, ui, state):
        path = Path(tmp) / "state.json"
        return StepContext(dry_run=False, log_dir=Path(tmp),
                          suspended=contextlib.nullcontext, ui=ui,
                          state=state,
                          save=lambda: state_module.save_state(state,
                                                               path))

    def test_download_flag_is_on_disk_before_the_next_screen(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            name = "stage3-amd64-openrc-20261231T001550Z.tar.xz"
            # Kill at the post-download window (right after the download):
            # the queued menus end there -> MenusExhausted == the process
            # died at that exact point.
            ui = FakeStageUI([SEL(2)])
            fake = FakeStageRunner(create_files=True)
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                with self.assertRaises(MenusExhausted):
                    step.run(self._ctx_with_disk_save(tmp, ui, state))
            on_disk = state_module.load_state(Path(tmp) / "state.json")
            self.assertTrue(on_disk.data["stage"]["downloaded"])
            self.assertEqual(on_disk.data["stage"]["stage_file"], name)

    def test_extraction_flag_is_on_disk_before_window_b(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            # Kill at window B (right after the extraction).
            ui = FakeStageUI([SEL(2), SEL(0)])
            fake = FakeStageRunner(create_files=True)
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                with self.assertRaises(MenusExhausted):
                    step.run(self._ctx_with_disk_save(tmp, ui, state))
            on_disk = state_module.load_state(Path(tmp) / "state.json")
            self.assertTrue(on_disk.data["stage"]["downloaded"])
            self.assertTrue(on_disk.data["stage"]["extracted"])
            self.assertFalse(on_disk.data["stage"]["make_conf_written"])

    def test_restart_after_kill_resumes_at_the_correct_substep(self):
        # The lead's live-check item 2, simulated: Ctrl+C mid-step ->
        # clean exit -> restart -> "Run" resumes at the correct sub-step.
        # First run: download -> extract -> killed at window B. Restart:
        # the state is loaded FROM DISK -> window A is guarded (no
        # download offered), the staged Continue lands in window B; no
        # re-download, no re-extraction.
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            ui = FakeStageUI([SEL(2), SEL(0)])
            fake = FakeStageRunner(create_files=True)
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                with self.assertRaises(MenusExhausted):
                    step.run(self._ctx_with_disk_save(tmp, ui, state))
            # The kill lost nothing: both flags are on disk.
            on_disk = state_module.load_state(Path(tmp) / "state.json")
            self.assertTrue(on_disk.data["stage"]["downloaded"])
            self.assertTrue(on_disk.data["stage"]["extracted"])
            # Restart: a FRESH in-memory state loaded from the disk file
            # (exactly what a process restart does), then "Run".
            resumed = state_module.load_state(Path(tmp) / "state.json")
            ui2 = FakeStageUI([SEL(0), SEL(0)])  # Continue -> write
            fake2 = FakeStageRunner()
            step2, _urls2 = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake2.run_command):
                result = step2.run(make_ctx(tmp, ui2, state=resumed))
            self.assertEqual(result.returncode, 0)
            # Window A resumed GUARDED (no download paths, no variant/
            # mirror items); the staged Continue went straight to window
            # B (extracted, make.conf pending) -- nothing was downloaded
            # or extracted again in the resumed run.
            self.assertEqual(ui2.menus_seen[0][1], ["Continue",
                                                    "Shell escape"])
            self.assertIsNone(fake2.find("wget"))
            self.assertIsNone(fake2.find("tar"))
            self.assertEqual(
                [c[0][0] for c in fake2.calls], ["chronyd"])
            self.assertTrue((Path(tmp) / "etc" / "portage"
                            / "make.conf").exists())


class TestWindowA(QuietTestCase):
    def _run_window_a(self, tmp, menus, *, dry_run=False, **step_kw):
        """Run the step against the queued menus.

        Task 17: the setup screens are forward-only -- there is no Back
        item and StepBack is never raised, so each test's ``menus`` must
        drive the step to its natural end (window B's "Write make.conf",
        or a failure result).
        """
        ui = FakeStageUI(menus)
        fake = FakeStageRunner()
        step, urls = make_step(tmp, **step_kw)
        with unittest.mock.patch.object(runner, "run_command", fake.run_command):
            step.run(make_ctx(tmp, ui, dry_run=dry_run))
        return ui, fake, urls

    def test_chronyd_runs_once_on_entry_with_items_and_info(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Task 17: no Back item -- the drive ends with the full cycle.
            ui, fake, urls = self._run_window_a(tmp, [SEL(2), SEL(0), SEL(0)])
            self.assertEqual(fake.argvs[0], list(CHRONYD_CMD))
            self.assertEqual([a[0] for a in fake.argvs].count("chronyd"), 1)
            title, items, _info, _selected, sections, quit_hint = \
                ui.menus_seen[0]
            self.assertEqual(title, "The stage file")
            self.assertEqual(items, [
                "Stage variant: desktop-openrc [default]",
                "Mirror: Sweden/Europe — https://ftp.lysator.liu.se/gentoo/ "
                "[default]",
                "Download stage file",
                "Do it manually (links)",
                "Shell escape",
            ])
            self.assertEqual(quit_hint, QUIT_HINT)
            text = sections_text(ui.menus_seen[0])
            self.assertIn("Stage file: stage3-amd64-openrc-"
                          "20261231T001550Z.tar.xz", text)
            self.assertIn("Size: 265.1 MiB", text)
            self.assertIn(
                "https://ftp.lysator.liu.se/gentoo/releases/amd64/"
                "autobuilds/20261231T001550Z/stage3-amd64-openrc-"
                "20261231T001550Z.tar.xz", text)
            # The pointer file was fetched at window entry -- and once
            # more when the download was clicked (task 17: the drive ends
            # with the full cycle). Same selection, same URL.
            self.assertEqual(urls, [
                "https://ftp.lysator.liu.se/gentoo/releases/amd64/"
                "autobuilds/latest-stage3-amd64-desktop-openrc.txt"] * 2)

    def test_variant_toggle_refetches_pointer_and_records_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            # Task 17: toggle variant, then the natural cycle end.
            ui = FakeStageUI([SEL(0), SEL(2), SEL(0), SEL(0)])
            fake = FakeStageRunner()
            step, urls = make_step(tmp, pointer_text=POINTER_TEXT_DESKTOP)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                step.run(make_ctx(tmp, ui, state=state))
            # Entry fetch used the default variant; the toggle re-fetched
            # with the other one; the download click fetched it once more
            # (task 17: the drive ends with the full cycle).
            self.assertEqual(len(urls), 3)
            self.assertIn("desktop-openrc", urls[0])
            self.assertIn("openrc", urls[1])
            self.assertIn("openrc", urls[2])
            self.assertEqual(state.data["stage"]["variant"], "openrc")
            # The second menu shows the toggled variant.
            self.assertEqual(ui.menus_seen[1][1][0],
                             "Stage variant: openrc")

    def test_mirror_cycle_through_exactly_three_then_wraps(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            # Task 17: cycle x3, then the natural cycle end.
            menus = [SEL(1), SEL(1), SEL(1), SEL(2), SEL(0), SEL(0)]
            ui = FakeStageUI(menus)
            fake = FakeStageRunner()
            step, urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                step.run(make_ctx(tmp, ui, state=state))
            bases = [MIRRORS[i][1] for i in (0, 1, 2, 0)]
            for entry, base in zip(ui.menus_seen[:4], bases):
                self.assertIn(base, entry[1][1])
            self.assertEqual(
                [d["mirror_base"] for d in [state.data["stage"]]],
                [MIRRORS[0][1]])  # last recorded state: wrapped to mirror 0

    def test_pointer_fetch_failure_shown_in_info_manual_still_offered(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Task 17: the drive ends via the manual path with no stage
            # file found (a failure result -- a natural end).
            ui = FakeStageUI([SEL(3), SEL(0)])
            fake = FakeStageRunner()
            step, _urls = make_step(
                tmp, pointer_raises=OSError("net down"))
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui))
            self.assertEqual(result.returncode, 1)
            text = sections_text(ui.menus_seen[0])
            self.assertIn("Could not fetch the stage file pointer", text)
            self.assertIn("net down", text)
            self.assertIn("Do it manually (links)", ui.menus_seen[0][1])

    def test_dry_run_shows_notice_and_fetches_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Task 17: the dry-run drive ends with the full cycle.
            ui = FakeStageUI([SEL(2), SEL(0), SEL(0)])
            fake = FakeStageRunner()
            step, urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui, dry_run=True))
            self.assertEqual(result.returncode, 0)
            self.assertEqual(urls, [])  # no pointer fetch in dry-run
            text = sections_text(ui.menus_seen[0])
            self.assertIn("[dry-run]", text)
            self.assertIn("nothing is", text)


class TestAutoDownload(QuietTestCase):
    def _flow(self, tmp, menus, *, dry_run=False, which_map=None,
              rc=None, pointer_text=POINTER_TEXT, pointer_raises=None,
              urllib_spy=None, state=None):
        ui = FakeStageUI(menus)
        fake = FakeStageRunner(rc=rc)
        step, urls = make_step(tmp, pointer_text=pointer_text,
                               pointer_raises=pointer_raises)
        which = which_map if which_map is not None else \
            (lambda name: f"/usr/bin/{name}")
        with unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(shutil, "which", which), \
                unittest.mock.patch.object(stage_mod, "download_with_urllib",
                                           urllib_spy or (lambda url, dest: None)):
            result = step.run(make_ctx(tmp, ui, dry_run=dry_run, state=state))
        return ui, fake, result

    def test_wget_tool_used_and_state_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            # Window A: download; post: extract; window B: write; done.
            ui, fake, result = self._flow(
                tmp, [SEL(2), SEL(0), SEL(0)], state=state,
                which_map=lambda name: "/usr/bin/wget"
                if name == "wget" else None)
            self.assertEqual(result.returncode, 0)
            wget = fake.find("wget")
            self.assertIsNotNone(wget)
            command, kwargs = wget
            self.assertEqual(command[0], "wget")
            self.assertEqual(command[1], "-O")
            self.assertEqual(
                command[2], str(Path(tmp) /
                                "stage3-amd64-openrc-20261231T001550Z"
                                ".tar.xz"))
            self.assertEqual(
                command[3],
                "https://ftp.lysator.liu.se/gentoo/releases/amd64/"
                "autobuilds/20261231T001550Z/stage3-amd64-openrc-"
                "20261231T001550Z.tar.xz")
            self.assertEqual(state.data["stage"]["stage_file"],
                             "stage3-amd64-openrc-20261231T001550Z"
                             ".tar.xz")

    def test_curl_used_when_no_wget(self):
        with tempfile.TemporaryDirectory() as tmp:
            def which(name):
                return None if name == "wget" else f"/usr/bin/{name}"
            ui, fake, result = self._flow(
                tmp, [SEL(2), SEL(0), SEL(0)], which_map=which)
            self.assertEqual(result.returncode, 0)
            curl = fake.find("curl")
            self.assertIsNotNone(curl)
            self.assertEqual(curl[0][0], "curl")
            self.assertIn("-o", curl[0])
            self.assertIsNone(fake.find("wget"))

    def test_urllib_fallback_when_no_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            def spy(url, dest):
                calls.append((url, dest))

            ui, fake, result = self._flow(
                tmp, [SEL(2), SEL(0), SEL(0)],
                which_map=lambda name: None, urllib_spy=spy)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(len(calls), 1)
            url, dest = calls[0]
            self.assertTrue(url.startswith("https://"))
            self.assertEqual(dest.name,
                             "stage3-amd64-openrc-20261231T001550Z"
                             ".tar.xz")
            self.assertIsNone(fake.find("wget"))
            self.assertIsNone(fake.find("curl"))

    def test_download_failure_returns_failure_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui, fake, result = self._flow(
                tmp, [SEL(2)], rc={"wget": 8})
            self.assertEqual(result.returncode, 8)
            self.assertIn("wget", result.summary)
            self.assertIn("exit code 8", result.summary)

    def test_pointer_failure_on_download_click_fails_with_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui, fake, result = self._flow(
                tmp, [SEL(2)], pointer_raises=OSError("down"))
            self.assertEqual(result.returncode, 1)
            self.assertIn("pointer", result.summary)
            self.assertIn("manually", result.summary)

    def test_dry_run_download_executes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui, fake, result = self._flow(
                tmp, [SEL(2), SEL(0), SEL(0)], dry_run=True)
            # The flow completed (rc 0); the only runner call is chronyd
            # and it carries dry_run=True (the runner prints, never runs).
            self.assertEqual(result.returncode, 0)
            self.assertEqual([c[0] for c in fake.argvs], ["chronyd"])
            self.assertTrue(all(kwargs.get("dry_run")
                                for _cmd, kwargs in fake.calls))
            self.assertEqual(find_stage_files(tmp), [])

    def test_download_and_extraction_pass_log_output_false(self):
        # Task 15 FIX 3: the noisy wget and tar commands opt out of log
        # teeing; every other runner call keeps the default (True).
        with tempfile.TemporaryDirectory() as tmp:
            ui, fake, result = self._flow(tmp, [SEL(2), SEL(0), SEL(0)])
            self.assertEqual(result.returncode, 0)
            wget = fake.find("wget")
            self.assertIsNotNone(wget)
            self.assertFalse(wget[1].get("log_output", True))
            tar = fake.find("tar")
            self.assertIsNotNone(tar)
            self.assertFalse(tar[1].get("log_output", True))
            chronyd = fake.find("chronyd")
            self.assertIsNotNone(chronyd)
            self.assertTrue(chronyd[1].get("log_output", True))

    def test_download_summary_logged_with_size_and_duration(self):
        # Task 15 FIX 3: after a successful download the step log gains
        # one short summary line: human-readable size + elapsed time.
        with tempfile.TemporaryDirectory() as tmp:
            # The fake wget does not really write; pre-create its
            # destination so the summary reports a real size (10 bytes).
            (Path(tmp) / "stage3-amd64-openrc-20261231T001550Z"
             ".tar.xz").write_bytes(b"x" * 10)
            ui, fake, result = self._flow(tmp, [SEL(2), SEL(0), SEL(0)])
            self.assertEqual(result.returncode, 0)
            logs = list(Path(tmp).glob("stage_file-*.log"))
            self.assertEqual(len(logs), 1)
            text = logs[0].read_text(encoding="utf-8")
            # The fake wget success creates a 10-byte file -> "0.0 MiB".
            self.assertRegex(
                text,
                r"stage file downloaded: .+ \(0\.0 MiB; took \d+\.\d s\)")


class TestManualPath(QuietTestCase):
    def _flow(self, tmp, menus, *, files=(), rc=None, pointer_text=POINTER_TEXT):
        for name in files:
            (Path(tmp) / name).write_text("x")
        ui = FakeStageUI(menus)
        fake = FakeStageRunner(rc=rc)
        step, _urls = make_step(tmp, pointer_text=pointer_text)
        with unittest.mock.patch.object(runner, "run_command", fake.run_command):
            result = step.run(make_ctx(tmp, ui))
        return ui, fake, result

    def test_instructions_then_links_with_cwd_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Window A: manual; instructions: open; post: extract; B: write.
            ui, fake, result = self._flow(
                tmp, [SEL(3), SEL(0), SEL(0), SEL(0)],
                files=["stage3-amd64-openrc-20261231T001550Z.tar.xz"])
            self.assertEqual(result.returncode, 0)
            links = fake.find("links")
            self.assertIsNotNone(links)
            command, kwargs = links
            self.assertEqual(command, ["links", LINKS_URL])
            self.assertEqual(Path(kwargs["cwd"]), Path(tmp))  # cwd=/mnt/gentoo
            # The instructions screen was shown with its sections.
            instr = next(entry for entry in ui.menus_seen
                         if entry[0] == "Do it manually (links)")
            text = sections_text(instr)
            self.assertIn("releases/amd64/autobuilds/", text)
            self.assertIn("current-stage3-amd64-desktop-openrc/", text)
            self.assertIn("Press d", text)
            self.assertIn("Press q", text)

    def test_zero_files_fails_with_clear_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui, fake, result = self._flow(tmp, [SEL(3), SEL(0)])
            self.assertEqual(result.returncode, 1)
            self.assertIn("Nothing was downloaded", result.summary)
            self.assertIn(MOUNT_POINT, result.summary)
            self.assertIn("Retry", result.summary)

    def test_several_files_fails_listing_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui, fake, result = self._flow(
                tmp, [SEL(3), SEL(0)],
                files=["stage3-amd64-openrc-a.tar.xz",
                       "stage3-amd64-openrc-b.tar.xz"])
            self.assertEqual(result.returncode, 1)
            self.assertIn("stage3-amd64-openrc-a.tar.xz", result.summary)
            self.assertIn("stage3-amd64-openrc-b.tar.xz", result.summary)
            self.assertIn("shell", result.summary.lower())

    def test_systemd_filename_warns_but_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Warning screen: Continue (item 0).
            ui, fake, result = self._flow(
                tmp, [SEL(3), SEL(0), SEL(0), SEL(0), SEL(0)],
                files=["stage3-amd64-systemd-20261231T001550Z.tar.xz"])
            self.assertEqual(result.returncode, 0)
            warn = next(entry for entry in ui.menus_seen
                        if entry[0] == "Warning")
            self.assertIn("systemd", " ".join(warn[2]).lower())
            self.assertEqual(warn[1], ["Continue", "Back"])
            self.assertEqual(warn[3], 1)  # Back pre-selected
            self.assertEqual(warn[5], QUIT_HINT)

    def test_systemd_warning_back_returns_to_window_a(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "stage3-amd64-systemd-20261231T001550Z.tar.xz")\
                .write_text("x")
            # Warning screen: Back -> window A (the warning dialog keeps
            # its Back item -- task 17 scopes the Back removal to the
            # three setup WINDOWS). Task 17: window A is forward-only, so
            # the drive proves it by attempting a download (failed on
            # purpose: wget rc 8 -> failure result).
            ui = FakeStageUI([SEL(3), SEL(0), SEL(1), SEL(2)])
            fake = FakeStageRunner(rc={"wget": 8})
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui))
            self.assertEqual(result.returncode, 8)
            # The Back path reached window A (the download attempt proves
            # it); no extraction/write happened.
            self.assertEqual([c[0] for c in fake.argvs],
                             ["chronyd", "links", "wget"])
            self.assertIsNone(fake.find("tar"))
            self.assertFalse((Path(tmp) / "etc" / "portage"
                             / "make.conf").exists())

    def test_instructions_back_returns_to_window_a(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Window A: manual; instructions: Back -> window A (the
            # instructions dialog keeps its Back item -- task 17 scopes
            # the Back removal to the three setup WINDOWS). Window A is
            # forward-only: the drive proves it via a failed download.
            ui = FakeStageUI([SEL(3), SEL(1), SEL(2)])
            fake = FakeStageRunner(rc={"wget": 8})
            step, _urls = make_step(tmp)
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui))
            self.assertEqual(result.returncode, 8)
            # links never ran (the user backed out of the instructions);
            # only chronyd + the failed wget attempt.
            self.assertEqual([c[0] for c in fake.argvs],
                             ["chronyd", "wget"])
            self.assertIsNone(fake.find("tar"))

    def test_dry_run_manual_skips_links_and_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = FakeStageUI([SEL(3), SEL(0), SEL(0), SEL(0)])
            # Real runner in dry-run: notices only, nothing executed.
            step, _urls = make_step(tmp)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                result = step.run(make_ctx(tmp, ui, dry_run=True))
            self.assertEqual(result.returncode, 0)
            out = buf.getvalue()
            self.assertIn("[dry-run] would run: chronyd -q", out)
            # links/wget/curl/tar appear ONLY as dry-run notices, never
            # executed (the real runner printed them, ran nothing).
            self.assertIn("[dry-run] would run: links", out)
            self.assertNotIn("wget", out)
            self.assertEqual(find_stage_files(tmp), [])
            self.assertFalse((Path(tmp) / "etc" / "portage" /
                             "make.conf").exists())


class TestPostDownloadWindow(QuietTestCase):
    def _flow(self, tmp, menus, *, dry_run=False, rc=None):
        ui = FakeStageUI(menus)
        fake = FakeStageRunner(rc=rc, create_files=True)
        step, _urls = make_step(tmp)
        with unittest.mock.patch.object(runner, "run_command", fake.run_command):
            result = step.run(make_ctx(tmp, ui, dry_run=dry_run))
        return ui, fake, result

    def test_extract_runs_exact_handbook_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Window A: download (creates the file); post: extract; B: write.
            ui, fake, result = self._flow(
                tmp, [SEL(2), SEL(0), SEL(0)])
            self.assertEqual(result.returncode, 0)
            tar = fake.find("tar")
            self.assertIsNotNone(tar)
            self.assertEqual(tar[0], [
                "tar", "xpvf",
                str(Path(tmp) / "stage3-amd64-openrc-20261231T001550Z"
                    ".tar.xz"),
                "--xattrs-include=*.*", "--numeric-owner",
                "-C", str(Path(tmp))])

    def test_extract_failure_returns_failure_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui, fake, result = self._flow(
                tmp, [SEL(2), SEL(0)], rc={"tar": 2})
            self.assertEqual(result.returncode, 2)
            self.assertIn("tar", result.summary)
            self.assertIn("exit code 2", result.summary)
            # Task 16 wording: the summary guides to re-running "Preparing
            # the disks" -- never to deleting the file and re-downloading.
            self.assertIn("Preparing the disks", result.summary)
            self.assertNotIn("download a new", result.summary)

    # Task 16: the "Delete stage file and download a new" item and its
    # handler were REMOVED entirely (lead: pointless under the
    # one-download + one-extraction rule); the two delete-flow tests
    # that lived here went with them.


class TestWindowB(QuietTestCase):
    def _flow(self, tmp, menus, *, dry_run=False, threads=8,
              meminfo=MEMINFO_16G, state=None):
        ui = FakeStageUI(menus)
        fake = FakeStageRunner(create_files=True)
        step, _urls = make_step(tmp, threads=threads, meminfo=meminfo)
        with unittest.mock.patch.object(runner, "run_command", fake.run_command):
            result = step.run(make_ctx(tmp, ui, dry_run=dry_run, state=state))
        return ui, fake, result

    def test_computed_values_shown_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 8 threads / 16 GiB -> -j7 -l7 (the lead's example).
            ui, fake, result = self._flow(tmp, [SEL(2), SEL(0), SEL(0)])
            self.assertEqual(result.returncode, 0)
            win_b = next(entry for entry in ui.menus_seen
                         if entry[0] == "make.conf")
            text = sections_text(win_b)
            self.assertIn("CPU threads: 8", text)
            self.assertIn("RAM: 16 GiB", text)
            self.assertIn('MAKEOPTS="-j7 -l7"', text)
            self.assertIn("-march=native", text)
            self.assertIn("target-cpu=native", text)
            self.assertIn("edited in place", text)
            self.assertEqual(win_b[5], QUIT_HINT)

    def test_write_creates_make_conf_with_three_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui, fake, result = self._flow(tmp, [SEL(2), SEL(0), SEL(0)])
            self.assertEqual(result.returncode, 0)
            makeconf = Path(tmp) / "etc" / "portage" / "make.conf"
            self.assertEqual(makeconf.read_text().splitlines(), [
                'COMMON_FLAGS="-march=native -O2 -pipe"',
                'MAKEOPTS="-j7 -l7"',
                'RUSTFLAGS="${RUSTFLAGS} -C target-cpu=native"',
            ])

    def test_write_edits_existing_make_conf_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            makeconf_dir = Path(tmp) / "etc" / "portage"
            makeconf_dir.mkdir(parents=True)
            original = ('# comment line\n'
                       'COMMON_FLAGS="-O2 -pipe"\n'
                       'MAKEOPTS="-j1"\n'
                       'CHOST="x86_64-pc-linux-gnu"\n')
            (makeconf_dir / "make.conf").write_text(original)
            ui, fake, result = self._flow(tmp, [SEL(2), SEL(0), SEL(0)])
            self.assertEqual(result.returncode, 0)
            text = (makeconf_dir / "make.conf").read_text()
            self.assertIn('COMMON_FLAGS="-march=native -O2 -pipe"', text)
            self.assertIn('MAKEOPTS="-j7 -l7"', text)
            self.assertIn('CHOST="x86_64-pc-linux-gnu"', text)
            self.assertIn("# comment line", text)
            self.assertIn('RUSTFLAGS="${RUSTFLAGS} -C target-cpu=native"',
                          text)

    def test_makeconf_state_flag_and_success_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            ui, fake, result = self._flow(tmp, [SEL(2), SEL(0), SEL(0)],
                                          state=state)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.dry_run, False)
            self.assertIn("Installing base system", result.summary)
            self.assertEqual(state.data["stage"]["make_conf_written"], True)

    def test_window_b_has_no_back_item_and_ignores_back_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Task 17: window B has NO Back item and the b/Esc key is
            # ignored (the screen is re-shown); the cycle ends with the
            # make.conf write -- under the forward-only model the write is
            # window B's only exit.
            step, _urls = make_step(tmp)
            fake = FakeStageRunner(create_files=True)
            ui = FakeStageUI([SEL(2), SEL(0), MenuResult("back"), SEL(0)])
            with unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
                result = step.run(make_ctx(tmp, ui))
            self.assertEqual(result.returncode, 0)
            win_b = [entry for entry in ui.menus_seen
                     if entry[0] == "make.conf"]
            self.assertEqual(len(win_b), 2)  # re-shown after the b key
            self.assertEqual(win_b[0][1], ["Write make.conf",
                                           "Shell escape"])
            # tar DID run (extraction happened before window B), and the
            # write completed the cycle.
            self.assertIsNotNone(fake.find("tar"))
            self.assertTrue((Path(tmp) / "etc" / "portage" /
                            "make.conf").exists())

    def test_meminfo_failure_fails_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui, fake, result = self._flow(
                tmp, [SEL(2), SEL(0)], meminfo="MemFree: 1 kB\n")
            self.assertEqual(result.returncode, 1)
            self.assertIn("Could not detect the thread count or RAM",
                          result.summary)
            self.assertIn("make.conf was not written", result.summary)

    def test_dry_run_writes_no_make_conf(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State()
            ui, fake, result = self._flow(
                tmp, [SEL(2), SEL(0), SEL(0)], dry_run=True, state=state)
            self.assertEqual(result.returncode, 0)
            # Only chronyd, and only as a dry-run notice.
            self.assertEqual([c[0] for c in fake.argvs], ["chronyd"])
            self.assertTrue(all(kwargs.get("dry_run")
                                for _cmd, kwargs in fake.calls))
            self.assertFalse((Path(tmp) / "etc" / "portage" /
                             "make.conf").exists())
            # A dry run must not record a false "written" claim.
            self.assertFalse(state.data["stage"]["make_conf_written"])


class TestDryRunEndToEnd(QuietTestCase):
    def test_dry_run_executes_nothing_and_logs_notices(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = FakeStageUI([SEL(2), SEL(0), SEL(0)])
            step, urls = make_step(tmp)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                result = step.run(make_ctx(tmp, ui, dry_run=True))
            self.assertEqual(result.returncode, 0)
            self.assertTrue(result.dry_run)
            self.assertEqual(urls, [])
            self.assertEqual(find_stage_files(tmp), [])
            self.assertFalse((Path(tmp) / "etc" / "portage" /
                             "make.conf").exists())
            out = buf.getvalue()
            self.assertIn("[dry-run] would run: chronyd -q", out)
            self.assertNotIn("wget", out)
            self.assertNotIn("curl", out)
            self.assertNotIn("tar xpvf", out)
            self.assertNotIn("links", out)
            log_text = result.log_path.read_text()
            self.assertIn("[dry-run]", log_text)


@unittest.skipIf(_curses is None, "curses is not available")
class TestStageCursesRendering(QuietTestCase):
    """AGENTS.md §8: real-backend render tests for the long-text screens."""

    def _drive(self, tmp, keys, *, threads=8, meminfo=MEMINFO_16G,
               which_map=None, state=None):
        """Run the step against a real CursesUI drawing to a fake stdscr.

        Returns the raw ``addstr`` calls ``(y, x, text, attr)``. Task 17:
        the setup screens are forward-only -- there is no Back/StepBack
        exit anymore, so ``keys`` must drive the step to its natural end
        (window B's "Write make.conf", or a failure path).
        """
        from gentoo_install import ui as ui_mod
        stdscr = FakeKeysStdscr(40, 100, keys)
        curses_ui = object.__new__(ui_mod.CursesUI)  # bypass __init__
        curses_ui._stdscr = stdscr
        step, _urls = make_step(tmp, threads=threads, meminfo=meminfo)
        fake = FakeStageRunner(create_files=True)
        with unittest.mock.patch.object(runner, "run_command", fake.run_command), \
                unittest.mock.patch.object(
                    shutil, "which",
                    which_map or (lambda name: f"/usr/bin/{name}")):
            step.run(StepContext(dry_run=False,
                                 log_dir=Path(tmp),
                                 suspended=contextlib.nullcontext,
                                 ui=curses_ui,
                                 state=state if state is not None
                                 else State()))
        return stdscr.calls

    def test_window_a_info_sections_render(self):
        from gentoo_install import ui as ui_mod
        with tempfile.TemporaryDirectory() as tmp:
            # Task 17: drive to the natural end -- window A: download
            # (index 2), post window: extract (index 0), window B: write
            # (index 0).
            keys = ([_curses.KEY_DOWN] * 2 + [ord("\n")]
                    + [ord("\n")] * 2)
            calls = self._drive(tmp, keys)
        texts = [c[2] for c in calls]
        # Two info sections -> two separator lines PER window-A draw, at
        # the common margin. Task 17: every key re-draws the screen and
        # the drive now continues past window A (post window, window B),
        # so the count is scoped to the FIRST draw: everything the curses
        # backend rendered before the first menu box line.
        first_box = next(i for i, t in enumerate(texts)
                         if t.startswith("\u2554"))
        seps = [i for i, t in enumerate(texts[:first_box])
                if t == ui_mod.SECTION_SEPARATOR]
        self.assertEqual(len(seps), 2)
        # The long free-text section lines are drawn (wrapped, never
        # dropped): fragments of the selection + stage file sections.
        self.assertTrue(any(t.startswith("Mirror: Sweden/Europe")
                            for t in texts))
        self.assertTrue(any("Stage file: stage3-amd64-openrc-" in t
                            for t in texts))
        self.assertTrue(any(t.startswith("Size: 265.1 MiB") for t in texts))
        # The menu box is drawn below the sections.
        self.assertTrue(any(t.startswith("╔") for t in texts))
        # Section content sits at the common left margin.
        xs = {c[1] for c in calls
              if c[2] in ("Mirror: Sweden/Europe — "
                          "https://ftp.lysator.liu.se/gentoo/ (1 of 3)",
                          ui_mod.SECTION_SEPARATOR)}
        self.assertEqual(xs, {ui_mod.CONTENT_LEFT_MARGIN})

    def test_links_instructions_box_renders(self):
        from gentoo_install import ui as ui_mod
        # Window A: manual (index 3); instructions: "Open links..."
        # (index 0, pre-selected) -> links exits 0 but downloads nothing
        # (fake runner) -> verification fails -> the step ends with the
        # failure result (a natural end, task 17).
        keys = [_curses.KEY_DOWN] * 3 + [ord("\n"), ord("\n")]
        with tempfile.TemporaryDirectory() as tmp:
            texts = [c[2] for c in self._drive(tmp, keys)]
        # The instruction lines are all drawn (long ones wrapped, word-safe).
        for fragment in ("How to download the stage file manually",
                         "Choose a mirror on the list",
                         "releases/amd64/autobuilds/",
                         "current-stage3-amd64-desktop-openrc/",
                         "Press d", "Press q"):
            self.assertTrue(any(fragment in t for t in texts),
                            "missing fragment: " + fragment)
        # No mid-word break: "stage3-*.tar.xz" appears intact somewhere.
        self.assertTrue(any("stage3-*.tar.xz" in t for t in texts))

    def test_guarded_window_a_renders_long_guidance(self):
        # Task 16 + 17 + AGENTS.md §8: the GUARDED window A (downloaded
        # flag set) renders the long DOWNLOAD_GUARD_NOTE guidance text --
        # word-wrapped, never dropped (the task-11/12 failure mode) --
        # with its [Continue, Shell escape] menu (task 17: no Back item).
        # Task 17: the staged Continue routes the extracted-but-unwritten
        # cycle straight to window B -- the guarded post-download window
        # is not part of the flow anymore.
        keys = [ord("\n"),  # guarded window A: Continue (pre-selected)
                ord("\n")]  # window B (staged): Write make.conf
        state = State()
        state.data["stage"] = {"downloaded": True, "extracted": True,
                               "make_conf_written": False}
        with tempfile.TemporaryDirectory() as tmp:
            calls = self._drive(tmp, keys, state=state)
        texts = [c[2] for c in calls]
        drawn = "\n".join(texts)
        # Every word of the download-lock guidance survives the wrap.
        for word in ("already", "downloaded.", "One", "download",
                     "extraction", "per", "'Preparing", "disks'.",
                     "variant", "start", "over,"):
            self.assertIn(word, drawn)
        # Window B's computed values render too (the staged Continue
        # landed there directly).
        for word in ("CPU threads: 8", "RAM: 16 GiB"):
            self.assertTrue(any(word in t for t in texts))
        # The menu box is drawn; the removed items are absent.
        self.assertTrue(any(t.startswith("\u2554") for t in texts))
        self.assertFalse(any("Extract stage file" in t for t in texts))
        self.assertFalse(any("Delete stage file" in t for t in texts))
        self.assertFalse(any("Download stage file" in t for t in texts))
        self.assertFalse(any("Do it manually (links)" in t for t in texts))

    def test_window_b_info_section_renders(self):
        from gentoo_install import ui as ui_mod
        keys = ([_curses.KEY_DOWN] * 2 + [ord("\n")]  # window A: download
                + [ord("\n")]  # post: extract
                + [ord("\n")])  # window B: Write make.conf (task 17:
        # the write is window B's only exit -- no Back item anymore)
        with tempfile.TemporaryDirectory() as tmp:
            texts = [c[2] for c in self._drive(tmp, keys)]
        # Window B's computed values are drawn (long lines wrapped).
        self.assertTrue(any("CPU threads: 8" in t for t in texts))
        self.assertTrue(any("RAM: 16 GiB" in t for t in texts))
        self.assertTrue(any('MAKEOPTS="-j7 -l7"' in t for t in texts))
        self.assertTrue(any("target-cpu=native" in t for t in texts))
        self.assertTrue(any("-march=native" in t for t in texts))

    def test_already_complete_finish_screen_renders(self):
        # AGENTS.md §8 + task 17: the already-complete finish screen
        # (staged Continue on a complete step) renders its long summary
        # through the REAL curses backend on a narrow terminal -- word-
        # wrapped, never dropped (the task-11/12 failure mode) -- with
        # the renamed Back item ("re-run: The stage file") in the menu.
        from gentoo_install import ui as ui_mod
        stdscr = FakeKeysStdscr(40, 60, [ord("\n")])  # Continue
        curses_ui = object.__new__(ui_mod.CursesUI)  # bypass __init__
        curses_ui._stdscr = stdscr
        result = StageRunResult(command=["stage_file"], returncode=0,
                                log_path=None, dry_run=False,
                                summary=STAGE_ALREADY_COMPLETE_SUMMARY)
        action = curses_ui.show_result(result)
        self.assertEqual(action, "continue")
        texts = [c[2] for c in stdscr.calls]
        drawn = "\n".join(texts)
        # Every word of the summary survives the wrap (word-safe: no
        # mid-word breaks -- "make.conf" appears intact somewhere).
        for word in ("already", "complete", "extracted", "make.conf",
                     "Continue", "'Preparing", "disks'."):
            self.assertIn(word, drawn)
        # The renamed finish-screen Back item is drawn; plain "Back"
        # is not (the rename is scoped to this step).
        self.assertTrue(any(RERUN_BACK_LABEL in t for t in texts))
        self.assertFalse(any(t.strip(" ║") == "Back" for t in texts))

    def test_start_screen_completed_status_renders(self):
        # AGENTS.md §8 + task 17 (honest status line): the stage step's
        # completed-status line renders through the REAL curses backend
        # on a narrow terminal -- word-wrapped, never dropped. Driven
        # through the REAL wizard (overview -> start screen), so the
        # per-step override is what reaches the screen. The network/disks
        # steps keep the default redo wording (test_wizard).
        from gentoo_install import ui as ui_mod
        from gentoo_install.wizard import Wizard
        with tempfile.TemporaryDirectory() as tmp:
            # Start screen: Exit installer (index 3) -> confirm Yes (the
            # confirmation pre-selects No: KEY_UP moves to Yes) -> "quit".
            stdscr = FakeKeysStdscr(
                40, 60,
                [_curses.KEY_DOWN] * 3 + [ord("\n"), _curses.KEY_UP,
                                          ord("\n")])
            curses_ui = object.__new__(ui_mod.CursesUI)  # bypass __init__
            curses_ui._stdscr = stdscr
            step, _urls = make_step(tmp)
            state_path = Path(tmp) / "state.json"
            state_module.save_state(
                State(current_index=0, completed=["stage_file"]),
                state_path)
            w = Wizard([step], curses_ui, state_path=state_path,
                       log_dir=Path(tmp) / "logs", dry_run=False)
            # Start screen: Exit installer (index 3) -> confirm Yes ->
            # "quit".
            self.assertEqual(w._step_screen(w.steps[0]), "quit")
            texts = [c[2] for c in stdscr.calls]
            drawn = "\n".join(texts)
            # The honest line's words all survive the wrap...
            for word in ("[completed]", "re-entering", "only",
                         "Continue;", "download/extract/write", "not",
                         "redone;", "marked", "completed."):
                self.assertIn(word, drawn)
            # ...and the false "redoes this step" claim does not.
            self.assertNotIn("redoes this step", drawn)


if __name__ == "__main__":
    unittest.main()