"""File names that a program for unpacking has read in the wrong code page, and how to put them right.

Old archives have names as bytes and don't say in which code page, so every program guesses: 基本.png from a Japanese PC
becomes äÓñ{.png or 婎杮.png. But a game names its files in its own data, and that tells the right names. All this
happens in the copy that goes into the app; the game's own folder is never changed. docs/file-names.md has the details.

What a backend puts into a game's facts:
    code_page       the code page that the names in the archive are in
    names_read_as   the one in which the unpacking program read them; on a Mac in the game's own language it is the same
    settled         {name: right name} of those that these two don't tell
    names_garbled   whether any name changes
    names_guessed   whether nothing but the names themselves speaks for that: in the copy these files have both names
    names_unclear   the names that change, when they are too few to be sure
    names_left      the garbled names that can't be put right
    translated      whether the names are right, but not the ones that a translated game looks for
    halves          whether a name can have half a character that is a backslash, and the engine takes it for a folder
"""
import os
import re
import unicodedata

from .folders import _either
from .macapp import clone
from .model import Need

# Python's names for the code pages of Windows. The first ones win when a name fits several.
EAST_ASIA = ("cp932", "gbk", "cp950", "cp949")
CODE_PAGES = (*EAST_ASIA, "cp1252", "cp1250", "cp1251", "cp1254")
ALL_CODE_PAGES = (*CODE_PAGES, "cp1258", "cp874", "cp1253", "cp1255", "cp1256", "cp1257")
# What Windows itself writes into a .zip outside of East Asia, and the code page of all other texts on such a PC
DOS = {"cp850": "cp1252", "cp437": "cp1252", "cp852": "cp1250", "cp866": "cp1251", "cp857": "cp1254"}
# What Macs and other programs in the languages of Europe take the names in an old archive for
GARBLED = ("mac_roman", "cp437", "latin-1", "cp850", "cp852", "cp866", "cp857", "mac_cyrillic", "mac_latin2",
           "mac_greek", "mac_turkish", "mac_croatian", "mac_romanian")

PAIR = re.compile(rb"[\x81-\xfe][\x40-\x7e\x80-\xfe]")  # one character in the code pages of East Asia
LATIN = re.compile(rb"[A-Za-z]")
# For every code page of East Asia: the first bytes of everyday characters, those of rarer ones, the lowest second byte
# of both, and the first bytes of marks
CHARACTERS = {
    "cp932": ((0x82, 0x83, *range(0x88, 0x98)), (*range(0x98, 0xA0), *range(0xE0, 0xEB)), 0x40, (0x81,)),
    "gbk": (range(0xB0, 0xD8), (0xA4, 0xA5, *range(0xD8, 0xF8)), 0xA1, (0xA1, 0xA2, 0xA3)),  # A4 and A5: kana
    "cp950": (range(0xA4, 0xC7), range(0xC9, 0xFA), 0x40, (0xA1, 0xA2, 0xA3)),
    "cp949": (range(0xB0, 0xC9), (), 0xA1, (0xA1, 0xA2, 0xA3))}
# Signs that names have in every language, and that tell nothing: ² ½ Ⅱ ① ♥ 「 ㈱ ～
SIGNS = re.compile("[ª°²³¹º¼-¾\u2070-\u209f\u2150-\u218f\u2460-\u24ff\u2600-\u27bf\u3000-\u3020\u3200-\u33ff"
                   "\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65\uffe0-\uffe6\U00010000-\U0010ffff]")
# The syllables that make up most of what is written in Korean. Their bytes are those of everyday Chinese characters.
KOREAN = frozenset(
    "이다니에하기사가을를시지로용수는서의자정스있보인제리한동면일어합도해중전설모성유상대문려나은공고그데연목메선여장구경요계위비생원미작재라부확포우레표단"
    "실세안주변마내저적발신만식행무왕검법교학녀소방별밤달숲꿈영웅환드트오르아너당물바람던노래집길속눈밀음습오할드없화십으호않터크입치거된함운업결항디추진및간때"
    "택파관더복암개과앱체록른배")
