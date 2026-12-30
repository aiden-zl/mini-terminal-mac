"""The rows of one calendar file, for the tests."""
from mini_terminal import cal


def read_events(ics, label, today, days=2):
    """The rows for this many days from today, and how many broken events had to be left out."""
    spans, skipped = cal.read_spans(ics, today, days)
    return cal._rows(spans, label, today, days), skipped


def events(ics, label, today):
    """(day, minutes or -1 for all day, time text, title, place, calendar) for today and tomorrow."""
    return read_events(ics, label, today)[0]
