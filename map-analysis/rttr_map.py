"""Reads Settlers 2 / RTTR maps (.swd, .wld, or the map inside a replay) and analyses them: resources, start
positions, building sites, landmasses, harbours. Draws the resource overview.

Used by render_resources.py and compare_starts.py (command line) and by the web service (map_report.py).
Terrain properties come from terrains.json, made from the world/*.lua files of RTTR (see terrains_from_lua).
"""
from __future__ import annotations

import json
import os
import re
import struct
from collections import Counter, deque

HERE = os.path.dirname(os.path.abspath(__file__))
LANDSCAPES = ("greenland", "wasteland", "winterworld")
SIGNATURE = b"WORLD_V1.0"
MAX_SIZE = 512  # points per side; Settlers 2 maps have at most 256
WEST, NW, NE, EAST, SE, SW = range(6)
START_RADIUS = 9  # territory of a HQ at the start

ORE = {0x40: "Kohle", 0x48: "Eisen", 0x50: "Gold", 0x58: "Granit"}
ANIMALS = {1: "Hase", 2: "Fuchs", 3: "Hirsch", 4: "Reh", 5: "Ente", 6: "Schaf"}
HUNTABLE = {1, 2, 3, 4, 6}


# ---------------------------------------------------------------- terrain properties

def terrains_from_lua(luadir):
    """{landscape: {s2Id: {"name", "color": [r, g, b], "kind", "bq"}}} from RTTR's gamedata/world/*.lua"""
    out = {}
    for land in LANDSCAPES:
        with open(os.path.join(luadir, land + ".lua"), encoding="utf8") as f:
            txt = f.read()
        table = {}
        for blk in re.findall(r"rttr:AddTerrain\{(.*?)\n\}", txt, re.S):
            m = re.search(r"s2Id\s*=\s*(0[xX][0-9a-fA-F]+|\d+)", blk)
            if not m:
                continue
            kind = (re.search(r'kind\s*=\s*"(\w+)"', blk) or [None, "land"])[1]
            prop = (re.search(r'property\s*=\s*"(\w+)"', blk) or [None, ""])[1] or \
                {"land": "buildable", "water": "shippable", "lava": "unreachable", "snow": "unreachable",
                 "mountain": "mineable"}[kind]
            c = int(re.search(r"color\s*=\s*(0[xX][0-9a-fA-F]+)", blk).group(1), 16)
            table.setdefault(int(m.group(1), 0), {
                "name": re.search(r'name\s*=\s*"(\w+)"', blk).group(1), "color": [(c >> 16) & 255, (c >> 8) & 255, c & 255],
                "kind": kind, "bq": {"buildable": "C", "mineable": "M", "walkable": "F", "shippable": "N",
                                     "unwalkable": "N", "unreachable": "D"}[prop]})
        if not table:
            raise ValueError(f"no terrains in {land}.lua")
        out[land] = table
    return out


def load_terrains(luadir=None):
    if luadir:
        return terrains_from_lua(luadir)
    with open(os.path.join(HERE, "terrains.json"), encoding="utf-8") as f:
        return {land: {int(k): v for k, v in t.items()} for land, t in json.load(f).items() if land in LANDSCAPES}


# ---------------------------------------------------------------- map

class MapError(ValueError):
    """The file is not a map this module can read. The message can be shown to users."""


