"""Tests for large shader blobs split into segments (Unity 6000.x), read by shader_model.Shader and written by
shaders.pack_segments.

    cd converter && python3 -m unittest tests.test_blob_segments
Unity 6000.x keeps a blob of up to 8 MiB in one segment (entry table, then entries). A larger one has the table alone
in segment 0 and the entries in segments 1.. of up to 8 MiB, each table entry naming its segment; e.g. HypnoWorker's
Universal Render Pipeline/Lit has 33 segments, VolumetricLights/VolumetricLightURP 3. Reading every entry from segment
0 lost all their programs ("no-dxbc"), so their passes were emptied and drawn with Unity's error shader.
"""
import struct
import unittest

from gameport.lz4 import lz4_literals
from gameport.shader_model import Shader
from gameport.shaders import pack_entries, pack_segments


def shader_obj(segments, platform=4):
    blob, offsets, clens, dlens = bytearray(), [], [], []
    for raw in segments:
        packed = lz4_literals(raw)
        offsets.append(len(blob))
        clens.append(len(packed))
        dlens.append(len(raw))
        blob += packed
    return {"m_ParsedForm": {"m_Name": "Test", "m_SubShaders": []}, "platforms": [platform],
            "offsets": [offsets], "compressedLengths": [clens], "decompressedLengths": [dlens],
            "compressedBlob": bytes(blob)}


def table(entries):
    """(offset, length, segment) records as Unity writes them, for entries given as (segment, bytes)."""
    pos, out = {}, bytearray(struct.pack("<I", len(entries)))
    for seg, data in entries:
        out += struct.pack("<III", pos.get(seg, 0), len(data), seg)
        pos[seg] = pos.get(seg, 0) + len(data)
    return bytes(out)


class Reading(unittest.TestCase):
    def test_one_segment(self):
        entries = [b"DXBC" + b"a" * 20, b"params", b""]
        self.assertEqual(Shader(shader_obj([pack_entries(entries)])).entries[4], entries)

    def test_entries_come_from_the_segment_the_table_names(self):
        entries = [(1, b"first program"), (1, b"its parameters"), (2, b"second program"), (2, b"more")]
        seg1 = b"".join(d for s, d in entries if s == 1)
        seg2 = b"".join(d for s, d in entries if s == 2)
        sh = Shader(shader_obj([table(entries), seg1, seg2]))
        self.assertEqual(sh.entries[4], [d for _, d in entries])


class Writing(unittest.TestCase):
    def test_small_blob_stays_in_one_segment(self):
        entries = [b"x" * 100, b"y" * 50]
        self.assertEqual(pack_segments(entries, limit=1000), [pack_entries(entries)])

    def test_large_blob_has_the_table_alone_then_segments_up_to_the_limit(self):
        entries = [bytes([65 + i]) * n for i, n in enumerate((300, 300, 300, 900, 50))]
        segs = pack_segments(entries, limit=700)
        self.assertEqual(len(segs[0]), 4 + 12 * len(entries))  # the table alone
        self.assertEqual([len(s) for s in segs[1:]], [600, 300, 900, 50])  # an entry is never split
        self.assertTrue(all(len(s) <= 700 for s in segs[1:3]))
        self.assertEqual(Shader(shader_obj(segs)).entries[4], entries)

    def test_entry_larger_than_the_limit_gets_a_segment_of_its_own(self):
        entries = [b"a" * 10, b"b" * 5000, b"c" * 10]
        segs = pack_segments(entries, limit=100)
        self.assertEqual([len(s) for s in segs[1:]], [10, 5000, 10])
        self.assertEqual(Shader(shader_obj(segs)).entries[4], entries)


if __name__ == "__main__":
    unittest.main()
