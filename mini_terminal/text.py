import re

# The zero-width characters that join emoji (👩‍💻) and shape Persian and Indic words, unless they
# sit between two visible characters, at least one of them from such a script. Anywhere else they
# are invisible, and could make a blank name look filled in or two different names look the same.
STRAY_JOINERS = re.compile(r"(?<![^\s\u200c\u200d])[\u200c\u200d]+|[\u200c\u200d]+(?![^\s\u200c\u200d])"
                           r"|[\u200c\u200d]{2,}|(?<=[\0-\u058f])[\u200c\u200d](?=[\0-\u058f])")


def clean(value: object) -> str:
    """Drop control characters so message content can't send escape codes to the terminal."""
    text = re.sub(r"\r\n|[\r\v\f\x85\u2028\u2029]", "\n", str(value or "")).replace("\t", "    ")
    text = text.translate({ord(c): " " if c.isspace() else "" for c in set(text)
                           if not (c.isprintable() or c in "\n\u200c\u200d")})
    return STRAY_JOINERS.sub("", text) if "\u200c" in text or "\u200d" in text else text


def one_line(value: object) -> str:
    return " ".join(clean(value).split())


def shown(name: str) -> str:
    """A saved name for the screen. A calendar's secret link pasted as its name stays hidden."""
    return "(name hidden, it looks like a link)" if "://" in name else one_line(name) or "(no name)"