class Map:
    def __init__(self, data: bytes, terrains=None, luadir=None):
        try:
            self._parse(data)
        except (struct.error, IndexError) as e:
            raise MapError("Die Kartendatei ist unvollständig oder beschädigt.") from e
        self.terr = (terrains or load_terrains(luadir))[self.landscape]
        self._objects()
        self._territory()

    # -- reading
    def _parse(self, d):
        if not d.startswith(SIGNATURE):
            raise MapError("Das ist keine Siedler-2-Karte (.swd/.wld).")
        o = 10
        self.name = d[o:o + 20].split(b"\0")[0].decode("cp437").strip(); o += 20
        o += 4  # width, height of the header (the real size comes later)
        gfx, self.nplayers = d[o], d[o + 1]; o += 2
        if gfx >= len(LANDSCAPES):
            raise MapError("Die Karte hat eine unbekannte Landschaft.")
        self.landscape = LANDSCAPES[gfx]
        self.author = d[o:o + 20].split(b"\0")[0].decode("cp437").strip(); o += 20
        o += 14 + 14 + 1 + 7 + 250 * 9
        sig, = struct.unpack_from("<H", d, o); o += 2
        if sig == 0:
            sig, = struct.unpack_from("<H", d, o); o += 2
        if sig != 0x2711:
            raise MapError("Die Kartendatei hat ein unbekanntes Format.")
        o += 4
        W, H = struct.unpack_from("<HH", d, o); o += 4
        if not (8 <= W <= MAX_SIZE and 8 <= H <= MAX_SIZE):
            raise MapError(f"Karten mit {W} x {H} Punkten werden nicht unterstützt (höchstens {MAX_SIZE} x {MAX_SIZE}).")
        layers = []
        for _ in range(14):
            bid, _unk, bw, bh, mult, blen = struct.unpack_from("<HIHHHI", d, o); o += 16
            if bid != 0x2710:
                raise MapError("Die Kartendatei hat ein unbekanntes Format.")
            if mult == 0:
                layers.append(bytes(W * H)); continue
            if (bw, bh) != (W, H) or blen != W * H or o + blen > len(d):
                raise MapError("Die Kartendatei ist unvollständig oder beschädigt.")
            layers.append(d[o:o + blen]); o += blen
        self.W, self.H = W, H
        self.alt, self.t1, self.t2, _, self.obj_idx, self.obj_type, self.animals = layers[:7]
        self.res = layers[11]

    # -- geometry
    def nb(self, x, y):
        """Neighbours W, NW, NE, E, SE, SW (the map wraps around)."""
        W, H = self.W, self.H
        ym, yp, xm, xp = (y - 1) % H, (y + 1) % H, (x - 1) % W, (x + 1) % W
        even = (y & 1) == 0
        return [(xm, y), (xm if even else x, ym), (x if even else xp, ym), (xp, y),
                (x if even else xp, yp), (xm if even else x, yp)]

    def i(self, p):
        return p[1] * self.W + p[0]

    def A(self, p):
        return self.alt[p[1] * self.W + p[0]]

    def points(self):
        return [(x, y) for y in range(self.H) for x in range(self.W)]

    def ring2(self, p):
        n1 = set(self.nb(*p)); r = set()
        for q in n1:
            r.update(self.nb(*q))
        return r - n1 - {p}

    def terr_around(self, p):
        """The six triangles touching a point."""
        n = self.nb(*p)
        T1 = lambda q: self.t1[self.i(q)] & 0x3F  # noqa: E731
        T2 = lambda q: self.t2[self.i(q)] & 0x3F  # noqa: E731
        return [T1(n[NW]), T2(n[NW]), T1(n[NE]), T2(p), T1(p), T2(n[WEST])]

    def tbq(self, t):
        return self.terr.get(t, {}).get("bq", "N")

    def is_water(self, p):
        return all(self.terr.get(t, {}).get("kind") == "water" for t in self.terr_around(p))

    # -- objects, building quality
    def _objects(self):
        self.BM, self.hqs = {}, {}
        for y in range(self.H):
            for x in range(self.W):
                i = y * self.W + x; t = self.obj_type[i]; lc = self.obj_idx[i]
                if t == 0x80 and lc < 8:
                    self.hqs[lc] = (x, y)
                elif t in (0xC4, 0xC5, 0xC6):
                    self.BM[(x, y)] = "Tree"
                elif t in (0xCC, 0xCD):
                    self.BM[(x, y)] = "FlagsAround"
                elif t in (0xC8, 0xC9):
                    if lc == 0x0B or 0x15 <= lc <= 0x21 or 0x31 <= lc <= 0x35:
                        self.BM[(x, y)] = "Single"
                    elif 0x2C <= lc <= 0x30:
                        self.BM[(x, y)] = "Single"
                        for dd in (WEST, NW, NE):
                            self.BM[self.nb(x, y)[dd]] = "Single"
        for p in self.hqs.values():  # castle, its extensions and its flag
            self.BM[p] = "Building"
            n = self.nb(*p)
            for dd in (WEST, NW, NE):
                self.BM[n[dd]] = "Single"
            self.BM[n[SE]] = "Flag"
        self._bq = {}

    def bq(self, p, flag_only=False):
        """Building quality as in RTTR: N(othing), F(lag), H(ut), House (medium), C(astle = large), M(ine)."""
        key = (p, flag_only)
        if key not in self._bq:
            self._bq[key] = self._calc_bq(p, flag_only)
        return self._bq[key]

    def _calc_bq(self, p, flag_only):
        BM, A = self.BM, self.A
        if BM.get(p, "None") != "None":
            return "N"
        bqs = [self.tbq(t) for t in self.terr_around(p)]
        if "D" in bqs:
            return "N"
        if flag_only:
            if not any(b != "N" for b in bqs):
                return "N"
            cur = "F"
        else:
            if bqs.count("M") == 6: cur = "M"
            elif bqs.count("C") == 6: cur = "C"
            elif any(b in "CMF" for b in bqs): cur = "F"
            else: return "N"
        n = self.nb(*p)
        if cur == "C":
            a = A(p)
            if A(n[SE]) > a + 1: cur = "F"
            elif any(abs(a - A(q)) > 3 for q in n): cur = "F"
            elif any(abs(a - A(q)) > 2 for q in self.ring2(p)): cur = "H"
        elif cur == "M" and A(n[SE]) > A(p) + 3:
            cur = "F"
        nbm = [BM.get(q, "None") for q in n]
        if flag_only:
            return "N" if "Flag" in nbm else "F"
        if nbm[EAST] == "Flag" or nbm[SW] == "Flag":
            return "N"
        if "FlagsAround" in nbm: cur = "F"
        elif cur == "C" and "Tree" in nbm: cur = "H"
        elif cur == "C" and any(nbm[dd] != "None" for dd in (WEST, NW, NE)): cur = "House"
        if cur == "C" and any(BM.get(q) == "Building" for q in self.ring2(p)): cur = "House"
        if cur == "F":
            return "N" if "Flag" in nbm else "F"
        if nbm[SE] == "Flag": return cur
        if self.bq(n[SE], True) != "N": return cur
        return "N" if "Flag" in nbm else "F"

    # -- start territories
    def dist_from(self, src, maxd):
        dist = {src: 0}; q = deque([src])
        while q:
            p = q.popleft()
            if dist[p] == maxd:
                continue
            for r in self.nb(*p):
                if r not in dist:
                    dist[r] = dist[p] + 1; q.append(r)
        return dist

    def _territory(self):
        self.owner = {}
        for pl, p in self.hqs.items():
            for r in self.dist_from(p, START_RADIUS):
                self.owner.setdefault(r, set()).add(pl)

    def own(self, p):
        s = self.owner.get(p)
        return next(iter(s)) if s and len(s) == 1 else None

    def territory(self, p, pl=None):
        o = self.own(p)
        if o is None or (pl is not None and o != pl):
            return False
        return all(self.own(q) == o for q in self.nb(*p))

    def harbors(self):
        return [p for p in self.points() if self.t1[self.i(p)] & 0x40]

    # -- contents
    def ore(self):
        """{point: (kind, amount 1-7)}"""
        out = {}
        for p in self.points():
            r = self.res[self.i(p)]
            if r & 7 and (r & 0xF8) in ORE:
                out[p] = (ORE[r & 0xF8], r & 7)
        return out

    def fish(self):
        """Water points with fish that RTTR's fishers can reach."""
        return [p for p in self.points() if 0x80 < self.res[self.i(p)] < 0x90
                and self.is_water(p) and any(self.is_water(q) for q in self.nb(*p))]


