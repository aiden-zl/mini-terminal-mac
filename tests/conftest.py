import os
import sys
from unittest.mock import MagicMock

# Before anything can load keyring: a test that brings no fake Keychain fails, and never reaches the user's own. Programs
# started by tests inherit it.
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"

import pytest

from mini_terminal import front, launcher

KEPT, SHOW = front.kept, front.show  # for the tests of front.py itself


@pytest.fixture(autouse=True)
def no_real_dm_sites(monkeypatch, tmp_path):
    """Importing a real backend fails, so no test can ever open Instagram, Discord or LinkedIn.

    The setup page looks in a temporary Applications folder. HOME itself is left alone: without the user's Keychain
    folder, the Chrome that test_instagram.py starts fails, and macOS may put a question about it on the screen."""
    monkeypatch.setattr(front, "kept", MagicMock())  # leaves the user's own windows alone
    monkeypatch.setattr(front, "show", MagicMock())
    monkeypatch.setattr(launcher, "applications", lambda: tmp_path / "no apps" / "Applications")
    monkeypatch.setenv("MINI_TERMINAL_HOME", str(tmp_path))
    monkeypatch.setitem(sys.modules, "mini_terminal.instagram", None)
    monkeypatch.setitem(sys.modules, "mini_terminal.discord_dm", None)
    monkeypatch.setitem(sys.modules, "mini_terminal.linkedin", None)
