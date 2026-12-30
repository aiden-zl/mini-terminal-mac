"""Ways Instagram may lay out an open chat that nobody has seen on the real page. Whatever it does, someone else's message must
never count as the user's, nothing may be left out unmentioned, and "sent" must be true. Made-up pages only."""
import pytest
from hypothesis import given
from hypothesis import strategies as st
from test_instagram import SAM, give_up_after, needs_chrome, settle, shared, site, start  # noqa: F401  (fixtures)
from test_properties import tries

from mini_terminal import instagram
from mini_terminal.dm import Message, NotSent, Unconfirmed

pytestmark = needs_chrome
NAMES = {"me.myself": "Me Myself", "ana.r": "Ana", "bo_99": "Bo"}
# Draws one chat from a list of descriptions, in a chat as wide as the fixture's.
BUILD = """specs => {
  const pane = document.querySelector('.pane'); pane.replaceChildren();
  for (const m of specs) {
    if (m.between === 'date') add(add(pane, 'div'), 'span', {dir: 'auto'}, 'Mon 5:02 PM');
    if (m.between === 'notice') add(add(pane, 'div'), 'span', {dir: 'auto'}, m.id + ' changed the theme at 5:02 PM');
    if (m.between === 'plain notice') add(pane, 'div', {}, m.id + ' missed a call');
    if (m.between === 'grouped call') add(add(pane, 'div', {role: 'group', tabindex: -1}), 'div', {}, m.id + ' started a call');
    if (m.between === 'blank') add(pane, 'div', {role: 'group', tabindex: -1, style: 'height: 60px'});
    const mine = m.who === 'me.myself', row = add(pane, 'div', {role: 'group', tabindex: -1, class: 'message' + (mine ? ' mine' : '')});
    if (m.above === 'name' && !mine) add(row, 'span', {dir: 'auto'}, m.name);
    if (m.above === 'edited') add(row, 'span', {dir: 'auto'}, 'Edited');
    if (m.above === 'reply') { add(row, 'span', {dir: 'auto'}, (mine ? 'You' : m.name) + ' replied to someone'); add(row, 'div', {dir: 'auto'}, 'a quoted line'); }
    if (m.above === 'quote') add(add(row, 'div', {role: 'button'}), 'span', {dir: 'auto'}, 'a quoted line');
    const line = add(row, 'div', {class: 'line'}), style = {'': '', wide: 'width: 100%', most: 'width: 70%'}[m.width];
    if (!mine) add(add(line, 'a', m.picture ? {href: '/x', 'aria-label': 'Open the profile page of ' + m.who} : {href: '/x'}), 'img', {alt: ''});
    const article = () => add(add(line, 'div', {role: 'article', style}), 'div', {role: 'none'});
    const cell = article(), photo = up => add(up, 'img', {alt: 'Photo', width: 90, height: 60});
    if (!['photo', 'album', 'drawn'].includes(m.kind)) add(add(cell, 'span', {dir: 'auto'}), 'div', {dir: 'auto', class: 'text'}, m.id);
    if (m.kind === 'preview') { add(cell, 'div', {dir: 'auto'}, 'Why diets fail'); add(cell, 'div', {}, 'example.com'); }
    if (['photo', 'captioned', 'album'].includes(m.kind)) photo(cell);
    if (m.kind === 'album') { photo(article()); add(add(article(), 'span', {dir: 'auto'}), 'div', {}, m.id); }
    if (m.kind === 'plain text') { cell.replaceChildren(); add(cell, 'div', {}, m.id); }
    if (m.kind === 'drawn') cell.append(document.createElementNS('http://www.w3.org/2000/svg', 'svg'));
    if (m.reaction) add(add(row, 'div', {role: 'button', 'aria-label': 'See who reacted'}), 'span', {dir: 'auto'}, '❤️ 2');
    if (m.label) add(add(line, 'div', {role: 'group', 'aria-label': 'Message actions', style: 'opacity: 0'}),
                     'div', {role: 'button', 'aria-label': 'React to message from ' + m.who});
  }
}"""
KINDS = ["text", "photo", "captioned", "album", "preview", "plain text", "drawn"]
message = st.fixed_dictionaries({
    "who": st.sampled_from(list(NAMES)), "width": st.sampled_from(["", "wide", "most"]), "kind": st.sampled_from(KINDS),
    "above": st.sampled_from(["", "name", "edited", "reply", "quote"]), "picture": st.booleans(), "reaction": st.booleans(),
    "label": st.booleans(), "between": st.sampled_from(["", "date", "notice", "plain notice", "grouped call", "blank"])})


