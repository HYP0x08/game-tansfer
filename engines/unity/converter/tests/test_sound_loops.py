"""Loop points for looping sounds that drop out at every repeat (sound_loops.py, helpers/soundloops.c).

    python3 -m unittest tests.test_sound_loops

The sounds are made here. Finding and playing them needs the FMOD in a Mac player: one in tools/unity-players or in
Unity Hub, else those tests are skipped.
"""
import json
import math
import random
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gameport import bundle, paths, report, sound_loops
from tests.test_bundle import unityfs

SOURCE = Path(__file__).resolve().parents[1] / "helpers" / "soundloops.c"
HAS_CLANG = subprocess.run(["xcode-select", "-p"], capture_output=True).returncode == 0
PLAYER = ("MacStandaloneSupport/Variations/macos_arm64_*nondevelopment_*/UnityPlayer.app/Contents/Frameworks/"
          "UnityPlayer.dylib")
RATE = 44100


def players():
    return [*sorted((paths.REPO / "tools/unity-players").glob("*/" + PLAYER)),
            *sorted(Path("/Applications/Unity/Hub/Editor").glob("*/PlaybackEngines/" + PLAYER))]


def fsb5(chunks, data, samples, codec, channels=1, padding=None, names=b""):
    """An FSB5 file with one sound. chunks: [(kind, bytes)]; padding: the bytes after them (None: as FMOD does it)."""
    own = struct.pack("<Q", bool(chunks) | 8 << 1 | channels - 1 << 5 | samples << 34)
    for i, (kind, payload) in enumerate(chunks):
        own += struct.pack("<I", kind << 25 | len(payload) << 1 | (i + 1 < len(chunks))) + payload
    own += bytes((-(60 + len(own)) % 32) if padding is None else padding)
    return b"FSB5" + struct.pack("<6I", 1, 1, len(own), len(names), len(data), codec) + bytes(32) + own + names + data


def vorbis(entries, padding):
    table = b"".join(struct.pack("<2I", i * 44032, i * 9000) for i in range(1, entries + 1))
    return fsb5([(11, struct.pack("<2I", 0x20591E7A, len(table)) + table)], b"\7" * 64, 44100 * (entries + 1), 15,
                padding=padding)


def pcm(samples):
    data = b"".join(struct.pack("<h", max(-32767, min(32767, round(x * 32767)))) for x in samples)
    return fsb5([], data + bytes(-len(data) % 32), len(samples), 2)


def chunks_of(file):
    size, = struct.unpack_from("<I", file, 12)
    first, = struct.unpack_from("<Q", file, 60)
    found, at, more = [], 68, first & 1
    while more:
        info, = struct.unpack_from("<I", file, at)
        length = info >> 1 & 0xFFFFFF
        found.append((info >> 25, file[at + 4:at + 4 + length]))
        at, more = at + 4 + length, info & 1
    return first, found, file[at:60 + size]


def header(file):
    return file[:60 + struct.unpack_from("<I", file, 12)[0]]


class HeaderTests(unittest.TestCase):
    def test_a_loop_takes_the_padding_or_the_end_of_the_table(self):
        for padding, dropped in ((0, 2), (8, 1), (12, 0), (16, 0), (24, 0)):
            with self.subTest(padding=padding):
                sound = vorbis(5, padding)
                looped = sound_loops.with_loop(header(sound), 1234, 200000)
                self.assertEqual(len(looped), len(header(sound)))
                first, chunks, rest = chunks_of(looped)
                (old_first, ((_, old),), _) = chunks_of(sound)
                self.assertEqual(first, old_first)
                self.assertEqual(chunks[0], (3, struct.pack("<2I", 1234, 200000)))
                table = old[8:len(old) - 8 * dropped]
                self.assertEqual(chunks[1:], [(11, old[:4] + struct.pack("<I", len(table)) + table)])
                self.assertEqual(rest, bytes(len(rest)))
                self.assertEqual(looped[:60], sound[:60])

    def test_a_short_sound_loses_its_whole_table(self):
        _, chunks, _ = chunks_of(sound_loops.with_loop(header(vorbis(1, 8)), 5, 50000))
        self.assertEqual(chunks, [(3, struct.pack("<2I", 5, 50000)), (11, struct.pack("<2I", 0x20591E7A, 0))])

    def test_a_sound_without_chunks(self):
        sound = pcm([0.0] * 1000)
        first, chunks, _ = chunks_of(sound_loops.with_loop(header(sound), 1, 900))
        self.assertEqual((first, chunks), (chunks_of(sound)[0] | 1, [(3, struct.pack("<2I", 1, 900))]))

    def test_left_alone(self):
        looped = sound_loops.with_loop(header(vorbis(5, 24)), 1, 200000)
        self.assertIsNone(sound_loops.with_loop(looped, 2, 200000))  # has its own loop
        self.assertIsNone(sound_loops.with_loop(header(vorbis(1, 0)), 1, 50000))  # no room
        self.assertIsNone(sound_loops.with_loop(header(fsb5([], b"", 1000, 2, padding=0)), 1, 900))
        self.assertIsNone(sound_loops.with_loop(header(fsb5([], b"", 1000, 2, names=bytes(32))), 1, 900))
        broken = bytearray(header(vorbis(1, 24)))
        broken[68:72] = struct.pack("<I", 11 << 25 | 5000 << 1)  # a chunk that ends outside the header
        self.assertIsNone(sound_loops.with_loop(bytes(broken), 1, 50000))


