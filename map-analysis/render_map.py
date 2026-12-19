import sys, re, runpy, io, contextlib
from PIL import Image, ImageDraw, ImageFont

mapfile, luadir, outdir = sys.argv[1], sys.argv[2], sys.argv[3]
sys.argv = ['x', mapfile, luadir]
with contextlib.redirect_stdout(io.StringIO()):
    g = runpy.run_path(sys.argv[0].replace('x', '') or 'flat_house.py', run_name='fh') if False else \
        runpy.run_path(__file__.replace('render_map.py', 'flat_house.py'), run_name='fh')
W, H, alt, t1, t2 = g['W'], g['H'], g['alt'], g['t1'], g['t2']
objType, objIdx = g['objType'], g['objIdx']
nb, A, BM, hqs, bq, own, territory = g['nb'], g['A'], g['BM'], g['hqs'], g['bq'], g['own'], g['territory']
gfx = g['gfx']
SE = 4

# terrain colours from lua
txt = open(f"{luadir}/{['greenland','wasteland','winterworld'][gfx]}.lua", encoding='utf8').read()
tcol = {}
for blk in re.findall(r'rttr:AddTerrain\{(.*?)\n\}', txt, re.S):
    sid = int(re.search(r's2Id\s*=\s*(0[xX][0-9a-fA-F]+|\d+)', blk).group(1), 0)
    c = int(re.search(r'color\s*=\s*(0[xX][0-9a-fA-F]+)', blk).group(1), 16)
    tcol.setdefault(sid, ((c >> 16) & 255, (c >> 8) & 255, c & 255))

amin, amax = min(alt), max(alt)
def shade(col, a):
    f = 0.70 + 0.45 * (a - amin) / max(1, amax - amin)
    return tuple(min(255, int(v * f)) for v in col)

PCOL = [(220, 40, 40), (40, 90, 230), (240, 220, 30), (160, 60, 200), (240, 140, 20),
        (30, 200, 200), (255, 255, 255), (250, 110, 180)]
FLAT = (139, 35)
font = lambda s: ImageFont.truetype('arialbd.ttf', s)

def scr(x, y, S, ox, oy):
    return (ox + (x - x0) * S + (S / 2 if y & 1 else 0), oy + (y - y0) * S * 0.86)

def draw_terrain(d, xs, ys, S, ox, oy):
    for y in ys:
        for x in xs:
            p = (x, y); n = nb(*p)
            P = scr(x, y, S, ox, oy)
            se, sw, e = n[4], n[5], n[3]
            # unwrapped screen positions of neighbours
            yy = y + 1
            sx_se = P[0] + S / 2; sx_sw = P[0] - S / 2
            Pse = (sx_se, P[1] + S * 0.86); Psw = (sx_sw, P[1] + S * 0.86); Pe = (P[0] + S, P[1])
            a1 = (A(p) + A(se) + A(sw)) / 3; a2 = (A(p) + A(se) + A(e)) / 3
            c1 = shade(tcol.get(t1[y*W+x] & 0x3F, (255, 0, 255)), a1)
            c2 = shade(tcol.get(t2[y*W+x] & 0x3F, (255, 0, 255)), a2)
            d.polygon([P, Psw, Pse], fill=c1)
            d.polygon([P, Pse, Pe], fill=c2)

def border_pts():
    res = {}
    for p, s in g['owner'].items():
        o = own(p)
        if o is None: continue
        if any(own(q) != o for q in nb(*p)): res[p] = o
    return res

# ---------------- overview ----------------
S = 5; x0 = y0 = 0
pad = 40
img = Image.new('RGB', (int(W * S + S) + 2 * pad, int(H * S * 0.86 + S) + 2 * pad + 60), (20, 20, 24))
d = ImageDraw.Draw(img)
draw_terrain(d, range(W), range(H), S, pad, pad + 60)
for (x, y), bm in BM.items():
    X, Y = scr(x, y, S, pad, pad + 60)
    if bm == 'Tree': d.ellipse([X - 1.5, Y - 1.5, X + 1.5, Y + 1.5], fill=(10, 60, 10))
    elif bm == 'FlagsAround': d.ellipse([X - 1.5, Y - 1.5, X + 1.5, Y + 1.5], fill=(200, 200, 200))
for p, o in border_pts().items():
    X, Y = scr(*p, S, pad, pad + 60)
    d.rectangle([X - 1, Y - 1, X + 1, Y + 1], fill=PCOL[o])
