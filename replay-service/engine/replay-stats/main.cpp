// Copyright (C) 2005 - 2026 Settlers Freaks (sf-team at siedler25.org)
//
// SPDX-License-Identifier: GPL-2.0-or-later

/// replay-stats: plays an RTTR replay without UI and dumps per-player statistics over time,
/// the map geography and territory snapshots as JSON (for replay-analyzer).
///
/// Mirrors GameClient::StartReplay / StartGame / ExecuteGameFrame_Replay so the simulation stays in sync.
/// The recorded async checksums are verified; mismatches are reported in the output.

#include "compat.h"
#include "EventManager.h"
#include "Game.h"
#include "GamePlayer.h"
#include "GlobalGameSettings.h"
#include "ILocalGameState.h"
#include "PlayerInfo.h"
#include "Replay.h"
#include "RttrConfig.h"
#include "Savegame.h"
#include "SerializedGameData.h"
#include "Ware.h"
#include "nodeObjs/noAnimal.h"
#include "nodeObjs/noGranite.h"
#include "nodeObjs/noTree.h"
#include "buildings/noBaseBuilding.h"
#include "nodeObjs/noRoadNode.h"
#include "buildings/nobUsual.h"
#include "buildings/nobMilitary.h"
#include "buildings/nobBaseWarehouse.h"
#include "buildings/noBuildingSite.h"
#include "figures/nofBuildingWorker.h"
#include "RoadSegment.h"
#include "nodeObjs/noFlag.h"
#include "gameData/BuildingProperties.h"
#include "network/PlayerGameCommands.h"
#include "nodeObjs/noBase.h"
#include "random/Random.h"
#include "world/GameWorld.h"
#include "world/MapLoader.h"
#include "gameTypes/MapInfo.h"
#include "RttrForeachPt.h"
#include "gameData/TerrainDesc.h"
#include "s25util/Log.h"
#include "s25util/Serializer.h"
#include "s25util/tmpFile.h"
#include <boost/filesystem.hpp>
#include <boost/nowide/args.hpp>
#include <boost/nowide/filesystem.hpp>
#include <boost/nowide/fstream.hpp>
#include <boost/nowide/iostream.hpp>
#include <array>
#include <chrono>
#include <map>
#include <unordered_map>
#include <unordered_set>
#include <limits>
#include <iomanip>
#include <sstream>
#include <string>
#include <vector>

namespace bfs = boost::filesystem;
namespace bnw = boost::nowide;

namespace {

struct LocalState : ILocalGameState
{
    unsigned playerId = 0;
    unsigned GetPlayerId() const override { return playerId; }
    bool IsHost() const override { return true; }
    std::string FormatGFTime(unsigned) const override { return ""; }
    void SystemChat(const std::string&) override {}
};

std::string base64(const std::vector<uint8_t>& in)
{
    static const char* tbl = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string out;
    out.reserve((in.size() + 2) / 3 * 4);
    size_t i = 0;
    for(; i + 2 < in.size(); i += 3)
    {
        const unsigned v = (in[i] << 16) | (in[i + 1] << 8) | in[i + 2];
        out += tbl[(v >> 18) & 63];
        out += tbl[(v >> 12) & 63];
        out += tbl[(v >> 6) & 63];
        out += tbl[v & 63];
    }
    if(i < in.size())
    {
        unsigned v = in[i] << 16;
        if(i + 1 < in.size())
            v |= in[i + 1] << 8;
        out += tbl[(v >> 18) & 63];
        out += tbl[(v >> 12) & 63];
        out += (i + 1 < in.size()) ? tbl[(v >> 6) & 63] : '=';
        out += '=';
    }
    return out;
}

std::string jsonStr(const std::string& s)
{
    std::ostringstream o;
    o << '"';
    for(const unsigned char c : s)
    {
        if(c == '"' || c == '\\')
            o << '\\' << c;
        else if(c < 0x20)
            o << "\\u" << std::hex << std::setw(4) << std::setfill('0') << unsigned(c) << std::dec;
        else
            o << c;
    }
    o << '"';
    return o.str();
}

template<class Range>
void writeArray(std::ostream& os, const Range& r)
{
    os << '[';
    bool first = true;
    for(const auto v : r)
    {
        if(!first)
            os << ',';
        os << static_cast<long long>(v);
        first = false;
    }
    os << ']';
}

std::vector<uint8_t> ownerGrid(const GameWorld& world)
{
    std::vector<uint8_t> grid;
    grid.reserve(world.GetWidth() * world.GetHeight());
    RTTR_FOREACH_PT(MapPoint, world.GetSize())
        grid.push_back(world.GetNode(pt).owner);
    return grid;
}

void writeGeography(std::ostream& os, const GameWorld& world)
{
    const auto& desc = world.GetDescription();
    std::vector<uint8_t> t1, t2, alt, obj;
    RTTR_FOREACH_PT(MapPoint, world.GetSize())
    {
        const MapNode& n = world.GetNode(pt);
        t1.push_back(static_cast<uint8_t>(n.t1.value));
        t2.push_back(static_cast<uint8_t>(n.t2.value));
        alt.push_back(n.altitude);
        uint8_t o = 0;
        if(n.obj)
        {
            switch(n.obj->GetType())
            {
                case NodalObjectType::Tree: o = 1; break;
                case NodalObjectType::Granite: o = 2; break;
                case NodalObjectType::Object:
                case NodalObjectType::Environment: o = 3; break;
                default: break;
            }
        }
        obj.push_back(o);
    }
    os << "\"geography\":{\"terrains\":[";
    for(unsigned i = 0; i < desc.terrain.size(); i++)
    {
        const TerrainDesc& t = desc.terrain.get(DescIdx<TerrainDesc>(i));
        if(i)
            os << ',';
        std::ostringstream c;
        c << '#' << std::hex << std::setw(6) << std::setfill('0') << (t.minimapColor & 0xFFFFFF);
        os << "{\"name\":" << jsonStr(t.name) << ",\"color\":\"" << c.str()
           << "\",\"kind\":" << static_cast<unsigned>(t.kind) << '}';
    }
    os << "],\"t1\":\"" << base64(t1) << "\",\"t2\":\"" << base64(t2) << "\",\"altitude\":\"" << base64(alt)
       << "\",\"objects\":\"" << base64(obj) << "\"}";
}

} // namespace

