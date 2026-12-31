import builtins
import contextlib
import io
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import install  # noqa: E402


class TestInstallMain(unittest.TestCase):
    def test_help_exits_zero(self):
        with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stdout(io.StringIO()):
            install.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)

    def test_plain_dry_run_full_flow(self):
        """welcome -> demo -> result -> finish, driven by scripted input."""
        with tempfile.TemporaryDirectory() as tmp:
            inputs = iter(["1", "1", "1", "1"])  # start, run demo, continue, exit
            out = io.StringIO()
            with unittest.mock.patch.object(builtins, "input", lambda _p: next(inputs)), \
                    contextlib.redirect_stdout(out):
                rc = install.main(["--plain", "--dry-run",
                                   "--state", str(Path(tmp) / "state.json"),
                                   "--log-dir", str(Path(tmp) / "logs")])
            self.assertEqual(rc, 0)
            text = out.getvalue()
            self.assertIn("Gentoo Installer", text)
            self.assertIn("Demo step", text)
            self.assertIn("Step 1 of 1", text)
            self.assertIn("[dry-run]", text)
            logs = list((Path(tmp) / "logs").glob("*.log"))
            self.assertEqual(len(logs), 1)
            self.assertIn("demo step", logs[0].read_text())

    def test_restart_resumes_at_saved_step(self):
        """After a quit mid-flow, a second run offers Continue and resumes."""
        with tempfile.TemporaryDirectory() as tmp:
            argv = ["--plain", "--dry-run",
                    "--state", str(Path(tmp) / "state.json"),
                    "--log-dir", str(Path(tmp) / "logs")]
            # First run: start, run the demo, go back from the result,
            # then quit at the demo step menu (state now has a completion).
            first_inputs = iter(["1", "1", "2", "q"])
            with unittest.mock.patch.object(builtins, "input", lambda _p: next(first_inputs)), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(install.main(argv), 0)
            # Second run: welcome should offer Continue; quit immediately.
            out = io.StringIO()
            second_inputs = iter(["q"])
            with unittest.mock.patch.object(builtins, "input", lambda _p: next(second_inputs)), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(install.main(argv), 0)
            self.assertIn("Continue installation", out.getvalue())


if __name__ == "__main__":
    unittest.main()
