"""Parser for Return to the Roots (RTTR) replay files (*.rpl).

Reads header, players and every recorded chat/game command without simulating the game.
Format reference: s25client libs/s25main/Replay.cpp, SavedFile.cpp, GameCommands.h (replay formats 7 and 8.x, GC versions 0 to 2).

Usage as library:
    from rttr_replay import load_replay
    rp = load_replay("game.rpl")
    for cmd in rp.commands: ...
"""
from __future__ import annotations

import bz2
import struct
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone

MAX_BODY = 256 * 1024 * 1024  # limit for the decompressed content (untrusted files)
GF_MS = 50  # length of one game frame at reference ("normal") speed; game time = GF * 50 ms

BUILDING_TYPES = [
    "Headquarters", "Barracks", "Guardhouse", "Skinner", "Watchtower", "Vineyard", "Winery", "Temple",
    "Tannery", "Fortress", "GraniteMine", "CoalMine", "IronMine", "GoldMine", "LookoutTower", "LeatherWorks",
    "Catapult", "Woodcutter", "Fishery", "Quarry", "Forester", "Slaughterhouse", "Hunter", "Brewery",
    "Armory", "Metalworks", "Ironsmelter", "Charburner", "PigFarm", "Storehouse", "Nothing9", "Mill",
    "Bakery", "Sawmill", "Mint", "Well", "Shipyard", "Farm", "DonkeyBreeder", "HarborBuilding",
]
JOBS = [
    "Helper", "Woodcutter", "Fisher", "Forester", "Carpenter", "Stonemason", "Hunter", "Farmer", "Miller",
    "Baker", "Butcher", "Miner", "Brewer", "PigBreeder", "DonkeyBreeder", "IronFounder", "Minter",
    "Metalworker", "Armorer", "Builder", "Planer", "Private", "PrivateFirstClass", "Sergeant", "Officer",
    "General", "Geologist", "Shipwright", "Scout", "PackDonkey", "BoatCarrier", "CharBurner", "Winegrower",
    "Vintner", "TempleServant", "Skinner", "Tanner", "LeatherWorker",
]
GOODS = [
    "Beer", "Tongs", "Hammer", "Axe", "Saw", "PickAxe", "Shovel", "Crucible", "RodAndLine", "Scythe",
    "WaterEmpty", "Water", "Cleaver", "Rollingpin", "Bow", "Boat", "Sword", "Iron", "Flour", "Fish", "Bread",
    "ShieldRomans", "Wood", "Boards", "Stones", "ShieldVikings", "ShieldAfricans", "Grain", "Coins", "Gold",
    "IronOre", "Coal", "Meat", "Ham", "ShieldJapanese", "Grapes", "Wine", "Skins", "Leather", "Armor",
]
TOOLS = ["Tongs", "Hammer", "Axe", "Saw", "PickAxe", "Shovel", "Crucible", "RodAndLine", "Scythe",
         "Cleaver", "Rollingpin", "Bow"]
NATIONS = ["Africans", "Japanese", "Romans", "Vikings", "Babylonians"]
PLAYER_STATES = ["Free", "Occupied", "Locked", "AI"]
AI_TYPES = ["Dummy", "Default", "Advanced"]
AI_LEVELS = ["Easy", "Medium", "Hard"]
CHAT_DEST = ["System", "All", "Allies", "Enemies"]
DIRECTIONS = ["W", "NW", "NE", "E", "SE", "SW"]
MILITARY_SETTINGS = ["Rekrutierung", "Verteidigerstaerke", "Verteidiger aussenden", "Angreiferanzahl",
                     "Besatzung Inland", "Besatzung Mitte", "Besatzung Hafen", "Besatzung Grenze"]
MILITARY_SETTINGS_SCALE = [10, 5, 5, 5, 8, 8, 8, 8]
PACT_TYPES = ["TreatyOfAlliance", "NonAgressionPact"]

GC_TYPES = [
    "SetFlag", "DestroyFlag", "BuildRoad", "DestroyRoad", "ChangeDistribution", "ChangeBuildOrder",
    "SetBuildingsite", "DestroyBuilding", "ChangeTransport", "ChangeMilitary", "ChangeTools", "CallSpecialist",
    "CallScout", "Attack", "SetCoinsAllowed", "SetProductionEnabled", "SetInventorySetting",
    "SetAllInventorySettings", "ChangeReserve", "SuggestPact", "AcceptPact", "CancelPact", "SetShipyardMode",
    "StartStopExpedition", "ExpeditionCommand", "SeaAttack", "StartStopExplorationExpedition", "Trade",
    "Surrender", "CheatArmageddon", "DestroyAll", "UpgradeRoad", "SetTroopLimit", "NotifyAlliesOfLocation",
    "SetTempleProductionMode", "SetArmorAllowed",
]

