"""Uebersichtskarte mit Bodenschaetzen, Fisch und Wild.
Aufruf: python render_resources.py <map.swd> <rttr gamedata/world dir> <outdir>
"""
import sys, re, runpy, io, contextlib, os
from collections import Counter
from PIL import Image, ImageDraw, ImageFont

mapfile, luadir, outdir = sys.argv[1], sys.argv[2], sys.argv[3]
sys.argv = ['x', mapfile, luadir]
with contextlib.redirect_stdout(io.StringIO()):
    g = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'flat_house.py'), run_name='fh')
W, H, alt, t1, t2, layers = g['W'], g['H'], g['alt'], g['t1'], g['t2'], g['layers']
nb, A, BM, hqs, own, gfx = g['nb'], g['A'], g['BM'], g['hqs'], g['own'], g['gfx']
res, animals = layers[11], layers[6]

txt = open(f"{luadir}/{['greenland','wasteland','winterworld'][gfx]}.lua", encoding='utf8').read()
tcol, tkind = {}, {}
for blk in re.findall(r'rttr:AddTerrain\{(.*?)\n\}', txt, re.S):
    sid = int(re.search(r's2Id\s*=\s*(0[xX][0-9a-fA-F]+|\d+)', blk).group(1), 0)
    c = int(re.search(r'color\s*=\s*(0[xX][0-9a-fA-F]+)', blk).group(1), 16)
    tcol.setdefault(sid, ((c >> 16) & 255, (c >> 8) & 255, c & 255))
    tkind.setdefault(sid, (re.search(r'kind\s*=\s*"(\w+)"', blk) or [0, 'land'])[1])

amin, amax = min(alt), max(alt)
def shade(col, a, f0=0.70):
    f = f0 + 0.45 * (a - amin) / max(1, amax - amin)
    return tuple(min(255, int(v * f)) for v in col)

PCOL = [(220, 40, 40), (40, 90, 230), (240, 220, 30), (160, 60, 200), (240, 140, 20),
        (30, 200, 200), (255, 255, 255), (250, 110, 180)]
FLAT = (139, 35)
font = lambda s: ImageFont.truetype('arialbd.ttf', s)

S = 6; pad = 40; top = 90
def scr(x, y):
    return (pad + x * S + (S / 2 if y & 1 else 0), top + y * S * 0.86)

legend_h = 150
img = Image.new('RGB', (int(W * S + S) + 2 * pad, int(H * S * 0.86 + S) + top + pad + legend_h), (20, 20, 24))
d = ImageDraw.Draw(img)

# terrain, slightly desaturated/darkened so resource markers stand out
def mute(c):
    gr = sum(c) / 3
    return tuple(int((v * 0.65 + gr * 0.35) * 0.85) for v in c)
for y in range(H):
    for x in range(W):
        p = (x, y); n = nb(*p); P = scr(x, y)
        Pse = (P[0] + S / 2, P[1] + S * 0.86); Psw = (P[0] - S / 2, P[1] + S * 0.86); Pe = (P[0] + S, P[1])
        c1 = shade(mute(tcol.get(t1[y*W+x] & 0x3F, (255, 0, 255))), (A(p) + A(n[4]) + A(n[5])) / 3)
        c2 = shade(mute(tcol.get(t2[y*W+x] & 0x3F, (255, 0, 255))), (A(p) + A(n[4]) + A(n[3])) / 3)
        d.polygon([P, Psw, Pse], fill=c1); d.polygon([P, Pse, Pe], fill=c2)

# trees / stones faint
for (x, y), bm in BM.items():
    X, Y = scr(x, y)
    if bm == 'Tree': d.ellipse([X - 1.5, Y - 1.5, X + 1.5, Y + 1.5], fill=(10, 50, 10))
    elif bm == 'FlagsAround': d.ellipse([X - 1.5, Y - 1.5, X + 1.5, Y + 1.5], fill=(150, 150, 150))

def is_water(p):
    x, y = p; n = nb(x, y)
    tris = [t1[n[1][1]*W+n[1][0]], t2[n[1][1]*W+n[1][0]], t1[n[2][1]*W+n[2][0]], t2[y*W+x], t1[y*W+x], t2[n[0][1]*W+n[0][0]]]
    return all(tkind.get(t & 0x3F) == 'water' for t in tris)

