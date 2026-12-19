import struct, sys, re
from collections import deque

path = sys.argv[1]
luadir = sys.argv[2]
d = open(path, 'rb').read()
o = 10
name = d[o:o+20]; o += 20
pw, ph = struct.unpack_from('<HH', d, o); o += 4
gfx, nplayers = d[o], d[o+1]; o += 2
o += 20
o += 14 + 14 + 1 + 7 + 250 * 9
sig, = struct.unpack_from('<H', d, o); o += 2
if sig == 0:
    sig, = struct.unpack_from('<H', d, o); o += 2
assert sig == 0x2711, hex(sig)
o += 4
W, H = struct.unpack_from('<HH', d, o); o += 4
layers = []
for i in range(14):
    bid, unk, bw, bh, mult, blen = struct.unpack_from('<HIHHHI', d, o); o += 16
    assert bid == 0x2710
    if mult == 0:
        layers.append(None); continue
    layers.append(d[o:o+blen]); o += blen
alt, t1, t2, _, objIdx, objType = layers[0], layers[1], layers[2], layers[3], layers[4], layers[5]
print('Map', name.split(b'\0')[0].decode('latin1'), W, 'x', H, 'gfx', gfx, 'players', nplayers)

# terrain BQ from lua
luafile = ['greenland', 'wasteland', 'winterworld'][gfx]
txt = open(f'{luadir}/{luafile}.lua', encoding='utf8').read()
tbq = {}
for blk in re.findall(r'rttr:AddTerrain\{(.*?)\n\}', txt, re.S):
    m = re.search(r's2Id\s*=\s*(0[xX][0-9a-fA-F]+|\d+)', blk)
    if not m: continue
    sid = int(m.group(1), 0)
    kind = (re.search(r'kind\s*=\s*"(\w+)"', blk) or [None, 'land'])[1]
    prop = (re.search(r'property\s*=\s*"(\w+)"', blk) or [None, ''])[1]
    if not prop:
        prop = {'land': 'buildable', 'water': 'shippable', 'lava': 'unreachable', 'snow': 'unreachable', 'mountain': 'mineable'}[kind]
    bq = {'buildable': 'C', 'mineable': 'M', 'walkable': 'F', 'shippable': 'N', 'unwalkable': 'N', 'unreachable': 'D'}[prop]
    tbq.setdefault(sid, bq)
assert tbq, 'no terrains parsed'

def nb(x, y):
    ym, yp = (y - 1) % H, (y + 1) % H
    xm, xp = (x - 1) % W, (x + 1) % W
    even = (y & 1) == 0
    # W, NW, NE, E, SE, SW
    return [(xm, y), (xm if even else x, ym), (x if even else xp, ym), (xp, y),
            (x if even else xp, yp), (xm if even else x, yp)]
WEST, NW, NE, EAST, SE, SW = range(6)
A = lambda p: alt[p[1]*W + p[0]]
T1 = lambda p: t1[p[1]*W + p[0]] & 0x3F
T2 = lambda p: t2[p[1]*W + p[0]] & 0x3F

def ring2(p):
    n1 = set(nb(*p)); r = set()
    for q in n1:
        r.update(nb(*q))
    return r - n1 - {p}

# objects: blocking manner
BM = {}
hqs = {}
for y in range(H):
    for x in range(W):
        i = y*W + x; t = objType[i]; lc = objIdx[i]
        if t == 0x80 and lc < 8: hqs[lc] = (x, y)
        elif t in (0xC4, 0xC5, 0xC6): BM[(x, y)] = 'Tree'
        elif t in (0xCC, 0xCD): BM[(x, y)] = 'FlagsAround'
        elif t in (0xC8, 0xC9):
            if lc == 0x0B or 0x15 <= lc <= 0x21: size = 1
            elif 0x2C <= lc <= 0x30: size = 2
            elif 0x31 <= lc <= 0x35: size = 1
            else: size = 0
            if size: BM[(x, y)] = 'Single'
            if size == 2:
                for dd in (WEST, NW, NE): BM[nb(x, y)[dd]] = 'Single'