for pl, p in hqs.items():
    X, Y = scr(*p, S, pad, pad + 60)
    d.rectangle([X - 7, Y - 7, X + 7, Y + 7], fill=PCOL[pl], outline=(0, 0, 0), width=2)
    d.text((X + 10, Y - 10), f'P{pl+1}', font=font(18), fill=PCOL[pl], stroke_width=2, stroke_fill=(0, 0, 0))
X, Y = scr(*FLAT, S, pad, pad + 60)
for r, w in ((18, 4), (26, 2)):
    d.ellipse([X - r, Y - r, X + r, Y + r], outline=(255, 0, 0), width=w)
d.line([X - 40, Y - 60, X - 14, Y - 14], fill=(255, 0, 0), width=4)
d.text((X - 140, Y - 92), 'Flacher Bauplatz (139,35)', font=font(18), fill=(255, 60, 60), stroke_width=2, stroke_fill=(0, 0, 0))
d.text((pad, 15), 'Goldarchipel4.swd  -  256x256, 8 Spieler  -  Terrainfarben wie RTTR-Minimap, heller = hoeher (Hoehe '
       f'{amin}-{amax}),\ndunkle Punkte = Baeume, graue = Steine, farbige Punktlinie = HQ-Startgebiet (Radius 9)',
       font=font(14), fill=(230, 230, 230))
img.save(f'{outdir}/goldarchipel4_uebersicht.png')

# ---------------- detail around P7 ----------------
cx, cy = hqs[6]
xs = range(cx - 15, cx + 13); ys = range(cy - 12, cy + 12)
x0, y0 = xs[0], ys[0]
S = 44; pad = 30; top = 70; legend_w = 330
Wd = int(len(xs) * S + S) + 2 * pad + legend_w
Hd = int(len(ys) * S * 0.86 + S) + pad + top
img = Image.new('RGB', (Wd, Hd), (20, 20, 24))
d = ImageDraw.Draw(img)
draw_terrain(d, xs, ys, S, pad, top)
f_small, f_mid = font(12), font(16)
P = lambda p: scr(*p, S, pad, top)
# territory border of P7
bp = border_pts()
for y in ys:
    for x in xs:
        p = (x, y); X, Y = P(p)
        if bp.get(p) == 6:
            d.ellipse([X - 7, Y - 7, X + 7, Y + 7], outline=(255, 255, 255), width=2)
# building sites (medium/large) inside P7 territory
for y in ys:
    for x in xs:
        p = (x, y)
        b = bq(p)
        if b in ('House', 'C') and territory(p, 6) and territory(nb(*p)[SE]):
            X, Y = P(p)
            col = (255, 200, 0) if b == 'House' else (255, 120, 0)
            d.polygon([(X - 9, Y + 2), (X, Y - 9), (X + 9, Y + 2), (X + 9, Y + 10), (X - 9, Y + 10)],
                      fill=col, outline=(0, 0, 0))
# objects
for y in ys:
    for x in xs:
        p = (x, y); X, Y = P(p); bm = BM.get(p)
        if bm == 'Tree':
            d.ellipse([X - 9, Y - 16, X + 9, Y + 2], fill=(15, 80, 15), outline=(0, 30, 0), width=2)
            d.rectangle([X - 2, Y + 2, X + 2, Y + 8], fill=(90, 60, 30))
        elif bm == 'FlagsAround':
            d.polygon([(X - 10, Y + 6), (X - 6, Y - 8), (X + 5, Y - 10), (X + 10, Y + 6)], fill=(170, 170, 170), outline=(60, 60, 60))
        elif bm == 'Single' and p not in [nb(*hqs[6])[k] for k in (0, 1, 2)]:
            d.rectangle([X - 6, Y - 6, X + 6, Y + 6], fill=(110, 90, 70))
# HQ
X, Y = P(hqs[6])
d.rectangle([X - 30, Y - 34, X + 8, Y + 6], fill=(240, 240, 240), outline=(0, 0, 0), width=3)
d.text((X - 25, Y - 26), 'HQ', font=font(18), fill=(0, 0, 0))
fx, fy = P(nb(*hqs[6])[SE])
d.line([fx, fy + 6, fx, fy - 16], fill=(0, 0, 0), width=3)
d.polygon([(fx, fy - 16), (fx + 12, fy - 11), (fx, fy - 6)], fill=PCOL[6], outline=(0, 0, 0))
# altitude numbers
for y in ys:
    for x in xs:
        X, Y = P((x, y))
        d.text((X + 3, Y + 2), str(A((x, y))), font=f_small, fill=(255, 255, 255), stroke_width=2, stroke_fill=(0, 0, 0))
