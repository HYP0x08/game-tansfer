"""File names that a program for unpacking has read in the wrong code page, and how to put them right.

Old archives have names as bytes and don't say in which code page, so every program guesses: 基本.png from a Japanese PC
becomes äÓñ{.png or 婎杮.png. But a game names its files in its own data, and that tells the right names. All this
happens in the copy that goes into the app; the game's own folder is never changed. docs/file-names.md has the details.

What a backend puts into a game's facts:
    code_page       the code page of the PC that packed the game
    names_read_as   the one in which the unpacking program read the names
    settled         {name: right name} of those that these two don't tell
    names_garbled   whether any name changes
    names_unclear   the names that change, when they are too few to be sure: in the copy these files have both names
"""
import codecs
import os
import re
import unicodedata

from .macapp import clone
from .model import Need

# Python's names for the code pages of Windows. The first ones win when a name fits several.
EAST_ASIA = ("cp932", "gbk", "cp950", "cp949")
CODE_PAGES = (*EAST_ASIA, "cp1252", "cp1250", "cp1251", "cp1254")
ALL_CODE_PAGES = (*CODE_PAGES, "cp1258", "cp874", "cp1253", "cp1255", "cp1256", "cp1257")
# What programs in Western countries, and in Central and Eastern Europe, take the names in an old archive for
GARBLED = ("mac_roman", "cp437", "latin-1", "cp850", "cp852", "cp866")
DOS = ("cp437", "cp850", "cp852", "cp866")  # what Windows itself writes into a .zip outside of East Asia

PAIR = re.compile(rb"[\x81-\xfe][\x40-\x7e\x80-\xfe]")  # one character in the code pages of East Asia
LATIN = re.compile(rb"[A-Za-z]")
# For every code page of East Asia: the first bytes of everyday characters, those of rarer ones, the lowest second byte
# of both, and the first bytes of marks
CHARACTERS = {
    "cp932": ((0x82, 0x83, *range(0x88, 0x98)), (*range(0x98, 0xA0), *range(0xE0, 0xEB)), 0x40, (0x81,)),
    "gbk": (range(0xB0, 0xD8), range(0xD8, 0xF8), 0xA1, (0xA1, 0xA2, 0xA3)),
    "cp950": (range(0xA4, 0xC7), range(0xC9, 0xFA), 0x40, (0xA1, 0xA2, 0xA3)),
    "cp949": (range(0xB0, 0xC9), (), 0xA1, (0xA1, 0xA2, 0xA3))}
# The syllables that make up most of what is written in Korean. Their bytes are those of everyday Chinese characters.
KOREAN = frozenset(
    "이다니에하기사가을를시지로용수는서의자정스있보인제리한동면일어합도해중전설모성유상대문려나은공고그데연목메선여장구경요계위비생원미작재라부확포우레표단"
    "실세안주변마내저적발신만식행무왕검법교학녀소방별밤달숲꿈영웅환드트오르아너당물바람던노래집길속눈밀음습오할드없화십으호않터크입치거된함운업결항디추진및간때"
    "택파관더복암개과앱체록른배")
# A word with accents as in Western and Central Europe, in the code pages there: Épée, GRÖSSE, coração. It has letters
# without accents, too, and capitals only at its start or nowhere else. Then quotes, dashes, ©, ² and the like; and what
# no text has there: two letters that aren't in such a word, and bytes without a letter
BIG, SMALL = rb"A-Z\xc0-\xd6\xd8-\xde", rb"a-z\xdf-\xf6\xf8-\xff"
WESTERN = re.compile(rb"(?<![A-Za-z\xc0-\xff])(?=[\xc0-\xff]{0,2}[A-Za-z])(?!\S*[\x80-\xff]{4})(?:[%s]+|[%s]?"
                     rb"(?:[%s]|(?<=[a-z])[\x9a\x9c\x9e\x9f\xb3\xb9\xbf])+)(?![A-Za-z\xc0-\xff])" % (BIG, BIG, SMALL))
MARKS = re.compile(rb"[\x80\x84\x85\x8b\x91-\x97\x99\x9b\xa0\xa1\xa9-\xab\xae\xb0\xb2\xb3\xb7\xb9-\xbb\xbf]{1,2}"
                   rb"(?![\x80-\xff])")