print('HQs:', hqs)
# place HQs (castle building + extensions + flag)
for p in hqs.values():
    BM[p] = 'Building'
    n = nb(*p)
    for dd in (WEST, NW, NE): BM[n[dd]] = 'Single'
    BM[n[SE]] = 'Flag'

def terr_around(p):
    n = nb(*p)
    return [T1(n[NW]), T2(n[NW]), T1(n[NE]), T2(p), T1(p), T2(n[WEST])]

def bq(p, flagOnly=False):
    if BM.get(p, 'None') != 'None': return 'N'
    bqs = [tbq.get(t, 'N') for t in terr_around(p)]
    if 'D' in bqs: return 'N'
    if flagOnly:
        if any(b != 'N' for b in bqs): cur = 'F'
        else: return 'N'
    else:
        if bqs.count('M') == 6: cur = 'M'
        elif bqs.count('C') == 6: cur = 'C'
        elif any(b in 'CMF' for b in bqs): cur = 'F'
        else: return 'N'
    n = nb(*p)
    if cur == 'C':
        a = A(p)
        if A(n[SE]) > a + 1: cur = 'F'
        elif any(abs(a - A(q)) > 3 for q in n): cur = 'F'
        elif any(abs(a - A(q)) > 2 for q in ring2(p)): cur = 'H'
    elif cur == 'M' and A(n[SE]) > A(p) + 3: cur = 'F'
    nbm = [BM.get(q, 'None') for q in n]
    if flagOnly:
        return 'N' if 'Flag' in nbm else 'F'
    if nbm[EAST] == 'Flag' or nbm[SW] == 'Flag': return 'N'
    if 'FlagsAround' in nbm: cur = 'F'
    elif cur in 'HC' and cur != 'H' and 'Tree' in nbm: cur = 'H'
    elif cur == 'C' and any(nbm[dd] != 'None' for dd in (WEST, NW, NE)): cur = 'House'
    if cur == 'C' and any(BM.get(q) == 'Building' for q in ring2(p)): cur = 'House'
    if cur == 'F':
        return 'N' if 'Flag' in nbm else 'F'
    if nbm[SE] == 'Flag': return cur
    if bq(n[SE], True) != 'N': return cur
    return 'N' if 'Flag' in nbm else 'F'

# territory (radius 9 by hex distance, nearest HQ? -> simple: within 9)
def dist_from(src, maxd):
    dist = {src: 0}; q = deque([src])
    while q:
        p = q.popleft()
        if dist[p] == maxd: continue
        for r in nb(*p):
            if r not in dist: dist[r] = dist[p] + 1; q.append(r)
    return dist
owner = {}
for pl, p in hqs.items():
    for r, dd in dist_from(p, 9).items():
        owner.setdefault(r, set()).add(pl)
def own(p):
    s = owner.get(p)
    return next(iter(s)) if s and len(s) == 1 else None
def territory(p, pl=None):
    o_ = own(p)
    if o_ is None or (pl is not None and o_ != pl): return False
    return all(own(q) == o_ for q in nb(*p))

for pl in sorted(hqs):
    hq = hqs[pl]
    flat, nonflat = [], []
    for r, dd in sorted(dist_from(hq, 9).items(), key=lambda kv: kv[1]):
        b = bq(r)
        if b not in ('House', 'C'): continue
        if not territory(r, pl) or not territory(nb(*r)[SE]): continue
        isflat = all(A(q) == A(r) for k, q in enumerate(nb(*r)) if k != SE)
        (flat if isflat else nonflat).append((r, dd, 'Gross' if b == 'C' else 'Mittel'))
    # BQ 'H' = Hut only -> not medium; filter
    flat = [f for f in flat]
    print(f'\nSpieler {pl+1} HQ {hq} Hoehe {A(hq)}: Mittel/Gross-Plaetze gesamt {len(flat)+len(nonflat)}, davon OHNE Planieren {len(flat)}')
    for r, dd, k in flat:
        print(f'   {r} dist {dd} {k} alt {A(r)}')

p=(139,35); print('\nCheck', p, 'alt', A(p), 'nb', [A(q) for q in nb(*p)], 'BM nb', [BM.get(q,'None') for q in nb(*p)], 'terr', terr_around(p))
from collections import Counter
print('Hoehenverteilung gesamt:', sorted(Counter(alt).items())[:30])
