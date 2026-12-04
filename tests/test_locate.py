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
