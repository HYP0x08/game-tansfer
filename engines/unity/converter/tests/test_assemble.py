"""assemble(): the .app built from a Unity player template plus the Windows game data.

    python3 -m unittest tests.test_assemble

Uses a fake Unity install; /usr/bin/true stands in for the player executable, so codesign has a real binary.
"""
import plistlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from gameport.assemble import LAUNCHER_NAME, PLAYER_KEY, Template, app_identity, assemble, datapath_links

# 32 bytes of Finder info, as Finder writes for a file with a color tag
FINDER_INFO = "00000000000000000C00000000000000" "00000000000000000000000000000000"


def fake_unity(root):
    """The parts of a Unity install (6000.3 layout) that Template and assemble() read."""
    unity = root / "Unity.app/Contents"
    mss = unity / "PlaybackEngines/MacStandaloneSupport"
    player = mss / "Variations/macos_arm64_player_nondevelopment_mono/UnityPlayer.app/Contents"
    (player / "MacOS").mkdir(parents=True)
    shutil.copy("/usr/bin/true", player / "MacOS/UnityPlayer")
    (player / "Resources/Data/Resources").mkdir(parents=True)
    (player / "Resources/Data/Resources/unity default resources").write_bytes(b"mac copy")
    (mss / "Variations/mono/Managed").mkdir(parents=True)
    (mss / "MonoBleedingEdge/etc/mono").mkdir(parents=True)
    (mss / "MonoBleedingEdge/etc/mono/config").write_text("<configuration/>")
    (unity / "Resources/Scripting/MonoBleedingEdge/lib/mono/unityjit-macos").mkdir(parents=True)
    entry = mss / "Source/Player/MacPlayer/MacPlayerEntryPoint"
    (entry / "Resources/MainMenu.nib").mkdir(parents=True)
    (entry / "Resources/PlayerIcon.icns").write_bytes(b"icns")
    (entry / "Info.plist").write_bytes(plistlib.dumps({"CFBundlePackageType": "APPL"}))
    (unity / "Info.plist").write_bytes(plistlib.dumps({"CFBundleVersion": "6000.3.24f1",
                                                        "UnityBuildNumber": "4e7b9b5b6244"}))
    return unity


def downloaded_game(root, color_tag):
    """A Windows *_Data folder whose files came out of a browser download; color_tag: level0 has a Finder color tag."""
    data = root / "Game_Data"
    data.mkdir()
    (data / "app.info").write_text("Company\nGame")
    (data / "level0").write_bytes(b"scene")
    for f in (data / "app.info", data / "level0"):
        subprocess.run(["xattr", "-w", "com.apple.quarantine", "0081;00000000;Safari;", str(f)], check=True)
    if color_tag:
        subprocess.run(["xattr", "-wx", "com.apple.FinderInfo", FINDER_INFO, str(data / "level0")], check=True)
    return data


def xattrs(path):
    return set(subprocess.run(["xattr", str(path)], capture_output=True, text=True, check=True).stdout.split())


class AssembleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.template = Template(fake_unity(self.root))
        self.app = self.root / "out/Game.app"
        self.app.parent.mkdir()

    def test_a_game_file_with_finder_info_still_gets_signed(self):
        assemble(downloaded_game(self.root, color_tag=True), self.template, self.app)
        verify = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(self.app)],
                                capture_output=True, text=True)
        self.assertEqual(verify.returncode, 0, verify.stderr)

    def test_the_app_keeps_no_download_quarantine(self):
        assemble(downloaded_game(self.root, color_tag=False), self.template, self.app)
        flagged = [p for p in self.app.rglob("*") if "com.apple.quarantine" in xattrs(p)]
        self.assertEqual(flagged, [])


    def test_launcher_becomes_the_main_executable(self):
        launcher = self.root / "fake-launcher"
        shutil.copy("/usr/bin/true", launcher)
        manifest = assemble(downloaded_game(self.root, color_tag=False), self.template, self.app, launcher=launcher)
        info = plistlib.loads((self.app / "Contents/Info.plist").read_bytes())
        self.assertEqual((info["CFBundleExecutable"], info[PLAYER_KEY]), (LAUNCHER_NAME, "Game"))
        self.assertTrue((self.app / "Contents/MacOS" / LAUNCHER_NAME).is_file())
        self.assertTrue((self.app / "Contents/MacOS/Game").is_file())
        self.assertTrue(manifest["launcher"])
        verify = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(self.app)],
                                capture_output=True, text=True)
        self.assertEqual(verify.returncode, 0, verify.stderr)