FAKE = """#!%s
import json, sys
args = sys.argv[1:]
plan = json.load(open(%r))
if plan.get("fails"):
    print("no such sound engine", file=sys.stderr)
    sys.exit(2)
if args[0] == "--check":
    for offset in args[3:]:
        print(json.dumps({"file": args[2], "offset": int(offset), "ok": int(offset) not in plan["bad"], "start": 2500,
                          "end": 200000 - (int(offset) in plan["other"])}))
else:
    part = int(args[1].split("/")[0])
    files = args[3:]
    for i, (name, offset) in enumerate(plan["found"]):
        path = [f for f in files if f.endswith("/" + name)]
        if path and i %% 4 == part:
            print(json.dumps({"file": path[0], "offset": offset, "size": 500, "seconds": 5.0, "gap_ms": 70.0,
                              "start": 2500, "end": 200000, "jump": 0.2}))
    print(json.dumps({"sounds": 3 if files and part == 0 else 0, "unreadable": 0}))
"""


class RepairTests(unittest.TestCase):
    """The files, with a stand-in for the loop finder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.data = self.dir / "Game_Data"
        self.data.mkdir()
        self.tool = self.dir / "soundloops"
        self.tool.write_text(FAKE % (sys.executable, str(self.dir / "plan.json")))
        self.tool.chmod(0o755)
        patch = mock.patch.dict("os.environ", {"GAMEPORT_SOUNDLOOPS": str(self.tool)})
        patch.start()
        self.addCleanup(patch.stop)
        self.template = mock.Mock(player=self.dir / "UnityPlayer.app")

    def plan(self, found, bad=(), other=(), **more):
        plan = {"found": found, "bad": list(bad), "other": list(other), **more}
        (self.dir / "plan.json").write_text(json.dumps(plan))

    def test_sounds_in_a_file(self):
        one, two, three = vorbis(5, 0), vorbis(5, 24), vorbis(1, 0)
        original = one + two + three
        (self.data / "resources.resource").write_bytes(original)
        (self.data / "sharedassets0.resource").write_bytes(one)
        self.plan([("resources.resource", 0), ("resources.resource", len(one)), ("resources.resource", len(one + two))])
        loose, inside, record = sound_loops.repair_game(self.data, None, self.template, self.dir / "work")
        self.assertEqual((list(loose), inside), (["resources.resource"], {}))
        changed = loose["resources.resource"].read_bytes()
        self.assertEqual(changed, sound_loops.with_loop(header(one), 2500, 200000) + one[len(header(one)):] +
                         sound_loops.with_loop(header(two), 2500, 200000) + two[len(header(two)):] + three)
        self.assertEqual((self.data / "resources.resource").read_bytes(), original)
        self.assertEqual((record["looked_at"], [r["offset"] for r in record["repaired"]],
                          [r["offset"] for r in record["left"]]), (3, [0, len(one)], [len(one + two)]))
        self.assertEqual(record["repaired"][0]["file"], "resources.resource")

    def test_a_sound_that_does_not_play_as_it_should_is_put_back(self):
        one, two = vorbis(5, 0), vorbis(5, 24)
        (self.data / "resources.resource").write_bytes(one + two)
        self.plan([("resources.resource", 0), ("resources.resource", len(one))], bad=[0])
        loose, _, record = sound_loops.repair_game(self.data, None, self.template, self.dir / "work")
        changed = loose["resources.resource"].read_bytes()
        self.assertEqual(changed[:len(one)], one)
        self.assertNotEqual(changed[len(one):], two)
        self.assertEqual([len(record["repaired"]), len(record["left"])], [1, 1])
        self.plan([("resources.resource", 0)], other=[0])  # the player reads another loop than the one written
        self.assertEqual(sound_loops.repair_game(self.data, None, self.template, self.dir / "work2")[0], {})

    def test_sounds_in_data_unity3d(self):
        sound = vorbis(5, 24)
        packed = self.data / "data.unity3d"
        packed.write_bytes(unityfs([("sharedassets0.resource", 4, sound), ("resources.resource", 4, vorbis(3, 24)),
                                    ("resources.assets", 4, b"x" * 100)]))
        self.plan([("sharedassets0.resource", 0)])
        work = self.dir / "work"
        loose, inside, record = sound_loops.repair_game(self.data, packed, self.template, work)
        self.assertEqual((loose, list(inside)), ({}, ["sharedassets0.resource"]))
        self.assertEqual(len(record["repaired"]), 1)
        self.assertEqual([p.name for p in (work / "packed").rglob("*")], [])  # the copies are gone
        bundle.patch_unityfs(packed, self.dir / "new.unity3d", inside)
        nodes = {n["path"]: n["data"] for n in bundle.unpack(self.dir / "new.unity3d")[1]}
        self.assertEqual(chunks_of(nodes["sharedassets0.resource"])[1][0], (3, struct.pack("<2I", 2500, 200000)))
        self.assertEqual(nodes["resources.assets"], b"x" * 100)

    def test_it_never_stops_a_conversion(self):
        def skipped(config=None):
            loose, inside, record = sound_loops.repair_game(self.data, None, self.template, self.dir / "work", config)
            self.assertEqual((loose, inside, list(record)), ({}, {}, ["skipped"]))
            return record["skipped"]
        self.assertIn("no sound files", skipped())
        (self.data / "resources.resource").write_bytes(vorbis(5, 24))
        self.plan([], fails=True)
        self.assertIn("no such sound engine", skipped())
        self.assertIn("sound_loops", skipped({"sound_loops": False}))
        self.tool.write_text("not a program")
        self.assertIn("did not run", skipped())
        with mock.patch.dict("os.environ", {"GAMEPORT_SOUNDLOOPS": str(self.dir / "none")}):
            self.assertIn("build_soundloops.sh", skipped())

    def test_report(self):
        def did(step):
            shown = {"profile": {"unity": "2022.3.22f1", "product": "Game", "backend": "mono"}, "result": "built",
                     "steps": [dict(step, name="sound_loops")], "warnings": [], "app": "/x/Game.app", "manifest": {}}
            return " ".join(report.summarize(shown)["what_we_did"])
        two = did({"repaired": [{"gap_ms": 60.2}, {"gap_ms": 189.0}]})
        self.assertIn("Closed the gap in 2 sounds of the game", two)
        self.assertIn("for up to 0.2 seconds", two)
        self.assertIn("1 sound of the game. In the game's own files it starts", did({"repaired": [{"gap_ms": 12.0}]}))
        self.assertNotIn("Closed the gap", did({"repaired": [], "left": [{"gap_ms": 12.0}]}))
        self.assertNotIn("Closed the gap", did({"skipped": "no"}))


def noise(seconds, seed=1, level=0.2):
    """Steady sound, as rain or a fan make it."""
    rng, out, x = random.Random(seed), [], 0.0
    for _ in range(round(seconds * RATE)):
        x += 0.3 * (rng.uniform(-1, 1) - x)
        out.append(level * x)
    return out


def quiet(seconds):
    return [0.0] * round(seconds * RATE)


@unittest.skipUnless(HAS_CLANG, "the Command Line Tools (clang) are missing")
@unittest.skipUnless(players(), "no Mac player on this Mac")
class FinderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.dir = Path(tmp.name).resolve()
        cls.tool = cls.dir / "soundloops"
        subprocess.run(["clang", "-O2", "-arch", "arm64", "-Wall", "-Wextra", "-Werror", str(SOURCE), "-o",
                        str(cls.tool)], check=True)
        cls.player = players()[0]

    def test_what_is_found_and_how_it_plays(self):
        steady = noise(3)
        ticks = [x if i % 22050 < 11025 else 0.0 for i, x in enumerate(noise(3))]
        sounds = {"gap": quiet(0.05) + steady + quiet(0.03), "no gap": steady, "ticks": quiet(0.05) + ticks,
                  "short": quiet(0.05) + noise(0.5) + quiet(0.03), "fades": quiet(0.05) + [
                      x * min(1, i / RATE, 3 - i / RATE) for i, x in enumerate(steady)] + quiet(0.03),
                  "silence": quiet(2),
                  "soft start": quiet(0.05) + [x * min(1, 0.2 + 4 * i / RATE) for i, x in enumerate(steady)]}
        file, offsets = b"", {}
        for name, samples in sounds.items():
            offsets[name] = len(file)
            file += pcm(samples)
        path = self.dir / "a \"b\".resource"
        path.write_bytes(b"\0" * 32 + b"FSB5 but not a sound" + bytes(12) + file)
        found, looked_at = sound_loops.find(self.tool, self.player, [path])
        self.assertEqual((looked_at, [s["offset"] - 64 for s in found]),
                         (len(sounds), [offsets["gap"], offsets["soft start"]]))
        sound, _ = found
        self.assertEqual((sound["file"], sound["size"]), (str(path), len(pcm(sounds["gap"]))))
        self.assertAlmostEqual(sound["gap_ms"], 80, delta=4)
        self.assertTrue(0.05 * RATE <= sound["start"] < 0.12 * RATE, sound)
        self.assertTrue(2.98 * RATE < sound["end"] < 3.05 * RATE, sound)

        changed, record = sound_loops.repair({"x.resource": path}, self.player, self.dir / "out", self.tool)
        self.assertEqual(len(record["repaired"]), 2)  # they played as they should in all three ways
        before, after = path.read_bytes(), bytearray(changed["x.resource"].read_bytes())
        for name in ("gap", "soft start"):
            at = 64 + offsets[name]
            self.assertNotEqual(after[at:at + 96], before[at:at + 96])
            after[at:at + 96] = before[at:at + 96]
        self.assertEqual(after, before)
        self.assertEqual(sound_loops.find(self.tool, self.player, [changed["x.resource"]])[0], [])  # not a second time

    def test_check(self):
        """The player has the last word on the loop: without one a sound repeats whole, and it corrects one that can't
        be. A place without a sound doesn't pass."""
        sound = pcm(noise(2))
        head, data = header(sound), sound[len(header(sound)):]
        files = [sound, *(sound_loops.with_loop(head, *loop) + data
                          for loop in ((5000, 80000), (5000, 2 * RATE), (80000, 5000)))]
        path = self.dir / "check.resource"
        path.write_bytes(b"".join(files))
        run = subprocess.run([self.tool, "--check", self.player, path, *(str(i * len(sound)) for i in range(5))],
                             capture_output=True, text=True, check=True)
        rows = [json.loads(line) for line in run.stdout.splitlines()]
        self.assertEqual([r["ok"] for r in rows], [True, True, True, True, False])
        self.assertEqual([(r["start"], r["end"]) for r in rows[:3]],
                         [(0, 2 * RATE - 1), (5000, 80000), (5000, 2 * RATE - 1)])
        self.assertNotEqual((rows[3]["start"], rows[3]["end"]), (80000, 5000))

    def test_the_join_is_smooth(self):
        """A tone's loop is cut where it goes on in phase."""
        hum = [0.3 * math.sin(2 * math.pi * 100.7 * i / RATE) for i in range(3 * RATE)]
        path = self.dir / "hum.resource"
        path.write_bytes(pcm(quiet(0.05) + hum + quiet(0.03)))
        (sound,), _ = sound_loops.find(self.tool, self.player, [path])
        periods = (sound["end"] + 1 - sound["start"]) * 100.7 / RATE
        self.assertAlmostEqual(periods, round(periods), delta=0.01)

    def test_a_library_without_fmod(self):
        with self.assertRaisesRegex(sound_loops.SoundLoopError, "sound engine can't be used"):
            sound_loops.find(self.tool, "/usr/lib/libz.dylib", [self.dir / "none.resource"])


if __name__ == "__main__":
    unittest.main()