// ---------------------------------------------------------------------------------------------------------------
// Logistics: follows every ware from its first appearance until it leaves the player's ware list (delivered,
// consumed or lost) and counts flags with many waiting wares ("jams").
namespace {
constexpr unsigned JAM_WARES = 6;      // a flag with at least this many waiting wares counts as jammed
constexpr unsigned JAM_CLEAR_WARES = 3; // ... until it drops to this many again
constexpr unsigned NUM_DIST_BUCKETS = 5;
unsigned distBucket(unsigned d)
{
    return d <= 5 ? 0 : d <= 10 ? 1 : d <= 20 ? 2 : d <= 35 ? 3 : 4;
}
struct TripState
{
    unsigned seenPoll = 0;
    unsigned char player = 0;
    MapPoint origin = MapPoint::Invalid(), goal = MapPoint::Invalid();
    unsigned wh = 0, flag = 0, carry = 0, other = 0; // GF spent in each state
};
struct JamState
{
    unsigned seenPoll = 0;
};
struct JamWindow
{
    MapPoint pos;
    unsigned char player = 0;
    unsigned gf = 0, maxWares = 0;
};
struct PlayerLogistics
{
    unsigned atFlag = 0, carried = 0, inWarehouse = 0, other = 0, jamNow = 0, fullNow = 0; // current state
    unsigned jamEvents = 0, jamGF = 0;                                                     // since last sample
    // per distance bucket: trips, total GF, GF waiting at flags, GF waiting in warehouse, sum of distances
    std::array<std::array<uint64_t, 5>, NUM_DIST_BUCKETS> trips{};
};
struct Logistics
{
    unsigned pollGF;
    unsigned pollIdx = 0;
    std::unordered_map<unsigned, TripState> trips;
    std::unordered_map<unsigned, JamState> jams;
    std::unordered_map<unsigned, JamWindow> window;
    std::vector<PlayerLogistics> players;

    void poll(const GameWorld& world)
    {
        ++pollIdx;
        for(auto& p : players)
            p.atFlag = p.carried = p.inWarehouse = p.other = p.jamNow = p.fullNow = 0;
        struct FlagCount
        {
            const noRoadNode* node;
            unsigned char player;
            unsigned n;
        };
        std::unordered_map<unsigned, FlagCount> flags;
        for(unsigned i = 0; i < world.GetNumPlayers(); ++i)
        {
            const GamePlayer& gp = world.GetPlayer(i);
            if(!gp.isUsed())
                continue;
            PlayerLogistics& pl = players[i];
            for(const Ware* w : gp.GetWareList())
            {
                auto it = trips.find(w->GetObjId());
                if(it == trips.end())
                {
                    it = trips.emplace(w->GetObjId(), TripState()).first;
                    it->second.player = static_cast<unsigned char>(i);
                    if(const noRoadNode* loc = w->GetLocation())
                        it->second.origin = loc->GetPos();
                }
                TripState& t = it->second;
                t.seenPoll = pollIdx;
                if(const noBaseBuilding* goal = w->GetGoal())
                    t.goal = goal->GetPos();
                if(w->IsWaitingAtFlag())
                {
                    t.flag += pollGF;
                    pl.atFlag++;
                    if(const noRoadNode* loc = w->GetLocation())
                    {
                        auto& fc = flags[loc->GetObjId()];
                        fc.node = loc;
                        fc.player = static_cast<unsigned char>(i);
                        fc.n++;
                    }
                } else if(compat::isCarried(*w, 0))
                {
                    t.carry += pollGF;
                    pl.carried++;
                } else if(w->IsWaitingInWarehouse())
                {
                    t.wh += pollGF;
                    pl.inWarehouse++;
                } else
                {
                    t.other += pollGF;
                    pl.other++;
                }
            }
        }
        // Wares no longer registered: trip finished
        for(auto it = trips.begin(); it != trips.end();)
        {
            const TripState& t = it->second;
            if(t.seenPoll == pollIdx)
            {
                ++it;
                continue;
            }
            const unsigned total = t.wh + t.flag + t.carry + t.other;
            if(t.origin.isValid() && t.goal.isValid() && total > 0)
            {
                const unsigned d = world.CalcDistance(t.origin, t.goal);
                auto& b = players[t.player].trips[distBucket(d)];
                b[0]++;
                b[1] += total;
                b[2] += t.flag;
                b[3] += t.wh;
                b[4] += d;
            }
            it = trips.erase(it);
        }
        // Jams
        for(const auto& [id, fc] : flags)
        {
            PlayerLogistics& pl = players[fc.player];
            if(fc.n >= JAM_WARES)
            {
                pl.jamNow++;
                if(fc.n >= 8)
                    pl.fullNow++;
                pl.jamGF += pollGF;
                JamWindow& w = window[id];
                w.pos = fc.node->GetPos();
                w.player = fc.player;
                w.gf += pollGF;
                w.maxWares = std::max(w.maxWares, fc.n);
            }
            auto jt = jams.find(id);
            if(jt == jams.end())
            {
                if(fc.n >= JAM_WARES)
                {
                    jams[id].seenPoll = pollIdx;
                    pl.jamEvents++;
                }
            } else if(fc.n <= JAM_CLEAR_WARES)
                jams.erase(jt);
            else
                jt->second.seenPoll = pollIdx;
        }
        for(auto it = jams.begin(); it != jams.end();)
            it = (it->second.seenPoll == pollIdx) ? std::next(it) : jams.erase(it);
    }
};
} // namespace

