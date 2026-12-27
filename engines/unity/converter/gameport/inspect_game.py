"""Inspect a Windows Unity game folder: where its data is, which Unity built it, Mono or IL2CPP (and then its
GameAssembly.dll), native plug-ins, which files hold shaders and videos. Reads only.

A "compressed" build packs globalgamemanagers, the levels, the .assets files and their .resS streams into one
UnityFS file, <Game>_Data/data.unity3d ("packed data"). Its serialized files count like loose ones: their shaders
are listed under "data.unity3d" in shader_files (per node in packed_shader_nodes) and their videos in video_clips.
Only their metadata is read.

A game whose files are incomplete or damaged (a download or an unpacking that stopped) is refused with an InputError
that names them. "Incomplete" is only said with proof: a file is missing that the game itself names, a file ends before
its own header or table says so, or nothing was written where its header or one of its objects belongs. Of any other
file that can't be read nobody knows whether it is damaged or encrypted."""
import collections
import os
import re
import struct
from pathlib import Path

from . import bundle, cinematics
from .assemble import app_info
from .typetree import FORMAT, SerializedFile, is_serialized_file, parse_header


# Libraries that change game code while it runs (usually for mods); older versions fail on Apple Silicon.
CODE_PATCHERS = {"0Harmony.dll", "MonoMod.RuntimeDetour.dll"}
# Folders beside the .exe: the programs that load mods (often a translation) into a game on Windows, with the folders
# that each of them makes; and what a build of Unity's or a shop has there. Any other is the game's own.
MOD_LOADERS = {"BepInEx": {"dotnet"}, "MelonLoader": {"Mods", "Plugins", "UserData", "UserLibs"}}
UNITYS_FOLDERS = re.compile(r"MonoBleedingEdge|Mono|D3D12|\..*|__MACOSX|_CommonRedist|"
                            r".*_(Data|DoNotShip|ButDontShipItWithYourGame)", re.I)
MAIN_FILE = "globalgamemanagers"  # loose, or in data.unity3d
BUILTIN_EXTRA = "Resources/unity_builtin_extra"
# The serialized files that Unity puts into a *_Data folder, by their paths there. No game runs with a damaged one.
UNITY_FILES = re.compile(r"globalgamemanagers(\.assets)?|level\d+|(sharedassets\d+|resources)\.assets|" + BUILTIN_EXTRA)
NOT_NEEDED = "Resources/unity default resources"  # the Mac player's own copy takes its place
# Classes whose objects never begin with 64 zeros: a GameObject has the number of its components there, Transform and
# RectTransform the object they belong to, Shader and ComputeShader a name, BuildSettings the scenes
NEVER_BLANK = {1, 4, 224, 48, 72, 141}
NAMES_SHOWN = 5


class InputError(Exception):
    """The folder is not a complete Windows Unity game (message is meant for the user)."""


def names_shown(names):
    """The file names of these paths for a sentence: the first few, and how many more there are."""
    names = [os.path.basename(n) for n in names]
    more = len(names) - NAMES_SHOWN
    return ", ".join(names[:NAMES_SHOWN]) + (f" and {more} more" if more > 0 else "")


def incomplete(names):
    return InputError(f"The game's files are incomplete or damaged: {names_shown(names)}. Unpack or download the game "
                      "again.")


def unreadable(name, exc):
    """For a file that raised `exc` as it was read."""
    name = os.path.basename(name)
    if isinstance(exc, OSError):
        return InputError(f"The game's file {name} can't be opened: {exc.strerror or exc}.")
    error = InputError(f"The game's file {name} can't be read. If it is damaged, unpack or download the game again. "
                       "If it is encrypted, the game can't be converted.")
    error.detail = f"{type(exc).__name__}: {exc}"  # for the technical report
    return error


