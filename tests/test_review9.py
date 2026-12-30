"""Bugs found on 2026-12-30 in the weather, calendar, settings, sign-in and name search, with a property for each kind.

Everything is fake: no service, account, Keychain or browser is used.
"""
import json
import os
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import httpx
import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from test_free import at, la, page  # noqa: F401  la is a fixture
from test_properties import local_zone, tries
from test_regressions import cities, mt, new_mac
from test_speed import event, ics

from mini_terminal import cal, chat, config, mail, weather
from mini_terminal.dm import Chat

# ---- weather ----
HERE = {"name": "Here", "lat": 1, "lon": 2}
FORECAST = {"current": {"temperature_2m": 60.1, "apparent_temperature": 59, "weather_code": 1},
            "hourly": {"time": ["2026-12-30T09:00"], "temperature_2m": [60], "precipitation_probability": [5],
                       "weather_code": [1], "wind_speed_10m": [3]}}
HITS = {"results": [{"name": "Here", "latitude": 1, "longitude": 2, "country": "France", "population": 5, "id": 7}]}


def places(value):
    """Every place in a JSON value, as the keys that lead to it."""
    inside = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    return [()] + [(key, *rest) for key, item in inside for rest in places(item)]


def put(value, where, new):
    if not where:
        return new
    copy = value.copy()
    copy[where[0]] = put(value[where[0]], where[1:], new)
    return copy


def answering(body):
    return patch.object(httpx, "get", lambda url, **k: httpx.Response(200, content=body, request=httpx.Request("GET", url)))


def plain_words(ask):
    """What it gives, or None if it says in words for the user that the service is at fault."""
    try:
        return ask()
    except RuntimeError as e:
        assert "weather service" in str(e) or "Couldn't find a city" in str(e)


@pytest.mark.parametrize("new", [None, "x", [], {}, [1], True, 500, float("inf"), float("nan"), -1])
def test_a_strange_answer_from_the_weather_service_is_explained(new):
    """Exhaustive: every place in an answer, with each of these in it. A city that is found can always be saved."""
    for where in places(FORECAST):
        with answering(json.dumps(put(FORECAST, where, new))):
            plain_words(lambda: weather.forecast(HERE))
    for where in places(HITS):
        with new_mac(), answering(json.dumps(put(HITS, where, new))):
            if found := plain_words(lambda: weather.find_city("Here")):
                config.set_city(found)
                assert config.load()["city"]["name"] == found["name"]
                assert abs(found["lat"]) <= 90 and abs(found["lon"]) <= 180


@pytest.mark.parametrize("body", [b"", b"<html>Sign in to the Wi-Fi", b"\xff\xfe\x00", b"[" * 100_000, b"{"])
def test_an_answer_that_is_no_json_is_explained(body):
    with answering(body):
        assert plain_words(lambda: weather.forecast(HERE)) is None and plain_words(lambda: weather.find_city("Here")) is None


words = st.sampled_from(["Springfield", "Ohio", "Saba", "Bonaire, Saint Eustatius and Saba", "Québec", "Clark County", "D.C.", "OR", None])


@tries(300)
@given(st.lists(st.tuples(st.sampled_from(["Springfield", "Springfield, Ohio", "Springfield Lakes"]), words, words,
                          st.sampled_from([0, 10, 9000])), min_size=1, max_size=5))
@example([("Springfield", None, None, 10), ("Springfield", None, "Ohio", 10)])
def test_every_place_offered_can_be_typed_as_offered(hits):
    """"Be more exact, like: city X" must not be followed by a refusal of X."""
    with cities(*({"name": n, "admin2": b, "admin1": a, "population": p} for n, b, a, p in hits)):
        for offered in weather.find_cities("Springfield"):
            for typed in (offered["name"], offered["name"].upper()):
                assert weather.find_city(typed)["name"] == offered["name"]


@pytest.mark.parametrize("typed, found", [
    ("Paris, Ile-de-France, France", 0), ("Paris, île-de-france", 0), ("London, England, UK", 1), ("London, England, U.K.", 1),
    ("London, ON", 2), ("London, ON, Canada", 2), ("Somerset, Los Angeles, CA", 3), ("Somerset, Los Angeles County, CA, U.S.A.", 3),
    ("Washington, D.C.", 4), ("Washington,", 4), ("Paris, , France", 0)])
def test_ordinary_ways_to_write_a_place_are_understood(typed, found):
    hits = [("Paris", None, "Île-de-France", "France"), ("London", None, "England", "United Kingdom"),
            ("London", None, "Ontario", "Canada"), ("Somerset", "Los Angeles County", "California", "United States"),
            ("Washington", None, "District of Columbia", "United States")]
    hits = [dict(zip(("name", "admin2", "admin1", "country"), h), latitude=i) for i, h in enumerate(hits)]
    with cities(*(h for h in hits if h["name"] == typed.partition(",")[0])):
        assert weather.find_city(typed)["lat"] == found