UNKNOWN = re.compile(rb"[\x80-\xff]{2}|[\x81-\x83\x86-\x89\x90\x98]")
# A word in cp1251, the code page of Russian and Ukrainian: ДОМ, Дом or дом, but not доМ or ДОм. And the marks there
BIG, SMALL = rb"\xa1\xa5\xa8\xaa\xaf\xb2\xc0-\xdf", rb"\xa2\xb3\xb4\xb8\xba\xbf\xe0-\xff"
CYRILLIC = re.compile(rb"(?<![%s%s])(?:[%s]+|[%s]?[%s]+)(?![%s%s])" % (BIG, SMALL, BIG, BIG, SMALL, BIG, SMALL))
CYRILLIC_MARKS = {0x85, *range(0x91, 0x95), 0x96, 0x97, 0xA0, 0xA9, 0xAB, 0xAE, 0xB0, 0xB9, 0xBB}
NUMBERS = re.compile(r"\\(\\|[23][0-7][0-7])")  # what Finder writes for a byte that is no text for it: 128 and up
# Characters that only Apple's code pages for East Asia have, and the bytes that they were read from
APPLE = {"\xa0": b"\xa0", "©": b"\xfd", "™": b"\xfe", "\uf880": b"\x81", "\uf881": b"\x82", "—": b"\x81\x5c",
         "〜": b"\xa1\xab"}
SURE = 10  # characters of East Asia in all names together: enough to put them right without the game's data


