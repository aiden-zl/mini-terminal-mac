"""Accounts that come late, in the real app with fake accounts."""
import asyncio, threading
from datetime import datetime, timezone
from textual.widgets import Input, OptionList
from mini_terminal import config, mail
from mini_terminal.app import MiniTerminal
from test_app import shown, message

A, B = {"label": "home", "email": "a@example.com"}, {"label": "jobs", "email": "b@example.com"}
def items(acc, n): return [mail.Mail(acc, str(i), f"P{i}", f"{acc['label']}{i}", datetime(2026, 1, 28 - i, tzinfo=timezone.utc)) for i in range(n)]

def drive(monkeypatch, test, late=None, first=30):
    config.save({"accounts": [A, B]})
    gate = threading.Event()
    def one(acc):
        if acc is A or acc["label"] == "home": return items(A, min(first, 27))
        gate.wait(5)
        if late: raise late
        return items(B, 3)
    monkeypatch.setattr(mail, "_list_one", one); monkeypatch.setattr(mail, "PATIENCE", 0)
    async def go():
        app = MiniTerminal()
        async with app.run_test(size=(100, 20)) as pilot:
            async def until(c):
                for _ in range(400):
                    if c(): return
                    await pilot.pause(.01)
                raise AssertionError("took too long")
            async def type(line):
                app.query_one(Input).value = line; await pilot.press("enter"); await pilot.pause()
            await type("open gmail"); await until(app.list_showing)
            await test(app, pilot, type, until, gate)
    asyncio.run(go())

def test_highlight_and_scroll_stay(monkeypatch):
    async def t(app, pilot, type, until, gate):
        box = app.query_one(OptionList)
        assert "Still waiting for jobs" in shown(app, "#status") and box.option_count == 27
        for _ in range(20): await pilot.press("down")
        await pilot.pause(); before = box.highlighted, box.scroll_y
        assert before[1] > 0
        gate.set(); await until(lambda: box.option_count == 30); await pilot.pause()
        assert (box.highlighted, box.scroll_y) == before
        assert "waiting" not in shown(app, "#status") and shown(app, "#title") == "gmail (30)"
        assert "jobs0" in str(box.get_option_at_index(27).prompt) and str(box.get_option_at_index(27).prompt).startswith("28")
    drive(monkeypatch, t)

def test_arrives_while_reading(monkeypatch):
    monkeypatch.setattr(mail, "read", lambda m: message())
    async def t(app, pilot, type, until, gate):
        await type("2"); await until(lambda: app.reading)
        page = shown(app); gate.set(); await until(lambda: len(app.mails) == 30); await pilot.pause()
        assert shown(app) == page and app.reading and not app.list_showing()
        await type("back"); assert app.query_one(OptionList).option_count == 30
    drive(monkeypatch, t)

def test_failure_known_after_reading(monkeypatch):
    monkeypatch.setattr(mail, "read", lambda m: message())
    async def t(app, pilot, type, until, gate):
        await type("2"); await until(lambda: app.reading)
        gate.set(); await until(lambda: "no" in app.inbox_note.split("jobs: ")[-1] and "waiting" not in app.inbox_note)
        await type("back"); assert "! jobs: no" in shown(app, "#status")
    drive(monkeypatch, t, late=RuntimeError("no"))

def test_opening_is_not_overwritten(monkeypatch):
    hold = threading.Event()
    monkeypatch.setattr(mail, "read", lambda m: hold.wait(5) and message())
    async def t(app, pilot, type, until, gate):
        await type("2"); assert shown(app, "#status") == "Opening..."
        gate.set(); await until(lambda: len(app.mails) == 30); await pilot.pause()
        assert shown(app, "#status") == "Opening..."
        hold.set(); await until(lambda: app.reading)
    drive(monkeypatch, t)

def test_choosing_a_person_is_left_alone(monkeypatch):
    async def t(app, pilot, type, until, gate):
        app.mails[0].address = "p1@example.com"; app.mails[1].address = "p2@example.com"
        await type("email p"); assert len(app.contacts) == 2
        gate.set(); await until(lambda: len(app.mails) == 30); await pilot.pause()
        assert app.query_one(OptionList).option_count == 2
        await type("back"); assert app.query_one(OptionList).option_count == 30
    drive(monkeypatch, t)

def test_closing_and_loading_again_drops_the_old_visit(monkeypatch):
    async def t(app, pilot, type, until, gate):
        await type("close"); gate.set(); await pilot.pause(.2)
        assert app.opened is None and not app.list_showing()
        await type("open gmail"); await until(lambda: app.list_showing() and app.query_one(OptionList).option_count == 30)
        gate.clear(); await type("refresh"); await until(app.list_showing)
        assert app.query_one(OptionList).option_count == 27
        gate.set(); await until(lambda: app.query_one(OptionList).option_count == 30)
    drive(monkeypatch, t)

def test_an_unfinished_draft_is_listed_once_though_its_account_is_late(monkeypatch):
    async def t(app, pilot, type, until, gate):
        gate.set(); await until(lambda: len(app.mails) == 30); gate.clear()
        m = app.mails[-1]; app.drafted[app.draft_key(m)] = m, None
        await type("refresh"); await until(app.list_showing)
        assert app.query_one(OptionList).option_count == 28
        gate.set(); await until(lambda: app.query_one(OptionList).option_count == 30); await pilot.pause()
        assert len({app.draft_key(x) for x in app.mails}) == len(app.mails) == 30
    drive(monkeypatch, t)


def test_old_list_shown_again_while_refreshing_is_replaced(monkeypatch):
    async def t(app, pilot, type, until, gate):
        gate.set(); await until(lambda: len(app.mails) == 30)
        hold = threading.Event()
        monkeypatch.setattr(mail, "_list_one", lambda acc: hold.wait(5) and items(acc, 4))
        app.mails[0].address = "p1@example.com"; app.mails[1].address = "p2@example.com"
        await type("refresh"); await type("email p"); await type("back")
        box = app.query_one(OptionList); assert box.option_count == 30
        hold.set(); await until(lambda: box.option_count == 8); await pilot.pause()
        assert [str(box.get_option_at_index(i).prompt).split()[0] for i in range(8)] == list("12345678")
    drive(monkeypatch, t)
