"""Loop points for the looping sounds that drop out at every repeat.

Sounds made from MP3 files start with about 50 ms of silence, which MP3 needs for itself, and end with up to 30 ms
more. A game that loops one is silent for that long at each repeat, on Windows as on the Mac. NatsunoAto's fan did it
every 5.5 seconds, its washing machine every 20, and so did nearly all the other ambience: the user heard sound that
breaks up as soon as the game proper began.

Unity keeps its sounds as FSB5 files, one after the other in .resource files. FMOD, the sound engine in Unity's player,
loops between two samples when the sound's header names them (the loop points of a WAV file end up there too).
helpers/soundloops.c finds the sounds with such a gap and the two samples; here they are written into the header, in
its padding or in place of the end of its seek table. Nothing moves and nothing is encoded again: the file keeps its
size, and a sound played once still plays whole. Then the sound is played by the same FMOD over the end of its loop, in
each of the three ways the player may load it, and one that doesn't come out sample by sample gets its own header back.
"""
import json
import os
import struct
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import bundle
from .assemble import clone_copy
from .paths import tool_path

SUFFIX = ".resource"
HEADER = 60  # of an FSB5 file, version 1; the sound's own follows: 8 bytes, and chunks when their lowest bit is set
LOOP, VORBIS = 3, 11  # kinds of chunks
PROCESSES = 4  # one after the other, NatsunoAto's 1,831 sounds take 11 seconds
TIMEOUT = 600


class SoundLoopError(Exception):
    pass


def find_tool():
    """The loop finder: $GAMEPORT_SOUNDLOOPS, else the standalone app's bin/, else tools/soundloops/. None when it isn't
    built (helpers/build_soundloops.sh)."""
    path = tool_path("GAMEPORT_SOUNDLOOPS", "soundloops", "soundloops/soundloops")
    return path if os.path.isfile(path) and os.access(path, os.X_OK) else None


def player_library(template):
    """The Mac player's own FMOD: UnityPlayer.dylib of the template."""
    return Path(template.player) / "Contents/Frameworks/UnityPlayer.dylib"


def with_loop(head, start, end):
    """An FSB5 file's header (`head`, up to its sound data) with a loop from sample `start` to `end`, in as many bytes
    as before. None when there is one already or no room for it."""
    size, names = struct.unpack_from("<2I", head, 12)
    first, = struct.unpack_from("<Q", head, HEADER)
    chunks, at, more = [], HEADER + 8, first & 1
    while more:
        info, = struct.unpack_from("<I", head, at)
        length = info >> 1 & 0xFFFFFF
        if at + 4 + length > HEADER + size:
            return None
        chunks.append((info >> 25, bytes(head[at + 4:at + 4 + length])))
        at, more = at + 4 + length, info & 1
    if names or any(kind == LOOP for kind, _ in chunks):
        return None
    chunks.insert(0, (LOOP, struct.pack("<2I", start, end)))
    over = 8 + sum(4 + len(data) for _, data in chunks) - size
    for i, (kind, data) in enumerate(chunks):
        if over > 0 and kind == VORBIS and len(data) >= 8:  # the setup's checksum, the table's size, the table
            table, = struct.unpack_from("<I", data, 4)
            drop = (over + 7) // 8 * 8
            # It has the place of one sample a second, and nothing for a sound shorter than that: the last ones can go.
            if table % 8 == 0 and len(data) == 8 + table and drop <= table:
                chunks[i] = kind, data[:4] + struct.pack("<I", table - drop) + data[8:8 + table - drop]
                over -= drop
    if over > 0:
        return None
    out = struct.pack("<Q", first | 1)
    for i, (kind, data) in enumerate(chunks):
        out += struct.pack("<I", kind << 25 | len(data) << 1 | (i + 1 < len(chunks))) + data
    return bytes(head[:HEADER]) + out.ljust(size, b"\0")


