"""
Compares foul-play's `Battle` to Pokemon Showdown's true state at every decision point

foul-play is a client: it only sees what the protocol shows it. So the two sides of the battle
are held to different standards:

- the bot's own side has to be entirely correct
- for the opponent, anything foul-play claims to know has to be true, but it may not know things:
  an `unknownitem`, an ability of `None`, or fewer than 4 moves are all fine

Boosts, volatiles, side conditions, weather and fields are public, so they have to be correct for
both sides. Durations are only compared when nothing hidden (an item, a random roll) affects them.

This cannot notice that foul-play failed to infer something, only that it inferred it wrongly.
"""

import math
from collections import Counter
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass

from fp import constants
from fp.battle.state import Battle, Battler, Pokemon

from fuzz.detectors import ProtocolObserver

# volatiles PS uses for its own bookkeeping that foul-play and poke-engine have no use for.
# any other volatile of PS's that foul-play does not have is a mismatch
IGNORED_PS_VOLATILES = {
    "stall",  # compared as the `protect` side condition
    "twoturnmove",  # comes with a volatile named after the move, which is compared
    "choicelock",  # follows from the item and the last used move
    "substitutebroken",  # gen4 bookkeeping for the move that broke a substitute
    "trapper",  # on the pokemon that trapped the other one, which has `trapped`
    # foul-play leaves it out on purpose, see `prepare` in fp/battle/protocol.py
    "chillyreception",
    # these end with the turn, so they are only seen when a pokemon is replaced during it. Nothing can
    # attack into them anymore at that point
    *constants.PROTECT_VOLATILE_STATUSES,
    *("beakblast", "counter", "focuspunch", "gem", "mirrorcoat", "pursuit"),
    # ends with the turn as well, and is not shown until it stops the pokemon from moving
    "flinch",
    # gen7 bookkeeping for a poison type's toxic, which cannot miss
    "toxic",
    # gen2 bookkeeping for the damage of poison, compared as the toxic count
    "residualdmg",
    # they only matter to rollout, which poke-engine does not support
    "defensecurl",
    "rollout",
    "furycutter",
    "iceball",
    # poke-engine does not have them either
    "allyswitch",
    "lockon",
    "metronome",  # the item's count of consecutive uses
    "autotomize",  # gen5 bookkeeping for the pokemon's weight
}

# volatiles only foul-play has
IGNORED_FP_VOLATILES = {
    "typechange",  # the types themselves are compared
    "typeadd",  # PS keeps the added type apart. poke-engine does not support a third type
    "autotomize",  # poke-engine has no use for it
    # supreme overlord's counter, which PS keeps on the ability
    *("fallen{}".format(i) for i in range(1, 6)),
}

# choices PS offers in a request that are not one of the pokemon's moves
NOT_POKEMON_MOVES = {"struggle", "recharge"}

# kept in `Battler.side_conditions` by foul-play, but these are not side conditions in PS
NOT_SIDE_CONDITIONS = {
    constants.PROTECT,
    constants.TOXIC_COUNT,
    constants.HEALING_WISH,
}

# these always last equally long, so there is no reason for foul-play to be wrong about it
FIXED_DURATION_SIDE_CONDITIONS = {
    constants.TAILWIND,
    constants.SAFEGUARD,
    constants.MIST,
}

STAT_NAMES = ("atk", "def", "spa", "spd", "spe")


@dataclass(frozen=True)
class Mismatch:
    # groups the same kind of mismatch across battles
    key: str
    # what the mismatch is about, "" for the field
    subject: str
    foul_play: object
    ps: object

    def __str__(self):
        return "{}{}: foul-play has {!r}, PS has {!r}".format(
            self.key,
            " ({})".format(self.subject) if self.subject else "",
            self.foul_play,
            self.ps,
        )


def _is_same_pokemon(pkmn: Pokemon, ps_pkmn: dict) -> bool:
    return pkmn.name in ps_pkmn["formes"] or pkmn.base_name in ps_pkmn["formes"]


