"""What the imported game-porter tells people is translated, whatever the game needs."""
import json
import re
import subprocess
import unittest
from pathlib import Path

from gametransfer import paths, python
from gametransfer.language import translate
from test_language import texts

NEWER_PYTHON = python.find((3, 10))
HOME = paths.ROOT / "engines/unity/converter"
# Runs in game-porter's own Python: its report about made-up conversions with one and with twelve of everything
REPORTS = '''
import ast, json, sys
from gameport import preflight, report

ran = set()
def watch(frame, event, value):
    if frame.f_code.co_filename == report.__file__:
        ran.add(frame.f_lineno)
        return watch

def built(validation=None, manifest=None, profile=(), **steps):
    return {"result": "built", "app": "/Games to play/My Game.app", "manifest": manifest or {},
            "validation": validation or {}, "steps": [dict(step, name=name) for name, step in steps.items()],
            "profile": dict({"product": "My Game", "unity": "6000.0.61f1", "backend": "mono"}, **dict(profile))}

def reports():
    for force in False, True:
        yield dict(built(), result="unsupported", preflight={"can_override": force})
    for stage in report.STAGES:
        yield {"result": "failed", "error": {"stage": stage}}
    for kind in "conversion", "unexpected", "packages", "cancelled":
        yield {"result": "failed", "error": {"kind": kind}}
    for n in 1, 12:
        each = [str(i) for i in range(n)]
        dropped = [{"shader": name + i, "reason": why} for i in each for name, why in (
            ("XR/", "x"), ("Hidden/Physics2D/", "x"), ("Custom/Fur", "unsupported-stage"), ("Custom/Glass", "x"))]
        libraries = {"Plugins/" + sorted(entry.stems)[0].replace("*", "x") + ".dll": "windows" for entry in report.PLUGINS}
        yield built({"shader_check": {"state": "passed"}, "boot_test": {"state": "passed"}, "test_mode": {"command":
                    "/Games to play/My Game-test-mode/Play.command"}},
                    {f"Managed/Unity{i}.dll": "engine module" for i in each}, {"video_clips": n, "backend": "il2cpp"},
                    tools={"il2cpp_api": "Il2CppVersions 6000.0", "unity_source": "downloaded"}, graphics_api={"before": [2]},
                    code={"functions": 28000 + n, "unsupported_instructions": n}, graphics_jobs={"turned_off": True},
                    shaders={"shaders_converted": n, "files": n, "compute_shaders_converted": n, "dropped_detail": dropped},
                    mac_video_shader={"file": "x", "source": "made now"}, adapter_teamcherry_cinematics={"videos": n},
                    steam={"status": "installed", "bundles": ["steam_api64.bundle"], "translated_functions": n,
                           "undeclared_functions": each}, sound_loops={"repaired": [{"gap_ms": 230}] * n},
                    smaller_picture={"offered": True, "scale": 0.75}, launcher={})
        for unity in "6000.0.61f1", "2022.3.1f1":
            for wrote in {"wrote_own_folder": False}, {}:
                yield built({"saves": {"existing": ["~/Library/ACME"]}, "boot_test": wrote}, None,
                            {"video_clips": n, "unity": unity, "native_plugins": [*libraries, "Plugins/Own.dll"],
                             "code_patchers": ["0Harmony.dll"]},
                            steam={"status": "installed", "bundles": ["a.bundle"], "patched_structs": n, "app_id": 480})
        yield built({"saves": {"at_risk": ["~/Library/ACME"], "separate": False}, "test_mode": {"command": "/A/B/Play"},
                     "boot_test": {"state": "failed", "message": "It didn't start.", "log": "/A/B/player.log",
                                   "real_saves_changed": ["~/Library/ACME"], "video_errors_total": n},
                     "shader_check": {"state": "failed", "message": "It can draw."}},
                    None, {"native_plugins": ["steam_api64.dll", "fmodstudio.dll"]}, launcher={},
                    steam={"status": "version_mismatch", "missing_symbols": n}, mac_video_shader={"file": "x"},
                    fmod={"status": "version_mismatch", "missing_symbols": n, "game_version": "2.02.07"})
        checked = [{"name": f"FMOD for Unity 2.0{i}", "status": "missing", "summary": "The game uses FMOD 2.02.07.",
                    "action": {"instructions": "The Mac FMOD sound library fits this game.", "url": "https://x.y"}} for i in each]
        yield {"result": "failed", "error": {"kind": "packages", "message": preflight.explain_missing({"requirements":
               checked + [{"status": "unsupported", "summary": "The game uses FMOD 2.02.07."}]})}}
    steam = {"bundles": ["steam_api64.bundle"], "status": "installed"}
    yield built(steam=steam)
    yield built(steam=dict(steam, patched_structs=3))
    yield built(steam=dict(steam, translated_functions=968, app_id=480), fmod={"status": "installed"})
    yield built(steam=dict(steam, app_id=480), fmod={"status": "installed", "bundles": ["fmodstudio.bundle"],
                                                    "game_version": "2.02.07", "mac_version": "2.02.20"})
    for status in "incompatible_arch", "unreadable_bindings", "no_interop_source":
        yield built(None, None, {"native_plugins": ["steam_api64.dll"]}, steam={"status": status})
    for status in report.FMOD_LEFT_OUT:
        for game, mac, reason in (  # fmod.py's
                ("2.02.07", "2.02.01", "the game needs 3 FMOD functions the Mac library (FMOD 2.02.01) doesn't have"),
                ("2.02.07", "2.02.01", "the game needs 1 FMOD function the Mac library (FMOD 2.02.01) doesn't have"),
                ("2.01.05", "2.02.35", "the game uses FMOD 2.01.05 and the Mac library is FMOD 2.02.35; the first two "
                                       "numbers must match"), (None, None, None)):
            yield built(None, None, {"native_plugins": ["fmodstudio.dll"]},
                        fmod={"status": status, "game_version": game, "mac_version": mac, "reason": reason})

texts = set()
for made_up in reports():
    made_up.setdefault("error", {}) and made_up["error"].setdefault("message", "")
    sys.settrace(watch)
    said = report.summarize(made_up)
    sys.settrace(None)
    texts.update([said["headline"], *said["what_we_did"], *said["whats_missing"], *said["next_steps"]])
never = [f"{node.lineno}: {ast.unparse(node)[:90]}" for place in ast.parse(open(report.__file__).read()).body
         if getattr(place, "name", "") in ("summarize", "_built", "_fmod_note", "plugin_notes", "code_patcher_note",
                                           "dropped_notes", "check_problems")
         for node in ast.walk(place) if isinstance(node, (ast.Return, ast.Assign, ast.AugAssign, ast.Expr))
         and not ran & set(range(node.lineno, node.end_lineno + 1)) and '"' in ast.unparse(node).replace("'", '"')
         and node is not place.body[0]]
print(json.dumps({"texts": sorted(filter(None, texts)), "never": never}))
'''


