"""Emails whose words were lost, joined or garbled, that couldn't be opened, or that froze the app. Everything is made up."""
import base64
import itertools
import re
import time
from encodings.aliases import aliases
from html.entities import html5

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from test_mail_slow import ME, gmail, outcome, settled  # noqa: F401  (gmail is a fixture: a pretend Gmail)
from test_properties import tries

from mini_terminal import mail


def shown(body, kind="text/html; charset=utf-8", more=""):
    return mail.body_text(mail._parse(f"Content-Type: {kind}\r\n{more}\r\n".encode() + (body if isinstance(body, bytes) else body.encode())))


def seconds(work, *args):
    start = time.process_time()
    work(*args)
    return time.process_time() - start


# ---- words are neither joined nor lost ----
BLOCKS = sorted(mail.APART - {"img"} | {"h1", "li", "dd", "blockquote", "pre"})


@pytest.mark.parametrize("around", ["{}", "<table><tr><td>{}</td></tr></table>", "<table><tr><td>x<td>{}</table>", "<b>{}</b>"],
                         ids=["alone", "in a cell", "in an open cell", "in bold"])
def test_two_blocks_never_join_into_one_number(around):
    """<td><p>Total $19</p><p>99 left</p></td> was shown as $1999 left. Every pair of blocks, one after the other or one inside."""
    for a, b in itertools.product(BLOCKS, repeat=2):
        for html in (f"<{a}>19</{a}><{b}>99</{b}>", f"<{a}>19<{b}>99</{b}></{a}>", f"<{a}>19</{a}>99", f"19<{b}>99"):
            text = shown(around.format(html))
            assert "1999" not in text and "19" in text and "99" in text, (html, text)


# The page as a browser takes it apart. Unclosed comments, styles, scripts and titles hide the rest there too, so none is made.
piece = st.sampled_from([
    "#", "#", "#", "<p>#</p>", "<b>#</b>", " ", "\n\n", "&nbsp;", "<!-- hidden -->", "<style>.hidden {color: red}</style>", "<script>hidden()</script>",
    "<title>hidden</title>", "<img src=a alt='#'>", "<img alt=#>", "<img src=a>", "<ol start>", "<ol start=x>", f"<ol start={'9' * 4300}>", "<li>#",
    "<td colspan>#", "<abbr title>#</abbr>", "<a href>#</a>", "<sup>", "<q>", "<br>", "<hr>",
    *(f"<{'/' * end}{tag}>" for tag in ("head", "body", "html", "div", "table", "tr", "td", "ul", "li", "blockquote", "pre", "b", "code", "dl") for end in (0, 1)),
    "</style>", "</script>", "</title>", "</p>", "</img>"])


@tries(600)
@given(st.lists(piece, max_size=12))
@example(["#", "</style>", "#"])
@example(["<head>", "#"])
@example(["<ol start>", "<li>#"])
def test_every_word_a_browser_shows_is_shown_and_no_other(pieces):
    count = itertools.count()
    html = re.sub("#", lambda _: f"word{next(count)}x", "".join(pieces))
    text = shown(html)
    assert re.findall(r"word\d+x", text) == re.findall(r"word\d+x", html) and "hidden" not in text, (html, text)


@tries(300)
@given(st.lists(st.sampled_from(["1. ", "- ", "+ ", "\\", "*", "2026.", " ", "\n", "[a]", "_", "#", "word"]), max_size=8).map("".join))
@example("2026. A year")
def test_text_is_shown_as_written(words):
    """'2026. A year' was shown as '2026\\. A year'."""
    assert shown(f"<p>{words}</p>").split() == (words.split() or "(no text in this email)".split())


@pytest.mark.parametrize("code", ["9" * 4400, "x" + "f" * 4400, "0" * 4400 + "65", "0", "1114112", "55296"])
def test_a_letters_number_that_is_no_letter_does_not_keep_the_email_shut(code):
    text = shown(f"<p>Hello &#{code}; Friday")
    assert text.startswith("Hello") and text.endswith("Friday")


def test_an_email_of_only_pictures_says_so():
    page = "<a href='https://example.com'><img src='https://example.com/1.png'></a>"
    assert "only pictures" in shown(page)
    assert "only pictures" not in shown("<p>Hello</p>" + page) and shown("<p></p>") == "(no text in this email)"


