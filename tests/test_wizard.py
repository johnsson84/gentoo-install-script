import contextlib
import io
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gentoo_install import runner, state as st  # noqa: E402
from gentoo_install.runner import RunResult  # noqa: E402
from gentoo_install.steps import build_default_steps  # noqa: E402
from gentoo_install.ui import MenuResult, QUIT_HINT, PlainTextUI  # noqa: E402
from gentoo_install.wizard import (  # noqa: E402
    SEPARATOR, Step, StepBack, StepContext, Wizard,
)

YES = MenuResult("select", 0)
NO = MenuResult("select", 1)


class StubStep(Step):
    def __init__(self, step_id, *, returncode=0):
        self.id = step_id
        self.title = f"Step {step_id}"
        self.description = f"Description of {step_id}"
        self.returncode = returncode
        self.runs = 0
        self.step_logs = []  # ctx.step_log per run (Round 4 task 4)

    def run(self, ctx: StepContext) -> RunResult:
        self.runs += 1
        self.step_logs.append(ctx.step_log)
        return RunResult(command=[self.id], returncode=self.returncode,
                         log_path=Path("/tmp/log"), dry_run=ctx.dry_run)


class ScriptedUI:
    """UI that plays back queued menu/result outcomes and records visits."""

    def __init__(self, menus, results=()):
        self._menus = list(menus)
        self._results = list(results)
        # Each entry: (plain_title, items, info_lines, non_selectable, selected)
        self.menu_titles = []
        self.result_calls = []
        self.suspends = 0

    @contextlib.contextmanager
    def suspended(self):
        self.suspends += 1
        yield

    def show_menu(self, art_lines, plain_title, items, **kwargs):
        # Entry: (plain_title, items, info_lines, non_selectable, selected,
        # info_sections, quit_hint) -- the last two added by Round 4 task 7.
        self.menu_titles.append((
            plain_title, list(items), list(kwargs.get("info_lines", ())),
            tuple(kwargs.get("non_selectable", ())), kwargs.get("selected", 0),
            [list(section) for section in kwargs.get("info_sections", ())],
            kwargs.get("quit_hint"),
        ))
        return self._menus.pop(0)

    def show_result(self, result):
        self.result_calls.append(result)
        return self._results.pop(0)

    def close(self):
        pass


def make_wizard(steps, ui, tmp):
    return Wizard(steps, ui, state_path=Path(tmp) / "state.json",
                  log_dir=Path(tmp) / "logs", dry_run=True)


def seeded_wizard(steps, ui, tmp, *, current_index=0, completed=(), data=None):
    state_path = Path(tmp) / "state.json"
    st.save_state(st.State(current_index=current_index, completed=list(completed),
                           data=data or {}), state_path)
    return Wizard(steps, ui, state_path=state_path, log_dir=Path(tmp) / "logs",
                  dry_run=True)