# ---- calendar ----
@pytest.mark.parametrize("show, days", [(cal.agenda, 2), (cal.week, 7)])
def test_a_day_is_called_empty_only_if_every_calendar_was_read(la, monkeypatch, show, days):  # noqa: F811
    look = lambda *files: page(monkeypatch, *files, now=date(2026, 12, 26), show=show)  # noqa: E731
    down = RuntimeError("couldn't reach the calendar")
    assert look(ics()).count("Nothing scheduled") == days
    broken = ics(event("DTSTART:rubbish"))
    for files in ((ics(), down), (broken,), (broken, down)):
        shown = look(*files)
        assert "Nothing scheduled" not in shown and shown.count("Nothing in what could be read") == days
    for files in ((down,), (down, down)):
        shown = look(*files)
        assert shown.count("! c") == len(files) and "aren't known" in shown and "Nothing" not in shown and "Today" not in shown


@tries(150)
@given(st.sampled_from([("America/Los_Angeles", date(2026, 11, 1)), ("Europe/London", date(2026, 10, 25)),
                        ("America/Los_Angeles", date(2026, 3, 8)), ("Asia/Tokyo", date(2026, 3, 8))]),
       st.lists(st.integers(0, 22 * 60), unique=True, max_size=6))
@example(("America/Los_Angeles", date(2026, 11, 1)), [105, 135])
def test_events_are_listed_in_the_order_they_happen(where, minutes):
    """Also in the hour that comes twice, where 1:45 can come before 1:15."""
    zone, day = where
    with local_zone(zone):
        midnight = datetime.combine(day, datetime.min.time()).astimezone().astimezone(timezone.utc)
        starts = [midnight + timedelta(minutes=m) for m in minutes]
        file = ics(*(at(f"{s:%Y%m%dT%H%M%SZ}", f"{s + timedelta(minutes=5):%Y%m%dT%H%M%SZ}", uid=f"e{m}", title=f"Event {m}.")
                     for s, m in zip(starts, minutes)))
        spans, _ = cal.read_spans(file, day, 1)
        shown = cal.render(cal._rows(spans, "c", day, 1), [], day, 1)
    assert [int(line.split("Event ")[1].split(".")[0]) for line in shown.split("\n") if "Event" in line] == sorted(minutes)


# ---- settings ----
@pytest.mark.skipif(os.geteuid() == 0, reason="nothing is closed to the administrator")
@pytest.mark.parametrize("mode", [0o000, 0o600])
def test_settings_that_cannot_be_reached_are_never_called_empty(mode):
    """The user would see "No accounts yet", as if everything were lost."""
    with new_mac() as vault:
        config.connect("gmail", {"label": "home", "email": "me@example.com"}, "a" * 16)
        folder = config.path().parent
        folder.chmod(mode)
        try:
            with pytest.raises(RuntimeError, match="can't be opened"):
                config.load()
            assert "can't be opened" in mt("status")[0]
        finally:
            folder.chmod(0o700)
        assert config.load()["accounts"] and vault


def test_settings_that_were_never_made_are_empty():
    with new_mac():
        assert config.load() == {"city": None, "accounts": [], "calendars": []}


# ---- mt add-gmail ----
@pytest.mark.parametrize("problem", [OSError(8, "nodename nor servname provided"), TimeoutError("timed out"),
                                     mail.imaplib.IMAP4.abort("socket error: EOF"), mail.imaplib.IMAP4.error(b"[AUTH] SECRET"),
                                     UnicodeEncodeError("ascii", "SECRET", 0, 6, "ordinal not in range"), ValueError("SECRET")])
def test_add_gmail_says_what_went_wrong_in_plain_words_without_the_password(problem):
    with new_mac() as vault, patch.object(mail, "check_login", side_effect=problem):
        said, worked = mt("add-gmail", typed=["me@example.com", "x"], hidden="SECRET")
        assert not worked and not vault and "Nothing was saved" in said
        assert not any(word in said for word in ("SECRET", "nodename", "Errno", "ordinal", "socket"))
        offline = isinstance(problem, OSError | mail.imaplib.IMAP4.abort)
        assert offline == ("Couldn't reach Google" in said) != ("didn't accept" in said)


# ---- choosing a chat by name ----
names = st.sampled_from(["", " ", "\u3164", "\u2800\ufe0f", "Sam Lee", "Sam (Work)", "Noah", "No Name", "(no name)", "Ñame", "- Al -"])


@tries(500)
@given(st.lists(st.tuples(names, st.sampled_from([True, False, None])), max_size=5),
       st.sampled_from(["no", "name", "n", "(", "(no", "-", "'no'", "\"(\"", "sam", "noah", "no name", ")", "\u3164", "''"]))
def test_a_chat_opens_by_itself_only_for_letters_that_are_really_in_its_name(those, typed):
    """`dm no`, on the way to `dm noah`, opened a friend whose name is empty, as that is shown as (no name)."""
    chats = [Chat(str(i), name, group=group) for i, (name, group) in enumerate(those)]
    found, sure = chat.meant(chats, typed)
    letters = chat.fold(typed.strip("'\""))
    exact = [c for c in chats if chat.fold(chat.chat_name(c)) in (letters, chat.fold(typed))]
    assert all(letters in chat.fold(c.name) for c in found if c not in exact)
    if sure and not exact:
        assert any(x.isalnum() for x in letters) and found[0].group is False


def test_a_chat_without_a_name_does_not_stop_the_search_for_another():
    assert chat.meant([Chat("1", "", group=False)], "no") == ([], False)