def map_from_replay(rp_path, max_size=64 * 1024 * 1024):
    """(map bytes, replay) from a replay. Continued games carry a savegame instead of the map."""
    import bz2
    try:
        from rttr_replay import load_replay
    except ImportError:
        import sys
        sys.path.insert(0, os.path.join(HERE, "..", "replay-analyzer"))
        from rttr_replay import load_replay
    rp = load_replay(rp_path)
    if rp.map_data is None:
        raise MapError("Das Replay setzt eine gespeicherte Partie fort und enthält die Karte nicht. "
                       "Nimm das Replay vom Anfang der Partie oder die Kartendatei.")
    usize, packed = rp.map_data
    if not 0 < usize <= max_size:
        raise MapError("Die Karte im Replay ist ungültig.")
    data = bz2.BZ2Decompressor().decompress(packed, usize + 1)
    if len(data) != usize:
        raise MapError("Die Karte im Replay ist beschädigt.")
    return data, rp


# ---------------------------------------------------------------- analysis

def walkable(m):
    """Points a settler can walk on (no deadly terrain, not only water)."""
    out = set()
    for p in m.points():
        b = [m.tbq(t) for t in m.terr_around(p)]
        if "D" not in b and any(x != "N" for x in b):
            out.add(p)
    return out


def bfs(m, walk, srcs):
    dist = {s: 0 for s in srcs}; q = deque(srcs)
    while q:
        p = q.popleft()
        for r in m.nb(*p):
            if r in walk and r not in dist:
                dist[r] = dist[p] + 1; q.append(r)
    return dist


