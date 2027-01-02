import contextlib
import io
import re
import sys
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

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
        # Round 4 task 7: the menu box uses double-line borders.
        self.assertIn("╔", u.output.getvalue())
        self.assertIn("╝", u.output.getvalue())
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

    def test_eof_aborts_without_spinning_on_quit_ignored_screen(self):
        # Round 4 task 13 regression guard: with an input that exhausts
        # (EOFError on every call), show_menu must raise promptly instead
        # of re-showing the menu forever. The call cap below turns a
        # spinning regression into a test failure, not a hang.
        class BoundedEOF:
            def __init__(self, limit=10):
                self.limit = limit
                self.calls = 0

            def __call__(self, _prompt):
                self.calls += 1
                if self.calls > self.limit:
                    raise AssertionError(
                        f"input called {self.calls} times -- EOF spin")
                raise EOFError()

        bounded = BoundedEOF()
        u = ui.PlainTextUI(input_func=bounded, print_func=lambda *a: None,
                           size_func=lambda: (24, 80))
        with self.assertRaises(ui.UIAborted):
            u.show_menu((), "T", ["Only"], quit_hint=ui.QUIT_HINT)
        self.assertEqual(bounded.calls, 1)

    def test_prompt_returns_answer_and_uses_default_on_empty(self):
        u = FakePlainUI(["4", ""])
        self.assertEqual(u.prompt("Size in GiB:"), "4")
        self.assertEqual(u.prompt("Size in GiB:", default="2"), "2")

    def test_prompt_eof_returns_none(self):
        u = ui.PlainTextUI(input_func=lambda _p: (_ for _ in ()).throw(EOFError()))
        self.assertIsNone(u.prompt("Size:"))

    def test_show_menu_eof_raises_uiaborted(self):
        # Round 4 task 13: EOF on the plain backend is a clean, distinct
        # abort (UIAborted), not a "quit" result -- on quit-ignored
        # screens (quit_hint set) a returned quit would re-show forever.
        eof_input = lambda _p: (_ for _ in ()).throw(EOFError())  # noqa: E731
        u = ui.PlainTextUI(input_func=eof_input,
                           print_func=lambda *a: None,
                           size_func=lambda: (24, 80))
        with self.assertRaises(ui.UIAborted):
            u.show_menu((), "T", ["Only"], quit_hint=ui.QUIT_HINT)
        # Also on screens where quit is honoured: EOF is never a
        # user-chosen quit.
        with self.assertRaises(ui.UIAborted):
            u.show_menu((), "T", ["Only"])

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


# ---------------------------------------------------------------------------
# Round 4 task 7: visual pass (double-line menu box, unboxed info
# sections with separators, left alignment, word-safe wrapping, quit hint)
# ---------------------------------------------------------------------------

class TestWordSafeWrapping(unittest.TestCase):
    def test_wraps_at_word_boundaries(self):
        self.assertEqual(ui.wrap_word_safe("alpha beta gamma delta", 11),
                         ["alpha beta", "gamma delta"])

    def test_never_breaks_mid_word(self):
        # A word longer than the width gets its own line, never split.
        lines = ui.wrap_word_safe("short averylongunbreakableword tail", 10)
        self.assertEqual(lines, ["short", "averylongunbreakableword", "tail"])

    def test_words_preserved_in_order(self):
        text = "the quick brown fox jumps over the lazy dog 0123456789"
        lines = ui.wrap_word_safe(text, 13)
        self.assertEqual(" ".join(lines).split(), text.split())

    def test_empty_and_whitespace(self):
        self.assertEqual(ui.wrap_word_safe("", 10), [""])
        self.assertEqual(ui.wrap_word_safe("   ", 10), [""])

    def test_width_clamped_to_at_least_one(self):
        self.assertEqual(ui.wrap_word_safe("ab cd", 0), ["ab", "cd"])


