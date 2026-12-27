"""RPG Maker 2000 and 2003 games, played by EasyRPG Player.

EasyRPG Player is a free rebuild of the engine of these games and plays their files as they are. The app is EasyRPG
Player.app with the game in Contents/Resources/game. Its program is a small shell script that starts the player: the
player learns the folder for the saves only from its command line, and an app that is opened in Finder gets no
arguments. docs/rpgmaker-2000-2003.md has the details, the evidence and the pitfalls.
"""
import codecs
import glob
import lzma
import os
import posixpath
import re
import shlex
import shutil
import struct
import subprocess
import tempfile
import unicodedata
import zipfile
from dataclasses import replace
from pathlib import Path

from .. import macapp, macho, saves as save_folders
from ..language import translate
from ..model import (Action, BootSpec, Game, InputError, Need, PictureSpec, RunSpec, SaveSpec, Source, ToolError,
                     reason)
from ..paths import expand, runtimes_dir
from ..pe import opened
from ..pipeline import sha256

ID, NAME, ALSO = "rpgmaker-2000", "RPG Maker 2000/2003", ("rpgmaker-2003",)

VERSION = "0.8.2"
URL = f"https://easyrpg.org/downloads/player/{VERSION}/easyrpg-player-{VERSION}-macos.app.zip"
SHA256 = "fba2e10147144ca55ce31127a8fe2dcd0ecf5deb748b5da4bfe4ff9690192b0e"  # the file of 2026-12-26, which was tested
SIZE = 15_691_795
# There is no published checksum, and the file was replaced once already. So the makers' signature is what counts.
SIGNED = '=anchor apple generic and identifier "org.easyrpg.player" and certificate leaf[subject.OU] = "Z49RY5S75L"'
PLAYER = "EasyRPG Player"

# The free replacement for the pictures and sounds that came with RPG Maker itself (the "RTP"), CC BY 4.0
RTP_COMMIT = "d6b275261ef14a3f93ba2923aaf808235ec77401"
RTP_URL = f"https://github.com/EasyRPG/RTP/archive/{RTP_COMMIT}.zip"
RTP_SHA256 = "172b45a52631466691046f6b5ec7ae6a5bb38346abec13d3890b710ce90e92e1"
RTP_SIZE = 10_737_759
# The original. Its licence allows playing with it, but not passing it on: so it never goes into an app.
ORIGINAL_RTP = "~/Library/Application Support/Game Transfer/RTP"  # /2000 and /2003
ORIGINAL_RTP_PAGE = "https://www.rpgmakerweb.com/run-time-package"
PACKAGES = ("rpgmaker-2000-rtp", "rpgmaker-2003-rtp")  # what install_package() takes

# Windows files that the player looks at (it never runs them): RPG_RT.exe for the engine's exact version, the opening
# pictures and a font; the others only by their name, which tells it about a patch.
WANTED = {"rpg_rt.exe", "harmony.dll", "ultimate_rt_eb.dll", "dynloader.dll", "accord.dll", "destiny.dll", "warp.dll"}
WINDOWS_TYPES = {".exe", ".dll", ".bat", ".cmd", ".com", ".msi", ".lnk", ".pif", ".scr"}
JUNK = {".ds_store", "thumbs.db", "desktop.ini", "__macosx"}
SAVE = re.compile(r"save\d+\.(lsd|dyn)|save\.lgs", re.I)
DYNRPG = {"dyntextplugin", "kazeparticles", "particleeffects", "dynparams", "game_clock"}  # the player replaces these

# Code pages of Windows: Python's name and the player's. The first ones win when a name fits several.
CODE_PAGES = {"cp932": "ibm-943_P15A-2003", "gbk": "windows-936-2000", "cp950": "Big5", "cp949": "windows-949-2000",
              "cp1252": "ibm-5348_P100-1997", "cp1250": "ibm-5346_P100-1998", "cp1251": "ibm-5347_P100-1998"}
EAST_ASIA = ("cp932", "gbk", "cp950", "cp949")
# What programs in Western countries, and in Central and Eastern Europe, take the names in an old archive for
GARBLED = ("mac_roman", "cp437", "latin-1", "cp850", "cp852", "cp866")

SETTINGS = """[Video]
Fullscreen=0
WindowZoom=3
[Player]
SettingsAutosave=1
StartupLangSelect=never
"""
REPLAY = "title.replay"  # for the picture of the title screen: wait for the opening pictures, take it, close the game
REPLAY_TEXT = "H EasyRPG Player Recording\nV 2 0.8.2\nD 2026-12-26 00:00:00\n" + "".join(
    f"F {frame},TAKE_SCREENSHOT\n" for frame in (150, 300, 600))


# ---- the game's data files -------------------------------------------------------------------------------------------
# RPG_RT.ldb (the database), RPG_RT.lmt (the list of maps) and Map0001.lmu ...: the length of a header, the header, and
# then entries of number, size and data, until number 0. Numbers are stored in groups of 7 bits.
# Damaged data raises IndexError.
def _number(data, at=0):
    """(number, where the next thing begins)"""
    value = 0
    for byte in data[at:at + 5]:  # none is longer
        value, at = value << 7 | byte & 127, at + 1
        if byte < 128:
            return value, at
    raise IndexError("no number")