@pytest.fixture
def club(start):  # noqa: F811
    ig = start()
    ig.open_chat(ig.chats()[1])
    return ig


def test_every_message_is_shown_with_its_own_sender_whatever_the_layout(club):
    @tries(250)
    @given(st.lists(message, min_size=1, max_size=5))
    def check(made):
        made = [{**m, "id": f"words{n}", "name": NAMES[m["who"]]} for n, m in enumerate(made)]
        club._page.evaluate(BUILD, made)
        found, when = club._messages(club._look()), ""
        for m in made:
            if m["between"] == "date":
                when = "Mon 5:02 PM"
            elif m["between"] and not (m["between"] == "blank" and m is made[0]):
                note = found.pop(0)
                assert (note.sender, note.mine) == ("Instagram", False)
                assert ("out of view" if m["between"] == "blank" else m["id"]) in note.text
            got, mine = found.pop(0), m["who"] == "me.myself"
            assert got.when == when
            assert got.mine <= mine and got.mine == (got.sender == "You")
            fills = m["width"] == "wide" or (m["kind"], m["width"]) == ("album", "most")  # three of those side by side
            # Known by its place if that is clear, by its username if it has one, and never by a guess.
            assert got.mine == (mine and (m["label"] or not fills))
            assert got.mine or got.sender in ((m["who"], m["name"]) if m["label"] else (m["name"], "Someone"))
            assert (m["id"] in got.text) == (m["kind"] not in ("photo", "drawn")) and "a quoted line" not in got.text
            assert ("see it on Instagram" in got.text) == (m["kind"] not in ("text", "plain text"))
        assert not found
    check()


# ---- sending ----
def sent(ig, text):
    """Sends, and gives what was said of it: nothing if it was called sent."""
    try:
        ig.send(ig._open[0], text)
    except (NotSent, Unconfirmed) as e:
        return e


@pytest.fixture
def sam(start):  # noqa: F811
    def go(mode="", timeout=3):
        ig = start(mode)
        ig.open_chat(ig.chats()[0])
        give_up_after(ig, timeout)
        return ig
    return go


@pytest.mark.parametrize("mode", ["direct", "editor", ""])
def test_a_message_as_wide_as_the_chat_is_confirmed(sam, site, mode):  # noqa: F811
    ig, text = sam(mode), "a long story " * 30
    assert sent(ig, text) is None and sent(ig, "❤️ ok") is None
    assert len(site.attempts) == 2 and [m.mine for m in ig.messages()[-2:]] == [True, True]


AFTER_ENTER = "() => new MutationObserver((_, w) => { w.disconnect(); const row = [...document.querySelectorAll('.message')].pop(); %s })" \
              ".observe(document.querySelector('.pane'), {childList: true})"
PREVIEW = "for (const t of ['Why diets fail', 'example.com']) add(row.querySelector('[role=none]'), 'div', {dir: 'auto'}, t);"


@pytest.mark.parametrize("js, text, arrived", [
    (PREVIEW, "https://example.com/a", True),
    (PREVIEW, "ok", False),
    (PREVIEW + "add(row.querySelector('[role=none]'), 'div', {dir: 'auto'}, 'Failed to send');", "https://example.com/a", False),
    ("add(row, 'img', {alt: 'Failed to send'});", "ok", False),
    ("add(document.querySelector('.pane'), 'span', {dir: 'auto'}, 'Failed to send'); arrive('101', 'Sam Lee', 'hi');", "ok", False),
    ("add(document.querySelector('.pane'), 'div', {}, 'Failed to send'); arrive('101', 'Sam Lee', 'hi');", "ok", False),
    ("row.remove(); message(document.querySelector('.pane'), ['Sam Lee sent', 'ok']).querySelector('[role=article]').style.width = '100%';", "ok", False),
    ("row.querySelector('[class=text]').textContent = '\u2764';", "\u2764\ufe0f", True)],
    ids=["preview", "other words in it", "failed inside", "failed as a picture", "failed below, then an answer", "the same, plainly",
         "an equal one from a friend, as wide as the chat", "an emoji drawn without its mark"])