def is_cut_off(path, exc):
    """Is it certain that this file of Unity's, which raised `exc` as it was read, isn't all there? It ends before its
    own header says so, or nothing was written where the header belongs (its space was only reserved)."""
    if isinstance(exc, (OSError, bundle.CutOffError)):
        return isinstance(exc, bundle.CutOffError)
    with open(path, "rb") as f:
        head, length = f.read(64), f.seek(0, 2)
    if length < 20 or not any(head):
        return True
    if path.name == bundle.PACKED_DATA:
        return length < 64
    file_format, = struct.unpack_from(">I", head, 8)
    if head[16] > 1 or not 9 <= file_format <= 30:
        return False  # no header of a serialized file (typetree.py): of another kind, or encrypted
    if file_format < 22:
        return struct.unpack_from(">I", head, 4)[0] > length
    return length < 48 or struct.unpack_from(">Q", head, 24)[0] > length


def has_game_data(folder):
    """A *_Data folder with globalgamemanagers, loose or packed in data.unity3d."""
    return (folder / MAIN_FILE).is_file() or bundle.has_node(folder / bundle.PACKED_DATA, MAIN_FILE)


def read_main_data(folder):
    """(file format, Unity version, whether it is in data.unity3d) of the game in a *_Data folder, from its
    globalgamemanagers; None when it has none. InputError when the file is there, but can't be read. Unity looks into
    data.unity3d first, for each of its files: loose ones beside it are from an earlier version of the game."""
    for path in (folder / bundle.PACKED_DATA, folder / MAIN_FILE):
        packed = path.name == bundle.PACKED_DATA
        if not path.is_file() or packed and not bundle.is_unityfs(path) and (folder / MAIN_FILE).is_file():
            continue  # something else of that name can't be opened by Unity either, which takes the loose files then
        try:
            if packed:
                with bundle.Bundle(path) as b:
                    node = next((n for n in b.nodes if n["path"] == MAIN_FILE), None)
                    if node is None:
                        continue
                    head = b.read(node["offset"], min(4096, node["size"]))
            else:
                with open(path, "rb") as f:
                    head = f.read(4096)
            file_format, unity = parse_header(head)
            if not re.fullmatch(r"\d+\.\d+[\w.+-]*", unity):  # it becomes a part of addresses and of folders' names
                raise ValueError(f"{unity[:40]!r} isn't a Unity version")
        except bundle.READ_ERRORS as exc:
            raise (incomplete([path.name]) if is_cut_off(path, exc) else unreadable(path.name, exc)) from None
        return file_format, unity, packed
    return None


def _is_data_dir_name(p):
    return p.name.lower().endswith("_data")


def find_data_dir(path):
    path = Path(path)
    chosen = [path] if _is_data_dir_name(path) and path.is_dir() else []
    if chosen and has_game_data(path):
        return path
    folders = sorted(p for p in path.iterdir() if _is_data_dir_name(p) and p.is_dir()) if path.is_dir() else []
    candidates = [p for p in folders if has_game_data(p)]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        for folder in chosen + folders:
            read_main_data(folder)  # says what is wrong with a data.unity3d that is there
        raise InputError("No Unity game data found. Choose the folder that contains the game's .exe and its "
                         "'<name>_Data' folder (an .exe alone is not enough).")
    raise InputError("This folder contains more than one Unity game: " + ", ".join(p.name for p in candidates))


def unity_changeset(player, version):
    """The build of Unity that the game's player came from ("e35f0c77bd8e"), or None. It has "<version> (<build>)"."""
    try:
        found = re.search(re.escape(version.encode()) + rb"[ _]\(?([0-9a-f]{12})\b", Path(player).read_bytes())
    except OSError:
        return None
    return found.group(1).decode() if found else None


