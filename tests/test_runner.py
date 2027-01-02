import contextlib
import io
import os
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gentoo_install import runner  # noqa: E402


class _CharStream:
    """Text-stream stand-in supporting read(1) like a real subprocess pipe.

    Records every read size so tests can prove the runner streams
    character-by-character instead of iterating lines.
    """

    def __init__(self, text):
        self._text = text
        self._pos = 0
        self.read_sizes = []

    def read(self, size=-1):
        self.read_sizes.append(size)
        if size is None or size < 0:
            chunk = self._text[self._pos:]
            self._pos = len(self._text)
            return chunk
        chunk = self._text[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk


class FakePopen:
    """Stand-in for subprocess.Popen: yields canned output, exits canned code."""

    instances = []

    def __init__(self, command, **kwargs):
        self.command = command
        self.kwargs = kwargs
        self.stdout = _CharStream("".join(self.LINES))
        self.returncode = self.EXIT_CODE
        FakePopen.instances.append(self)

    LINES = ["line one\n", "line two\n"]
    EXIT_CODE = 3

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        pass

    def kill(self):
        pass


class TestRunCommand(unittest.TestCase):
    def setUp(self):
        FakePopen.instances.clear()

    def test_empty_argv_rejected(self):
        with self.assertRaises(ValueError):
            runner.run_command([], log_path=Path(self._tmpdir()) / "step.log")

    def _tmpdir(self):
        return tempfile.mkdtemp()

    def test_dry_run_never_executes(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen") as popen:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                result = runner.run_command(["emerge", "sys-kernel/gentoo-sources"],
                                            log_path=Path(tmp) / "step.log", dry_run=True)
            popen.assert_not_called()
            self.assertEqual(result.returncode, 0)
            self.assertTrue(result.dry_run)
            self.assertIn("[dry-run] would run: emerge sys-kernel/gentoo-sources", buf.getvalue())
            self.assertIsNotNone(result.log_path)
            self.assertTrue(result.log_path.exists())
            log_text = result.log_path.read_text(encoding="utf-8")
            self.assertIn("would run: emerge", log_text)
            self.assertIn("nothing executed (dry-run)", log_text)

    def test_real_run_captures_exit_code_and_tees_output(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", FakePopen):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                result = runner.run_command(["some-tool", "--flag"], log_path=Path(tmp) / "step.log")
            self.assertEqual(result.returncode, 3)
            self.assertFalse(result.dry_run)
            self.assertEqual(FakePopen.instances[0].command, ["some-tool", "--flag"])
            self.assertEqual(buf.getvalue(), ">>> some-tool --flag\nline one\nline two\n")
            log_text = result.log_path.read_text(encoding="utf-8")
            self.assertIn(">>> some-tool --flag", log_text)
            self.assertIn("line one", log_text)
            self.assertIn("line two", log_text)

    def test_log_output_false_keeps_output_out_of_the_log(self):
        # Task 15 FIX 3: opt-in log_output=False -- the header, timestamp
        # and exit code are still logged, but the streamed output goes
        # to the terminal ONLY.
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", FakePopen):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                result = runner.run_command(["some-tool", "--flag"],
                                           log_path=Path(tmp) / "step.log",
                                           log_output=False)
            self.assertEqual(result.returncode, 3)
            # The output still streams to the real terminal ...
            self.assertEqual(buf.getvalue(),
                             ">>> some-tool --flag\nline one\nline two\n")
            # ... but only the header and exit status land in the log.
            log_text = result.log_path.read_text(encoding="utf-8")
            self.assertIn(">>> some-tool --flag", log_text)
            self.assertIn("# exit code: 3", log_text)
            self.assertNotIn("line one", log_text)
            self.assertNotIn("line two", log_text)

    def test_log_output_defaults_to_true(self):
        # Default keeps the current behaviour: output is teed into the log.
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", FakePopen):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                result = runner.run_command(["some-tool", "--flag"],
                                           log_path=Path(tmp) / "step.log")
            log_text = result.log_path.read_text(encoding="utf-8")
            self.assertIn(">>> some-tool --flag", log_text)
            self.assertIn("line one", log_text)
            self.assertIn("line two", log_text)

    def test_streams_char_by_char_and_surfaces_prompt_without_newline(self):
        class PromptPopen(FakePopen):
            # A cryptsetup-style prompt with NO trailing newline, then
            # a line: line-by-line iteration would hide the prompt.
            LINES = ["Type 'YES' in capital letters to confirm: ", "done\n"]
            EXIT_CODE = 0

        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", PromptPopen):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                result = runner.run_command(["cryptsetup", "luksFormat", "/dev/sda4"],
                                            log_path=Path(tmp) / "step.log")
            self.assertEqual(result.returncode, 0)
            self.assertEqual(
                buf.getvalue(),
                ">>> cryptsetup luksFormat /dev/sda4\n"
                "Type 'YES' in capital letters to confirm: done\n")
            stream = PromptPopen.instances[-1].stdout
            # Every read requested exactly one character.
            self.assertTrue(stream.read_sizes)
            self.assertTrue(all(size == 1 for size in stream.read_sizes), stream.read_sizes)
            log_text = result.log_path.read_text(encoding="utf-8")
            self.assertIn("Type 'YES' in capital letters", log_text)

    def test_announce_printed_before_command_output(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", FakePopen):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                result = runner.run_command(
                    ["cryptsetup", "luksFormat", "/dev/sda4"], log_path=Path(tmp) / "step.log",
                    announce="cryptsetup will ask you to type YES, then set a passphrase")
            out = buf.getvalue()
            self.assertIn("cryptsetup will ask you to type YES", out)
            # Announcement, then the >>> header, then command output.
            self.assertLess(out.index("cryptsetup will ask"), out.index(">>> cryptsetup"))
            self.assertLess(out.index(">>> cryptsetup"), out.index("line one"))
            self.assertIn("cryptsetup will ask you to type YES",
                          result.log_path.read_text(encoding="utf-8"))

    def test_announce_printed_while_suspended(self):
        events = []

        @contextlib.contextmanager
        def suspend():
            events.append("enter")
            yield
            events.append("exit")

        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", FakePopen):
            with contextlib.redirect_stdout(io.StringIO()):
                runner.run_command(["x"], log_path=Path(tmp) / "step.log", suspend=suspend,
                                   announce="hello announce")
        self.assertEqual(events, ["enter", "exit"])

    def test_no_announce_by_default(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", FakePopen):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                runner.run_command(["some-tool"], log_path=Path(tmp) / "step.log")
            self.assertEqual(buf.getvalue(), ">>> some-tool\nline one\nline two\n")

    def test_header_not_printed_in_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen") as popen:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                runner.run_command(["some-tool"], log_path=Path(tmp) / "step.log", dry_run=True)
            popen.assert_not_called()
            self.assertNotIn(">>>", buf.getvalue())
            self.assertIn("[dry-run] would run: some-tool", buf.getvalue())

    def test_header_printed_while_suspended_before_execution(self):
        events = []

        @contextlib.contextmanager
        def suspend():
            events.append("enter")
            yield
            events.append("exit")

        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", FakePopen):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                runner.run_command(["x"], log_path=Path(tmp) / "step.log", suspend=suspend)
        self.assertEqual(events, ["enter", "exit"])
        self.assertTrue(buf.getvalue().startswith(">>> x\n"))

    def test_success_exit_code(self):
        class OkPopen(FakePopen):
            LINES = ["ok\n"]
            EXIT_CODE = 0

        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", OkPopen):
            result = runner.run_command(["true"], log_path=Path(tmp) / "step.log")
            self.assertEqual(result.returncode, 0)

    def test_suspend_wraps_execution(self):
        events = []

        @contextlib.contextmanager
        def suspend():
            events.append("enter")
            yield
            events.append("exit")

        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", FakePopen):
            runner.run_command(["x"], log_path=Path(tmp) / "step.log", suspend=suspend)
        self.assertEqual(events, ["enter", "exit"])

    def test_missing_executable_returns_127_instead_of_raising(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(
                    runner.subprocess, "Popen",
                    side_effect=FileNotFoundError(2, "No such file or directory", "no-such-tool-xyz")):
            result = runner.run_command(["no-such-tool-xyz", "--flag"], log_path=Path(tmp) / "step.log")
            self.assertEqual(result.returncode, 127)
            self.assertFalse(result.dry_run)
            self.assertEqual(result.command, ["no-such-tool-xyz", "--flag"])
            self.assertIsNotNone(result.log_path)
            self.assertTrue(result.log_path.exists())
            log_text = result.log_path.read_text(encoding="utf-8")
            self.assertIn("no-such-tool-xyz", log_text)
            self.assertIn("failed to start command", log_text)

    def test_non_executable_returns_127(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(
                    runner.subprocess, "Popen",
                    side_effect=PermissionError(13, "Permission denied", "/no/such/tool")):
            result = runner.run_command(["/no/such/tool"], log_path=Path(tmp) / "step.log")
            self.assertEqual(result.returncode, 127)
            self.assertTrue(result.log_path.exists())

    def test_cwd_passed_through_to_popen(self):
        # Round 5: the installer launches `links` with cwd=/mnt/gentoo so
        # downloads land there. A regression dropping the passthrough must
        # fail here (kwargs["cwd"] would be None or absent), not hang.
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", FakePopen):
            with contextlib.redirect_stdout(io.StringIO()):
                result = runner.run_command(["links", "https://example.com"],
                                           log_path=Path(tmp) / "step.log",
                                           cwd=Path(tmp) / "mnt")
            self.assertEqual(result.returncode, FakePopen.EXIT_CODE)
            self.assertEqual(FakePopen.instances[-1].kwargs.get("cwd"),
                             str(Path(tmp) / "mnt"))

    def test_cwd_defaults_to_none(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", FakePopen):
            with contextlib.redirect_stdout(io.StringIO()):
                runner.run_command(["links", "https://example.com"],
                                  log_path=Path(tmp) / "step.log")
            self.assertIn("cwd", FakePopen.instances[-1].kwargs)
            self.assertIsNone(FakePopen.instances[-1].kwargs["cwd"])


class TestStepLog(unittest.TestCase):
    def test_name_is_step_and_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = runner.StepLog(tmp, "network",
                                 now=datetime(2026, 1, 2, 3, 4, 5))
            self.assertEqual(log.path.name, "network-20260102-030405.log")
            self.assertEqual(log.path.parent, Path(tmp))

    def test_step_id_is_sanitized(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = runner.StepLog(tmp, "odd step/id",
                                 now=datetime(2026, 1, 2, 3, 4, 5))
            self.assertEqual(log.path.name, "odd-step-id-20260102-030405.log")

    def test_unique_name_when_file_already_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = runner.StepLog(tmp, "emerge",
                                   now=datetime(2026, 1, 2, 3, 4, 5))
            first.open()
            second = runner.StepLog(tmp, "emerge",
                                    now=datetime(2026, 1, 2, 3, 4, 5))
            self.assertNotEqual(second.path, first.path)
            self.assertIn("-1", second.path.stem)

    def test_open_writes_header_and_append_adds(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = runner.StepLog(tmp, "disks")
            path = log.open()
            self.assertTrue(path.exists())
            self.assertIn("# step: disks", path.read_text(encoding="utf-8"))
            log.append(">>> wipefs -a /dev/sda\n")
            text = path.read_text(encoding="utf-8")
            self.assertIn("# step: disks", text)
            self.assertIn(">>> wipefs -a /dev/sda", text)


class _StubCtx:
    """Minimal step context for :func:`runner.ensure_step_log` tests."""

    def __init__(self, log_dir):
        self.log_dir = Path(log_dir)
        self.step_log = None


class TestEnsureStepLog(unittest.TestCase):
    def test_uses_ctx_step_log_when_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _StubCtx(tmp)
            ctx.step_log = Path(tmp) / "given.log"
            self.assertEqual(runner.ensure_step_log(ctx, "network"),
                             Path(tmp) / "given.log")
            self.assertEqual(list(Path(tmp).iterdir()), [])  # nothing opened

    def test_creates_and_caches_on_ctx(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _StubCtx(tmp)
            first = runner.ensure_step_log(ctx, "disks")
            second = runner.ensure_step_log(ctx, "disks")
            self.assertEqual(first, second)
            self.assertTrue(first.exists())
            self.assertTrue(first.name.startswith("disks-"))
            self.assertEqual([p.name for p in Path(tmp).iterdir()],
                             [first.name])


class TestStepLogReceivesEverything(unittest.TestCase):
    """Round 4 task 4: one log per step run receives everything in order."""

    def test_one_step_log_gets_commands_output_and_messages_in_order(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "Popen", FakePopen), \
                unittest.mock.patch.object(
                    runner.subprocess, "run",
                    return_value=unittest.mock.Mock(stdout="captured\n",
                                                    stderr="", returncode=0)):
            log_path = runner.StepLog(tmp, "disks").open()
            with contextlib.redirect_stdout(io.StringIO()):
                runner.run_command(["wipefs", "-a", "/dev/sda"],
                                   log_path=log_path)
                runner.capture_command(["parted", "-s", "/dev/sda", "print"],
                                       log_path=log_path)
                runner.log_message("phase boundary", log_path=log_path)
            text = log_path.read_text(encoding="utf-8")
            self.assertLess(text.index(">>> wipefs -a /dev/sda"),
                            text.index(">>> parted -s /dev/sda print"))
            self.assertLess(text.index(">>> parted -s /dev/sda print"),
                            text.index("phase boundary"))
            self.assertIn("line one", text)       # streamed output
            self.assertIn("captured", text)       # captured output
            self.assertIn("# exit code: 3", text)  # run_command exit code
            self.assertIn("# exit code: 0", text)  # capture_command exit code
            # One log per step: no per-command files were created.
            self.assertEqual([p.name for p in Path(tmp).iterdir()],
                             [log_path.name])

    def test_log_message_appends_twice_to_one_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = runner.StepLog(tmp, "network").open()
            with contextlib.redirect_stdout(io.StringIO()):
                runner.log_message("first note", log_path=log_path)
                runner.log_message("second note", log_path=log_path)
            text = log_path.read_text(encoding="utf-8")
            self.assertLess(text.index("first note"), text.index("second note"))
            self.assertEqual([p.name for p in Path(tmp).iterdir()],
                             [log_path.name])


class TestRunResult(unittest.TestCase):
    def test_summary_defaults_to_none(self):
        result = runner.RunResult(command=["x"], returncode=0, log_path=None)
        self.assertIsNone(result.summary)
        # Existing positional construction is unaffected by the new field.
        self.assertIsNone(runner.RunResult(["x"], 0, None).summary)


class TestLogMessage(unittest.TestCase):
    def test_writes_marker_and_returns_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = runner.log_message("hello marker", log_path=Path(tmp) / "step.log")
            self.assertEqual(result.returncode, 0)
            self.assertIn("hello marker", result.log_path.read_text(encoding="utf-8"))

    def test_dry_run_prints_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                runner.log_message("hello marker", log_path=Path(tmp) / "step.log", dry_run=True)
            self.assertIn("[dry-run] hello marker", buf.getvalue())


class TestRunShell(unittest.TestCase):
    def test_uses_SHELL_env_and_suspends(self):
        events = []

        @contextlib.contextmanager
        def suspend():
            events.append("enter")
            yield
            events.append("exit")

        with unittest.mock.patch.dict(os.environ, {"SHELL": "/bin/fakeshell"}), \
                unittest.mock.patch.object(runner.subprocess, "run", return_value=unittest.mock.Mock(returncode=42)) as run:
            rc = runner.run_shell(suspend=suspend)
        self.assertEqual(rc, 42)
        run.assert_called_once_with(["/bin/fakeshell"])
        self.assertEqual(events, ["enter", "exit"])

    def test_missing_shell_returns_127(self):
        with unittest.mock.patch.object(
                runner.subprocess, "run",
                side_effect=FileNotFoundError(2, "No such file or directory", "/no/such/shell")) as run:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = runner.run_shell(shell="/no/such/shell")
        self.assertEqual(rc, 127)
        run.assert_called_once_with(["/no/such/shell"])

    def test_bad_SHELL_env_returns_127(self):
        with unittest.mock.patch.dict(os.environ, {"SHELL": "/no/such/shell"}), \
                unittest.mock.patch.object(
                    runner.subprocess, "run",
                    side_effect=FileNotFoundError(2, "No such file or directory", "/no/such/shell")) as run:
            rc = runner.run_shell()
        self.assertEqual(rc, 127)
        run.assert_called_once_with(["/no/such/shell"])

    def test_shell_escape_prints_exit_banner_before_spawning(self):
        banner_seen_at_call = []

        def fake_run(argv, **kwargs):
            banner_seen_at_call.append("installer is paused" in buf.getvalue())
            banner_seen_at_call.append("Type 'exit'" in buf.getvalue())
            return unittest.mock.Mock(returncode=0)

        with unittest.mock.patch.object(runner.subprocess, "run", side_effect=fake_run):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = runner.run_shell(shell="/bin/fakeshell")
        self.assertEqual(rc, 0)
        self.assertEqual(banner_seen_at_call, [True, True])
        self.assertIn("installer is paused", buf.getvalue())

    def test_dry_run_spawns_no_shell(self):
        with unittest.mock.patch.object(runner.subprocess, "run") as run:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = runner.run_shell(dry_run=True)
            self.assertEqual(rc, 0)
            run.assert_not_called()
            self.assertIn("[dry-run]", buf.getvalue())


class TestViewLog(unittest.TestCase):
    def test_pages_log_with_less_while_suspended(self):
        events = []

        @contextlib.contextmanager
        def suspend():
            events.append("enter")
            yield
            events.append("exit")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.log"
            path.write_text("hello log\n")
            with unittest.mock.patch.object(
                    runner.subprocess, "run",
                    return_value=unittest.mock.Mock(returncode=0)) as run:
                rc = runner.view_log(path, suspend=suspend)
            self.assertEqual(rc, 0)
            run.assert_called_once_with(["less", str(path)])
            self.assertEqual(events, ["enter", "exit"])

    def test_dry_run_never_spawns_pager(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.log"
            path.write_text("hello\n")
            with unittest.mock.patch.object(runner.subprocess, "run") as run:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = runner.view_log(path, dry_run=True)
            self.assertEqual(rc, 0)
            run.assert_not_called()
            self.assertIn("[dry-run]", buf.getvalue())

    def test_missing_log_returns_1_without_spawning(self):
        with unittest.mock.patch.object(runner.subprocess, "run") as run:
            self.assertEqual(runner.view_log(Path("/no/such/x.log")), 1)
            run.assert_not_called()

    def test_none_log_returns_1(self):
        self.assertEqual(runner.view_log(None), 1)

    def test_missing_pager_returns_127(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.log"
            path.write_text("hello\n")
            with unittest.mock.patch.object(
                    runner.subprocess, "run",
                    side_effect=FileNotFoundError(2, "missing", "less")):
                self.assertEqual(runner.view_log(path), 127)


if __name__ == "__main__":
    unittest.main()