def _run(tool, *arguments):
    try:
        run = subprocess.run([str(tool), *map(str, arguments)], capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SoundLoopError(f"The loop finder did not run: {exc}")
    if run.returncode:
        raise SoundLoopError(f"The loop finder failed (exit {run.returncode}): {run.stderr.strip()[:300]}")
    return [json.loads(line) for line in run.stdout.splitlines()]


def find(tool, player, files):
    """(sounds that drop out, how many were looked at) in these files: helpers/soundloops.c's records."""
    parts = [("--part", f"{i}/{PROCESSES}", player, *files) for i in range(PROCESSES)]
    with ThreadPoolExecutor(PROCESSES) as pool:
        rows = [row for part in pool.map(lambda arguments: _run(tool, *arguments), parts) for row in part]
    return (sorted((r for r in rows if "offset" in r), key=lambda r: (r["file"], r["offset"])),
            sum(r["sounds"] for r in rows if "sounds" in r))


def repair(files, player, out, tool):
    """Give the sounds that drop out loop points. files: {name: .resource file}; a file with such sounds is copied to
    `out`/<name> and changed there. Returns ({name: changed file}, {"looked_at", "repaired", "left"}): the repaired
    sounds' records, and those that had no room or didn't play as they should."""
    names = {str(path): name for name, path in files.items()}
    found, looked_at = find(tool, player, list(names)) if names else ([], 0)
    changed, repaired, left = {}, [], []
    for path, name in names.items():
        own = {}  # offset: (the record, the header as it was)
        copy = Path(out) / name
        for sound in (s for s in found if s["file"] == path):
            if not own:
                copy.parent.mkdir(parents=True, exist_ok=True)
                clone_copy(path, copy)
                copy.chmod(0o644)
            record = dict(sound, file=name)
            with open(copy, "r+b") as f:
                f.seek(sound["offset"])
                head = f.read(HEADER)
                head += f.read(struct.unpack_from("<I", head, 12)[0])
                looped = with_loop(head, sound["start"], sound["end"])
                if looped is None:
                    left.append(record)
                    continue
                own[sound["offset"]] = record, head
                f.seek(sound["offset"])
                f.write(looped)
        if not own:
            continue
        played = {r["offset"]: (r["start"], r["end"]) for r in _run(tool, "--check", player, copy, *own) if r["ok"]}
        with open(copy, "r+b") as f:
            for offset, (record, head) in own.items():
                if played.get(offset) == (record["start"], record["end"]):
                    repaired.append(record)
                else:
                    f.seek(offset)
                    f.write(head)
                    left.append(record)
        if any(r["file"] == name for r in repaired):
            changed[name] = copy
    return changed, {"looked_at": looked_at, "repaired": repaired, "left": left}


def repair_game(data, packed, template, work, config=None):
    """The converter's step: ({name: changed file} in the data folder, {node: changed file} of data.unity3d (`packed`,
    or None), the step's record). It never stops a conversion: when the tool is missing or fails, the sounds stay as
    they are and the record says why ("skipped")."""
    if (config or {}).get("sound_loops", True) is False:
        return {}, {}, {"skipped": 'Turned off ("sound_loops": false in local.json).'}
    work = Path(work)
    try:
        files = {p.name: p for p in sorted(Path(data).glob("*" + SUFFIX)) if p.is_file()}
        nodes = {}
        if packed:
            with bundle.Bundle(packed) as b:
                nodes = {n["path"]: work / "packed" / n["path"] for n in b.nodes if n["path"].endswith(SUFFIX)}
        if not files and not nodes:
            return {}, {}, {"skipped": "The game has no sound files."}
        tool = find_tool()
        if not tool:
            return {}, {}, {"skipped": "The loop finder isn't built (run converter/helpers/build_soundloops.sh once)."}
        for node, path in nodes.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            bundle.extract_node(packed, node, path)
        player = player_library(template)
        loose, record = repair(files, player, work / "sounds", tool)
        inside, more = repair(nodes, player, work / "packed-sounds", tool)
        for path in nodes.values():
            path.unlink()
        return loose, inside, {key: value + more[key] for key, value in record.items()}
    except (SoundLoopError, OSError, ValueError, KeyError, struct.error) as exc:
        return {}, {}, {"skipped": f"The sounds were left as they are: {exc}"}
