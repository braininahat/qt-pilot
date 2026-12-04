"""Unit tests for the Qt-free parts of qt_pilot.locate (masked-field text)."""

from __future__ import annotations

from qt_pilot import locate


def test_mask_says_it_is_masked_and_how_long_the_content_is():
    assert locate.mask("Password", 7) == "•••• (masked: Password field, 7 chars)"
    assert locate.mask("NoEcho", 1) == "•••• (masked: NoEcho field, 1 char)"
    assert (locate.mask("PasswordEchoOnEdit", 0)
            == "•••• (masked: PasswordEchoOnEdit field, 0 chars)")


def test_an_unreadable_echo_mode_is_masked_and_says_why():
    assert locate.is_masked_mode(locate.ECHO_UNREADABLE)
    assert locate.mask(locate.ECHO_UNREADABLE, 3) == "•••• (masked: echoMode unreadable, 3 chars)"


def test_only_normal_and_non_fields_are_unmasked():
    assert not locate.is_masked_mode(None)          # not a single-line field
    assert not locate.is_masked_mode("Normal")
    for mode in ("NoEcho", "Password", "PasswordEchoOnEdit"):
        assert locate.is_masked_mode(mode)
    assert set(locate.ECHO_MODES.values()) == {"Normal", "NoEcho", "Password",
                                               "PasswordEchoOnEdit"}


# Content of masked fields, as masked_contents() keys it: stripped, case-folded.
SECRETS = {"zebra42": "Password", "abc": "NoEcho"}


def test_text_equal_to_a_masked_fields_content_is_held_at_any_length():
    assert locate.held_secret("zebra42", SECRETS) == ("equals", "Password")
    assert locate.held_secret("  ZEBRA42 ", SECRETS) == ("equals", "Password")
    assert locate.held_secret("abc", SECRETS) == ("equals", "NoEcho")


def test_text_containing_it_is_held_from_held_min_chars():
    assert locate.HELD_MIN_CHARS == 4
    assert locate.held_secret("Key: Zebra42!", SECRETS) == ("contains", "Password")
    # "abc" is shorter: only text equal to it is held, or most of the UI would be.
    assert locate.held_secret("abcdef", SECRETS) is None


def test_other_text_is_not_held():
    assert locate.held_secret("zebra", SECRETS) is None
    assert locate.held_secret("   ", SECRETS) is None
    assert locate.held_secret("zebra42", {}) is None


def test_held_text_says_it_is_masked_and_why():
    assert (locate.mask_held("equals", "Password", 7)
            == "•••• (masked: equals a Password field's content, 7 chars)")
    assert (locate.mask_held("contains", locate.ECHO_UNREADABLE, 1)
            == "•••• (masked: contains an echoMode-unreadable field's content, 1 char)")
    assert (locate.mask_held("contains", "NoEcho")
            == "•••• (masked: contains a NoEcho field's content)")


def test_masked_label_masks_only_held_text():
    assert locate.masked_label("Key: zebra42", SECRETS) == locate.mask_held("contains", "Password", 12)
    assert locate.masked_label("Login", SECRETS) == "Login"
    assert locate.masked_label(None, SECRETS) is None
