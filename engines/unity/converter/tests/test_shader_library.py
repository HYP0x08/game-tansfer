"""The archive of compiled shaders in a converted IL2CPP app (shader_library.py). test_il2cpp's
test_ready_made_shader_libraries has pehost read one.

    python3 -m unittest tests.test_shader_library
"""
import hashlib
import json
import random
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from gameport import convert as conv
from gameport import shader_library as lib
from gameport import validate

OPTIONS = {"language": (2, 3), "invariant": True, "macros": {"ONE": 1, "OTHER": 0}}


def key_of(source):
    return hashlib.sha256(source.encode()).hexdigest()[:24]


def read(path):
    """(header fields, macros, {key: library}, the entries' keys in file order) of an archive, by the module's
    description of the format."""
    data = Path(path).read_bytes()
    magic, entries, blocks, block_size, macros_size, language, flags = lib.HEADER.unpack_from(data)
    assert magic == b"GPSHLIB1"
    at = lib.HEADER.size
    macros, at = data[at:at + macros_size], at + macros_size
    rows = [lib.ENTRY.unpack_from(data, at + i * lib.ENTRY.size) for i in range(entries)]
    at += entries * lib.ENTRY.size
    raw = []
    for i in range(blocks):
        where, packed, size = lib.BLOCK.unpack_from(data, at + i * lib.BLOCK.size)
        raw.append(zlib.decompress(data[where:where + packed], -15))
        assert len(raw[-1]) == size <= block_size
    found = {key.hex(): raw[block][offset:offset + size] for key, block, offset, size in rows}
    return (language, flags), macros, found, [key.hex() for key, *_ in rows]


class PackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, count, size=500):
        made = {}
        for i in range(count):
            made[key_of(f"source {i}")] = random.Random(i).randbytes(i * size // count + 1)
        for key, data in made.items():
            (self.root / f"{key}.metallib").write_bytes(data)
        return made

    def test_every_library_comes_back(self):
        made = self.write(300)
        out = self.root / lib.FILE
        info = lib.pack(self.root, made, out, OPTIONS, block_size=4096)
        header, macros, found, order = read(out)
        self.assertEqual(found, made)
        self.assertEqual(order, sorted(made))  # pehost searches them
        self.assertEqual(header, (2 << 16 | 3, lib.FAST_MATH | lib.INVARIANT))
        self.assertEqual(macros.rstrip(b"\0"), b"ONE=1\nOTHER=0\n")
        self.assertEqual((len(macros) % 8, macros[-1:]), (0, b"\0"))
        self.assertEqual(info, {"libraries": 300, "size": out.stat().st_size,
                                "unpacked": sum(map(len, made.values()))})

    def test_a_program_that_did_not_compile_is_left_out(self):
        made = self.write(5)
        keys = [key_of("broken"), *made]
        (self.root / f"{key_of('empty')}.metallib").write_bytes(b"")
        info = lib.pack(self.root, [*keys, key_of("empty")], self.root / "out.bin", OPTIONS)
        self.assertEqual(info["libraries"], 5)
        self.assertEqual(read(self.root / "out.bin")[2], made)

    def test_nothing_to_pack(self):
        info = lib.pack(self.root, [key_of("broken")], self.root / "out.bin", OPTIONS)
        self.assertEqual(info["libraries"], 0)
        self.assertEqual(read(self.root / "out.bin")[2], {})

    def test_a_library_bigger_than_a_block_gets_its_own(self):
        big = key_of("big")
        (self.root / f"{big}.metallib").write_bytes(bytes(10000))
        made = {**self.write(3), big: bytes(10000)}
        lib.pack(self.root, made, self.root / "out.bin", OPTIONS, block_size=1000)
        self.assertEqual(read(self.root / "out.bin")[2], made)

    def test_options(self):
        options = lib.player_options("2022.3.22f1")
        self.assertEqual(lib.checker_arguments(options, "/x y")[:3], ["--language", "2.3", "--invariant"])
        self.assertIn("UNITY_SUPPORT_INDIRECT_BUFFERS=1", lib.checker_arguments(options, "/x y"))
        self.assertEqual(lib.checker_arguments(options, "/x y")[-2:], ["--libraries", "/x y"])
        self.assertIsNone(lib.player_options("6000.0.61f1"))
        self.assertIsNone(lib.player_options("2022.30.1f1"))


class ConvertTests(unittest.TestCase):
    """convert(): the shader check writes the libraries, and the app gets them."""

    def convert(self, unity="2022.3.22f1", backend="il2cpp", compiles=True, shaders=(), **options):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        data = root / "Game_Data"
        data.mkdir()
        for name in ("globalgamemanagers", "resources.assets"):
            (data / name).write_bytes(b"x")
        profile = {"product": "Game", "company": "Co", "unity": unity, "backend": backend, "video_clips": 0,
                   "native_plugins": [], "shader_files": {"resources.assets": 2}, "data_dir": str(data),
                   "adapters": [], "game_assembly": str(root / "GameAssembly.dll")}
        built = dict(dylib=root / "x", functions=1, instructions=1, unsupported=0, files=1, lift_seconds=0,
                     compile_seconds=0)
        gpu = {"state": "ok", "device": "Fake GPU", "window_server": True, "reason": None}
        seen = {"events": []}

        def convert_file(src, out, tree, hlslcc, sink=None, **extra):
            for text in ("one", "two"):
                if sink:
                    sink(text, {"shader": "S/One", "subshader": 0, "pass": 0, "stage": "progVertex", "keywords": []})
            return [{"shader": name, "result": "converted"} for name in shaders]

        def check_shaders(sources, gpu, progress=None, tool=None, arguments=()):
            seen["arguments"] = list(arguments)
            if compiles and "--libraries" in arguments:
                folder = Path(arguments[arguments.index("--libraries") + 1])
                for key in sources.index:
                    (folder / f"{key}.metallib").write_text("library of " + key)
            return validate._end(validate._record("shaders", gpu), "passed", "fine")

        def assemble(win_data, template, app, replacements, added, **kw):
            seen["added"] = {name: read(path) for name, path in added.items()}
            seen["info_entries"] = kw["info_entries"]
            app.mkdir()
            return {"files": {}, "bundle_identifier": "local.gameporting.co.game"}

        with mock.patch.multiple(conv, inspect=mock.Mock(return_value=profile), blockers=mock.Mock(return_value=[]),
                                 find_unity=mock.DEFAULT, Template=mock.DEFAULT, find_layouts=mock.DEFAULT,
                                 find_hlslcc=mock.DEFAULT, verify_layouts=mock.Mock(return_value=1),
                                 player_style=mock.DEFAULT,
                                 patch_graphics_api=mock.Mock(return_value=([2], [16])), assemble=assemble,
                                 convert_file=convert_file, compute_tree=mock.Mock(return_value=None),
                                 find_steam_mac_libraries=mock.Mock(return_value=[]),
                                 find_fmod_mac_libraries=mock.Mock(return_value=[])), \
                mock.patch.object(conv.il2cpp, "find_toolchain"), \
                mock.patch.object(conv.il2cpp, "build", return_value=built), \
                mock.patch.object(validate, "probe_gpu", return_value=gpu), \
                mock.patch.object(validate, "check_shaders", check_shaders):
            result = conv.convert(root, root / "out", config={}, log=lambda line: None,
                                  progress=seen["events"].append, boot_test=False, **options)
        self.assertEqual(result["result"], "built", json.dumps(result, default=str)[-2000:])
        seen["steps"] = {s["name"]: s for s in result["steps"]}
        seen["checks"] = result["validation"]
        return seen

    def test_an_il2cpp_app_gets_the_libraries(self):
        seen = self.convert()
        self.assertEqual(list(seen["added"]), [lib.FILE])
        self.assertEqual(seen["added"][lib.FILE][2],
                         {key_of(s): b"library of " + key_of(s).encode() for s in ("one", "two")})
        self.assertEqual(seen["steps"]["shader_libraries"]["libraries"], 2)
        self.assertEqual(seen["checks"]["shader_check"]["state"], "passed")
        stages = [e["stage"] for e in seen["events"] if e["event"] == "stage"]
        self.assertLess(stages.index("shader_check"), stages.index("assemble"))
        progress = [e["progress"] for e in seen["events"] if e["event"] == "stage"]
        self.assertEqual(progress, sorted(progress))

    def test_no_archive_without_libraries(self):
        self.assertEqual(self.convert(compiles=False)["added"], {})
        for args in ({"backend": "mono"}, {"unity": "6000.0.61f1"}):
            seen = self.convert(**args)
            self.assertEqual((seen["added"], seen["arguments"]), ({}, []), args)
        seen = self.convert(shader_check=False)
        self.assertEqual(seen["added"], {})
        self.assertEqual(seen["checks"]["shader_check"]["state"], "skipped")


if __name__ == "__main__":
    unittest.main()