# resources
RCOL = {'Kohle': (20, 20, 20), 'Eisen': (70, 140, 230), 'Gold': (255, 215, 0), 'Granit': (235, 235, 235)}
cnt = Counter(); amount = Counter()
fish = []
for y in range(H):
    for x in range(W):
        r = res[y*W + x]
        kind = None
        if 0x40 < r < 0x48: kind, a = 'Kohle', r - 0x40
        elif 0x48 < r < 0x50: kind, a = 'Eisen', r - 0x48
        elif 0x50 < r < 0x58: kind, a = 'Gold', r - 0x50
        elif 0x58 < r < 0x60: kind, a = 'Granit', r - 0x58
        elif 0x80 < r < 0x90:
            if is_water((x, y)) and any(is_water(q) for q in nb(x, y)):
                fish.append((x, y))
            continue
        if kind:
            cnt[kind] += 1; amount[kind] += a
            X, Y = scr(x, y); rad = 0.8 + a * 0.32
            d.ellipse([X - rad, Y - rad, X + rad, Y + rad], fill=RCOL[kind],
                      outline=(0, 0, 0) if kind != 'Kohle' else (200, 200, 200))
for (x, y) in fish:
    X, Y = scr(x, y)
    d.ellipse([X - 1.3, Y - 1.3, X + 1.3, Y + 1.3], fill=(120, 230, 255))

# animals
ACOL = {1: ('Hase', (255, 120, 200)), 2: ('Fuchs', (240, 110, 20)), 3: ('Hirsch', (150, 80, 30)),
        4: ('Reh', (210, 160, 100)), 5: ('Ente', (40, 200, 120)), 6: ('Schaf', (255, 255, 255))}
acnt = Counter()
for y in range(H):
    for x in range(W):
        a = animals[y*W + x]
        if a in ACOL:
            acnt[a] += 1
            X, Y = scr(x, y)
            d.polygon([(X, Y - 5), (X + 4.5, Y + 3), (X - 4.5, Y + 3)], fill=ACOL[a][1], outline=(0, 0, 0))

# territories + HQs + flat spot
for p in g['owner']:
    o = own(p)
    if o is not None and any(own(q) != o for q in nb(*p)):
        X, Y = scr(*p); d.rectangle([X - 1, Y - 1, X + 1, Y + 1], fill=PCOL[o])
for pl, p in hqs.items():
    X, Y = scr(*p)
    d.rectangle([X - 8, Y - 8, X + 8, Y + 8], fill=PCOL[pl], outline=(0, 0, 0), width=2)
    d.text((X + 11, Y - 11), f'P{pl+1}', font=font(20), fill=PCOL[pl], stroke_width=2, stroke_fill=(0, 0, 0))
X, Y = scr(*FLAT)
d.ellipse([X - 20, Y - 20, X + 20, Y + 20], outline=(255, 0, 0), width=4)

name = g['name'].split(b'\0')[0].decode('latin1')
d.text((pad, 14), f'{name}  ({os.path.basename(mapfile)})  -  {W}x{H}, {len(hqs)} Spieler  -  Ressourcen, Fisch & Wild',
       font=font(22), fill=(240, 240, 240))
d.text((pad, 48), 'Kreisgroesse = Menge je Punkt (1-7).  Fisch nur auf Wasserpunkten, die RTTR auch nutzt.  '
       'Rot umkreist: flacher Bauplatz (139,35).  Farbige Punktlinie = Startgebiet (Radius 9).',
       font=font(15), fill=(200, 200, 200))

# legend
ly = int(H * S * 0.86 + S) + top + 20; lx = pad
def item(x, y, drawfn, text):
    drawfn(x + 10, y + 10); d.text((x + 26, y + 1), text, font=font(16), fill=(230, 230, 230))
col = 0
for k, c in RCOL.items():
    item(lx + col * 300, ly, lambda X, Y, c=c, k=k: d.ellipse([X - 7, Y - 7, X + 7, Y + 7], fill=c,
         outline=(0, 0, 0) if k != 'Kohle' else (200, 200, 200)),
         f'{k}: {cnt[k]} Punkte, Summe {amount[k]}')
    col += 1
item(lx, ly + 34, lambda X, Y: d.ellipse([X - 4, Y - 4, X + 4, Y + 4], fill=(120, 230, 255)), f'Fisch: {len(fish)} Punkte')
col = 1
for a, (n_, c) in ACOL.items():
    if not acnt[a]: continue
    item(lx + col * 220 + 80, ly + 34, lambda X, Y, c=c: d.polygon([(X, Y - 8), (X + 7, Y + 5), (X - 7, Y + 5)], fill=c, outline=(0, 0, 0)),
         f'{n_}: {acnt[a]}')
    col += 1
d.text((lx, ly + 72), 'Wild = Startpositionen der Tiere laut Karte (sie laufen im Spiel umher). '
       'Grundwasser ist nicht dargestellt.', font=font(14), fill=(170, 170, 170))
out = os.path.join(outdir, os.path.splitext(os.path.basename(mapfile))[0].lower() + '_ressourcen.png')
img.save(out)
print(out, dict(cnt), dict(amount), 'fish', len(fish), {ACOL[k][0]: v for k, v in acnt.items()})