class TestEOFAbort(unittest.TestCase):
    """Round 4 task 13: exhausted stdin on the plain backend must end the
    program cleanly -- no screen can spin on it forever."""

    class _BoundedEOF:
        """Raises EOFError on every call; hard-fails past ``limit`` calls.

        The call cap turns an EOF-spin regression into a test failure
        instead of a hang.
        """

        def __init__(self, limit=20):
            self.limit = limit
            self.calls = 0

        def __call__(self, _prompt):
            self.calls += 1
            if self.calls > self.limit:
                raise AssertionError(
                    f"input called {self.calls} times -- EOF spin")
            raise EOFError()

    def _wizard(self, tmp, steps=None):
        bounded = self._BoundedEOF()
        plain = PlainTextUI(input_func=bounded, print_func=lambda *a: None,
                            size_func=lambda: (24, 80))
        return Wizard(steps if steps is not None else [StubStep("a")],
                      plain, state_path=Path(tmp) / "state.json",
                      log_dir=Path(tmp) / "logs", dry_run=True), bounded

    def test_run_returns_nonzero_with_clear_message_on_eof(self):
        # Exhausted stdin (EOF on the first menu visit): run() must catch
        # the abort, print a clear message and return non-zero -- and
        # must NOT spin (the bounded-input guard would fail the test if
        # any screen looped forever on EOF, e.g. the quit-ignored
        # overview-confirmation or finish screens).
        with tempfile.TemporaryDirectory() as tmp:
            w, bounded = self._wizard(tmp)
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                rc = w.run()
            self.assertNotEqual(rc, 0)
            self.assertIn("Input ended (EOF)", buf.getvalue())
            self.assertLessEqual(bounded.calls, 1)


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

    def test_lock_rule_only_current_and_completed_selectable(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = make_wizard([StubStep("a"), StubStep("b"), StubStep("c")],
                            ScriptedUI([]), tmp)
            self.assertTrue(w.is_selectable(0))
            self.assertFalse(w.is_selectable(1))
            self.assertFalse(w.is_selectable(2))
            self.assertFalse(w.jump_to(1))  # future, not done
            self.assertFalse(w.jump_to(2))
            self.assertEqual(w.current_index, 0)
            w.advance()  # moving the pointer alone must NOT unlock b
            self.assertFalse(w.is_selectable(1))
            st.mark_completed(w.state, "a")  # completing a unlocks b only
            self.assertTrue(w.is_selectable(1))
            self.assertFalse(w.is_selectable(2))
            self.assertFalse(w.jump_to(2))

    def test_completed_step_beyond_current_is_selectable(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = seeded_wizard([StubStep("a"), StubStep("b"), StubStep("c")],
                              ScriptedUI([]), tmp, current_index=0, completed=["b"])
            self.assertTrue(w.is_selectable(1))   # already done
            self.assertTrue(w.jump_to(1))
            self.assertEqual(w.current_index, 1)
            self.assertFalse(w.jump_to(2))       # still locked

    def test_jump_to_out_of_range_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = make_wizard([StubStep("a")], ScriptedUI([]), tmp)
            self.assertFalse(w.jump_to(5))
            self.assertFalse(w.jump_to(-1))

    def test_redo_jump_keeps_later_steps_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = seeded_wizard([StubStep("a"), StubStep("b"), StubStep("c")],
                              ScriptedUI([]), tmp, current_index=2,
                              completed=["a", "b"])
            self.assertTrue(w.jump_to(0))
            self.assertEqual(w.state.completed, ["a", "b"])

    def test_started_before_requires_progress_not_just_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            st.save_state(st.State(), state_path)  # empty file, no progress
            w = Wizard([StubStep("a")], ScriptedUI([]), state_path=state_path,
                       log_dir=Path(tmp) / "logs")
            self.assertFalse(w.has_started_before())

    def test_reset_state_clears_only_the_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            w = seeded_wizard([StubStep("a")], ScriptedUI([]), tmp,
                              current_index=0, completed=["a"])
            self.assertTrue(w.has_started_before())
            w._reset_state()
            self.assertFalse(state_path.exists())
            self.assertEqual(w.state.completed, [])
            self.assertEqual(w.current_index, 0)
            self.assertFalse(w.has_started_before())


class TestOverview(unittest.TestCase):
    def test_overview_items_order_markers_separator(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = make_wizard([StubStep("a"), StubStep("b"), StubStep("c")],
                            ScriptedUI([]), tmp)
            items, non_selectable = w._overview_items(show_reset=False)
            self.assertEqual(items, ["[current] Step a", "[locked] Step b",
                                     "[locked] Step c", SEPARATOR,
                                     "Shell escape", "Exit installer"])
            self.assertEqual(non_selectable, (1, 2, 3))

    def test_overview_markers_after_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = seeded_wizard([StubStep("a"), StubStep("b"), StubStep("c")],
                              ScriptedUI([]), tmp, current_index=1, completed=["a"])
            items, non_selectable = w._overview_items(show_reset=False)
            self.assertEqual(items[:3], ["[completed] Step a", "[current] Step b",
                                         "[locked] Step c"])
            self.assertEqual(non_selectable, (2, 3))

    def test_overview_locked_index_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("select", 2), MenuResult("select", 0)])
            w = make_wizard([StubStep("a"), StubStep("b"), StubStep("c")], ui, tmp)
            self.assertEqual(w._overview(show_reset=False), 0)
            self.assertEqual(len(ui.menu_titles), 2)  # re-shown after locked pick
            self.assertEqual(ui.menu_titles[0][3], (1, 2, 3))

    def test_overview_separator_index_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("select", 3), MenuResult("select", 0)])
            w = make_wizard([StubStep("a"), StubStep("b"), StubStep("c")], ui, tmp)
            self.assertEqual(w._overview(show_reset=False), 0)
            self.assertEqual(len(ui.menu_titles), 2)

    def test_overview_exit_confirmation_declined_then_confirmed(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Exit is index 5 for 3 steps (no reset); confirmation is Yes/No.
            ui = ScriptedUI([MenuResult("select", 5), NO,
                             MenuResult("select", 5), YES])
            w = make_wizard([StubStep("a"), StubStep("b"), StubStep("c")], ui, tmp)
            self.assertIsNone(w._overview(show_reset=False))
            self.assertEqual(ui.menu_titles[1][1], ["Yes", "No"])
            self.assertEqual(ui.menu_titles[3][1], ["Yes", "No"])

    def test_overview_quit_kind_requires_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("quit"), YES])
            w = make_wizard([StubStep("a")], ui, tmp)
            self.assertIsNone(w._overview(show_reset=False))

    def test_reset_not_shown_without_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("quit"), YES])
            self.assertEqual(make_wizard([StubStep("a")], ui, tmp).run(), 0)
            self.assertNotIn("Reset completely", ui.menu_titles[0][1])

    def test_reset_shown_on_first_screen_with_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("quit"), YES])
            w = seeded_wizard([StubStep("a"), StubStep("b")], ui, tmp,
                              current_index=1, completed=["a"])
            self.assertEqual(w.run(), 0)
            self.assertIn("Reset completely", ui.menu_titles[0][1])
            self.assertEqual(ui.menu_titles[0][1][-1], "Reset completely")

    def test_reset_declined_keeps_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 3 steps: reset is index 6.
            ui = ScriptedUI([MenuResult("select", 6), NO,
                             MenuResult("quit"), YES])
            w = seeded_wizard([StubStep("a"), StubStep("b"), StubStep("c")],
                              ui, tmp, current_index=1, completed=["a"])
            self.assertEqual(w.run(), 0)
            self.assertEqual(st.load_state(Path(tmp) / "state.json").completed, ["a"])

    def test_reset_confirmed_clears_state_and_hides_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("select", 6), YES,   # reset: confirm
                             MenuResult("quit"), YES])       # next overview: exit
            w = seeded_wizard([StubStep("a"), StubStep("b"), StubStep("c")],
                              ui, tmp, current_index=1, completed=["a"])
            self.assertEqual(w.run(), 0)
            self.assertNotIn("Reset completely", ui.menu_titles[2][1])
            saved = st.load_state(Path(tmp) / "state.json")
            self.assertEqual(saved.completed, [])
            self.assertEqual(saved.current_index, 0)

    def test_overview_shell_escape_by_index_then_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("select", 3),  # Shell escape (2 steps)
                             MenuResult("select", 0)])
            w = make_wizard([StubStep("a"), StubStep("b")], ui, tmp)
            with unittest.mock.patch.object(runner, "run_shell", return_value=0) as shell:
                self.assertEqual(w._overview(show_reset=False), 0)
            shell.assert_called_once()

    def test_overview_resume_shows_current_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("quit"), YES])
            w = seeded_wizard([StubStep("a"), StubStep("b")], ui, tmp,
                              current_index=1, completed=["a"])
            w.run()
            self.assertEqual(ui.menu_titles[0][1][:2],
                             ["[completed] Step a", "[current] Step b"])