// ---------------------------------------------------------------------------------------------------------------
// Resource potential inside each player's territory (what the player could actually use)
namespace {
constexpr unsigned NUM_RES_FIELDS = 22;
// 0 small, 1 medium, 2 large, 3 harbour, 4 mine, 5 flag-only building spots, 6 grown trees, 7 young trees,
// 8 granite piles, 9 granite stones (sum of pile sizes), 10 fish, 11 huntable animals, 12 coal, 13 iron ore,
// 14 gold, 15 granite in mountains, 16 water, 17 visible nodes, 18 explored nodes, 19 own nodes,
// 20 border nodes (own node next to a node that is not ours), 21 of those next to another player's land
std::vector<std::array<unsigned, NUM_RES_FIELDS>> calcResources(const GameWorld& world)
{
    const unsigned numPlayers = world.GetNumPlayers();
    std::vector<std::array<unsigned, NUM_RES_FIELDS>> res(numPlayers);
    for(auto& r : res)
        r.fill(0);
    RTTR_FOREACH_PT(MapPoint, world.GetSize())
    {
        const MapNode& node = world.GetNode(pt);
        for(unsigned p = 0; p < numPlayers; ++p)
        {
            if(node.fow[p].visibility == Visibility::Visible)
                res[p][17]++;
            if(node.fow[p].visibility != Visibility::Invisible)
                res[p][18]++;
        }
        if(!node.owner || node.owner > numPlayers)
            continue;
        const unsigned p = node.owner - 1u;
        auto& r = res[p];
        r[19]++;
        bool border = false, contact = false;
        for(const MapPoint nb : world.GetNeighbours(pt))
        {
            const unsigned char o = world.GetNode(nb).owner;
            if(o != node.owner)
            {
                border = true;
                if(o)
                    contact = true;
            }
        }
        if(border)
            r[20]++;
        if(contact)
            r[21]++;
        switch(world.GetBQ(pt, static_cast<unsigned char>(p)))
        {
            case BuildingQuality::Hut: r[0]++; break;
            case BuildingQuality::House: r[1]++; break;
            case BuildingQuality::Castle: r[2]++; break;
            case BuildingQuality::Harbor: r[3]++; break;
            case BuildingQuality::Mine: r[4]++; break;
            case BuildingQuality::Flag: r[5]++; break;
            default: break;
        }
        if(node.obj)
        {
            const GO_Type got = node.obj->GetGOT();
            if(got == GO_Type::Tree)
            {
                const auto* tree = static_cast<const noTree*>(node.obj);
                if(tree->ProducesWood())
                    r[tree->IsFullyGrown() ? 6 : 7]++;
            } else if(got == GO_Type::Granite)
            {
                r[8]++;
                r[9] += static_cast<const noGranite*>(node.obj)->GetSize() + 1u;
            }
        }
        const Resource rs = node.resources;
        if(rs.getAmount())
        {
            switch(rs.getType())
            {
                case ResourceType::Fish: r[10] += rs.getAmount(); break;
                case ResourceType::Coal: r[12] += rs.getAmount(); break;
                case ResourceType::Iron: r[13] += rs.getAmount(); break;
                case ResourceType::Gold: r[14] += rs.getAmount(); break;
                case ResourceType::Granite: r[15] += rs.getAmount(); break;
                case ResourceType::Water: r[16] += rs.getAmount(); break;
                default: break;
            }
        }
        for(const noBase& fig : world.GetFigures(pt))
        {
            if(fig.GetGOT() == GO_Type::Animal && static_cast<const noAnimal&>(fig).CanHunted())
                r[11]++;
        }
    }
    return res;
}
} // namespace

