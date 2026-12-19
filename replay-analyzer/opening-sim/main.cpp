// Copyright (C) 2005 - 2026 Settlers Freaks (sf-team at siedler25.org)
//
// SPDX-License-Identifier: GPL-2.0-or-later

/// opening-sim: plays a scripted opening (build order) for one player on the map and start position of a replay,
/// without UI, and records the economy every 30 s as JSON.
///
/// The game is set up exactly like the replay (map, seed, settings, players), but none of the recorded commands
/// are executed: all other players stay idle. The controlled player places the buildings of the build order one
/// after another at the pace of a human player (actions per minute), choosing the spot by simple rules
/// (trees for woodcutters, stone for quarries, plant space for foresters, new land for military buildings, ...)
/// and connecting each building to the road network on the shortest free path, with flags every 2 fields.
///
/// Usage: opening-sim <replay.rpl> <slot> <strategy.txt> <minutes> <out.json>
/// strategy.txt (one entry per line, '#' starts a comment):
///   apm <actions per minute>          pace; a building costs 1 action, its road 1, every flag 0.5
///   maxsites <n>                      wait while n or more construction sites are open
///   step <building type index> <count>
///   tools <12 priorities 0-10>        ChangeTools at the start (order of the tool settings window)

#include "EventManager.h"
#include "Game.h"
#include "GamePlayer.h"
#include "GlobalGameSettings.h"
#include "ILocalGameState.h"
#include "PlayerInfo.h"
#include "Replay.h"
#include "RoadSegment.h"
#include "RttrConfig.h"
#include "RttrForeachPt.h"
#include "ai/AIInterface.h"
#include "ai/random.h"
#include "buildings/noBaseBuilding.h"
#include "buildings/nobBaseWarehouse.h"
#include "gameData/BuildingConsts.h"
#include "gameData/BuildingProperties.h"
#include "gameData/JobConsts.h"
#include "gameData/MilitaryConsts.h"
#include "gameData/TerrainDesc.h"
#include "nodeObjs/noAnimal.h"
#include "nodeObjs/noFlag.h"
#include "nodeObjs/noGranite.h"
#include "nodeObjs/noTree.h"
#include "random/Random.h"
#include "world/GameWorld.h"
#include "world/MapLoader.h"
#include "gameTypes/MapInfo.h"
#include "gameTypes/SettingsTypes.h"
#include "s25util/Log.h"
#include "s25util/tmpFile.h"
#include <boost/filesystem.hpp>
#include <boost/nowide/args.hpp>
#include <boost/nowide/filesystem.hpp>
#include <boost/nowide/fstream.hpp>
#include <boost/nowide/iostream.hpp>
#include <algorithm>
#include <cmath>
#include <sstream>
#include <string>
#include <vector>

namespace bfs = boost::filesystem;
namespace bnw = boost::nowide;

namespace {

struct LocalState : ILocalGameState
{
    unsigned GetPlayerId() const override { return 0; }
    bool IsHost() const override { return true; }
    std::string FormatGFTime(unsigned) const override { return ""; }
    void SystemChat(const std::string&) override {}
};

struct Step
{
    BuildingType bt;
    unsigned count;
};

struct Strategy
{
    double apm = 11;
    unsigned maxSites = 0; // 0 = no limit
    std::vector<BuildingType> queue;
    std::vector<int> tools;
};

Strategy loadStrategy(const bfs::path& path)
{
    bnw::ifstream in(path);
    if(!in)
        throw std::runtime_error("Cannot read " + path.string());
    Strategy s;
    std::string line;
    while(std::getline(in, line))
    {
        const auto hash = line.find('#');
        if(hash != std::string::npos)
            line.resize(hash);
        std::istringstream ls(line);
        std::string key;
        if(!(ls >> key))
            continue;
        if(key == "apm")
            ls >> s.apm;
        else if(key == "maxsites")
            ls >> s.maxSites;
        else if(key == "step")
        {
            unsigned bt, n = 1;
            ls >> bt >> n;
            if(bt >= helpers::NumEnumValues_v<BuildingType>)
                throw std::runtime_error("Invalid building type " + std::to_string(bt));
            for(unsigned i = 0; i < n; ++i)
                s.queue.push_back(static_cast<BuildingType>(bt));
        } else if(key == "tools")
        {
            int v;
            while(ls >> v)
                s.tools.push_back(v);
        } else
            throw std::runtime_error("Unknown strategy line: " + line);
    }
    return s;
}

template<class Range>
void writeArray(std::ostream& os, const Range& r)
{
    os << '[';
    bool first = true;
    for(const auto& v : r)
    {
        os << (first ? "" : ",") << v;
        first = false;
    }
    os << ']';
}

/// The scripted player: chooses spots, issues commands and executes them right away (like a click in the game)
class Builder
{
public:
    Builder(GameWorld& world, unsigned char pid) : world(world), pid(pid), aii(world, gcs, pid) {}