def pe_machine(path):
    """'x64', 'x86', 'arm64' or None for a Windows PE file."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
        off = struct.unpack_from("<I", head, 0x3C)[0]
        if head[off:off + 4] != b"PE\0\0":
            return None
        machine = struct.unpack_from("<H", head, off + 4)[0]
        return {0x8664: "x64", 0x14C: "x86", 0xAA64: "arm64"}.get(machine, hex(machine))
    except (OSError, struct.error):
        return None


def pe_is_cut_off(path):
    """True when a Windows PE file ends before the contents of one of its sections do, or there is nothing where its
    header belongs."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
            length = f.seek(0, 2)
        if not any(head[:64]):
            return True
        off = struct.unpack_from("<I", head, 0x3C)[0]
        count, = struct.unpack_from("<H", head, off + 6)
        table = off + 24 + struct.unpack_from("<H", head, off + 20)[0]
        sections = [struct.unpack_from("<IIII", head, table + 40 * i + 8) for i in range(count)]
    except (OSError, struct.error):
        return False
    # a section is filled up with zeros in the file: `used` bytes of its `size` count
    return any(size and place and place + min(used or size, size) > length for used, _address, size, place in sections)


def inspect(path):
    data = find_data_dir(path)
    root = data.parent
    exe = root / (data.name[:-len("_Data")] + ".exe")
    profile = {"input": str(Path(path).resolve()), "data_dir": str(data), "exe": str(exe) if exe.is_file() else None}
    try:
        company, product = app_info(data)
    except (OSError, ValueError):
        raise InputError("The game data has no readable app.info (company and product name).")
    profile.update(company=company, product=product)
    packed = data / bundle.PACKED_DATA
    profile["file_format"], profile["unity"], profile["packed_data"] = read_main_data(data)
    if (root / "GameAssembly.dll").is_file() or (data / "il2cpp_data").is_dir():
        profile["backend"] = "il2cpp"
    elif (data / "Managed" / "Assembly-CSharp.dll").is_file() or (data / "Managed").is_dir():
        profile["backend"] = "mono"
    else:
        profile["backend"] = "unknown"
    profile["architecture"] = pe_machine(root / "UnityPlayer.dll")
    profile["unity_changeset"] = unity_changeset(root / "UnityPlayer.dll", profile["unity"])
    game_assembly = root / "GameAssembly.dll"  # an IL2CPP game's code, compiled to Windows machine code
    profile["game_assembly"] = str(game_assembly) if game_assembly.is_file() else None
    profile["game_assembly_architecture"] = pe_machine(game_assembly) if game_assembly.is_file() else None
    profile["native_plugins"] = sorted(p.relative_to(data).as_posix() for p in (data / "Plugins").rglob("*.dll")) \
        if (data / "Plugins").is_dir() else []
    profile["code_patchers"] = sorted(p.relative_to(data).as_posix() for p in (data / "Managed").rglob("*.dll")
                                      if p.name in CODE_PATCHERS)
    try:
        beside = sorted(p.name for p in root.iterdir() if p.is_dir() and not UNITYS_FOLDERS.fullmatch(p.name))
    except OSError:  # the *_Data folder was chosen, and the one around it can't be listed
        beside = []
    profile["mod_loaders"] = [name for name in beside if name in MOD_LOADERS]
    loaders = {name for loader in profile["mod_loaders"] for name in (loader, *MOD_LOADERS[loader])}
    own = [name for name in beside if name not in loaders]
    profile["folders_beside"] = own if len(own) <= NAMES_SHOWN else []  # with more, the folder isn't the game's alone
    # serialized files, and AssetBundles (e.g. Addressables' StreamingAssets/aa/<platform>/*.bundle) holding them
    shader_files, videos, bundle_videos, unread, packed_shaders = {}, {}, 0, [], {}
    refers_to, damaged = {}, {}  # Unity's loose files: the ones each of them needs, or what reading it raised
    packed_nodes = {}  # the serialized files in data.unity3d: the classes of their objects, counted
    if profile["packed_data"] and profile["file_format"] == FORMAT:
        try:
            packed_nodes = bundle.node_class_counts(packed)
        except bundle.READ_ERRORS as exc:
            damaged[bundle.PACKED_DATA] = exc
        packed_shaders = {node: c[bundle.SHADER] + c[bundle.COMPUTE_SHADER] for node, c in packed_nodes.items()
                          if c[bundle.SHADER] or c[bundle.COMPUTE_SHADER]}
        videos[bundle.PACKED_DATA] = sum(c[bundle.VIDEO_CLIP] for c in packed_nodes.values())
        if packed_shaders:
            shader_files[bundle.PACKED_DATA] = sum(packed_shaders.values())
    for f in sorted(data.rglob("*")) if profile["file_format"] == FORMAT else []:  # other formats: blockers() says why
        if not f.is_file() or f.suffix in (".resS", ".resource", ".dll", ".json") or \
                profile["packed_data"] and f == packed:  # counted above, node by node
            continue
        name = f.relative_to(data).as_posix()
        unitys = UNITY_FILES.fullmatch(name)
        try:
            if is_serialized_file(f):
                file = SerializedFile(f)
                classes = loose_class_counts(file)
                videos[name] = classes[329]
                if unitys:
                    refers_to[name] = needed_files(file, name)
            elif bundle.is_unityfs(f):
                classes = bundle.class_counts(f)
                bundle_videos += classes[329]
            elif unitys:
                with open(f, "rb"):  # or it may not even be opened
                    raise ValueError("not a serialized file")
            else:
                continue
        except bundle.READ_ERRORS as exc:
            if unitys:
                damaged[name] = exc
            elif name != NOT_NEEDED:
                unread.append(name)  # the game may do without it: the report names it
            continue
        if classes[48] or classes[72]:  # graphics shaders and compute shaders
            shader_files[name] = classes[48] + classes[72]
    if profile["packed_data"]:  # of the loose files only the built-in shaders can belong to it
        in_use = [bundle.PACKED_DATA] + [BUILTIN_EXTRA] * (BUILTIN_EXTRA not in packed_nodes)
    else:
        in_use = files_in_use(refers_to, damaged)
    # Those of an earlier version may even come from another Unity, whose shaders have another layout. None is left out
    # when one in use wasn't looked at ("Level1" on a Mac's disk): what that one needs isn't known.
    if profile["packed_data"] or {*in_use} <= {*refers_to, *damaged}:
        shader_files, videos = ({n: k for n, k in found.items() if n in in_use or not UNITY_FILES.fullmatch(n)}
                                for found in (shader_files, videos))
    counted = profile["file_format"] == FORMAT  # None: not counted, the format can't be read (blockers() says so)
    profile["shader_files"] = shader_files if counted else None
    profile["video_clips"] = sum(videos.values()) if counted else None
    profile["bundle_video_clips"] = bundle_videos if counted else None  # informational: not used for the video shader
    profile["packed_shader_nodes"] = packed_shaders if counted else None  # data.unity3d node -> shaders
    profile["unreadable_bundles"] = unread
    profile["adapters"] = ["teamcherry-cinematics"] if cinematics.applies(str(data)) else []
    if not blockers(profile):  # a whole copy of a game that can't be converted doesn't help
        check_files(data, in_use, damaged, missing_too=not profile["packed_data"])
        check_code(data, profile["game_assembly"])
    return profile