// ---------------------------------------------------------------------------------------------------------------
// Why buildings stand still, military state, construction, road network and warehouse coverage
namespace {
// idle categories: 0 working, 1 waiting for wares, 2 production stopped, 3 out of resources, 4 flag full, 5 no worker
constexpr unsigned NUM_IDLE = 6;
struct SiteInfo
{
    unsigned firstGF;
    BuildingType type;
    MapPoint pos;
    unsigned char player;
};
struct PlayerExtra
{
    std::map<unsigned, std::array<unsigned, NUM_IDLE>> idle; // building type -> building-polls per category
    unsigned gained = 0, lostCaptured = 0, lostGone = 0;     // military buildings since last sample
    unsigned finished = 0, buildGF = 0, cancelled = 0, usualLost = 0;
};
struct Extra
{
    std::vector<PlayerExtra> players;
    std::unordered_map<unsigned, unsigned char> milOwner;
    std::unordered_map<unsigned, SiteInfo> sites;
    std::unordered_map<unsigned, unsigned char> usual;

    void pollIdle(const GameWorld& world)
    {
        for(unsigned i = 0; i < world.GetNumPlayers(); ++i)
        {
            const GamePlayer& gp = world.GetPlayer(i);
            if(!gp.isUsed())
                continue;
            for(const auto bt : helpers::enumRange<BuildingType>())
            {
                if(!BuildingProperties::IsValid(bt) || BuildingProperties::IsMilitary(bt)
                   || bt == BuildingType::Headquarters || bt == BuildingType::Storehouse
                   || bt == BuildingType::HarborBuilding)
                    continue;
                const auto& blds = gp.GetBuildingRegister().GetBuildings(bt);
                if(blds.empty())
                    continue;
                auto& row = players[i].idle[static_cast<unsigned>(bt)];
                for(const nobUsual* b : blds)
                {
                    unsigned cat = 0;
                    if(!b->HasWorker())
                        cat = 5;
                    else if(b->IsProductionDisabled())
                        cat = 2;
                    else if(b->IsOutOfResources())
                        cat = 3;
                    else
                    {
                        const auto st = b->GetWorker()->GetState();
                        if(st == nofBuildingWorker::State::WaitingForWaresOrProductionStopped)
                            cat = 1;
                        else if(st == nofBuildingWorker::State::WaitForWareSpace)
                            cat = 4;
                    }
                    row[cat]++;
                }
            }
        }
    }

    // Called once per sample, before writing
    void track(const GameWorld& world, unsigned gf)
    {
        std::unordered_map<unsigned, unsigned char> mil, usualNow;
        std::unordered_map<unsigned, SiteInfo> sitesNow;
        for(unsigned i = 0; i < world.GetNumPlayers(); ++i)
        {
            const GamePlayer& gp = world.GetPlayer(i);
            if(!gp.isUsed())
                continue;
            const BuildingRegister& reg = gp.GetBuildingRegister();
            for(const nobMilitary* m : reg.GetMilitaryBuildings())
                mil[m->GetObjId()] = static_cast<unsigned char>(i);
            for(const noBuildingSite* bs : reg.GetBuildingSites())
            {
                auto it = sites.find(bs->GetObjId());
                sitesNow[bs->GetObjId()] = it != sites.end() ? it->second :
                                                               SiteInfo{gf, bs->GetBuildingType(), bs->GetPos(),
                                                                        static_cast<unsigned char>(i)};
            }
            for(const auto bt : helpers::enumRange<BuildingType>())
            {
                if(!BuildingProperties::IsValid(bt) || BuildingProperties::IsMilitary(bt)
                   || bt == BuildingType::Headquarters || bt == BuildingType::Storehouse
                   || bt == BuildingType::HarborBuilding)
                    continue;
                for(const nobUsual* b : reg.GetBuildings(bt))
                    usualNow[b->GetObjId()] = static_cast<unsigned char>(i);
            }
        }
        for(const auto& [id, owner] : mil)
        {
            auto it = milOwner.find(id);
            if(it != milOwner.end() && it->second != owner)
            {
                players[owner].gained++;
                players[it->second].lostCaptured++;
            }
        }
        for(const auto& [id, owner] : milOwner)
            if(!mil.count(id))
                players[owner].lostGone++;
        for(const auto& [id, si] : sites)
        {
            if(sitesNow.count(id))
                continue;
            const noBase* obj = world.GetNode(si.pos).obj;
            const auto* bld = dynamic_cast<const noBaseBuilding*>(obj);
            if(bld && bld->GetGOT() != GO_Type::Buildingsite && bld->GetBuildingType() == si.type
               && bld->GetPlayer() == si.player)
            {
                players[si.player].finished++;
                players[si.player].buildGF += gf - si.firstGF;
            } else
                players[si.player].cancelled++;
        }
        for(const auto& [id, owner] : usual)
            if(!usualNow.count(id))
                players[owner].usualLost++;
        milOwner.swap(mil);
        sites.swap(sitesNow);
        usual.swap(usualNow);
    }

