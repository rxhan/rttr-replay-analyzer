// Copyright (C) 2005 - 2026 Settlers Freaks (sf-team at siedler25.org)
//
// SPDX-License-Identifier: GPL-2.0-or-later

/// One source for many RTTR revisions (v0.9.5 up to now). Each helper has an overload for the newer and the older
/// interface; the one that does not compile for the revision at hand is dropped (SFINAE, int preferred over long).
/// Revisions after the renaming to camelCase are handled by camelcase.sed before compiling.
#pragma once

#include "GameInterface.h"
#include "PlayerInfo.h"
#include "Replay.h"
#include "network/PlayerGameCommands.h"
#include "world/GameWorld.h"
#include "world/MapLoader.h"
#if __has_include("ai/random.h")
#    include "ai/random.h"
#    define REPLAY_STATS_AI_RANDOM 1
#endif
#if __has_include("Cheats.h")
#    include "Cheats.h"
#    include "network/GameClient.h"
#endif
#include <cstdint>
#include <optional>
#include <type_traits>

namespace compat {

#if __has_include("Cheats.h")
template<class C, class World>
C makeCheats(World& world)
{
    if constexpr(std::is_constructible_v<C, World&, GameClient&>)
        return C(world, GAMECLIENT);
    else
        return C(world);
}
#endif

/// There is no GUI, but the game reports to it without checking, e.g. the winner in economy mode
struct NoInterface : GameInterface
{
#if __has_include("Cheats.h")
    explicit NoInterface(GameWorld& world) : cheats(makeCheats<Cheats>(world)) {}
    Cheats cheats;
    // Not marked override, v0.9.5 has the class but not this method
    virtual Cheats& GI_GetCheats() { return cheats; }
#else
    explicit NoInterface(GameWorld&) {}
#endif
    void GI_PlayerDefeated(unsigned) override {}
    void GI_UpdateMinimap(MapPoint) override {}
    void GI_FlagDestroyed(MapPoint) override {}
    void GI_TreatyOfAllianceChanged(unsigned) override {}
    void GI_Winner(unsigned) override {}
    void GI_TeamWinner(unsigned) override {}
    void GI_StartRoadBuilding(MapPoint, bool) override {}
    void GI_CancelRoadBuilding() override {}
    void GI_BuildRoad() override {}
};

/// Format 8.x has a minor version since 8.1
template<class R>
auto minorVersion(R& r, int) -> decltype(unsigned(r.GetMinorVersion()))
{
    return r.GetMinorVersion();
}
template<class R>
unsigned minorVersion(R&, long)
{
    return 0;
}

template<class R>
auto seed(R& r, int) -> decltype(unsigned(r.getSeed()))
{
    return r.getSeed();
}
template<class R>
auto seed(R& r, long) -> decltype(unsigned(r.random_init))
{
    return r.random_init;
}

template<class Loader, class World>
auto setupResources(World& world, bool fixFish, int) -> decltype(void(Loader::SetupResources(world, fixFish)))
{
    Loader::SetupResources(world, fixFish);
}
template<class Loader, class World>
auto setupResources(World& world, bool, long) -> decltype(void(world.SetupResources()))
{
    world.SetupResources();
}

template<class World>
auto setReplayVersion(World& world, unsigned minor, int) -> decltype(void(world.SetReplayCompatVersion(minor)))
{
    world.SetReplayCompatVersion(minor);
}
template<class World>
void setReplayVersion(World&, unsigned, long)
{}

template<class R>
auto readGF(R& r, int) -> decltype(std::optional<unsigned>(r.ReadGF()))
{
    return r.ReadGF();
}
template<class R>
auto readGF(R& r, long) -> decltype(r.ReadGF(static_cast<unsigned*>(nullptr)), std::optional<unsigned>())
{
    unsigned gf;
    if(!r.ReadGF(&gf))
        return std::nullopt;
    return gf;
}

struct Commands
{
    uint8_t player = 0;
    PlayerGameCommands cmds;
};

/// Before February 2026 the state "carried" has no accessor. On a ship a ware has no location.
template<class W>
auto isCarried(const W& w, int) -> decltype(bool(w.IsCarried()))
{
    return w.IsCarried();
}
template<class W>
bool isCarried(const W& w, long)
{
    return !w.IsWaitingAtFlag() && !w.IsWaitingInWarehouse() && !w.IsWaitingForShip() && w.GetLocation();
}

/// Makes the name known as a template, the real one is found by its argument
template<class T>
void get_if(struct Unused);

/// Next entry of the replay; empty for chat messages
template<class R>
auto readCommand(R& r, int) -> decltype(r.ReadCommand(), std::optional<Commands>())
{
    auto cmd = r.ReadCommand();
    if(auto* g = get_if<typename R::GameCommand>(&cmd))
        return Commands{g->player, g->cmds};
    return std::nullopt;
}
template<class R>
auto readCommand(R& r, long) -> decltype(r.ReadRCType(), std::optional<Commands>())
{
    using Type = decltype(r.ReadRCType());
    if(r.ReadRCType() == Type::Game)
    {
        Commands result;
        r.ReadGameCommand(result.player, result.cmds);
        return result;
    }
    uint8_t player, dest;
    std::string msg;
    r.ReadChatCommand(player, dest, msg);
    return std::nullopt;
}

} // namespace compat