# ---- texts in an unknown code page -----------------------------------------------------------------------------------
def likely_code_page(texts):
    """The code page that texts in an unknown one are most likely in: the one in which they consist of everyday
    characters. None for Western languages, which nearly all programs can guess, and for texts in plain English."""
    found = [text for text in texts if not text.isascii()]
    found = found[::1 + len(found) // 1000]
    raw = b"\n".join(text for text in found if not _western(text))[:20_000]
    if not raw or 2 * _high(raw) < _high(b"".join(found)[:20_000]):
        return None
    shares = {codec: _everyday(raw.decode(codec, "replace"), codec)[0] for codec in EAST_ASIA}
    korean = [char in KOREAN for char in raw.decode("cp949", "replace") if char > "\u3000"]
    if shares["cp949"] > 0.9 and sum(korean) >= 0.34 * len(korean):
        return "cp949"
    best = max(EAST_ASIA[:3], key=shares.get)
    words, letters = CYRILLIC.findall(raw), sum(byte > 127 and byte not in CYRILLIC_MARKS for byte in raw)
    if shares[best] < 0.9 and sum(map(len, words)) > 0.8 * letters and max(map(len, words)) > 1:
        return "cp1251"
    return best if shares[best] >= 0.5 else None


def _western(text):
    """There most letters with an accent stand in words among plain ones; à and è may be alone."""
    rest = WESTERN.sub(b"", text)
    return rest.isascii() or 3 * _high(rest) <= len(LATIN.findall(text)) and not UNKNOWN.search(MARKS.sub(b"", rest))


def _everyday(text, codec):
    """(share, number) of a text's characters beyond a to z that are among those of everyday words in a language. Rarer
    ones count half, and what is no character there is subtracted. Marks don't count: they are at the same place in
    several code pages."""
    common, rarer, lowest, marks = CHARACTERS[codec]
    points = number = 0
    for char in text:
        if char > "\x7f":
            raw = char.encode(codec, "replace")
            if raw[0] not in marks:
                number += 1
                points += (-1 if len(raw) < 2 else raw[1] >= lowest and (raw[0] in common or 0.5 * (raw[0] in rarer)))
    return points / max(number, 1), number


def _high(text):
    return sum(byte > 127 for byte in text)


def code_page_like(raw, texts):
    """The code page in which a text consists of characters that the game's own texts, which are in Unicode, have too.
    None when it is none of them, for example because the game was translated and its title wasn't."""
    known, best = set("".join(texts).casefold()), (0.8, None)
    for codec in ALL_CODE_PAGES if known else ():
        try:
            found = {char for char in raw.decode(codec).casefold() if char > "\x7f"}
        except UnicodeDecodeError:
            continue
        best = max(best, (len(found & known) / max(len(found), 1), codec), key=lambda one: one[0])
    return best[1]


def as_utf8(raw, codec=None):
    """The text, if it is UTF-8. One or two characters of East Asia can have such bytes, too: 学校 in a Chinese file is
    ѧУ then. But no language has these letters side by side, and a game whose code page is that one has none at all."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    if text.isascii() or max(text) >= "\u0800":
        return text
    return text if codec not in EAST_ASIA and _one_language(text) else None


def _one_language(text):
    for codec in ALL_CODE_PAGES[len(EAST_ASIA):]:
        try:
            return bool(text.encode(codec))
        except UnicodeEncodeError:
            continue
    return False


def title(raw, codec):
    """A title from a file whose code page is probably this one, or UTF-8."""
    text = as_utf8(raw, codec)
    for attempt in (codec or "cp1252", "cp1252") if text is None else ():
        try:
            return raw.decode(attempt)
        except UnicodeDecodeError:
            continue
    return raw.decode(codec or "cp1252", "replace") if text is None else text


# ---- names back into bytes -------------------------------------------------------------------------------------------
def _apples(error):
    """For str.encode(): what to do with a character that the code page doesn't have."""
    char = error.object[error.start]
    if char in APPLE:
        return APPLE[char], error.start + 1
    if "\x80" <= char <= "\x9f":  # what some programs make of a byte that has no character in the code page
        return bytes([ord(char)]), error.start + 1
    raise error


codecs.register_error("gametransfer.apple", _apples)


def as_bytes(name, codec):
    """The bytes that a file's name can have had in its archive, if a program read them in this code page. Finder makes
    two exceptions. A name that happens to be valid UTF-8 is read as that: 系统 in a Chinese archive becomes ϵͳ. And one
    that is no text in the code page of the Mac's language gets numbers for its letters: \\203^\\203C."""
    name, attempts, found = unicodedata.normalize("NFC", name), [codec], []
    if re.search(r"\\[23][0-7][0-7]", name):
        attempts, name = ["latin-1"], NUMBERS.sub(lambda m: "\\" if m[1] == "\\" else chr(int(m[1], 8)), name)
    elif not "\u0800" <= max(name) <= "\uffff":  # one or two characters of East Asia, read as one of UTF-8
        attempts.append("utf-8")
    for attempt in attempts:
        try:
            found.append(name.encode(attempt, "gametransfer.apple"))
        except UnicodeEncodeError:
            continue
    return found


def lossy(raw):
    """What Finder on a Mac in Simplified Chinese reads instead of another country's text: 標題 from Taiwan becomes 夹媚,
    because it sets the highest bit in the second byte of each character."""
    return PAIR.sub(lambda pair: bytes([pair[0][0], pair[0][1] | 128]), raw)


def plain(name):
    """A file name without regard to case and to different forms of the same character."""
    return unicodedata.normalize("NFKC", name).casefold().rstrip(" .")


# ---- the right names -------------------------------------------------------------------------------------------------
def settle(said, files, facts):
    """{name: right name} of the files whose names alone don't tell it, because they have lost something (lossy) or
    could be two (危 in GBK has the same bytes as Σ in UTF-8). The one that is in the game's data is right.
    said: the texts there, as bytes in the game's code page"""
    read_as, out = facts["names_read_as"], {}
    whole = {lossy(text): text for text in said} if read_as == "gbk" else {}
    for name in files:
        raws = as_bytes(name, read_as)
        for raw in [raw for raw in raws if raw in said] or [whole[raw] for raw in raws if raw in whole]:
            try:
                better = raw.decode(facts["code_page"])
            except UnicodeDecodeError:
                continue
            if plain(better) != plain(right_name(name, facts)):
                out[name] = better
            break
    return out


def right_name(name, facts):
    """The name that a file has on a PC of the game's language, which is the one that the game looks for."""
    for stem, kind in ((name, ""), os.path.splitext(name)):
        if stem in facts.get("settled", ()):
            return facts["settled"][stem] + kind
    for raw in as_bytes(name, facts["names_read_as"]) if facts.get("names_read_as") and name else ():
        try:
            better = raw.decode(facts["code_page"])
        except UnicodeDecodeError:
            continue
        return better if plain(better) != plain(name) else name
    return name


def readable(name, facts):
    """The name of a program or a folder as a person can read it; "" when it is garbled and can't be put right."""
    if not name or not _guessed({name})[0]:
        return name
    better = right_name(name, facts)
    return "" if better == name else better


def wrong(facts):
    """Do names have to be put right before the game can be played?"""
    return bool(facts.get("names_garbled") or facts.get("names_unclear"))


def put_right(folder, facts):
    """Rename what is in a copy of the game. When the right names are only a guess, the files get both: a clone takes no
    space, and a wrong name that nobody asks for does no harm."""
    for top, folders, names in os.walk(folder, topdown=False) if wrong(facts) else ():
        for name in folders + names:
            better = right_name(name, facts)
            if better != name and not os.path.lexists(os.path.join(top, better)):
                (os.rename if facts["names_garbled"] else clone)(os.path.join(top, name), os.path.join(top, better))


def odd(folder):
    """The names in a game's folder, without endings, that have more than a to z."""
    names = {name for _top, folders, files in os.walk(folder)
             for name in (*folders, *(os.path.splitext(file)[0] for file in files))}
    return {name for name in names if not name.isascii() or NUMBERS.search(name)}


def look(folder, texts):
    """The facts for a game whose data is in Unicode, as all are since RPG Maker XP. texts(): the texts in its data,
    among them the names of its files; none when they are encrypted. It is only asked when a name has more than a to z."""
    files, said = odd(folder), set()
    for text in texts() if files else ():
        last = re.split(r"[\\/]", unicodedata.normalize("NFC", text))[-1]  # scripts have whole paths, with endings
        said.update((last, os.path.splitext(last)[0]))
    known = set(map(plain, said))
    fine = {name for name in files if plain(name) in known}
    found, sure = _proven(files - fine, said, 2 if fine else 1), True
    if not found and not fine:
        found, sure = _guessed(files)
    facts = {"code_page": None, "names_read_as": None, "settled": {}, "names_garbled": False, "names_unclear": []}
    if found:
        facts["code_page"], facts["names_read_as"] = found
        facts["settled"] = {**settle(set(_encoded(said, found[0])), files, facts), **{name: name for name in fine}}
        changed = sorted(name for name in files if right_name(name, facts) != name)
        facts["names_garbled"], facts["names_unclear"] = bool(changed) and sure, [] if sure else changed
    return facts


def _encoded(texts, codec):
    for text in texts:
        try:
            yield text.encode(codec)
        except UnicodeEncodeError:
            continue


def _proven(files, said, least):
    """(code page of the PC, the one that the names were read in): the pair that makes most names, and at least so many,
    some that the game's data has."""
    best = (least - 1, None)
    for codec in (*CODE_PAGES, *DOS) if files else ():
        wanted = {form.lower() for raw in _encoded(said, codec) for form in (raw, lossy(raw))}
        for read_as in (*CODE_PAGES, *GARBLED) if wanted else ():
            if read_as != codec:
                hits = sum(any(raw.lower() in wanted for raw in as_bytes(name, read_as)) for name in files)
                best = max(best, (hits, (codec, read_as)), key=lambda one: one[0])
    return best[1]


def _guessed(files):
    """(the same without the game's data, whether that is sure): from the names alone, when they are no words as they
    are, but would be in another code page."""
    text = " ".join(unicodedata.normalize("NFC", name) for name in files)
    if any(_everyday(text, codec)[0] > 0.9 for codec in EAST_ASIA) or any(map(_words, [files] * 4, CODE_PAGES[4:])):
        return None, False
    best = (0.9, None, False)
    # Characters without a picture (0x80 to 0x9f) come only from programs that make every byte the character with its number
    for read_as in ("latin-1",) if re.search("[\x80-\x9f]", text) else (*GARBLED, "cp1252", *EAST_ASIA):
        raws = [raw for name in files for raw in as_bytes(name, read_as)[:1]]
        codec = likely_code_page(raws) if len(raws) == len(files) else None
        if codec in EAST_ASIA and codec != read_as:
            share, number = _everyday(b" ".join(raws).decode(codec, "replace"), codec)
            best = max(best, (share, (codec, read_as), number >= SURE), key=lambda one: one[0])
    return best[1:]


def _words(names, codec):
    """Are most of these names words in a language of Europe?"""
    raws = list(_encoded([unicodedata.normalize("NFC", name) for name in names if not NUMBERS.search(name)], codec))
    raws = raws if codec == "cp1251" else [raw for raw in raws if _western(raw)]
    return len(raws) > len(names) / 2 and (codec != "cp1251" or likely_code_page(raws) == codec)


def need(facts):
    """The line in the checklist."""
    if facts.get("names_garbled"):
        return [Need("names", "File names", "package", "optional",
                     "The program that unpacked the game has garbled some of its file names. They are put right in the "
                     "app; the game's own folder stays as it is.")]
    if facts.get("names_unclear"):
        return [Need("names", "File names", "package", "warning",
                     "Some of the game's file names look as if the program that unpacked the game had garbled them. In "
                     "the app these files also get the names that they probably had. If a picture or sound is missing "
                     "in the game all the same, unpack it again with another program, for example The Unarchiver.",
                     files=facts["names_unclear"][:20])]
    return []