def loose_class_counts(file):
    """Counter of the class ids of a serialized file's objects. CutOffError when the file ends before they do, or when
    nothing was written where one of them belongs."""
    objects = [o for o in file.objects.values() if o["size"]]  # some managers have no contents; one may be the last
    if max((o["start"] + o["size"] for o in objects), default=0) > len(file.data):
        raise bundle.CutOffError(f"{file.path}: its objects go on past its end")
    for o in objects:
        if o["class_id"] in NEVER_BLANK and not any(file.data[o["start"]:o["start"] + 64]):
            if o["class_id"] != 48 or o["size"] > 128:  # a smaller shader has no name, no pass, nothing
                raise bundle.CutOffError(f"{file.path}: one of its objects was never written")
    return collections.Counter(o["class_id"] for o in file.objects.values())


def scene_files(file):
    """The files of a game's scenes, from its globalgamemanagers: level0, level1, ... BuildSettings (class 141) begins
    with the list of the scenes' paths in the Unity project. None when there is no such list."""
    try:
        for o in file.objects.values():
            if o["class_id"] == 141:
                p = o["start"] + 4
                (count,) = struct.unpack_from(file.e + "i", file.data, p - 4)
                for _ in range(count):
                    (size,) = struct.unpack_from(file.e + "i", file.data, p)
                    p += 4 + size
                    if not file.data[p - size:p].endswith(b".unity"):
                        return None
                    p += -size % 4
                return [f"level{i}" for i in range(count)] or None
    except struct.error:
        pass
    return None


