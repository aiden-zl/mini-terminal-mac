"""Gaps in the tests of the setup page, found by breaking code while shortening it. None is a bug. All on stand-ins."""
import keyring
import pytest
from keyring.errors import KeyringError
from test_newcomer import connected, unhurried, vault, words  # noqa: F401  (fixtures)

from mini_terminal import config, launcher, setup_page

ANN = "Ann@example.com"


def disconnect(setup, kind, name):
    setup.submit({"kind": "ask", "item": setup.id(kind, name)})
    setup.page()
    return setup.submit({"kind": "disconnect", "token": setup.question["token"]})


@pytest.mark.parametrize("refused", [False, True])
def test_the_last_page_only_names_a_disconnect_that_is_under_way(connected, monkeypatch, unhurried, refused):
    def refuse(*args):
        raise KeyringError("no")
    if refused:
        monkeypatch.setattr(keyring, "delete_password", refuse)
    setup = setup_page.Setup([])
    disconnect(setup, "gmail", ANN)
    assert ANN not in words(setup.goodbye())


def test_a_form_can_only_ask_for_what_the_page_offers(connected, vault):
    setup, before = setup_page.Setup([]), dict(vault)
    names = [name for name in dir(setup) if callable(getattr(setup, name))]
    offered = {"ask", "keep", "disconnect", "fresh", "gmail", "calendar", "city", "pick", "login", "add_apps", "remove_apps"}
    assert offered < set(names)
    for form in [{"kind": name} for name in set(names) - offered] + [{"kind": "login"}, {"kind": "login", "site": "evil"}, {}]:
        assert setup.submit(form) == "" and not setup.notes and not setup.windows, form
    assert vault == before


def test_a_problem_never_goes_to_a_card_that_is_not_on_the_page(connected):
    setup = setup_page.Setup([])
    assert setup.submit({"kind": "gmail", "section": "nowhere", "email": "x"}) == "gmail-new"
    assert '<p class="note bad" role="alert">Enter your full email address' in setup.page().partition('id="gmail-new"')[2]


def test_a_kept_damaged_file_is_named_at_the_top(vault):
    config.path().write_text("{")
    setup = setup_page.Setup([])
    assert setup.submit({"kind": "fresh"}) == "top"
    assert '<p id="top" class="note good" role="status">You can start fresh.' in setup.page()


def test_an_address_saved_in_two_spellings_goes_whole(vault, unhurried):
    config.save({"accounts": [{"label": "a", "email": ANN}, {"label": "b", "email": ANN.lower()}]})
    vault.update({f"gmail:{ANN}": "x", f"gmail:{ANN.lower()}": "y"})
    setup = setup_page.Setup([])  # both share one card, whose button names only the last
    disconnect(setup, "gmail", ANN.lower())
    assert not vault and not config.load()["accounts"]


@pytest.mark.parametrize("state, named", [("added", True), ("old", False), ("none", False)])
def test_an_app_is_only_advised_when_it_works(vault, monkeypatch, capsys, state, named):
    monkeypatch.setattr(launcher, "state", lambda: state)
    monkeypatch.setattr(setup_page.webbrowser, "open", lambda url: True)
    monkeypatch.setattr(setup_page.Server, "serve_forever", lambda self: None)  # as if Done was clicked
    setup_page.run([])
    end = capsys.readouterr().out.splitlines()[-1]
    assert ("Open Mini Terminal to start." in end, "To start, type: " in end) == (named, not named)
    assert ("open Mini Terminal" in words(setup_page.Setup([]).goodbye())) == named