# Replay format 7 (v0.9.5) numbers the last commands differently
GC_TYPES_V7 = GC_TYPES[:GC_TYPES.index("UpgradeRoad") + 1] + [
    "SendSoldiersHome", "OrderNewSoldiers", "NotifyAlliesOfLocation"]

# Number of jobs and goods per GC data version: 0 = without wine addon, 1 = without leather addon
NUM_JOBS = [32, 35, 38]
NUM_GOODS = [35, 37, 40]

# Fixed array sizes for GC data version 2
NUM_DISTRIBUTIONS = 29
NUM_BUILD_ORDER = len(BUILDING_TYPES) - 1 - 1  # minus unused (Nothing9) minus HQ
NUM_TRANSPORT_ORDERS = 15
NUM_MILITARY_SETTINGS = 8


def _decode(b: bytes) -> str:
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("cp1252", "replace")


def _name(table, idx):
    return table[idx] if 0 <= idx < len(table) else f"#{idx}"


class Reader:
    """Little-endian reader for the BinaryFile layer."""

    def __init__(self, data: bytes, pos: int = 0):
        self.d = data
        self.p = pos

    def eof(self):
        return self.p >= len(self.d)

    def raw(self, n):
        if self.p + n > len(self.d):
            raise EOFError("unexpected end of file")
        b = self.d[self.p:self.p + n]
        self.p += n
        return b

    def u8(self):
        return self.raw(1)[0]

    def u32(self):
        return struct.unpack("<I", self.raw(4))[0]

    def u64(self):
        return struct.unpack("<Q", self.raw(8))[0]

    def short_string(self):  # length byte includes trailing NUL
        n = self.u8()
        return self.raw(n).rstrip(b"\0").decode("utf-8", "replace")

    def long_string(self):
        n = self.u32()
        return _decode(self.raw(n).rstrip(b"\0"))

    def block(self) -> "Ser":
        """A Serializer block: u32 length (LE) followed by the payload."""
        n = self.u32()
        return Ser(self.raw(n))


class Ser:
    """Big-endian reader for Serializer payloads."""

    def __init__(self, data: bytes):
        self.d = data
        self.p = 0

    def left(self):
        return len(self.d) - self.p

    def raw(self, n):
        if self.p + n > len(self.d):
            raise EOFError("serializer underflow")
        b = self.d[self.p:self.p + n]
        self.p += n
        return b

    def u8(self):
        return self.raw(1)[0]

    def i8(self):
        return struct.unpack(">b", self.raw(1))[0]

    def u16(self):
        return struct.unpack(">H", self.raw(2))[0]

    def u32(self):
        return struct.unpack(">I", self.raw(4))[0]

    def boolean(self):
        return self.u8() != 0

    def long_string(self):
        return self.raw(self.u32()).decode("utf-8", "replace")

    def point(self):
        x = self.u16()
        return (x, self.u16())


@dataclass
class Player:
    slot: int
    state: str
    name: str = ""
    nation: str = ""
    color: int = 0
    team: int = 0
    ai_type: str | None = None
    ai_level: str | None = None

    @property
    def used(self):
        return self.state in ("Occupied", "AI")

    @property
    def is_ai(self):
        return self.state == "AI"

    @property
    def color_hex(self):
        return "#%06x" % (self.color & 0xFFFFFF)


@dataclass
class Command:
    gf: int
    player: int
    type: str
    args: dict = field(default_factory=dict)


@dataclass
class Chat:
    gf: int
    player: int
    dest: str
    msg: str


@dataclass
class Replay:
    path: str
    version: str
    revision: str
    save_time: datetime | None
    map_name: str
    player_names: list
    map_type: str
    last_gf: int
    start_gf: int
    players: list
    random_seed: int
    map_path: str
    commands: list
    chats: list
    checksums: dict  # player -> list of (gf, randChecksum)
    parse_errors: list
    map_data: tuple | None = None  # (uncompressed size, bzip2 data) of the map, not in continued games
    random_start: bool | None = None  # start positions shuffled (game setting); None: unknown

    def used_players(self):
        return [p for p in self.players if p.used]

    def gf_to_min(self, gf):
        return gf * GF_MS / 60000.0


