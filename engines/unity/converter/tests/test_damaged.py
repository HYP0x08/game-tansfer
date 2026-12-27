"""Games with files that are incomplete, damaged or encrypted: what people are told about them. Made-up games only.

    python3 -m unittest tests.test_damaged
"""
import contextlib
import io
import json
import os
import shutil
import struct
import tempfile
import unittest
from pathlib import Path

from gameport import bundle, preflight, report
from gameport.convert import convert, explain
from gameport.inspect_game import InputError, blockers, inspect
from gameport.typetree import Reader, SerializedFile

try:
    from test_bundle import PACKED_NODES, packed_game, serialized, unityfs
    from test_inspect import windows_game
except ImportError:  # python3 -m unittest tests.test_damaged
    from tests.test_bundle import PACKED_NODES, packed_game, serialized, unityfs
    from tests.test_inspect import windows_game

PACK = "data.unity3d"
INCOMPLETE = "The game's files are incomplete or damaged: {}. Unpack or download the game again."
UNREADABLE = ("The game's file {} can't be read. If it is damaged, unpack or download the game again. If it is "
              "encrypted, the game can't be converted.")


def windows_dll(used=512, machine=0x8664):
    """An x64 PE file with one section. `used` of its 512 bytes in the file count, the others fill it up."""
    head = bytearray(1024)
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, 0x80)
    struct.pack_into("<4sHH", head, 0x80, b"PE\0\0", machine, 1)
    struct.pack_into("<H", head, 0x94, 240)  # the optional header; the section table follows
    struct.pack_into("<8sIIII", head, 0x98 + 240, b".text", used, 0x1000, 512, len(head))
    return bytes(head) + (b"\xc3" * used).ljust(512, b"\0")


def main_file(scenes, payload=600):
    """globalgamemanagers of a game with that many scenes. The list of their paths is what BuildSettings begins with."""
    first = struct.pack("<i", scenes)
    for i in range(scenes):
        path = f"Assets/{'x' * i}.unity".encode()
        first += struct.pack("<i", len(path)) + path + bytes(-len(path) % 4)
    return serialized([141, 48, 1], payload=payload, first=first, refers_to=[
        "globalgamemanagers.assets", "Library/unity default resources", "Resources/unity_builtin_extra",
        "resources.assets"])


class DamagedGameTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.packed = packed_game(self.root / "packed", PACKED_NODES)
        self.loose = windows_game(self.root / "loose", 22, "2022.3.1f1") / "Game_Data"
        (self.loose / "Resources").mkdir()
        (self.loose / "globalgamemanagers").write_bytes(main_file(2))
        for name, refers_to in {
                "globalgamemanagers.assets": [], "level0": ["globalgamemanagers.assets"],
                "level1": ["sharedassets1.assets"],
                "sharedassets1.assets": ["sharedassets0.assets", "Library/unity default resources"],
                "sharedassets0.assets": ["sharedassets1.assets"], "resources.assets": [],
                "Resources/unity_builtin_extra": [], "Resources/unity default resources": []}.items():
            (self.loose / name).write_bytes(serialized([48, 1, 72, 43], payload=300, refers_to=refers_to))

    def says(self, data):
        """What people are told about the game: the same for its folder and for the *_Data folder in it."""
        told = []
        for chosen in (data.parent, data):
            try:
                inspect(chosen)
                told.append(None)
            except InputError as exc:
                told.append(str(exc))
        self.assertEqual(told[0], told[1])
        return told[0]

    def check(self, data, name, content, expected):
        """The game with that content in the file `name`; the file is as before afterwards."""
        path = data / name
        before = path.read_bytes()
        path.write_bytes(content)
        try:
            self.assertEqual(self.says(data), expected and expected.format(path.name), (name, len(content)))
        finally:
            path.write_bytes(before)

    def test_whole_games_have_nothing_wrong(self):
        for data in (self.packed, self.loose):
            self.assertIsNone(self.says(data))
            self.assertEqual((blockers(inspect(data)), inspect(data)["unreadable_bundles"]), ([], []))

    def test_a_pack_that_ends_too_early(self):
        for whole in (unityfs(PACKED_NODES), unityfs(PACKED_NODES, at_end=True), unityfs(PACKED_NODES, kind=0)):
            for length in [*range(0, 200), *range(200, len(whole), 197), len(whole) - 1]:
                self.check(self.packed, PACK, whole[:length], INCOMPLETE)

    def test_a_loose_file_that_ends_too_early(self):
        for name in ("globalgamemanagers", "globalgamemanagers.assets", "level1", "sharedassets0.assets",
                     "resources.assets", "Resources/unity_builtin_extra"):
            whole = (self.loose / name).read_bytes()
            for length in [*range(0, len(whole), 23), len(whole) - 1]:
                self.check(self.loose, name, whole[:length], INCOMPLETE)

    def test_space_that_was_never_filled(self):
        self.check(self.packed, PACK, bytes(5000), INCOMPLETE)
        for name in ("globalgamemanagers", "level0"):
            self.check(self.loose, name, bytes(5000), INCOMPLETE)

    def test_objects_that_were_never_written(self):
        """A tool that reserves the space first and then stops can leave a hole in the middle of a file."""
        for name, number, expected in (("globalgamemanagers", 2, INCOMPLETE), ("sharedassets0.assets", 3, INCOMPLETE),
                                       ("sharedassets0.assets", 2, INCOMPLETE),  # a GameObject
                                       ("sharedassets0.assets", 4, None)):  # a Mesh may well begin with zeros
            whole = (self.loose / name).read_bytes()
            hole = whole.index(bytes([number]) * 100)  # its bytes in serialized()
            self.check(self.loose, name, whole[:hole] + bytes(300) + whole[hole + 300:], expected)

    def test_objects_with_nothing_in_them(self):
        """Some of a game's managers have no contents, so the place of the last one may be past the end. A shader
        without anything, even a name, is up to 96 zeros."""
        def with_place(file, path_id, size, start=None):
            whole, o = bytes(file.data), file.objects[path_id]
            entry = struct.pack("<qqI", path_id, o["start"] - file.data_offset if start is None else start, size)
            return whole[:o["table_pos"]] + entry + whole[o["table_pos"] + len(entry):]
        file = SerializedFile(self.loose / "globalgamemanagers")
        end = file.objects[3]["start"]
        self.check(self.loose, "globalgamemanagers",
                   with_place(file, 3, 0, end - file.data_offset + 16)[:end], None)
        file = SerializedFile(self.loose / "sharedassets0.assets")
        start = file.objects[1]["start"]
        for size, expected in (96, None), (300, INCOMPLETE):
            content = with_place(file, 1, size)
            self.check(self.loose, "sharedassets0.assets", content[:start] + bytes(size) + content[start + size:],
                       expected)

    def test_blocks_that_were_never_written(self):
        """An unfinished download of a pack: the first bytes are there, with the list of its blocks, and at its end is
        only the space that was reserved."""
        for kind, expected in (3, INCOMPLETE), (1, INCOMPLETE), (0, None):  # packed (LZ4, LZMA), or as they are
            whole = unityfs(PACKED_NODES, kind=kind)
            (self.packed / PACK).write_bytes(whole)
            with bundle.Bundle(self.packed / PACK) as b:
                places = [(place, size) for _start, _whole, place, size, _flags in b.blocks]
            self.assertGreater(len(places), 2)
            for place, size in places[-1], places[1]:
                self.check(self.packed, PACK, whole[:place] + bytes(size) + whole[place + size:], expected)
            self.check(self.packed, PACK, whole[:places[1][0]] + bytes(len(whole) - places[1][0]),
                       expected or UNREADABLE)

    def test_files_that_are_missing(self):
        """What a game's files name is there: its scenes, and the files that these need in turn."""
        for name in ("globalgamemanagers.assets", "level0", "level1", "sharedassets1.assets", "sharedassets0.assets",
                     "resources.assets", "Resources/unity_builtin_extra"):
            path = self.loose / name
            path.rename(self.root / "away")
            self.assertEqual(self.says(self.loose), INCOMPLETE.format(path.name))
            (self.root / "away").rename(path)
        (self.loose / "Resources/unity default resources").unlink()  # the Mac player brings its own
        self.assertIsNone(self.says(self.loose))

    def test_files_of_an_earlier_version(self):
        """A new version of a game was unpacked over an old one with more scenes. Nothing opens what is left of it."""
        old = serialized([1, 48], fmt=21)
        for content in (old, old[:-1], b"", b"a map in the game's own format", bytes(range(1, 256)) * 9):
            for data, names in (self.loose, ("level2", "sharedassets7.assets")), \
                    (self.packed, ("level0", "sharedassets7.assets", "globalgamemanagers.assets")):
                for name in names:
                    (data / name).write_bytes(content)
                self.assertIsNone(self.says(data), content[:20])
                self.assertEqual(inspect(data)["unreadable_bundles"], [])
        self.assertEqual(self.says(self.loose), None)
        # one that can be read may be from another version of Unity, and its shaders have other layouts
        for data in self.loose, self.packed:
            before = inspect(data)
            (data / "sharedassets7.assets").write_bytes(serialized([48, 329]))
            self.assertEqual(inspect(data), before)
        # without the list of scenes nobody can tell: then each file with such a name counts
        for content in serialized([141, 48], payload=300), main_file(2).replace(b".unity", b".level"):
            (self.loose / "globalgamemanagers").write_bytes(content)
            self.assertEqual(self.says(self.loose), UNREADABLE.format("level2"))

    def test_a_packed_version_over_a_loose_one(self):
        """Unity looks into data.unity3d first, for each of its files."""
        whole = inspect(self.packed)
        for content in serialized([141, 48, 329]).replace(b"6000.0.62f1", b"2022.3.10f1"), b"", b"something else":
            for name in "globalgamemanagers", "level0":
                (self.packed / name).write_bytes(content)
            self.assertEqual(inspect(self.packed), whole)
        self.check(self.packed, PACK, (self.packed / PACK).read_bytes()[:-1], INCOMPLETE)
        whole = inspect(self.loose)
        for content in b"", bytes(5000), b"something else" * 99:
            (self.loose / PACK).write_bytes(content)
            self.assertEqual(inspect(self.loose), whole)

    def test_files_that_belong_to_a_scene_by_their_number(self):
        """Unity opens sharedassets0.assets with level0, also when nothing refers to it."""
        for name in "level1", "level0", "sharedassets1.assets":
            (self.loose / name).write_bytes(serialized([1], payload=300, refers_to=["globalgamemanagers.assets"]))
        self.assertIn("sharedassets0.assets", inspect(self.loose)["shader_files"])
        self.check(self.loose, "sharedassets0.assets", b"", INCOMPLETE)
        (self.loose / "sharedassets0.assets").unlink()  # not every scene has one
        self.assertIsNone(self.says(self.loose))

    def test_a_name_in_other_letters(self):
        """Windows doesn't mind, nor does a Mac's usual disk. What such a file needs isn't known, so none is left out."""
        (self.loose / "sharedassets5.assets").write_bytes(serialized([48]))
        self.assertNotIn("sharedassets5.assets", inspect(self.loose)["shader_files"])
        (self.loose / "level1").unlink()
        (self.loose / "Level1").write_bytes(serialized([1], refers_to=["sharedassets5.assets"]))
        if not (self.loose / "level1").is_file():
            self.skipTest("this disk minds")
        self.assertIn("sharedassets5.assets", inspect(self.loose)["shader_files"])

    @unittest.skipIf(os.geteuid() == 0, "root may read everything")
    def test_a_folder_that_may_not_be_listed(self):
        """What is beside the .exe is only for the report."""
        self.loose.parent.chmod(0o311)
        try:
            self.assertEqual(inspect(self.loose)["folders_beside"], [])
        finally:
            self.loose.parent.chmod(0o755)

    def test_the_built_in_shaders_beside_a_pack(self):
        extra = self.packed / "Resources/unity_builtin_extra"
        extra.parent.mkdir()
        extra.write_bytes(b"")
        self.assertIsNone(self.says(self.packed))  # the pack has its own
        (self.packed / PACK).write_bytes(unityfs([n for n in PACKED_NODES if n[0] != "Resources/unity_builtin_extra"]))
        self.assertEqual(self.says(self.packed), INCOMPLETE.format("unity_builtin_extra"))

    def test_a_damaged_number_costs_neither_time_nor_memory(self):
        level = (self.loose / "level1").read_bytes()
        scripts = level.index(b"sharedassets1.assets") - 4 - 16 - 1 - 4 - 4  # their number; the other files follow
        self.assertEqual(level[scripts:scripts + 8], struct.pack("<ii", 0, 1))
        self.check(self.loose, "level1", level[:scripts] + struct.pack("<i", 0x7FFFFFFF) + level[scripts + 4:], None)
        self.check(self.loose, "level1", level[:scripts + 4] + struct.pack("<i", 0x7FFFFFFF) + level[scripts + 8:],
                   None)
        with self.assertRaisesRegex(ValueError, "can't hold"):
            bundle.decompress(b"\0" * 100, 3, 0xFFFFFFFF)
        types = level.index(b"\0", 48) + 1 + 5  # their number; four entries of 23 bytes and that of the objects follow
        for at in types, types + 4 + 4 * 23:
            self.assertEqual(level[at:at + 4], struct.pack("<i", 4))
            (self.loose / "level1").write_bytes(level[:at] + struct.pack("<i", 0x1000004) + level[at + 4:])
            with self.assertRaisesRegex(ValueError, "no room for 16777220 entries"):
                SerializedFile(self.loose / "level1")

    def test_a_damaged_number_in_an_object(self):
        numbers = {"TypeName": "vector", "MetaFlag": 0, "SubNodes": [{"TypeName": "Array", "MetaFlag": 0, "SubNodes": [
            {}, {"TypeName": "unsigned int", "Name": "data", "MetaFlag": 0}]}]}
        text = {"TypeName": "string", "MetaFlag": 0, "SubNodes": [{"MetaFlag": 0}]}
        for tree, right, contents in (numbers, 2, [5, 6]), (text, 8, "\5\0\0\0\6\0\0\0"):
            self.assertEqual(Reader(struct.pack("<iii", right, 5, 6), 0, "<").read(tree), contents)
            for wrong in right + 1, 0x7FFFFFFF, -1:
                with self.assertRaisesRegex(ValueError, f"^{wrong} items .* only 8 bytes are left"):
                    Reader(struct.pack("<iii", wrong, 5, 6), 0, "<").read(tree)
        path = self.root / "one"  # the rest of the file isn't the object's
        path.write_bytes(serialized([1, 1], payload=16, first=struct.pack("<iii", 5, 5, 6)))
        with self.assertRaisesRegex(ValueError, "5 items of 4 bytes at 4, but only 12 bytes are left"):
            SerializedFile(path).read_object(1, numbers)

    def test_what_may_be_encrypted_is_not_called_incomplete(self):
        whole = unityfs(PACKED_NODES)
        flags = whole.index(b"\0", whole.index(b"\0", 12) + 1) + 1 + 16
        others = [bytes(range(1, 256)) * 9, whole[:8] + struct.pack(">I", 9) + whole[12:],
                  whole[:flags] + struct.pack(">I", 0x1443) + whole[flags + 4:]]
        for content in others:
            self.check(self.packed, PACK, content, UNREADABLE)
        for name in ("globalgamemanagers", "level0"):
            self.check(self.loose, name, others[0], UNREADABLE)
        for file_format in 21, 22:  # another header since 22; only the text with Unity's version is odd
            odd = serialized([141], fmt=file_format).replace(b"6000.0.62f1\0", bytes(range(200, 212)))
            self.check(self.loose, "globalgamemanagers", odd, UNREADABLE)
        (self.packed / PACK).write_bytes(others[2])
        with self.assertRaises(InputError) as caught:
            inspect(self.packed)
        self.assertIn("flags 0x1443", caught.exception.detail)

    @unittest.skipIf(os.geteuid() == 0, "root may read everything")
    def test_a_file_that_nobody_may_read(self):
        for path in (self.packed / PACK, self.loose / "globalgamemanagers", self.loose / "level0"):
            path.chmod(0)
            self.assertEqual(self.says(path.parent), f"The game's file {path.name} can't be opened: Permission denied.")
            path.chmod(0o600)

    def test_many_files_are_counted(self):
        (self.loose / "globalgamemanagers").write_bytes(main_file(8))
        for i in range(8):
            (self.loose / f"level{i}").write_bytes(b"")
        self.assertEqual(self.says(self.loose), INCOMPLETE.format("level0, level1, level2, level3, level4 and 3 more"))

    def test_the_code_of_an_il2cpp_game(self):
        dll, whole = self.loose.parent / "GameAssembly.dll", windows_dll()
        for content, expected in (
                (whole, None), (whole[:-1], INCOMPLETE), (whole[:1100], INCOMPLETE), (b"", INCOMPLETE),
                (bytes(5000), INCOMPLETE), (bytes(range(1, 256)) * 9, UNREADABLE),
                (windows_dll(used=300)[:-200], None)):  # only what fills up its last section is missing
            dll.write_bytes(content)
            self.assertEqual(self.says(self.loose), expected and expected.format("GameAssembly.dll"), len(content))
        if os.geteuid():
            dll.chmod(0)
            self.assertEqual(self.says(self.loose),
                             "The game's file GameAssembly.dll can't be opened: Permission denied.")

    def test_the_code_of_a_mono_game(self):
        for data in (self.loose, self.packed):
            whole = windows_dll()
            for content, expected in ((whole, None), (whole[:-1], INCOMPLETE), (b"", INCOMPLETE),
                                      (bytes(5000), INCOMPLETE)):
                self.check(data, "Managed/Assembly-CSharp.dll", content, expected)
            (data / "Managed/Other.dll").write_bytes(whole[:-1])  # steam.py and fmod.py look at those they need
            self.assertIsNone(self.says(data))

    def test_what_a_game_may_do_without(self):
        """An AssetBundle doesn't stop a conversion; the report names it. Files of the game's own kinds, and one that
        the Mac player brings along, aren't mentioned."""
        streaming = self.loose / "StreamingAssets"
        streaming.mkdir()
        (streaming / "a.bundle").write_bytes(unityfs([("CAB-1", 4, serialized([48]))])[:-20])
        (streaming / "level1").write_bytes(b"a map in the game's own format")
        default = self.loose / "Resources/unity default resources"
        default.write_bytes(default.read_bytes()[:-1])
        profile = inspect(self.loose)
        self.assertEqual((blockers(profile), profile["unreadable_bundles"]), ([], ["StreamingAssets/a.bundle"]))
        built = {"result": "built", "app": "/x/Game.app", "steps": [], "profile": profile}
        self.assertIn("Some of the game's files can't be read: a.bundle. They are damaged, encrypted or from another "
                      "version of Unity. The graphics effects in them weren't converted, so what uses them may be "
                      "missing or pink.",
                      report.summarize(built)["whats_missing"])
        built["profile"] = dict(profile, unreadable_bundles=[])
        self.assertNotIn("can't be read", " ".join(report.summarize(built)["whats_missing"]))

    def test_a_version_that_cannot_be_converted_comes_first(self):
        for file_format, unity in (21, "2019.4.40f1"), (23, "6000.6.1f1"):
            game = windows_game(self.root / unity, file_format, unity)
            (game / "Game_Data/level0").write_bytes(b"")
            (game / "GameAssembly.dll").write_bytes(windows_dll()[:-1])
            self.assertIn(unity, blockers(inspect(game))[0])

    def test_so_does_every_other_reason(self):
        """A second download of a game that can't be converted anyway doesn't help."""
        old = windows_dll(machine=0x14C)
        for name, content in ("UnityPlayer.dll", old), ("GameAssembly.dll", old):
            for data, damaged in (self.loose, "level0"), (self.packed, PACK):
                before = (data / damaged).read_bytes()
                (data.parent / name).write_bytes(content)
                broken = [("globalgamemanagers", 4, serialized([141])), ("level0", 4, b"no serialized file" * 9)]
                (data / damaged).write_bytes(unityfs(broken) if damaged == PACK else bytes(range(1, 256)) * 9)
                self.assertIn("x86", blockers(inspect(data))[0])
                (data.parent / name).unlink()
                self.assertEqual(self.says(data), UNREADABLE.format(damaged))
                (data / damaged).write_bytes(before)

    def test_a_whole_game_beside_a_damaged_one(self):
        other = self.packed.parent / "Another_Data"
        other.mkdir()
        (other / PACK).write_bytes((self.packed / PACK).read_bytes()[:500])
        self.assertEqual(inspect(self.packed.parent)["product"], "Game")
        with self.assertRaisesRegex(InputError, "incomplete"):
            inspect(other)

    def test_a_wrong_size_in_the_header_alone_is_no_damage(self):
        """Tools that repack a game's files may leave the old size there."""
        whole = unityfs(PACKED_NODES)
        size = whole.index(b"\0", whole.index(b"\0", 12) + 1) + 1
        self.check(self.packed, PACK, whole[:size] + struct.pack(">q", len(whole) * 2) + whole[size + 8:], None)
        level = (self.loose / "level0").read_bytes()
        self.check(self.loose, "level0", level[:24] + struct.pack(">Q", len(level) * 2) + level[32:], None)

    def test_damage_that_shows_only_while_converting(self):
        """Nobody reads a pack of many GB just to look at it: a damaged part in its middle is noticed late."""
        whole = bytearray(unityfs(PACKED_NODES, kind=3))
        (self.packed / PACK).write_bytes(whole)
        with bundle.Bundle(self.packed / PACK) as b:
            _start, _size, place, packed_size, _flags = b.blocks[-1]
        whole[place:place + packed_size] = b"\xff" * packed_size
        (self.packed / PACK).write_bytes(whole)
        self.assertIsNone(self.says(self.packed))
        with self.assertRaises(bundle.BlockError) as caught:
            bundle.extract_node(self.packed / PACK, "resources.assets.resS", self.root / "out")
        kind, headline, message = explain(caught.exception)
        self.assertEqual((kind, message), ("input", UNREADABLE.format(PACK)))
        self.assertEqual(headline, f"Conversion failed: The game's file {PACK} can't be read.")

    def test_the_check_and_the_conversion_say_it(self):
        (self.packed / PACK).write_bytes((self.packed / PACK).read_bytes()[:-1])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(preflight.main([str(self.packed), "--json"]), 2)
        self.assertEqual(json.loads(out.getvalue()), {"ok": False, "error": INCOMPLETE.format(PACK)})
        events = []
        with self.assertRaises(InputError):
            convert(str(self.packed), str(self.root / "converted"), config={}, log=lambda *_: None,
                    progress=events.append)
        done = events[-1]
        self.assertEqual((done["event"], done["result"], done["app"], done["message"]),
                         ("done", "failed", None, INCOMPLETE.format(PACK)))
        self.assertEqual(done["headline"], f"Conversion failed: The game's files are incomplete or damaged: {PACK}.")


if __name__ == "__main__":
    unittest.main()