class IdentityTests(unittest.TestCase):
    def test_bundle_identifiers_are_ascii(self):
        import re
        for company, product in [("Bielograf", "クロネのとなり"), ("Studio", "Ünïcødé Game"), ("株式会社", "Game 2")]:
            with self.subTest(product=product):
                ident = app_identity(company, product)[1]
                self.assertRegex(ident, r"^[A-Za-z0-9.-]+$")  # what Apple allows; Metal breaks otherwise
                self.assertEqual(ident, app_identity(company, product)[1])  # stable: saves stay where they are

    def test_ascii_names_keep_their_old_identifier(self):
        self.assertEqual(app_identity("Team Cherry", "Hollow Knight")[1], "local.gameporting.teamcherry.hollowknight")

    def test_different_non_ascii_names_stay_distinct(self):
        self.assertNotEqual(app_identity("A", "クロネのとなり")[1], app_identity("A", "シロネのとなり")[1])


class DataPathLinks(unittest.TestCase):
    """Application.dataPath is *_Data on Windows but Contents/ on the Mac: the game's own files get links there."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.data = self.root / "Game_Data"
        for d in ("EmmaCore", "StreamingAssets", "Managed", "Resources", "Plugins", "il2cpp_data", "UnitySubsystems",
                  "MacOS"):
            (self.data / d).mkdir(parents=True)
        for f in ("globalgamemanagers", "globalgamemanagers.assets", "globalgamemanagers.assets.resS", "level0",
                  "level12", "sharedassets3.assets", "sharedassets3.assets.resS", "resources.assets",
                  "resources.assets.resS", "boot.config", "app.info", "RuntimeInitializeOnLoads.json",
                  "ScriptingAssemblies.json", "data.unity3d", "settings.json", ".DS_Store"):
            (self.data / f).write_bytes(b"x")
        self.contents = self.root / "Game.app/Contents"
        (self.contents / "MacOS").mkdir(parents=True)

    def copied(self, names):
        """Put `names` of the game's data into the app's Resources/Data, as assemble copies them."""
        for name in names:
            src, dst = self.data / name, self.contents / "Resources/Data" / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, dst) if src.is_dir() else shutil.copy(src, dst)

    def test_only_the_games_own_entries_are_linked(self):
        self.copied(p.name for p in self.data.iterdir())
        self.assertEqual(datapath_links(self.data, self.contents), ["EmmaCore", "StreamingAssets", "settings.json"])

    def test_an_entry_the_app_does_not_have_gets_no_link(self):
        self.copied(["EmmaCore", "settings.json"])  # StreamingAssets is empty: assemble copies no folder for it
        self.assertEqual(datapath_links(self.data, self.contents), ["EmmaCore", "settings.json"])

    @unittest.skipUnless(shutil.which("codesign"), "needs macOS")
    def test_assembled_app_has_the_links_and_verifies(self):
        template = Template(fake_unity(self.root))
        app = self.root / "out/Game.app"
        app.parent.mkdir()
        (self.data / "EmmaCore/core.json").write_text("{}")
        # files assemble reads: the company and product, and the scripting assemblies it keeps
        (self.data / "app.info").write_text("Company\nGame")
        (self.data / "ScriptingAssemblies.json").write_text('{"names": [], "types": []}')
        manifest = assemble(self.data, template, app)
        # StreamingAssets is empty, so the app has none and it gets no link
        self.assertEqual(manifest["datapath_links"], ["EmmaCore", "settings.json"])
        self.assertEqual((app / "Contents/EmmaCore/core.json").read_text(), "{}")
        self.assertEqual(str((app / "Contents/EmmaCore").readlink()), "Resources/Data/EmmaCore")
        verify = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True, text=True)
        self.assertEqual(verify.returncode, 0, verify.stderr)


if __name__ == "__main__":
    unittest.main()
