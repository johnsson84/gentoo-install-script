"""Terminal UI: curses menu screens with a plain-text fallback.

Appearance (Round 4 task 7 visual pass): title centered at the top, the
menu in a double-line bordered box (:func:`menu_box_top`/:func:`menu_box_bottom`,
``╔═╗``/``╚═╝``/``║`` style) -- the menu is the only box -- with the
selected entry reverse-highlighted. Info/plan/command text is NOT boxed:
:attr:`info_sections` renders unboxed sections above the menu box,
left-aligned to a common left margin (:data:`CONTENT_LEFT_MARGIN`),
separated by ``--------`` separator lines
(:data:`SECTION_SEPARATOR`), and wrapped at the available width without
ever breaking mid-word (:func:`wrap_word_safe`).

The ASCII-art title is used only when it fits the terminal width; the
required width is derived from the art itself (its longest line), never a
magic number. Otherwise a plain bold text line is shown. If ``curses`` is
unavailable, a ``read``-based plain-text UI with the same menu semantics
is used instead.

Menu semantics (both backends): arrow keys / ``j``/``k`` move, Enter
selects, ``s`` drops to a shell, ``q`` quits, ``b``/Esc goes back. The
plain-text backend uses numbers plus the same ``s``/``q``/``b`` keys.
"""

from __future__ import annotations

import contextlib
import shutil
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass

from . import runner

try:
    import curses
except ImportError:  # pragma: no cover - exercised via --plain / tests
    curses = None  # type: ignore[assignment]

TITLE_ART: tuple[str, ...] = (
    r"   ______           __                 ____           __        ____   _____           _       __",
    r"  / ____/__  ____  / /_____  ____     /  _/___  _____/ /_____ _/ / /  / ___/__________(_)___  / /_",
    r" / / __/ _ \/ __ \/ __/ __ \/ __ \    / // __ \/ ___/ __/ __ `/ / /   \__ \/ ___/ ___/ / __ \/ __/",
    r"/ /_/ /  __/ / / / /_/ /_/ / /_/ /  _/ // / / (__  ) /_/ /_/ / / /   ___/ / /__/ /  / / /_/ / /_",
    r"\____/\___/_/ /_/\__/\____/\____/  /___/_/ /_/____/\__/\__,_/_/_/   /____/\___/_/  /_/ .___/\__/",
    r"                                                                                     /_/",
)
PLAIN_TITLE = "Gentoo Installer"
FOOTER_HINT = "↑/↓ or j/k: select  •  Enter: confirm  •  s: shell  •  q: quit  •  b: back"
PLAIN_FOOTER_HINT = "Enter a number, or s (shell), q (quit), b (back)"

# Round 4 task 7 (visual pass): unboxed info sections. Sections are
# separated by ``--------`` lines and left-aligned to a common margin;
# text wraps at the available width but never mid-word.
SECTION_SEPARATOR = "--------"
CONTENT_LEFT_MARGIN = 0
# Shown when the quit key is pressed on a setup/finish screen, where
# quit is ignored and the menu is re-shown (Round 4 task 6 model).
QUIT_HINT = ("Exit installer is only available from the main menu and "
             "the step start screens.")


@dataclass(frozen=True)
class MenuResult:
    """Outcome of a menu interaction."""

    kind: str  # "select" | "shell" | "quit" | "back"
    index: int | None = None  # set when kind == "select"


class UIAborted(Exception):
    """Input ended unexpectedly (EOF) in a UI backend (Round 4 task 13).

    The plain backend's menus re-show themselves on screens where quit
    is ignored (``quit_hint`` set); a returned ``quit`` result there
    would make exhausted stdin spin forever. Raising instead turns EOF
    into a distinct, unignorable abort: :meth:`Wizard.run` catches it at
    the top level, saves progress, prints a clear message and exits
    non-zero. The curses backend never raises this -- its behaviour is
    unchanged.
    """