def _move_id(name: str) -> str:
    # hiddenpowerice60, return102: foul-play keeps the base power in the name
    if name.startswith((constants.HIDDEN_POWER, "return", "frustration")):
        return name.rstrip("0123456789")
    return name


def _none_if_empty(value):
    return None if value in ("", "none") else value


def _is_spent_z_crystal(foul_play_item, ps_item) -> bool:
    """
    foul-play drops the crystal once it is used on purpose, so that a second z-move is not expected.
    PS keeps it because it is still a held item
    """
    return foul_play_item is None and ps_item is not None and ps_item.endswith("iumz")


def _hp_fraction(hp, max_hp) -> float:
    return hp / max_hp if max_hp else 0.0


def expected_volatiles(ps_side: dict) -> set[str]:
    """The active pokemon's volatiles, named the way foul-play names them"""
    volatiles = set()
    for name, state in ps_side["volatiles"].items():
        if name in IGNORED_PS_VOLATILES:
            continue
        if name == "perishsong":
            name = "perish{}".format(state["duration"])
        elif name == "stockpile":
            name += str(state["layers"])
        elif name in ("protosynthesis", "quarkdrive"):
            name += state["bestStat"]
        volatiles.add(name)
    if _active(ps_side)["transformed"]:
        volatiles.add(constants.TRANSFORM)
    if "mustrecharge" in volatiles:
        # recharging also uses up truant's turn, so foul-play already drops it
        volatiles.discard("truant")
    if _active(ps_side)["ability"] != "truant":
        # PS keeps it when the ability is replaced, but it does nothing then
        volatiles.discard("truant")
    return volatiles


def _active(ps_side: dict) -> dict:
    # PS keeps the active pokemon first
    return ps_side["pokemon"][0]


def _protect_count(ps_side: dict, gen: int) -> int:
    """How many times in a row the active pokemon has protected itself"""
    if "stall" not in ps_side["volatiles"]:
        return 0
    counter = ps_side["volatiles"]["stall"].get("counter", 1)
    if gen <= 2:
        # the chance out of 255 that it works again: 127, and half of that for every use after it
        return round(math.log2(254 / counter))
    return round(math.log(counter, 2 if gen <= 5 else 3))


def _volatile_duration_is_possible(name: str, count: int, state: dict) -> bool:
    """Whether what foul-play counted for a volatile fits what PS has left of it"""
    if name in (constants.TAUNT, constants.ENCORE):
        return count == 3 - state["duration"]
    if name in (constants.HEAL_BLOCK, constants.THROAT_CHOP):
        return count == state["duration"]
    if name == constants.SLOW_START:
        return count == state["counter"]
    if name == constants.CONFUSION:
        # it lasts for 2-5 attempts to move, which is not shown
        return 2 <= count + state["time"] <= 5
    if name == constants.PARTIALLY_TRAPPED:
        # it lasts for 5 or 6 turns, which is not shown
        return state["duration"] - count in (0, 1)
    return True


def _compare_field(battle: Battle, ps: dict) -> Iterator[Mismatch]:
    def compare(name, foul_play, truth):
        if foul_play != truth:
            yield Mismatch("field {}".format(name), "", foul_play, truth)

    yield from compare(
        "weather", _none_if_empty(battle.weather), _none_if_empty(ps["weather"])
    )
    yield from compare(
        "terrain", _none_if_empty(battle.field), _none_if_empty(ps["terrain"])
    )
    trick_room = ps["pseudoWeather"].get("trickroom")
    yield from compare("trick room", battle.trick_room, trick_room is not None)
    if battle.trick_room and trick_room is not None:
        yield from compare(
            "trick room turns",
            battle.trick_room_turns_remaining,
            trick_room["duration"],
        )
    for name, active in (
        ("gravity", battle.gravity),
        (constants.MAGIC_ROOM, battle.magic_room),
        (constants.WONDER_ROOM, battle.wonder_room),
    ):
        yield from compare(name, active, name in ps["pseudoWeather"])