    /// Place one building. Returns the position or an invalid point. Sets actions used (site, road, flags).
    MapPoint place(BuildingType bt, double& actions, unsigned& roadLen, std::string& why)
    {
        actions = 0;
        roadLen = 0;
        std::vector<std::pair<double, MapPoint>> cands = rank(bt);
        if(cands.empty())
        {
            why = "kein Bauplatz";
            return MapPoint::Invalid();
        }
        unsigned tries = 0;
        for(const auto& c : cands)
        {
            if(++tries > 25)
                break;
            const MapPoint pt = c.second;
            if(!canUseBq(aii.GetBuildingQuality(pt), BUILDING_SIZE[bt]))
                continue;
            aii.SetBuildingSite(pt, bt);
            flush();
            if(!world.GetSpecObj<noBaseBuilding>(pt))
                continue;
            const MapPoint flagPt = world.GetNeighbour(pt, Direction::SouthEast);
            unsigned flags = 0;
            if(connect(flagPt, roadLen, flags))
            {
                actions = 1 + 1 + 0.5 * flags;
                return pt;
            }
            // Not connectable: take it back and try the next spot
            aii.DestroyFlag(flagPt);
            flush();
        }
        why = "keine Straße möglich";
        return MapPoint::Invalid();
    }

    void setTools(const std::vector<int>& prio)
    {
        ToolSettings ts{};
        unsigned i = 0;
        for(const auto t : helpers::enumRange<Tool>())
        {
            if(i < prio.size())
                ts[t] = static_cast<uint8_t>(prio[i]);
            i++;
        }
        aii.ChangeTools(ts);
        flush();
    }

private:
    GameWorld& world;
    unsigned char pid;
    std::vector<gc::GameCommandPtr> gcs;
    AIInterface aii;

    void flush()
    {
        for(const auto& gc : gcs)
            gc->Execute(world, pid);
        gcs.clear();
    }

    bool own(MapPoint pt) const { return world.GetNode(pt).owner == pid + 1; }

    MapPoint hq() const { return world.GetPlayer(pid).GetHQPos(); }

    template<class F>
    unsigned countInRadius(MapPoint pt, unsigned r, F&& f) const
    {
        unsigned n = 0;
        for(const MapPoint p : world.GetPointsInRadiusWithCenter(pt, r))
            n += f(p);
        return n;
    }

