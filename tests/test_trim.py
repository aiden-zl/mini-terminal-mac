"""Two gaps in the tests, found by breaking code while shortening it. Neither is a bug. All fakes."""
import queue

from test_new_email_screen import drive
from textual.widgets import TextArea

from mini_terminal import chat
from mini_terminal.dm import NotSignedIn, StoppedBeforeSend


def test_arrow_keys_move_in_the_email_and_not_in_the_list_behind_it(monkeypatch):
    async def go(d):
        await d.gmail()
        await d.type("email bo")
        box, behind = d.app.screen.query_one(TextArea), d.app.screen_stack[0].query_one("#list")
        box.text = "one\ntwo\nthree"
        box.focus()
        for key, line in (("down", 1), ("down", 2), ("up", 1), ("pagedown", 2), ("pageup", 0)):
            await d.pilot.press(key)
            await d.pilot.pause()
            assert (box.cursor_location[0], behind.highlighted) == (line, 0), key
    drive(monkeypatch, go)


def test_a_message_queued_before_a_login_was_wanted_says_why_it_was_not_sent(monkeypatch):
    class Site:
        def close(self):
            pass

    def refuse(backend):
        raise NotSignedIn("Discord wants a login.")
    monkeypatch.setattr(chat, "load", lambda site: Site())
    heard, sent = queue.Queue(), []
    worker = chat.Worker("discord", heard.put)
    try:
        worker.run(refuse, "first", start=True)
        worker.jobs.put((sent.append, "second", lambda: True, True, 0))  # queued before the refusal was known
        assert heard.get(timeout=5).done == "first"
        second = heard.get(timeout=5)
        assert second.done == "second" and not sent
        assert isinstance(second.error, StoppedBeforeSend) and str(second.error) == "Discord wants a login."
        worker.run(lambda backend: "open", "third", start=True)  # asked for again since, so it is tried
        assert heard.get(timeout=5).result == "open"
    finally:
        worker.stop(5)