class UnityReportTests(unittest.TestCase):
    @unittest.skipUnless(NEWER_PYTHON, "needs Python 3.10")
    def test_everything_it_says_is_translated(self):
        done = subprocess.run([str(NEWER_PYTHON), "-c", REPORTS], cwd=HOME,
                              env={"PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        found = json.loads(done.stdout)
        self.assertEqual(found["never"], [], "New in game-porter's report.py: make up a conversion with it above.")
        self.assertGreater(len(found["texts"]), 100)
        english = {text: translate(text, "zh-Hans") for text in found["texts"]}
        english = [text for text, said in english.items() if re.search(r"([A-Za-z']+[ ,;:]+){4}[A-Za-z']", said)]
        self.assertEqual(english, [], "Without a translation in languages/zh-Hans.unity.json.")

    def test_what_the_other_modules_say(self):
        """Reasons that the report passes on, steps, and errors: whole sentences in the source."""
        listed = Path(__file__).with_name("unity-not-shown.txt").read_text(encoding="utf-8").splitlines()
        not_shown = {line for line in listed if not line.startswith("#")}
        english = {}
        for path in sorted((HOME / "gameport").glob("*.py")):
            for _, text in texts(path) if path.name != "report.py" else ():
                text = re.sub(r"\{\w+\}", "{}", text.strip())
                example = text.replace("{}", "x") + " x" * text.endswith(":")
                if re.fullmatch(r"[A-Z{].*[.:)!?]", text) and text.count(" ") > 2 and \
                        translate(example, "zh-Hans") == example:
                    english[text] = path.name
        self.assertEqual({text: name for text, name in english.items() if text not in not_shown}, {},
                         "Without a translation in languages/zh-Hans.unity.json, or a line in unity-not-shown.txt.")
        self.assertEqual(not_shown - set(english), set(), "Not needed in unity-not-shown.txt any more.")


if __name__ == "__main__":
    unittest.main()