def needed_files(file, name):
    """The paths of Unity's files that a loose serialized file refers to; for globalgamemanagers also its scenes. None:
    it can't be told."""
    try:
        others = [BUILTIN_EXTRA if n.lower() == "unity_builtin_extra" else n for n in cinematics.externals(file)]
    except bundle.READ_ERRORS:
        others = []
    others = [n for n in others if UNITY_FILES.fullmatch(n)]
    if name != MAIN_FILE:
        return others
    scenes = scene_files(file)
    return scenes and scenes + others


def files_in_use(refers_to, damaged):
    """The paths of Unity's loose files that belong to this build of a game: its scenes, and what they need in turn.
    Files with other numbers were left behind by an earlier version of the game in the same folder; nothing opens
    them."""
    there = {*refers_to, *damaged}
    if not refers_to.get(MAIN_FILE):
        return sorted(there)
    found, todo = set(), [MAIN_FILE]
    while todo:
        name = todo.pop()
        if name not in found:
            found.add(name)
            todo += refers_to.get(name) or ()
            todo += {name.replace("level", "sharedassets") + ".assets"} & there  # Unity opens it with its scene
    return sorted(found)


def check_files(data, names, damaged, missing_too):
    """InputError when one of these files isn't all there or can't be read."""
    cut_off = [n for n in names if n in damaged and is_cut_off(data / n, damaged[n])
               or missing_too and not (data / n).is_file()]
    if cut_off:
        raise incomplete(cut_off)
    for name in names:
        if name in damaged:
            raise unreadable(name, damaged[name])


def check_code(data, game_assembly):
    """InputError when a file with the game's own code isn't all there or can't be read."""
    files = [Path(game_assembly)] if game_assembly else sorted((data / "Managed").glob("Assembly-CSharp*.dll"))
    cut_off = [f.name for f in files if pe_is_cut_off(f)]
    if cut_off:
        raise incomplete(cut_off)
    if game_assembly and not pe_machine(game_assembly):
        try:
            with open(game_assembly, "rb"):  # or it may not even be opened
                raise ValueError("not a Windows DLL")
        except (OSError, ValueError) as exc:
            raise unreadable(game_assembly, exc) from None


def blockers(profile):
    """Plain-language reasons this game cannot take the runtime-swap route (empty list = OK)."""
    out = []
    if profile["backend"] == "il2cpp":  # its code is translated (il2cpp.py): it must be there, as x64
        if not profile.get("game_assembly"):
            out.append("This game was built with IL2CPP, and its code file (GameAssembly.dll, next to the .exe) is "
                       "missing.")
        elif profile.get("game_assembly_architecture") not in ("x64", None):  # None: check_code() says why
            out.append(f"This game's code (GameAssembly.dll) is {profile.get('game_assembly_architecture')}; only "
                       "64-bit (x64) code can be translated for Apple Silicon.")
    elif profile["backend"] != "mono":
        out.append("The game's code folder (Managed) is missing, so the scripting backend is unknown.")
    major = profile["unity"].split(".")[0]
    if major.isdigit() and int(major) < 2020 or profile["unity"].startswith("2020.1"):
        out.append(f"This game uses Unity {profile['unity']}. Native Apple Silicon players exist only from "
                   "Unity 2020.2 on, so it needs an engine upgrade (not automated yet).")
    elif profile["file_format"] != FORMAT:
        age = "a newer" if profile["file_format"] > FORMAT else "an older"
        out.append(f"This game uses Unity {profile['unity']}, which stores its files in {age} format that the "
                   "converter can't read yet.")
    if profile["architecture"] not in ("x64", None):
        out.append(f"The Windows player is {profile['architecture']}; only 64-bit (x64) builds are supported.")
    return out
