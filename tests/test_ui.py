import io
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gentoo_install import ui  # noqa: E402
from gentoo_install.runner import RunResult  # noqa: E402

EXPECTED_TITLE_ART: tuple[str, ...] = (
    r'   ______           __                 ____           __        ____   _____           _       __',
    r'  / ____/__  ____  / /_____  ____     /  _/___  _____/ /_____ _/ / /  / ___/__________(_)___  / /_',
    r' / / __/ _ \/ __ \/ __/ __ \/ __ \    / // __ \/ ___/ __/ __ `/ / /   \__ \/ ___/ ___/ / __ \/ __/',
    r'/ /_/ /  __/ / / / /_/ /_/ / /_/ /  _/ // / / (__  ) /_/ /_/ / / /   ___/ / /__/ /  / / /_/ / /_',
    r'\____/\___/_/ /_/\__/\____/\____/  /___/_/ /_/____/\__/\__,_/_/_/   /____/\___/_/  /_/ .___/\__/',
    r'                                                                                     /_/',
)


class TestTitleWidth(unittest.TestCase):
    def test_art_width_is_longest_line(self):
        self.assertEqual(ui.art_width(("ab", "abcd", "a")), 4)
        self.assertEqual(ui.art_width(()), 0)

    def test_art_used_when_it_fits(self):
        art = ("xxxx", "yy")
        self.assertEqual(ui.title_lines_for_width(art, "Plain", 6), ["xxxx", "yy"])
        self.assertEqual(ui.title_lines_for_width(art, "Plain", 100), ["xxxx", "yy"])

    def test_falls_back_one_column_short(self):
        art = ("xxxx", "yy")  # needs 4 + 2 = 6 columns
        self.assertEqual(ui.title_lines_for_width(art, "Plain", 5), ["Plain"])
        self.assertEqual(ui.title_lines_for_width(art, "Plain", 4), ["Plain"])

    def test_real_art_boundary_derived_from_art(self):
        width = ui.art_width(ui.TITLE_ART)
        self.assertGreater(width, 10)
        self.assertEqual(len(ui.title_lines_for_width(ui.TITLE_ART, ui.PLAIN_TITLE, width + 2)),
                         len(ui.TITLE_ART))
        self.assertEqual(ui.title_lines_for_width(ui.TITLE_ART, ui.PLAIN_TITLE, width + 1),
                         [ui.PLAIN_TITLE])

    def test_title_art_matches_lead_supplied_copy_byte_for_byte(self):
        self.assertEqual(ui.TITLE_ART, EXPECTED_TITLE_ART)
        self.assertEqual(len(ui.TITLE_ART), len(EXPECTED_TITLE_ART))
        for got, want in zip(ui.TITLE_ART, EXPECTED_TITLE_ART):
            self.assertEqual(got.encode("utf-8"), want.encode("utf-8"))

    def test_empty_art_always_plain(self):
        self.assertEqual(ui.title_lines_for_width((), "Plain", 200), ["Plain"])


class FakeStdscr:
    """Minimal stdscr stand-in recording every addstr call."""

    def __init__(self, rows, cols):
        self._rows, self._cols = rows, cols
        self.calls = []  # (y, x, text, attr)

    def getmaxyx(self):
        return (self._rows, self._cols)

    def erase(self):
        pass

    def refresh(self):
        pass

    def addstr(self, y, x, text, attr=0):
        self.calls.append((y, x, text, attr))