def art_width(art_lines: tuple[str, ...] | list[str]) -> int:
    """Width the ASCII art needs: length of its longest line."""
    return max((len(line) for line in art_lines), default=0)


def selectable_indices(count: int, non_selectable: tuple[int, ...] | list[int] = ()) -> list[int]:
    """Indices in ``range(count)`` that may be selected (all but ``non_selectable``)."""
    blocked = set(non_selectable)
    return [i for i in range(max(0, count)) if i not in blocked]


def snap_selection(selected: int, count: int, non_selectable: tuple[int, ...] | list[int] = ()) -> int:
    """Clamp ``selected`` into range and snap it to a selectable index (wrapping)."""
    if count <= 0:
        return 0
    selectable = selectable_indices(count, non_selectable)
    if not selectable:
        return max(0, min(selected, count - 1))
    clamped = max(0, min(selected, count - 1))
    if clamped in selectable:
        return clamped
    for candidate in selectable:
        if candidate > clamped:
            return candidate
    return selectable[0]


def move_selection(current: int, delta: int, count: int, non_selectable: tuple[int, ...] | list[int] = ()) -> int:
    """Move one selectable step from ``current`` (wrapping), skipping non-selectable entries."""
    selectable = selectable_indices(count, non_selectable)
    if not selectable:
        return snap_selection(current, count, non_selectable)
    if current not in selectable:
        return snap_selection(current, count, non_selectable)
    return selectable[(selectable.index(current) + delta) % len(selectable)]


def title_lines_for_width(
    art_lines: tuple[str, ...] | list[str],
    plain_title: str,
    cols: int,
) -> list[str]:
    """Return art lines if they fit in ``cols`` columns, else the plain title.

    The art needs its own width plus one column of breathing room on each
    side. An empty ``art_lines`` always yields the plain title.
    """
    if art_lines and cols >= art_width(art_lines) + 2:
        return list(art_lines)
    return [plain_title]


def wrap_word_safe(text: str, width: int) -> list[str]:
    """Wrap ``text`` at word boundaries; never break mid-word.

    Greedy wrapping: words are placed on a line while they fit within
    ``width`` columns. A single word longer than ``width`` gets its own
    line and is never split, so such a line may exceed ``width`` --
    that is the intended trade-off (no mid-word breaks, ever).
    """
    if width < 1:
        width = 1
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        if len(current) + 1 + len(word) <= width:
            current = f"{current} {word}"
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def section_lines(
    sections,
    width: int,
    *,
    separator: str = SECTION_SEPARATOR,
) -> list[str]:
    """Expand unboxed info ``sections`` into display lines.

    Each section contributes its lines (word-wrapped to ``width``),
    followed by a ``separator`` line -- including after the last
    section, so the block is also visually separated from whatever
    follows it (the menu box). All lines share one left edge; the
    drawing backends place them at :data:`CONTENT_LEFT_MARGIN`.
    """
    lines: list[str] = []
    for section in sections:
        for text in section:
            lines.extend(wrap_word_safe(text, width))
        lines.append(separator)
    return lines