class TestSectionLines(unittest.TestCase):
    def test_separator_after_every_section(self):
        lines = ui.section_lines([["a", "b"], ["c"]], 40)
        self.assertEqual(lines, ["a", "b", ui.SECTION_SEPARATOR,
                                 "c", ui.SECTION_SEPARATOR])

    def test_separator_is_eight_dashes(self):
        self.assertEqual(ui.SECTION_SEPARATOR, "--------")

    def test_section_text_is_wrapped(self):
        lines = ui.section_lines([["aaa bbb ccc"]], 7)
        self.assertEqual(lines, ["aaa bbb", "ccc", ui.SECTION_SEPARATOR])

    def test_menu_box_helpers(self):
        self.assertEqual(ui.menu_box_top(6), "╔════╗")
        self.assertEqual(ui.menu_box_bottom(6), "╚════╝")
        self.assertEqual(ui.menu_box_top(0), "")
        self.assertEqual(ui.menu_box_bottom(0), "")
        self.assertEqual(ui.menu_box_top(1), "╔")


class TestPlainSectionsAndBox(unittest.TestCase):
    def test_sections_rendered_above_box_separated(self):
        u = FakePlainUI(["1"])
        u.show_menu((), "T", ["Go"],
                    info_sections=[["status line"], ["command line"]])
        out = u.output.getvalue()
        i_status = out.index("status line")
        i_cmd = out.index("command line")
        i_box = out.index("╔")
        seps = [m.start() for m in
                re.finditer(re.escape(ui.SECTION_SEPARATOR), out)]
        # Order: status, separator, command, separator, menu box.
        self.assertEqual(len(seps), 2)
        self.assertLess(i_status, seps[0])
        self.assertLess(seps[0], i_cmd)
        self.assertLess(i_cmd, seps[1])
        self.assertLess(seps[1], i_box)

    def test_sections_left_aligned_at_common_margin(self):
        u = FakePlainUI(["1"])
        u.show_menu((), "T", ["Go"],
                    info_sections=[["short"],
                                   ["a considerably longer line of text"]])
        content = [ln for ln in u.output.getvalue().splitlines()
                   if ln == ui.SECTION_SEPARATOR
                   or ln.startswith(("short", "a considerably"))]
        # 2 content lines + one separator after each section.
        self.assertEqual(len(content), 4)
        for ln in content:
            self.assertEqual(ln, ln.lstrip())  # common left edge, no indent

    def test_sections_wrap_never_mid_word(self):
        text = "wrapping keeps whole words on every single line"
        u = FakePlainUI(["1"], cols=20)
        u.show_menu((), "T", ["Go"], info_sections=[[text]])
        out_lines = u.output.getvalue().splitlines()
        i_box = next(i for i, ln in enumerate(out_lines) if ln.startswith("╔"))
        wrapped = [ln for ln in out_lines[:i_box]
                   if ln and ln != "T" and ln != ui.SECTION_SEPARATOR]
        self.assertEqual(" ".join(wrapped).split(), text.split())
        for ln in wrapped:
            self.assertLessEqual(len(ln), 20)

    def test_flat_info_lines_still_rendered_below_box(self):
        u = FakePlainUI(["1"])
        u.show_menu((), "T", ["Go"], info_lines=["plain info"])
        out = u.output.getvalue()
        self.assertLess(out.index("╚"), out.index("plain info"))

    def test_quit_hint_shown_on_ignored_quit_then_menu_reshown(self):
        u = FakePlainUI(["q", "1"])
        outcome = u.show_menu((), "T", ["One"], quit_hint=ui.QUIT_HINT)
        self.assertEqual(outcome, ui.MenuResult(kind="select", index=0))
        self.assertIn(ui.QUIT_HINT, u.output.getvalue())

    def test_without_hint_q_still_returns_quit(self):
        outcome = FakePlainUI(["q"]).show_menu((), "T", ["One"])
        self.assertEqual(outcome.kind, "quit")