class TestWizardFlow(unittest.TestCase):
    def test_full_flow_two_steps_finish_then_overview_exit(self):
        # Round 4 task 6: the finish screen has no exit option -- the
        # all-complete screen goes back to the overview, and Exit
        # installer (confirmed) lives there.
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: step a
                       MenuResult("select", 0),  # a: Run
                       MenuResult("select", 0),  # b: Run
                       MenuResult("select", 0),  # all-complete: Back to steps
                       MenuResult("select", 4),  # overview: Exit installer
                       YES],                      # exit confirmation
                results=["continue", "continue"],
            )
            a, b = StubStep("a"), StubStep("b")
            self.assertEqual(make_wizard([a, b], ui, tmp).run(), 0)
            self.assertEqual((a.runs, b.runs), (1, 1))
            self.assertEqual(st.load_state(Path(tmp) / "state.json").completed,
                             ["a", "b"])

    def test_finish_back_to_steps_then_redo(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: a
                       MenuResult("select", 0),  # a: Run
                       MenuResult("select", 0),  # b: Run
                       MenuResult("select", 0),  # all-complete: Back to steps
                       MenuResult("select", 0),  # overview: redo a
                       MenuResult("select", 0),  # a: Run again
                       MenuResult("select", 0),  # b: Run again
                       MenuResult("select", 0),  # all-complete: Back to steps
                       MenuResult("select", 4),  # overview: Exit installer
                       YES],
                results=["continue"] * 4,
            )
            a, b = StubStep("a"), StubStep("b")
            self.assertEqual(make_wizard([a, b], ui, tmp).run(), 0)
            self.assertEqual((a.runs, b.runs), (2, 2))
            self.assertEqual(st.load_state(Path(tmp) / "state.json").completed,
                             ["a", "b"])

    def test_step_back_confirmation_declined_stays_then_confirmed_goes_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: a
                       MenuResult("select", 0),  # a: run
                       MenuResult("select", 2),  # b: Back
                       NO,                        # decline: stay on b
                       MenuResult("select", 2),  # b: Back again
                       YES,                       # confirm: go to a
                       MenuResult("select", 3),  # a: Exit
                       YES],
                results=["continue"],
            )
            a, b = StubStep("a"), StubStep("b")
            w = make_wizard([a, b], ui, tmp)
            self.assertEqual(w.run(), 0)
            self.assertEqual((a.runs, b.runs), (1, 0))
            self.assertEqual(w.current_index, 0)

    def test_step_back_kind_requires_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: a
                       MenuResult("select", 0),  # a: run
                       MenuResult("back"),       # b: back key
                       YES,                      # confirm -> a
                       MenuResult("quit"),       # a: quit key
                       YES],                     # confirm exit
                results=["continue"],
            )
            w = make_wizard([StubStep("a"), StubStep("b")], ui, tmp)
            self.assertEqual(w.run(), 0)
            self.assertEqual(w.current_index, 0)

    def test_back_from_first_step_goes_to_overview(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: a
                       MenuResult("select", 2),  # a: Back
                       YES,                      # confirm -> overview
                       MenuResult("select", 0),  # overview: a again
                       MenuResult("select", 0),  # a: Run
                       MenuResult("select", 0),  # b: Run
                       MenuResult("select", 0),  # all-complete: Back to steps
                       MenuResult("select", 4),  # overview: Exit installer
                       YES],
                results=["continue", "continue"],
            )
            self.assertEqual(make_wizard([StubStep("a"), StubStep("b")], ui, tmp).run(), 0)
            self.assertEqual(len(ui.menu_titles), 9)

    def test_result_back_goes_to_step_start_screen(self):
        # Round 4 task 6: Back on the finish screen goes to *this
        # step's* start screen -- no confirmation, no cross-step move
        # (cross-step Back with confirmation lives on start screens).
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: a
                       MenuResult("select", 0),  # a: Run
                       MenuResult("select", 3),  # a start: Exit installer
                       YES],
                results=["back"],
            )
            w = make_wizard([StubStep("a"), StubStep("b")], ui, tmp)
            self.assertEqual(w.run(), 0)
            self.assertEqual(len(ui.result_calls), 1)
            self.assertEqual(w.current_index, 0)
            # The screen after the finish screen is the start screen
            # (with its Exit installer item), not a confirmation.
            self.assertEqual(ui.menu_titles[2][1],
                             ["Run: Step a", "Shell escape", "Back",
                              "Exit installer"])

    def test_result_quit_is_ignored_no_exit_path(self):
        # Round 4 task 6: the finish screen has no exit path -- the
        # quit key is ignored and the screen is re-shown.
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: a
                       MenuResult("select", 0),  # a: Run
                       MenuResult("select", 3),  # start: Exit installer
                       YES],
                results=["quit", "back"],  # quit ignored -> re-shown -> Back
            )
            a = StubStep("a")
            self.assertEqual(make_wizard([a], ui, tmp).run(), 0)
            self.assertEqual(a.runs, 1)
            self.assertEqual(len(ui.result_calls), 2)  # finish screen re-shown

    def test_all_complete_screen_quit_hint(self):
        # Round 4 task 7: the all-complete screen ignores the quit key;
        # it passes the hint that exit lives on the main menu and the
        # step start screens (shown by the backends on the re-show).
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: step a
                       MenuResult("select", 0),  # a: Run
                       MenuResult("select", 0),  # all-complete: Back to steps
                       MenuResult("select", 3),  # overview: Exit installer
                       YES],
                results=["continue"],
            )
            self.assertEqual(make_wizard([StubStep("a")], ui, tmp).run(), 0)
            complete = next(entry for entry in ui.menu_titles
                            if entry[1] == ["Back to steps", "Shell escape"])
            self.assertEqual(complete[6], QUIT_HINT)

    def test_step_exit_confirmation_declined_then_confirmed(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: a
                       MenuResult("select", 3),  # a: Exit
                       NO,                       # decline: stay
                       MenuResult("select", 3),  # a: Exit again
                       YES],
            )
            a = StubStep("a")
            self.assertEqual(make_wizard([a], ui, tmp).run(), 0)
            self.assertEqual(a.runs, 0)

    def test_shell_escape_returns_to_same_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: a
                       MenuResult("shell"),      # a start: shell escape
                       MenuResult("select", 0),  # a: Run
                       MenuResult("select", 0),  # b: Run
                       MenuResult("select", 0),  # all-complete: Back to steps
                       MenuResult("select", 4),  # overview: Exit installer
                       YES],
                results=["continue", "continue"],
            )
            with unittest.mock.patch.object(runner, "run_shell", return_value=0) as shell:
                self.assertEqual(make_wizard([StubStep("a"), StubStep("b")], ui, tmp).run(), 0)
            shell.assert_called_once()

    def test_failed_step_offers_retry_and_is_not_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            step = StubStep("flaky", returncode=3)
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview
                       MenuResult("select", 0),  # Run (fails)
                       MenuResult("select", 0),  # start: Run again (fails)
                       MenuResult("select", 3),  # start: Exit installer
                       YES],                     # exit confirmation
                results=["retry", "back"],  # Retry/Back -> start screen
            )
            w = make_wizard([step], ui, tmp)
            self.assertEqual(w.run(), 0)
            self.assertEqual(step.runs, 2)
            self.assertEqual(st.load_state(Path(tmp) / "state.json").completed, [])

    def test_wizard_opens_one_step_log_per_run(self):
        # Round 4 task 4: the wizard opens exactly one log per step run
        # (<step>-<timestamp>.log under log_dir) and hands it to the step
        # via the context. Two runs of the same step get two distinct
        # files; nothing else is written to the log dir.
        with tempfile.TemporaryDirectory() as tmp:
            step = StubStep("flaky", returncode=3)
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview
                       MenuResult("select", 0),  # Run (fails)
                       MenuResult("select", 0),  # start: Run again (fails)
                       MenuResult("select", 3),  # start: Exit installer
                       YES],                     # exit confirmation
                results=["retry", "back"],
            )
            w = make_wizard([step], ui, tmp)
            self.assertEqual(w.run(), 0)
            self.assertEqual(step.runs, 2)
            self.assertTrue(all(p is not None for p in step.step_logs))
            self.assertNotEqual(step.step_logs[0], step.step_logs[1])
            for path in step.step_logs:
                self.assertEqual(path.parent, Path(tmp) / "logs")
                self.assertTrue(path.name.startswith("flaky-"))
                self.assertTrue(path.name.endswith(".log"))
                self.assertTrue(path.is_file())
                self.assertIn("# step: flaky", path.read_text(encoding="utf-8"))
            logs = list((Path(tmp) / "logs").glob("*.log"))
            self.assertEqual(sorted(p.name for p in logs),
                             sorted(p.name for p in step.step_logs))

    def test_jump_back_and_redo_keeps_later_steps_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: redo a
                       MenuResult("select", 0),  # a: run
                       MenuResult("select", 0),  # b: run
                       MenuResult("select", 3),  # c: Exit
                       YES],
                results=["continue", "continue"],
            )
            a, b, c = StubStep("a"), StubStep("b"), StubStep("c")
            w = seeded_wizard([a, b, c], ui, tmp, current_index=1, completed=["a", "b"])
            self.assertEqual(w.run(), 0)
            self.assertEqual((a.runs, b.runs, c.runs), (1, 1, 0))
            self.assertEqual(st.load_state(Path(tmp) / "state.json").completed, ["a", "b"])

    def test_step_screen_shows_completed_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("quit"), YES])
            w = seeded_wizard([StubStep("a")], ui, tmp, current_index=0, completed=["a"])
            # Jump straight to the step screen via the overview path is
            # awkward to script; check the marker helper + info via _step_screen.
            ui2 = ScriptedUI([MenuResult("select", 3), YES])  # Exit, confirm
            w.ui = ui2
            self.assertEqual(w._step_screen(w.steps[0]), "quit")
            self.assertTrue(any("[completed]" in line for line in ui2.menu_titles[0][2]))


