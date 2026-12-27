"""The choice of picture in a converted IL2CPP app (picture.py). test_il2cpp's test_the_picture_chosen_at_the_start has
pehost ask for it and draw it.

    python3 -m unittest tests.test_picture
"""
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gameport import picture, report
from gameport.assemble import Template, assemble
from tests import test_assemble, test_shader_library

UBER, SETUP, EASU, FINAL = (picture._URP + n for n in ("UberPost", "Scaling Setup", "Edge Adaptive Spatial Upsampling",
                                                       "FinalPost"))
ALL = {UBER: ["_GAMMA_20", ""], SETUP: ["_FXAA", "_GAMMA_20 _FXAA"], EASU: [""], FINAL: ["", "_RCAS"]}


class FakeFile:
    """A serialized file: {shader name: the keywords of its fragment programs}, as SerializedFile gives them."""
    def __init__(self, shaders):
        self.shaders = list(shaders.items())
        self.objects = {i: {"class_id": 48} for i in range(len(shaders))} | {99: {"class_id": 28}}
        self.data = mock.Mock()

    def object_bytes(self, pid):
        assert pid != 99, "only shaders are read"
        return b"\0" + self.shaders[pid][0].encode() + b"\0"

    def read_object(self, pid, tree):
        assert tree == "layout"
        return self.shaders[pid]


class FakeShader:
    def __init__(self, obj):
        self.name, self.variants = obj

    def programs(self):
        yield {"stage": "progVertex", "keywords": ["_GAMMA_20", "_RCAS"]}
        for words in self.variants:
            yield {"stage": "progFragment", "keywords": words.split()}


class NeedsTests(unittest.TestCase):
    def missing(self, *files):
        """picture.missing() for a game with these files, each {shader name: its variants}."""
        found = {name: [str(i) for i, shaders in enumerate(files) if name in shaders]
                 for name in picture.NEEDS if any(name in shaders for shaders in files)}
        with mock.patch.multiple(picture, SerializedFile=lambda path: FakeFile(files[int(path)]), Shader=FakeShader):
            return picture.missing(found, "layout")

    def test_a_game_with_all_of_them(self):
        self.assertEqual(self.missing(ALL), [])
        self.assertEqual(self.missing({UBER: ALL[UBER], FINAL: ALL[FINAL]}, {SETUP: ALL[SETUP], EASU: ALL[EASU]}), [])

    def test_a_game_without_the_render_pipeline(self):
        self.assertEqual(self.missing({"Standard": [""]}), sorted(
            [f"{UBER} (_GAMMA_20)", f"{SETUP} (_GAMMA_20)", EASU, f"{FINAL} (_RCAS)"]))

    def test_a_shader_or_variant_left_out(self):
        self.assertEqual(self.missing(ALL | {FINAL: ["", "_FXAA"]}), [f"{FINAL} (_RCAS)"])
        self.assertEqual(self.missing(ALL | {EASU: []}), [EASU])  # its programs couldn't be translated
        self.assertEqual(self.missing(ALL, {UBER: [""]}), [f"{UBER} (_GAMMA_20)"])  # a second copy without it

    def test_a_shader_with_a_similar_name(self):
        self.assertEqual(self.missing(ALL | {FINAL: [""], FINAL + "Debug": ["_RCAS"]}), [f"{FINAL} (_RCAS)"])


class ConvertTests(unittest.TestCase):
    def convert(self, lacking=(), **options):
        """(Info.plist entries, the step) of a converted game with the four shaders."""
        with mock.patch.object(picture, "missing", return_value=list(lacking)) as missing:
            seen = test_shader_library.ConvertTests.convert(self, shaders=list(ALL), **options)
        if missing.called:
            self.assertEqual({name: [Path(p).name for p in paths] for name, paths in missing.call_args[0][0].items()},
                             {name: ["resources.assets"] for name in ALL})
        return seen["info_entries"], seen["steps"].get("smaller_picture")

    def test_the_app_asks_when_the_game_can(self):
        entries, step = self.convert()
        self.assertEqual(entries, {"GamePorterSmallerPicture": 0.75})
        self.assertEqual((step["offered"], step["scale"]), (True, 0.75))

    def test_it_does_not_when_something_is_missing(self):
        entries, step = self.convert(lacking=[EASU])
        self.assertEqual(entries, {})
        self.assertEqual((step["offered"], step["missing"]), (False, [EASU]))

    def test_a_mono_game_has_no_choice(self):
        self.assertEqual(self.convert(backend="mono"), ({}, None))

    def test_the_entry_is_in_the_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = test_assemble.downloaded_game(root, color_tag=False)
            app = root / "Game.app"
            assemble(data, Template(test_assemble.fake_unity(root), "mono"), app,
                     info_entries={picture.INFO_KEY: picture.SCALE})
            info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        self.assertEqual(info["GamePorterSmallerPicture"], 0.75)
        self.assertEqual(info["CFBundleName"], "Game")

    def test_the_report_names_the_choice(self):
        def did(**step):
            steps = [{"name": "smaller_picture", **step}]
            return " ".join(report.summarize({"result": "built", "app": "/out/Game.app", "steps": steps, "warnings": [],
                                              "profile": {"product": "Game", "unity": "2022.3.22f1", "backend": "il2cpp"},
                                              "manifest": {}})["what_we_did"])
        self.assertIn("Original, as the game draws it, or Smoother, with the 3D drawn at 75% of the size",
                      did(offered=True, scale=0.75))
        self.assertNotIn("Smoother", did(offered=False, missing=[EASU]))


if __name__ == "__main__":
    unittest.main()
