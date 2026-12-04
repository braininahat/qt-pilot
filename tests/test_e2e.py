"""End-to-end tests: the CLI driving tests/test_app.qml through the probe.

Each test starts from ``resetState()`` in the QML app. Assertions on what the
CLI reports come before assertions on app state, so that a run against an
older probe fails on the behaviour under test.
"""

from __future__ import annotations

import json
import re
import socket
import subprocess
import sys
import time

import pytest

from conftest import App, _env, raw_rpc

REF_LINE = re.compile(r'(@e\d+) \[([\w.]+)\] "([^"]*)"(.*)$')


@pytest.fixture(autouse=True)
def reset(app: App) -> None:
    app.eval("resetState()")


def snapshot(app: App, *flags: str) -> str:
    proc = app.cli("snapshot", *flags)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def ref_for(tree: str, label: str, cls: str | None = None) -> str:
    """The single ref whose line shows exactly ``label`` (and ``cls``)."""
    found = []
    for line in tree.splitlines():
        m = REF_LINE.search(line)
        if m and m.group(3) == label and (cls is None or m.group(2) == cls):
            found.append(m.group(1))
    assert len(found) == 1, f"expected one ref for {label!r}, got {found}:\n{tree}"
    return found[0]


def line_for(tree: str, ref: str) -> str:
    for line in tree.splitlines():
        if line.strip().startswith(ref + " "):
            return line
    raise AssertionError(f"{ref} not in snapshot:\n{tree}")


def click_point(stdout: str) -> tuple[int, int]:
    m = re.search(r"at \((-?\d+),(-?\d+)\)", stdout)
    assert m, stdout
    return int(m.group(1)), int(m.group(2))


# ---------------------------------------------------------------------------
# 1. Off-window / clipped targets: scroll into view, or refuse
# ---------------------------------------------------------------------------

class TestEnsureVisible:
    def test_ref_below_the_fold_is_scrolled_into_view_then_clicked(self, app: App):
        tree = snapshot(app, "-i")
        skip = ref_for(tree, "Skip")
        proc = app.cli("click", skip)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.startswith(f'clicked {skip} [Button] "Skip" at ('), proc.stdout
        assert 'after scrolling ScrollView "formScroll" y 0->' in proc.stdout
        x, y = click_point(proc.stdout)
        assert 0 <= x < 800 and 0 <= y < 700
        assert app.eval("skipClicks") == 1
        assert app.eval("formScrollY()") > 0
        assert "occurs outside target window" not in app.log()

    def test_off_window_item_without_a_scroller_errors(self, app: App):
        beyond = ref_for(snapshot(app, "-i"), "Beyond Window")
        proc = app.cli("click", beyond)
        assert proc.returncode == 1, proc.stdout
        assert f'cannot make {beyond} [Button] "Beyond Window" visible' in proc.stderr
        assert "outside the window" in proc.stderr
        assert "Nothing was clicked" in proc.stderr
        assert app.eval("beyondClicks") == 0

    def test_item_clipped_by_non_scrollable_parent_errors_and_hits_nothing(self, app: App):
        # Its centre lies over the "Load Later" button: a blind click there
        # would press the wrong control.
        clipped = ref_for(snapshot(app, "-i"), "Clipped Away")
        proc = app.cli("click", clipped)
        assert proc.returncode == 1, proc.stdout
        assert "clipped away by [Item]" in proc.stderr
        assert app.eval("clippedClicks") == 0
        assert app.eval("loadLaterClicks") == 0

    def test_list_delegate_below_the_fold_is_scrolled_into_view(self, app: App):
        # Without scrolling, this row's centre sits over the clipped area
        # and the buttons below the list.
        tree = snapshot(app, "-i")
        frances = ref_for(tree, "Frances Allen", cls="MouseArea")
        assert "[offscreen]" in line_for(tree, frances)
        proc = app.cli("click", frances)
        assert proc.returncode == 0, proc.stderr
        assert 'after scrolling ListView "patientList" y 0->' in proc.stdout
        assert app.eval("lastPatient") == "Frances Allen"
        assert app.eval("loadLaterClicks") == 0

    def test_list_below_the_fold_inside_a_page_scroller(self, app: App):
        # The embedded list is entirely below the page's fold: it has to be
        # scrolled within its own bounds first, then the page brings it in.
        app.eval("fixture = 1")
        proc = app.cli("click", "--text", "Device 30")
        assert proc.returncode == 0, proc.stderr
        assert 'after scrolling ListView "deviceList" y 0->' in proc.stdout, proc.stdout
        assert 'after scrolling ScrollView "settingsScroll" y 0->' in proc.stdout, proc.stdout
        assert app.eval("lastDevice") == 30
        # And back up to the first row, then the last one.
        assert app.cli("click", "--text", "Device 0").returncode == 0
        assert app.eval("lastDevice") == 0
        assert app.cli("click", "--text", "Device 39").returncode == 0
        assert app.eval("lastDevice") == 39

    def test_coordinates_outside_the_window_error(self, app: App):
        proc = app.cli("click", "10", "5000")
        assert proc.returncode == 1, proc.stdout
        assert "outside the window (800x700)" in proc.stderr
        resp = app.rpc("click_coord", x=-5, y=10)
        assert "outside the window" in resp["error"]["message"]

    def test_coordinates_inside_the_window_click(self, app: App):
        tree = snapshot(app, "-i")
        m = re.search(r'\[Button\] "Sign In" \((\d+),(\d+) (\d+)x(\d+)\)', tree)
        assert m, tree
        x = int(m.group(1)) + int(m.group(3)) // 2
        y = int(m.group(2)) + int(m.group(4)) // 2
        proc = app.cli("click", str(x), str(y))
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.startswith(f"clicked at ({x},{y})")
        assert app.eval("signInClicks") == 1

    def test_scroll_to_scrolls_without_clicking(self, app: App):
        proc = app.cli("scroll-to", "--text", "Skip")
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.startswith('scrolled to @e'), proc.stdout
        assert 'after scrolling ScrollView "formScroll" y 0->' in proc.stdout
        assert app.eval("formScrollY()") > 0
        assert app.eval("skipClicks") == 0
        again = app.cli("scroll-to", "@skipButton")
        assert again.returncode == 0, again.stderr
        assert again.stdout.startswith('already visible: @skipButton [Button] "Skip"')

    def test_scroll_to_unreachable_item_errors(self, app: App):
        proc = app.cli("scroll-to", "--text", "Beyond Window")
        assert proc.returncode == 1
        assert "cannot make" in proc.stderr

    def test_snapshot_marks_offscreen_and_clipped_items(self, app: App):
        tree = snapshot(app, "-i")
        assert "[offscreen]" in line_for(tree, ref_for(tree, "Skip"))
        assert "[offscreen]" in line_for(tree, ref_for(tree, "Beyond Window"))
        assert "[clipped]" in line_for(tree, ref_for(tree, "Katherine Johnson"))
        sign_in = line_for(tree, ref_for(tree, "Sign In"))
        assert "[offscreen]" not in sign_in and "[clipped]" not in sign_in

    def test_modal_popup_blocks_clicks_behind_it(self, app: App):
        sign_in = ref_for(snapshot(app, "-i"), "Sign In")
        assert app.cli("click", "--text", "Open Dialog").returncode == 0
        proc = app.cli("click", sign_in)
        assert proc.returncode == 1, proc.stdout
        assert 'behind the modal Popup "confirmDialog"' in proc.stderr
        assert app.eval("signInClicks") == 0
        inside = app.cli("click", "--text", "Close Dialog")
        assert inside.returncode == 0, inside.stderr
        assert app.eval("dialogClicks") == 1
        assert app.cli("click", sign_in).returncode == 0
        assert app.eval("signInClicks") == 1

    def test_key_press_on_a_ref_behind_a_modal_popup_is_refused(self, app: App):
        tree = snapshot(app, "-i")
        sign_in = ref_for(tree, "Sign In")
        user = ref_for(tree, "Username")
        assert app.cli("click", "--text", "Open Dialog").returncode == 0
        for args in (("press", "Space", "--ref", sign_in), ("press", "Enter", "--ref", sign_in),
                     ("fill", user, "x"), ("type", user, "x")):
            proc = app.cli(*args)
            assert proc.returncode == 1, (args, proc.stdout)
            assert 'behind the modal Popup "confirmDialog"' in proc.stderr, (args, proc.stderr)
        assert app.eval("signInClicks") == 0
        assert app.cli("get", user, "text").stdout.strip() == ""
        # A key press on a control inside the popup is fine.
        close = ref_for(snapshot(app, "-i"), "Close Dialog")
        assert app.cli("press", "Space", "--ref", close).returncode == 0
        assert app.eval("dialogClicks") == 1

    def test_disabled_target_errors(self, app: App):
        other = ref_for(snapshot(app, "-i"), "Other Action")
        proc = app.cli("click", other)
        assert proc.returncode == 1
        assert "is disabled" in proc.stderr