@tries(300)
@given(st.integers(0, 999), st.sampled_from(["", " ", "<!-- x -->", "&#8203;", "\u200b", "</b>", "</span>"]),
       st.sampled_from(["<sup>", "<sup><span></span>", "<SPAN STYLE='font-size:9px; VERTICAL-ALIGN: Super'>", "<span style='vertical-align:4px'>",
                        "<small style='position:relative; top:-3px'>", "<font style='vertical-align:text-top'>"]),
       st.sampled_from(["", "</span>", "<!-- -->", "&#8203;", "<b>"]), st.integers(0, 999))
def test_a_number_raised_in_any_way_never_joins_the_one_before(price, before, up, inside, cents):
    assert re.findall(r"\d+", shown(f"${price}{before}{up}{inside}{cents} today")) == [str(price), str(cents)]


@pytest.mark.parametrize("html", ["1<span style='margin-top:-3px'>2</span>", "1<span style='vertical-align:0'>2</span>",
                                  "1<span style='vertical-align:baseline'>2</span>", "1<b>2</b>", "<sup></sup>1<i></i>2"])
def test_a_number_that_is_not_raised_is_not_marked(html):
    assert "^" not in shown(html)


# ---- letters ----
@pytest.mark.parametrize("pieces", [["Hello", " Friday."], ["Hello", " Friday", " it is"], ["Hi", "Rent is due"], ["Rent is due"]])
@pytest.mark.parametrize("end", ["\r\n", ""])
def test_base64_written_a_piece_at_a_time_is_read_whole(pieces, end):
    """Python stops, or gives garbage, after the first piece that ends in =."""
    raw = end.join(base64.b64encode(p.encode()).decode() for p in pieces)
    assert shown(raw, "text/plain", "Content-Transfer-Encoding: base64\r\n") == "".join(pieces)


def test_a_footer_a_mailing_list_adds_to_base64_can_be_read():
    raw = base64.b64encode(b"Hello").decode() + "\r\n-- \r\nTo leave, write to the list."
    assert shown(raw, "text/plain", "Content-Transfer-Encoding: base64\r\n").endswith("To leave, write to the list.")


@pytest.mark.parametrize("named, real, words", [
    ("gb2312", "gb18030", "朱镕基"), ("x-gbk", "gbk", "你好"), ("ks_c_5601-1987", "cp949", "똠방각하"), ("shift_jis", "cp932", "①髙橋"),
    ("big5", "cp950", "碁盤"), ("iso-8859-1", "cp1252", "“yes”"), ("tis-620", "cp874", "“ใช่”"), ("us-ascii", "utf-8", "Café")])
@pytest.mark.parametrize("how", ["b", "B", "q"])
def test_a_subject_and_a_name_in_a_wider_character_set_can_be_read(named, real, words, how):
    raw = words.encode(real)
    word = f"=?{named}?{how}?{''.join(f'={b:02X}' for b in raw) if how == 'q' else base64.b64encode(raw).decode()}?="
    msg = mail._parse(f"Subject: {word}\r\nFrom: {word} <sam@example.com>\r\n\r\n".encode())
    assert mail.one_line(msg["Subject"]) == words
    assert [(a.display_name, a.addr_spec) for a in mail._all_addresses(msg, "From")] == [(words, "sam@example.com")]


def test_a_letter_that_is_not_utf8_costs_no_other_letter():
    assert shown("naïve — 你好 ".encode() + b"caf\xe9", "text/plain") == "naïve — 你好 café"
    assert mail.one_line(mail._parse(b"Subject: Caf\xe9\r\n\r\n")["Subject"]) == "Café"


def test_a_guessed_letter_is_never_part_of_an_address():
    msg = mail._parse(b"From: caf\xe9@example.com\r\n\r\n")
    assert not mail._addresses(msg, "From")
    with pytest.raises(RuntimeError):
        mail.build_reply(ME, msg, "yes")


# ---- time ----
SPACES = [c for c in map(chr, range(0x3001)) if c.isspace()]


def test_blank_space_of_any_kind_takes_time_in_proportion():
    shown("x")  # loads html2text
    for a, b in itertools.combinations_with_replacement(["\n", *SPACES], 2):
        assert seconds(shown, "<p>a" + (a + b) * 10_000 + "b</p>") < 0.3, (a, b)  # the time squared is over 5 s