@unittest.skipIf(ui.curses is None, "curses is not available")
class TestCursesSectionsAndBox(unittest.TestCase):
    def _draw(self, rows, cols, **kwargs):
        fake = FakeStdscr(rows, cols)
        obj = object.__new__(ui.CursesUI)  # bypass __init__ (no real terminal)
        obj._stdscr = fake
        obj._draw((), "T", ["One"], 0, [], ui.FOOTER_HINT, (), **kwargs)
        return fake

    def test_menu_box_uses_double_line_characters(self):
        fake = self._draw(24, 40)
        texts = [c[2] for c in fake.calls]
        self.assertTrue(any(t.startswith("╔") and t.endswith("╗")
                            for t in texts))
        self.assertTrue(any(t.startswith("╚") and t.endswith("╝")
                            for t in texts))
        self.assertTrue(any(t.startswith("║") for t in texts))
        # No single-line "=" borders or "|" sides remain.
        self.assertFalse(any(t.startswith("=") for t in texts))
        self.assertFalse(any(t.startswith("|") for t in texts))

    def test_sections_above_box_with_separators_in_order(self):
        fake = self._draw(40, 80,
                          info_sections=[["status line"], ["command line"]])
        pos = {}
        for y, _x, text, _attr in fake.calls:
            if text == "status line":
                pos["status"] = y
            elif text == "command line":
                pos["command"] = y
            elif text == ui.SECTION_SEPARATOR:
                pos.setdefault("seps", []).append(y)
            elif text.startswith("╔"):
                pos["box"] = y
        self.assertEqual(len(pos["seps"]), 2)
        self.assertLess(pos["status"], pos["seps"][0])
        self.assertLess(pos["seps"][0], pos["command"])
        self.assertLess(pos["command"], pos["seps"][1])
        self.assertLess(pos["seps"][1], pos["box"])

    def test_sections_share_one_left_margin(self):
        fake = self._draw(40, 80,
                          info_sections=[["status line"], ["command line"]])
        xs = {x for _y, x, text, _a in fake.calls
              if text in ("status line", "command line",
                          ui.SECTION_SEPARATOR)}
        self.assertEqual(xs, {ui.CONTENT_LEFT_MARGIN})

    def test_long_section_lines_wrap_without_mid_word_breaks(self):
        text = "wrapping keeps whole words intact on every line"
        fake = self._draw(40, 24, info_sections=[[text]])
        # Menu rows are excluded as a whole (task 9 draws the selected
        # item's text as its own addstr call on the item row).
        menu_rows = {y for y, _x, t, _a in fake.calls
                     if t[:1] in ("╔", "║", "╚")}
        wrapped = [t for y, _x, t, _a in fake.calls
                   if y not in menu_rows
                   and t not in ("T", ui.FOOTER_HINT, ui.SECTION_SEPARATOR)]
        self.assertEqual(" ".join(wrapped).split(), text.split())
        for ln in wrapped:
            self.assertLessEqual(len(ln), 24 - ui.CONTENT_LEFT_MARGIN)

    def test_quit_key_shows_hint_and_reshows_menu(self):
        class KeyStdscr(FakeStdscr):
            def __init__(self, keys):
                super().__init__(24, 80)
                self._keys = list(keys)

            def getch(self):
                return self._keys.pop(0)

        fake = KeyStdscr([ord("q"), ord("\n")])
        obj = object.__new__(ui.CursesUI)
        obj._stdscr = fake
        outcome = obj.show_menu((), "T", ["One"], quit_hint=ui.QUIT_HINT)
        self.assertEqual(outcome, ui.MenuResult(kind="select", index=0))
        texts = [c[2] for c in fake.calls]
        # The hint is drawn exactly once -- on the re-shown menu after
        # the ignored q, not on the first draw.
        self.assertEqual(texts.count(ui.QUIT_HINT), 1)
        first_bottom = next(i for i, t in enumerate(texts)
                            if t.startswith("╚"))
        self.assertGreater(texts.index(ui.QUIT_HINT), first_bottom)

    def test_without_hint_q_still_returns_quit(self):
        class KeyStdscr(FakeStdscr):
            def __init__(self, keys):
                super().__init__(24, 80)
                self._keys = list(keys)

            def getch(self):
                return self._keys.pop(0)

        fake = KeyStdscr([ord("q")])
        obj = object.__new__(ui.CursesUI)
        obj._stdscr = fake
        outcome = obj.show_menu((), "T", ["One"])
        self.assertEqual(outcome.kind, "quit")


