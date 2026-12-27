"""The converter's messages in the user's language.

The code speaks plain English everywhere. On the way out (events, JSON, the report for people, the command line) the
texts are looked up in languages/<language>.json: {"Downloading {}": "正在下载 {}"}. {} stands for whatever was filled
in, in the same order; {1}, {2} in the translation change the order. A text without an entry stays English.
tests/test_language.py collects the texts from the source code and names those without an entry.

The app sets $GAMETRANSFER_LANG ("en", "zh-Hans"); on the command line the shell's language decides.
"""
import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path

FOLDER = Path(__file__).with_name("languages")
# the fields of events and JSON answers that people read
FIELDS = {"message", "headline", "engine_name", "summary", "detail", "error", "label", "instructions", "problem",
          "blockers", "missing_packages", "unsupported_packages", "warnings", "what_we_did", "whats_missing",
          "next_steps"}

LONGEST = 3000  # characters. Such a text is no message of ours, but what a game wrote before it broke
SIZED = re.compile(r"(.+)( \([\d,]+ MB\))", re.DOTALL)  # any message while something is downloaded: Context.progress
_names = set()  # what remember() was given


def remember(*values):
    """Names and paths that messages can have in them. With "Dr. X" or "~/3. Saves" it can't be seen in a text where a
    sentence ends, and with "Quest (Demo)" not where the message's own parentheses begin. So translate() has to know
    such names."""
    for value in values:
        _names.update(part for part in str(value or "").split("/")
                      if re.search(r"\w.*([.!?](\s|$)|\()|\(.*\w", part))  # not ".": every text has it


def current():
    chosen = os.environ.get("GAMETRANSFER_LANG", "").strip()
    if not chosen:
        chosen = next((os.environ[k] for k in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(k)), "en")
    return "zh-Hans" if chosen.lower().startswith("zh") else "en"


@lru_cache(maxsize=None)
def _entries(language):
    texts = {}
    for path in sorted(FOLDER.glob(f"{language}*.json")):  # .unity: what the imported game-porter says
        texts.update(json.loads(path.read_text(encoding="utf-8")))
    plain = {k: v for k, v in texts.items() if "{}" not in k}
    return plain, [(_pattern(k), _pattern(k, loose=True), len(k.replace("{}", "")), v)
                   for k, v in texts.items() if "{}" in k]


def _pattern(text, loose=False):
    """A regular expression for an entry, or None. What is filled in is part of one sentence or a whole one; at the
    entry's end it may be more (often another message). loose: it may be anything ("Dr. X is now a Mac app."), but only
    in entries with enough words of their own."""
    if loose and len(text.replace("{}", "").replace(" ", "")) < 12:
        return None
    parts = list(map(re.escape, text.split("{}")))
    inner = "(.+?)" if loose else r"((?:(?![.!?]\s).)+?[.!?]?)"
    out = parts[0]
    for i, part in enumerate(parts[1:], 1):
        out += ("(.+?)" if i == len(parts) - 1 and not part else inner) + part
    return re.compile(out, re.DOTALL)


def _whole(text, language, loose=False):
    plain, patterns = _entries(language)
    if text in plain:
        return plain[text]
    best = None
    for exact, wide, literal, translation in patterns:
        pattern = wide if loose else exact
        found = pattern and pattern.fullmatch(text)
        if found:
            # Of several, the one whose own words come first: "Getting X didn't work: Y can't be reached" is about
            # getting X. Then the one with the most words of its own
            rank = (found.end(1) if found.start(1) == 0 else 0, -literal)
            if best is None or rank < best[0]:
                best = rank, found, translation
    if best is None:
        return None
    values = [_filled_in(value, language) for value in best[1].groups()]
    numbered = iter(values)
    return re.sub(r"\{(\d*)\}", lambda m: values[int(m[1]) - 1] if m[1] else next(numbered), best[2])


def _filled_in(value, language):
    """What stood for a {}: a text of its own, a list of known phrases ("it can draw, its first scene was loaded"), or
    a name that stays as it is. A single word is always a name: a game can be called "Next"."""
    plain, _patterns = _entries(language)
    phrases = value.split(", ")
    if len(phrases) > 1 and all(phrase in plain for phrase in phrases):
        return "、".join(plain[phrase] for phrase in phrases)
    return _translated(value, language) if " " in value else value


def translate(text, language=None):
    """The text in the user's language."""
    language = language or current()
    if language == "en" or not text or len(text) > LONGEST:
        return text
    marks = {}  # each name with something like the end of a sentence in it becomes one letter that no text has
    for name in sorted((name for name in _names if name in text), key=len, reverse=True):
        mark = chr(0xE000 + len(marks))
        marks[mark], text = name, text.replace(name, mark)
    text = _translated(text, language)
    for mark, name in marks.items():
        text = text.replace(mark, name)
    return text


def _translated(text, language):
    """As a whole, else line by line (a list) or sentence by sentence, else what is known of it."""
    sized = SIZED.fullmatch(text)
    if sized:
        return "".join(_whole(part, language) or part for part in sized.groups())
    found = _whole(text, language)
    if found is not None:
        return found
    if "\n- " in text:  # a list
        return "".join(part if i % 2 else _translated(part, language)
                       for i, part in enumerate(re.split(r"(\n(?:- )?)", text)))
    by_sentence, complete = _sentences(text, language)
    if complete:
        return by_sentence
    found = _whole(text, language, loose=True)
    return by_sentence if found is None else found


def _sentences(text, language):
    """(the text with every sentence translated that has an entry, whether all have one)"""
    parts = re.split(r"(?<=[.!?])(\s+)", text)  # sentence, space, sentence, ...
    out, at, complete = [], 0, True
    while at < len(parts):
        for end in range(len(parts), at, -2):  # the longest run of sentences that has an entry
            found = _whole("".join(parts[at:end]), language) if (at, end) != (0, len(parts)) else None
            if found is not None:
                out.append(found)
                at = end + 1
                break
        else:
            out.append(parts[at] + (parts[at + 1] if at + 1 < len(parts) else ""))
            at, complete = at + 2, False
    return "".join(out), complete


def localized(value, field=None):
    """An event or a JSON answer with the texts for people translated."""
    if current() == "en":
        return value
    if isinstance(value, dict):  # the name of a requirement is for people, the name of a check ("boot") isn't
        return {k: localized(v, "label" if k == "name" and "kind" in value else k) for k, v in value.items()}
    if isinstance(value, list):
        return [localized(v, field) for v in value]
    return translate(value) if isinstance(value, str) and field in FIELDS else value


def as_json(value):
    """One line of JSON with the texts translated, in UTF-8 whatever the shell's language is."""
    return (json.dumps(localized(value), ensure_ascii=False) + "\n").encode("utf-8", "replace")


def print_json(value):
    sys.stdout.flush()
    sys.stdout.buffer.write(as_json(value))
    sys.stdout.buffer.flush()


def any_terminal():
    """For the programs: a letter that the shell's encoding doesn't have (a title in Shift JIS) is shown as "?"."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