# A word with accents as in Western and Central Europe, in the code pages there: Épée, GRÖSSE, coração. It has letters
# without accents, too, and capitals only at its start or nowhere else. Then quotes, dashes, ©, ² and the like; and what
# no text has there: two letters that aren't in such a word, and bytes without a letter
BIG, SMALL = rb"A-Z\xc0-\xd6\xd8-\xde", rb"a-z\xdf-\xf6\xf8-\xff"
WESTERN = re.compile(rb"(?<![A-Za-z\xc0-\xff])(?=[\xc0-\xff]{0,2}[A-Za-z])(?!\S{0,99}[\x80-\xff]{4})(?:[%s]+|[%s]?"
                     rb"(?:[%s]|(?<=[a-z])[\x9a\x9c\x9e\x9f\xb3\xb9\xbf])+)(?![A-Za-z\xc0-\xff])" % (BIG, BIG, SMALL))
MARKS = re.compile(rb"[\x80\x84\x85\x8b\x91-\x97\x99\x9b\xa0\xa1\xa9-\xab\xae\xb0\xb2\xb3\xb7\xb9-\xbb\xbf]{1,2}"
                   rb"(?![\x80-\xff])")
UNKNOWN = re.compile(rb"[\x80-\xff]{2}|[\x81-\x83\x86-\x89\x90\x98]")
# A word in cp1251, the code page of Russian and Ukrainian: ДОМ, Дом or дом, but not доМ, ДОм or дo with a Latin o
BIG, SMALL = rb"\xa1\xa5\xa8\xaa\xaf\xb2\xc0-\xdf", rb"\xa2\xb3\xb4\xb8\xba\xbf\xe0-\xff"
CYRILLIC = re.compile(rb"(?<![a-z%s%s])(?:[%s]+|[%s]?[%s]+)(?![a-z%s%s])" % (BIG, SMALL, BIG, BIG, SMALL, BIG, SMALL))
CYRILLIC_MARKS = {0x85, *range(0x91, 0x95), 0x96, 0x97, 0xA0, 0xA9, 0xAB, 0xAE, 0xB0, 0xB9, 0xBB}
# The letters with accents in the languages of Europe: German, French, Spanish, Portuguese, Italian, Swedish, Danish and
# Dutch; Turkish; Polish, Czech, Slovak, Hungarian, Romanian, Croatian. As bytes, big and small ones
EUROPE = {codec: [frozenset((letters + letters.upper()).encode(codec, "ignore")) for letters in languages.split()]
          for codec, languages in {
              "cp1252": "äöüß éèàçêâîôûùëïœ áéíóúñü ãçáéíóúõâêôàü àèéìòù åäöé æøåé éëïöüèêó",
              "cp1254": "çğıİöşüâîû",
              "cp1250": "ąćęłńóśźż áčďéěíňóřšťúůýž áäčďéíĺľňóôŕšťúýž áéíóöőúüű ăâîşţ čćđšž"}.items()}
LETTER = rb"A-Za-z\x8a\x8c-\x8f\x9a\x9c-\x9f\xa3\xa5\xaa\xaf\xb3\xb9\xba\xbc\xbe\xbf\xc0-\xff"
# Such letters in a text. Some have the bytes of £, ³, º or ¿ in Western Europe: they count where these signs never are
ACCENTED = re.compile(rb"[\x8a\x8c-\x8f\x9a\x9c-\x9f\xc0-\xff]|[\xa3\xa5\xaa\xaf\xb3\xba\xbc\xbe](?=[%s])|"
                      rb"(?<=[%s])[\xb9\xbf]" % (LETTER, LETTER))
KANA = re.compile("[\u3041-\u3096\u30a1-\u30fc]")
# A name all in kana or Russian letters. In a garbled one these stand among Chinese characters
PLAIN = re.compile(r"[\W\d_A-Za-z]*(?:[\u3041-\u3096\u30a1-\u30fc]{3,}|[\u0401-\u045f]{3,})[\W\d_A-Za-z]*")