def _group(data, at=0):
    """({number: data} of one group of entries, where it ends)"""
    out = {}
    while at < len(data):
        number, at = _number(data, at)
        if not number:
            break
        size, at = _number(data, at)
        out[number] = data[at:at + size]
        at += size
    return out, at


def _list(data):
    """The groups of a list: how many there are, then the number and the entries of each. A group's own number is
    put into it as entry 0, which the files never use."""
    return _list_at(data, 0)[0] if data else []


def _list_at(data, at):
    """(the groups of a list, where it ends)"""
    count, at = _number(data, at)
    out = []
    for _ in range(count):
        number, at = _number(data, at)
        group, at = _group(data, at)
        group[0] = number
        out.append(group)
    return out, at


def _open(path, header):
    """(a file's data, where the part after its header begins)"""
    data = path.read_bytes()
    size, at = _number(data)
    if size != len(header):  # the engine and the player only look at the length, too
        raise IndexError("another kind of file")
    return data, at + size


def _entries(path, header):
    """{number: data} of the database or of a map"""
    data, at = _open(path, header)
    out, end = _group(data, at)
    if end > len(data):
        raise IndexError("cut off")
    return out


def _tree(path):
    """(the entries of each map and area, the number of the map that the game begins on or None) of RPG_RT.lmt"""
    data, at = _open(path, "LcfMapTree")
    places, at = _list_at(data, at)
    count, at = _number(data, at)
    for _ in range(count + 1):  # the order in the editor, and which one was open there
        at = _number(data, at)[1]
    first = _group(data, at)[0].get(0x01)
    return places, _number(first)[0] if first else None


def _names(database, tree, maps, maker):
    """{(folder, name in the game's code page)} of the pictures and sounds that the database and the maps name. What
    events show, such as most pictures, isn't looked for: that would mean reading every command of the game."""
    found = set()

    def add(folder, group, *numbers):
        found.update((folder, group[n]) for n in numbers if group.get(n))

    def sound(folder, group, *numbers):  # with volume and speed: a group of its own, the name is its number 1
        for n in numbers:
            name = _group(group.get(n, b""))[0].get(1)
            if name and name != b"(OFF)":
                found.add((folder, name))
    for actor in _list(database.get(0x0B)):
        add("CharSet", actor, 0x03)
        add("FaceSet", actor, 0x0F)
    for skill in _list(database.get(0x0C)):
        sound("Sound", skill, 0x10)
    for enemy in _list(database.get(0x0E)):
        add("Monster", enemy, 0x02)
    for terrain in _list(database.get(0x10)):
        add("Backdrop", terrain, 0x04)
        add("Frame", terrain, 0x15, 0x1F)
        sound("Sound", terrain, 0x0F)
    for animation in _list(database.get(0x13)):
        add("Battle2" if animation.get(0x03) == b"\1" else "Battle", animation, 0x02)
        for moment in _list(animation.get(0x06)):
            sound("Sound", moment, 0x02)
    for chipset in _list(database.get(0x14)):
        add("ChipSet", chipset, 0x02)
    for fighter in _list(database.get(0x20)):
        for pose in _list(fighter.get(0x0A)):
            if (pose.get(0x04) or b"\0") == b"\0":  # otherwise it is an animation
                add("BattleCharSet", pose, 0x02)
        for weapon in _list(fighter.get(0x0B)):
            add("BattleWeapon", weapon, 0x02)
    system = _group(database.get(0x16, b""))[0]
    add("CharSet", system, 0x0B, 0x0C, 0x0D)
    add("GameOver", system, 0x12)
    add("System", system, 0x13)
    if system.get(0x6F) != b"\0":
        add("Title", system, 0x11)
    if maker == 2003:
        add("System2", system, 0x14)
    sound("Music", system, *range(0x1F, 0x27))
    sound("Sound", system, *range(0x29, 0x35))
    for place in tree:
        if place.get(0x0B) == b"\2":
            sound("Music", place, 0x0C)
        if place.get(0x15) == b"\2":
            add("Backdrop", place, 0x16)
    for one in maps:
        if one.get(0x1F) == b"\1":
            add("Panorama", one, 0x20)
    return found


def _plain(name):
    """A file name as the player compares it: without regard to case and to different forms of the same character."""
    return unicodedata.normalize("NFKC", name).casefold().rstrip(" .")


def _files(folder):
    """{folder in lower case: names of its files without extension}"""
    return {name.lower(): [Path(file).stem for file in Source.names(folder / name)]
            for name in Source.names(folder) if (folder / name).is_dir()}


def _has(have, folder, name):
    """Is the file there? A few games name files of another folder: "../Picture/Night" in Battle."""
    place, _, name = posixpath.normpath(f"{folder}/{name}").rpartition("/")
    return _plain(name) in have.get(place.lower(), ())


# ---- which code page -------------------------------------------------------------------------------------------------
PAIR = re.compile(rb"[\x81-\xfe][\x40-\x7e\x80-\xfe]")  # one character in the code pages of East Asia
LATIN = re.compile(rb"[A-Za-z]")
# A word in cp1251: ДОМ, Дом or дом, but not доМ or ДОм; and the quotes, dashes and the like there
RUSSIAN = re.compile(rb"(?<![\xa8\xb8\xc0-\xff])(?:[\xa8\xc0-\xdf]+|[\xa8\xc0-\xdf]?[\xb8\xe0-\xff]+)"
                     rb"(?![\xa8\xb8\xc0-\xff])")