def _compare_side(
    who: str, battler: Battler, ps: dict, side: str, other_side: str
) -> Iterator[Mismatch]:
    """Everything about a side that both players can see"""
    ps_side = ps["sides"][side]
    active = battler.active
    ps_active = _active(ps_side)

    def compare(name, foul_play, truth):
        if foul_play != truth:
            yield Mismatch("{} {}".format(who, name), active.name, foul_play, truth)

    conditions = {
        k: v
        for k, v in battler.side_conditions.items()
        if v and k not in NOT_SIDE_CONDITIONS
    }
    for name in sorted(conditions.keys() | ps_side["sideConditions"].keys()):
        ps_condition = ps_side["sideConditions"].get(name)
        label = "side condition {}".format(name)
        if name not in conditions or ps_condition is None:
            yield from compare(label, name in conditions, ps_condition is not None)
        elif "layers" in ps_condition:
            yield from compare(
                label + " layers", conditions[name], ps_condition["layers"]
            )
        elif name in FIXED_DURATION_SIDE_CONDITIONS:
            yield from compare(
                label + " turns", conditions[name], ps_condition["duration"]
            )

    slot_conditions = ps_side["slotConditions"]
    yield from compare("wish", battler.wish[0] > 0, "wish" in slot_conditions)
    yield from compare(
        "healing wish",
        battler.side_conditions[constants.HEALING_WISH] > 0,
        "healingwish" in slot_conditions,
    )
    # foul-play keeps future sight on the side that used it, PS on the slot it will hit
    yield from compare(
        "future sight",
        battler.future_sight[0] > 0,
        "futuremove" in ps["sides"][other_side]["slotConditions"],
    )

    if ps_active["hp"] == 0:
        return

    # when a pokemon has to be replaced, one that was just sent out may still have its old counters
    if ps["requestState"] == "move":
        yield from compare(
            "protect count",
            battler.side_conditions[constants.PROTECT],
            _protect_count(ps_side, ps["gen"]),
        )
        if ps_active["status"] == constants.Status.TOXIC:
            yield from compare(
                "toxic count",
                battler.side_conditions[constants.TOXIC_COUNT],
                # gen2 does not have the stage, it counts in a volatile instead
                ps_active["toxicStage"]
                if "toxicStage" in ps_active
                else ps_side["volatiles"].get("residualdmg", {}).get("counter", 0),
            )

    for abbreviation, stat in constants.STAT_ABBREVIATION_LOOKUPS.items():
        yield from compare(
            "boost {}".format(abbreviation),
            active.boosts[stat],
            ps_side["boosts"][abbreviation],
        )

    volatiles = set(active.volatile_statuses) - IGNORED_FP_VOLATILES
    ps_volatiles = expected_volatiles(ps_side)
    if who == "user":
        # foul-play leaves it out on purpose: the request only offers `recharge`
        ps_volatiles.discard("mustrecharge")
    if (
        # the bot's next move request shows it
        (who == "opponent" or ps["requestState"] != "move")
        and constants.LOCKED_MOVE not in ps_volatiles
        and (constants.CONFUSION in ps_volatiles or ps_active["ability"] == "owntempo")
    ):
        # the end of a locked move is only shown by the confusion it causes, so it cannot be
        # seen on a pokemon that is confused already or cannot be confused
        volatiles.discard(constants.LOCKED_MOVE)
    if who == "opponent" and active.ability != "unburden":
        # added in case the unknown ability is unburden, it does nothing with another ability
        volatiles -= {"unburden"} - ps_volatiles
    if ps_active["item"]:
        # does nothing while an item is held, and starts again when that is lost
        volatiles.discard("unburden")
        ps_volatiles.discard("unburden")
    if who == "opponent" and active.ability is None and active.name != "slaking":
        # nothing shows that it will loaf around until it does so for the first time
        ps_volatiles.discard("truant")
    if ps["requestState"] != "move":
        # PS counts down at the end of the turn, which may not be over yet
        volatiles = {v for v in volatiles if not v.startswith("perish")}
        ps_volatiles = {v for v in ps_volatiles if not v.startswith("perish")}
    for name in sorted(volatiles ^ ps_volatiles):
        yield from compare(
            "volatile {}".format(name), name in volatiles, name in ps_volatiles
        )

    # encore and taunt are counted differently before gen5, and grip claw is not taken into account
    if ps["gen"] >= 5 and _active(ps["sides"][other_side])["item"] != "gripclaw":
        for name in sorted(volatiles & ps_volatiles):
            count = active.volatile_status_durations[name]
            ps_volatile = ps_side["volatiles"].get(name, {})
            if not _volatile_duration_is_possible(name, count, ps_volatile):
                yield Mismatch(
                    "{} volatile {} turns".format(who, name),
                    active.name,
                    count,
                    ps_volatile,
                )