def test_sent_is_said_only_of_this_very_message(sam, site, js, text, arrived):  # noqa: F811
    ig = sam()
    ig._page.evaluate(AFTER_ENTER % js)
    assert (sent(ig, text) is None) == arrived and site.attempts == [f"101:{text}"]


def test_an_equal_message_that_was_out_of_view_does_not_confirm(sam, site):  # noqa: F811
    """The user scrolled up in Chrome, so the newest message was not drawn. It is once the site scrolls down."""
    ig = sam("vanish", 1)
    ig._page.evaluate("""() => { const row = message(document.querySelector('.pane'), ['You sent', 'ok']), kept = [...row.childNodes];
        row.replaceChildren(); document.querySelector('[role=textbox]').addEventListener('keydown', () => setTimeout(() => row.append(...kept), 100)); }""")
    assert "out of view" in ig.messages()[-1].text
    assert isinstance(sent(ig, "ok"), Unconfirmed) and ig.messages()[-1] == Message("You", "ok", True, "Yesterday 5:02 PM")


def test_nothing_is_typed_while_the_newest_messages_are_far_below(sam, site):  # noqa: F811
    ig = sam()
    ig._page.evaluate("""() => { for (let i = 0; i < 60; i++) arrive('101', 'Sam Lee', 'line ' + i);
        document.querySelector('.area').scrollTop = -900; }""")
    error = sent(ig, "hello")
    assert isinstance(error, NotSent) and "older messages" in str(error) and ig._look()["composers"] == [""]
    ig._page.evaluate("document.querySelector('.area').scrollTop = -20")
    assert sent(ig, "hello") is None and site.attempts == ["101:hello"]


@pytest.mark.parametrize("typed", ["and one more", "hello and one more"])
def test_words_typed_in_chrome_after_an_enter_that_did_nothing_are_kept(sam, typed):
    ig = sam("swallow", 1)
    ig._page.evaluate("t => document.querySelector('[role=textbox]').addEventListener('keydown', e => "
                      "setTimeout(() => { e.target.textContent = t; }, 100))", typed)
    error = sent(ig, "hello")
    assert isinstance(error, Unconfirmed) and "/show" in str(error) and ig._look()["composers"] == [typed]


# ---- opening ----
def test_a_chat_with_one_person_opens_and_reads(sam, site):  # noqa: F811
    ig = sam("direct")
    assert [m.sender for m in ig.messages()] == ["Sam Lee", "You", "You", "Sam Lee"] and ig._in_chat()
    assert sent(ig, "hello") is None and site.attempts == ["101:hello"]
    ig._page.evaluate("document.querySelector('main a span').textContent = 'Someone Else'")
    assert isinstance(sent(ig, "hello"), NotSent) and len(site.attempts) == 1


@pytest.mark.parametrize("before, why", [
    ("mode = 'direct-nameless'", "messages didn't appear"),
    ("const real = open_; open_ = (...a) => { real(...a); document.querySelector('.area').style.overflowY = 'visible'; }", "found no messages"),
    ("const real = open_; open_ = (...a) => { real(...a); document.body.append(document.querySelector('.area').cloneNode(true)); }", "found no messages"),
    ("const real = open_; open_ = (...a) => { real(...a); document.querySelector('main h2').remove(); }", "found no name"),
    ("const real = open_; open_ = (...a) => { real(...a); const p = document.querySelector('.pane'); p.style.cssText = 'display: flex; flex-direction: column-reverse'; }", "out of order"),
    ("const real = open_; open_ = (...a) => { real(...a); const g = document.querySelector('.message'); g.replaceWith(g.querySelector('[role=article]')); }", "without a clear sender"),
    ("const real = message; message = (p, m) => { const r = real(p, m), l = r.querySelector('[aria-label^=React]'); if (l) add(l.parentNode, 'div', {'aria-label': 'React to message from zoe'}); return r; }",
     "without a clear sender")],
    ids=["one person, no name", "no scrolling box", "two chats at once", "no name", "newest first", "a message in no group", "two people in one message"])