@unittest.skipIf(ui.curses is None, "curses is not available")
class TestCursesFlatInfoWrapping(unittest.TestCase):
    """Round 4 task 12: flat ``info_lines`` entries wider than the
    terminal are word-safe wrapped and drawn centred below the box instead
    of vanishing through the ``_addstr`` negative-x guard (task 11 live
    check: the subvolume omission notice rendered EMPTY in curses)."""

    def _draw(self, rows, cols, info_lines, items=("Continue", "Back")):
        fake = FakeStdscr(rows, cols)
        obj = object.__new__(ui.CursesUI)  # bypass __init__ (no terminal)
        obj._stdscr = fake
        obj._draw((), "T", list(items), 0, list(info_lines),
                  ui.FOOTER_HINT, ())
        return fake

    @staticmethod
    def _info_draws(fake, items):
        """Drawn texts that are neither box borders, title, footer nor
        menu item text; i.e. exactly the flat info lines as rendered."""
        skip = set(items) | {"T", ui.FOOTER_HINT}
        return [text for _y, _x, text, _a in fake.calls
                if text not in skip and not text[:1] in ("╔", "║", "╚")]

    def test_omission_notice_renders_non_empty_and_wrapped(self):
        # Regression test for the task 11 live-check finding: the real
        # ~350-char SUBVOLUME_OMISSION_NOTICE must be visible in curses.
        from gentoo_install.steps.disks import SUBVOLUME_OMISSION_NOTICE
        cols = 80
        fake = self._draw(60, cols, [SUBVOLUME_OMISSION_NOTICE])
        rendered = self._info_draws(fake, ("Continue", "Back"))
        # Non-empty: every word of the notice survives, in order, and the
        # notice spans multiple wrapped lines (never mid-word).
        self.assertTrue(rendered)
        self.assertGreater(len(rendered), 1)
        self.assertEqual(" ".join(rendered).split(),
                         SUBVOLUME_OMISSION_NOTICE.split())
        # Every wrapped line fits the terminal and is centred.
        for _y, x, text, _a in fake.calls:
            if text in rendered:
                self.assertLessEqual(len(text), cols)
                self.assertEqual(x, (cols - len(text)) // 2)

    def test_over_long_flat_info_line_is_visible_not_dropped(self):
        # A deliberately over-long flat info line (wider than the whole
        # terminal) must render as wrapped lines, not be dropped.
        line = " ".join(f"word{i:03d}" for i in range(60))  # > 40 cols
        cols = 40
        fake = self._draw(60, cols, [line])
        rendered = self._info_draws(fake, ("Continue", "Back"))
        self.assertGreater(len(rendered), 1)
        self.assertEqual(" ".join(rendered).split(), line.split())
        # Nothing dropped at the right edge: no drawn text is truncated.
        for text in rendered:
            self.assertLessEqual(len(text), cols)
        # The raw un-wrapped line is never handed to addstr as a whole.
        self.assertNotIn(line, [t for _y, _x, t, _a in fake.calls])

    def test_footer_sits_below_the_wrapped_info_lines(self):
        # Geometry accounts for the wrapped line count: the footer is
        # drawn one row below the LAST wrapped info line, on screen.
        line = " ".join(f"word{i:03d}" for i in range(60))
        # 80 columns: wide enough that FOOTER_HINT itself is not dropped
        # by the pre-existing negative-x guard (task 12 covers flat info
        # lines only; the footer keeps its old behaviour).
        rows, cols = 60, 80
        fake = self._draw(rows, cols, [line])
        skip = {"Continue", "Back", "T", ui.FOOTER_HINT}
        info_ys = [y for y, _x, text, _a in fake.calls
                   if text not in skip and not text[:1] in ("╔", "║", "╚")]
        footer_ys = [y for y, _x, text, _a in fake.calls
                     if text == ui.FOOTER_HINT]
        self.assertEqual(len(footer_ys), 1)
        # Existing layout: one blank row between the info block and the
        # footer (footer_y = first_info_y + wrapped_count + 1), so the
        # footer tracks the WRAPPED line count -- had the raw one-string
        # count been used, the footer would sit higher than the rendered
        # lines. It must stay on screen.
        self.assertEqual(footer_ys[0], max(info_ys) + 2)
        self.assertLess(footer_ys[0], rows)

    def test_short_info_lines_are_unchanged(self):
        # Wrap is a no-op when the line fits: same number of drawn info
        # texts, identical content, centred exactly as before.
        cols = 80
        lines = ["a short line", "another short one"]
        fake = self._draw(24, cols, lines)
        rendered = self._info_draws(fake, ("Continue", "Back"))
        self.assertEqual(rendered, lines)
        for _y, x, text, _a in fake.calls:
            if text in lines:
                self.assertEqual(x, (cols - len(text)) // 2)


@unittest.skipIf(ui.curses is None, "curses is not available")
class TestCursesMenuHighlightAndPadding(unittest.TestCase):
    """Round 4 task 9: the selected item's reverse highlight covers
    ONLY the item text (box padding stays in the normal attribute), and
    every menu row carries symmetric padding inside the box (items are
    centred within the box width). Round 4 task 10: the row sides
    (padding + ``║`` border characters) of EVERY menu row, blocked
    included, are always in the normal attribute; a locked item is dim
    in its item text only."""

    ITEMS = ["Alpha", "Beta", "Gamma"]

    def _draw(self, rows, cols, items=None, selected=0,
              non_selectable=()):
        fake = FakeStdscr(rows, cols)
        obj = object.__new__(ui.CursesUI)  # bypass __init__ (no terminal)
        obj._stdscr = fake
        obj._draw((), "T", list(items if items is not None else self.ITEMS),
                  selected, [], ui.FOOTER_HINT, non_selectable)
        return fake

    @staticmethod
    def _cells(fake):
        """Render the recorded addstr calls into a (y, x) -> (char, attr)
        grid; later writes win, like a real screen."""
        grid = {}
        for y, x, text, attr in fake.calls:
            for i, ch in enumerate(text):
                grid[(y, x + i)] = (ch, attr)
        return grid

    def _box_top_y(self, fake):
        """y of the menu box's ╔ border (the only one drawn)."""
        ys = [y for y, _x, text, _a in fake.calls
              if text.startswith("╔")]
        self.assertEqual(len(ys), 1)
        return ys[0]

    def test_reverse_highlight_covers_only_the_item_text(self):
        fake = self._draw(24, 60, selected=1)
        cells = self._cells(fake)
        top = self._box_top_y(fake)
        row = top + 1 + 1  # selected item "Beta"
        rev = sorted(x for (y, x), (_ch, a) in cells.items()
                     if y == row and a & ui.curses.A_REVERSE)
        # Exactly the item's own cells are reversed -- the padding and
        # the border cells around them carry the normal attribute.
        self.assertEqual(len(rev), len("Beta"))
        self.assertEqual(rev, list(range(rev[0], rev[0] + len("Beta"))))
        for x in rev:
            self.assertEqual(cells[(row, x)][1],
                             ui.curses.A_REVERSE | ui.curses.A_BOLD)
        # No other row of the menu box is reverse-highlighted.
        for (y, _x), (_ch, a) in cells.items():
            if a & ui.curses.A_REVERSE:
                self.assertEqual(y, row)
        # The cells immediately left and right of the text (the box
        # padding) are in the normal attribute, not reversed.
        self.assertEqual(cells[(row, rev[0] - 1)][1], 0)
        self.assertEqual(cells[(row, rev[-1] + 1)][1], 0)

    def test_highlight_of_first_and_last_item_still_only_text(self):
        for selected in (0, len(self.ITEMS) - 1):
            fake = self._draw(24, 60, selected=selected)
            cells = self._cells(fake)
            top = self._box_top_y(fake)
            row = top + 1 + selected
            rev = [x for (y, x), (_ch, a) in cells.items()
                   if y == row and a & ui.curses.A_REVERSE]
            self.assertEqual(len(rev), len(self.ITEMS[selected]))
            # Padding cells of the same row are NOT reversed.
            space_cells = [x for (y, x), (ch, _a) in cells.items()
                           if y == row and ch == " "]
            for x in space_cells:
                self.assertEqual(cells[(row, x)][1], 0)

    def test_padding_symmetric_on_every_menu_row(self):
        fake = self._draw(24, 60)
        cells = self._cells(fake)
        top = self._box_top_y(fake)
        for offset, item in enumerate(self.ITEMS):
            row = top + 1 + offset
            xs = [x for (y, x), (ch, _a) in cells.items() if y == row]
            x_left, x_right = min(xs), max(xs)
            self.assertEqual(cells[(row, x_left)][0], "║")
            self.assertEqual(cells[(row, x_right)][0], "║")
            interior = [x for x in range(x_left + 1, x_right)]
            text_xs = [x for x in interior if cells[(row, x)][0] != " "]
            left_pad = min(text_xs) - (x_left + 1)
            right_pad = (x_right - 1) - max(text_xs)
            # Equal space on both sides: with an odd remainder the right
            # side carries one extra column (floor/ceil centring).
            self.assertLessEqual(abs(left_pad - right_pad), 1)
            self.assertGreaterEqual(left_pad + len(item) + right_pad,
                                   len(item))

    def test_odd_padding_has_one_extra_column_on_the_right(self):
        # Items of different lengths inside the same box: the free
        # space per row is even for the long item and odd for the
        # short one -- check the floor-left/ceil-right rule directly.
        items = ["A", "BB", "CCCC"]
        fake = self._draw(24, 60, items=items)
        cells = self._cells(fake)
        top = self._box_top_y(fake)
        gaps = []
        for offset in range(len(items)):
            row = top + 1 + offset
            xs = [x for (y, x), (ch, _a) in cells.items() if y == row]
            x_left, x_right = min(xs), max(xs)
            text_xs = [x for x in range(x_left + 1, x_right)
                      if cells[(row, x)][0] != " "]
            gaps.append((min(text_xs) - x_left - 1,
                        (x_right - 1) - max(text_xs)))
        for left, right in gaps:
            # Left padding is the floor, the right the ceil: the right
            # side may carry at most one extra column.
            self.assertLessEqual(right - left, 1)
            self.assertGreaterEqual(left, 0)

    def test_center_in_width_helper(self):
        self.assertEqual(ui.center_in_width("ab", 6), "  ab  ")
        self.assertEqual(ui.center_in_width("abc", 6), " abc  ")
        self.assertEqual(ui.center_in_width("abcd", 6), " abcd ")
        self.assertEqual(ui.center_in_width("abcdef", 3), "abc")
        self.assertEqual(ui.center_in_width("ab", 0), "")
        self.assertEqual(ui.center_in_width("ab", -1), "")

    def test_blocked_row_dims_item_text_only(self):
        # Task 10: on a locked row the DIM covers only the item text --
        # the border and padding cells of the same row are in the normal
        # attribute (task 9 had dimmed the whole row). The selected
        # entry here is blocked-free, so the screen carries exactly one
        # reverse-highlighted row -- the blocked one carries dim text,
        # not reverse.
        fake = self._draw(24, 60, non_selectable=(1,), selected=0)
        cells = self._cells(fake)
        top = self._box_top_y(fake)
        row = top + 1 + 1  # blocked item "Beta"
        dimmed = sorted(x for (y, x), (_ch, a) in cells.items()
                        if y == row and a == ui.curses.A_DIM)
        # Exactly the item's own cells are dimmed, contiguous, and the
        # cells left/right of them (the padding) carry attr 0.
        self.assertEqual(len(dimmed), len("Beta"))
        self.assertEqual(dimmed, list(range(dimmed[0], dimmed[0] + len("Beta"))))
        self.assertEqual(cells[(row, dimmed[0] - 1)][1], 0)
        self.assertEqual(cells[(row, dimmed[-1] + 1)][1], 0)
        # Reverse appears only on the selected row (top + 1 + 0), never
        # on the blocked row.
        for (y, _x), (_ch, a) in cells.items():
            if a & ui.curses.A_REVERSE:
                self.assertEqual(y, top + 1)

    def test_side_border_cells_of_every_menu_row_are_normal(self):
        # Task 10: the `║` side-border cells of every menu row --
        # blocked, selected and plain alike -- carry the normal
        # attribute (previously the blocked row dimmed them too).
        fake = self._draw(24, 60, non_selectable=(1,), selected=2)
        cells = self._cells(fake)
        top = self._box_top_y(fake)
        for offset in range(len(self.ITEMS)):
            row = top + 1 + offset
            sides = [(y, x) for (y, x), (ch, _a) in cells.items()
                     if y == row and ch == "║"]
            self.assertEqual(len(sides), 2)
            for y, x in sides:
                self.assertEqual(cells[(y, x)][1], 0)

    def test_blocked_row_is_not_selectable(self):
        # Task 10 keeps locked rows non-selectable: navigating down from
        # the first item skips the blocked one, and enter on it can never
        # be returned.
        class KeyStdscr(FakeStdscr):
            def __init__(self, keys):
                super().__init__(24, 60)
                self._keys = list(keys)

            def getch(self):
                return self._keys.pop(0)

        fake = KeyStdscr([ui.curses.KEY_DOWN, ord("\n")])
        obj = object.__new__(ui.CursesUI)
        obj._stdscr = fake
        outcome = obj.show_menu((), "T", list(self.ITEMS),
                                non_selectable=(1,))
        self.assertEqual(outcome, ui.MenuResult(kind="select", index=2))


class RecordingUI(ui.BaseUI):
    """Records show_menu kwargs; always returns 'back'."""

    def __init__(self):
        self.calls = []

    def show_menu(self, art_lines, plain_title, items, **kwargs):
        self.calls.append(kwargs)
        return ui.MenuResult(kind="back")

    @contextlib.contextmanager
    def suspended(self):
        yield


class TestResultScreenQuitHint(unittest.TestCase):
    def test_finish_screen_passes_quit_hint(self):
        # Round 4 task 7: the finish (result) screen has no exit path;
        # the ignored quit key gets the exit-availability hint.
        u = RecordingUI()
        result = RunResult(command=["x"], returncode=0, log_path=None)
        self.assertEqual(u.show_result(result), "back")
        self.assertEqual(len(u.calls), 1)
        self.assertEqual(u.calls[0].get("quit_hint"), ui.QUIT_HINT)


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

    def test_back_label_renames_the_finish_screen_back_item(self):
        # Round 5 task 17: a step may RENAME its finish-screen Back item
        # via the result's ``back_label`` attribute (the stage step:
        # "re-run: The stage file"); the action mapping is unchanged.
        # Results WITHOUT the attribute -- every other step -- keep
        # showing "Back" (test_items_map above).
        probe = SimpleNamespace(command=["x"], returncode=0, log_path=None,
                                dry_run=False, summary=None,
                                back_label="re-run: The stage file")
        items, actions = ui.result_items(probe)
        self.assertEqual(items, ["Continue", "re-run: The stage file",
                                 "Shell escape"])
        self.assertEqual(actions, {0: "continue", 1: "back", 2: "shell"})
        # The rename rides on the attribute only: the same result shape
        # without it keeps the default label.
        items, _actions = ui.result_items(
            RunResult(["x"], 0, None))
        self.assertIn("Back", items)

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