    unsigned trees(MapPoint p) const
    {
        const noBase* o = world.GetNode(p).obj;
        if(o && o->GetGOT() == GO_Type::Tree)
        {
            const auto* t = static_cast<const noTree*>(o);
            return t->ProducesWood() ? (t->IsFullyGrown() ? 2 : 1) : 0;
        }
        return 0;
    }
    unsigned stones(MapPoint p) const
    {
        const noBase* o = world.GetNode(p).obj;
        return (o && o->GetGOT() == GO_Type::Granite) ? static_cast<const noGranite*>(o)->GetSize() + 1u : 0u;
    }
    unsigned plantspace(MapPoint p) const
    {
        const MapNode& n = world.GetNode(p);
        if(n.obj && n.obj->GetGOT() != GO_Type::Nothing)
            return 0;
        const auto& desc = world.GetDescription();
        return (desc.get(n.t1).IsVital() && desc.get(n.t2).IsVital()) ? 1 : 0;
    }
    unsigned isBld(MapPoint p, BuildingType bt) const { return aii.IsBuildingOnNode(p, bt) ? 1 : 0; }
    unsigned resource(MapPoint p, ResourceType rt) const
    {
        const Resource r = world.GetNode(p).resources;
        return r.getType() == rt ? r.getAmount() : 0;
    }
    unsigned animals(MapPoint p) const
    {
        unsigned n = 0;
        for(const noBase& fig : world.GetFigures(p))
            if(fig.GetGOT() == GO_Type::Animal && static_cast<const noAnimal&>(fig).CanHunted())
                n++;
        return n;
    }