# ---------------------------------------------------------------------------
# 1b. What actually receives the click
# ---------------------------------------------------------------------------

class TestReceiver:
    def test_target_covered_by_an_overlay_is_refused(self, app: App):
        app.eval("fixture = 1")
        covered = ref_for(snapshot(app, "-i"), "Covered", cls="Button")
        for args in (("click", covered), ("click", "--text", "Covered")):
            proc = app.cli(*args)
            assert proc.returncode == 1, (args, proc.stdout)
            assert '[Button] "Covered"' in proc.stderr
            assert re.search(r"would go to (@e\d+ )?\[MouseArea\], which covers it",
                             proc.stderr), proc.stderr
            assert "Nothing was clicked" in proc.stderr
        assert app.eval("overlayClicks") == 0
        assert app.eval("coveredClicks") == 0

    def test_target_under_a_non_modal_popup_is_refused(self, app: App):
        app.eval("fixture = 1")
        app.eval("openTip()")
        proc = app.cli("click", "--text", "Under Tip")
        assert proc.returncode == 1, proc.stdout
        assert 'would go to Popup "tipPopup"' in proc.stderr, proc.stderr
        assert app.eval("underTipClicks") == 0
        app.eval("closeTip()")
        assert app.cli("click", "--text", "Under Tip").returncode == 0
        assert app.eval("underTipClicks") == 1

    def test_target_hidden_while_scrolling_it_into_view_is_not_clicked(self, app: App):
        app.eval("fixture = 1")
        proc = app.cli("click", "--text", "Hide On Scroll")
        assert proc.returncode == 1, proc.stdout
        assert '[Button] "Hide On Scroll" was hidden while scrolling it into view' in proc.stderr
        assert app.eval("underneathClicks") == 0
        assert app.eval("hideOnScrollClicks") == 0

    def test_label_click_names_the_item_that_received_it(self, app: App):
        grace = ref_for(snapshot(app, "-i"), "Grace Hopper", cls="MouseArea")
        proc = app.cli("click", "--text", "Grace Hopper")
        assert proc.returncode == 0, proc.stderr
        assert re.search(rf'clicked \[Text\] "Grace Hopper" .* -> received by {grace} '
                         r'\[MouseArea\] "Grace Hopper"', proc.stdout), proc.stdout
        assert app.eval("lastPatient") == "Grace Hopper"

    def test_text_with_nothing_clickable_under_it_errors(self, app: App):
        app.eval("fixture = 1")
        proc = app.cli("click", "--text", "Plain Caption")
        assert proc.returncode == 1, proc.stdout
        assert "nothing at (" in proc.stderr and "accepts a click" in proc.stderr
        assert "Nothing was clicked" in proc.stderr

    def test_coordinate_click_names_what_received_it(self, app: App):
        tree = snapshot(app, "-i")
        m = re.search(r'\[Button\] "Sign In" \((\d+),(\d+) (\d+)x(\d+)\)', tree)
        assert m, tree
        x = int(m.group(1)) + int(m.group(3)) // 2
        y = int(m.group(2)) + int(m.group(4)) // 2
        proc = app.cli("click", str(x), str(y))
        assert proc.returncode == 0, proc.stderr
        assert re.fullmatch(rf'clicked at \({x},{y}\) -> received by @e\d+ \[Button\] "Sign In"\n',
                            proc.stdout), proc.stdout
        assert app.eval("signInClicks") == 1
        empty = app.cli("click", "790", "690")
        assert empty.returncode == 0, empty.stderr
        assert "-> no item accepts a click there" in empty.stdout


# ---------------------------------------------------------------------------
# 2. Stale refs
# ---------------------------------------------------------------------------