def start_sites(m, pl):
    """Medium/large building sites inside the start territory: (point, distance, size, without levelling)."""
    out = []
    for r, dd in sorted(m.dist_from(m.hqs[pl], START_RADIUS).items(), key=lambda kv: kv[1]):
        b = m.bq(r)
        if b not in ("House", "C") or not m.territory(r, pl) or not m.territory(m.nb(*r)[SE]):
            continue
        flat = all(m.A(q) == m.A(r) for k, q in enumerate(m.nb(*r)) if k != SE)
        out.append((r, dd, "groß" if b == "C" else "mittel", flat))
    return out


def compare_starts(m, radii=(15, 30, 50), progress=None):
    """Everything about the map and each start position, as plain data.
    Walking distances: steps over walkable terrain, ignoring trees, stones and slopes."""
    pts = m.points()
    walk = walkable(m)
    if progress: progress("Bauplätze berechnen")
    BQ = {p: m.bq(p) for p in pts}
    ore, fish = m.ore(), set(m.fish())
    game = {p for p in pts if m.animals[m.i(p)] in HUNTABLE}
    tree = {p for p in pts if m.BM.get(p) == "Tree"}
    stone = {p: m.obj_idx[m.i(p)] for p in pts if m.obj_type[m.i(p)] in (0xCC, 0xCD)}
    harb = m.harbors()
    if progress: progress("Laufwege berechnen")
    D = {pl: bfs(m, walk, [p]) for pl, p in m.hqs.items()}

    comp, n = {}, 0  # landmasses
    for p in sorted(walk):
        if p not in comp:
            for q in bfs(m, walk, [p]):
                comp[q] = n
            n += 1
    lands = []
    members = {}
    for p, c in comp.items():
        members.setdefault(c, []).append(p)
    for c, mem in sorted(members.items(), key=lambda kv: -len(kv[1])):
        if len(mem) < 30 or len(lands) >= 25:
            continue
        o = Counter()
        for p, (k, a) in ore.items():
            if comp.get(p) == c: o[k] += a
        lands.append({"points": len(mem), "players": [k + 1 for k, p in sorted(m.hqs.items()) if comp.get(p) == c],
                      "ore": dict(o), "sites": sum(BQ[p] in ("House", "C") for p in mem),
                      "harbors": sum(comp.get(p) == c for p in harb)})

    near = lambda p, S: any(q in S for q in m.nb(*p))  # noqa: E731
    shore = {p for p in walk if near(p, fish)}
    best = {}
    for p in walk:
        ds = sorted((D[pl][p], pl) for pl in D if p in D[pl])
        if ds and (len(ds) == 1 or ds[0][0] < ds[1][0]):
            best[p] = ds[0][1]
    players = []
    for pl in sorted(m.hqs):
        d = D[pl]
        sites = start_sites(m, pl)
        info = {"player": pl + 1, "hq": m.hqs[pl], "altitude": m.A(m.hqs[pl]),
                "start_sites": len(sites), "start_sites_flat": sum(s[3] for s in sites),
                "enemies": [{"player": k + 1, "steps": d[q]} for k, q in sorted(m.hqs.items(), key=lambda kv: d.get(kv[1], 1e9))
                            if k != pl and q in d][:3],
                "nearest_ore": {k: min((d[p] for p, v in ore.items() if v[0] == k and p in d), default=None) for k in ORE.values()},
                "nearest_mine": {k: min((d[p] for p, v in ore.items() if v[0] == k and p in d and BQ[p] == "M"), default=None)
                                 for k in ORE.values()},
                "nearest_fish": min((d[p] for p in shore if p in d), default=None), "radius": []}
        for R in radii:
            o = Counter()
            for p, (k, a) in ore.items():
                if d.get(p, 1e9) <= R: o[k] += a
            s = [p for p in d if d[p] <= R]
            info["radius"].append({"steps": R, "land": len(s), "sites": sum(BQ[p] in ("House", "C") for p in s),
                                   "trees": sum(p in tree for p in s), "stone": sum(stone.get(p, 0) for p in s),
                                   "game": sum(p in game for p in s), "ore": dict(o)})
        o = Counter()
        for p, (k, a) in ore.items():
            if best.get(p) == pl: o[k] += a
        v = [p for p in best if best[p] == pl]
        info["closest"] = {"land": len(v), "sites": sum(BQ[p] in ("House", "C") for p in v), "ore": dict(o)}
        players.append(info)

    amount = Counter()
    for k, a in ore.values():
        amount[k] += a
    return {
        "name": m.name, "author": m.author, "width": m.W, "height": m.H, "landscape": m.landscape, "players": len(m.hqs),
        "walkable": len(walk), "walkable_pct": round(100 * len(walk) / len(pts)), "altitude": [min(m.alt), max(m.alt)],
        "ore": {k: amount[k] for k in ORE.values()}, "ore_points": dict(Counter(k for k, _ in ore.values())),
        "trees": len(tree), "stones": len(stone), "fish": len(fish), "harbors": len(harb),
        "animals": {ANIMALS[a]: c for a, c in sorted(Counter(m.animals[m.i(p)] for p in pts
                                                             if m.animals[m.i(p)] in ANIMALS).items())},
        "lands": lands, "starts": players,
    }