def _compare_public_pokemon(
    who: str, pkmn: Pokemon, ps_pkmn: dict
) -> Iterator[Mismatch]:
    """What both players know about a pokemon that has been revealed"""

    def compare(name, foul_play, truth):
        if foul_play != truth:
            yield Mismatch("{} {}".format(who, name), pkmn.name, foul_play, truth)

    if not pkmn.unknown_forme and pkmn.name not in ps_pkmn["species"]:
        hidden_formes = constants.PS_HIDDEN_FORMES.get(pkmn.name, [])
        if not set(hidden_formes) & set(ps_pkmn["species"]):
            yield from compare("species", pkmn.name, ps_pkmn["species"][0])
    yield from compare("level", pkmn.level, ps_pkmn["level"])
    yield from compare("fainted", pkmn.hp <= 0, ps_pkmn["hp"] == 0)
    if ps_pkmn["hp"] == 0:
        return

    yield from compare("status", pkmn.status, _none_if_empty(ps_pkmn["status"]))
    yield from compare(
        "ability triggered", pkmn.ability_triggered, ps_pkmn["abilityTriggered"]
    )
    yield from compare(
        "terastallized", pkmn.terastallized, bool(ps_pkmn["terastallized"])
    )
    if not pkmn.unknown_forme:
        yield from compare("types", sorted(pkmn.types), sorted(ps_pkmn["types"]))


def _compare_moves(
    who: str,
    pkmn: Pokemon,
    ps_pkmn: dict,
    all_known: bool,
    pp_known: bool = True,
    maybe_pressured: Counter[str] = Counter(),
) -> Iterator[Mismatch]:
    moves = {
        _move_id(m.name): m.current_pp
        for m in pkmn.moves
        if m.name not in NOT_POKEMON_MOVES
    }
    ps_moves = {m["id"]: m["pp"] for m in ps_pkmn["moves"]}
    # an opponent's hidden power can be known without knowing its type
    if constants.HIDDEN_POWER in moves:
        for name in ps_moves:
            if name.startswith(constants.HIDDEN_POWER):
                moves[name] = moves.pop(constants.HIDDEN_POWER)
                break

    wrong = moves.keys() - ps_moves.keys()
    missing = ps_moves.keys() - moves.keys() if all_known else set()
    if wrong or missing:
        yield Mismatch(
            "{} moves".format(who), pkmn.name, sorted(moves), sorted(ps_moves)
        )
    if not pp_known:
        return
    # one move lost the pp of a z-move that did not reveal it, and another one to pressure
    unattributed = pkmn.used_unknown_z_move
    for name in sorted(moves.keys() & ps_moves.keys()):
        if unattributed and moves[name] - ps_moves[name] in (1, 2):
            unattributed = False
            continue
        # gen3 does not show pressure until the next request that has the pp of the moves
        if 0 <= moves[name] - ps_moves[name] <= maybe_pressured[name]:
            continue
        if moves[name] != ps_moves[name]:
            yield Mismatch(
                "{} pp".format(who),
                "{} {}".format(pkmn.name, name),
                moves[name],
                ps_moves[name],
            )


