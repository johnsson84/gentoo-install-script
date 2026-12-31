import contextlib
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gentoo_install import runner, state as st  # noqa: E402
from gentoo_install.runner import RunResult  # noqa: E402
from gentoo_install.steps import DemoStep, build_default_steps  # noqa: E402
from gentoo_install.ui import MenuResult  # noqa: E402
from gentoo_install.wizard import Step, StepContext, Wizard  # noqa: E402


class StubStep(Step):
    def __init__(self, step_id, *, returncode=0):
        self.id = step_id
        self.title = f"Step {step_id}"
        self.description = f"Description of {step_id}"
        self.returncode = returncode
        self.runs = 0

    def run(self, ctx: StepContext) -> RunResult:
        self.runs += 1
        return RunResult(command=[self.id], returncode=self.returncode,
                         log_path=Path("/tmp/log"), dry_run=ctx.dry_run)


class ScriptedUI:
    """UI that plays back queued menu/result outcomes and records visits."""

    def __init__(self, menus, results=()):
        self._menus = list(menus)
        self._results = list(results)
        self.menu_titles = []
        self.result_calls = []
        self.suspends = 0

    @contextlib.contextmanager
    def suspended(self):
        self.suspends += 1
        yield

    def show_menu(self, art_lines, plain_title, items, **kwargs):
        self.menu_titles.append((plain_title, list(items), list(kwargs.get("info_lines", ()))))
        return self._menus.pop(0)

    def show_result(self, result):
        self.result_calls.append(result)
        return self._results.pop(0)

    def close(self):
        pass


def make_wizard(steps, ui, tmp):
    return Wizard(steps, ui, state_path=Path(tmp) / "state.json",
                  log_dir=Path(tmp) / "logs", dry_run=True)


class TestNavigation(unittest.TestCase):
    def test_advance_and_retreat_clamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = make_wizard([StubStep("a"), StubStep("b")], ScriptedUI([]), tmp)
            self.assertFalse(w.retreat())  # already at first
            self.assertTrue(w.advance())
            self.assertEqual(w.current_index, 1)
            self.assertFalse(w.advance())  # already at last
            self.assertTrue(w.retreat())
            self.assertEqual(w.current_index, 0)

    def test_navigation_persists_to_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = make_wizard([StubStep("a"), StubStep("b")], ScriptedUI([]), tmp)
            w.advance()
            self.assertEqual(st.load_state(Path(tmp) / "state.json").current_index, 1)

    def test_go_to_out_of_range_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = make_wizard([StubStep("a")], ScriptedUI([]), tmp)
            self.assertFalse(w.go_to(5))
            self.assertFalse(w.go_to(-1))

    def test_resume_loads_saved_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            st.save_state(st.State(current_index=1), state_path)
            w = Wizard([StubStep("a"), StubStep("b")], ScriptedUI([]),
                       state_path=state_path, log_dir=Path(tmp) / "logs")
            self.assertEqual(w.current_index, 1)