RUSSIAN_MARKS = {0x85, *range(0x91, 0x95), 0x96, 0x97, 0xA0, 0xA9, 0xAB, 0xAE, 0xB0, 0xB9, 0xBB}
ENOUGH = 500  # texts of the game that are looked at to find out its code page
SURE = 50  # characters of East Asia that _likely() needs. With 30 it was never wrong in the measurements
# The commands of an event that say something: number 10110 or 20110 (the next line), depth, length of the text
SPOKEN = re.compile(rb"(?:\xce\x7e|\x81\x9d\x0e)[\x00-\x7f]([\x01-\x7f])")
NUMBERS = re.compile(r"\\(\\|[23][0-7][0-7])")  # what Finder writes for a byte that is no text for it: 128 and up
# Characters that only Apple's code pages for East Asia have, and the bytes that they were read from
APPLE = {"\xa0": b"\xa0", "©": b"\xfd", "™": b"\xfe", "\uf880": b"\x81", "\uf881": b"\x82", "—": b"\x81\x5c",
         "〜": b"\xa1\xab"}


def _likely(texts):
    """The code page that texts in an unknown one are most likely in; None when hardly any has more than a to z.
    Two-byte characters start with other values in each of them. English ones among them (N° 5) are left out."""
    found = [text for text in texts if not text.isascii()]
    raw = b" ".join(text for text in found if _high(text) >= max(2, len(LATIN.findall(PAIR.sub(b"", text)))))
    if not raw or 2 * _high(raw) < _high(b"".join(found)):
        return None
    letters, enough = sum(map(len, RUSSIAN.findall(raw))), 0.9 if len(raw) < 100 else 0.8  # Ukrainian has a few more
    if letters > enough * sum(byte > 127 and byte not in RUSSIAN_MARKS for byte in raw):
        return "cp1251"
    # Dots, quotes and the like are at the same place in the Chinese and the Korean one
    pairs = PAIR.findall(raw)
    pairs = [pair for pair in pairs if not 0xA1 <= pair[0] <= 0xA3] or pairs

    def share(test):
        return sum(map(test, pairs)) / len(pairs) if pairs else 0
    if share(lambda pair: pair[0] < 0xA0) > 0.3:
        return "cp932"
    if share(lambda pair: pair[1] < 0x80) > 0.1:
        return "cp950"
    return "cp949" if share(lambda pair: 0xB0 <= pair[0] <= 0xC8 and pair[1] > 0xA0) > 0.9 else "gbk"


def _high(text):
    return sum(byte > 127 for byte in text)


def _texts(data):
    """The texts in a part of the game's data that have more than a to z: each comes after its own length."""
    found = set()
    for run in re.finditer(rb"(?<![ -\xff])[ -\x7f]*[\x80-\xff][ -\xff]*", data):
        at = run.start()
        for start, size in ((at, data[at - 1] if at else 0), (at + 1, data[at])):  # 32 and more look like a letter
            if 1 < size <= run.end() - start:
                found.add(data[start:start + size])
    return found


def _spoken(events):
    """What people say in events (a part of a map or of the database), as far as it has more than a to z."""
    for hit in SPOKEN.finditer(events):
        end = hit.end() + hit[1][0]
        text = events[hit.end():end]
        if not text.isascii() and events[end:end + 1] == b"\0":  # these commands have no numbers
            yield text


def _code_page(said, files, texts, names):
    """(code page of the game or None, the one its file names were read in, whether it is proven: by files, or by
    enough of the game's texts).

    Old archives have file names as bytes, and don't say in which code page. The same bytes are in the game's data. So
    the code page in which a file's name gives these bytes is the one in which the unpacking program read them; when the
    game's texts are in another one, the names are garbled."""
    by_texts, count = _likely(texts), len(PAIR.findall(b" ".join(texts)))
    some = by_texts and count >= 10
    likely = by_texts if some else _likely([*texts, *(name for _folder, name in names)])
    wanted = {form.lower() for text in said for form in (text, _lossy(text))}
    hits = {codec: sum(any(raw.lower() in wanted for raw in _bytes(name, codec)) for name in files)
            for codec in sorted([*CODE_PAGES, *GARBLED], key=lambda codec: codec != likely)}
    best = max(hits, key=hits.get)
    if not hits[best]:
        return likely, likely, count >= SURE and by_texts in EAST_ASIA
    if best in GARBLED or some or likely == "cp932":  # the one that can't be taken for another
        return likely or "cp1252", best, True
    return best, best, True


def _apples(error):
    """For str.encode(): what to do with a character that the code page doesn't have."""
    char = error.object[error.start]
    if char in APPLE:
        return APPLE[char], error.start + 1
    if "\x80" <= char <= "\x9f":  # what some programs make of a byte that has no character in the code page
        return bytes([ord(char)]), error.start + 1
    raise error


codecs.register_error("gametransfer.apple", _apples)


def _bytes(name, codec):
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


def _lossy(raw):
    """What Finder on a Mac in Simplified Chinese reads instead of another country's text: 標題 from Taiwan becomes 夹媚,
    because it sets the highest bit in the second byte of each character."""
    return PAIR.sub(lambda pair: bytes([pair[0][0], pair[0][1] | 128]), raw)


