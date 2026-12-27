"""Tests for converting without the Unity Editor: Mac players downloaded from Unity (unity_players.py), the IL2CPP
API list from Il2CppVersions (il2cpp_api.py), and how tools, il2cpp and preflight use them. No network: downloads
go through fake fetch functions, and pkgutil through a fake expand.

    cd converter && python3 -m unittest tests.test_unity_downloads
"""
import base64
import contextlib
import errno
import hashlib
import itertools
import json
import os
import plistlib
import shutil
import signal
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gameport import cancel, il2cpp, il2cpp_api, preflight, tools
from gameport import unity_players as U
from gameport.assemble import Template

VERSION, CHANGESET = "6000.3.11f1", "3000ef702840"
BASE = f"https://download.unity3d.com/download_unity/{CHANGESET}"
PKG = {"mono": f"{BASE}/MacEditorTargetInstaller/UnitySetup-Mac-Mono-Support-for-Editor-{VERSION}.pkg",
       "il2cpp": f"{BASE}/MacEditorTargetInstaller/UnitySetup-Mac-IL2CPP-Support-for-Editor-{VERSION}.pkg"}
PKG_BYTES = {"mono": b"mono package " * 50, "il2cpp": b"il2cpp package " * 50}
API = ["il2cpp_init", "il2cpp_shutdown", "il2cpp_set_data_dir", "il2cpp_domain_get"]


def md5(data):
    return "md5-" + base64.b64encode(hashlib.md5(data).digest()).decode()


def mod(id_, backend, platform_bytes=None):
    data = platform_bytes if platform_bytes is not None else PKG_BYTES[backend]
    return {"id": id_, "type": "PKG", "url": PKG[backend], "downloadSize": {"value": len(data), "unit": "BYTE"},
            "installedSize": {"value": 10 * len(data), "unit": "BYTE"}, "integrity": md5(data)}


def release_record():
    """Shaped like Unity's answer for 6000.3.11f1: mac-mono with the Linux Editor, mac-il2cpp with the Mac Editor."""
    return {"offset": 0, "limit": 1, "total": 1, "results": [{
        "version": VERSION, "shortRevision": CHANGESET, "stream": "LTS", "downloads": [
            {"platform": "LINUX", "architecture": "X86_64", "modules": [mod("mac-mono", "mono"),
                                                                         {"id": "mac-server", "type": "PKG", "url": "x"}]},
            {"platform": "MAC_OS", "architecture": "ARM64", "modules": [mod("mac-il2cpp", "il2cpp")]},
            {"platform": "WINDOWS", "architecture": "X86_64", "modules": [
                {"id": "mac-mono", "type": "EXE", "url": f"{BASE}/TargetSupportInstaller/x.exe"}]},
        ]}]}


CHINESE, CHINESE_CHANGESET = "2022.3.2f1c1", "0123456789ab"
CHINESE_BASE = f"https://download.unitychina.cn/download_unity/{CHINESE_CHANGESET}/"
CHINESE_PKG = {backend: f"MacEditorTargetInstaller/UnitySetup-Mac-{name}-Support-for-Editor-{CHINESE}.pkg"
               for backend, name in (("mono", "Mono"), ("il2cpp", "IL2CPP"))}


def chinese_server():
    """Shaped like Unity China's lists: Mac-Mono is with the Linux Editor, Mac-IL2CPP with the Mac one."""
    def listed(section, backend, md5=""):
        size = len(PKG_BYTES[backend])
        return (f"[Unity]\ntitle = Unity {CHINESE}\nsize = 1\n\n[{section}]\ntitle = 100% Mac\n"
                f"url = {CHINESE_PKG[backend]}\n{md5}install = false\nsize = {size}\n"
                f"installedsize = {10 * size}\n").encode()
    mono = hashlib.md5(PKG_BYTES["mono"]).hexdigest()
    return Server({f"{CHINESE_BASE}unity-{CHINESE}-linux.ini": listed("Mac-Mono", "mono", f"md5 = {mono}\n"),
                   f"{CHINESE_BASE}unity-{CHINESE}-osx.ini": listed("Mac-IL2CPP", "il2cpp"),
                   **{CHINESE_BASE + CHINESE_PKG[backend]: data for backend, data in PKG_BYTES.items()},
                   U.RELEASE_API.format(version=CHINESE): b'{"results": []}'})