def test_what_cannot_be_read_safely_is_refused_and_nothing_is_sent(start, site, before, why):  # noqa: F811
    ig = start()
    chat = ig.chats()[0]
    ig._page.add_script_tag(content=before.replace("const real = ", "var real = "))
    give_up_after(ig, 1)
    with pytest.raises(RuntimeError, match=why):
        ig.open_chat(chat)
    with pytest.raises(NotSent):
        ig.send(chat, "hello")
    assert site.attempts == []


def test_another_chats_messages_are_not_shown_while_the_new_ones_load(start):  # noqa: F811
    ig = start()
    sam_, club_, _ = ig.chats()
    ig.open_chat(sam_)
    ig._page.add_script_tag(content="""var real = open_; open_ = (id, name) => {
        const old = document.querySelector('.pane').cloneNode(true); real(id, name);
        const pane = document.querySelector('.pane'); pane.replaceWith(old); setTimeout(() => old.replaceWith(pane), 700); }""")
    assert ig.open_chat(club_) == [Message("Ana", "chapter 3")]


def test_what_the_site_says_last_is_shown_but_not_the_state_of_a_message(sam):
    ig = sam()
    for text, shown in (("Sam Lee named the group Trip", True), ("Sam Lee started a call", True), ("Seen by Sam Lee", False),
                        ("Delivered", False), ("Sent 5m ago", False), ("Sam Lee is typing…", False), ("Sent a gift to Bo", True)):
        ig._page.evaluate("t => { document.querySelector('.area > div > span').textContent = t; }", text)
        assert (ig.messages()[-1].text == text) == shown, text


def test_a_refused_page_after_enter_is_not_loaded_again(sam, monkeypatch):
    ig = sam("swallow", 1)
    monkeypatch.setattr(ig, "_look_refused", lambda: (_ for _ in ()).throw(instagram.browser.Refused("Instagram", 429)))
    assert "429" in str(sent(ig, "hello")) and ig._page is None


def test_an_equal_message_from_a_phone_does_not_confirm_one_still_in_the_box(sam):
    ig = sam("swallow", 1)
    ig._page.evaluate("() => document.querySelector('[role=textbox]').addEventListener('keydown', () => setTimeout(() => arrive('101', 'You', 'ok'), 100))")
    assert isinstance(sent(ig, "ok"), Unconfirmed) and ig.messages()[-1].text == "ok" and ig._look()["composers"] == [""]


def test_an_unknown_word_above_a_message_does_not_become_its_senders_name(club):
    club._page.evaluate("arrive('102', 'Ana', 'and 4'); [...document.querySelectorAll('.message')].pop().querySelector('span').textContent = 'Priority'")
    assert [m.sender for m in club.messages()] == ["ana", "ana"]


def test_a_message_on_the_users_side_with_someones_picture_is_refused(club):
    club._page.evaluate("document.querySelector('.message').classList.add('mine')")
    with pytest.raises(RuntimeError, match="without a clear sender"):
        club.messages()


def test_a_name_inside_a_message_is_not_the_chats_name(start, site):  # noqa: F811
    ig = start("direct-nameless")
    chat = ig.chats()[0]
    ig._page.add_script_tag(content="""var real = open_; open_ = (...a) => { real(...a);
        add(document.querySelector('[role=article]'), 'a', {href: '/sam.lee/'}, 'Sam Lee'); }""")
    give_up_after(ig, 1)
    with pytest.raises(RuntimeError, match="didn't appear"):
        ig.open_chat(chat)