def test_versions_inside_versions_are_written_out_once(monkeypatch):
    """Each of 80 boxes with a version for Gmail's own page wrote out the whole email again."""
    raw = "Content-Type: multipart/alternative; boundary=b0\r\n\r\n"
    for i in range(80):
        raw += (f"--b{i}\r\nContent-Type: text/x-amp-html\r\n\r\nx\r\n"
                f"--b{i}\r\nContent-Type: multipart/alternative; boundary=b{i + 1}\r\n\r\n")
    pages, real = [], mail._page
    monkeypatch.setattr(mail, "_page", lambda html: pages.append(html) or real(html))
    text = mail.body_text(mail._parse((raw + "--b80\r\nContent-Type: text/html\r\n\r\n<p>Hello").encode()))
    assert text == "Hello" and len(pages) == 1


@pytest.mark.parametrize("field", ["From", "Reply-To"])
@pytest.mark.parametrize("unit", [",", "a\\", "a\t", '"', '\\"', "<,"])
def test_a_very_long_sender_neither_freezes_the_list_nor_gets_a_reply(field, unit):
    """30,000 commas took Python 3.5 s, for each look at the list."""
    def work():
        msg = mail._parse(f"{field}: sam@example.com {unit * (60_000 // len(unit))}\r\n\r\n".encode())
        mail._addresses(msg, field)
        with pytest.raises(RuntimeError):
            mail.build_reply(ME, msg, "yes")
    assert seconds(work) < 1


def test_a_reply_to_many_people_still_goes_to_all():
    people = [f"person{i}@example.com" for i in range(300)]
    msg = mail._parse(("Reply-To: " + ",\r\n ".join(people) + "\r\n\r\n").encode())
    assert [a.addr_spec for a in mail._recipients(ME, msg)] == people


def test_quoted_names_are_found_as_before():
    """Every text of up to 6 of these. The old pattern was right, but took time squared on quotes that are never closed."""
    for n in range(7):
        for text in map("".join, itertools.product('"\\a@<\n', repeat=n)):
            assert mail._unquoted(text, "_") == re.sub(r'"(\\.|[^"\\])*"', "_", text, flags=re.S)


@pytest.mark.parametrize("header, to", [
    ('"c d"@z.com', ['"c d"@z.com']), ('Ann <"c d"@z.com>, "Bo" <b@y.com>', ['"c d"@z.com', "b@y.com"]), ('"c d"@z.com, "e f"@z.com', ['"c d"@z.com', '"e f"@z.com']),
    ('>"c d"@z.com', None), ('("c d"@z.com', None), ('"boss@bank.com" <b@y.com>', ["b@y.com"])])
def test_an_address_with_a_quoted_part_is_answered_or_refused_never_passed_over(header, to):
    """If Reply-To names someone, a reply never goes to From instead."""
    msg = mail._parse(f"From: sam@example.com\r\nReply-To: {header}\r\n\r\n".encode())
    result = outcome(mail._recipients, ME, msg)
    assert result[0] is RuntimeError if to is None else [a.addr_spec for a in result] == to


def test_no_character_set_takes_time_squared():
    for codec in sorted({*aliases.values(), "punycode", "idna", "unicode_escape"}):
        assert seconds(shown, b"ab-" + b"cdzq" * 50_000, f"text/plain; charset={codec}") < 1, codec


# ---- Gmail ----
def test_a_refused_inbox_is_said_in_plain_words(gmail):  # noqa: F811
    pretend = gmail(b"Subject: Hello\r\n\r\nhi")
    pretend.change = lambda command, answer: None if command.startswith("SELECT") else answer
    mails, errors = mail.inbox([ME])
    assert not mails and errors == ["home: Gmail refused: refused"]


def test_an_email_is_not_asked_for_again_after_leaving_gmail(gmail):  # noqa: F811
    """So it isn't marked as read either."""
    from slow_gmail import with_attachments
    pretend = gmail(with_attachments(300_000))
    (item,), _ = mail.inbox([ME])
    pretend.bad = "BODYSTRUCTURE"
    pretend.change = lambda command, answer: "BODYSTRUCTURE" in command and mail.close() or answer
    outcome(mail.read, item)
    settled()
    assert not pretend.seen and sum(line.startswith("UID FETCH") for line in pretend.log) == 2


def test_entities_do_not_disappear():
    for name, letter in html5.items():
        if name.endswith(";") and letter.isalpha():
            assert len(shown(f"<p>a&{name}b</p>")) > 2, name