class TestTask17StatusLineAndSave(unittest.TestCase):
    """Round 5 task 17: the honest per-step status line and the
    immediate-save callback on the step context (Ctrl+C resume)."""

    def test_default_completed_status_keeps_the_redo_wording(self):
        # network/disks (and every step that does not override it) keep
        # the classic wording -- regression.
        self.assertIn("running again redoes this step",
                      Step.completed_status)
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("select", 3), YES])
            w = seeded_wizard([StubStep("a")], ui, tmp, current_index=0,
                             completed=["a"])
            self.assertEqual(w._step_screen(w.steps[0]), "quit")
            self.assertTrue(any("running again redoes this step"
                               in line for line in ui.menu_titles[0][2]))

    def test_step_overrides_the_completed_status_line(self):
        # A step whose re-entry does NOT redo its work (e.g. the stage
        # step) overrides the line with a truthful one; the wizard shows
        # exactly that.
        class ContinueOnlyStep(Step):
            id = "continue_only"
            title = "Step continue_only"
            completed_status = ("Status: [completed] — re-entering offers "
                               "only Continue; the cycle is not redone")

        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("select", 3), YES])
            w = seeded_wizard([ContinueOnlyStep()], ui, tmp,
                             current_index=0, completed=["continue_only"])
            self.assertEqual(w._step_screen(w.steps[0]), "quit")
            self.assertTrue(any("only Continue" in line
                               for line in ui.menu_titles[0][2]))
            self.assertFalse(any("redoes this step"
                                in line for line in ui.menu_titles[0][2]))

    def test_context_save_persists_the_state_file_on_demand(self):
        # Task 17: every wizard-built step context carries a save
        # callback that writes the state file IMMEDIATELY (the Ctrl+C
        # resume guarantee -- e.g. the stage step's mid-run flags). A
        # bare context (direct step invocation, tests) has none.
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([])
            w = make_wizard([StubStep("a")], ui, tmp)
            ctx = w._context()
            self.assertIsNotNone(ctx.save)
            ctx.state.data["probe"] = True
            ctx.save()
            loaded = st.load_state(Path(tmp) / "state.json")
            self.assertTrue(loaded.data["probe"])
            bare = StepContext(dry_run=True, log_dir=Path(tmp),
                               suspended=contextlib.nullcontext)
            self.assertIsNone(bare.save)