def _parse_gc(s: Ser, gc_version: int, gc_types=GC_TYPES) -> Command:
    t = s.u8()
    name = _name(gc_types, t)
    a: dict = {}
    if name in ("SetFlag", "DestroyFlag", "DestroyBuilding", "NotifyAlliesOfLocation", "SendSoldiersHome",
                "OrderNewSoldiers"):
        a["pt"] = s.point()
    elif name == "BuildRoad":
        a["pt"] = s.point()
        a["boat"] = s.boolean()
        n = s.u32()
        a["route"] = [_name(DIRECTIONS, s.u8()) for _ in range(n)]
    elif name in ("DestroyRoad", "UpgradeRoad"):
        a["pt"] = s.point()
        a["dir"] = _name(DIRECTIONS, s.u8())
    elif name == "ChangeDistribution":
        a["data"] = list(s.raw(NUM_DISTRIBUTIONS if gc_version >= 2 else NUM_DISTRIBUTIONS - 3 - (3 if gc_version < 1 else 0)))
    elif name == "ChangeBuildOrder":
        a["custom"] = s.boolean()
        n = NUM_BUILD_ORDER if gc_version >= 2 else NUM_BUILD_ORDER - (3 if gc_version >= 1 else 6)
        a["order"] = [_name(BUILDING_TYPES, s.u8()) for _ in range(n)]
    elif name == "SetBuildingsite":
        a["pt"] = s.point()
        a["building"] = _name(BUILDING_TYPES, s.u8())
    elif name == "SetTroopLimit":
        a["pt"] = s.point()
        a["rank"] = s.u8()
        a["count"] = s.u32()
    elif name == "ChangeTransport":
        a["data"] = list(s.raw(NUM_TRANSPORT_ORDERS if gc_version >= 2 else NUM_TRANSPORT_ORDERS - 1))
    elif name == "ChangeMilitary":
        a["data"] = list(s.raw(NUM_MILITARY_SETTINGS))
    elif name == "ChangeTools":
        a["data"] = list(s.raw(len(TOOLS)))
        a["orders"] = [s.i8() for _ in range(len(TOOLS))]
    elif name == "CallSpecialist":
        a["pt"] = s.point()
        a["job"] = _name(JOBS, s.u8())
    elif name in ("Attack", "SeaAttack"):
        a["pt"] = s.point()
        a["soldiers"] = s.u32()
        a["strong"] = s.boolean()
    elif name in ("SetCoinsAllowed", "SetArmorAllowed", "SetProductionEnabled"):
        a["pt"] = s.point()
        a["enabled"] = s.boolean()
    elif name == "SetInventorySetting":
        a["pt"] = s.point()
        is_job = s.boolean()
        a["what"] = _name(JOBS, s.u8()) if is_job else _name(GOODS, s.u8())
        a["is_job"] = is_job
        a["state"] = s.u8()
    elif name == "SetAllInventorySettings":
        a["pt"] = s.point()
        is_job = s.boolean()
        a["is_job"] = is_job
        n = (NUM_JOBS if is_job else NUM_GOODS)[min(gc_version, 2)]
        a["states"] = list(s.raw(n))
    elif name == "ChangeReserve":
        a["pt"] = s.point()
        a["rank"] = s.u8()
        a["count"] = s.u32()
    elif name in ("CheatArmageddon", "Surrender", "DestroyAll"):
        pass
    elif name == "SuggestPact":
        a["target"] = s.u8()
        a["pact"] = _name(PACT_TYPES, s.u8())
        a["duration"] = s.u32()
    elif name == "AcceptPact":
        a["id"] = s.u32()
        a["pact"] = _name(PACT_TYPES, s.u8())
        a["from"] = s.u8()
    elif name == "CancelPact":
        a["pact"] = _name(PACT_TYPES, s.u8())
        a["other"] = s.u8()
    elif name == "SetShipyardMode":
        a["pt"] = s.point()
        a["ships"] = s.boolean()
    elif name == "SetTempleProductionMode":
        a["pt"] = s.point()
        a["mode"] = s.u8()
    elif name in ("StartStopExpedition", "StartStopExplorationExpedition"):
        a["pt"] = s.point()
        a["start"] = s.boolean()
    elif name == "ExpeditionCommand":
        a["action"] = s.u8()
        a["ship"] = s.u32()
    elif name == "Trade":
        a["pt"] = s.point()
        is_job = s.boolean()
        a["what"] = _name(JOBS, s.u8()) if is_job else _name(GOODS, s.u8())
        a["count"] = s.u32()
    else:
        raise ValueError(f"unknown game command type {t}")
    return Command(0, 0, name, a)


def _parse_players(blk: Ser, minor: int):
    n = blk.u8()
    players = []
    for i in range(n):
        state = _name(PLAYER_STATES, blk.u8())
        p = Player(i, state)
        if state in ("Occupied", "AI"):
            if state == "AI":
                p.ai_type = _name(AI_TYPES, blk.u8())
                p.ai_level = _name(AI_LEVELS, blk.u8())
            p.name = blk.long_string()
            if minor >= 1:
                blk.u32()  # portrait
            p.nation = _name(NATIONS, blk.u8())
            p.color = blk.u32()
            # Team enum: None, Random, Team1..Team4, Random1To2.. (workaround as in SavedFile::ReadPlayerData)
            team = blk.u8()
            if team > 5:
                team -= 3
            elif team == 1:
                team = 2
            p.team = max(0, team - 1)  # 0 = no team, 1..4 = Team1..Team4
        players.append(p)
    return players