@unittest.skipIf(ui.curses is None, "curses is not available")
class TestCursesTitleDrawing(unittest.TestCase):
    def _draw(self, rows, cols, art_lines=ui.TITLE_ART, plain_title=ui.PLAIN_TITLE):
        fake = FakeStdscr(rows, cols)
        obj = object.__new__(ui.CursesUI)  # bypass __init__ (no real terminal)
        obj._stdscr = fake
        obj._draw(art_lines, plain_title, ["One", "Two"], 0, [], ui.FOOTER_HINT, ())
        return fake

    def test_art_lines_drawn_as_one_block_at_single_left_edge(self):
        # Regression test: per-line centering shifted shorter lines right
        # and destroyed the slanted block. All art lines must share one x.
        cols = 200
        fake = self._draw(40, cols)
        title_calls = fake.calls[: len(ui.TITLE_ART)]
        self.assertEqual([c[2] for c in title_calls], list(ui.TITLE_ART))
        expected_left = (cols - ui.art_width(ui.TITLE_ART)) // 2
        self.assertEqual({c[1] for c in title_calls}, {expected_left})
        self.assertEqual([c[0] for c in title_calls],
                         list(range(title_calls[0][0], title_calls[0][0] + len(title_calls))))

    def test_prompt_reads_getstr_and_restores_terminal_modes(self):
        class PromptStdscr(FakeStdscr):
            def __init__(self):
                super().__init__(24, 80)
                self.getstr_calls = []

            def getstr(self, y, x, n):
                self.getstr_calls.append((y, x, n))
                return b"3"

        fake = PromptStdscr()
        obj = object.__new__(ui.CursesUI)
        obj._stdscr = fake
        with unittest.mock.patch.object(ui.curses, "echo"), \
                unittest.mock.patch.object(ui.curses, "noecho"), \
                unittest.mock.patch.object(ui.curses, "curs_set"):
            self.assertEqual(obj.prompt("Size in GiB:"), "3")
        self.assertEqual(len(fake.getstr_calls), 1)

    def test_plain_title_fallback_is_centered_and_bold(self):
        cols = 40  # too narrow for the art
        fake = self._draw(24, cols)
        self.assertEqual(fake.calls[0][2], ui.PLAIN_TITLE)
        self.assertEqual(fake.calls[0][1], (cols - len(ui.PLAIN_TITLE)) // 2)
        self.assertEqual(fake.calls[0][3], ui.curses.A_BOLD)


@unittest.skipIf(ui.curses is None, "curses is not available")
class TestCursesPrompt(unittest.TestCase):
    """CursesUI.prompt via a fake stdscr (no real terminal)."""

    def _make_ui(self, getstr_result=None, getstr_exc=None):
        class PromptStdscr(FakeStdscr):
            def __init__(self):
                super().__init__(24, 80)
                self.getstr_calls = []

            def getstr(self, y, x, n):
                self.getstr_calls.append((y, x, n))
                if getstr_exc is not None:
                    raise getstr_exc
                return getstr_result

        fake = PromptStdscr()
        obj = object.__new__(ui.CursesUI)  # bypass __init__ (no real terminal)
        obj._stdscr = fake
        return obj, fake

    def _prompt(self, obj, text, **kwargs):
        with unittest.mock.patch.object(ui.curses, "echo"), \
                unittest.mock.patch.object(ui.curses, "noecho"), \
                unittest.mock.patch.object(ui.curses, "curs_set"):
            return obj.prompt(text, **kwargs)

    def test_value_returned(self):
        obj, fake = self._make_ui(getstr_result=b"3")
        self.assertEqual(self._prompt(obj, "Size in GiB:"), "3")
        self.assertEqual(len(fake.getstr_calls), 1)
        obj, _fake = self._make_ui(getstr_result="  4  ")
        self.assertEqual(self._prompt(obj, "Size in GiB:"), "4")

    def test_default_on_empty(self):
        obj, fake = self._make_ui(getstr_result=b"")
        self.assertEqual(self._prompt(obj, "Size in GiB:", default="2"), "2")
        self.assertTrue(any("[2]" in call[2] for call in fake.calls),
                        fake.calls)

    def test_empty_without_default_returns_empty_string(self):
        obj, _fake = self._make_ui(getstr_result=b"")
        self.assertEqual(self._prompt(obj, "Size in GiB:"), "")

    def test_curses_error_returns_none(self):
        obj, _fake = self._make_ui(getstr_exc=ui.curses.error("interrupted"))
        self.assertIsNone(self._prompt(obj, "Size in GiB:"))

    def test_keyboard_interrupt_returns_none(self):
        obj, _fake = self._make_ui(getstr_exc=KeyboardInterrupt())
        self.assertIsNone(self._prompt(obj, "Size in GiB:"))


class TestSelectionSkipping(unittest.TestCase):
    def test_selectable_indices_excludes_blocked(self):
        self.assertEqual(ui.selectable_indices(5, (1, 3)), [0, 2, 4])
        self.assertEqual(ui.selectable_indices(3), [0, 1, 2])

    def test_move_selection_skips_blocked_and_wraps(self):
        self.assertEqual(ui.move_selection(0, 1, 5, (1,)), 2)
        self.assertEqual(ui.move_selection(2, -1, 5, (1,)), 0)
        self.assertEqual(ui.move_selection(4, 1, 5, (1,)), 0)
        self.assertEqual(ui.move_selection(0, -1, 5, (1,)), 4)

    def test_snap_selection_moves_off_blocked(self):
        self.assertEqual(ui.snap_selection(1, 5, (1,)), 2)
        self.assertEqual(ui.snap_selection(4, 5, (4,)), 0)
        self.assertEqual(ui.snap_selection(0, 5, (1,)), 0)


class TestBoxGeometry(unittest.TestCase):
    def test_box_is_centered(self):
        x, y, w, h = ui.compute_box_geometry(80, 24, item_count=3, title_height=1,
                                              info_height=2, content_width=10)
        self.assertEqual(w, 14)
        self.assertEqual(h, 5)
        self.assertEqual(x, (80 - 14) // 2)
        self.assertGreater(y, 0)

    def test_box_never_exceeds_terminal(self):
        x, y, w, h = ui.compute_box_geometry(20, 8, item_count=5, title_height=1,
                                             info_height=1, content_width=60)
        self.assertLessEqual(x + w, 20)
        self.assertGreaterEqual(x, 1)


    def test_box_fits_narrow_terminals(self):
        for cols in (5, 10):
            with self.subTest(cols=cols):
                x, y, w, h = ui.compute_box_geometry(
                    cols, 24, item_count=3, title_height=1, info_height=2,
                    content_width=60)  # content wider than the terminal
                self.assertLessEqual(w, cols)
                self.assertGreaterEqual(w, 1)
                self.assertGreaterEqual(x, 0)
                self.assertLessEqual(x + w, cols)
                self.assertGreaterEqual(y, 1)
                self.assertGreaterEqual(h, 2)

    def test_box_tiny_widths_do_not_crash(self):
        for cols in (0, 1, 2, 3):
            with self.subTest(cols=cols):
                x, y, w, h = ui.compute_box_geometry(
                    cols, 8, item_count=2, title_height=1, info_height=1,
                    content_width=20)
                self.assertGreaterEqual(w, 1)
                self.assertGreaterEqual(x, 0)
                self.assertGreaterEqual(y, 1)
                if cols >= 1:
                    self.assertLessEqual(x + w, cols)


class FakePlainUI(ui.PlainTextUI):
    """Plain UI driven by a scripted list of inputs; captures output."""

    def __init__(self, inputs, cols=80):
        self._inputs = iter(inputs)
        self.output = io.StringIO()
        super().__init__(input_func=lambda _prompt: next(self._inputs),
                         print_func=lambda *a: print(*a, file=self.output),
                         size_func=lambda: (24, cols))


class TestPlainTextUI(unittest.TestCase):
    def test_number_selects_item(self):
        u = FakePlainUI(["2"])
        outcome = u.show_menu(ui.TITLE_ART, ui.PLAIN_TITLE, ["One", "Two", "Three"])
        self.assertEqual(outcome, ui.MenuResult(kind="select", index=1))
        self.assertIn("=", u.output.getvalue())
        self.assertIn("2. Two", u.output.getvalue())

    def test_shell_quit_back_keys(self):
        for key, kind in [("s", "shell"), ("q", "quit"), ("b", "back")]:
            with self.subTest(key=key):
                outcome = FakePlainUI([key]).show_menu((), "T", ["Only"])
                self.assertEqual(outcome.kind, kind)

    def test_out_of_range_reprompts(self):
        outcome = FakePlainUI(["9", "1"]).show_menu((), "T", ["Only"])
        self.assertEqual(outcome, ui.MenuResult(kind="select", index=0))

    def test_non_selectable_number_is_rejected_then_selectable_works(self):
        # Index 1 (the separator) is blocked: entering 2 reprompts.
        u = FakePlainUI(["2", "1"])
        outcome = u.show_menu((), "T", ["One", "-------", "Three"], non_selectable=(1,))
        self.assertEqual(outcome, ui.MenuResult(kind="select", index=0))
        self.assertIn("not selectable", u.output.getvalue())
        self.assertNotIn("2. -------", u.output.getvalue())

    def test_narrow_terminal_uses_plain_title(self):
        u = FakePlainUI(["1"], cols=10)
        u.show_menu(ui.TITLE_ART, ui.PLAIN_TITLE, ["Go"])
        self.assertIn(ui.PLAIN_TITLE, u.output.getvalue())
        self.assertNotIn(ui.TITLE_ART[0], u.output.getvalue())

    def test_wide_terminal_shows_art(self):
        u = FakePlainUI(["1"], cols=200)
        u.show_menu(ui.TITLE_ART, ui.PLAIN_TITLE, ["Go"])
        self.assertIn(ui.TITLE_ART[0], u.output.getvalue())

    def test_prompt_returns_answer_and_uses_default_on_empty(self):
        u = FakePlainUI(["4", ""])
        self.assertEqual(u.prompt("Size in GiB:"), "4")
        self.assertEqual(u.prompt("Size in GiB:", default="2"), "2")

    def test_prompt_eof_returns_none(self):
        u = ui.PlainTextUI(input_func=lambda _p: (_ for _ in ()).throw(EOFError()))
        self.assertIsNone(u.prompt("Size:"))

    def test_show_result_success_and_failure(self):
        success = RunResult(command=["echo", "hi"], returncode=0,
                            log_path=Path("/tmp/ok.log"))
        self.assertEqual(FakePlainUI(["1"]).show_result(success), "continue")
        # With a log path, View log is index 2, so Back is "3".
        self.assertEqual(FakePlainUI(["3"]).show_result(success), "back")

        failure = RunResult(command=["false"], returncode=7, log_path=Path("/tmp/bad.log"))
        self.assertEqual(FakePlainUI(["1"]).show_result(failure), "retry")
        u = FakePlainUI(["1"])
        u.show_result(failure)
        self.assertIn("Exit code: 7", u.output.getvalue())
        self.assertIn("/tmp/bad.log", u.output.getvalue())

    def test_show_result_view_log_returns_to_result_menu(self):
        # View log ("2") pages the log, then the menu is re-shown;
        # Continue ("1") then returns to the wizard.
        from gentoo_install import runner
        success = RunResult(command=["echo", "hi"], returncode=0,
                            log_path=Path("/tmp/ok.log"))
        with unittest.mock.patch.object(runner, "view_log", return_value=0) as view:
            self.assertEqual(FakePlainUI(["2", "1"]).show_result(success),
                             "continue")
        view.assert_called_once()
        self.assertEqual(view.call_args.args[0], Path("/tmp/ok.log"))

    def test_show_result_view_log_on_failure_returns_to_result_menu(self):
        from gentoo_install import runner
        failure = RunResult(command=["false"], returncode=7,
                            log_path=Path("/tmp/bad.log"))
        with unittest.mock.patch.object(runner, "view_log", return_value=0) as view:
            # View log ("2"), then Retry ("1").
            self.assertEqual(FakePlainUI(["2", "1"]).show_result(failure),
                             "retry")
        view.assert_called_once()

    def test_show_result_without_log_path_has_no_view_log(self):
        result = RunResult(command=["x"], returncode=0, log_path=None)
        # Back stays "2" without a log path.
        self.assertEqual(FakePlainUI(["2"]).show_result(result), "back")
        u = FakePlainUI(["1"])
        u.show_result(result)
        self.assertNotIn("View log", u.output.getvalue())

    def test_show_result_displays_summary_when_present(self):
        result = RunResult(command=["ping", "1.1.1.1"], returncode=1,
                           log_path=Path("/tmp/bad.log"),
                           summary="FAIL: no IPv4 address on any "
                                   "non-loopback interface.\n"
                                   "Fix manually in the shell (check the "
                                   "cable, run nmtui), then retry.")
        u = FakePlainUI(["1"])
        self.assertEqual(u.show_result(result), "retry")
        self.assertIn("no IPv4 address", u.output.getvalue())
        self.assertIn("run nmtui", u.output.getvalue())
        self.assertIn("Exit code: 1", u.output.getvalue())


class TestResultHelpers(unittest.TestCase):
    def test_summary_defaults_to_none(self):
        self.assertIsNone(RunResult(["x"], 0, None).summary)

    def test_result_info_lines_includes_summary_when_present(self):
        result = RunResult(["ping", "1.1.1.1"], 0, Path("/tmp/ok.log"),
                           summary="Network OK: interface enp0s3, "
                                   "IPv4 192.168.1.42\nDNS OK")
        lines = ui.result_info_lines(result)
        self.assertIn("Network OK: interface enp0s3, IPv4 192.168.1.42",
                      lines)
        self.assertIn("DNS OK", lines)
        self.assertIn("Exit code: 0", lines)

    def test_result_info_lines_unchanged_when_summary_absent(self):
        for result in (RunResult(["x"], 0, None),
                       RunResult(["x"], 1, Path("/tmp/bad.log"),
                                 summary=None)):
            with self.subTest(returncode=result.returncode):
                self.assertEqual(ui.result_info_lines(result)[:2],
                                 [f"Exit code: {result.returncode}", "Command: x"])
        # Explicitly: no stray blank/summary line is injected.
        self.assertNotIn("", ui.result_info_lines(RunResult(["x"], 0, None)))

    def test_items_map(self):
        # Round 4 task 6: the result screen is a finish screen -- no
        # exit-installer option (Exit lives on the overview and the
        # step start screens only).
        items, actions = ui.result_items(RunResult(["x"], 0, None))
        self.assertEqual(items, ["Continue", "Back", "Shell escape"])
        self.assertEqual(actions, {0: "continue", 1: "back", 2: "shell"})
        items, actions = ui.result_items(RunResult(["x"], 1, None))
        self.assertEqual(items, ["Retry", "Back", "Shell escape"])
        self.assertEqual(actions, {0: "retry", 1: "back", 2: "shell"})
        self.assertEqual(items[0], "Retry")

    def test_items_include_view_log_only_with_log_path(self):
        for rc, primary in ((0, "Continue"), (1, "Retry")):
            with self.subTest(returncode=rc):
                items, actions = ui.result_items(
                    RunResult(["x"], rc, Path("/tmp/x.log")))
                self.assertEqual(items, [primary, "View log", "Back",
                                         "Shell escape"])
                self.assertEqual(actions, {0: "retry" if rc else "continue",
                                           1: "view_log", 2: "back",
                                           3: "shell"})
                items, actions = ui.result_items(RunResult(["x"], rc, None))
                self.assertNotIn("View log", items)
                self.assertNotIn("view_log", actions.values())


if __name__ == "__main__":
    unittest.main()
