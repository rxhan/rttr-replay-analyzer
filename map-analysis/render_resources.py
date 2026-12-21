"""Uebersichtskarte mit Bodenschaetzen, Fisch und Wild.
Aufruf: python render_resources.py <map.swd | replay.rpl> <rttr gamedata/world dir | -> <outdir> [x,y]
- = Terraindaten aus terrains.json; [x,y] = optional rot zu umkreisender Punkt, z.B. 139,35
"""
import os
import sys

import rttr_map
from compare_starts import load

if len(sys.argv) < 4:
    sys.exit(__doc__)
mapfile, luadir, outdir = sys.argv[1:4]
mark = tuple(map(int, sys.argv[4].split(","))) if len(sys.argv) > 4 else None
m = load(mapfile, None if luadir == "-" else luadir)
img = rttr_map.render_resources(m, f"{m.name}  ({os.path.basename(mapfile)})", mark)
out = os.path.join(outdir, os.path.splitext(os.path.basename(mapfile))[0].lower() + "_ressourcen.png")
img.save(out)
print(out)
