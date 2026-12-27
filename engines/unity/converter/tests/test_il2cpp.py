"""IL2CPP games: inspection, the IL2CPP player template, the build tools check and the boot test's log lines.

    python3 -m unittest tests.test_il2cpp

The translation itself (il2cpp.build, about a minute) is checked end to end on Lantern Run: see converter/README.md.
"""
import hashlib
import json
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from gameport import il2cpp, shader_library, validate
from gameport.assemble import Template, assemble
from gameport.inspect_game import blockers, inspect
from gameport.tools import ToolError
from tests.test_assemble import fake_unity
from tests.test_inspect import serialized_file


def pe_file(machine):
    """The start of a Windows PE file for `machine` (0x8664 x64, 0x14C x86), as far as pe_machine() reads it."""
    head = bytearray(0x100)
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, 0x80)
    head[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", head, 0x84, machine)
    return bytes(head)


def il2cpp_game(root, game_assembly=0x8664):
    """A Windows IL2CPP game folder: no Managed folder; its code is GameAssembly.dll (None: missing)."""
    data = root / "Game" / "Game_Data"
    (data / "il2cpp_data/Metadata").mkdir(parents=True)
    (data / "il2cpp_data/Metadata/global-metadata.dat").write_bytes(b"metadata")
    (data / "app.info").write_text("Company\nGame")
    for name in ("globalgamemanagers", "level0"):
        (data / name).write_bytes(serialized_file(22, "6000.3.24f1"))
    (data / "ScriptingAssemblies.json").write_text(json.dumps({
        "names": ["Assembly-CSharp.dll", "UnityEngine.CoreModule.dll", "UnityEngine.AMDModule.dll",
                  "UnityEngine.UI.dll"], "types": [16, 2, 2, 16]}))
    (root / "Game/UnityPlayer.dll").write_bytes(pe_file(0x8664))
    if game_assembly:
        (root / "Game/GameAssembly.dll").write_bytes(pe_file(game_assembly))
    return root / "Game"


def add_il2cpp_player(unity):
    """The IL2CPP parts of a fake Unity install: the player template and the engine modules it has."""
    mss = unity / "PlaybackEngines/MacStandaloneSupport/Variations"
    shutil.copytree(mss / "macos_arm64_player_nondevelopment_mono", mss / "macos_arm64_player_nondevelopment_il2cpp")
    (mss / "macos_arm64_player_nondevelopment_il2cpp/UnityPlayer.app/Contents/Frameworks").mkdir()
    (mss / "il2cpp/Managed").mkdir(parents=True)
    (mss / "il2cpp/Managed/UnityEngine.CoreModule.dll").write_bytes(b"MZ")


class InspectTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_an_x64_il2cpp_game_is_supported(self):
        profile = inspect(il2cpp_game(self.root))
        self.assertEqual(profile["backend"], "il2cpp")
        self.assertEqual(profile["game_assembly_architecture"], "x64")
        self.assertEqual(blockers(profile), [])

    def test_a_missing_game_assembly_is_a_plain_reason(self):
        problems = blockers(inspect(il2cpp_game(self.root, game_assembly=None)))
        self.assertEqual(len(problems), 1)
        self.assertIn("GameAssembly.dll", problems[0])

    def test_32_bit_code_is_a_plain_reason(self):
        problems = blockers(inspect(il2cpp_game(self.root, game_assembly=0x14C)))
        self.assertEqual(len(problems), 1)
        self.assertIn("only 64-bit (x64) code", problems[0])


class AssembleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.unity = fake_unity(self.root)
        add_il2cpp_player(self.unity)
        self.game = il2cpp_game(self.root)
        dylib = self.root / "GameAssembly.dylib"
        dylib.write_bytes(b"translated code")
        self.app = self.root / "Game.app"
        self.manifest = assemble(self.game / "Game_Data", Template(self.unity, "il2cpp"), self.app,
                                 frameworks={"GameAssembly.dylib": dylib,
                                             "GameAssembly.dll": self.game / "GameAssembly.dll"})

    def test_the_code_goes_into_frameworks(self):
        frameworks = self.app / "Contents/Frameworks"
        self.assertEqual((frameworks / "GameAssembly.dylib").read_bytes(), b"translated code")
        self.assertEqual((frameworks / "GameAssembly.dll").read_bytes(), pe_file(0x8664))
        self.assertEqual(sorted(self.manifest["frameworks"]), ["GameAssembly.dll", "GameAssembly.dylib"])

    def test_no_mono_configuration(self):
        self.assertFalse((self.app / "Contents/MonoBleedingEdge").exists())

    def test_metadata_is_copied_unchanged(self):
        self.assertEqual((self.app / "Contents/Resources/Data/il2cpp_data/Metadata/global-metadata.dat").read_bytes(),
                         b"metadata")

    def test_scripting_assemblies_keep_everything_the_mac_player_can_load(self):
        doc = json.loads((self.app / "Contents/Resources/Data/ScriptingAssemblies.json").read_text())
        self.assertEqual(doc, {"names": ["Assembly-CSharp.dll", "UnityEngine.CoreModule.dll", "UnityEngine.UI.dll"],
                               "types": [16, 2, 16]})


class ToolchainTests(unittest.TestCase):
    def test_missing_command_line_tools_say_how_to_install_them(self):
        failed = mock.Mock(returncode=2, stdout="")
        with mock.patch("gameport.il2cpp.subprocess.run", return_value=failed):
            with self.assertRaises(ToolError) as caught:
                il2cpp.find_toolchain("/nonexistent", "6000.3.24f1")
        self.assertIn("xcode-select --install", str(caught.exception))

    def test_a_missing_translator_says_how_to_set_it_up(self):
        if not Path("/usr/bin/xcode-select").is_file() or not il2cpp.subprocess.run(
                ["/usr/bin/xcode-select", "-p"], capture_output=True).returncode == 0:
            self.skipTest("Apple's Command Line Tools are not installed")
        with self.assertRaises(ToolError) as caught:
            il2cpp.find_toolchain("/nonexistent", "6000.3.24f1", lift_python="/nonexistent/python")
        self.assertIn("setup_il2cpp.sh", str(caught.exception))

    def toolchain_with_header(self, rel):
        """find_toolchain on a Unity install that has il2cpp-api-functions.h at rel (None: nowhere), with working
        Command Line Tools and translator."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / "dev").mkdir()
        (root / "sdk").mkdir()
        unity = root / "Unity.app/Contents"
        unity.mkdir(parents=True)
        if rel:
            (unity / rel).parent.mkdir(parents=True)
            (unity / rel).write_text("// il2cpp api")

        def run(argv, **kw):
            out = {"--find": sys.executable, "--show-sdk-path": str(root / "sdk"), "-p": str(root / "dev")}
            return mock.Mock(returncode=0, stdout=out.get(argv[1], "") + "\n")
        with mock.patch("gameport.il2cpp.subprocess.run", side_effect=run):
            return il2cpp.find_toolchain(unity, "6000.0.62f1", lift_python=sys.executable)

    def test_the_api_header_is_found_where_unity_6000_3_keeps_it(self):
        rel = "Resources/Scripting/il2cpp/libil2cpp/il2cpp-api-functions.h"
        tools = self.toolchain_with_header(rel)
        self.assertTrue(tools["api_header"].endswith("/Contents/" + rel))

    def test_the_api_header_is_found_where_unity_2020_to_6000_0_keeps_it(self):
        rel = "il2cpp/libil2cpp/il2cpp-api-functions.h"
        tools = self.toolchain_with_header(rel)
        self.assertTrue(tools["api_header"].endswith("/Contents/" + rel))

    def test_a_missing_api_header_says_to_reinstall_unity(self):
        with self.assertRaises(ToolError) as caught:
            self.toolchain_with_header(None)
        self.assertIn("Reinstall this Unity version", str(caught.exception))


class LifterSemanticsTests(unittest.TestCase):
    def test_lifted_instructions_compute_what_x86_does(self):
        """converter/il2cpp/lift/test_sem.py: lifted x86 instructions compiled for arm64 and run, against Python's
        expected values and (with Rosetta) the same code run as x86-64. It needs the lifter's Python (iced-x86)."""
        if not il2cpp.LIFT_PYTHON.is_file() or platform.machine() != "arm64" or not shutil.which("clang"):
            self.skipTest("needs Apple Silicon, clang and tools/il2cpp/venv (converter/helpers/setup_il2cpp.sh)")
        p = subprocess.run([str(il2cpp.LIFT_PYTHON), "-m", "unittest", "test_sem"], cwd=il2cpp.LIFT,
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 0, p.stdout[-3000:] + p.stderr[-6000:])


class LiftSummaryTests(unittest.TestCase):
    def test_breakpoints_and_fail_fast_are_not_counted_as_unsupported(self):
        report = Path(tempfile.mkdtemp()) / "lift_report.txt"
        self.addCleanup(shutil.rmtree, report.parent)
        report.write_text("functions 28997\ninstructions 1610329\nunsupported instruction sites 22775 (1.414%)\n"
                          "patchable entries 28760\ntop unsupported:\n   20873 no semantics for int3\n"
                          "     310 no semantics for int\n     157 no semantics for vmovsd\n")
        self.assertEqual(il2cpp.lift_summary(report),
                         {"functions": 28997, "instructions": 1610329, "unsupported": 1592})


@unittest.skipUnless(shutil.which("clang") and platform.machine() == "arm64", "an arm64 Mac with clang")
class PehostRuntimeTests(unittest.TestCase):
    """pehost stand-ins built with the runtime's own sources and called as the game's code calls them: a C test
    program (pehost_*_test.c) that prints "N checks, F failed"."""

    def run_c_test(self, name, make_args=lambda tmp: [], link=(), included=None):
        """included: the runtime source the test includes itself, for its static functions. lib.c and picture.c, which
        call the DLL's il2cpp exports, are left out."""
        src = il2cpp.PEHOST / "src"
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            subprocess.run([sys.executable, il2cpp.PEHOST / "tools/gen_bridges.py", src, tmp], check=True,
                           capture_output=True)
            names = {n for f in ("lib.c", "picture.c") for n in re.findall(r"\bAPI_il2cpp_\w+", (src / f).read_text())}
            names |= {f"API_il2cpp_{n}" for n in re.findall(r"\bIL2CPP\((\w+)", (src / "picture.c").read_text())}
            (tmp / "api_index.h").write_text(f"enum {{ {', '.join(sorted(names))} }};\n")
            exe = tmp / name
            runtime = [s for s in sorted(src.glob("*.c")) if s.name not in ("main.c", "lib.c", "picture.c", included)]
            build = subprocess.run(
                ["clang", *il2cpp.RUNTIME_FLAGS, "-I", il2cpp.LIFT / "rt", "-I", src, "-I", tmp, *runtime,
                 Path(__file__).parent / f"{name}.c", "-lffi", *link, "-o", exe], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr[-3000:])
            run = subprocess.run([exe, *make_args(tmp)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertRegex(run.stdout, r"\d+ checks, 0 failed")

    def test_directory_listing(self):
        """NtQueryDirectoryFile, which .NET's Directory.GetFiles calls on Windows."""
        def listed(tmp):
            (tmp / "listed").mkdir()
            return [tmp / "listed"]
        self.run_c_test("pehost_files_test", listed)

    def test_baselib_system_semaphore(self):
        """Baselib_SystemSemaphore_*, which Unity 2022.3's runtime needs as it starts."""
        self.run_c_test("pehost_baselib_test")

    def test_cursor(self):
        """Custom cursors at most 32 points, as Windows shows them; no jump as the pointer is locked (cursor.c)."""
        self.run_c_test("pehost_cursor_test", link=("-framework", "AppKit"))

    def test_pointer_place(self):
        """The pointer's place, which NatsunoAto's scripts read and set around locking it (cursor.c)."""
        self.run_c_test("pehost_pointer_test")

    def test_covered_window(self):
        """Vertical sync off while the game's window is covered, unseen by the game (occlusion.c)."""
        self.run_c_test("pehost_occlusion_test", link=("-framework", "AppKit"))

    def test_ready_made_shader_libraries(self):
        """The archive of compiled shaders that shader_library.py writes, given to the player instead of compiling
        (shaderlib.c); a damaged one is left out."""
        def archives(tmp):
            texts = {f"source {i}": f"library of source {i} " * (i + 1) for i in range(40)}
            texts["uses SUPPORTED"] = "with the macro"
            keys = []
            for source, library in texts.items():
                keys.append(hashlib.sha256(source.encode()).hexdigest()[:24])
                (tmp / f"{keys[-1]}.metallib").write_text(library)
            options = {"language": (2, 3), "invariant": True, "macros": {"UNSUPPORTED": 0, "SUPPORTED": 1}}
            good = tmp / "good.bin"
            packed = shader_library.pack(tmp, keys, good, options, block_size=1000)
            self.assertEqual(packed["libraries"], 41)
            data = good.read_bytes()
            blocks = struct.unpack_from("<I", data, 12)[0]
            self.assertGreater(blocks, 8)  # more than pehost keeps unpacked
            damaged = {"empty.bin": b"", "short.bin": data[:20], "magic.bin": b"X" + data[1:], "cut.bin": data[:1200],
                       "half.bin": data[:len(data) * 2 // 3], "count.bin": data[:8] + b"\xff" * 8 + data[16:],
                       "block.bin": data[:16] + struct.pack("<I", 1) + data[20:],
                       "bytes.bin": data[:-600] + bytes(600)}
            for name, content in damaged.items():
                (tmp / name).write_bytes(content)
            return [good, *(tmp / name for name in damaged), tmp / "missing.bin"]
        self.run_c_test("pehost_shaderlib_test", archives, link=("-framework", "Foundation"))

    def test_the_rest_of_the_runtimes_imports(self):
        """User, computer and module names, the Windows version, CryptoAPI random numbers, pipes, COM's context token,
        BSTRs and SAFEARRAYs, and Winsock with the network down, as Unity 2022.3's runtime calls them."""
        self.run_c_test("pehost_win32_test")

    def test_calls_between_the_player_and_the_dll(self):
        """Finding lifted functions by address, exports that run on their own, and an exception from a Mac function
        reaching the DLL code that called it (il2cpp_raise_exception), through the calls in between (lib.c,
        native.c)."""
        self.run_c_test("pehost_calls_test", link=(il2cpp.PEHOST / "src/picture.c",))

    def test_stopping_threads_for_the_collector(self):
        """A thread that is stopped goes on with what it waits for in the kernel (CoreAudio's never recovered from
        less), and the collector finds the values in its registers (k32_thread.c)."""
        self.run_c_test("pehost_threads_test")

    def test_the_picture_chosen_at_the_start(self):
        """The question as the game starts, and the 3D drawn smaller only while the render pipeline draws
        (picture.c)."""
        self.run_c_test("pehost_picture_test", link=("-framework", "AppKit"), included="picture.c")

    def test_calls_of_engine_functions(self):
        """The Mac player's functions get the DLL's arguments and give back their results, with and without libffi
        (foreign.c)."""
        self.run_c_test("pehost_icalls_test", included="foreign.c")


class CompileSchedulingTests(unittest.TestCase):
    """il2cpp.run_all: how the C files are compiled side by side."""

    def run_jobs(self, memories, workers, budget, fail=None):
        lock, running, events = threading.Lock(), {}, []

        def run(name):
            with lock:
                running[name] = memories[name]
                events.append((name, sum(running.values())))
            time.sleep(0.02)
            with lock:
                del running[name]
            if name == fail:
                raise RuntimeError(name)

        done = []
        il2cpp.run_all(run, [(name, memory) for name, memory in memories.items()], workers, budget, done.append)
        return events, done

    def test_the_biggest_start_first_and_the_memory_stays_within_the_budget(self):
        memories = {"small1": 1, "giant1": 6, "small2": 1, "giant2": 6, "small3": 1, "big": 3}
        events, done = self.run_jobs(memories, workers=4, budget=12)
        self.assertEqual({name for name, _ in events[:2]}, {"giant1", "giant2"})
        self.assertLessEqual(max(memory for _, memory in events), 12)
        self.assertEqual(sorted(name for name, _ in events), sorted(memories))
        self.assertEqual(done, list(range(1, 7)))

    def test_one_bigger_than_the_budget_runs_alone(self):
        events, _ = self.run_jobs({"huge": 50, "small1": 1, "small2": 1}, workers=3, budget=10)
        self.assertEqual(events[0], ("huge", 50))
        self.assertEqual(len(events), 3)

    def test_the_first_error_stops_new_compiles(self):
        memories = {f"part{i}": 10 - i for i in range(8)}
        with self.assertRaisesRegex(RuntimeError, "part0"):
            self.run_jobs(memories, workers=1, budget=100, fail="part0")

    def test_the_memory_estimate_matches_what_clang_took(self):
        """NatsunoAto, clang -O1 peak memory: 3.8 MB of small functions, one function of 3.2 MB, one of 8.3 MB."""
        for size, biggest, measured in ((3_802_682, 56_241, 620_691_456), (3_159_776, 3_158_902, 1_862_189_056),
                                        (8_288_905, 8_288_885, 3_176_251_392)):
            self.assertAlmostEqual(il2cpp.compile_memory(size, biggest) / measured, 1, delta=0.1)


class BootLogTests(unittest.TestCase):
    LOG = ("[pehost 0100] GameAssembly.dylib: /x/Game.app/Contents/Frameworks/GameAssembly.dll, 241 of 241 il2cpp "
           "exports (0 missing); DllMain(PROCESS_ATTACH)\nInitialize engine version: 6000.3.24f1 (x)\n"
           "[Subsystems] Discovering subsystems at path /x/Game.app/Contents/Resources/Data/UnitySubsystems\n"
           "Initializing Metal device caps: Apple M9 Test\nUnloadTime: 3.07 ms\n")

    def scan(self, text, markers):
        log = validate.PlayerLog(markers)
        log.feed(text)
        log.close()
        return log

    def test_the_translated_code_loading_counts_as_scripts(self):
        log = self.scan(self.LOG, validate.IL2CPP_MARKERS)
        self.assertEqual(log.milestones(), {"engine": True, "metal": True, "scripts": True, "scene": True})
        self.assertFalse(self.scan(self.LOG, validate.MARKERS).milestones()["scripts"])

    def test_the_data_path_comes_from_the_subsystems_line(self):
        self.assertEqual(self.scan(self.LOG, validate.IL2CPP_MARKERS).mono_path,
                         "/x/Game.app/Contents/Resources/Data/UnitySubsystems")

    def test_translated_code_crashes_and_missing_windows_functions_count_as_crashes(self):
        log = self.scan("\n[pehost] CRASH: signal 11 (Segmentation fault: 11), fault address 0x0\n"
                        "[pehost 0100] UNIMPLEMENTED KERNEL32.dll!GetFoo(0x1, 0x2, ...) called from F_1\n",
                        validate.IL2CPP_MARKERS)
        self.assertEqual(len(log.crash), 2)


if __name__ == "__main__":
    unittest.main()