class TestStaleRefs:
    def test_ref_of_a_hidden_page_is_stale_not_clicked_through(self, app: App):
        # "Keep Recording" switches to a page whose "Discard Recording"
        # button sits exactly where "Keep Recording" was.
        keep = ref_for(snapshot(app, "-i"), "Keep Recording")
        first = app.cli("click", keep)
        assert first.returncode == 0, first.stderr
        second = app.cli("click", keep)
        assert second.returncode == 1, second.stdout
        assert f'stale ref {keep} [Button] "Keep Recording"' in second.stderr
        assert "the item was hidden after that snapshot (it is not visible now)" in second.stderr
        assert "take a new snapshot" in second.stderr
        assert app.eval("discardClicks") == 0
        assert app.eval("keepClicks") == 1

    def test_hidden_then_reshown_ref_stays_stale(self, app: App):
        keep = ref_for(snapshot(app, "-i"), "Keep Recording")
        assert app.cli("click", keep).returncode == 0      # hides its page
        app.eval("recordPage = 0")                          # shows it again
        proc = app.cli("click", keep)
        assert proc.returncode == 1, proc.stdout
        assert "the item was hidden after that snapshot (it is back" in proc.stderr
        assert app.eval("keepClicks") == 1
        start = time.monotonic()
        wait = app.cli("wait", keep, "--timeout", "5s")
        assert wait.returncode == 1 and "stale ref" in wait.stderr
        assert time.monotonic() - start < 4   # at once: it can never come back
        # A new snapshot gives the same button a new ref, which works.
        fresh = ref_for(snapshot(app, "-i"), "Keep Recording")
        assert fresh != keep
        assert app.cli("click", fresh).returncode == 0
        assert app.eval("keepClicks") == 2

    def test_recycled_delegate_ref_is_stale(self, app: App):
        # A ListView with reuseItems: scrolling away and back hands row 1's
        # delegate (an "Open" button, the same label in every row) to
        # another row. Its old ref must not click that row.
        app.eval("fixture = 1")
        tree = snapshot(app)
        lines = tree.splitlines()
        row1 = next(i for i, l in enumerate(lines) if '[Text] "Row 1"' in l)
        m = REF_LINE.search(next(l for l in lines[row1:] if REF_LINE.search(l)))
        assert m and m.group(3) == "Open", tree
        open1 = m.group(1)
        app.eval("scrollReuse(40)")
        app.eval("scrollReuse(10)")
        proc = app.cli("click", open1)
        assert proc.returncode == 1, proc.stdout
        assert "its view recycled the item (delegate reuse pool)" in proc.stderr, proc.stderr
        assert app.eval("lastOpened") == -1
        # A new snapshot gives the row that is there now a ref that works.
        lines = snapshot(app).splitlines()
        row10 = next(i for i, l in enumerate(lines) if '[Text] "Row 10"' in l)
        m = REF_LINE.search(next(l for l in lines[row10:] if REF_LINE.search(l)))
        assert m and m.group(3) == "Open" and m.group(1) != open1
        assert app.cli("click", m.group(1)).returncode == 0
        assert app.eval("lastOpened") == 10

    def test_shifted_delegate_row_makes_its_ref_stale(self, app: App):
        app.eval("fixture = 1")
        tree = snapshot(app, "-i")
        remove_b = ref_for(tree, "Remove B")
        app.eval("removeFirstRow()")   # row "B" moves from index 1 to index 0
        proc = app.cli("click", remove_b)
        assert proc.returncode == 1, proc.stdout
        assert "its list row is now 0 (was 1)" in proc.stderr
        assert app.eval("rowsLeft()") == "B,C"

    def test_ref_whose_label_changed_is_stale(self, app: App):
        toggle = ref_for(snapshot(app, "-i"), "Start Recording")
        assert app.cli("click", toggle).returncode == 0
        again = app.cli("click", toggle)
        assert again.returncode == 1, again.stdout
        assert f'stale ref {toggle} [Button] "Start Recording"' in again.stderr
        assert 'its label is now "Stop Recording"' in again.stderr
        assert app.eval("recordToggles") == 1

    def test_ref_of_a_destroyed_item_is_stale(self, app: App):
        transient = ref_for(snapshot(app, "-i"), "Transient Action")
        app.eval("transientActive = false")
        proc = app.cli("click", transient)
        assert proc.returncode == 1, proc.stdout
        assert f"stale ref {transient}" in proc.stderr
        assert "was destroyed" in proc.stderr
        for args in (("get", transient, "text"), ("press", "Enter", "--ref", transient)):
            other = app.cli(*args)
            assert other.returncode == 1 and "was destroyed" in other.stderr, args

    def test_get_reads_a_relabelled_ref_and_says_so(self, app: App):
        # Reading is not acting: verifying a toggle by reading it back works,
        # with a note that the ref no longer matches its snapshot.
        toggle = ref_for(snapshot(app, "-i"), "Start Recording")
        assert app.cli("click", toggle).returncode == 0
        text = app.cli("get", toggle, "text")
        assert text.returncode == 0, text.stderr
        assert text.stdout == "Stop Recording\n"
        assert f'note: {toggle} [Button] "Start Recording"' in text.stderr
        assert 'its label is now "Stop Recording"' in text.stderr
        enabled = app.cli("get", toggle, "enabled")
        assert enabled.returncode == 0 and enabled.stdout == "True\n"
        resp = app.rpc("get", ref=toggle, prop="text")
        assert resp["result"]["value"] == "Stop Recording"
        assert any("its label is now" in r for r in resp["result"]["stale"])
        # A ref that still matches reads without a note.
        user = ref_for(snapshot(app, "-i"), "Username")
        plain = app.cli("get", user, "placeholderText")
        assert plain.returncode == 0 and plain.stdout == "Username\n" and plain.stderr == ""

    def test_refs_are_stable_across_snapshots_and_never_reused(self, app: App):
        tree1 = snapshot(app, "-i")
        sign_in = ref_for(tree1, "Sign In")
        toggle = ref_for(tree1, "Start Recording")
        tree2 = snapshot(app, "-i")
        assert ref_for(tree2, "Sign In") == sign_in
        assert app.cli("click", toggle).returncode == 0
        tree3 = snapshot(app, "-i")
        stop = ref_for(tree3, "Stop Recording")
        assert stop != toggle
        assert int(stop[2:]) > max(int(r[2:]) for r in re.findall(r"@e\d+", tree1))
        assert ref_for(tree3, "Sign In") == sign_in
        assert app.cli("click", toggle).returncode == 1
        assert app.cli("click", stop).returncode == 0
        assert app.eval("recordToggles") == 2

    def test_click_reports_what_it_acted_on(self, app: App):
        sign_in = ref_for(snapshot(app, "-i"), "Sign In")
        proc = app.cli("click", sign_in)
        assert proc.returncode == 0, proc.stderr
        assert re.fullmatch(rf'clicked {sign_in} \[Button\] "Sign In" at \(\d+,\d+\)\n',
                            proc.stdout), proc.stdout

    def test_filling_a_field_does_not_make_its_ref_stale(self, app: App):
        user = ref_for(snapshot(app, "-i"), "Username")
        fill = app.cli("fill", user, "admin")
        assert fill.returncode == 0, fill.stderr
        assert "(field content verified)" in fill.stdout
        typed = app.cli("type", user, "!")
        assert typed.returncode == 0, typed.stderr
        assert app.cli("get", user, "text").stdout.strip() == "admin!"

    def test_rpc_error_carries_a_kind(self, app: App):
        keep = ref_for(snapshot(app, "-i"), "Keep Recording")
        app.eval("recordPage = 1")
        resp = app.rpc("click", ref=keep)
        assert resp["error"]["data"]["kind"] == "stale_ref"