# flat site highlight
n = nb(*FLAT)
pts = [P(n[k]) for k in (0, 1, 2, 3, 5)]
for q in pts:
    d.ellipse([q[0] - 6, q[1] - 6, q[0] + 6, q[1] + 6], outline=(255, 0, 0), width=3)
X, Y = P(FLAT)
d.ellipse([X - 34, Y - 34, X + 34, Y + 34], outline=(255, 0, 0), width=5)
q = P(n[SE]); d.ellipse([q[0] - 6, q[1] - 6, q[0] + 6, q[1] + 6], outline=(255, 255, 0), width=3)
d.line([X - 24, Y - 24, X - 120, Y - 140], fill=(255, 0, 0), width=4)
d.text((X - 260, Y - 172), 'Ohne Planierer: (139,35)', font=font(20), fill=(255, 60, 60), stroke_width=3, stroke_fill=(0, 0, 0))
# axis labels
for x in xs:
    if x % 2 == 0:
        d.text((pad + (x - x0) * S - 8, top - 22), str(x), font=f_small, fill=(200, 200, 200))
for y in ys:
    d.text((4, top + (y - y0) * S * 0.86 - 7), str(y), font=f_small, fill=(200, 200, 200))
d.text((pad, 12), f'Detail Spieler 7 - HQ ({cx},{cy}), Hoehe {A((cx, cy))}  |  Zahlen = Hoehe je Knoten  |  x oben, y links',
       font=font(18), fill=(235, 235, 235))
# legend
lx = Wd - legend_w + 10; ly = top + 10
def leg(draw_fn, text):
    global ly
    draw_fn(lx + 15, ly + 10); d.text((lx + 40, ly), text, font=f_mid, fill=(230, 230, 230)); ly += 34
leg(lambda X, Y: d.ellipse([X - 34 / 2, Y - 17, X + 17, Y + 17], outline=(255, 0, 0), width=4), 'Bauplatz ohne Planieren')
leg(lambda X, Y: d.ellipse([X - 6, Y - 6, X + 6, Y + 6], outline=(255, 0, 0), width=3), 'Nachbarn: gleiche Hoehe (10)')
leg(lambda X, Y: d.ellipse([X - 6, Y - 6, X + 6, Y + 6], outline=(255, 255, 0), width=3), 'Flaggenpunkt (SO, egal)')
leg(lambda X, Y: d.polygon([(X - 9, Y + 2), (X, Y - 9), (X + 9, Y + 2), (X + 9, Y + 10), (X - 9, Y + 10)], fill=(255, 120, 0), outline=(0, 0, 0)), 'Grosser Bauplatz (Planierer noetig)')
leg(lambda X, Y: d.polygon([(X - 9, Y + 2), (X, Y - 9), (X + 9, Y + 2), (X + 9, Y + 10), (X - 9, Y + 10)], fill=(255, 200, 0), outline=(0, 0, 0)), 'Mittlerer Bauplatz (Planierer noetig)')
leg(lambda X, Y: d.ellipse([X - 9, Y - 12, X + 9, Y + 6], fill=(15, 80, 15)), 'Baum')
leg(lambda X, Y: d.polygon([(X - 10, Y + 6), (X - 6, Y - 8), (X + 5, Y - 10), (X + 10, Y + 6)], fill=(170, 170, 170)), 'Stein / Granit')
leg(lambda X, Y: d.ellipse([X - 7, Y - 7, X + 7, Y + 7], outline=(255, 255, 255), width=2), 'Grenze Startgebiet')
ly += 10
for c, name in sorted({v: k for k, v in g['tbq'].items()}.items()) if False else []:
    pass
used = sorted({t1[y*W+x] & 0x3F for y in ys for x in xs} | {t2[y*W+x] & 0x3F for y in ys for x in xs})
names = {}
for blk in re.findall(r'rttr:AddTerrain\{(.*?)\n\}', txt, re.S):
    sid = int(re.search(r's2Id\s*=\s*(0[xX][0-9a-fA-F]+|\d+)', blk).group(1), 0)
    names.setdefault(sid, re.search(r'name\s*=\s*"(\w+)"', blk).group(1).replace('gl_', ''))
for t in used:
    leg(lambda X, Y, t=t: d.rectangle([X - 10, Y - 8, X + 10, Y + 8], fill=tcol.get(t, (255, 0, 255))), f'Terrain: {names.get(t, t)}')
img.save(f'{outdir}/goldarchipel4_spieler7_detail.png')
print('ok')