def load_replay(path: str) -> Replay:
    data = open(path, "rb").read()
    r = Reader(data)
    sig = r.raw(7)
    if sig != b"RTTRRP2":
        raise ValueError("not an RTTR replay (signature %r)" % sig)
    major, minor = r.u8(), r.u8()
    revision = r.raw(8).decode("ascii", "replace")
    t = r.u64()
    try:
        save_time = datetime.fromtimestamp(t, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        save_time = None
    map_name = r.short_string()
    names = [r.short_string() for _ in range(r.u32())]
    map_type = ["OldMap", "Savegame"][r.u8()]
    sub_version = r.u8()
    gc_version = r.u8() if sub_version >= 1 else 0
    if map_type == "Savegame":
        if r.raw(6) != b"RTTRSV":
            raise ValueError("embedded savegame header missing")
        r.raw(2)  # savegame major/minor
    last_gf = r.u32()
    compressed = r.u8() != 0
    if compressed:
        usize = r.u32()
        csize = r.u32()
        if usize > MAX_BODY:
            raise ValueError("replay too large")
        body = bz2.BZ2Decompressor().decompress(r.raw(csize), usize + 1)
        if len(body) != usize:
            raise ValueError("decompressed size mismatch")
        r = Reader(body)

    players = _parse_players(r.block(), minor)
    ggs = r.block()  # GlobalGameSettings: speed, objective, start wares, locked teams, exploration, team view, random start
    random_start = bool(ggs.raw(7)[6]) if len(ggs.d) >= 7 else None
    seed = r.u32()
    map_path = r.long_string()
    start_gf, map_data = 0, None
    if map_type == "OldMap":
        usize = r.u32()
        map_data = (usize, r.raw(r.u32()))
        r.u32()
        r.raw(r.u32())
    else:
        # Embedded savegame: header + ext header + players + ggs + game data
        if r.raw(6) != b"RTTRSV":
            raise ValueError("embedded savegame missing")
        r.raw(2)
        r.raw(8)  # revision
        r.u64()  # save time
        r.short_string()
        for _ in range(r.u32()):
            r.short_string()
        start_gf = r.u32()
        r.block()  # players
        r.block()  # ggs
        flag = r.u32()
        if flag == 1:
            r.u32()
            r.raw(r.u32())
        else:
            r.raw(flag)

    commands, chats, errors = [], [], []
    checksums: dict = {}
    while not r.eof():
        try:
            gf = r.u32()
            ctype = r.u8() - (1 if sub_version == 0 else 0)
        except EOFError:
            break
        if ctype == 0:  # Chat
            pl = r.u8()
            dest = _name(CHAT_DEST, r.u8())
            chats.append(Chat(gf, pl, dest, r.long_string()))
        elif ctype == 1:  # Game
            blk = r.block()
            try:
                pl = blk.u8()
                rand_cs = blk.u32()
                blk.raw(16)  # remaining AsyncChecksum fields
                checksums.setdefault(pl, []).append((gf, rand_cs))
                for _ in range(blk.u32()):
                    c = _parse_gc(blk, gc_version, GC_TYPES if major >= 8 else GC_TYPES_V7)
                    c.gf, c.player = gf, pl
                    commands.append(c)
            except (EOFError, ValueError) as e:
                errors.append((gf, str(e)))
        else:
            errors.append((gf, f"invalid command type {ctype} - stopping"))
            break

    return Replay(path, f"{major}.{minor}", revision, save_time, map_name, names, map_type, last_gf,
                  start_gf, players, seed, map_path, commands, chats, checksums, errors, map_data, random_start)


if __name__ == "__main__":
    rp = load_replay(sys.argv[1])
    print(f"Map {rp.map_name} ({rp.map_type}), v{rp.version} rev {rp.revision}")
    print(f"GF {rp.start_gf} .. {rp.last_gf}  ({rp.gf_to_min(rp.last_gf - rp.start_gf):.1f} min)")
    for p in rp.players:
        if p.used:
            print(f"  P{p.slot}: {p.name:25} {p.state:8} {p.nation:10} team {p.team} {p.ai_type or ''} {p.ai_level or ''}")
    from collections import Counter
    print(f"{len(rp.commands)} commands, {len(rp.chats)} chats, {len(rp.parse_errors)} errors")
    print(Counter((c.player, c.type) for c in rp.commands).most_common(20))