# ---------------------------------------------------------------------------
# 3. Click by visible text
# ---------------------------------------------------------------------------

class TestClickByText:
    def test_exact_unique_match(self, app: App):
        proc = app.cli("click", "--text", "Sign In")
        assert proc.returncode == 0, proc.stderr
        assert '[Button] "Sign In" (text match 1 of 1) at (' in proc.stdout
        assert app.eval("signInClicks") == 1

    def test_ambiguous_match_lists_candidates_and_clicks_nothing(self, app: App):
        proc = app.cli("click", "--text", "Delete")
        assert proc.returncode == 1
        assert '2 visible items with text exactly "Delete"' in proc.stderr
        assert '--nth 1: [Button] "Delete"' in proc.stderr
        assert '--nth 2: [Button] "Delete"' in proc.stderr
        assert app.eval("lastDeleted") == ""

    def test_nth_picks_in_reading_order(self, app: App):
        proc = app.cli("click", "--text", "Delete", "--nth", "2")
        assert proc.returncode == 0, proc.stderr
        assert "(text match 2 of 2)" in proc.stdout
        assert app.eval("lastDeleted") == "second"
        out_of_range = app.cli("click", "--text", "Delete", "--nth", "3")
        assert out_of_range.returncode == 1
        assert "--nth 3 is out of range" in out_of_range.stderr

    def test_no_match_errors_with_near_misses(self, app: App):
        proc = app.cli("click", "--text", "Grace")
        assert proc.returncode == 1
        assert 'no visible item with text exactly "Grace"' in proc.stderr
        assert '"Grace Hopper"' in proc.stderr
        assert app.eval("lastPatient") == ""

    def test_contains_is_case_insensitive(self, app: App):
        proc = app.cli("click", "--text", "frances", "--contains")
        assert proc.returncode == 0, proc.stderr
        assert app.eval("lastPatient") == "Frances Allen"

    def test_reaches_non_interactive_label_in_a_delegate(self, app: App):
        proc = app.cli("click", "--text", "Grace Hopper")
        assert proc.returncode == 0, proc.stderr
        assert '[Text] "Grace Hopper"' in proc.stdout
        assert app.eval("lastPatient") == "Grace Hopper"

    def test_text_below_the_fold_is_scrolled_into_view(self, app: App):
        proc = app.cli("click", "--text", "Radia Perlman")
        assert proc.returncode == 0, proc.stderr
        assert "after scrolling ListView" in proc.stdout
        assert app.eval("lastPatient") == "Radia Perlman"
        assert app.eval("patientListY()") > 0

    def test_text_click_never_shows_a_ref_issued_for_an_old_label(self, app: App):
        toggle = ref_for(snapshot(app, "-i"), "Start Recording")
        assert app.cli("click", toggle).returncode == 0
        proc = app.cli("click", "--text", "Stop Recording")
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.startswith('clicked [Button] "Stop Recording" (text match 1 of 1)')
        assert app.eval("recordToggles") == 2

    def test_container_title_never_takes_the_click_from_the_label_drawing_it(self, app: App):
        # Page { title: "Patients"; header: Label { text: "Patients" } } with
        # "Delete All" at the page's centre: the match is the label that
        # draws the text, not the page whose title property holds it.
        app.eval("fixture = 1")
        proc = app.cli("click", "--text", "Patients")
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.startswith('clicked [Label] "Patients" (text match 1 of 1)'), proc.stdout
        assert app.eval("deleteAllClicks") == 0

    def test_title_that_nothing_draws_is_not_a_match(self, app: App):
        app.eval("fixture = 1")
        proc = app.cli("click", "--text", "Archive")
        assert proc.returncode == 1, proc.stdout
        assert 'no visible item with text exactly "Archive"' in proc.stderr
        assert "[Page] holds it in its title property but does not draw it" in proc.stderr
        assert app.eval("wipeClicks") == 0
        assert app.cli("wait", "--text", "Archive", "--timeout", "100").returncode == 1

    def test_skipped_undrawn_holder_is_noted(self, app: App):
        app.eval("fixture = 1")
        proc = app.cli("click", "--text", "Reports")
        assert proc.returncode == 0, proc.stderr
        assert re.match(r'clicked (@e\d+ )?\[Button\] "Reports" \(text match 1 of 1\)',
                        proc.stdout), proc.stdout
        assert "note: 1 non-clickable item(s) hold this text" in proc.stderr
        assert app.eval("reportsClicks") == 1

    def test_text_and_ref_are_mutually_exclusive(self, app: App):
        proc = app.cli("click", "@e1", "--text", "Sign In")
        assert proc.returncode == 1
        assert "not both" in proc.stderr
        nth_alone = app.cli("click", "@e1", "--nth", "1")
        assert nth_alone.returncode == 1
        assert "only apply with --text" in nth_alone.stderr


# ---------------------------------------------------------------------------
# 4. snapshot -i includes clickable delegates
# ---------------------------------------------------------------------------

