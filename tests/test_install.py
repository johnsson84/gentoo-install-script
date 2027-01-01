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

    def test_plain_dry_run_first_step(self):
        """Overview -> first step -> result -> next step screen -> exit.

        The overview lists 9 steps, then separator, Shell escape and Exit.
        Running the first step advances to the second step's screen, from
        which Exit (confirmed Yes=1) exercises the Round 2 flow.
        """
        with tempfile.TemporaryDirectory() as tmp:
            inputs = iter(["1", "1", "1", "4", "1"])  # step, run, continue,
            # second step: Exit, confirm Yes
            out = io.StringIO()
            with unittest.mock.patch.object(builtins, "input", lambda _p: next(inputs)), \
                    contextlib.redirect_stdout(out):
                rc = install.main(["--plain", "--dry-run",
                                   "--state", str(Path(tmp) / "state.json"),
                                   "--log-dir", str(Path(tmp) / "logs")])
            self.assertEqual(rc, 0)
            text = out.getvalue()
            self.assertIn("Configure the network", text)
            self.assertIn("Finalizing", text)
            self.assertIn("[current] Configure the network", text)
            self.assertIn("[locked] Preparing the disks", text)
            self.assertIn("-------", text)
            self.assertIn("Step 1 of 9", text)
            self.assertIn("[dry-run]", text)
            # Round 3: the network step is check-only; in dry-run it
            # prints (never runs) ip -brief addr, ip route and both
            # pings. Round 4 task 4: one log per step run -- all four
            # notices are appended to the single network-<stamp>.log
            # and no per-command log files exist.
            self.assertIn("[dry-run] would run: ip -brief addr", text)
            self.assertIn("[dry-run] would run: ping -c 3 -W 3 1.1.1.1", text)
            logs = list((Path(tmp) / "logs").glob("*.log"))
            self.assertEqual(len(logs), 1)
            self.assertTrue(logs[0].name.startswith("network-"))
            all_logs = logs[0].read_text()
            self.assertIn("would run: ip -brief addr", all_logs)
            self.assertIn("would run: ip route", all_logs)
            self.assertIn("would run: ping -c 3 -W 3 1.1.1.1", all_logs)
            self.assertIn("would run: ping -c 3 -W 3 gentoo.org", all_logs)

    def test_restart_shows_reset_and_resumes(self):
        """After progress, a restart offers Reset completely on the first screen."""
        with tempfile.TemporaryDirectory() as tmp:
            argv = ["--plain", "--dry-run",
                    "--state", str(Path(tmp) / "state.json"),
                    "--log-dir", str(Path(tmp) / "logs")]
            # First run: run the first step; on the finish screen the
            # quit key is ignored (Round 4 task 6: no exit path), so
            # go Back to the step start screen, then Exit installer
            # (4 -> confirm 1), saving a completion.
            first_inputs = iter(["1", "1", "q", "3", "4", "1"])
            with unittest.mock.patch.object(builtins, "input", lambda _p: next(first_inputs)), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(install.main(argv), 0)
            # Second run: first screen must show progress + Reset; quit.
            out = io.StringIO()
            second_inputs = iter(["q", "1"])  # quit key, confirm Yes
            with unittest.mock.patch.object(builtins, "input", lambda _p: next(second_inputs)), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(install.main(argv), 0)
            self.assertIn("[completed] Configure the network", out.getvalue())
            self.assertIn("Reset completely", out.getvalue())


if __name__ == "__main__":
    unittest.main()