class TestNavigationModel(unittest.TestCase):
    """Round 4 task 6: the start/setup/finish navigation model.

    Exit installer exists ONLY on the overview and the step start
    screens; shell escape always returns to exactly the screen the
    user left; a step signals Back from its first setup screen with
    :class:`StepBack` (start screen, no finish screen).
    """

    def test_start_screen_items_include_exit_installer(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("quit"), YES])
            w = make_wizard([StubStep("a")], ui, tmp)
            self.assertEqual(w._step_screen(w.steps[0]), "quit")
            self.assertEqual(ui.menu_titles[0][1],
                             ["Run: Step a", "Shell escape", "Back",
                              "Exit installer"])

    def test_finish_screen_items_have_no_exit(self):
        from gentoo_install import ui as ui_module
        items, actions = ui_module.result_items(
            RunResult(["x"], 0, Path("/tmp/x.log")))
        self.assertEqual(items, ["Continue", "View log", "Back",
                                 "Shell escape"])
        self.assertNotIn("quit", actions.values())
        items, actions = ui_module.result_items(RunResult(["x"], 1, None))
        self.assertEqual(items, ["Retry", "Back", "Shell escape"])
        self.assertNotIn("quit", actions.values())

    def test_all_complete_screen_has_no_exit(self):
        # The all-steps-complete screen offers only Back to steps and
        # Shell escape -- Exit installer lives on the overview.
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI([MenuResult("select", 0)])
            w = make_wizard([StubStep("a")], ui, tmp)
            w._finish()  # returns when the user goes back
            self.assertEqual(ui.menu_titles[0][1],
                             ["Back to steps", "Shell escape"])

    def test_shell_escape_from_finish_screen_returns_to_finish_screen(self):
        # Bug 1: escaping the shell from the finish screen must return
        # to exactly that screen -- not to the step start screen.
        with tempfile.TemporaryDirectory() as tmp:
            a = StubStep("a")
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: a
                       MenuResult("select", 0),  # a: Run
                       MenuResult("select", 0),  # all-complete: Back to steps
                       MenuResult("select", 3),  # overview: Exit installer
                       YES],
                results=["shell", "continue"],
            )
            with unittest.mock.patch.object(runner, "run_shell", return_value=0) as shell:
                self.assertEqual(make_wizard([a], ui, tmp).run(), 0)
            shell.assert_called_once()
            # The step ran exactly once and the finish screen was
            # shown twice: after the shell it was re-shown (had the
            # shell returned to the start screen, Run would have
            # consumed another menu entry and run the step again).
            self.assertEqual(a.runs, 1)
            self.assertEqual(len(ui.result_calls), 2)

    def test_stepback_from_setup_screen_shows_start_screen_no_finish(self):
        # Back from a step's first setup screen: the wizard re-shows
        # the start screen without a finish screen (no result, no
        # completion), from where Exit installer is available.
        class SetupStep(Step):
            def __init__(self):
                self.id = "setup"
                self.title = "Step setup"
                self.runs = 0

            def run(self, ctx: StepContext) -> RunResult:
                self.runs += 1
                if self.runs == 1:
                    raise StepBack  # Back from the first setup screen
                return RunResult(command=[self.id], returncode=0,
                                 log_path=Path("/tmp/log"),
                                 dry_run=ctx.dry_run)

        with tempfile.TemporaryDirectory() as tmp:
            step = SetupStep()
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: setup
                       MenuResult("select", 0),  # start: Run (StepBack)
                       MenuResult("select", 3),  # start again: Exit installer
                       YES],
                results=[],  # no finish screen is ever shown
            )
            w = make_wizard([step], ui, tmp)
            self.assertEqual(w.run(), 0)
            self.assertEqual(step.runs, 1)
            self.assertEqual(ui.result_calls, [])
            self.assertEqual(st.load_state(Path(tmp) / "state.json").completed,
                             [])

    def test_finish_back_stays_within_step_no_confirmation(self):
        # Finish-screen Back is within-step navigation: it re-shows
        # this step's start screen with NO confirmation menu (the
        # confirmation rule is for cross-step Back on start screens).
        with tempfile.TemporaryDirectory() as tmp:
            ui = ScriptedUI(
                menus=[MenuResult("select", 0),  # overview: a
                       MenuResult("select", 0),  # a: Run
                       MenuResult("select", 3),  # a start: Exit installer
                       YES],
                results=["back"],
            )
            self.assertEqual(make_wizard([StubStep("a")], ui, tmp).run(), 0)
            # The only Yes/No menu is the final Exit-installer
            # confirmation (menu_titles[-1]); the finish-screen Back
            # itself re-showed the start screen with no confirmation.
            self.assertNotIn(["Yes", "No"], [t[1] for t in ui.menu_titles[:-1]])