class TestInteractiveSnapshot:
    def test_mouse_area_delegates_get_refs_labelled_by_their_text(self, app: App):
        tree = snapshot(app, "-i")
        for name in ("Ada Lovelace", "Alan Turing", "Radia Perlman"):
            ref = ref_for(tree, name, cls="MouseArea")
            assert ref.startswith("@e")

    def test_delegate_ref_click_hits_that_row(self, app: App):
        alan = ref_for(snapshot(app, "-i"), "Alan Turing", cls="MouseArea")
        proc = app.cli("click", alan)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.startswith(f'clicked {alan} [MouseArea] "Alan Turing" at (')
        assert app.eval("lastPatient") == "Alan Turing"

    def test_tap_handler_delegates_get_refs(self, app: App):
        tree = snapshot(app, "-i")
        tap_two = ref_for(tree, "Tap Two", cls="Rectangle")
        proc = app.cli("click", tap_two)
        assert proc.returncode == 0, proc.stderr
        assert app.eval("lastTapped") == "Tap Two"

    def test_item_delegates_get_refs(self, app: App):
        tree = snapshot(app, "-i")
        beta = ref_for(tree, "Pick Beta", cls="ItemDelegate")
        assert app.cli("click", beta).returncode == 0
        assert app.eval("lastPicked") == "Pick Beta"

    def test_composite_label_is_capped_visibly(self, app: App):
        tree = snapshot(app, "-i")
        label = "c0 | c1 | c2 | c3 | c4 | c5 | c6 | c7 | ..."
        card = ref_for(tree, label, cls="MouseArea")
        assert app.cli("click", card).returncode == 0
        assert app.eval("cardClicks") == 1

    def test_text_fields_are_listed_and_passwords_not_leaked(self, app: App):
        tree = snapshot(app, "-i")
        password = ref_for(tree, "Password", cls="TextField")
        assert app.cli("fill", password, "hunter2").returncode == 0
        full = snapshot(app)
        assert "hunter2" not in full
        assert ref_for(full, "Username", cls="TextField")
        # (Masking is covered in detail by TestMaskedFields.)

    def test_snapshot_reports_no_read_errors(self, app: App):
        resp = app.rpc("snapshot")
        assert resp["result"]["errors"] == 0, resp["result"]["tree"]


# ---------------------------------------------------------------------------
# 5. RPC timeout
# ---------------------------------------------------------------------------

class TestTimeout:
    def test_global_timeout_flag(self, app: App):
        start = time.monotonic()
        proc = app.cli("--timeout", "0.5", "eval", "blockFor(1500)")
        elapsed = time.monotonic() - start
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert "did not answer 'eval' within 0.5s" in proc.stderr
        assert elapsed < 1.4
        # The app finishes the busy loop, then answers again.
        assert app.cli("--timeout", "5", "eval", "1+1").stdout.strip() == "2"

    def test_timeout_env_var(self, app: App):
        proc = app.cli("eval", "blockFor(1000)", env={"QT_PILOT_TIMEOUT": "300ms"})
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert "within 0.3s" in proc.stderr

    def test_timeout_after_the_subcommand(self, app: App):
        proc = app.cli("eval", "blockFor(1000)", "--timeout", "0.3")
        assert proc.returncode == 3, (proc.stdout, proc.stderr)

    def test_flag_overrides_env(self, app: App):
        proc = app.cli("--timeout", "5", "eval", "blockFor(500)",
                       env={"QT_PILOT_TIMEOUT": "100ms"})
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == "500"

    def test_invalid_env_value_is_an_error(self, app: App):
        proc = app.cli("status", env={"QT_PILOT_TIMEOUT": "soon"})
        assert proc.returncode == 1
        assert "QT_PILOT_TIMEOUT" in proc.stderr

    def test_wait_longer_than_the_rpc_timeout(self, app: App):
        proc = app.cli("--timeout", "0.3", "wait", "800")
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == "ok (800ms)"


# ---------------------------------------------------------------------------
# 6. wait --text / --gone
# ---------------------------------------------------------------------------