NUMBERS = re.compile(r"\\(\\|[23][0-7][0-7])")  # what Finder writes for a byte that is no text for it: 128 and up
# Where Apple's code pages for East Asia aren't the ones of Windows: {what a Mac reads: the bytes}. U+F870 and up are
# Apple's marks for a variant of the character before; ㈰ to ㈸ stand where Windows has ① to ⑳ and Ⅰ to Ⅴ
APPLE = {
    "cp932": {"\xa0": b"\xa0", "©": b"\xfd", "™": b"\xfe", "¥": b"\\", "—": b"\x81\x5c",
              **{sign: bytes([0x87, 0x40 + i]) for i, sign in enumerate("㈰㈪㈫㈬㈭㈮㈯㉀㈷㉂㉃ ㈺ ㈾㈴ ㈻㈶㈳㈵㈼㈽㈿㈸") if sign != " "}},
    "gbk": {"\xa0": b"\xa0", "©": b"\xfd", "™": b"\xfe", "ü\uf87f": b"\x80", "\uf880": b"\x81", "\uf881": b"\x82",
            "〜": b"\xa1\xab", "⋯": b"\xa1\xad", "¢": b"\xa1\xe9", "£": b"\xa1\xea", "¥": b"\xa3\xa4", "‾": b"\xa3\xfe"},
    "cp950": {"\xa0": b"\xa0", "©": b"\xfd", "™": b"\xfe", "\\\uf87f": b"\x80", "\uf880": b"\x81", "\uf881": b"\x82",
              "·": b"\xa1\x45", "⋯": b"\xa1\x4b", "．\uf87e": b"\xa1\x50"},
    "cp949": {"\xa0": b"\x80", "₩": b"\x81", "–\uf87f": b"\x82", "©": b"\x83", "＿\uf87f": b"\x84",
              "—": b"\xa1\xaa", "‖": b"\xa1\xab", "〜": b"\xa1\xad", "¥": b"\xa1\xcd", "˜": b"\xa2\xa6"}}
# Characters that Windows' code page for Japan has twice: the bytes that Python doesn't write for them
TWICE = {pair.decode("cp932", "replace"): pair for pair in (
    bytes([lead, second]) for lead in (0x81, 0x87, *range(0xED, 0xFD)) for second in range(0x40, 0xFD))}
TWICE = {char: pair for char, pair in TWICE.items()
         if len(char) == 1 and char.encode("cp932", "replace") not in (pair, b"?")}
# All these, and what programs make of bytes that have no character in a code page: control characters and private ones
SPECIAL = re.compile("(%s|[\x80-\x9f\ue000-\ue98b%s])" % ("|".join(sorted(
    {re.escape(sign) for signs in APPLE.values() for sign in signs}, key=len, reverse=True)), "".join(TWICE)))
PRIVATE = re.compile("[\ue000-\uf8ff]")
SURE = 10  # characters of East Asia in all names together: enough to put them right without the game's data