def _settle(said, files, facts):
    """{name: right name} of the files whose names alone don't tell it, because they have lost something (_lossy) or
    could be two (危 in GBK has the same bytes as Σ in UTF-8). The one that is in the game's data is right."""
    read_as, out = facts["names_read_as"], {}
    lossy = {_lossy(text): text for text in said} if read_as == "gbk" else {}
    for name in files:
        raws = _bytes(name, read_as)
        for raw in [raw for raw in raws if raw in said] or [lossy[raw] for raw in raws if raw in lossy]:
            try:
                right = raw.decode(facts["code_page"])
            except UnicodeDecodeError:
                continue
            if _plain(right) != _plain(_right_name(name, facts)):
                out[name] = right
            break
    return out


def _right_name(name, facts):
    """The name that a file has on a Windows PC of the game's language, which is the one that the player looks for."""
    for stem, kind in ((name, ""), os.path.splitext(name)):
        if stem in facts["settled"]:
            return facts["settled"][stem] + kind
    for raw in _bytes(name, facts["names_read_as"]) if facts["code_page"] and name else ():
        try:
            right = raw.decode(facts["code_page"])
        except UnicodeDecodeError:
            continue
        return right if _plain(right) != _plain(name) else name
    return name


def _title(raw, codec):
    for attempt in ("utf-8-sig", codec or "cp1252", "cp1252"):
        try:
            title = raw.decode(attempt)
        except UnicodeDecodeError:
            continue
        # In a game from East Asia a word that is Greek or the like as UTF-8 is none: 学校 has the same bytes as ѧУ
        if attempt != "utf-8-sig" or codec not in EAST_ASIA or title.isascii() or max(title) >= "\u0800":
            return title
    return raw.decode(codec or "cp1252", "replace")


# ---- recognising -----------------------------------------------------------------------------------------------------
def inspect(source):
    database, tree = source.find("RPG_RT.ldb"), source.find("RPG_RT.lmt")
    if database and tree:
        return _game(source, database, tree)
    encrypted = source.find("RPG_RT.rs1")  # the Maniacs Patch's form of the two
    exe = source.path if source.is_file and _is_engine(source.path) else source.find("RPG_RT.exe")
    if encrypted:
        why = ("The makers of this game have encrypted its files (Maniacs Patch). The Mac version of the engine can't "
               "open them.")
    elif database or tree:
        why = (f"This copy of the game isn't complete: {'RPG_RT.lmt' if database else 'RPG_RT.ldb'} isn't there. "
               "Unpack or download the game again.")
    elif exe and (exe == source.path or not source.is_file) and not _is_packed(exe):
        why = ("This is only the engine of a game made with RPG Maker 2000 or 2003. The game's data, RPG_RT.ldb and "
               "RPG_RT.lmt, has to be in the same folder.")
    else:
        return None
    title = _setup(source.find("RPG_RT.ini")).get("gametitle", b"")
    return Game(engine=ID, engine_name=NAME, title=_title(title, _likely([title])) or source.folder.name,
                folder=source.folder, exe=_program(source), support="experimental", problems=[why],
                evidence=[f"it has {(encrypted or database or tree or exe).name}"])


def _game(source, database, tree):
    exe, setup = _program(source), _setup(source.find("RPG_RT.ini"))
    game = Game(engine=ID, engine_name="RPG Maker 2000", title="", folder=source.folder, exe=exe,
                support="experimental", evidence=["it has RPG_RT.ldb and RPG_RT.lmt"])
    try:
        _look_into(game, _entries(database, "LcfDataBase"), *_tree(tree), setup, _maps(source))
    except (IndexError, KeyError):
        game.problems.append("The game's database (RPG_RT.ldb or RPG_RT.lmt) is damaged or encrypted.")
    except OSError as exc:
        game.problems.append(f"{Path(exc.filename or database).name} can't be read: {reason(exc)}.")
    game.title = game.title or _title(setup.get("gametitle", b""), None) or game.folder.name
    return game


def _maps(source):
    """{number: file}"""
    return {int(path.name[3:7]): path for path in source.files("map[0-9][0-9][0-9][0-9].lmu")}