    static void writeMil(std::ostream& os, const GamePlayer& gp, PlayerExtra& pe)
    {
        // [buildings, troops, near-border buildings, troops near border, troops mid, troops far/harbor, gained,
        //  lost by capture, lost otherwise]
        unsigned nB = 0, troops = 0, nearB = 0, nearT = 0, midT = 0, farT = 0;
        for(const nobMilitary* m : gp.GetBuildingRegister().GetMilitaryBuildings())
        {
            nB++;
            const unsigned t = m->GetNumTroops();
            troops += t;
            switch(m->GetFrontierDistance())
            {
                case FrontierDistance::Near:
                    nearB++;
                    nearT += t;
                    break;
                case FrontierDistance::Mid: midT += t; break;
                default: farT += t; break;
            }
        }
        os << ",\"mil\":[" << nB << ',' << troops << ',' << nearB << ',' << nearT << ',' << midT << ',' << farT << ','
           << pe.gained << ',' << pe.lostCaptured << ',' << pe.lostGone << ']';
        pe.gained = pe.lostCaptured = pe.lostGone = 0;
        os << ",\"con\":[" << gp.GetBuildingRegister().GetBuildingSites().size() << ',' << pe.finished << ','
           << pe.buildGF << ',' << pe.cancelled << ',' << pe.usualLost << ']';
        pe.finished = pe.buildGF = pe.cancelled = pe.usualLost = 0;
        os << ",\"idle\":[";
        bool first = true;
        for(const auto& [bt, row] : pe.idle)
        {
            os << (first ? "[" : ",[") << bt;
            for(const unsigned v : row)
                os << ',' << v;
            os << ']';
            first = false;
        }
        os << ']';
        pe.idle.clear();
    }

    static void writeNet(std::ostream& os, const GameWorld& world, const GamePlayer& gp)
    {
        // [road segments, road length, sum of air-line lengths, donkey roads, boat roads, flags]
        unsigned n = 0, len = 0, air = 0, donkey = 0, boat = 0;
        std::unordered_set<unsigned> flags;
        for(const RoadSegment* rs : gp.GetRoads())
        {
            // building connections (flag -> building) are not part of the network
            if(rs->GetF2()->GetGOT() != GO_Type::Flag)
                continue;
            n++;
            len += rs->GetLength();
            air += world.CalcDistance(rs->GetF1()->GetPos(), rs->GetF2()->GetPos());
            if(rs->GetRoadType() == RoadType::Donkey)
                donkey++;
            else if(rs->GetRoadType() == RoadType::Water)
                boat++;
            flags.insert(rs->GetF1()->GetObjId());
            flags.insert(rs->GetF2()->GetObjId());
        }
        os << ",\"net\":[" << n << ',' << len << ',' << air << ',' << donkey << ',' << boat << ',' << flags.size()
           << ']';
    }

    static void writeCoverage(std::ostream& os, const GameWorld& world, const GamePlayer& gp)
    {
        // [warehouses, mean distance building -> nearest warehouse (x10), max distance, buildings]
        const auto& whs = gp.GetBuildingRegister().GetStorehouses();
        unsigned nb = 0, maxD = 0;
        uint64_t sum = 0;
        for(const auto bt : helpers::enumRange<BuildingType>())
        {
            if(!BuildingProperties::IsValid(bt) || BuildingProperties::IsMilitary(bt)
               || bt == BuildingType::Headquarters || bt == BuildingType::Storehouse
               || bt == BuildingType::HarborBuilding)
                continue;
            for(const nobUsual* b : gp.GetBuildingRegister().GetBuildings(bt))
            {
                unsigned best = std::numeric_limits<unsigned>::max();
                for(const nobBaseWarehouse* w : whs)
                    best = std::min(best, world.CalcDistance(b->GetPos(), w->GetPos()));
                if(best == std::numeric_limits<unsigned>::max())
                    continue;
                nb++;
                sum += best;
                maxD = std::max(maxD, best);
            }
        }
        os << ",\"cov\":[" << whs.size() << ',' << (nb ? sum * 10 / nb : 0) << ',' << maxD << ',' << nb << ']';
    }
};
} // namespace