# ---------------------------------------------------------------- picture

PCOL = [(220, 40, 40), (40, 90, 230), (240, 220, 30), (160, 60, 200), (240, 140, 20),
        (30, 200, 200), (255, 255, 255), (250, 110, 180)]
RCOL = {"Kohle": (20, 20, 20), "Eisen": (200, 117, 51), "Gold": (255, 215, 0), "Granit": (235, 235, 235)}
FISH = (120, 230, 255)
ACOL = {1: (255, 120, 200), 2: (240, 110, 20), 3: (150, 80, 30), 4: (210, 160, 100), 5: (40, 200, 120), 6: (255, 255, 255)}
HARBOR = (200, 0, 200)


def font(size):
    from PIL import ImageFont
    for name in ("arialbd.ttf", "DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def render_resources(m, title=None, mark=None, labels=None):
    """Overview with terrain, resources, fish, game, start territories, HQs and harbours. labels: {player index: text}"""
    from PIL import Image, ImageDraw
    W, H, A = m.W, m.H, m.A
    amin, amax = min(m.alt), max(m.alt)

    def shade(col, a):
        f = 0.70 + 0.45 * (a - amin) / max(1, amax - amin)
        return tuple(min(255, int(v * f)) for v in col)

    def mute(c):  # slightly desaturated and darker, so that the markers stand out
        gr = sum(c) / 3
        return tuple(int((v * 0.65 + gr * 0.35) * 0.85) for v in c)

    tcol = {t: mute(v["color"]) for t, v in m.terr.items()}
    S, pad, top, legend_h = 6, 40, 90, 400  # the unused part of the legend is cut off at the end
    scr = lambda x, y: (pad + x * S + (S / 2 if y & 1 else 0), top + y * S * 0.86)  # noqa: E731
    img = Image.new("RGB", (max(int(W * S + S) + 2 * pad, 1320), int(H * S * 0.86 + S) + top + pad + legend_h), (20, 20, 24))
    d = ImageDraw.Draw(img)
    for y in range(H):
        for x in range(W):
            p = (x, y); n = m.nb(*p); P = scr(x, y)
            Pse = (P[0] + S / 2, P[1] + S * 0.86); Psw = (P[0] - S / 2, P[1] + S * 0.86); Pe = (P[0] + S, P[1])
            c1 = shade(tcol.get(m.t1[y * W + x] & 0x3F, (255, 0, 255)), (A(p) + A(n[4]) + A(n[5])) / 3)
            c2 = shade(tcol.get(m.t2[y * W + x] & 0x3F, (255, 0, 255)), (A(p) + A(n[4]) + A(n[3])) / 3)
            d.polygon([P, Psw, Pse], fill=c1); d.polygon([P, Pse, Pe], fill=c2)

    for (x, y), bm in m.BM.items():  # trees, stones faint
        X, Y = scr(x, y)
        if bm == "Tree": d.ellipse([X - 1.5, Y - 1.5, X + 1.5, Y + 1.5], fill=(10, 50, 10))
        elif bm == "FlagsAround": d.ellipse([X - 1.5, Y - 1.5, X + 1.5, Y + 1.5], fill=(150, 150, 150))

    cnt, amount = Counter(), Counter()
    for (x, y), (kind, a) in m.ore().items():
        cnt[kind] += 1; amount[kind] += a
        X, Y = scr(x, y); rad = 0.8 + a * 0.32
        d.ellipse([X - rad, Y - rad, X + rad, Y + rad], fill=RCOL[kind], outline=(0, 0, 0) if kind != "Kohle" else (200, 200, 200))
    fish = m.fish()
    for (x, y) in fish:
        X, Y = scr(x, y)
        d.ellipse([X - 1.3, Y - 1.3, X + 1.3, Y + 1.3], fill=FISH)
    acnt = Counter()
    for p in m.points():
        a = m.animals[m.i(p)]
        if a in ACOL:
            acnt[a] += 1
            X, Y = scr(*p)
            d.polygon([(X, Y - 5), (X + 4.5, Y + 3), (X - 4.5, Y + 3)], fill=ACOL[a], outline=(0, 0, 0))

    for p in m.owner:  # border of the start territories
        o = m.own(p)
        if o is not None and any(m.own(q) != o for q in m.nb(*p)):
            X, Y = scr(*p); d.rectangle([X - 1, Y - 1, X + 1, Y + 1], fill=PCOL[o])
    harbors = m.harbors()

    def harbor_mark(X, Y):
        d.rectangle([X - 6, Y - 6, X + 6, Y + 6], fill=HARBOR, outline=(255, 255, 255))
        d.text((X, Y), "H", font=font(11), fill=(255, 255, 255), anchor="mm")
    for p in harbors:
        harbor_mark(*scr(*p))
    for pl, p in m.hqs.items():
        X, Y = scr(*p)
        d.rectangle([X - 8, Y - 8, X + 8, Y + 8], fill=PCOL[pl], outline=(0, 0, 0), width=2)
        text = f"P{pl + 1}" + (f" {labels[pl]}" if labels and labels.get(pl) else "")
        d.text((X + 11, Y - 11), text, font=font(20), fill=PCOL[pl], stroke_width=2, stroke_fill=(0, 0, 0))
    if mark:
        X, Y = scr(*mark)
        d.ellipse([X - 20, Y - 20, X + 20, Y + 20], outline=(255, 0, 0), width=4)

    d.text((pad, 14), f"{title or m.name}  -  {W}x{H}, {len(m.hqs)} Spieler  -  Ressourcen, Fisch & Wild",
           font=font(22), fill=(240, 240, 240))
    d.text((pad, 48), "Kreisgröße = Menge je Punkt (1-7).  Fisch nur auf Wasserpunkten, die RTTR auch nutzt.  "
           + (f"Rot umkreist: {mark}.  " if mark else "") + f"Farbige Punktlinie = Startgebiet (Radius {START_RADIUS}).",
           font=font(15), fill=(200, 200, 200))

    # legend: rows of items, each as wide as its text, wrapped at the edge of the picture
    f16, gap = font(16), 34
    rows = [[(lambda X, Y, c=c, k=k: d.ellipse([X - 7, Y - 7, X + 7, Y + 7], fill=c,
                                              outline=(0, 0, 0) if k != "Kohle" else (200, 200, 200)),
              f"{k}: {cnt[k]} Punkte, Summe {amount[k]}") for k, c in RCOL.items()],
            [(lambda X, Y: d.ellipse([X - 4, Y - 4, X + 4, Y + 4], fill=FISH), f"Fisch: {len(fish)} Punkte")]
            + [(lambda X, Y, c=c: d.polygon([(X, Y - 8), (X + 7, Y + 5), (X - 7, Y + 5)], fill=c, outline=(0, 0, 0)),
                f"{ANIMALS[a]}: {acnt[a]}") for a, c in ACOL.items() if acnt[a]],
            [(harbor_mark, f"Hafenplatz: {len(harbors)}")]]
    y = int(H * S * 0.86 + S) + top + 20
    for row in rows:
        x = pad
        for drawfn, text in row:
            w = 26 + f16.getlength(text) + 40
            if x > pad and x + w > img.size[0] - pad:
                x, y = pad, y + gap
            drawfn(x + 10, y + 10)
            d.text((x + 26, y + 1), text, font=f16, fill=(230, 230, 230))
            x += w
        y += gap
    d.text((pad, y + 2), "Wild = Startpositionen der Tiere laut Karte (sie laufen im Spiel umher). "
           "Grundwasser ist nicht dargestellt.", font=font(14), fill=(170, 170, 170))
    img = img.crop((0, 0, img.size[0], y + 2 + 40))
    return img
