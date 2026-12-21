"""Map analysis on small made-up maps. Run: python -m unittest discover -s tests   (needs Pillow)"""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "map-analysis"))
import map_report  # noqa: E402
import rttr_map  # noqa: E402

MEADOW, WATER, MOUNTAIN = 8, 5, 1


def swd(W=24, H=20, hqs=((5, 6), (18, 14)), name=b"Testinsel", terrain=None, res=None, animals=None, size=None):
    """A Settlers 2 map file as RTTR reads it."""
    terrain = terrain or {}
    head = b"WORLD_V1.0" + name.ljust(20, b"\0") + struct.pack("<HH", W, H) + bytes([0, len(hqs)])
    head += b"Tester".ljust(20, b"\0") + bytes(14 + 14 + 1 + 7 + 250 * 9) + struct.pack("<H", 0x2711) + bytes(4)
    head += struct.pack("<HH", *(size or (W, H)))
    n = W * H
    t = bytearray(terrain.get(i, MEADOW) for i in range(n))
    obj_idx, obj_type = bytearray(n), bytearray(n)
    for k, (x, y) in enumerate(hqs):
        obj_idx[y * W + x], obj_type[y * W + x] = k, 0x80
    layers = [bytes([10]) * n, bytes(t), bytes(t), bytes(n), bytes(obj_idx), bytes(obj_type),
              bytes(animals or bytes(n)), bytes(n), bytes(n), bytes(n), bytes(n), bytes(res or bytes(n)), bytes(n), bytes(n)]
    body = b"".join(struct.pack("<HIHHHI", 0x2710, 0, W, H, 1, n) + layer for layer in layers)
    return head + body


class MapTest(unittest.TestCase):
    def test_analysis(self):
        W, H = 24, 20
        res = bytearray(W * H)
        res[2 * W + 5] = 0x48 + 7   # iron 7
        res[3 * W + 5] = 0x40 + 3   # coal 3
        animals = bytearray(W * H)
        animals[10 * W + 10] = 3    # deer
        # two rivers split the land (the map wraps around at its edges)
        terrain = {y * W + x: WATER for y in range(H) for x in (0, 1, 2, 11, 12, 13)}
        m = rttr_map.Map(swd(res=res, animals=animals, terrain=terrain))
        self.assertEqual((m.name, m.author, m.W, m.H, m.landscape, sorted(m.hqs)), ("Testinsel", "Tester", W, H, "greenland", [0, 1]))
        self.assertEqual(m.ore(), {(5, 2): ("Eisen", 7), (5, 3): ("Kohle", 3)})
        self.assertEqual(m.bq(m.hqs[0]), "N")  # the HQ itself
        r = rttr_map.compare_starts(m)
        self.assertEqual((r["ore"]["Eisen"], r["ore"]["Kohle"], r["animals"]), (7, 3, {"Hirsch": 1}))
        self.assertEqual([x["players"] for x in r["lands"]], [[2], [1]])
        p1, p2 = r["starts"]
        self.assertEqual(p1["enemies"], [])  # cannot walk over the river
        self.assertIsNotNone(p1["nearest_ore"]["Eisen"])
        self.assertIsNone(p2["nearest_ore"]["Eisen"])
        self.assertGreater(p1["start_sites_flat"], 0)  # all flat
        img = rttr_map.render_resources(m, labels={0: "Anna"})
        self.assertGreaterEqual(img.size[0], 1320)
        self.assertEqual(img.getpixel((5, 5)), (20, 20, 24))

    def test_report(self):
        page, info = map_report.build(swd(name=b"<b>T\x81r"), "a<b>.swd")
        self.assertEqual(info, {"map": "<b>Tür", "size": "24 x 20", "players": ["Spieler 1", "Spieler 2"]})
        self.assertIn("&lt;b&gt;Tür", page)
        self.assertNotIn("<b>", page)
        self.assertIn("data:image/png;base64,", page)

    def test_broken_files(self):
        good = swd()
        for data in (b"", b"RTTRRP2", good[:-10], good[:200], swd(size=(4, 4)), swd(size=(600, 600)),
                     good.replace(b"\x11\x27", b"\x12\x27", 1)):
            with self.assertRaises(rttr_map.MapError, msg=data[:40]):
                rttr_map.Map(data)
        with self.assertRaises(rttr_map.MapError):
            map_report.build(b"RTTRRP2\x08\x04ef9709b6" + bytes(100), "x.rpl")


if __name__ == "__main__":
    unittest.main()