class TestWait:
    def test_wait_for_text_to_appear(self, app: App):
        assert app.cli("click", "--text", "Load Later").returncode == 0
        proc = app.cli("wait", "--text", "Loaded!", "--timeout", "3s")
        assert proc.returncode == 0, proc.stderr
        assert re.fullmatch(r'ok \(\d+ms\): 1 visible match\(es\) for "Loaded!"\n', proc.stdout)

    def test_wait_for_text_to_disappear(self, app: App):
        assert app.cli("click", "--text", "Finish Saving").returncode == 0
        proc = app.cli("wait", "--text", "Saving...", "--gone", "--timeout", "3s")
        assert proc.returncode == 0, proc.stderr
        assert 'no visible item with text "Saving..."' in proc.stdout

    def test_wait_for_text_times_out_visibly(self, app: App):
        proc = app.cli("wait", "--text", "Loaded!", "--timeout", "200ms")
        assert proc.returncode == 1
        assert 'Timed out after 200ms waiting for text "Loaded!" to appear' in proc.stderr
        gone = app.cli("wait", "--text", "Saving...", "--gone", "--timeout", "200")
        assert gone.returncode == 1
        assert "to disappear" in gone.stderr and '[Text] "Saving..."' in gone.stderr

    def test_wait_ref_gone_and_stale(self, app: App):
        transient = ref_for(snapshot(app, "-i"), "Transient Action")
        app.eval("transientActive = false")
        gone = app.cli("wait", transient, "--gone", "--timeout", "1s")
        assert gone.returncode == 0, gone.stderr
        start = time.monotonic()
        appear = app.cli("wait", transient, "--timeout", "5s")
        assert appear.returncode == 1
        assert "was destroyed" in appear.stderr
        assert time.monotonic() - start < 4  # fails at once, not at the timeout

    def test_waiting_does_not_block_the_gui_thread(self, app: App):
        app.eval("startMeasuring()")
        proc = app.cli("wait", "--text", "Never Shown", "--timeout", "1s")
        max_gap = app.eval("stopMeasuring()")
        ticks = app.eval("ticks")
        assert proc.returncode == 1 and "Timed out after 1000ms" in proc.stderr
        # A 5 ms timer keeps ticking while the probe polls; sleeping on the
        # GUI thread between polls (the old loop) left gaps of >= 50 ms.
        assert max_gap < 40, (max_gap, ticks)
        app.eval("startMeasuring()")
        fixed = app.cli("wait", "500")
        max_gap = app.eval("stopMeasuring()")
        assert fixed.stdout.strip() == "ok (500ms)"
        assert max_gap < 40, max_gap

    def test_other_requests_are_answered_during_a_wait(self, app: App):
        waiting = subprocess.Popen(
            [sys.executable, "-m", "qt_pilot.cli", "--port", str(app.port),
             "wait", "--text", "Loaded!", "--timeout", "5s"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", env=_env())
        try:
            time.sleep(0.3)
            start = time.monotonic()
            assert app.eval("1 + 1") == 2
            assert time.monotonic() - start < 1.0
            assert app.cli("click", "--text", "Load Later").returncode == 0
            out, err = waiting.communicate(timeout=10)
        finally:
            if waiting.poll() is None:
                waiting.kill()
        assert waiting.returncode == 0, err
        assert '1 visible match(es) for "Loaded!"' in out

    def test_abandoned_wait_is_cancelled(self, app: App):
        with socket.create_connection(("127.0.0.1", app.port), timeout=5) as sock:
            req = {"jsonrpc": "2.0", "method": "wait", "id": 1,
                   "params": {"text": "Never Shown", "timeout": 30000}}
            sock.sendall(json.dumps(req).encode() + b"\n")
            time.sleep(0.2)
            assert app.rpc("status")["result"]["pending_requests"] == 1
        deadline = time.monotonic() + 3
        while app.rpc("status")["result"]["pending_requests"] != 0:
            assert time.monotonic() < deadline, "the abandoned wait is still pending"
            time.sleep(0.05)

    def test_legacy_wait_forms_still_work(self, app: App):
        assert app.cli("wait", "100").stdout.strip() == "ok (100ms)"
        named = app.cli("wait", "@signInButton", "--timeout", "1000")
        assert named.returncode == 0, named.stderr
        assert named.stdout.startswith("ok (")


# ---------------------------------------------------------------------------
# 7. Masked fields: echoMode Password / NoEcho / PasswordEchoOnEdit
# ---------------------------------------------------------------------------

def masked(mode: str, chars: int) -> str:
    return f"•••• (masked: {mode} field, {chars} chars)"


def held(how: str, mode: str, chars: int) -> str:
    """The stand-in for text that shows a masked field's content."""
    return f"•••• (masked: {how} a {mode} field's content, {chars} chars)"


MASKED_ITEMS = ("masked item(s) (password / no-echo fields, and items whose text shows "
                "such a field's content)")


class TestMaskedFields:
    def test_password_content_is_masked_everywhere_it_would_be_echoed(self, app: App, tmp_path):
        mark = len(app.log())
        password = ref_for(snapshot(app, "-i"), "Password", cls="TextField")
        fill = app.cli("fill", password, "hunter2")
        assert fill.returncode == 0, fill.stderr
        assert "(masked Password field, now 7 chars) (field content verified)" in fill.stdout
        typed = app.cli("type", password, "!")
        assert typed.returncode == 0, typed.stderr
        assert "(masked Password field, now 8 chars)" in typed.stdout
        for tree in (snapshot(app), snapshot(app, "-i")):
            assert "hunter2" not in tree
            assert f'{password} [TextField] "{masked("Password", 8)}"' in tree, tree
        shot = app.cli("screenshot", str(tmp_path / "shot.png"), "--annotate")
        assert shot.returncode == 0, shot.stderr
        assert "hunter2" not in shot.stdout
        assert masked("Password", 8) in shot.stdout
        for proc in (fill, typed):
            assert "hunter2" not in proc.stdout + proc.stderr
        assert "hunter2" not in app.log()[mark:]
        assert app.eval("passwordText()") == "hunter2!"   # eval is never masked

    def test_get_masks_a_password_unless_show_password_is_given(self, app: App):
        mark = len(app.log())
        password = ref_for(snapshot(app, "-i"), "Password", cls="TextField")
        assert app.cli("fill", password, "hunter2").returncode == 0
        for prop in ("text", "displayText"):
            got = app.cli("get", password, prop)
            assert got.returncode == 0, got.stderr
            assert got.stdout == masked("Password", 7) + "\n"
            assert (f"note: {password} is a masked (Password) field: its {prop} is not "
                    f"printed; pass --show-password to print it") in got.stderr
        resp = app.rpc("get", ref=password, prop="text")
        assert resp["result"] == {"value": masked("Password", 7), "masked": "Password"}
        shown = app.cli("get", password, "text", "--show-password")
        assert shown.returncode == 0, shown.stderr
        assert shown.stdout == "hunter2\n"
        assert "printed in the clear because --show-password was given" in shown.stderr
        assert app.rpc("get", ref=password, prop="text", show_password=True)["result"] == {
            "value": "hunter2", "revealed": "Password"}
        # Not content: read as is, with or without the flag.
        holder = app.cli("get", password, "placeholderText")
        assert holder.stdout == "Password\n" and holder.stderr == ""
        user = ref_for(snapshot(app, "-i"), "Username")
        assert app.cli("fill", user, "admin").returncode == 0
        plain = app.cli("get", user, "text", "--show-password")
        assert plain.stdout == "admin\n"
        assert "note: --show-password changed nothing" in plain.stderr
        log = app.log()[mark:]
        assert "masked (Password field; show_password not given)" in log
        assert "field because show_password was given" in log    # the reveal is logged...
        assert "hunter2" not in log                              # ...but never the value

    def test_password_echo_on_edit_is_masked_while_it_shows_its_content(self, app: App):
        # While it is being edited, a PasswordEchoOnEdit field draws its
        # content in the clear (displayText == text): reading what it shows
        # would print the password.
        mark = len(app.log())
        app.eval("fixture = 1")
        tree = snapshot(app, "-i")
        field = ref_for(tree, "Passphrase", cls="TextField")
        fill = app.cli("fill", field, "hunter2")
        assert fill.returncode == 0, fill.stderr
        assert "(masked PasswordEchoOnEdit field, now 7 chars)" in fill.stdout
        assert app.eval("editEchoDisplayText()") == "hunter2"   # the fixture shows it
        tree = snapshot(app)
        assert "hunter2" not in tree
        assert f'"{masked("PasswordEchoOnEdit", 7)}"' in line_for(tree, field)
        got = app.cli("get", field, "displayText")
        assert got.stdout == masked("PasswordEchoOnEdit", 7) + "\n"
        named = app.cli("get", "@editEchoField", "text")   # by objectName
        assert named.stdout == masked("PasswordEchoOnEdit", 7) + "\n"
        # A fill that the field cannot hold reports lengths, never text.
        over = app.cli("fill", field, "hunter2-extra")
        assert over.returncode == 1, over.stdout
        assert ("it holds 8 characters, expected 13 (masked PasswordEchoOnEdit field)"
                in over.stderr), over.stderr
        assert "hunter2" not in over.stdout + over.stderr
        assert "hunter2" not in app.log()[mark:]

    def test_no_echo_field_says_it_holds_masked_content(self, app: App):
        # A NoEcho field shows nothing; the snapshot used to show its
        # placeholder, as if it were empty.
        app.eval("fixture = 1")
        field = ref_for(snapshot(app, "-i"), "PIN", cls="TextField")
        assert app.cli("fill", field, "4321").returncode == 0
        tree = snapshot(app, "-i")
        assert f'{field} [TextField] "{masked("NoEcho", 4)}"' in tree, tree
        assert "4321" not in tree

    def test_text_targeting_never_matches_masked_content(self, app: App):
        mark = len(app.log())
        app.eval("fixture = 1")
        field = ref_for(snapshot(app, "-i"), "Passphrase", cls="TextField")
        assert app.cli("fill", field, "hunter2").returncode == 0
        for args in (("click", "--text", "hunter2"), ("click", "--text", "hunt", "--contains"),
                     ("scroll-to", "--text", "hunter2")):
            proc = app.cli(*args)
            assert proc.returncode == 1, (args, proc.stdout)
            assert "no visible item" in proc.stderr, (args, proc.stderr)
            assert f"{MASKED_ITEMS} were not searched" in proc.stderr, (args, proc.stderr)
            assert "[TextField]" not in proc.stderr, (args, proc.stderr)
        resp = app.rpc("click", text="hunter2")
        assert resp["error"]["data"]["kind"] == "no_match"
        waited = app.cli("wait", "--text", "hunter2", "--timeout", "200ms")
        assert waited.returncode == 1
        assert f"{MASKED_ITEMS} not searched" in waited.stderr
        gone = app.cli("wait", "--text", "hunter2", "--gone", "--timeout", "200ms")
        assert gone.returncode == 0, gone.stderr
        assert "were not searched" in gone.stderr
        # A match elsewhere still says the masked fields were not searched.
        other = app.cli("click", "--text", "Remove A")
        assert other.returncode == 0, other.stderr
        assert f"note: 2 {MASKED_ITEMS} were not searched" in other.stderr
        # An empty masked field matches on its placeholder, like any field.
        pin = app.cli("click", "--text", "PIN")
        assert pin.returncode == 0, pin.stderr
        assert '[TextField] "PIN" (text match 1 of 1)' in pin.stdout
        # Logged too. (The queries above are echoed in the probe's log of
        # the failed requests: they are the caller's text, not the field's.)
        assert f"text target: 2 {MASKED_ITEMS} not searched" in app.log()[mark:]

    def test_echo_mode_is_read_live(self, app: App):
        app.eval("fixture = 1")
        app.eval("showKey = true")
        key = ref_for(snapshot(app, "-i"), "Network key", cls="TextField")
        assert app.cli("fill", key, "abc123").returncode == 0
        assert '[TextField] "abc123"' in snapshot(app, "-i")
        assert app.cli("get", key, "text").stdout == "abc123\n"
        app.eval("showKey = false")
        tree = snapshot(app, "-i")
        assert "abc123" not in tree
        assert f'"{masked("Password", 6)}"' in line_for(tree, key)
        assert app.cli("get", key, "text").stdout == masked("Password", 6) + "\n"

    def test_masked_input_inside_a_clickable_row_is_masked_in_its_label(self, app: App):
        app.eval("fixture = 1")
        tree = snapshot(app, "-i")
        assert "opensesame" not in tree
        row = ref_for(tree, f'Saved key | {masked("Password", 10)}', cls="MouseArea")
        assert ref_for(tree, masked("Password", 10), cls="TextInput")
        proc = app.cli("click", row)
        assert proc.returncode == 0, proc.stderr
        assert "opensesame" not in proc.stdout + proc.stderr
        assert app.eval("savedKeyClicks") == 1


# ---------------------------------------------------------------------------
# 8. A masked field's content shown by other items (aliases, bindings)
# ---------------------------------------------------------------------------

class TestMaskedContentShownElsewhere:
    def test_wrapper_aliasing_a_password_field_is_masked_everywhere(self, app: App, tmp_path):
        # The shape of the app's login password: a LabeledTextField (a
        # "...TextField" class, so a control) whose `text` aliases the
        # password field inside it.
        mark = len(app.log())
        app.eval("fixture = 2")
        tree = snapshot(app, "-i")
        wrapper = ref_for(tree, "Login password", cls="LabeledTextField")
        field = ref_for(tree, "Enter your password", cls="TextField")
        assert app.cli("fill", field, "zebra42").returncode == 0
        stand_in = held("equals", "Password", 7)
        for tree in (snapshot(app), snapshot(app, "-i")):
            assert "zebra42" not in tree
            assert f'[LabeledTextField] "{stand_in}"' in tree, tree
        shot = app.cli("screenshot", str(tmp_path / "shot.png"), "--annotate")
        assert shot.returncode == 0, shot.stderr
        assert "zebra42" not in shot.stdout
        assert f'LabeledTextField "{stand_in}"' in shot.stdout
        # By objectName, and through the ref issued before the fill (stale
        # now: its label changed, and the note says to what).
        for ref in ("@loginWrap", wrapper):
            got = app.cli("get", ref, "text")
            assert got.returncode == 0, got.stderr
            assert got.stdout == stand_in + "\n"
            assert (f"note: text of {ref} equals a masked (Password) field's content: "
                    f"it is not printed; pass --show-password to print it") in got.stderr
            assert "zebra42" not in got.stderr
        assert app.rpc("get", ref="@loginWrap", prop="text")["result"] == {
            "value": stand_in, "masked": "Password", "held": "equals"}
        shown = app.cli("get", "@loginWrap", "text", "--show-password")
        assert shown.returncode == 0, shown.stderr
        assert shown.stdout == "zebra42\n"
        assert ("note: text of @loginWrap equals a masked (Password) field's content: it "
                "is printed in the clear because --show-password was given") in shown.stderr
        log = app.log()[mark:]
        assert "field's content because show_password was given" in log  # the reveal...
        assert "zebra42" not in log                                       # ...not the value

    def test_a_right_guess_gets_the_same_answer_as_a_wrong_one(self, app: App):
        # Wrappers (a LabeledTextField, a TapHandler item, a layout inside a
        # clickable card) whose `text` is a password: text matching must not
        # click them, list them or say they hold the text — or it confirms
        # a guess of the password.
        app.eval("fixture = 2")
        tree = snapshot(app, "-i")
        for placeholder in ("Enter your password", "Tap password", "Key"):
            fill = app.cli("fill", ref_for(tree, placeholder, cls="TextField"), "zebra42")
            assert fill.returncode == 0, fill.stderr
        for right, wrong, extra in (("zebra42", "zebra43", ()),
                                    ("zebra", "zebrx", ("--contains",))):
            for verb in ("click", "scroll-to"):
                hit = app.cli(verb, "--text", right, *extra)
                miss = app.cli(verb, "--text", wrong, *extra)
                assert hit.returncode == miss.returncode == 1, (hit.stdout, miss.stdout)
                assert hit.stdout == miss.stdout == ""
                assert hit.stderr.replace(right, "<q>") == miss.stderr.replace(wrong, "<q>")
                assert f"{MASKED_ITEMS} were not searched" in hit.stderr
                assert "holds it in its" not in hit.stderr
        waits = [app.cli("wait", "--text", q, "--timeout", "200ms") for q in ("zebra42", "zebra43")]
        assert [w.returncode for w in waits] == [1, 1]
        assert waits[0].stderr.replace("zebra42", "<q>") == waits[1].stderr.replace("zebra43", "<q>")
        assert f"{MASKED_ITEMS} not searched" in waits[0].stderr
        assert app.eval("tapWrapTaps") == 0
        assert app.eval("cardWrapClicks") == 0

    def test_clickable_card_label_masks_the_wrapper_inside_it(self, app: App, tmp_path):
        app.eval("fixture = 2")
        key = ref_for(snapshot(app, "-i"), "Key", cls="TextField")
        assert app.cli("fill", key, "zebra42").returncode == 0
        tree = snapshot(app, "-i")
        assert "zebra42" not in tree
        assert f'[MouseArea] "{held("equals", "Password", 7)} | Card key | ' in tree, tree
        shot = app.cli("screenshot", str(tmp_path / "shot.png"), "--annotate")
        assert "zebra42" not in shot.stdout

    def test_refusing_a_disabled_wrapper_never_echoes_its_content(self, app: App):
        mark = len(app.log())
        app.eval("fixture = 2")
        app.eval("lockWith('tiger99')")
        stand_in = held("equals", "Password", 7)
        fill = app.cli("fill", "@disabledWrap", "x")
        assert fill.returncode == 1, fill.stdout
        assert f'"{stand_in}" is disabled' in fill.stderr, fill.stderr
        got = app.cli("get", "@disabledWrap", "text")
        assert got.stdout == stand_in + "\n"
        log = app.log()[mark:]
        assert "fill failed (disabled): @disabledWrap" in log
        for out in (fill.stdout + fill.stderr, got.stdout + got.stderr, log):
            assert "tiger99" not in out

    def test_text_bound_to_a_hidden_or_closed_field_is_masked(self, app: App):
        # A label repeating a hidden page's password field, and a longer
        # text holding a closed popup's: neither field is on screen, their
        # content still is.
        app.eval("fixture = 2")
        app.eval("setPassword('hunter2')")
        app.eval("setVaultKey('walrus77')")
        tree = snapshot(app)
        assert "hunter2" not in tree and "walrus77" not in tree
        assert f'[Text] "{held("equals", "Password", 7)}"' in tree, tree
        vault = held("contains", "Password", 19)       # "Vault key: walrus77"
        assert f'[Text] "{vault}"' in tree, tree
        proc = app.cli("click", "--text", "Vault key", "--contains")
        assert proc.returncode == 1, proc.stdout
        assert f"{MASKED_ITEMS} were not searched" in proc.stderr
        got = app.cli("get", "@vaultText", "text")
        assert got.stdout == vault + "\n"
        assert "contains a masked (Password) field's content" in got.stderr

    def test_show_password_must_be_a_real_boolean(self, app: App):
        # Over raw JSON-RPC, "false" (a non-empty string) used to reveal.
        app.eval("fixture = 2")
        app.eval("lockWith('tiger99')")
        for ref in ("@disabledWrap", "@lockedField"):   # a wrapper, the field itself
            for bad in ("false", "true", 0, 1, None):
                resp = app.rpc("get", ref=ref, prop="text", show_password=bad)
                assert resp["error"]["data"]["kind"] == "ValueError", resp
                assert "show_password must be true or false" in resp["error"]["message"]
                assert "tiger99" not in json.dumps(resp)
            assert "masked" in app.rpc("get", ref=ref, prop="text",
                                       show_password=False)["result"]
        shown = app.rpc("get", ref="@disabledWrap", prop="text", show_password=True)
        assert shown["result"] == {"value": "tiger99", "revealed": "Password", "held": "equals"}


# ---------------------------------------------------------------------------
# Protocol compatibility
# ---------------------------------------------------------------------------

class TestProtocol:
    def test_old_style_click_by_object_name(self, app: App):
        resp = app.rpc("click", ref="@signInButton")
        assert resp["result"]["ok"] is True
        assert resp["result"]["cls"] == "Button"
        assert app.eval("signInClicks") == 1

    def test_malformed_request_gets_a_parse_error(self, app: App):
        resp = raw_rpc(app.port, b"{not json\n")
        assert resp["error"]["code"] == -32700

    def test_eval_returns_the_bare_value(self, app: App):
        assert app.rpc("eval", expression="40 + 2")["result"] == {"result": 42}
        assert app.rpc("eval", expression="undefined")["result"] == {
            "result": None, "undefined": True}

    def test_output_is_utf8_on_a_pipe_whatever_the_locale(self, app: App):
        # Windows pipes default to the ANSI code page; a C locale without
        # UTF-8 mode reproduces a non-UTF-8 pipe on any OS. Agents decode
        # the CLI's pipes as UTF-8 (as App.cli does, strictly).
        legacy = {"PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0",
                  "LC_ALL": "C", "LANG": "C"}
        out = app.cli("eval", "'caf\\u00e9 \\u2014 \\u2713'", env=legacy)
        assert out.returncode == 0, out.stderr
        assert out.stdout == "café — ✓\n"
        keep = ref_for(snapshot(app, "-i"), "Keep Recording")
        app.eval("recordPage = 1")
        err = app.cli("click", keep, env=legacy)
        assert err.returncode == 1
        assert "— take a new snapshot" in err.stderr
        # An explicit PYTHONIOENCODING is the user's choice and is kept.
        chosen = app.cli("eval", "'caf\\u00e9'", env={**legacy, "PYTHONIOENCODING": "ascii"})
        assert chosen.stdout == "caf\\xe9\n"

    def test_annotated_screenshot_legend_flags_offscreen(self, app: App, tmp_path):
        out = tmp_path / "shot.png"
        proc = app.cli("screenshot", str(out), "--annotate")
        assert proc.returncode == 0, proc.stderr
        assert out.exists()
        assert any("Beyond Window" in l and "offscreen: no badge drawn" in l
                   for l in proc.stdout.splitlines())