def _look_into(game, db, places, first, setup, maps):
    """Everything about a game that its data tells. first: the number of the map that it begins on."""
    system, terms, people = _group(db[0x16])[0], _group(db.get(0x15, b""))[0], _list(db.get(0x0B))
    maker = 2003 if _number(system.get(0x0A) or b"\0")[0] == 2003 else 2000
    game.engine, game.engine_name = f"rpgmaker-{maker}", f"RPG Maker {maker}"
    game.engine_version = _version(game.exe)
    game.evidence.append(f"its database is one of RPG Maker {maker}")
    files = _files(game.folder)
    odd = {name for stems in files.values() for name in stems if not name.isascii() or "\\" in name}
    # The maps: what they show, what is said there, and the texts in which every file that the game uses is named
    heads, talk, said = [], [*_spoken(db.get(0x19, b""))], set().union(*map(_texts, db.values())) if odd else set()
    gone = ({place[0] for place in places if place.get(0x04) == b"\1"} | {first}) & set(range(1, 10_000)) - set(maps)
    for number, path in maps.items():
        try:
            one = _entries(path, "LcfMapUnit")
        except IndexError:
            gone.add(number)
            continue
        heads.append({entry: one[entry] for entry in (0x01, 0x1F, 0x20) if one.get(entry)})
        said |= _texts(one.get(0x51, b"")) if odd else set()
        talk += _spoken(one.get(0x51, b"")) if len(talk) < ENOUGH else ()
    names = _names(db, places, heads, maker)

    title = setup.get("gametitle", b"")
    texts = [title, *(one.get(0x01, b"") for one in people), *(terms.get(n, b"") for n in range(0x6E, 0x9A)), *talk]
    codec, read_as, proven = _code_page(said, odd, texts, names)
    facts = game.facts = {"maker": maker, "code_page": codec, "encoding": CODE_PAGES[codec] if proven else None,
                          "names_read_as": read_as, "settled": {}, "maps": len(gone.union(maps)),
                          "maps_gone": [f"Map{number:04}.lmu" for number in sorted(gone)]}
    facts["settled"] = _settle(said, odd, facts) if codec else {}
    own = game.exe.stem if game.exe and game.exe.stem.lower() != "rpg_rt" else game.folder.name
    game.title = _title(title, codec or _likely([title])) or _right_name(own, facts)
    right = {place: {name: _right_name(name, facts) for name in stems} for place, stems in files.items()}
    facts["names_garbled"] = any(old != new for stems in right.values() for old, new in stems.items())
    facts.update(_missing(db, system, heads, names, codec or "cp1252", setup.get("fullpackageflag") == b"1",
                          {place: set(map(_plain, stems.values())) for place, stems in right.items()}))
    if first in gone:
        game.problems.append(f"The map that the game begins on (Map{first:04}.lmu) is missing or damaged, so this copy "
                             "of the game isn't complete. Unpack or download the game again.")


def _missing(db, system, heads, names, codec, says_complete, have):
    """The files that the game names and doesn't have, those that it surely uses first."""
    def shown(entry):
        return f"{entry[0]}/{entry[1].decode(codec, 'replace')}"
    missing = {(place, name) for place, name in names if not _has(have, place, name.decode(codec, "replace"))}
    chipsets = {chipset[0]: chipset.get(0x02) for chipset in _list(db.get(0x14))}
    used = {("ChipSet", chipsets.get(_number(head.get(0x01, b"\1"))[0])) for head in heads}
    used |= {(place, system.get(n)) for place, n in (("System", 0x13), ("Title", 0x11))}
    # A game that says it is complete may still name files that it never uses: those of an empty project.
    return {"says_complete": says_complete, "needs_rtp": bool(missing & used if says_complete else missing),
            "missing": sorted(map(shown, missing & used)) + sorted(map(shown, missing - used))}


def _setup(path):
    """RPG_RT.ini as {key in lower case: bytes}: which code page its title is in isn't known yet."""
    try:
        lines = path.read_bytes().splitlines() if path else []
    except OSError:
        return {}
    pairs = [line.partition(b"=") for line in lines if b"=" in line]
    return {key.strip().lower().decode("latin-1"): value.strip() for key, _is, value in reversed(pairs)}


def _program(source):
    """The game's engine: RPG_RT.exe, or a renamed one, which has the engine's opening picture or font inside."""
    named = source.find("RPG_RT.exe")
    programs = [named] if named else source.programs() if source.is_file else []
    programs += [p for p in Source(source.folder).programs() if p not in programs]
    return next((p for p in programs if p == named or _is_engine(p)), programs[0] if len(programs) == 1 else None)


def _is_engine(path):
    program = opened(path)
    if not program:
        return False
    with program:
        return bool(program.resources("XYZ")) or any(name == "EXFONT" for name, _data in program.resources(2))


def _is_packed(path):
    """Is the whole game inside this program (Enigma Virtual Box)?"""
    program = opened(path)
    if not program:
        return False
    with program:
        return program.has_section(".enigma1", ".enigma2")


def _version(exe):
    program = opened(exe) if exe else None
    if not program:
        return None
    with program:
        numbers = re.findall(r"\d+", program.version().get("FileVersion", ""))
    return ".".join(numbers[:4]) or None


# ---- the checklist ---------------------------------------------------------------------------------------------------
def needs(game, config):
    ready = _player(runtimes_dir()).is_dir()
    out = [Need("easyrpg", f"EasyRPG Player {VERSION}", "engine", "ready",
                "The Mac version of the game's engine is ready." if ready else
                f"The Mac version of the game's engine will be downloaded once ({SIZE / 1e6:.0f} MB).",
                "Keys while playing: fn-F1 for the settings (volume, keys, window), fn-F4 for the full screen.",
                version_needed=VERSION)]
    gone = game.facts.get("maps_gone")
    if gone:
        out.append(Need("maps", "Maps", "package", "warning", "Some of the game's maps are missing or damaged "
                        f"({len(gone)} of {game.facts['maps']}), so this copy of the game may not be complete. The game "
                        "stops where it needs one of them.", files=gone[:40]))
    if game.facts.get("needs_rtp"):
        out.append(_rtp_need(game))
    if game.facts.get("names_garbled"):
        out.append(Need("names", "File names", "package", "optional",
                        "The program that unpacked the game has garbled some of its file names. They are put right in "
                        "the app; the game's own folder stays as it is."))
    return out + _patches(game)