    /// All own spots for this building, best first
    std::vector<std::pair<double, MapPoint>> rank(BuildingType bt)
    {
        const BuildingQuality need = BUILDING_SIZE[bt];
        const MapPoint hqPos = hq();
        std::vector<std::pair<double, MapPoint>> out;
        const int milIdx = [&] {
            for(unsigned i = 0; i < BuildingProperties::militaryBldTypes.size(); ++i)
                if(BuildingProperties::militaryBldTypes[i] == bt)
                    return static_cast<int>(i);
            return -1;
        }();
        std::vector<MapPoint> net;
        for(const noFlag* f : networkFlags())
            net.push_back(f->GetPos());
        RTTR_FOREACH_PT(MapPoint, world.GetSize())
        {
            if(!own(pt))
                continue;
            const BuildingQuality bq = aii.GetBuildingQuality(pt);
            if(!canUseBq(bq, need))
                continue;
            const double dist = world.CalcDistance(pt, hqPos);
            // Distance from the building's flag to the road network: far spots need long roads or are unreachable
            unsigned dNet = 99;
            const MapPoint fpt = world.GetNeighbour(pt, Direction::SouthEast);
            for(const MapPoint n : net)
                dNet = std::min(dNet, world.CalcDistance(fpt, n));
            if(dNet > 10)
                continue;
            const double roadCost = std::max(0, static_cast<int>(dNet) - 2);
            // Keep big spots for big buildings
            double waste = 0;
            if(need == BuildingQuality::Hut && bq >= BuildingQuality::House)
                waste = bq == BuildingQuality::Castle ? 2.0 : 1.0;
            else if(need == BuildingQuality::House && bq == BuildingQuality::Castle)
                waste = 1.0;
            double score;
            if(milIdx >= 0)
            {
                // New land: nodes in the military radius nobody owns yet
                const unsigned r = MILITARY_RADIUS[milIdx];
                const unsigned gain = countInRadius(pt, r, [&](MapPoint p) { return world.GetNode(p).owner == 0 ? 1u : 0u; });
                if(gain < 10)
                    continue;
                score = gain - 3.0 * roadCost - 0.3 * waste;
            } else
                switch(bt)
                {
                    case BuildingType::Woodcutter:
                    {
                        const unsigned t = countInRadius(pt, 6, [&](MapPoint p) { return trees(p); });
                        const unsigned wc = countInRadius(pt, 5, [&](MapPoint p) { return isBld(p, BuildingType::Woodcutter); });
                        const unsigned fo = countInRadius(pt, 5, [&](MapPoint p) { return isBld(p, BuildingType::Forester); });
                        if(t < 4 && fo == 0)
                            continue;
                        score = t + 6.0 * fo - 8.0 * wc - 0.6 * dist - waste;
                        break;
                    }
                    case BuildingType::Forester:
                    {
                        const unsigned ps = countInRadius(pt, 6, [&](MapPoint p) { return plantspace(p); });
                        const unsigned wc = countInRadius(pt, 5, [&](MapPoint p) { return isBld(p, BuildingType::Woodcutter); });
                        const unsigned fo = countInRadius(pt, 6, [&](MapPoint p) { return isBld(p, BuildingType::Forester); });
                        if(ps < 10)
                            continue;
                        score = 0.3 * ps + 10.0 * std::min(wc, 2u) - 12.0 * fo - 0.6 * dist - waste;
                        break;
                    }
                    case BuildingType::Quarry:
                    {
                        const unsigned s = countInRadius(pt, 6, [&](MapPoint p) { return stones(p); });
                        const unsigned q = countInRadius(pt, 5, [&](MapPoint p) { return isBld(p, BuildingType::Quarry); });
                        if(s < 4)
                            continue;
                        score = s - 10.0 * q - 0.6 * dist - waste;
                        break;
                    }
                    case BuildingType::Fishery:
                    {
                        const unsigned f = countInRadius(pt, 7, [&](MapPoint p) { return resource(p, ResourceType::Fish) ? 1u : 0u; });
                        const unsigned q = countInRadius(pt, 6, [&](MapPoint p) { return isBld(p, BuildingType::Fishery); });
                        if(f < 3)
                            continue;
                        score = f - 8.0 * q - 0.6 * dist - waste;
                        break;
                    }
                    case BuildingType::Hunter:
                    {
                        const unsigned a = countInRadius(pt, 10, [&](MapPoint p) { return animals(p); });
                        const unsigned q = countInRadius(pt, 8, [&](MapPoint p) { return isBld(p, BuildingType::Hunter); });
                        if(a < 1)
                            continue;
                        score = 3.0 * a - 8.0 * q - 0.6 * dist - waste;
                        break;
                    }
                    case BuildingType::Farm:
                    {
                        const unsigned ps = countInRadius(pt, 2, [&](MapPoint p) { return plantspace(p); });
                        if(ps < 8)
                            continue;
                        score = ps - 0.6 * dist;
                        break;
                    }
                    case BuildingType::CoalMine:
                    case BuildingType::IronMine:
                    case BuildingType::GoldMine:
                    case BuildingType::GraniteMine:
                    {
                        const ResourceType rt = bt == BuildingType::CoalMine ? ResourceType::Coal :
                                                bt == BuildingType::IronMine ? ResourceType::Iron :
                                                bt == BuildingType::GoldMine ? ResourceType::Gold :
                                                                               ResourceType::Granite;
                        const unsigned a = countInRadius(pt, MINER_RADIUS, [&](MapPoint p) { return resource(p, rt); });
                        if(a < 10)
                            continue;
                        score = a - 1.0 * dist;
                        break;
                    }
                    case BuildingType::Storehouse: score = -std::abs(dist - 14.0) - waste; break;
                    default: score = -dist - waste; break; // processing buildings: as close to the warehouse as possible
                }
            if(milIdx < 0)
                score -= 1.0 * roadCost;
            out.emplace_back(score, pt);
        }
        std::sort(out.begin(), out.end(), [](const auto& a, const auto& b) { return a.first > b.first; });
        return out;
    }

    /// Flags of the road network (all connected to the HQ since we only build connected roads)
    std::vector<const noFlag*> networkFlags() const
    {
        std::vector<const noFlag*> flags;
        if(const auto* hqFlag = world.GetSpecObj<noFlag>(world.GetNeighbour(hq(), Direction::SouthEast)))
            flags.push_back(hqFlag);
        for(const RoadSegment* rs : world.GetPlayer(pid).GetRoads())
            for(const noRoadNode* n : {rs->GetF1(), rs->GetF2()})
                if(n->GetGOT() == GO_Type::Flag)
                {
                    const auto* f = static_cast<const noFlag*>(n);
                    if(std::find(flags.begin(), flags.end(), f) == flags.end())
                        flags.push_back(f);
                }
        return flags;
    }