def header(names):
    return "\n".join(f"DO_API(void, {n}, ());" for n in names) + "\n"


class Server:
    """A fake internet: url -> bytes; anything else is a 404, as curl -f reports it."""

    def __init__(self, files):
        self.files, self.calls = files, []

    def fetch(self, url, dst):
        self.calls.append(url)
        if url not in self.files:
            raise OSError("curl: (22) The requested URL returned error: 404")
        Path(dst).write_bytes(self.files[url])


def fake_expand(pkg, dst):
    """What pkgutil --expand-full makes of a Mac Build Support .pkg: TargetSupport.pkg.tmp/Payload/..."""
    backend = "il2cpp" if b"il2cpp" in Path(pkg).read_bytes() else "mono"
    payload = Path(dst) / "TargetSupport.pkg.tmp" / "Payload"
    for kind in "development", "nondevelopment":
        player = payload / f"Variations/macos_arm64_player_{kind}_{backend}/UnityPlayer.app/Contents"
        for rel in ["MacOS/UnityPlayer", "Resources/unity default resources"]:
            (player / rel).parent.mkdir(parents=True, exist_ok=True)
            (player / rel).write_text(backend)
    for rel in [f"Variations/{backend}/Managed/UnityEngine.CoreModule.dll", "MonoBleedingEdge/etc/mono/config",
                "Source/Player/MacPlayer/MacPlayerEntryPoint/Resources/PlayerIcon.icns",
                "Source/Player/MacPlayer/MacPlayerEntryPoint/Resources/MainMenu.nib/keyedobjects.nib"]:
        (payload / rel).parent.mkdir(parents=True, exist_ok=True)
        (payload / rel).write_text("shared")