def _rtp_need(game):
    maker, missing = game.facts["maker"], game.facts["missing"]
    name, folder = f"RPG Maker {maker} RTP", f"{ORIGINAL_RTP}/{maker}"
    if expand(folder).is_dir():
        return Need("rtp", name, "package", "ready", "The game relies on pictures and sounds that came with RPG Maker. "
                    f"They are on this Mac ({folder}).", files=missing[:40])
    text = ("The game relies on pictures and sounds that came with RPG Maker and aren't all in its folder. A free "
            "replacement is put into the app. It has everything for maps, people and menus, but only few monsters, "
            "battle backgrounds and pieces of music, so some things may be missing or look different.")
    if not _rtp(runtimes_dir()).is_dir():
        text += f" It will be downloaded once ({RTP_SIZE / 1e6:.0f} MB)."
    return Need("rtp", name, "package", "warning", text, files=missing[:40], action=Action(
                    f"rpgmaker-{maker}-rtp", "Get the original",
                    "With the original package nothing is missing. RPG Maker's makers offer it as a free download for "
                    f"playing games. Download the one for RPG Maker {maker}, and add the file here. It stays on this "
                    "Mac: its licence doesn't allow passing it on, so it isn't put into the app.",
                    url=ORIGINAL_RTP_PAGE, install_dir=folder, accept_extensions=["exe", "zip"]))


def _patches(game):
    """What was built into the game or put next to it for Windows, and videos."""
    have = {p.name.lower(): p.name for p in game.folder.iterdir()}
    out = []

    def add(name, id_, status, text, files=()):
        out.append(Need(id_, name, "plugin", status, text, files=sorted(files)[:40]))
    if "accord.dll" in have:
        add("Maniacs Patch", "maniacs", "warning", "The game uses the Maniacs Patch. The Mac version of the engine "
            "knows most of it, but not everything.", [have["accord.dll"]])
    if "destiny.dll" in have:
        add("Destiny Patch", "destiny", "unsupported", "The game uses the Destiny Patch. The Mac version of the engine "
            "can't run its scripts, so parts of the game won't work.", [have["destiny.dll"]])
    plugins = _inside(game.folder, have.get("dynplugins"), ".dll")
    others = [p for p in plugins if Path(p).stem.lower() not in DYNRPG]
    if others:
        add("DynRPG", "dynrpg", "unsupported", "The game uses DynRPG add-ons that have no Mac version "
            f"({len(others)}). What they change, often the battles or the menus, won't work.", others)
    elif "dynloader.dll" in have:
        add("DynRPG", "dynrpg", "warning", "The game uses DynRPG. The Mac version of the engine knows only a part of "
            "it.", plugins or [have["dynloader.dll"]])
    libraries = [name for low, name in have.items() if low.endswith(".dll") and low not in WANTED]
    if libraries:
        add("Windows add-ons", "libraries", "optional", f"The game brings add-ons that only work on Windows "
            f"({len(libraries)}). The Mac version of the engine plays the game without them.", libraries)
    videos = _inside(game.folder, have.get("movie"), ".avi", ".mpg", ".mpeg")
    if videos:
        add("Videos", "videos", "warning", f"The game has videos ({len(videos)}). The Mac version of the engine can't "
            "play them yet and goes on without them.", videos)
    return out


def _inside(folder, name, *types):
    if not name or not (folder / name).is_dir():
        return []
    return sorted(f"{name}/{p.name}" for p in (folder / name).iterdir() if p.suffix.lower() in types)


# ---- the runtime -----------------------------------------------------------------------------------------------------
def _player(runtimes):
    return Path(runtimes) / "easyrpg" / VERSION / f"{PLAYER}.app"


def _rtp(runtimes):
    return Path(runtimes) / "easyrpg-rtp" / RTP_COMMIT[:7]


def prepare(game, ctx):
    """{"player": EasyRPG Player.app, "rtp": the free RTP or None}"""
    player, rtp = _player(ctx.runtimes), _rtp(ctx.runtimes)
    if not player.is_dir():
        _fetch(ctx, URL, None, "Downloading EasyRPG Player", player, _checked_player)
    if game.facts["needs_rtp"] and not rtp.is_dir():
        _fetch(ctx, RTP_URL, RTP_SHA256, "Downloading the free RTP", rtp, lambda folder, archive, ctx: folder /
               f"RTP-{RTP_COMMIT}")
    return {"player": player, "rtp": rtp if game.facts["needs_rtp"] else None}