def _compare_user_pokemon(
    who: str,
    pkmn: Pokemon,
    ps_pkmn: dict,
    own_stats: dict,
    locked_into_move: bool,
    maybe_pressured: Counter[str],
) -> Iterator[Mismatch]:
    yield from _compare_public_pokemon(who, pkmn, ps_pkmn)
    if ps_pkmn["hp"] == 0:
        return

    def compare(name, foul_play, truth):
        if foul_play != truth:
            yield Mismatch("{} {}".format(who, name), pkmn.name, foul_play, truth)

    yield from compare("hp", (pkmn.hp, pkmn.max_hp), (ps_pkmn["hp"], ps_pkmn["maxhp"]))
    yield from compare(
        "item", _none_if_empty(pkmn.item), _none_if_empty(ps_pkmn["item"])
    )
    # gen1-6 requests do not have the current ability, so it is unknown after transforming into a
    # pokemon whose ability is unknown
    # the same goes for gen4 skill swap
    if pkmn.ability is not None or not (
        ps_pkmn["transformed"] or pkmn.original_ability is not None
    ):
        yield from compare(
            "ability", _none_if_empty(pkmn.ability), _none_if_empty(ps_pkmn["ability"])
        )
    if ps_pkmn["teraType"]:
        yield from compare("tera type", pkmn.tera_type, ps_pkmn["teraType"])
    stats = {s: pkmn.stats[constants.STAT_ABBREVIATION_LOOKUPS[s]] for s in STAT_NAMES}
    # a transformed pokemon has the opponent's stats, which foul-play can only estimate. All that
    # can be said is that it should not be using its own
    if not ps_pkmn["transformed"] or stats == own_stats:
        yield from compare("stats", stats, {s: ps_pkmn["stats"][s] for s in STAT_NAMES})
    # a request for a pokemon that is locked into a move only has that move, without its pp
    yield from _compare_moves(
        who,
        pkmn,
        ps_pkmn,
        all_known=not locked_into_move,
        pp_known=not locked_into_move,
        maybe_pressured=maybe_pressured,
    )


def _compare_hp_percentage(who, pkmn: Pokemon, ps_pkmn: dict) -> Iterator[Mismatch]:
    if (
        ps_pkmn["ability"] == "regenerator"
        and pkmn.ability is None
        and not ps_pkmn["active"]
    ):
        # it healed when it switched out, which nobody can see until it is sent out again
        return
    # the opponent's hp is shown as a whole percentage
    fraction = _hp_fraction(pkmn.hp, pkmn.max_hp)
    ps_fraction = _hp_fraction(ps_pkmn["hp"], ps_pkmn["maxhp"])
    if abs(fraction - ps_fraction) > 0.01 + 1 / ps_pkmn["maxhp"]:
        yield Mismatch(
            "{} hp".format(who),
            pkmn.name,
            "{:.1%}".format(fraction),
            "{:.1%}".format(ps_fraction),
        )