int main(int argc, char** argv)
{
    bnw::nowide_filesystem();
    bnw::args _(argc, argv);
    if(argc < 3)
    {
        bnw::cerr << "Usage: replay-stats <replay.rpl> <out.json> [sampleGF=600] [territoryGF=6000]\n";
        return 1;
    }
    const bfs::path replayPath = argv[1];
    const bfs::path outPath = argv[2];
    const unsigned sampleGF = argc > 3 ? std::stoul(argv[3]) : 600;
    const unsigned territoryGF = argc > 4 ? std::stoul(argv[4]) : 6000;
    const unsigned debugFromGF = argc > 5 ? std::stoul(argv[5]) : std::numeric_limits<unsigned>::max();

    try
    {
        RTTRCONFIG.Init();
        LOG.setLogFilepath(bfs::temp_directory_path());

        Replay replay;
        MapInfo mapinfo;
        if(!replay.LoadHeader(replayPath) || !replay.LoadGameData(mapinfo))
            throw std::runtime_error("Invalid replay: " + replay.GetLastErrorMsg());

        // Same as GameClient::StartReplay
        std::vector<PlayerInfo> players;
        for(unsigned i = 0; i < replay.GetNumPlayers(); ++i)
            players.emplace_back(replay.GetPlayer(i));

        TmpFile tmpMap(mapinfo.filepath.extension().string());
        TmpFile tmpLua(".lua");
        if(mapinfo.type == MapType::OldMap)
        {
            tmpMap.close();
            if(!mapinfo.mapData.DecompressToFile(tmpMap.filePath))
                throw std::runtime_error("Error decompressing map");
            mapinfo.filepath = tmpMap.filePath;
            if(mapinfo.luaData.uncompressedLength)
            {
                tmpLua.close();
                if(!mapinfo.luaData.DecompressToFile(tmpLua.filePath))
                    throw std::runtime_error("Error decompressing lua");
                mapinfo.luaFilepath = tmpLua.filePath;
            }
        }

        // Same as GameClient::StartGame
        const unsigned minorVersion = compat::minorVersion(replay, 0);
        RANDOM.Init(compat::seed(replay, 0));
#ifdef REPLAY_STATS_AI_RANDOM
        AI::getRandomGenerator().seed(compat::seed(replay, 0));
#endif
        const unsigned startGF = (mapinfo.type == MapType::Savegame) ? mapinfo.savegame->start_gf : 0;
        Game game(replay.ggs, startGF, players);
        GameWorld& world = game.world_;
        LocalState localState;
        // Same as GameClient::StartReplay: watch the first human
        for(unsigned i = 0; i < world.GetNumPlayers(); ++i)
        {
            if(world.GetPlayer(i).ps == PlayerState::Occupied)
            {
                localState.playerId = i;
                break;
            }
        }
        compat::NoInterface noInterface(world);
        world.SetGameInterface(&noInterface);
        struct ResetInterface // also when leaving by an exception: the world is destroyed last
        {
            GameWorld& world;
            ~ResetInterface() { world.SetGameInterface(nullptr); }
        } resetInterface{world};
        if(mapinfo.savegame)
            mapinfo.savegame->sgd.ReadSnapshot(game, localState);
        else
        {
            for(unsigned i = 0; i < world.GetNumPlayers(); ++i)
                world.GetPlayer(i).MakeStartPacts();
            MapLoader loader(world);
            if(!loader.Load(mapinfo.filepath)
               || (!mapinfo.luaFilepath.empty() && !loader.LoadLuaScript(game, localState, mapinfo.luaFilepath)))
                throw std::runtime_error("Could not load map");
            compat::setupResources<MapLoader>(world, minorVersion >= 3, 0);
        }
        compat::setReplayVersion(world, minorVersion, 0);
        world.InitAfterLoad();
        game.Start(!!mapinfo.savegame);

        bnw::ofstream os(outPath);
        if(!os)
            throw std::runtime_error("Cannot write " + outPath.string());
        os << "{\"replay\":" << jsonStr(replayPath.filename().string()) << ",\"start_gf\":" << startGF
           << ",\"last_gf\":" << replay.GetLastGF() << ",\"width\":" << world.GetWidth()
           << ",\"height\":" << world.GetHeight() << ",\"sample_gf\":" << sampleGF
           << ",\"territory_gf\":" << territoryGF << ",\"players\":[";
        for(unsigned i = 0; i < world.GetNumPlayers(); ++i)
        {
            const GamePlayer& p = world.GetPlayer(i);
            os << (i ? "," : "") << "{\"slot\":" << i << ",\"used\":" << (p.isUsed() ? "true" : "false")
               << ",\"name\":" << jsonStr(p.name) << '}';
        }
        os << "],";
        writeGeography(os, world);

        const unsigned pollGF = 20;
        Logistics logi{pollGF};
        logi.players.resize(world.GetNumPlayers());
        Extra extra;
        extra.players.resize(world.GetNumPlayers());
        const unsigned idleGF = 100;
        std::ostringstream samples, territory;
        bool firstSample = true, firstTerr = true;
        const unsigned resGF = 1200;
        auto sample = [&](unsigned gf) {
            const bool withRes = gf % resGF == 0;
            std::vector<std::array<unsigned, NUM_RES_FIELDS>> res;
            if(withRes)
                res = calcResources(world);
            extra.track(world, gf);
            samples << (firstSample ? "" : ",\n") << "{\"gf\":" << gf << ",\"p\":[";
            firstSample = false;
            for(unsigned i = 0; i < world.GetNumPlayers(); ++i)
            {
                const GamePlayer& p = world.GetPlayer(i);
                if(i)
                    samples << ',';
                if(!p.isUsed())
                {
                    samples << "null";
                    continue;
                }
                const auto& st = p.GetStatistic(StatisticTime::T15Minutes);
                std::vector<unsigned> stat, merch;
                for(const auto t : helpers::enumRange<StatisticType>())
                    stat.push_back(st.data[t][st.currentIndex]);
                for(unsigned m = 0; m < NUM_STAT_MERCHANDISE_TYPES; ++m)
                    merch.push_back(st.merchandiseData[m][st.currentIndex]);
                const BuildingCount bc = p.GetBuildingRegister().GetBuildingNums();
                samples << "{\"defeated\":" << (p.IsDefeated() ? 1 : 0) << ",\"stat\":";
                writeArray(samples, stat);
                samples << ",\"merch\":";
                writeArray(samples, merch);
                samples << ",\"goods\":";
                writeArray(samples, p.GetInventory().goods);
                samples << ",\"people\":";
                writeArray(samples, p.GetInventory().people);
                samples << ",\"bld\":";
                writeArray(samples, bc.buildings);
                samples << ",\"sites\":";
                writeArray(samples, bc.buildingSites);
                // Productivity per building type (sum over buildings with a worker and their count)
                std::vector<unsigned> prodSum, prodNum;
                for(const auto bt : helpers::enumRange<BuildingType>())
                {
                    unsigned sum = 0, num = 0;
                    if(BuildingProperties::IsValid(bt) && !BuildingProperties::IsMilitary(bt)
                       && bt != BuildingType::Headquarters && bt != BuildingType::Storehouse
                       && bt != BuildingType::HarborBuilding)
                    {
                        for(const nobUsual* b : p.GetBuildingRegister().GetBuildings(bt))
                        {
                            if(!b->HasWorker())
                                continue;
                            sum += b->GetProductivity();
                            ++num;
                        }
                    }
                    prodSum.push_back(sum);
                    prodNum.push_back(num);
                }
                samples << ",\"psum\":";
                writeArray(samples, prodSum);
                samples << ",\"pnum\":";
                writeArray(samples, prodNum);
                PlayerLogistics& pl = logi.players[i];
                samples << ",\"lg\":[" << pl.atFlag << ',' << pl.carried << ',' << pl.inWarehouse << ',' << pl.other
                        << ',' << pl.jamNow << ',' << pl.fullNow << ',' << pl.jamEvents << ',' << pl.jamGF
                        << "],\"trips\":[";
                for(unsigned b = 0; b < NUM_DIST_BUCKETS; ++b)
                {
                    samples << (b ? ",[" : "[");
                    for(unsigned k = 0; k < 5; ++k)
                        samples << (k ? "," : "") << pl.trips[b][k];
                    samples << ']';
                }
                samples << ']';
                Extra::writeMil(samples, p, extra.players[i]);
                Extra::writeNet(samples, world, p);
                if(withRes)
                {
                    samples << ",\"res\":";
                    writeArray(samples, res[i]);
                    Extra::writeCoverage(samples, world, p);
                }
                pl.jamEvents = pl.jamGF = 0;
                pl.trips = {};
                samples << '}';
            }
            samples << "]}";
        };
        auto snapTerritory = [&](unsigned gf) {
            territory << (firstTerr ? "" : ",\n") << "{\"gf\":" << gf << ",\"owner\":\"" << base64(ownerGrid(world))
                      << "\",\"jams\":[";
            bool firstJam = true;
            for(const auto& [id, w] : logi.window)
            {
                territory << (firstJam ? "" : ",") << '[' << w.pos.x << ',' << w.pos.y << ',' << unsigned(w.player) << ','
                          << w.gf << ',' << w.maxWares << ']';
                firstJam = false;
            }
            territory << "]}";
            logi.window.clear();
            firstTerr = false;
        };
        snapTerritory(startGF);

        // Same as GameClient::ExecuteGameFrame_Replay
        unsigned asyncCount = 0, firstAsyncGF = 0;
        // Attack targets: who really owned the attacked node when the command was executed
        std::ostringstream attacks;
        bool firstAttack = true;
        auto recordAttack = [&](const gc::GameCommand& gc, unsigned gf, unsigned player) {
            Serializer ser;
            gc.Serialize(ser);
            if(ser.GetLength() < 5)
                return;
            const uint8_t* d = ser.GetData();
            const auto type = static_cast<gc::GCType>(d[0]);
            if(type != gc::GCType::Attack && type != gc::GCType::SeaAttack)
                return;
            const MapPoint pt((d[1] << 8) | d[2], (d[3] << 8) | d[4]); // Serializer is big endian
            if(pt.x >= world.GetWidth() || pt.y >= world.GetHeight())
                return;
            const noBase* obj = world.GetNode(pt).obj;
            attacks << (firstAttack ? "" : ",") << '[' << gf << ',' << player << ',' << pt.x << ',' << pt.y << ','
                    << static_cast<unsigned>(world.GetNode(pt).owner) << ','
                    << (obj ? static_cast<unsigned>(obj->GetGOT()) : 0u) << ']';
            firstAttack = false;
        };
        // Trades between allies: what actually left the sender's warehouses (inventory difference around the command)
        std::ostringstream trades;
        bool firstTrade = true;
        auto isTrade = [](const gc::GameCommand& gc, MapPoint& pt) {
            Serializer ser;
            gc.Serialize(ser);
            if(ser.GetLength() < 5 || static_cast<gc::GCType>(ser.GetData()[0]) != gc::GCType::Trade)
                return false;
            const uint8_t* d = ser.GetData();
            pt = MapPoint((d[1] << 8) | d[2], (d[3] << 8) | d[4]);
            return true;
        };
        auto nextGF = compat::readGF(replay, 0);
        const unsigned lastGF = replay.GetLastGF();
        const auto t0 = std::chrono::steady_clock::now();
        while(true)
        {
            const unsigned curGF = game.em_->GetCurrentGF();
            const AsyncChecksum checksum = AsyncChecksum::create(game);
            while(nextGF && *nextGF == curGF)
            {
                if(const auto gcmd = compat::readCommand(replay, 0))
                {
                    for(const gc::GameCommandPtr& gc : gcmd->cmds.gcs)
                    {
                        if(curGF >= debugFromGF)
                        {
                            Serializer dbg;
                            gc->Serialize(dbg);
                            bnw::cerr << "GF " << curGF << " P" << unsigned(gcmd->player) << " GC "
                                      << unsigned(dbg.GetData()[0]) << std::endl;
                        }
                        recordAttack(*gc, curGF, gcmd->player);
                        MapPoint tradePt;
                        if(isTrade(*gc, tradePt) && gcmd->player < world.GetNumPlayers())
                        {
                            const Inventory before = world.GetPlayer(gcmd->player).GetInventory();
                            gc->Execute(world, gcmd->player);
                            const Inventory& after = world.GetPlayer(gcmd->player).GetInventory();
                            const unsigned owner = tradePt.x < world.GetWidth() && tradePt.y < world.GetHeight() ?
                                                     world.GetNode(tradePt).owner :
                                                     0;
                            // [gf, sender, receiver slot + 1 (0 = unknown), is job, index, count]
                            for(const auto gt : helpers::enumRange<GoodType>())
                                if(before.goods[gt] > after.goods[gt])
                                {
                                    trades << (firstTrade ? "" : ",") << '[' << curGF << ',' << unsigned(gcmd->player) << ','
                                           << owner << ",0," << static_cast<unsigned>(gt) << ','
                                           << before.goods[gt] - after.goods[gt] << ']';
                                    firstTrade = false;
                                }
                            for(const auto job : helpers::enumRange<Job>())
                                if(before.people[job] > after.people[job] && job != Job::Helper && job != Job::PackDonkey)
                                {
                                    trades << (firstTrade ? "" : ",") << '[' << curGF << ',' << unsigned(gcmd->player) << ','
                                           << owner << ",1," << static_cast<unsigned>(job) << ','
                                           << before.people[job] - after.people[job] << ']';
                                    firstTrade = false;
                                }
                        } else
                            gc->Execute(world, gcmd->player);
                    }
                    const AsyncChecksum& msgChecksum = gcmd->cmds.checksum;
                    if(msgChecksum.randChecksum != 0 && msgChecksum != checksum)
                    {
                        if(asyncCount == 0)
                        {
                            firstAsyncGF = curGF;
                            bnw::cerr << "ASYNC at GF " << curGF << " (rand " << msgChecksum.randChecksum << " vs "
                                      << checksum.randChecksum << ", objs " << msgChecksum.objCt << " vs "
                                      << checksum.objCt << ")\n";
                        }
                        asyncCount++;
                    }
                }
                nextGF = compat::readGF(replay, 0);
            }
            if(curGF >= debugFromGF)
                bnw::cerr << "RunGF " << curGF << std::endl;
            game.RunGF();
            if(curGF >= debugFromGF)
                bnw::cerr << "sample/terr " << curGF << std::endl;
            const unsigned gf = game.em_->GetCurrentGF();
            if(gf % pollGF == 0)
                logi.poll(world);
            if(gf % idleGF == 0)
                extra.pollIdle(world);
            if(gf % sampleGF == 0)
                sample(gf);
            if(gf % territoryGF == 0)
                snapTerritory(gf);
            if(curGF % 12000 == 0)
            {
                const auto secs =
                  std::chrono::duration_cast<std::chrono::seconds>(std::chrono::steady_clock::now() - t0).count();
                bnw::cout << "GF " << curGF << " / " << lastGF << " (" << secs << " s)" << std::endl;
            }
            if(curGF >= lastGF)
                break;
        }
        snapTerritory(game.em_->GetCurrentGF());

        os << ",\"async_count\":" << asyncCount << ",\"first_async_gf\":" << firstAsyncGF;
        os << ",\"attacks\":[" << attacks.str() << "]";
        os << ",\"trades\":[" << trades.str() << "]";
        os << ",\"samples\":[\n" << samples.str() << "],\"territory\":[\n" << territory.str() << "]}\n";
        bnw::cout << "Done: " << outPath << " (async frames: " << asyncCount << ")" << std::endl;
        return asyncCount ? 2 : 0;
    } catch(const std::exception& e)
    {
        bnw::cerr << "Error: " << e.what() << std::endl;
        return 1;
    }
}