def _fetch(ctx, url, checksum, message, target, find):
    """Download an archive and put what find() returns out of it at target. Nothing half done is ever there."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".unpack-", dir=target.parent) as work:
        archive, folder = Path(work) / "archive.zip", Path(work) / "files"
        ctx.download(url, archive, checksum, message)
        done = subprocess.run(["/usr/bin/ditto", "-x", "-k", str(archive), str(folder)], capture_output=True, text=True)
        if done.returncode:
            raise ToolError("The downloaded archive can't be unpacked. Is the disk full?", done.stderr[-2000:])
        try:
            find(folder, archive, ctx).rename(target)
        except OSError:
            if not target.is_dir():  # otherwise another conversion was faster
                raise


def _checked_player(folder, archive, ctx):
    app = folder / f"{PLAYER}.app"
    done = subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", SIGNED, str(app)],
                          capture_output=True, text=True)
    if done.returncode or macapp.info(app).get("CFBundleShortVersionString") != VERSION:
        raise ToolError("The downloaded EasyRPG Player doesn't have its makers' signature, so it isn't used.",
                        done.stderr)
    if sha256(archive) != SHA256:
        ctx.log(f"EasyRPG has replaced the file of {VERSION} since it was tested; the signature is good.")
    return app


# ---- the original RTP ------------------------------------------------------------------------------------------------
def install_package(kind, path):
    """Unpack the official installer of the RTP, which the user has downloaded, for this Mac's games."""
    source, maker = Path(path).expanduser().absolute(), kind.split("-")[1]
    target = expand(f"{ORIGINAL_RTP}/{maker}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".unpack-", dir=target.parent) as work:
        count = 0
        try:
            for folder, name, data in _installer_files(_installer(source), f"RPG MAKER {maker} Runtime Package"):
                file = Path(work) / maker / folder / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(data)
                count += 1
        except (EOFError, LookupError, RuntimeError, ValueError, lzma.LZMAError, struct.error, zipfile.BadZipFile):
            count = 0
        if not count:
            raise InputError(f"{source.name} isn't the official RTP installer for RPG Maker {maker}, or the download "
                             "is damaged.")
        if not target.exists():
            (Path(work) / maker).rename(target)
        for file in sorted((Path(work) / maker).rglob("*.*")):  # there is a folder already: only what it doesn't have
            there = target / file.relative_to(Path(work) / maker)
            there.parent.mkdir(parents=True, exist_ok=True)
            if not there.exists():
                file.rename(there)
    return {"ok": True, "kind": kind, "installed_to": str(target), "version": maker, "source": source.name}


def _installer(path):
    if zipfile.is_zipfile(path) and path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            return archive.read(next((n for n in archive.namelist() if n.lower().endswith(".exe")), ""))
    return path.read_bytes()


def _installer_files(data, product):
    """(folder, name, content) of the files that an installer made with NSIS 2 puts into the program's folder. After the
    Windows program come a header, with the installer's commands and texts, and the files, each packed by itself."""
    def unpacked(at):
        size = struct.unpack_from("<I", data, at)[0]
        raw, at = data[at + 4:at + 4 + (size & 0x7FFFFFFF)], at + 4 + (size & 0x7FFFFFFF)
        if size >> 31:
            rest, lc = divmod(raw[0], 9)
            settings = {"id": lzma.FILTER_LZMA1, "dict_size": struct.unpack_from("<I", raw, 1)[0], "lc": lc,
                        "lp": rest % 5, "pb": rest // 5}
            raw = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[settings]).decompress(raw[5:])
        return raw, at
    header, files = unpacked(data.index(b"\xef\xbe\xad\xdeNullsoftInst") + 24)
    commands, count, texts, _count, end = struct.unpack_from("<5I", header, 20)
    if product.encode() not in header[texts:end]:
        raise ValueError("another program's installer")
    folder = None
    for i in range(count):
        command, first, second, third = struct.unpack_from("<4I", header, commands + 28 * i)
        if command == 11 and second:  # go to a folder: a variable (3 bytes, the program's folder) and a name
            folder = re.fullmatch(rb"\xfd..\\(\w+)", header[texts + first:].split(b"\0", 1)[0], re.S)
        elif command == 20 and folder:  # write a file
            name = header[texts + second:].split(b"\0", 1)[0].decode("cp1252")
            if not re.search(r"[\\/:]", name):
                yield folder[1].decode(), name, unpacked(files + third)[0]


# ---- building --------------------------------------------------------------------------------------------------------
def build(game, runtime, app, ctx):
    app.start_from(runtime["player"])
    shutil.rmtree(app.contents / "_CodeSignature", ignore_errors=True)
    (app.contents / "CodeResources").unlink(missing_ok=True)  # Apple's check of the original app
    player = app.macos / app.executable
    app.info.update({"LSMinimumSystemVersion": macho.minimum_macos(player, "arm64") or "11.0",
                     "LSArchitecturePriority": ["arm64", "x86_64"], "LSRequiresNativeExecution": True,
                     "CFBundleGetInfoString": f"{game.title}, played by {PLAYER} {VERSION} (easyrpg.org)"})
    app.executable = "start"
    app.write("MacOS/start", _launcher(game, player.name, bool(runtime["rtp"])), 0o755)
    app.write("Resources/config.ini", SETTINGS)
    app.write(f"Resources/{REPLAY}", REPLAY_TEXT)
    app.write("Resources/About.txt", _about(game, runtime))
    if runtime["rtp"]:
        app.copy(runtime["rtp"], "Resources/rtp")
    _copy(game, app.resources / "game", ctx)
    macapp.own_links(app.resources / "game")


def _own_files(game):
    """[(path, name in the app)] of what the game itself consists of: no saves, no other Windows programs."""
    out = []
    for path in sorted(game.folder.iterdir()):
        low = path.name.lower()
        if low in JUNK or low.startswith("._") or SAVE.fullmatch(low) or path == game.exe:
            continue
        if path.suffix.lower() in WINDOWS_TYPES and low not in WANTED:
            continue
        out.append((path, path.name))
    return out + ([(game.exe, "RPG_RT.exe")] if game.exe else [])  # the player knows it only by this name


def _copy(game, target, ctx=None):
    """The game's own files, with their right names. Clones, so they take no space when the disk is the same."""
    files, target = _own_files(game), Path(target)
    target.mkdir(parents=True)
    for i, (src, name) in enumerate(files):
        if ctx:
            ctx.stage("Copying the game", i / len(files))
        macapp.clone(src.resolve(), target / name)
    for top, folders, names in os.walk(target, topdown=False):
        for name in folders + names:
            better = _right_name(name, game.facts)
            if better != name and not (Path(top) / better).exists():
                (Path(top) / name).rename(Path(top) / better)


def _launcher(game, player, has_rtp):
    """The app's program. Everything that depends on the user is found out when it runs: the home folder, the saves
    (their folder may be a link to a disk that isn't connected now)."""
    def in_home(folder):
        return '"$HOME/"' + shlex.quote(folder[2:])
    options = f" --encoding {game.facts['encoding']}" if game.facts["encoding"] else ""
    rtp = f"{in_home(ORIGINAL_RTP)}/{game.facts['maker']}" + (":rtp" if has_rtp else "")
    gone = translate("The folder with the saves of this game can't be used now. If it is on a disk that isn't "
                     "connected, connect the disk and open the game again.")
    return f"""#!/bin/sh
# Starts the game with {PLAYER}. Made by Game Transfer.
here=$(cd "${{0%/*}}" && pwd) && cd "$here/../Resources" || exit 1
saves={in_home(saves(game).folder)}
settings={in_home(_settings(game))}
log={in_home(_log(game))}
if ! mkdir -p "$saves" 2>/dev/null || ! [ -w "$saves" ] || ! ls "$saves" >/dev/null 2>&1; then
  why={shlex.quote(gone)}
  /usr/bin/osascript -e 'on run {{why, title}}' -e 'display alert title message why as critical' -e 'end run' "$why

$(readlink "$saves" || printf %s "$saves")" {shlex.quote(game.title)} >/dev/null 2>&1
  exit 1
fi
mkdir -p "$settings" "${{log%/*}}"
[ -e "$settings/config.ini" ] || cp config.ini "$settings/config.ini"
exec "$here/"{shlex.quote(player)} --project-path game --save-path "$saves" --config-path "$settings" \\
  --log-file "$log" --no-log-color --rtp-path {rtp}{options} "$@"
"""


def _about(game, runtime):
    text = (f"This app plays \u201c{game.title}\u201d with {PLAYER} {VERSION}. The game belongs to its authors.\n\n"
            f"{PLAYER} is free software under the GNU General Public License, version 3: https://easyrpg.org\n"
            f"Its source code: https://easyrpg.org/downloads/player/{VERSION}/\n")
    if runtime["rtp"]:
        text += ("\nThe folder rtp has EasyRPG's free replacement for the pictures and sounds of RPG Maker, under the "
                 "Creative Commons\nAttribution 4.0 International license. Its authors: rtp/AUTHORS.md. "
                 "https://github.com/EasyRPG/RTP\n")
    return text


# ---- saves, test start, playing --------------------------------------------------------------------------------------
def saves(game):
    seed = sorted((p for p in game.folder.iterdir() if SAVE.fullmatch(p.name) and p.is_file()), key=lambda p: p.name)
    return SaveSpec(save_folders.default_folder(game), seed=seed, windows="Save01.lsd and so on in the game's folder")


def _settings(game):
    return save_folders.default_folder(game).replace("/Saves/", "/Profiles/", 1)


def _log(game):
    return f"~/Library/Logs/Game Transfer/{Path(save_folders.default_folder(game)).name}.log"


def boot(game):
    args = ["--no-pause-focus-lost"]  # or it stands still as soon as another window is clicked
    spec = BootSpec(args=args, failures=[(r"^Error: ", "it stopped with an error message")], markers=[
        ("data", r"Engine configured as:", "it read the game's data"),
        ("title", r"Resolution changed to \d|Loaded Map ", "it reached its first screen")],
        picture=PictureSpec(files=glob.escape(save_folders.default_folder(game)[2:]) + "/screenshot_*.png",
                            args=args + ["--replay-input", REPLAY]),
        # both: MIDI music doesn't go through SDL, and SDL opens the sound device even with --no-audio
        mute_args=["--no-audio"], mute_env={"SDL_AUDIO_DRIVER": "dummy"})
    # SDL's driver without windows. The player takes its pictures from memory, so it makes them just the same.
    spec.quiet = replace(spec, env={"SDL_VIDEO_DRIVER": "dummy"}, screen=False, sure=True)
    return spec


def run(game, runtime, saves_folder, work):
    """The player with the Windows game's folder. It writes nothing there."""
    settings, log = expand(_settings(game)), expand(_log(game))
    for folder in (settings, log.parent):
        folder.mkdir(parents=True, exist_ok=True)
    if not (settings / "config.ini").exists():
        (settings / "config.ini").write_text(SETTINGS, encoding="utf-8")
    folder = game.folder
    if game.facts["names_garbled"]:
        folder = Path(work) / "game"
        _copy(game, folder)
    rtp = [str(expand(f"{ORIGINAL_RTP}/{game.facts['maker']}"))] + ([str(runtime["rtp"])] if runtime["rtp"] else [])
    argv = [str(runtime["player"] / "Contents/MacOS" / PLAYER), "--project-path", str(folder), "--save-path",
            str(saves_folder), "--config-path", str(settings), "--log-file", str(log), "--no-log-color", "--rtp-path",
            ":".join(rtp)]
    if game.facts["encoding"]:
        argv += ["--encoding", game.facts["encoding"]]
    if game.exe and folder == game.folder and game.exe.name.lower() != "rpg_rt.exe":
        argv += ["--engine-path", game.exe.name]
    return RunSpec(argv)