# ---- texts in an unknown code page -----------------------------------------------------------------------------------
def likely_code_page(texts):
    """The code page that texts in an unknown one are most likely in: the one in which they consist of everyday
    characters. None for the languages of Europe that european() tells apart, and for texts in plain English."""
    found = [text for text in texts if not text.isascii()]
    found = found[::1 + len(found) // 1000]
    raw = b"\n".join(text for text in found if not _western(text))[:20_000]
    if not raw or 2 * _high(raw) < _high(b"".join(found)[:20_000]):
        return None
    as_read = {codec: raw.decode(codec, "replace") for codec in EAST_ASIA}
    as_read["cp949"] = KANA.sub("", as_read["cp949"])  # Korean games have music with Japanese names, too
    shares = {codec: _everyday(text, codec)[0] for codec, text in as_read.items()}
    korean = [char in KOREAN for char in as_read["cp949"] if char > "\u3000"]
    if shares["cp949"] > 0.9 and sum(korean) >= 0.34 * len(korean):
        return "cp949"
    best = max(EAST_ASIA[:3], key=shares.get)
    words, letters = CYRILLIC.findall(raw), sum(byte > 127 and byte not in CYRILLIC_MARKS for byte in raw)
    if shares[best] < 0.9 and sum(map(len, words)) > 0.8 * letters and max(map(len, words)) > 1:
        return "cp1251"
    return best if shares[best] >= 0.5 else None


def european(texts):
    """(the code page of texts in a language of Western or Central Europe, or None when they have no accents; whether
    that is clear): the one in which most of the letters with accents belong to one language."""
    found = b"".join(ACCENTED.findall(b"\n".join(texts)))
    if not found:
        return None, False
    counts = [(letter, found.count(letter)) for letter in set(found)]
    shares = {codec: max(sum(count for letter, count in counts if letter in letters)
                         for letters in languages) / len(found) for codec, languages in EUROPE.items()}
    best = max(EUROPE, key=shares.get)
    second = max(share for codec, share in shares.items() if codec != best)
    return best, len(found) >= 10 and shares[best] >= 0.9 and shares[best] - second >= 0.02


def mostly_western(texts):
    """Are texts, at least 10 of which have more than a to z, in a language of Western or Central Europe?"""
    found = [text for text in texts if not text.isascii()]
    return len(found) >= 10 and sum(map(_western, found)) > 0.8 * len(found)


def _western(text):
    """There most letters with an accent stand in words among plain ones; à and è may be alone."""
    rest = WESTERN.sub(b"", text)
    return rest.isascii() or 3 * _high(rest) <= len(LATIN.findall(text)) and not UNKNOWN.search(MARKS.sub(b"", rest))


def _everyday(text, codec):
    """(share, number) of a text's characters beyond a to z that are among those of everyday words in a language. Rarer
    ones count half, and what is no character there is subtracted. Marks and signs don't count: every language has them,
    and several code pages have them at the same place."""
    common, rarer, lowest, marks = CHARACTERS[codec]
    points = number = 0
    for char in text:
        if char > "\x7f" and not SIGNS.match(char):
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
    """A title from a file whose other texts are in this code page (None: not known), or UTF-8. A translated game may
    have kept its Japanese title."""
    text = as_utf8(raw, codec)
    if text is not None:
        return text
    japanese = raw.decode("cp932", "replace")
    if codec != "cp932" and KANA.search(japanese) and _everyday(japanese, "cp932")[0] >= 0.6:
        return japanese
    for attempt in (codec or european([raw])[0] or "cp1252", "cp1252"):
        try:
            return raw.decode(attempt)
        except UnicodeDecodeError:
            continue
    return raw.decode(codec or "cp1252", "replace")


def decoded(raw, codec):
    """A file's name from data that is in a code page, as the game's engine reads it. In the code pages of Europe a byte
    without a character is the control character with its number: ー from Japan is \\x81[ there."""
    if codec in EAST_ASIA:
        return raw.decode(codec, "replace")
    try:
        return raw.decode(codec)
    except UnicodeDecodeError:
        return "".join(bytes([byte]).decode(codec, "ignore") or chr(byte) for byte in raw)


# ---- names back into bytes -------------------------------------------------------------------------------------------
def as_bytes(name, codec, utf8=True):
    """The bytes that a file's name can have had in its archive, if a program read them in this code page. Finder makes
    two exceptions. A name that happens to be valid UTF-8 is read as that: 系统 in a Chinese archive becomes ϵͳ. And one
    that is no text in the code page of the Mac's language gets numbers for its letters: \\203^\\203C."""
    name, attempts, found = composed(name), [codec], []
    if re.search(r"\\[23][0-7][0-7]", name):
        attempts, name = ["latin-1"], NUMBERS.sub(lambda m: "\\" if m[1] == "\\" else chr(int(m[1], 8)), name)
    elif utf8 and not any("\u0800" <= char <= "\uffff" for char in name):  # 1 or 2 characters of East Asia, read as one
        attempts.append("utf-8")
    elif codec == "cp932" and not TWICE.keys().isdisjoint(name):
        attempts.append("twice")
    for attempt in attempts:
        try:
            found.append(b"".join(_part_as_bytes(part, attempt) for part in SPECIAL.split(name)))
        except UnicodeEncodeError:
            continue
    return found


def _part_as_bytes(part, codec):
    if codec == "twice":
        if part in TWICE:
            return TWICE[part]
        codec = "cp932"
    if part in APPLE.get(codec, ()):
        return APPLE[codec][part]
    if "\x80" <= part <= "\x9f" and codec != "utf-8":  # the byte itself
        return bytes([ord(part)])
    if "\ue000" <= part <= "\ue98b":  # where a code page has room for characters of one's own, they are counted through
        row, column = divmod(ord(part) - 0xE000, 188 if codec == "cp932" else 94)
        if codec == "cp932" and row < 13:
            return bytes([0xF0 + row, 0x40 + column + (column > 62)])
        if codec == "cp949" and row < 2:
            return bytes([(0xC9, 0xFE)[row], 0xA1 + column])
        codec = {"gbk": "gb18030"}.get(codec, codec)
    return part.encode(codec)


def composed(name):
    """A name with ガ as one character, as Windows writes it, and not as two, as some disks do. The characters that
    Korea's code page has twice stay as they are, on a disk as well as here: only that tells their bytes."""
    return re.sub("[^\u2000-\u2fff\uf900-\ufaff]+", lambda part: unicodedata.normalize("NFC", part[0]), name)


def lossy(raw):
    """What Finder on a Mac in Simplified Chinese reads instead of another country's text: 標題 from Taiwan becomes 夹媚,
    because it sets the highest bit in the second byte of each character."""
    return PAIR.sub(lambda pair: bytes([pair[0][0], pair[0][1] | 128]), raw)


def plain(name, form="NFKC"):
    """A file name without regard to case and to different forms of the same character."""
    return unicodedata.normalize(form, name).casefold().rstrip(" .")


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
            better = decoded(raw, facts["code_page"])
            if "\ufffd" in better:
                continue
            if plain(better, "NFC") != plain(right_name(name, facts), "NFC"):
                out[composed(name)] = better
            break
    return out


def right_name(name, facts):
    """The name that a file has on a PC of the game's language, which is the one that the game looks for."""
    form, codec, read_as = composed(name), facts.get("code_page"), facts.get("names_read_as")
    for stem, kind in ((form, ""), os.path.splitext(form)):
        if stem in facts.get("settled", ()):
            better = facts["settled"][stem] + kind
            return name if better == form else better
    # On a Mac in the game's own language Höhle is no Chinese name that was taken for UTF-8, and neither is a smiley
    utf8 = codec in EAST_ASIA and (codec != read_as or max(form, default="") < "\u0800" and not _one_language(form))
    found = []
    for raw in as_bytes(form, read_as, utf8) if read_as and name else ():
        try:
            better = raw.decode(codec)
        except UnicodeDecodeError:
            continue
        # No byte that is no character there, and never a way into another folder
        if not (re.search("[\uf8f0-\uf8f3]", better) or
                re.search(r"[\\/\0]", better) and not re.search(r"[\\/]", form)):
            # The first one, or from Japan the first word: rather one without kana, which rarely stand among others
            no_word = read_as == "cp932" and not _natural(raw, codec)
            found.append((no_word, read_as == "cp932" and bool(KANA.search(better)), better))
    better = min(found, key=lambda one: one[:2])[2] if found else name
    return name if plain(better, "NFC") == plain(form, "NFC") else better


def place(name, facts):
    """The right name, with the folders that it needs. A translated game asks for 能力表 as an English PC reads it, which
    is ”\\—Í•\\: the second half of 能 and 表 is a backslash there. The engine looks for —Í• in the folder ”."""
    better = right_name(name, facts)
    if not facts.get("halves") or "\\" not in better:
        return better
    stem, kind = re.fullmatch(r"(.*?)(\.[^.\\]*)?", better, re.S).groups("")  # the end isn't one if a folder is in it
    parts = re.split(r"(?<=[^\0-\x7f])\\", stem)
    parts = parts[:-1] if not parts[-1] else parts
    return better if {"", ".", ".."} & set(parts) else "/".join(parts) + kind


def readable(name, facts):
    """The name of a program or a folder as a person can read it; "" when it is garbled and can't be put right."""
    if not name or not _is_garbled(name):
        return name
    better = right_name(name, facts)
    return "" if better == name else better


def wrong(facts):
    """Do names have to be put right before the game can be played?"""
    return bool(facts.get("names_garbled") or facts.get("names_unclear"))


def put_right(folder, facts):
    """Rename what is in a copy of the game. When the right names are only a guess, the files get both: a wrong name that
    nobody asks for does no harm, but a right one that is gone would stop the game. (A clone takes no space on APFS.)"""
    work = clone if facts.get("names_guessed") else os.rename
    for top, folders, names in os.walk(folder, topdown=False) if wrong(facts) else ():
        for name in folders + names:
            better = place(name, facts)
            target = os.path.join(top, better)
            if better != name and not os.path.lexists(target) and _made(top, better.split("/")[:-1]):
                _either(work, os.path.join(top, name), target)


def _made(top, folders):
    """Make folders in one another, unless a file or a link has such a name: that could lead out of the copy."""
    for folder in folders:
        top = os.path.join(top, folder)
        if os.path.islink(top) or not os.path.isdir(top):
            try:
                os.mkdir(top)
            except FileExistsError:
                return False
    return True


def odd(folder):
    """The names in a game's folder, without endings, that have more than a to z."""
    names = {composed(name) for _top, folders, files in os.walk(folder)
             for name in (*folders, *(os.path.splitext(file)[0] for file in files))}
    return {name for name in names if not name.isascii() or NUMBERS.search(name)}


def look(folder, texts):
    """The facts for a game whose data is in Unicode, as all are since RPG Maker XP. texts(): the texts in its data,
    among them the names of its files; none when they are encrypted. It is only asked when a name has more than a to
    z."""
    files, said = odd(folder), set()
    for text in texts() if files else ():
        last = re.split(r"[\\/]", unicodedata.normalize("NFC", text))[-1]  # scripts have whole paths, with endings
        said.update((last, os.path.splitext(last)[0]))
    known = {plain(text, "NFC") for text in said}
    fine = {name for name in files if plain(name, "NFC") in known}
    found, sure = _proven(files - fine, said, bool(fine)), True
    guessed = not found and not fine
    if guessed:
        found, sure = _guessed(files)
    facts = {"code_page": None, "names_read_as": None, "settled": {}, "names_garbled": False, "names_guessed": guessed,
             "names_unclear": []}
    if found:
        facts["code_page"], facts["names_read_as"] = found
        facts["settled"] = {**settle(set(encoded(said, found[0])), files, facts), **{name: name for name in fine}}
        changed = sorted(name for name in files if right_name(name, facts) != name)
        facts["names_garbled"], facts["names_unclear"] = bool(changed) and sure, [] if sure else changed
        if not changed:
            facts["code_page"] = facts["names_read_as"] = None
    facts["names_left"] = left(files - fine, facts)
    return facts


def left(files, facts):
    """The garbled names among these that can't be put right."""
    return sorted(name for name in files if right_name(name, facts) == name and
                  (NUMBERS.search(name) or PRIVATE.search(name) or facts["names_garbled"] and _is_garbled(name)))


def encoded(texts, codec):
    for text in texts:
        try:
            yield text.encode(codec)
        except UnicodeEncodeError:
            continue


def _proven(files, said, some_are_right):
    """(code page of the names in the archive, the one that they were read in): the pair that makes most names some that
    the game's data has.

    Both can be the same one: a Mac in the game's own language only changes a few signs, and writes numbers for the
    characters that it doesn't know. One name is enough to prove that. For two different ones it takes two names when
    others are right as they are, so that a file that nobody uses doesn't count. And then single characters prove
    nothing: a game in which the player types a name has all kana in its data."""
    read = {codec: [[raw.lower() for raw in as_bytes(name, codec)] for name in files]
            for codec in ((*ALL_CODE_PAGES, *GARBLED) if files else ())}
    some_are_right, found = some_are_right or language(files), []
    for codec in (*CODE_PAGES, *DOS) if files else ():
        wanted = {form.lower() for raw in encoded(said, codec) for form in (raw, lossy(raw)) if len(raw) > 1}
        longer = {raw for raw in wanted if len(raw) > 2} if some_are_right else wanted
        for read_as in (codec, *(one for one in read if one != codec)):
            names = wanted if read_as == codec else longer
            hits = sum(any(raw in names for raw in raws) for raws in read[read_as])
            if hits > bool(some_are_right and read_as != codec):
                found.append((hits, codec, read_as))
    most = max(found)[0] if found else 0
    # When several have as many, the one that makes most of the other names everyday words
    return max(((codec, read_as) for hits, codec, read_as in found if hits == most), default=None, key=lambda pair: sum(
        any(_natural(raw, pair[0]) for raw in as_bytes(name, pair[1])[:1]) for name in files))


def _guessed(files):
    """(the same without the game's data, whether that is sure): from the names alone, when most of them are no words as
    they are, but would be in another code page."""
    names = [name for name in files if not SIGNS.sub("", name).isascii() or NUMBERS.search(name)]
    own = language(names) if names else None
    if own or not names:  # there may still be a few signs and numbers
        return own and (own, own), False
    found, right = [], sum(bool(PLAIN.fullmatch(name)) for name in names)
    # Characters without a picture (0x80 to 0x9f) come only from programs that take every byte for a character's number
    for read_as in ("latin-1",) if re.search("[\x80-\x9f]", "".join(names)) else (*GARBLED, "cp1252", *EAST_ASIA):
        raws = [raw for name in names for raw in as_bytes(name, read_as, not _one_language(name))[:1]]
        codec = likely_code_page(raws)
        if codec in EAST_ASIA and codec != read_as and (read_as not in EAST_ASIA or right <= len(names) / 4):
            words = [number for number in (_natural(raw, codec) for raw in raws) if number]
            share, number = _everyday(b" ".join(raws).decode(codec, "replace"), codec)
            if len(words) > 2 / 3 * len(names) or share > 0.9 and len(raws) == len(names):
                # Finder in Simplified Chinese loses something of the names from Taiwan, where it writes no numbers
                read = [raw for name in names if not NUMBERS.search(name) for raw in as_bytes(name, read_as)[:1]]
                lost = (codec, read_as) == ("cp950", "gbk") and read and all(raw == lossy(raw) for raw in read)
                found.append((len(raws), len(words) / len(names) + share, (codec, read_as),
                              max(number, sum(words)) >= SURE and not lost))
    # The program read all names in one code page: first the one that has the characters of most, then the best words
    return max(found, key=lambda one: one[:2])[2:] if found else (None, False)


def _is_garbled(name):
    """Is it no word, but would be in another code page?"""
    return bool(not language({name}) and _guessed({name})[0])


def language(names):
    """The code page in which most of these names are words as they are, or None."""
    whole = [SIGNS.sub("", name) for name in names if not NUMBERS.search(name)]
    letters = [re.sub(r"\W", "", name) for name in whole]  # no ™, — and ·, which not every code page there has
    kana = any(map(KANA.search, letters))  # the others: a few words are the same in Japan, China and Taiwan
    words = {codec: (sum(_natural(raw, codec) > 0 for raw in encoded(letters, codec)), kana and codec == "cp932",
                     sum(bool(as_bytes(name, codec, False)) for name in names)) for codec in EAST_ASIA}
    best = max(EAST_ASIA, key=words.get)
    if words[best][0] > 2 / 3 * len(names):
        # Garbled Korean names consist of everyday Chinese characters, too
        korean = best != "cp949" and len(names) > 1 and likely_code_page(list(encoded(letters, best))) == "cp949"
        return None if korean else best
    return next((codec for codec in (*CODE_PAGES[len(EAST_ASIA):], "cp1253") if _words(whole, codec, len(names))), None)


def _natural(raw, codec):
    """How many characters a name has in a code page of East Asia, if they are those of everyday words; else 0. Many
    games from China and Korea have music with Japanese names."""
    if codec not in EAST_ASIA:
        return 0
    text = raw.decode(codec, "replace")
    kana = len(KANA.findall(text)) if codec in ("gbk", "cp949") else 0
    share, number = _everyday(KANA.sub("", text) if kana else text, codec)
    return kana + number if share > 0.9 or not number else 0


def _words(names, codec, number):
    """Are more than half of this number words in a language of Europe?"""
    raws = list(encoded(map(composed, names), codec))
    if codec == "cp1253":  # Greek
        raws = [raw for raw in raws if re.fullmatch("[^a-zΐά-ώ]+|[^a-zΐά-ώ]?[^A-ZΆ-ΏΑ-Ϋ]+", raw.decode(codec))]
    elif codec != "cp1251":
        raws = [raw for raw in raws if _western(raw)]
    return len(raws) > number / 2 and (codec != "cp1251" or likely_code_page(raws) == codec)


def need(facts):
    """The line in the checklist."""
    if facts.get("names_left"):
        return [Need("names", "File names", "package", "warning",
                     "The program that unpacked the game has garbled some of its file names, and not all of them can "
                     "be put right. The game may stop where it needs one of these files. Unpack it again with another "
                     "program, for example The Unarchiver.", files=facts["names_left"][:20])]
    if facts.get("names_garbled"):
        return [Need("names", "File names", "package", "optional",
                     "The game was translated, and looks for some of its files under other names. In the app they have "
                     "these names; the game's own folder stays as it is." if facts.get("translated") else
                     "The program that unpacked the game has garbled some of its file names. They are put right in the "
                     "app; the game's own folder stays as it is.")]
    if facts.get("names_unclear"):
        return [Need("names", "File names", "package", "warning",
                     "Some of the game's file names look as if the program that unpacked the game had garbled them. In "
                     "the app these files also get the names that they probably had. If a picture or sound is missing "
                     "in the game all the same, unpack it again with another program, for example The Unarchiver.",
                     files=facts["names_unclear"][:20])]
    return []