    bool connect(MapPoint flagPt, unsigned& roadLen, unsigned& numFlags)
    {
        const noFlag* flag = world.GetSpecObj<noFlag>(flagPt);
        if(!flag)
            return false;
        const noFlag* hqFlag = world.GetSpecObj<noFlag>(world.GetNeighbour(hq(), Direction::SouthEast));
        // Already connected (building flag on an existing road)
        if(flag == hqFlag || (hqFlag && aii.FindPathOnRoads(*flag, *hqFlag)))
            return true;
        const noFlag* best = nullptr;
        std::vector<Direction> bestRoute;
        unsigned bestCost = std::numeric_limits<unsigned>::max(), bestLen = 0;
        for(const noFlag* f : networkFlags())
        {
            if(world.CalcDistance(f->GetPos(), flagPt) > 12)
                continue;
            std::vector<Direction> route;
            unsigned len;
            if(!aii.FindFreePathForNewRoad(flagPt, f->GetPos(), &route, &len))
                continue;
            unsigned dist = 0;
            if(hqFlag && f != hqFlag && !aii.FindPathOnRoads(*f, *hqFlag, &dist))
                continue;
            const unsigned cost = 2 * len + dist;
            if(cost < bestCost)
            {
                bestCost = cost;
                best = f;
                bestRoute = route;
                bestLen = len;
            }
        }
        if(!best)
            return false;
        aii.BuildRoad(flagPt, false, bestRoute);
        flush();
        // Flags every 2 fields (more carriers, more throughput)
        MapPoint p = flagPt;
        unsigned sinceFlag = 0;
        for(unsigned i = 0; i + 1 < bestRoute.size(); ++i)
        {
            p = world.GetNeighbour(p, bestRoute[i]);
            if(++sinceFlag >= 2 && bestRoute.size() - i - 1 >= 2 && aii.GetBuildingQuality(p) != BuildingQuality::Nothing)
            {
                aii.SetFlag(p);
                flush();
                if(world.GetSpecObj<noFlag>(p))
                {
                    numFlags++;
                    sinceFlag = 0;
                }
            }
        }
        roadLen = bestLen;
        return hqFlag && aii.FindPathOnRoads(*flag, *hqFlag);
    }
};

} // namespace