class TestWizardFlow(unittest.TestCase):
    def test_full_flow_welcome_demo_result_finish(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),   # welcome: start
                       MenuResult("select", 0),   # demo step: run
                       MenuResult("select", 0)],  # finish: exit
                results=["continue"],
            )
            demo = DemoStep()
            w = Wizard([demo], ui, state_path=Path(tmp) / "state.json",
                       log_dir=Path(tmp) / "logs", dry_run=True)
            self.assertEqual(w.run(), 0)
            self.assertEqual(len(ui.result_calls), 1)
            self.assertEqual(ui.result_calls[0].returncode, 0)
            self.assertTrue(ui.result_calls[0].log_path.exists())
            self.assertIn("demo step", ui.result_calls[0].log_path.read_text())
            saved = st.load_state(Path(tmp) / "state.json")
            self.assertEqual(saved.completed, ["demo"])

    def test_shell_escape_returns_to_same_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),   # welcome
                       MenuResult("shell"),       # demo step: shell escape
                       MenuResult("select", 0),   # demo step: run
                       MenuResult("select", 0)],  # finish
                results=["continue"],
            )
            w = make_wizard([StubStep("demo")], ui, tmp)
            with unittest.mock.patch.object(runner, "run_shell", return_value=0) as shell:
                self.assertEqual(w.run(), 0)
            shell.assert_called_once()
            # Welcome + step (shell) + step (run) + finish.
            self.assertEqual(len(ui.menu_titles), 4)

    def test_back_from_second_step_returns_to_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # welcome
                       MenuResult("select", 0),  # step a: run
                       MenuResult("back"),       # step b: back -> step a
                       MenuResult("quit")],      # step a: quit
                results=["continue"],
            )
            w = make_wizard([StubStep("a"), StubStep("b")], ui, tmp)
            self.assertEqual(w.run(), 0)
            self.assertEqual(w.current_index, 0)

    def test_failed_step_offers_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            step = StubStep("flaky", returncode=3)
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # welcome
                       MenuResult("select", 0),  # run (fails)
                       MenuResult("select", 0)],  # run again (fails again)
                results=["retry", "quit"],  # second result screen: quit
            )
            w = make_wizard([step], ui, tmp)
            self.assertEqual(w.run(), 0)
            self.assertEqual(step.runs, 2)
            self.assertEqual(st.load_state(Path(tmp) / "state.json").completed, [])

    def test_welcome_select_shell_by_index_then_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            step = StubStep("a")
            ui = ScriptedUI(
                menus=[MenuResult("select", 1),  # welcome: Shell escape (by number)
                       MenuResult("select", 0),  # welcome: start
                       MenuResult("select", 0),  # step a: run
                       MenuResult("select", 0)],  # finish: exit
                results=["continue"],
            )
            with unittest.mock.patch.object(runner, "run_shell", return_value=0) as shell:
                self.assertEqual(make_wizard([step], ui, tmp).run(), 0)
            shell.assert_called_once()
            self.assertEqual(step.runs, 1)

    def test_welcome_select_quit_by_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            step = StubStep("a")
            ui = ScriptedUI(menus=[MenuResult("select", 2)])  # welcome: Quit (by number)
            self.assertEqual(make_wizard([step], ui, tmp).run(), 0)
            self.assertEqual(step.runs, 0)
            self.assertEqual(len(ui.menu_titles), 1)

    def test_step_screen_select_shell_by_index_then_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            step = StubStep("a")
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # welcome: start
                       MenuResult("select", 1),  # step a: Shell escape (by number)
                       MenuResult("select", 0),  # step a: run
                       MenuResult("select", 0)],  # finish: exit
                results=["continue"],
            )
            with unittest.mock.patch.object(runner, "run_shell", return_value=0) as shell:
                self.assertEqual(make_wizard([step], ui, tmp).run(), 0)
            shell.assert_called_once()
            self.assertEqual(step.runs, 1)

    def test_step_screen_select_back_by_index_from_second_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = StubStep("a"), StubStep("b")
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # welcome: start
                       MenuResult("select", 0),  # step a: run
                       MenuResult("select", 2),  # step b: Back (by number)
                       MenuResult("select", 3)],  # step a: Quit (by number)
                results=["continue"],
            )
            w = make_wizard([a, b], ui, tmp)
            self.assertEqual(w.run(), 0)
            self.assertEqual(a.runs, 1)
            self.assertEqual(b.runs, 0)
            self.assertEqual(w.current_index, 0)

    def test_step_screen_select_quit_by_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            step = StubStep("a")
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # welcome: start
                       MenuResult("select", 3)],  # step a: Quit (by number)
            )
            self.assertEqual(make_wizard([step], ui, tmp).run(), 0)
            self.assertEqual(step.runs, 0)
            self.assertEqual(ui.result_calls, [])

    def test_finish_select_shell_by_index_then_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            step = StubStep("a")
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # welcome: start
                       MenuResult("select", 0),  # step a: run
                       MenuResult("select", 1),  # finish: Shell escape (by number)
                       MenuResult("select", 0)],  # finish: Exit
                results=["continue"],
            )
            with unittest.mock.patch.object(runner, "run_shell", return_value=0) as shell:
                self.assertEqual(make_wizard([step], ui, tmp).run(), 0)
            shell.assert_called_once()
            self.assertEqual(step.runs, 1)

    def test_quit_at_welcome_exits(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(menus=[MenuResult("quit")])
            self.assertEqual(make_wizard([StubStep("a")], ui, tmp).run(), 0)

    def test_resumed_welcome_shows_continue(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            st.save_state(st.State(current_index=1, completed=["a"]), state_path)
            ui = ScriptedUI(menus=[MenuResult("quit")])
            w = Wizard([StubStep("a"), StubStep("b")], ui,
                       state_path=state_path, log_dir=Path(tmp) / "logs")
            w.run()
            self.assertIn("Continue installation", ui.menu_titles[0][1])


class TestDefaultSteps(unittest.TestCase):
    def test_demo_step_executes_nothing_and_writes_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            demo = DemoStep()
            ctx = StepContext(dry_run=True, log_dir=Path(tmp), suspended=contextlib.nullcontext)
            result = demo.run(ctx)
            self.assertEqual(result.returncode, 0)
            self.assertTrue(result.dry_run)
            self.assertIn("demo step", result.log_path.read_text())

    def test_build_default_steps_is_ordered(self):
        steps = build_default_steps()
        self.assertEqual([s.id for s in steps], ["demo"])


if __name__ == "__main__":
    unittest.main()