def _compare_opponent_pokemon(
    who: str, pkmn: Pokemon, ps_pkmn: dict
) -> Iterator[Mismatch]:
    yield from _compare_public_pokemon(who, pkmn, ps_pkmn)
    if ps_pkmn["hp"] == 0:
        return

    def wrong(name, foul_play, truth):
        return Mismatch("{} {}".format(who, name), pkmn.name, foul_play, truth)

    yield from _compare_hp_percentage(who, pkmn, ps_pkmn)
    yield from _compare_moves(who, pkmn, ps_pkmn, all_known=False)

    ps_item = _none_if_empty(ps_pkmn["item"])
    if pkmn.item == constants.UNKNOWN_ITEM:
        # `can_have_choice_item` is not checked: it is also set when foul-play merely thinks
        # that a choice item is unlikely
        if ps_item in pkmn.impossible_items:
            yield wrong(
                "impossible item {}".format(ps_item),
                "ruled out",
                "has {}".format(ps_item),
            )
    elif _none_if_empty(pkmn.item) != ps_item and not _is_spent_z_crystal(
        _none_if_empty(pkmn.item), ps_item
    ):
        name = "inferred item" if pkmn.item_inferred else "item"
        yield wrong(name, pkmn.item, ps_item)

    ps_ability = _none_if_empty(ps_pkmn["ability"])
    if pkmn.ability is None:
        if ps_ability in pkmn.impossible_abilities:
            yield wrong(
                "impossible ability {}".format(ps_ability),
                "ruled out",
                "has {}".format(ps_ability),
            )
    elif _none_if_empty(pkmn.ability) != ps_ability:
        yield wrong("ability", pkmn.ability, ps_ability)

    if pkmn.tera_type is not None and pkmn.tera_type != ps_pkmn["teraType"]:
        yield wrong("tera type", pkmn.tera_type, ps_pkmn["teraType"])

    # the speed range deliberately ignores that the opponent may have a choice scarf, or an item that
    # makes it move later
    if not ps_pkmn["transformed"]:
        speed = ps_pkmn["stats"]["spe"]
        scarfed = speed * 1.5 if ps_item == constants.CHOICE_SCARF else speed
        slowed = (
            ps_item in constants.SLOWING_ITEMS and pkmn.item == constants.UNKNOWN_ITEM
        )
        if not slowed and (
            pkmn.speed_range.min > scarfed or pkmn.speed_range.max < speed
        ):
            yield wrong("speed range", tuple(pkmn.speed_range), speed)


def _compare_user(battle: Battle, ps: dict, side: str, other: str):
    # what the search sees: foul-play applies the request before every decision
    battler = deepcopy(battle.user)
    battler.update_from_request(battle.request)
    yield from _compare_side("user", battler, ps, side, other)

    active_request = battle.request.active_pokemon_request
    active_is_locked = active_request is not None and len(active_request.moves) == 1

    team = zip(
        [battle.user.active, *battle.user.reserve], [battler.active, *battler.reserve]
    )
    maybe_pressured_moves = [
        m
        for p in [battle.opponent.active, *battle.opponent.reserve]
        for m in p.maybe_pressured_moves
    ]
    for tracked, pkmn in team:
        # `index` is the pokemon's position in the request, which is PS's order
        ps_pkmn = ps["sides"][side]["pokemon"][pkmn.index - 1]
        yield from _compare_user_pokemon(
            "user",
            pkmn,
            ps_pkmn,
            own_stats=battle.request.side.pokemon[pkmn.index - 1].stats,
            locked_into_move=active_is_locked and pkmn is battler.active,
            maybe_pressured=Counter(
                _move_id(m.name)
                for m in maybe_pressured_moves
                if any(m is own for own in tracked.moves)
            ),
        )

        # the request hides mistakes in what was tracked from the protocol messages, but
        # inference uses these values before the request is applied
        if ps_pkmn["hp"] == 0:
            continue
        for name, foul_play, truth in (
            ("hp", tracked.hp, ps_pkmn["hp"]),
            ("status", tracked.status, _none_if_empty(ps_pkmn["status"])),
            ("item", _none_if_empty(tracked.item), _none_if_empty(ps_pkmn["item"])),
            (
                "ability",
                _none_if_empty(tracked.ability),
                _none_if_empty(ps_pkmn["ability"]),
            ),
        ):
            if name == "item" and _is_spent_z_crystal(foul_play, truth):
                continue
            if (
                name == "ability"
                and foul_play is None
                and (ps_pkmn["transformed"] or tracked.original_ability is not None)
                and battle.request.side.pokemon[pkmn.index - 1].ability is None
            ):
                # gen1-6 requests do not have the current ability, see `_compare_user_pokemon`
                continue
            if foul_play != truth:
                yield Mismatch(
                    "user tracked {}".format(name), pkmn.name, foul_play, truth
                )