class TestDefaultSteps(unittest.TestCase):
    def test_build_default_steps_order_and_titles(self):
        steps = build_default_steps()
        self.assertEqual([s.id for s in steps],
                         ["network", "disks", "stage_file", "base_system",
                          "kernel", "system", "tools", "bootloader", "finalizing"])
        self.assertEqual([s.title for s in steps],
                         ["Configure the network", "Preparing the disks",
                          "The stage file", "Installing base system",
                          "Configuring the kernel", "Configuring the system",
                          "Installing tools", "Configuring the bootloader",
                          "Finalizing"])

    def test_placeholder_steps_run_no_commands_and_write_marker(self):
        # Round 4a: network is real (check-only) and disks is real
        # (plan/editor only). Round 5: stage_file is real too; the
        # other six remain placeholders.
        placeholders = [s for s in build_default_steps()
                        if s.id not in ("network", "disks", "stage_file")]
        self.assertEqual(len(placeholders), 6)
        with tempfile.TemporaryDirectory() as tmp:
            for step in placeholders:
                with self.subTest(step=step.id):
                    ctx = StepContext(dry_run=True, log_dir=Path(tmp),
                                      suspended=contextlib.nullcontext)
                    result = step.run(ctx)
                    self.assertEqual(result.returncode, 0)
                    self.assertTrue(result.dry_run)
                    self.assertIn(step.title, result.log_path.read_text())
                    self.assertIn("no commands executed", result.log_path.read_text())
                    self.assertIn(step.id, result.log_path.name)


if __name__ == "__main__":
    unittest.main()