def center_in_width(text: str, width: int) -> str:
    """Centre ``text`` within ``width`` columns: equal space on both sides.

    Round 4 task 9: every menu item gets symmetric padding inside the
    box -- the left padding is the floor and the right padding the
    ceil of half the free space, so an odd remainder gives one extra
    column on the right. Text longer than ``width`` is truncated to it
    (never split across the border).
    """
    if width <= 0:
        return ""
    shown = text[:width]
    pad = width - len(shown)
    return " " * (pad // 2) + shown + " " * (pad - pad // 2)


def menu_box_top(width: int) -> str:
    """Double-line top border ``╔═...═╗`` of ``width`` columns."""
    if width <= 0:
        return ""
    if width == 1:
        return "╔"
    return "╔" + "═" * (width - 2) + "╗"


def menu_box_bottom(width: int) -> str:
    """Double-line bottom border ``╚═...═╝`` of ``width`` columns."""
    if width <= 0:
        return ""
    if width == 1:
        return "╚"
    return "╚" + "═" * (width - 2) + "╝"


def compute_box_geometry(
    cols: int,
    rows: int,
    item_count: int,
    title_height: int,
    info_height: int,
    content_width: int,
) -> tuple[int, int, int, int]:
    """Centered box geometry ``(x, y, width, height)`` for a menu box.

    The box never exceeds the terminal width: on narrow terminals it
    shrinks instead of forcing a minimum width that would overflow, and
    very small widths (even 0/1 columns) yield a sane, crash-free tuple.
    """
    # Cap at cols (never wider than the terminal), leave a column of
    # breathing room where there is room for it, but never go below 1.
    width = max(1, min(max(cols, 1), max(cols - 2, 1), content_width + 4)) if cols > 0 else 1
    height = item_count + 2  # top and bottom double-line borders
    total = title_height + 1 + height + 1 + info_height
    y = max(1, (rows - total) // 2) if rows > total else 1
    # x=0 only when the box fills (nearly) the whole width; otherwise
    # centre it, keeping x + width <= cols.
    x = max(0, (cols - width) // 2) if cols > width else 0
    return x, y, width, height


# ---------------------------------------------------------------------------
# Shared result-screen logic (backend independent)
# ---------------------------------------------------------------------------

def result_items(result) -> tuple[list[str], dict[str, int]]:
    """Menu items for a run result (finish screen) and their actions.

    Round 4 task 6 navigation model: the result screen is a step's
    FINISH screen -- Back returns to this step's start screen,
    Continue/Retry advance within the step, and there is NO
    exit-installer option (Exit lives on the overview and the step
    start screens only).

    A ``View log`` item (right after the primary Continue/Retry
    action) is included only when ``result.log_path`` is set, for
    both success and failure; without a log path the remaining items
    keep their original indices.
    """
    if result.returncode == 0:
        items = ["Continue"]
        actions = {0: "continue"}
    else:
        items = ["Retry"]
        actions = {0: "retry"}
    if getattr(result, "log_path", None) is not None:
        items.append("View log")
        actions[len(items) - 1] = "view_log"
    # Task 17 (Round 5): a step may RENAME its finish-screen Back item
    # by carrying a ``back_label`` attribute on its result (e.g. the
    # stage step's "re-run: The stage file"); the action stays "back"
    # (-> this step's start screen). Results without the attribute --
    # every other step -- keep showing "Back".
    back_label = getattr(result, "back_label", None) or "Back"
    items.extend([back_label, "Shell escape"])
    for offset, action in enumerate(("back", "shell")):
        actions[len(items) - 2 + offset] = action
    return items, actions


def result_info_lines(result) -> list[str]:
    lines = []
    if result.dry_run:
        lines.append("(dry-run: no command was executed)")
    # Optional step diagnostic/summary (RunResult.summary); steps that
    # do not set it leave the result screen unchanged. getattr keeps
    # duck-typed results without the field working as before.
    summary = getattr(result, "summary", None)
    if summary:
        lines.extend(summary.splitlines())
    lines.append(f"Exit code: {result.returncode}")
    lines.append(f"Command: {' '.join(result.command)}")
    if result.log_path is not None:
        lines.append(f"Log: {result.log_path}")
    return lines


class BaseUI:
    """Common interface every UI backend implements."""

    def show_menu(
        self,
        art_lines: tuple[str, ...] | list[str],
        plain_title: str,
        items: list[str],
        *,
        info_lines: tuple[str, ...] | list[str] = (),
        info_sections: tuple | list | None = None,
        selected: int = 0,
        footer: str = FOOTER_HINT,
        non_selectable: tuple[int, ...] | list[int] = (),
        quit_hint: str | None = None,
    ) -> MenuResult:
        """Show a menu; return the user's :class:`MenuResult`.

        Round 4 task 7 (visual pass): the menu is drawn in a double-line
        box -- the only box on screen. ``info_sections`` (a sequence of
        sections, each a sequence of text lines) renders the unboxed
        info ABOVE the menu box: sections left-aligned to a common left
        margin, separated by ``--------`` lines (also between the last
        section and the box), word-wrapped at the available width and
        never broken mid-word. When ``info_sections`` is given,
        ``info_lines`` is ignored. ``quit_hint``, when set, is shown and
        the menu re-shown instead of returning a ``quit`` result (setup/
        finish screens have no exit path); without it, ``q`` quits as
        before.
        """
        raise NotImplementedError

    def prompt(self, text: str, *, default: str | None = None) -> str | None:
        """Ask the user to type a value; return it stripped, or None to cancel.

        ``default`` is shown as a hint; an empty answer returns the default
        when one is given, else ``""``. ``None`` means the input was
        aborted (EOF / Ctrl-C) and the caller should leave the value alone.
        """
        raise NotImplementedError

    def show_result(self, result) -> str:
        """Show the post-run finish screen; return an action string.

        Selecting ``View log`` (present only when ``result.log_path``
        is set) suspends the TUI and pages the log via
        :func:`runner.view_log`, then re-shows the result menu -- it
        does not return to the wizard. The ``quit`` key has no exit
        path on finish screens (Round 4 task 6); the returned
        ``"quit"`` is ignored by the wizard, which re-shows the
        screen. All other actions behave as before.
        """
        items, actions = result_items(result)
        while True:
            outcome = self.show_menu(
                (),
                "Result",
                items,
                info_lines=result_info_lines(result),
                selected=0,
                footer=PLAIN_FOOTER_HINT if isinstance(self, PlainTextUI) else FOOTER_HINT,
                # Finish screen: no exit path -- the quit key shows the
                # hint and re-shows the screen (Round 4 task 7).
                quit_hint=QUIT_HINT,
            )
            if outcome.kind == "select" and outcome.index in actions:
                action = actions[outcome.index]
                if action == "view_log":
                    runner.view_log(
                        result.log_path, suspend=self.suspended,
                        dry_run=getattr(result, "dry_run", False))
                    continue
                return action
            if outcome.kind == "shell":
                return "shell"
            return "back" if outcome.kind == "back" else "quit"

    def suspended(self) -> AbstractContextManager[None]:
        raise NotImplementedError

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Curses backend
# ---------------------------------------------------------------------------

class CursesUI(BaseUI):
    def __init__(self) -> None:
        if curses is None:
            raise RuntimeError("curses is not available")
        self._stdscr = curses.initscr()
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self._stdscr.keypad(True)
        curses.noecho()
        curses.cbreak()

    def close(self) -> None:
        try:
            curses.endwin()
        except Exception:
            pass

    @contextlib.contextmanager
    def suspended(self) -> AbstractContextManager[None]:
        """Suspend the TUI (restore the real terminal) for the block, then resume."""
        curses.endwin()
        try:
            yield
        finally:
            try:
                self._stdscr.refresh()
            except curses.error:
                pass

    def prompt(self, text: str, *, default: str | None = None) -> str | None:
        prompt_text = f"{text} " + (f"[{default}] " if default is not None else "")
        try:
            self._stdscr.erase()
            self._addstr(1, 2, prompt_text)
            self._stdscr.refresh()
            curses.echo()
            try:
                curses.curs_set(1)
            except curses.error:
                pass
            try:
                raw = self._stdscr.getstr(1, 2 + len(prompt_text), 64)
            finally:
                curses.noecho()
                try:
                    curses.curs_set(0)
                except curses.error:
                    pass
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", errors="replace")
            answer = raw.strip()
            return default if answer == "" and default is not None else answer
        except KeyboardInterrupt:
            return None
        except curses.error:
            return None

    # -- drawing -----------------------------------------------------------

    def _addstr(self, y: int, x: int, text: str, attr: int = 0) -> None:
        try:
            max_y, max_x = self._stdscr.getmaxyx()
            if 0 <= y < max_y and 0 <= x < max_x:
                self._stdscr.addstr(y, x, text[: max(0, max_x - x)], attr)
        except curses.error:
            pass

    def _draw(
        self,
        art_lines,
        plain_title,
        items,
        selected,
        info_lines,
        footer,
        non_selectable=(),
        info_sections=None,
        hint=None,
    ) -> None:
        stdscr = self._stdscr
        rows, cols = stdscr.getmaxyx()
        title = title_lines_for_width(art_lines, plain_title, cols)
        use_art = bool(art_lines) and len(title) > 1
        # Unboxed info sections (Round 4 task 7): rendered ABOVE the menu
        # box, left-aligned to the common left margin, separated by
        # ``--------`` lines (including between the last section and the
        # box), word-wrapped at the available width.
        sections = [list(section) for section in (info_sections or ()) if section]
        block = (section_lines(sections, max(1, cols - CONTENT_LEFT_MARGIN))
                 if sections else [])
        # Flat info lines are word-safe wrapped (Round 4 task 12): a line
        # wider than the terminal used to get a negative centring x and be
        # silently skipped by the ``_addstr`` guard (task 11 live check:
        # the subvolume omission notice rendered EMPTY). Wrapping at the
        # terminal width fixes that; lines that already fit pass through
        # unchanged, so short-line screens are visually untouched.
        flat_info: list[str] = []
        for line in info_lines:
            if len(line) <= cols:
                flat_info.append(line)
            else:
                flat_info.extend(wrap_word_safe(line, max(1, cols)))
        x, y, width, height = compute_box_geometry(
            cols, rows, len(items), len(title),
            0 if block else len(flat_info) + 1,
            max((len(i) for i in items), default=0),
        )
        if block:
            # Centre the whole stack: title, blank line, sections, box,
            # blank line, footer.
            total = len(title) + 1 + len(block) + height + 2
            title_top = max(0, (rows - total) // 2)
            y = title_top + len(title) + 1 + len(block)
        stdscr.erase()
        if not block:
            title_top = max(0, y - len(title) - 1)
        if use_art:
            # Draw the art as one block with a single left edge so the
            # slanted shape (and each line's own leading spaces) is
            # preserved; centering each line individually would distort it.
            left = (cols - art_width(title)) // 2
            for i, line in enumerate(title):
                self._addstr(title_top + i, left, line)
        else:
            for i, line in enumerate(title):
                self._addstr(title_top + i, (cols - len(line)) // 2, line,
                             curses.A_BOLD)
        if block:
            block_top = title_top + len(title) + 1
            for i, line in enumerate(block):
                self._addstr(block_top + i, CONTENT_LEFT_MARGIN, line)
        box_top = y
        self._addstr(box_top, x, menu_box_top(width))
        blocked = set(non_selectable)
        inner_width = max(0, width - 2)
        for i, item in enumerate(items):
            row_y = box_top + 1 + i
            # Every item is centred in the box: symmetric padding on
            # both sides of every row (Round 4 task 9).
            inner = center_in_width(item, inner_width)
            if i in blocked:
                # The row sides are ALWAYS in the normal attribute
                # (Round 4 task 10): draw the row structure (borders +
                # padding) plain first, then overlay only the item text
                # cells with A_DIM -- same technique as the selected
                # row's reverse highlight below.
                self._addstr(row_y, x, f"║{' ' * inner_width}║")
                shown = item[:inner_width]
                if shown:
                    pad = inner_width - len(shown)
                    self._addstr(row_y, x + 1 + pad // 2, shown,
                                 curses.A_DIM)
            elif i == selected:
                # The highlight covers ONLY the item text: the border
                # and the padding around it stay in the normal
                # attribute (Round 4 task 9). Draw the plain row
                # first, then overlay the text with the reverse attr.
                self._addstr(row_y, x, f"║{' ' * inner_width}║")
                shown = item[:inner_width]
                if shown:
                    pad = inner_width - len(shown)
                    self._addstr(row_y, x + 1 + pad // 2, shown,
                                 curses.A_REVERSE | curses.A_BOLD)
            else:
                self._addstr(row_y, x, f"║{inner}║")
        self._addstr(box_top + 1 + len(items), x, menu_box_bottom(width))
        if block:
            footer_y = box_top + height + 1
        else:
            info_top = box_top + 1 + len(items) + 2
            for i, line in enumerate(flat_info):
                self._addstr(info_top + i, (cols - len(line)) // 2, line)
            footer_y = info_top + len(flat_info) + 1
        if footer:
            self._addstr(footer_y, (cols - len(footer)) // 2, footer)
        if hint:
            self._addstr(footer_y + (1 if footer else 0),
                         (cols - len(hint)) // 2, hint)
        stdscr.refresh()

    def show_menu(self, art_lines, plain_title, items, *, info_lines=(),
                  info_sections=None, selected=0, footer=FOOTER_HINT,
                  non_selectable=(), quit_hint=None) -> MenuResult:
        if not items:
            return MenuResult(kind="back")
        blocked = set(non_selectable)
        selected = snap_selection(selected, len(items), blocked)
        hint = None
        while True:
            try:
                self._draw(art_lines, plain_title, items, selected,
                           list(info_lines), footer, blocked,
                           info_sections=info_sections, hint=hint)
            except curses.error:
                self._stdscr.erase()
                self._addstr(0, 0, "Terminal too small.")
                self._stdscr.refresh()
                self._stdscr.getch()
                continue
            try:
                key = self._stdscr.getch()
            except KeyboardInterrupt:
                return MenuResult(kind="quit")
            hint = None  # any key clears a previously shown quit hint
            if key in (curses.KEY_UP, ord("k")):
                selected = move_selection(selected, -1, len(items), blocked)
            elif key in (curses.KEY_DOWN, ord("j")):
                selected = move_selection(selected, 1, len(items), blocked)
            elif key in (curses.KEY_ENTER, ord("\n"), ord("\r")):
                if selected in blocked:
                    continue
                return MenuResult(kind="select", index=selected)
            elif key in (ord("q"), ord("Q")):
                if quit_hint is not None:
                    # No exit path on this screen: show the hint and
                    # re-show the menu (Round 4 task 7).
                    hint = quit_hint
                else:
                    return MenuResult(kind="quit")
            elif key in (ord("s"), ord("S")):
                return MenuResult(kind="shell")
            elif key in (ord("b"), ord("B"), 27):
                return MenuResult(kind="back")
            elif key == curses.KEY_RESIZE:
                self._stdscr.erase()
            # Other keys are ignored.


# ---------------------------------------------------------------------------
# Plain-text fallback backend
# ---------------------------------------------------------------------------

class PlainTextUI(BaseUI):
    """Numbered menus read via ``input()``; used when curses is unavailable."""

    def __init__(
        self,
        input_func: Callable[[str], str] | None = None,
        print_func: Callable[..., None] | None = None,
        size_func: Callable[[], tuple[int, int]] | None = None,
    ) -> None:
        # Resolve defaults at construction time (not as default arguments,
        # which would bind the original builtins at import time).
        self._input = input_func if input_func is not None else input
        self._print = print_func if print_func is not None else print
        self._size_func = size_func if size_func is not None else shutil.get_terminal_size

    def prompt(self, text: str, *, default: str | None = None) -> str | None:
        prompt_text = f"{text} " + (f"[{default}] " if default is not None else "")
        try:
            raw = self._input(prompt_text).strip()
        except EOFError:
            return None
        except KeyboardInterrupt:
            return None
        if raw == "" and default is not None:
            return default
        return raw

    @contextlib.contextmanager
    def suspended(self) -> AbstractContextManager[None]:
        # Already on the real terminal; nothing to suspend.
        yield

    def show_menu(self, art_lines, plain_title, items, *, info_lines=(),
                  info_sections=None, selected=0, footer=PLAIN_FOOTER_HINT,
                  non_selectable=(), quit_hint=None) -> MenuResult:
        if not items:
            return MenuResult(kind="back")
        blocked = set(non_selectable)
        selected = snap_selection(selected, len(items), blocked)
        _, cols = self._size_func()
        title = title_lines_for_width(art_lines, plain_title, cols)
        # Unboxed info sections (Round 4 task 7): above the box, left
        # aligned, ``--------``-separated, word-wrapped, never mid-word.
        sections = [list(section) for section in (info_sections or ()) if section]
        block = (section_lines(sections, max(1, cols - CONTENT_LEFT_MARGIN))
                 if sections else [])
        # Box width fits the longest rendered entry line
        # ("  n. item  "): item + " n." + six padding columns + border.
        width = max(
            (len(item) + 6 + len(f"{number}.")
             for number, item in enumerate(items, start=1)),
            default=8,
        ) + 2
        inner_width = max(0, width - 2)
        while True:
            for line in title:
                self._print(line)
            self._print()
            for line in block:
                self._print(line)
            self._print(menu_box_top(width))
            for i, item in enumerate(items):
                if i in blocked:
                    # Display-only / locked: no number, so it cannot be picked.
                    inner = item.center(inner_width)[:inner_width]
                else:
                    marker = ">" if i == selected else " "
                    inner = (f" {marker} {i + 1}. {item} "
                             f"{'<' if i == selected else ' '}")
                    inner = inner[:inner_width].ljust(inner_width)
                self._print(f"║{inner}║")
            self._print(menu_box_bottom(width))
            if not block:
                for line in info_lines:
                    self._print(line)
            if footer:
                self._print(footer)
            try:
                raw = self._input(f"Select [1-{len(items)}] (s=shell, q=quit, b=back): ").strip().lower()
            except EOFError:
                # Round 4 task 13: EOF must not become a "quit" that the
                # quit-ignored screens (quit_hint set) re-show forever;
                # it is a clean, unignorable abort instead.
                raise UIAborted from None
            if raw in ("s", "shell"):
                return MenuResult(kind="shell")
            if raw in ("q", "quit"):
                if quit_hint is not None:
                    # No exit path on this screen: show the hint, then
                    # re-show the menu (Round 4 task 7).
                    self._print(quit_hint)
                    continue
                return MenuResult(kind="quit")
            if raw in ("b", "back", ""):
                # Empty input re-selects the highlighted entry.
                if raw == "":
                    return MenuResult(kind="select", index=selected)
                return MenuResult(kind="back")
            try:
                number = int(raw)
            except ValueError:
                self._print("Please enter a number, s, q, or b.")
                continue
            if 1 <= number <= len(items):
                if number - 1 in blocked:
                    self._print("That entry is not selectable.")
                    continue
                return MenuResult(kind="select", index=number - 1)
            self._print(f"Out of range: choose 1-{len(items)}.")


def build_ui(*, force_plain: bool = False) -> BaseUI:
    """Create the best available UI, falling back to plain text on any failure."""
    if not force_plain and curses is not None:
        try:
            return CursesUI()
        except Exception:
            pass
    return PlainTextUI()


__all__ = [
    "CONTENT_LEFT_MARGIN",
    "BaseUI",
    "CursesUI",
    "FOOTER_HINT",
    "MenuResult",
    "PLAIN_FOOTER_HINT",
    "PLAIN_TITLE",
    "PlainTextUI",
    "QUIT_HINT",
    "SECTION_SEPARATOR",
    "TITLE_ART",
    "UIAborted",
    "art_width",
    "build_ui",
    "compute_box_geometry",
    "menu_box_bottom",
    "menu_box_top",
    "result_info_lines",
    "move_selection",
    "result_items",
    "section_lines",
    "selectable_indices",
    "snap_selection",
    "title_lines_for_width",
    "wrap_word_safe",
]