def _compare_opponent(battle: Battle, ps: dict, side: str, other: str):
    battler = battle.opponent
    ps_active = _active(ps["sides"][side])
    yield from _compare_side("opponent", battler, ps, side, other)

    team = ps["sides"][side]["pokemon"]
    looks_like = team[ps["sides"][side]["looksLike"]]
    # foul-play may have worked out which pokemon is behind the disguise
    if ps_active["hp"] == 0 and ps_active["unknowable"]:
        # it fainted while it was disguised, e.g. from poison: only its replacement shows that
        # something was wrong, by being the pokemon that seemed to have fainted
        pass
    elif not any(_is_same_pokemon(battler.active, p) for p in (looks_like, ps_active)):
        yield Mismatch(
            "opponent active", "", battler.active.name, ps_active["species"][0]
        )
    elif ps_active["disguised"] and ps_active["hp"] > 0:
        # whatever it really is, its hp and status are visible
        yield from _compare_hp_percentage("opponent", battler.active, ps_active)
        if battler.active.status != _none_if_empty(ps_active["status"]):
            yield Mismatch(
                "opponent status",
                battler.active.name,
                battler.active.status,
                ps_active["status"],
            )

    for pkmn in [battler.active, *battler.reserve]:
        ps_pkmn = next((p for p in team if _is_same_pokemon(pkmn, p)), None)
        if ps_pkmn is None:
            yield Mismatch(
                "opponent team",
                pkmn.name,
                pkmn.name,
                sorted(p["species"][0] for p in team),
            )
        elif not ps_pkmn["unknowable"]:
            yield from _compare_opponent_pokemon("opponent", pkmn, ps_pkmn)


def compare(battle: Battle, ps: dict, side: str) -> list[Mismatch]:
    """Everything in `battle`, as seen by the bot playing `side`, that contradicts PS's state"""
    other = constants.ID_LOOKUP[side]
    return [
        *_compare_field(battle, ps),
        *_compare_user(battle, ps, side, other),
        *_compare_opponent(battle, ps, other, side),
    ]


class StateChecker:
    """Checks one bot's state against the PS state that came with each request"""

    def __init__(
        self,
        side: str,
        states: dict[int, dict],
        observer: ProtocolObserver,
        on_mismatch: Callable[[Mismatch, str], None] | None = None,
    ):
        self.side = side
        self.states = states
        self.observer = observer
        self.on_mismatch = on_mismatch
        self.last_checked_rqid = None
        # a mistake usually stays for many turns: only report it when it first appears
        self.known: set[tuple[str, str]] = set()

    def check(self, battle: Battle):
        state = self.states.get(battle.rqid)
        if state is None or battle.rqid == self.last_checked_rqid:
            return
        # nothing has happened yet in team preview, and there are no active pokemon
        if battle.team_preview or state["requestState"] == "teampreview":
            return
        self.last_checked_rqid = battle.rqid

        current = set()
        for mismatch in compare(battle, state, self.side):
            identity = (mismatch.key, mismatch.subject)
            current.add(identity)
            if identity in self.known:
                continue
            example = "turn {}, rqid {}, {}'s view: {}".format(
                state["turn"], battle.rqid, self.side, mismatch
            )
            self.observer.state_mismatch(
                mismatch.key, "foul-play's state contradicts PS's", example
            )
            if self.on_mismatch is not None:
                self.on_mismatch(mismatch, example)
        self.known = current


# each bot runs in its own asyncio task, so per-bot state lives in context variables
STATE_CHECKER: ContextVar[StateChecker] = ContextVar("STATE_CHECKER")