int main(int argc, char** argv)
{
    bnw::nowide_filesystem();
    bnw::args _(argc, argv);
    if(argc < 6)
    {
        bnw::cerr << "Usage: opening-sim <replay.rpl> <slot> <strategy.txt> <minutes> <out.json>\n";
        return 1;
    }
    const bfs::path replayPath = argv[1];
    const auto pid = static_cast<unsigned char>(std::stoul(argv[2]));
    const Strategy strat = loadStrategy(argv[3]);
    const unsigned endGF = std::stoul(argv[4]) * 1200;
    const bfs::path outPath = argv[5];

    try
    {
        RTTRCONFIG.Init();
        LOG.setLogFilepath(bfs::temp_directory_path());

        Replay replay;
        MapInfo mapinfo;
        if(!replay.LoadHeader(replayPath) || !replay.LoadGameData(mapinfo))
            throw std::runtime_error("Invalid replay: " + replay.GetLastErrorMsg());
        if(mapinfo.type != MapType::OldMap)
            throw std::runtime_error("Replay must start at the beginning of the game (no savegame)");
        std::vector<PlayerInfo> players;
        for(unsigned i = 0; i < replay.GetNumPlayers(); ++i)
            players.emplace_back(replay.GetPlayer(i));
        if(pid >= players.size() || !players[pid].isUsed())
            throw std::runtime_error("Slot is not used in this replay");

        TmpFile tmpMap(mapinfo.filepath.extension().string());
        TmpFile tmpLua(".lua");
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

        RANDOM.Init(replay.getSeed());
        AI::getRandomGenerator().seed(replay.getSeed());
        Game game(replay.ggs, 0, players);
        GameWorld& world = game.world_;
        LocalState localState;
        for(auto& player : world.getPlayers())
            player.MakeStartPacts();
        MapLoader loader(world);
        if(!loader.Load(mapinfo.filepath)
           || (!mapinfo.luaFilepath.empty() && !loader.LoadLuaScript(game, localState, mapinfo.luaFilepath)))
            throw std::runtime_error("Could not load map");
        MapLoader::SetupResources(world, replay.GetMinorVersion() >= 3);
        world.SetReplayCompatVersion(replay.GetMinorVersion());
        world.InitAfterLoad();
        game.Start(false);

        Builder builder(world, pid);
        if(!strat.tools.empty())
            builder.setTools(strat.tools);

        std::ostringstream placed, samples;
        bool firstPlaced = true, firstSample = true;
        std::vector<unsigned> produced(NUM_STAT_MERCHANDISE_TYPES, 0);
        size_t next = 0;
        double actionClock = 0; // in GF: when the player is free for the next action
        const double gfPerAction = 1200.0 / strat.apm;
        unsigned failed = 0;
        while(true)
        {
            const unsigned gf = game.em_->GetCurrentGF();
            while(next < strat.queue.size() && actionClock <= gf
                  && (!strat.maxSites
                      || world.GetPlayer(pid).GetBuildingRegister().GetBuildingSites().size() < strat.maxSites))
            {
                const BuildingType bt = strat.queue[next++];
                double actions;
                unsigned roadLen;
                std::string why;
                const MapPoint pt = builder.place(bt, actions, roadLen, why);
                const bool ok = pt.isValid();
                placed << (firstPlaced ? "" : ",") << '[' << gf << ',' << static_cast<unsigned>(bt) << ','
                       << (ok ? pt.x : -1) << ',' << (ok ? pt.y : -1) << ',' << roadLen << ',' << (ok ? 1 : 0) << ']';
                firstPlaced = false;
                if(!ok)
                {
                    failed++;
                    actions = 0.5; // looking for a spot costs a little time too
                }
                actionClock = std::max(actionClock, double(gf)) + actions * gfPerAction;
            }
            game.RunGF();
            const unsigned now = game.em_->GetCurrentGF();
            if(now % 600 == 0)
            {
                const GamePlayer& p = world.GetPlayer(pid);
                const auto& st = p.GetStatistic(StatisticTime::T15Minutes);
                for(unsigned m = 0; m < NUM_STAT_MERCHANDISE_TYPES; ++m)
                    produced[m] += st.merchandiseData[m][st.currentIndex];
                const BuildingCount bc = p.GetBuildingRegister().GetBuildingNums();
                samples << (firstSample ? "" : ",\n") << "{\"gf\":" << now
                        << ",\"land\":" << st.data[StatisticType::Country][st.currentIndex] << ",\"bld\":";
                writeArray(samples, bc.buildings);
                samples << ",\"sites\":";
                writeArray(samples, bc.buildingSites);
                samples << ",\"goods\":";
                writeArray(samples, p.GetInventory().goods);
                samples << ",\"people\":";
                writeArray(samples, p.GetInventory().people);
                samples << ",\"produced\":";
                writeArray(samples, produced);
                samples << '}';
                firstSample = false;
            }
            if(now >= endGF)
                break;
        }

        bnw::ofstream os(outPath);
        if(!os)
            throw std::runtime_error("Cannot write " + outPath.string());
        os << "{\"replay\":\"" << replayPath.filename().string() << "\",\"slot\":" << unsigned(pid)
           << ",\"apm\":" << strat.apm << ",\"queued\":" << strat.queue.size() << ",\"done\":" << next
           << ",\"failed\":" << failed << ",\"placed\":[" << placed.str() << "],\"samples\":[\n"
           << samples.str() << "]}\n";
        bnw::cout << "Done: " << outPath << " (" << next << "/" << strat.queue.size() << " steps, " << failed
                  << " failed)" << std::endl;
        return 0;
    } catch(const std::exception& e)
    {
        bnw::cerr << "Error: " << e.what() << std::endl;
        return 1;
    }
}
