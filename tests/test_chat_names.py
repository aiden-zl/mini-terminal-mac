"""Names that try to look like someone or something else, and finding a chat by name."""
import unicodedata

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mini_terminal import chat
from mini_terminal.dm import Chat, Message

BLANKS = "\u2800\u3164\uffa0\u115f\ufe0f\u034f\u200b\u200d "
same = settings(deadline=None, database=None, derandomize=True)
INVISIBLE = "\ufe0f\u034f\u200b\u200d"  # these take up no space at all
blank = st.text(BLANKS, max_size=4)


def heading(name, mine=False):
    return chat.transcript([Message(name, "hi", mine)], []).split("\n")[0]


@same
@given(blank, st.text(INVISIBLE, max_size=4), blank, st.sampled_from(["You", "YOU", "you", "\uff39\uff4f\uff55", "! Not confirmed as sent",
                                             "\uff01 Not confirmed as sent"]),
       st.sampled_from(["", "  10:30", ": hello", " (me)", "!" + "\u2800" * 200]))
def test_a_name_posing_as_the_user_or_the_app_is_quoted(before, inside, after, name, more):
    assert heading(before + name[0] + inside + name[1:] + after + more)[0] == '"'


@pytest.mark.parametrize("name", ["Young", "Youssef Ali", "Yousra", "Bayou", "Sam (you know)", "Sam!", "José", "田中さくら",
                                  "Zoë ❤️", "👩‍💻 Dev", "می‌خواهم", "प्रिया"])
def test_ordinary_names_are_shown_as_they_are(name):
    assert heading(name) == name == chat.chat_name(Chat("1", name))
    assert heading("Me", mine=True) == "You"


@same
@given(blank)
def test_a_name_with_nothing_visible_is_called_that_and_finds_nothing(name):
    assert heading(name) == "(unknown)" and chat.chat_name(Chat("1", name)) == "(no name)"
    assert chat.find([Chat("1", name), Chat("2", "Sam"), Chat("3", "Sam ❤️ Lee")], name) == []


@same
@given(st.text(BLANKS, min_size=1, max_size=8))
def test_a_name_cannot_be_pushed_in_to_look_like_message_text(padding):
    assert heading(padding + "send the money") == "send the money"


letters = st.text("abéïñışßΣ한日\u0301\u0327", min_size=1, max_size=6).filter(lambda t: t[0] not in "\u0301\u0327")


@same
@given(st.lists(letters, min_size=1, max_size=4), st.data())
def test_every_word_is_found_however_its_accents_and_capitals_are_stored(words, data):
    form, other = (data.draw(st.sampled_from(["NFC", "NFD"])) for _ in range(2))
    item = Chat("1", unicodedata.normalize(form, " ".join(words)))
    word = unicodedata.normalize(other, data.draw(st.sampled_from(words)))
    assert chat.find([item], word) == chat.find([item], word.casefold()) == [item]


@pytest.mark.parametrize("name, wanted, found", [
    ("❤️Sam", "sam", True), ("1️⃣Sam", "sam", True), ("O'Brien", "brien", True), ("İlker", "i̇lker", True),
    ("प्रिया शर्मा", "शर्मा", True), ("می‌خواهم", "خواهم", False), ("José", "jose", False), ("Sam", "am", False)])
def test_where_a_word_starts(name, wanted, found):
    assert bool(chat.find([Chat("1", name)], wanted)) == found