class Downloads(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = os.environ.get("GAMEPORT_DATA_DIR")
        os.environ["GAMEPORT_DATA_DIR"] = self.tmp.name
        files = {U.RELEASE_API.format(version=VERSION): json.dumps(release_record()).encode(),
                 PKG["mono"]: PKG_BYTES["mono"], PKG["il2cpp"]: PKG_BYTES["il2cpp"]}
        self.server = Server(files)

    def tearDown(self):
        if self.saved is None:
            os.environ.pop("GAMEPORT_DATA_DIR", None)
        else:
            os.environ["GAMEPORT_DATA_DIR"] = self.saved
        self.tmp.cleanup()


class Players(Downloads):
    def test_modules_come_from_the_right_editor_lists(self):
        record = release_record()["results"][0]
        self.assertEqual(U.module(record, "mono")["url"], PKG["mono"])  # listed with the Linux Editor only
        self.assertEqual(U.module(record, "il2cpp")["url"], PKG["il2cpp"])
        self.assertEqual(U.module(record, "il2cpp")["md5"], md5(PKG_BYTES["il2cpp"])[4:])

    def test_a_player_is_downloaded_once_and_both_backends_share_a_folder(self):
        a = U.ensure(VERSION, "il2cpp", self.server.fetch, log=lambda m: None, expand=fake_expand)
        b = U.ensure(VERSION, "mono", self.server.fetch, log=lambda m: None, expand=fake_expand)
        again = U.ensure(VERSION, "il2cpp", self.server.fetch, log=lambda m: None, expand=fake_expand)
        self.assertEqual(a, b)
        self.assertEqual(a, again)
        self.assertEqual(self.server.calls.count(PKG["il2cpp"]), 1)
        self.assertTrue(U.has_backend(VERSION, "mono") and U.has_backend(VERSION, "il2cpp"))
        self.assertEqual(U.changeset(VERSION), CHANGESET)
        self.assertEqual(list(U.cached_versions()), [VERSION])
        self.assertEqual([p.name for p in (U.root() / VERSION).iterdir() if p.name.startswith(".")], [])

    def test_a_second_player_that_did_not_get_here_whole(self):
        """The first try stops at any of its moves: the disk is full, or it was cancelled. The next one gets the player
        again."""
        def with_a_link(pkg, dst):
            fake_expand(pkg, dst)
            (Path(dst) / "TargetSupport.pkg.tmp/Payload/Tools").symlink_to("Source")
        for first, second in ("mono", "il2cpp"), ("il2cpp", "mono"):
            for error in OSError(28, "No space left on device"), KeyboardInterrupt:
                for of, name in (os, "replace"), (Path, "rename"):
                    for stop_at in itertools.count(1):
                        shutil.rmtree(U.root(), ignore_errors=True)
                        U.ensure(VERSION, first, self.server.fetch, log=lambda m: None, expand=with_a_link)
                        calls, real = [], getattr(of, name)

                        def stops(*args, **kw):
                            calls.append(args)
                            if len(calls) == stop_at:
                                raise error
                            return real(*args, **kw)
                        with mock.patch.object(of, name, stops), contextlib.suppress(OSError, KeyboardInterrupt):
                            U.ensure(VERSION, second, self.server.fetch, log=lambda m: None, expand=with_a_link)
                        if len(calls) < stop_at:  # there is no such move
                            break
                        self.assertEqual((U.has_backend(VERSION, first), U.has_backend(VERSION, second)), (True, False))
                        target = U.ensure(VERSION, second, self.server.fetch, log=lambda m: None, expand=with_a_link)
                        self.assertTrue((target / "Tools").is_symlink())
                        for backend in first, second:
                            player = target / f"Variations/macos_arm64_player_nondevelopment_{backend}/UnityPlayer.app"
                            self.assertEqual((player / "Contents/MacOS/UnityPlayer").read_text(), backend)
                            resources = player / "Contents/Resources/unity default resources"
                            self.assertEqual(resources.read_text(), backend)
                        self.assertEqual(sorted(os.listdir(U.root() / VERSION)),
                                         ["MacStandaloneSupport", "release.json"])
                    self.assertGreater(stop_at, 2)

    def test_players_on_another_disk(self):
        """The first one's folder was moved there and a link left here. Nothing can be renamed from one to the other."""
        here = U.ensure(VERSION, "mono", self.server.fetch, log=lambda m: None, expand=fake_expand)
        disk = Path(self.tmp.name).resolve() / "disk"
        disk.mkdir()
        here.rename(disk / here.name)
        here.symlink_to(disk / here.name)

        def within_one_disk(move):
            def moves(src, dst, **kw):
                if (disk in Path(src).resolve().parents) != (disk in Path(dst).resolve().parents):
                    raise OSError(errno.EXDEV, "Cross-device link")
                return move(src, dst, **kw)
            return moves
        with mock.patch.object(Path, "rename", within_one_disk(Path.rename)), \
                mock.patch.object(os, "replace", within_one_disk(os.replace)):
            U.ensure(VERSION, "il2cpp", self.server.fetch, log=lambda m: None, expand=fake_expand)
        self.assertTrue(here.is_symlink() and U.has_backend(VERSION, "mono") and U.has_backend(VERSION, "il2cpp"))
        self.assertEqual(os.listdir(disk), [here.name])

    def test_a_half_copied_player_goes_when_its_package_is_chosen(self):
        """An older converter could leave one. It counts as whole, so nothing downloads it again."""
        target = U.ensure(VERSION, "mono", self.server.fetch, log=lambda m: None, expand=fake_expand)
        player = target / "Variations/macos_arm64_player_nondevelopment_il2cpp/UnityPlayer.app/Contents"
        (player / "Frameworks").mkdir(parents=True)
        (player / "Frameworks/half").touch()
        package = Path(self.tmp.name) / Path(PKG["il2cpp"]).name
        package.write_bytes(PKG_BYTES["il2cpp"])
        U.add_package(package, VERSION, "il2cpp", expand=fake_expand)
        self.assertEqual((player / "MacOS/UnityPlayer").read_text(), "il2cpp")
        self.assertFalse((player / "Frameworks").exists())

    def test_a_disk_that_is_full_while_unpacking(self):
        failed = mock.Mock(returncode=1, stdout="", stderr="cpio read error: bad file format")
        for free, expected in ((63 << 20, "There isn't enough free space to unpack a.pkg."),
                               (65 << 20, "Couldn't unpack a.pkg: cpio read error: bad file format")):
            with mock.patch.object(U.subprocess, "run", return_value=failed), \
                    mock.patch.object(U.shutil, "disk_usage", return_value=mock.Mock(free=free)), \
                    self.assertRaises(U.PlayerError) as caught:
                U._expand(Path(self.tmp.name) / "a.pkg", Path(self.tmp.name) / "expanded")
            self.assertEqual(str(caught.exception), expected)

    def test_a_download_that_doesnt_match_unitys_checksum_is_refused(self):
        self.server.files[PKG["il2cpp"]] = b"x" * len(PKG_BYTES["il2cpp"])  # right size, wrong bytes
        with self.assertRaisesRegex(U.PlayerError, "checksum"):
            U.ensure(VERSION, "il2cpp", self.server.fetch, log=lambda m: None, expand=fake_expand)
        self.assertFalse(U.support_dir(VERSION).exists())

    def test_an_incomplete_download_is_refused(self):
        self.server.files[PKG["mono"]] = PKG_BYTES["mono"][:10]
        with self.assertRaisesRegex(U.PlayerError, "incomplete"):
            U.ensure(VERSION, "mono", self.server.fetch, log=lambda m: None, expand=fake_expand)

    def test_an_unknown_version(self):
        self.server.files[U.RELEASE_API.format(version="2099.1.1f1")] = b'{"results": []}'
        with self.assertRaisesRegex(U.PlayerError, "doesn't list"):
            U.ensure("2099.1.1f1", "mono", self.server.fetch, log=lambda m: None, expand=fake_expand)

    def test_ensure_unity_gives_a_player_only_install_that_assembles(self):
        with mock.patch.object(U, "_expand", fake_expand):
            contents, how = tools.ensure_unity(VERSION, {}, "il2cpp", log=lambda m: None, fetch=self.server.fetch)
        self.assertEqual(how, "downloaded")
        self.assertTrue(tools.is_player_only(contents))
        template = Template(contents, "il2cpp")
        self.assertEqual((template.version, template.build), (VERSION, CHANGESET))
        self.assertTrue(template.player.is_dir())
        # next time it is simply an install
        self.assertEqual(tools.ensure_unity(VERSION, {}, "il2cpp", fetch=self.server.fetch)[1], "installed")

    def test_unitys_chinese_edition(self):
        """Its packages are found by the build number in the game's own player."""
        server = chinese_server()
        for backend, md5sum in (("mono", md5(PKG_BYTES["mono"])[4:]), ("il2cpp", None)):
            state, info = tools.plan_unity(CHINESE, {}, backend, fetch=server.fetch, changeset=CHINESE_CHANGESET)
            self.assertEqual((state, info), ("download", {
                "url": CHINESE_BASE + CHINESE_PKG[backend], "size": len(PKG_BYTES[backend]), "md5": md5sum,
                "installed_size": 10 * len(PKG_BYTES[backend])}))
            with mock.patch.object(U, "_expand", fake_expand):
                contents, how = tools.ensure_unity(CHINESE, {}, backend, log=lambda m: None, fetch=server.fetch,
                                                   changeset=CHINESE_CHANGESET)
            template = Template(contents, backend)
            self.assertEqual((how, template.version, template.build), ("downloaded", CHINESE, CHINESE_CHANGESET))
        self.assertNotIn(U.RELEASE_API.format(version=CHINESE), server.calls)
        self.assertEqual(sorted(os.listdir(U.root() / CHINESE)), ["MacStandaloneSupport", "release.json"])

    def test_the_chinese_edition_without_its_build_number(self):
        """Unity's list has nothing of it."""
        self.assertEqual(tools.plan_unity(CHINESE, {}, "mono", fetch=chinese_server().fetch),
                         ("missing", f"Unity doesn't list a version {CHINESE}."))

    def test_when_the_list_of_the_chinese_edition_cannot_be_had(self):
        server = chinese_server()

        def no_connection(url, dst):
            raise OSError("curl: (6) Could not resolve host")
        for name, fetch in (("linux", server.fetch), ("osx", server.fetch), (None, no_connection)):
            if name:  # Unity's server says that there is none
                del server.files[f"{CHINESE_BASE}unity-{CHINESE}-{name}.ini"]
            expected = ("missing", f"Unity doesn't list a version {CHINESE}.") if name else (
                "offline", f"Couldn't ask Unity about version {CHINESE} (curl: (6) Could not resolve host). Check the "
                           "internet connection and try again.")
            self.assertEqual(tools.plan_unity(CHINESE, {}, "mono", fetch=fetch, changeset=CHINESE_CHANGESET), expected)
            self.assertEqual(os.listdir(U.root() / CHINESE), [])

    def test_a_disk_without_room_for_the_player(self):
        def full(_pkg, _dst):
            raise U.PlayerError("Couldn't unpack it: cpio: write failed")
        size = len(PKG_BYTES["mono"])
        for free, expected in ((11 * size, "Couldn't unpack it.* Or install"), (
                11 * size - 1, "There isn't enough free space for Unity 6000.3.11f1's Mac player: it needs 0.0 GB, and "
                               "0.0 GB is free.$")):
            with mock.patch.object(U, "_expand", full), \
                    mock.patch.object(U.shutil, "disk_usage", return_value=mock.Mock(free=free)), \
                    self.assertRaisesRegex(tools.ToolError, f"^{expected}"):
                tools.ensure_unity(VERSION, {}, "mono", log=lambda m: None, fetch=self.server.fetch)

    def test_downloading_can_be_turned_off(self):
        with self.assertRaisesRegex(tools.ToolError, "needs Unity"):
            tools.ensure_unity(VERSION, {"unity_download": False}, "mono", fetch=self.server.fetch)
        self.assertEqual(self.server.calls, [])

    def test_plan_unity(self):
        state, info = tools.plan_unity(VERSION, {}, "il2cpp", fetch=self.server.fetch)
        self.assertEqual((state, info["url"], info["size"]), ("download", PKG["il2cpp"], len(PKG_BYTES["il2cpp"])))
        self.assertNotIn(PKG["il2cpp"], self.server.calls)  # planning downloads no player
        offline = Server({})
        self.assertEqual(tools.plan_unity("6000.3.12f1", {}, "il2cpp", fetch=offline.fetch)[0], "offline")
        self.assertEqual(tools.plan_unity(VERSION, {"unity_download": False}, "mono")[0], "missing")


class DownloadedPackage(Downloads):
    """A Mac Build Support .pkg the user downloaded, chosen with Use Downloaded Package (--install-package)."""

    def pkg(self, backend, data=None):
        path = Path(self.tmp.name) / "Downloads" / Path(PKG[backend]).name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(PKG_BYTES[backend] if data is None else data)
        return path

    def install(self, path):
        with mock.patch.object(tools, "downloader", lambda timeout=0: self.server.fetch), \
                mock.patch.object(U, "_expand", fake_expand):
            return preflight.install_package("unity_player", path)

    def test_the_file_name_says_version_and_backend(self):
        self.assertEqual(U.package_info(Path(PKG["il2cpp"]).name), (VERSION, "il2cpp"))
        self.assertEqual(U.package_info("UnitySetup-Mac-Mono-Support-for-Editor-2021.1.29f1.pkg"), ("2021.1.29f1", "mono"))
        self.assertEqual(U.package_info(Path(CHINESE_PKG["mono"]).name), (CHINESE, "mono"))
        with self.assertRaisesRegex(ValueError, "isn't a Mac Build Support package"):
            U.package_info("Unity-6000.3.11f1.pkg")  # the Editor

    def test_a_downloaded_package_becomes_the_player(self):
        source = self.pkg("il2cpp")
        answer = self.install(source)
        self.assertEqual((answer["ok"], answer["kind"], answer["version"], answer["checked_with_unity"]),
                         (True, "unity_player", VERSION, True))
        self.assertTrue(U.has_backend(VERSION, "il2cpp"))
        self.assertTrue(source.is_file())  # only read
        self.assertNotIn(PKG["il2cpp"], self.server.calls)  # nothing downloaded again
        self.assertEqual(tools.ensure_unity(VERSION, {}, "il2cpp", fetch=self.server.fetch)[1], "installed")

    def test_a_cancel_while_it_is_unpacked(self):
        """Nothing of it stays, also after the Mac app's SIGTERM, which would end Python at once."""
        def nobody(*_):
            raise AssertionError("nobody listened")

        def expand(pkg, dst):
            fake_expand(pkg, dst)
            os.kill(os.getpid(), number)
        for number in cancel.SIGNALS:
            self.addCleanup(signal.signal, number, signal.signal(number, nobody))
        for number in cancel.SIGNALS:
            with mock.patch.object(tools, "downloader", lambda timeout=0: self.server.fetch), \
                    mock.patch.object(U, "_expand", expand), mock.patch.object(cancel, "_heard", False), \
                    self.assertRaises(KeyboardInterrupt):
                preflight.main(["--install-package", "unity_player", str(self.pkg("mono")), "--json"])
            self.assertEqual(os.listdir(U.root() / VERSION), ["release.json"])

    def test_a_package_that_isnt_unitys_is_refused(self):
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.install(self.pkg("il2cpp", b"x" * len(PKG_BYTES["il2cpp"])))
        with self.assertRaisesRegex(ValueError, "isn't the whole"):
            self.install(self.pkg("mono", PKG_BYTES["mono"][:5]))
        self.assertFalse(U.support_dir(VERSION).exists())

    def test_offline_the_package_is_still_checked_for_a_player(self):
        self.server.files.clear()
        answer = self.install(self.pkg("mono"))
        self.assertFalse(answer["checked_with_unity"])
        self.assertTrue(U.has_backend(VERSION, "mono"))


class Preflight(Downloads):
    def test_a_downloadable_player_doesnt_block(self):
        profile = {"unity": VERSION, "backend": "il2cpp"}
        with mock.patch.object(tools, "downloader", lambda timeout=0: self.server.fetch), \
                mock.patch.object(preflight.il2cpp, "find_build_tools", lambda lift_python=None: {}):
            needs, template = preflight.check_tools(profile, {})
        unity = needs[0]
        self.assertEqual(unity["status"], "ready")
        self.assertFalse(unity["blocking"])
        self.assertIn("will be downloaded", unity["summary"])
        self.assertIn("No Unity Editor needed", unity["summary"])
        self.assertIsNone(template)
        action = unity["action"]  # a file the user already has, or the browser, instead of the conversion's download
        self.assertEqual((action["kind"], action["url"], action["accept_extensions"]), ("unity_player", PKG["il2cpp"], ["pkg"]))

    def test_a_unity_without_the_player_that_was_downloaded_earlier(self):
        """An Editor comes first, but not when it lacks the Mac player for this game, and that is here."""
        U.ensure(VERSION, "il2cpp", self.server.fetch, log=lambda m: None, expand=fake_expand)
        package, folder = Path(self.tmp.name) / Path(PKG["mono"]).name, Path(self.tmp.name) / "mono"
        package.write_bytes(PKG_BYTES["mono"])
        fake_expand(package, folder)
        editor = Path(self.tmp.name) / "Unity.app/Contents"  # with the player for Mono games
        (editor / "PlaybackEngines").mkdir(parents=True)
        (folder / "TargetSupport.pkg.tmp/Payload").rename(editor / f"PlaybackEngines/{U.SUPPORT}")
        (editor / "MonoBleedingEdge/lib/mono/unityjit-macos").mkdir(parents=True)
        (editor / "Info.plist").write_bytes(plistlib.dumps({"CFBundleVersion": VERSION, "UnityBuildNumber": CHANGESET}))
        config = {"unity_roots": [str(editor)]}
        with mock.patch.object(preflight.il2cpp, "find_build_tools", lambda lift_python=None: {}), \
                mock.patch.object(preflight.il2cpp, "find_toolchain", lambda *_: {}), \
                mock.patch.object(preflight, "find_layouts"):
            for backend, summary in (
                    ("il2cpp", f"Unity {VERSION}'s Mac player (Mac Build Support (IL2CPP)) is here (no Unity Editor "
                               "needed)."),
                    ("mono", f"Unity {VERSION} with Mac Build Support (Mono) is installed.")):
                unity = preflight.check_tools({"unity": VERSION, "backend": backend}, config)[0][0]
                self.assertEqual((unity["status"], unity["summary"]), ("ready", summary))
            config["unity_download"] = False  # a conversion then takes nothing but the Editor (ensure_unity)
            unity = preflight.check_tools({"unity": VERSION, "backend": "il2cpp"}, config)[0][0]
            self.assertEqual(unity["status"], "missing")

    def test_the_chinese_edition(self):
        server = chinese_server()
        with mock.patch.object(tools, "downloader", lambda timeout=0: server.fetch):
            profile = {"unity": CHINESE, "backend": "mono", "unity_changeset": CHINESE_CHANGESET}
            unity = preflight.check_tools(profile, {})[0][0]
            self.assertEqual((unity["status"], unity["action"]["url"]), ("ready", CHINESE_BASE + CHINESE_PKG["mono"]))
            unity = preflight.check_tools(profile, {"unity_download": False})[0][0]
        self.assertEqual((unity["status"], unity["action"]["url"]), ("missing", "https://unity.cn/releases"))
        self.assertTrue(unity["action"]["instructions"].endswith(f"Install exactly {CHINESE} from there."))

    def test_the_chinese_edition_is_never_said_to_be_in_unity_hub(self):
        site = "from Unity's Chinese website (unity.cn/releases)"
        for backend, needs, support in (("mono", "", ""), ("il2cpp", " with Mac Build Support (IL2CPP)",
                                                           ", including 'Mac Build Support (IL2CPP)'")):
            for config, expected in (
                    ({"unity_download": False}, f"This game needs Unity {CHINESE}{needs}. Installed: none. Install "
                                                f"exactly {CHINESE} {site}{support}."),
                    ({}, f"Unity doesn't list a version {CHINESE}. Or install Unity {CHINESE}{needs} {site}.")):
                with mock.patch.object(tools, "unity_installs", return_value={}), \
                        self.assertRaises(tools.ToolError) as caught:
                    tools.ensure_unity(CHINESE, config, backend, log=lambda m: None, fetch=self.server.fetch)
                self.assertEqual(str(caught.exception), expected)
        with self.assertRaisesRegex(il2cpp_api.ApiError, r"\(IL2CPP\) from Unity's Chinese website \(unity.cn"):
            il2cpp_api.find_header(CHINESE, {"x"}, self.server.fetch, log=lambda m: None, folder=Path(self.tmp.name))


class ApiList(Downloads):
    def setUp(self):
        super().setUp()
        self.folder = Path(self.tmp.name) / "il2cpp-api"
        tree = {"tree": [{"path": f"api/{v}.h"} for v in ("6000.3.9f1", "6000.3.10f1", "6000.0.62f1", "6000.4.0f1")]
                + [{"path": "README.md"}]}
        self.server.files.update({il2cpp_api.TREE: json.dumps(tree).encode(),
                                  il2cpp_api.RAW.format(version="6000.3.10f1"): header(API).encode(),
                                  il2cpp_api.RAW.format(version="6000.3.9f1"): header(API[:-1]).encode()})

    def test_versions_order(self):
        self.assertEqual(il2cpp_api.candidates("6000.3.11f1", ["6000.3.9f1", "6000.3.10f1", "6000.3.12f1",
                                                                "6000.4.0f1", "6000.3.10p1", "6000.3.0b4"]),
                         ["6000.3.11f1", "6000.3.10p1", "6000.3.10f1", "6000.3.9f1", "6000.3.0b4"])
        with self.assertRaises(il2cpp_api.ApiError):
            il2cpp_api.candidates("../x", [])

    def test_the_exact_version(self):
        self.server.files[il2cpp_api.RAW.format(version=VERSION)] = header(API).encode()
        path, source = il2cpp_api.find_header(VERSION, set(API) | {"UnityMain"}, self.server.fetch, folder=self.folder)
        self.assertEqual((path.name, source), (f"{VERSION}.h", VERSION))
        self.assertNotIn(il2cpp_api.TREE, self.server.calls)

    def test_an_earlier_release_of_the_same_minor_with_the_same_functions(self):
        path, source = il2cpp_api.find_header(VERSION, set(API), self.server.fetch, log=lambda m: None,
                                              folder=self.folder)
        self.assertEqual(source, "6000.3.10f1")
        il2cpp_api.find_header(VERSION, set(API), self.server.fetch, log=lambda m: None, folder=self.folder)
        self.assertEqual(self.server.calls.count(il2cpp_api.RAW.format(version="6000.3.10f1")), 1)  # kept

    def test_without_the_list_of_versions_earlier_releases_are_tried_one_by_one(self):
        del self.server.files[il2cpp_api.TREE]  # e.g. api.github.com unreachable or rate-limited
        path, source = il2cpp_api.find_header(VERSION, set(API), self.server.fetch, log=lambda m: None,
                                              folder=self.folder)
        self.assertEqual(source, "6000.3.10f1")
        self.assertIn(il2cpp_api.RAW.format(version="6000.3.10f2"), self.server.calls)  # tried, not there
        self.assertEqual(il2cpp_api.guesses("6000.3.2f1"), ["6000.3.1f2", "6000.3.1f1", "6000.3.0f2", "6000.3.0f1"])

    def test_a_list_that_lacks_a_game_function_is_not_used(self):
        with self.assertRaisesRegex(il2cpp_api.ApiError, "lacks il2cpp_new_thing"):
            il2cpp_api.find_header(VERSION, set(API) | {"il2cpp_new_thing"}, self.server.fetch, log=lambda m: None,
                                   folder=self.folder)
        self.assertEqual([p.name for p in self.folder.iterdir() if p.name.endswith(".part")], [])

    def test_a_network_failure_is_not_a_missing_version(self):
        def down(url, dst):
            raise OSError("curl: (6) Could not resolve host: raw.githubusercontent.com")
        with self.assertRaisesRegex(il2cpp_api.ApiError, "internet connection"):
            il2cpp_api.find_header(VERSION, set(API), down, folder=self.folder)

    def test_the_chinese_edition_has_the_list_of_the_version_it_goes_back_to(self):
        path, source = il2cpp_api.find_header("6000.3.10f1c1", set(API), self.server.fetch, log=lambda m: None,
                                              folder=self.folder)
        self.assertEqual(source, "6000.3.10f1")
        self.assertNotIn(il2cpp_api.TREE, self.server.calls)

    def test_find_toolchain_uses_it_without_an_editor(self):
        with tempfile.TemporaryDirectory() as unity, \
                mock.patch.object(il2cpp, "find_build_tools", lambda lift_python=None: {"clang": "clang"}), \
                mock.patch.object(il2cpp, "pe_exports", lambda path: set(API) | {"UnityMain"}), \
                mock.patch.object(il2cpp_api, "data_path", lambda name, default: self.folder):
            found = il2cpp.find_toolchain(unity, VERSION, game_assembly="GameAssembly.dll", fetch=self.server.fetch,
                                          log=lambda m: None)
            self.assertEqual(found["api_source"], "Il2CppVersions, Unity 6000.3.10f1")
            with self.assertRaisesRegex(tools.ToolError, "missing a file"):
                il2cpp.find_toolchain(unity, VERSION)  # no download allowed


@unittest.skipUnless(os.environ.get("GAMEPORT_TEST_IL2CPP_HEADER"), "no real Il2CppVersions header here")
class RealHeader(unittest.TestCase):
    def test_declares_what_the_pehost_runtime_uses(self):
        text = Path(os.environ["GAMEPORT_TEST_IL2CPP_HEADER"]).read_text()
        names = il2cpp_api.declared(text)
        self.assertGreater(len(names), 200)
        for needed in ("il2cpp_init", "il2cpp_set_data_dir", "il2cpp_add_internal_call", "il2cpp_set_config"):
            self.assertIn(needed, names)


if __name__ == "__main__":
    unittest.main()
