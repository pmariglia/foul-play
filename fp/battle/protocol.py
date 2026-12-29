import itertools
import re
from copy import deepcopy
from dataclasses import replace
import logging

from fp import constants
from fp.data import all_move_json
from fp.data import pokedex
from fp.battle.state import Pokemon, Battle
from fp.battle.state import LastUsedMove
from fp.battle.state import Move as PokemonMove
from fp.search.poke_engine_helpers import poke_engine_get_damage_rolls
from fp.battle.helpers import (
    normalize_name,
    type_effectiveness_modifier,
)
from fp.battle.helpers import calculate_stats
from fp.battle.protocol_types import EffectKind
from fp.battle.protocol_messages import (
    Ability,
    Activate,
    Anim,
    Boost,
    Cant,
    ClearAllBoost,
    ClearBoost,
    ClearNegativeBoost,
    ClearPositiveBoost,
    CopyBoost,
    CureStatus,
    CureTeam,
    Damage,
    End,
    EndAbility,
    EndItem,
    Fail,
    Faint,
    FieldEnd,
    FieldStart,
    FormeChange,
    Heal,
    Immune,
    Inactive,
    InvertBoost,
    InactiveOff,
    Item,
    Mega,
    Message,
    Miss,
    Move,
    MustRecharge,
    NoInit,
    Prepare,
    Replace,
    SetBoost,
    SetHp,
    SideEnd,
    SideStart,
    SingleTurn,
    Start,
    Status,
    SwapBoost,
    SwapSideConditions,
    Switch,
    Terastallize,
    Transform,
    Turn,
    Unboost,
    Upkeep,
    Weather,
    ZPower,
    RequestMessage,
    parse_line,
    parse_lines,
)
from fp.battle.inference import check_speed_ranges
from fp.battle.inference import check_opponent_hiddenpower
from fp.battle.inference import check_choicescarf
from fp.battle.inference import get_damage_dealt
from fp.battle.inference import get_used_move_id
from fp.battle.inference import restore_sets_proven_by_moves
from fp.battle.inference import update_dataset_possibilities
from fp.battle.inference import check_heavydutyboots
from fp.battle.inference import could_have_ability
from fp.battle.inference import could_ever_have_ability
from fp.battle.inference import item_may_be_suppressed
from fp.battle.inference import neutralizing_gas_is_active


logger = logging.getLogger(__name__)

ITEMS_REVEALED_ON_SWITCH_IN = [
    # only if the pokemon has quarkdrive or protosynthesis
    "boosterenergy",
    "airballoon",
]
ABILITIES_REVEALED_ON_SWITCH_IN = [
    "intimidate",
    "pressure",
    "neutralizinggas",
    "sandstream",
    "drought",
    "drizzle",
    "snowwarning",
]

WEATHER_ABILITIES_REVEALED_ON_SWITCH_IN = {
    "sandstream",
    "drought",
    "drizzle",
    "snowwarning",
}

# moves that are marked with `[from]` even though the pokemon chose them. `[from] Pursuit` is a pursuit
# that hits a pokemon as it switches out
CHOSEN_MOVE_SOURCES = {constants.LOCKED_MOVE, "pursuit"}

ABILITIES_THAT_PREVENT_EATING_BERRIES = (
    "unnerve",
    "asoneglastrier",
    "asonespectrier",
)

TERRAINS = set(constants.Terrain)

# doom desire works like future sight and cannot be used together with it. poke-engine only has
# future sight, which is close enough to expect the hit
FUTURE_MOVES = {constants.FUTURE_SIGHT, "doomdesire"}

PP_RESTORED_BY_BERRY = {"leppaberry": 10, "mysteryberry": 5}

SIDE_CONDITION_DEFAULT_DURATION = {
    constants.REFLECT: 5,
    constants.LIGHT_SCREEN: 5,
    constants.AURORA_VEIL: 5,
    constants.SAFEGUARD: 5,
    constants.MIST: 5,
    constants.TAILWIND: 4,
}


VOLATILES_PASSED_BY_BATON_PASS = {
    constants.SUBSTITUTE,
    constants.LEECH_SEED,
    constants.GASTRO_ACID,
    constants.CONFUSION,
    constants.TAUNT,
    constants.PARTIALLY_TRAPPED,
    "aquaring",
    "charge",
    "curse",
    "embargo",
    "focusenergy",
    "healblock",
    "ingrain",
    "laserfocus",
    "magnetrise",
    "perish4",
    "perish3",
    "perish2",
    "perish1",
    "telekinesis",
}


SLOW_START_TURNS = 5
HEAL_BLOCK_TURNS = 5
PSYCHIC_NOISE_HEAL_BLOCK_TURNS = 2
THROAT_CHOP_TURNS = 2

# the turns that are left of these are counted, for others the turns that have passed
VOLATILES_COUNTED_DOWN = (
    constants.HEAL_BLOCK,
    constants.THROAT_CHOP,
    constants.PARTIALLY_TRAPPED,
)

ONCE_PER_BATTLE_ABILITIES = {"dauntlessshield", "intrepidsword", "battlebond"}


def set_ability_triggered(battle, pkmn, ability: str):
    if (
        battle.gen.has_once_per_battle_abilities
        and ability in ONCE_PER_BATTLE_ABILITIES
    ):
        logger.info("{} used {} for this battle".format(pkmn.name, ability))
        pkmn.ability_triggered = True


def count_down_volatiles(battle, pkmn):
    """To be called at the end of the turn, when the volatiles that ended were removed"""
    for volatile in VOLATILES_COUNTED_DOWN:
        if volatile not in pkmn.volatile_statuses:
            continue
        # in gen1 the turns that have passed are counted when wrap is used
        if (
            volatile == constants.PARTIALLY_TRAPPED
            and battle.gen.partial_trapping_mechanics
        ):
            continue
        # it lasts longer than expected if it is still there, so expect it to end next turn
        pkmn.volatile_status_durations[volatile] = max(
            pkmn.volatile_status_durations[volatile] - 1, 1
        )
        logger.info(
            "{} has {} turns of {} left".format(
                pkmn.name, pkmn.volatile_status_durations[volatile], volatile
            )
        )


def remove_stockpile(pkmn):
    pkmn.volatile_statuses = [
        vs for vs in pkmn.volatile_statuses if not vs.startswith("stockpile")
    ]


def remove_volatile(pkmn, volatile):
    pkmn.volatile_statuses = [vs for vs in pkmn.volatile_statuses if vs != volatile]


def rule_out_lum_berry(battle, pkmn, other_pkmn):
    """To be called when the pokemon would have eaten its lum berry by now"""
    if item_may_be_suppressed(battle, pkmn):
        return
    if other_pkmn is not None and any(
        could_have_ability(other_pkmn, a) for a in ABILITIES_THAT_PREVENT_EATING_BERRIES
    ):
        return

    logger.info(
        "{} is statused or confused, no longer guessing lumberry".format(pkmn.name)
    )
    pkmn.impossible_items.add("lumberry")


def replace_ability(pkmn, ability: str | None, replaced_ability: str | None):
    """To be called when a pokemon has another ability until it switches out"""
    logger.info(
        "{}'s ability was changed from {} to {}".format(
            pkmn.name, replaced_ability, ability
        )
    )
    # it may have been replaced before
    if pkmn.original_ability is None:
        pkmn.original_ability = replaced_ability
    pkmn.ability = ability
    if ability != "truant" and "truant" in pkmn.volatile_statuses:
        remove_volatile(pkmn, "truant")


def swap_abilities(pkmn, other_pkmn, announced: list[str]):
    """`announced` has the new abilities of `pkmn` and `other_pkmn`. gen3/gen4 do not show them"""
    if len(announced) == 2 and all(announced):
        other_ability, ability = (normalize_name(a) for a in announced)
    else:
        ability, other_ability = pkmn.ability, other_pkmn.ability

    # when a pokemon's own ability is unknown it cannot be given back when the pokemon switches out,
    # so it is left unknown
    if ability is not None:
        replace_ability(pkmn, other_ability, ability)
    if other_ability is not None:
        replace_ability(other_pkmn, ability, other_ability)


def loafs_around(pkmn) -> bool:
    """Whether truant makes this pokemon skip every other turn"""
    return constants.GASTRO_ACID not in pkmn.volatile_statuses and (
        pkmn.ability == "truant" or (pkmn.ability is None and pkmn.name == "slaking")
    )


def tried_to_move_with_truant(battle, pkmn):
    if (
        not battle.gen.truant_alternates_end_of_turn
        and loafs_around(pkmn)
        and "truant" not in pkmn.volatile_statuses
    ):
        logger.info("Adding 'truant' to {}'s volatiles".format(pkmn.name))
        pkmn.volatile_statuses.append("truant")


def alternate_truant_at_end_of_turn(battle, side):
    pkmn = side.active
    recharges_next_turn = side.recharges_next_turn
    side.recharges_next_turn = False
    if (
        not battle.gen.truant_alternates_end_of_turn
        or pkmn.hp <= 0
        or not loafs_around(pkmn)
    ):
        return
    if "truant" in pkmn.volatile_statuses:
        logger.info("{} does not loaf around next turn".format(pkmn.name))
        remove_volatile(pkmn, "truant")
    # recharging takes the place of loafing around
    elif not side.switched_in_this_turn and not recharges_next_turn:
        logger.info("{} loafs around next turn".format(pkmn.name))
        pkmn.volatile_statuses.append("truant")


def remove_destiny_bond(pkmn):
    """Destiny bond ends when its user next tries to move, even if something stops it"""
    if constants.DESTINY_BOND in pkmn.volatile_statuses:
        logger.info("Removing destinybond from {}".format(pkmn.name))
        remove_volatile(pkmn, constants.DESTINY_BOND)


def remove_locked_move(pkmn):
    logger.info("{} is no longer locked into its move".format(pkmn.name))
    remove_volatile(pkmn, constants.LOCKED_MOVE)
    pkmn.volatile_status_durations[constants.LOCKED_MOVE] = 0


def release_trapped_pokemon(pkmn):
    """To be called when the pokemon that trapped `pkmn` is no longer active"""
    # no retreat traps its user, it does not depend on the opposing pokemon
    if (
        constants.TRAPPED in pkmn.volatile_statuses
        and constants.NO_RETREAT not in pkmn.volatile_statuses
    ):
        logger.info("{} is no longer trapped".format(pkmn.name))
        remove_volatile(pkmn, constants.TRAPPED)


def unlikely_to_have_choice_item(move_name):
    try:
        move_dict = all_move_json[move_name]
    except KeyError:
        return False

    if (
        constants.BOOSTS in move_dict
        and move_dict[constants.CATEGORY] == constants.MoveCategory.STATUS
    ):
        return True
    elif move_name in ["substitute", "roost", "recover"]:
        return True

    return False


def request(battle, msg: RequestMessage):
    battle_request = msg.request
    logger.debug("Received battle request from server: {}".format(battle_request))
    battle.rqid = battle_request.rqid
    battle.force_switch = bool(battle_request.force_switch)
    battle.wait = battle_request.wait
    battle.request = battle_request


def inactive(battle, msg: Inactive):
    regex_string = r"(\d+) sec this turn"
    if msg.message.startswith(constants.TIME_LEFT):
        capture = re.search(regex_string, msg.message)
        try:
            time_left = int(capture.group(1))
            battle.time_remaining = time_left
            logger.debug("Time left: {}".format(time_left))
        except ValueError:
            logger.warning("{} is not a valid int".format(capture.group(1)))
        except AttributeError:
            logger.warning(
                "'{}' does not match the regex '{}'".format(msg.message, regex_string)
            )


def inactiveoff(battle, _: InactiveOff):
    battle.time_remaining = None


def user_just_switched_into_zoroark(battle, is_drag):
    """
    some truly heinous shit going on here, can we ban this fucker?

    Two scenarios we can detect we are a zoroark:
      1. We switched and the last action we selected starts with `switch zoroark` (to account for both zoroarks)
      2. We were dragged (circle throw, etc) AND the active pkmn on the next turn is zoroark

    is it not sound to check for "we switched or dragged and the request JSON has zoroark as active?"
    No. If we switched into zoroark and then got circle-thrown out then the request JSON would not have
        zoroark as active but our switch needs to have been into zoroark.

    This doesn't need to deal with the first-turn switch-in of the user's Zoroark because the first-turn is
    instantiated from the request
    """

    return (
        # Scenario 1
        (
            not is_drag
            and battle.user.last_selected_move.move.startswith("switch zoroark")
        )
        # Scenario 2
        or (
            is_drag
            and battle.request is not None
            and battle.request.side.pokemon[0].details.species.startswith("Zoroark")
            and battle.request.side.pokemon[0].active
        )
    )


def _booster_energy_is_not_needed(battle, pkmn: Pokemon) -> bool:
    """
    Whether booster energy is not used because the field already activates the pokemon's ability, or
    because the ability is suppressed
    """
    if neutralizing_gas_is_active(battle):
        return True
    return (
        battle.effective_weather == constants.Weather.SUN
        and could_have_ability(pkmn, "protosynthesis")
    ) or (
        battle.field == constants.Terrain.ELECTRIC
        and could_have_ability(pkmn, "quarkdrive")
    )


def switch_or_drag(battle, msg: Switch):
    side = battle.side(msg.pokemon.side)
    other_side = battle.other_side(side)
    if side is battle.opponent:
        side_name = "opponent"
        logger.info("Opponent has switched - clearing the last used move")
    else:
        side_name = "user"
        side.side_conditions[constants.TOXIC_COUNT] = 0

    kwargs = msg.kwargs
    baton_passed_boosts = None
    switch_keep_volatiles = []
    kept_durations = {}
    if side.active is not None:
        # the ability it has right now counts, not the one it gets back by leaving:
        # e.g. regenerator can be traced, or replaced by mummy
        heals_with_regenerator = (
            battle.gen.regenerator_heals_on_switch_out
            and side.active.hp > 0
            and not side.active.fainted
            and side.active.ability == "regenerator"
            and constants.GASTRO_ACID not in side.active.volatile_statuses
            and (
                other_side.active is None
                or other_side.active.hp <= 0
                or other_side.active.ability != "neutralizinggas"
            )
        )
        side.active.revert_temporary_forme()

        # set the pkmn's types back to their original value if the types were changed
        # if the pkmn is terastallized, this does not happen
        if constants.TYPECHANGE in side.active.volatile_statuses:
            original_types = pokedex[side.active.name][constants.TYPES]
            logger.info(
                "{} had it's type changed - changing its types back to {}".format(
                    side.active.name, original_types
                )
            )
            side.active.types = original_types

        # if the target was transformed, reset its transformed attributes
        if constants.TRANSFORM in side.active.volatile_statuses:
            logger.info(
                "{} was transformed. Resetting its transformed attributes".format(
                    side.active.name
                )
            )
            side.active.stats = calculate_stats(
                side.active.base_stats, side.active.level
            )
            side.active.ability = side.active.original_ability
            side.active.moves = side.active.moves_before_transform or []
            side.active.moves_before_transform = None
            side.active.types = pokedex[side.active.name][constants.TYPES]

        side.active.restore_mimic()

        if (
            side.active.original_ability is not None
            and side.active.ability != side.active.original_ability
        ):
            logger.info(
                "{}'s ability was modified to {} - setting it back to {} on switch-out".format(
                    side.active.name, side.active.ability, side.active.original_ability
                )
            )
            side.active.ability = side.active.original_ability
            side.active.original_ability = None

        if kwargs.is_from("batonpass"):
            side.baton_passing = False
            logger.info(
                "Baton passing, preserving boosts: {}".format(dict(side.active.boosts))
            )
            baton_passed_boosts = deepcopy(side.active.boosts)

            switch_keep_volatiles = [
                v
                for v in side.active.volatile_statuses
                if v in VOLATILES_PASSED_BY_BATON_PASS
            ]
            kept_durations = {
                v: side.active.volatile_status_durations[v]
                for v in switch_keep_volatiles
                if side.active.volatile_status_durations[v] > 0
            }
            if (
                battle.gen.baton_pass_passes_trapped
                and constants.TRAPPED in side.active.volatile_statuses
            ):
                logger.info("Baton passing, preserving trapped")
                switch_keep_volatiles.append(constants.TRAPPED)
        elif kwargs.is_from("shedtail"):
            side.shed_tailing = False

            if constants.SUBSTITUTE in side.active.volatile_statuses:
                logger.info("Shed tailing, preserving substitute")
                switch_keep_volatiles.append(constants.SUBSTITUTE)

        if (
            battle.gen.toxic_becomes_poison_on_switch_out
            and side.active.status == constants.Status.TOXIC
        ):
            logger.info("{}'s toxic turned into poison".format(side.active.name))
            side.active.status = constants.Status.POISON

        # gen5 rest turns are reset upon switching
        if (
            battle.gen.rest_turns_reset_on_switch
            and side.active.status == constants.Status.SLEEP
        ):
            if side.active.rest_turns != 0:
                logger.info(
                    "{} switched while asleep and with non-zero rest turns, resetting rest turns to 3".format(
                        side.active.name
                    )
                )
                side.active.rest_turns = 3
            else:
                logger.info(
                    "{} switched while asleep, resetting sleep turns to 0".format(
                        side.active.name
                    )
                )
                side.active.sleep_turns = 0

        # gen3 rest turns are decremented by the number of consecutive sleep talks
        if (
            battle.gen.tracks_consecutive_sleep_talks
            and side.active.status == constants.Status.SLEEP
        ):
            if side.active.rest_turns != 0:
                side.active.rest_turns += side.active.gen_3_consecutive_sleep_talks
                logger.info(
                    "gen3 {} switched with {} consecutive sleep talks. Incrementing rest turns by {}".format(
                        side.active.name,
                        side.active.gen_3_consecutive_sleep_talks,
                        side.active.gen_3_consecutive_sleep_talks,
                    )
                )
            elif side.active.sleep_turns != 0:
                logger.info(
                    "gen3 {} switched with {} consecutive sleep talks. Decrementing sleep turns by {}".format(
                        side.active.name,
                        side.active.gen_3_consecutive_sleep_talks,
                        side.active.gen_3_consecutive_sleep_talks,
                    )
                )
                side.active.sleep_turns -= side.active.gen_3_consecutive_sleep_talks

        side.active.gen_3_consecutive_sleep_talks = 0

        side.active.moves_used_since_switch_in.clear()
        side.active.pressured_moves.clear()
        side.active.acted_since_switch_in = False

        # reset the boost of the pokemon being replaced
        side.active.boosts.clear()

        # reset the volatile statuses of the pokemon being replaced
        side.active.volatile_statuses.clear()
        side.active.volatile_status_durations.clear()

        if other_side.active is not None and not (
            kwargs.is_from("batonpass") and battle.gen.baton_pass_keeps_opponent_trapped
        ):
            release_trapped_pokemon(other_side.active)

        # reset toxic count for this side
        side.side_conditions[constants.TOXIC_COUNT] = 0

        side.side_conditions[constants.PROTECT] = 0
        side.used_protect_this_turn = False

        # if the side is alive and has regenerator, give it back 1/3 of it's maxhp
        if heals_with_regenerator:
            health_healed = int(side.active.max_hp / 3)
            side.active.hp = min(side.active.hp + health_healed, side.active.max_hp)
            logger.info(
                "{} switched out with regenerator. Healing it to {}/{}".format(
                    side.active.name, side.active.hp, side.active.max_hp
                )
            )

    if side_name == "user" and user_just_switched_into_zoroark(battle, msg.is_drag):
        logger.info(
            "User switched/dragged into Zoroark - replacing the message pokemon"
        )
        logger.info("Starting message: {}".format(msg))
        request_zoroark = [
            p
            for p in battle.request.side.pokemon
            if p.details.species.startswith("Zoroark")
        ]
        assert len(request_zoroark) == 1
        request_zoroark = request_zoroark[0]
        msg = replace(
            msg, pokemon=request_zoroark.ident, details=request_zoroark.details
        )
        logger.info("New message: {}".format(msg))

    # check if the pokemon exists in the reserves
    # if it does not, then the newly-created pokemon is used (for formats without team preview)
    nickname = msg.pokemon.nickname
    temp_pkmn = Pokemon.from_details(msg.details, nickname=nickname)
    pkmn = side.find_pokemon_in_reserves(temp_pkmn.name)

    if pkmn is None and side.active is not None and side.active == temp_pkmn:
        # switching a pokemon with itself means that one of the two is a zoroark in disguise
        pkmn = side.active
    elif pkmn is None:
        pkmn = Pokemon.from_details(msg.details, nickname=nickname)

        battle.mode.add_revealed_pokemon(battle, pkmn)

        # some pokemon do not reveal their forme during team preview. Arceus, Silvally, Genesect, etc.
        # if this is the case, they would have been given a flag during team preview, and we can pull them out here
        unknown_forme_pkmn = side.find_reserve_pkmn_by_unknown_forme(temp_pkmn.name)
        if unknown_forme_pkmn:
            side.reserve.remove(unknown_forme_pkmn)
    else:
        if pkmn.name != temp_pkmn.name:
            logger.info("Renaming {} -> {}".format(pkmn.name, temp_pkmn.name))
            pkmn.name = temp_pkmn.name
            # a temporary forme reverts on switch-out and has different stats,
            # e.g. minior-meteor switching back in as minior
            pkmn.set_base_stats(temp_pkmn.base_stats)
            pkmn.types = temp_pkmn.types
            pkmn.stats = calculate_stats(
                pkmn.base_stats, pkmn.level, nature=pkmn.nature, evs=pkmn.evs
            )
        pkmn.nickname = temp_pkmn.nickname

        side.reserve.remove(pkmn)

    condition = msg.condition
    pkmn.revealed = True
    if side is battle.opponent:
        # this could be a zoroark in disguise
        pkmn.remember_before_switch_in()
        battle.ruled_out_sets.opponent_switched_in()
        pkmn.status = condition.status

        new_hp_percentage = condition.fraction
        if (
            # more than rounding can explain
            new_hp_percentage * pkmn.max_hp - pkmn.hp > 1
            and "regenerator"
            in [
                normalize_name(a)
                for a in pokedex[pkmn.name][constants.ABILITIES].values()
            ]
            and pkmn.ability is None
            and battle.gen.regenerator_heals_on_switch_out
        ):
            logger.info(
                "{} switched out with {}% HP but now has {}% HP, setting its ability to regenerator".format(
                    pkmn.name,
                    pkmn.hp / pkmn.max_hp * 100,
                    new_hp_percentage * 100,
                )
            )
            pkmn.ability = "regenerator"
        pkmn.hp = pkmn.max_hp * new_hp_percentage
    else:
        pkmn.hp = condition.hp
        pkmn.max_hp = condition.max_hp

    side.last_used_move = LastUsedMove(
        pokemon_name=None, move="switch {}".format(pkmn.name), turn=battle.turn
    )

    # pkmn != active is a special edge-case for Zoroark
    if side.active is not None and pkmn != side.active:
        side.reserve.append(side.active)

    side.active = pkmn
    side.switched_in_this_turn = True
    side.moved_this_turn = False
    side.recharges_next_turn = False

    if battle.gen.truant_starts_on_switch_in and battle.turn and loafs_around(pkmn):
        logger.info("{} loafs around first".format(pkmn.name))
        pkmn.volatile_statuses.append("truant")

    # zacian-crowned is technically still zacian before switching in for the first time
    # this is handled by set-prediction for the opponent, but for the bot's pkmn we
    # need to re-apply the stats that the P.S. server sends us because prior to the first
    # switch-in the stats would be for zacian, not zacian-crowned
    if side_name == "user" and pkmn.name in ["zaciancrowned", "zamazentacrowned"]:
        battle.user.re_initialize_active_pokemon_from_request(battle.request)

    for ability in ABILITIES_REVEALED_ON_SWITCH_IN:
        if not battle.gen.pressure_revealed_on_switch_in and ability == "pressure":
            # gen3 pressure is not revealed on switch-in, but some pokemon always have it.
            # hidden abilities do not exist yet
            abilities = {
                normalize_name(a)
                for slot, a in pokedex[pkmn.name][constants.ABILITIES].items()
                if slot != "H"
            }
            if pkmn.ability is None and abilities == {"pressure"}:
                reveal_unannounced_pressure(pkmn)
            continue

        if ability == "intimidate" and (
            other_side.active is None or other_side.active.hp <= 0
        ):
            # not announced without a pokemon to intimidate, e.g. after u-turn knocked it out
            continue

        if (
            ability == "intimidate"
            and battle.gen.substitute_hides_intimidate
            and (
                constants.SUBSTITUTE in other_side.active.volatile_statuses
                # nor if this u-turn broke the substitute
                or kwargs.is_from("uturn")
            )
        ):
            continue

        if (
            (
                ability == "sandstream"
                and battle.weather
                in [
                    constants.Weather.SAND,
                    *constants.PRIMAL_WEATHERS,
                ]
            )
            or (
                ability == "drought"
                and battle.weather
                in [
                    constants.Weather.SUN,
                    *constants.PRIMAL_WEATHERS,
                ]
            )
            or (
                ability == "drizzle"
                and battle.weather
                in [
                    constants.Weather.RAIN,
                    *constants.PRIMAL_WEATHERS,
                ]
            )
            or (
                ability == "snowwarning"
                and battle.weather
                in [
                    constants.Weather.HAIL,
                    constants.Weather.SNOW,
                    *constants.PRIMAL_WEATHERS,
                ]
            )
        ):
            logger.info(
                "Not adding {} to {}'s impossible abilities because the weather would not have triggered".format(
                    ability,
                    pkmn.name,
                )
            )
            continue

        if ability not in pkmn.impossible_abilities and (
            other_side.active is not None
            and other_side.active.ability != "neutralizinggas"
        ):
            logger.info(
                "{} switched in, adding {} to impossible abilities".format(
                    pkmn.name, ability
                )
            )
            pkmn.impossible_abilities.add(ability)

    for item in ITEMS_REVEALED_ON_SWITCH_IN:
        if item_may_be_suppressed(battle, pkmn):
            break
        # it is not announced during gravity
        if item == "airballoon" and battle.gravity:
            continue
        if item == "boosterenergy" and (
            _booster_energy_is_not_needed(battle, pkmn)
            or not any(
                could_have_ability(pkmn, a) for a in ("quarkdrive", "protosynthesis")
            )
        ):
            continue
        if item not in pkmn.impossible_items:
            logger.info(
                "{} switched in, adding {} to impossible items".format(pkmn.name, item)
            )
            pkmn.impossible_items.add(item)

    if baton_passed_boosts is not None:
        logger.info(
            "Applying baton passed boosts to {}: {}".format(
                side.active.name, dict(baton_passed_boosts)
            )
        )
        side.active.boosts = baton_passed_boosts
    for volatile in switch_keep_volatiles:
        logger.info("Keeping volatile on switch: {}".format(volatile))
        side.active.volatile_statuses.append(volatile)
    side.active.volatile_status_durations.update(kept_durations)


def sethp(battle, msg: SetHp):
    # |-sethp|p2a: Jellicent|317/403|[from] move: Pain Split|[silent]
    condition = msg.condition
    if battle.is_opponent_side(msg.pokemon.side):
        pkmn = battle.opponent.active
        pkmn.hp = pkmn.max_hp * condition.fraction
    else:
        pkmn = battle.user.active
        pkmn.hp = condition.hp
        pkmn.max_hp = condition.max_hp


def heal(battle, msg: Heal):
    _heal_or_damage(battle, msg)


def damage(battle, msg: Damage):
    _heal_or_damage(battle, msg)

    # damage without a `[from]` is from a move
    if msg.kwargs.from_ is None:
        side = battle.side(msg.pokemon.side)
        battle.other_side(side).last_used_move_is_over = True


def _heal_or_damage(battle, msg: Heal | Damage):
    condition = msg.condition
    kwargs = msg.kwargs
    if battle.is_opponent_side(msg.pokemon.side):
        side = battle.opponent
        other_side = battle.user
        pkmn = battle.opponent.active
        if kwargs.is_from("revivalblessing", EffectKind.MOVE):
            pkmn = side.find_revived_pokemon(msg.pokemon.nickname)
            if pkmn is None:
                # e.g. a zoroark that fainted without its illusion being revealed
                logger.warning(
                    "Unknown pokemon was revived: {}".format(msg.pokemon.nickname)
                )
                return

        # opponent hp is given as a percentage
        if condition.fainted:
            pkmn.hp = 0
        else:
            pkmn.hp = pkmn.max_hp * condition.fraction

    else:
        side = battle.user
        other_side = battle.opponent
        pkmn = battle.user.active
        if kwargs.is_from("revivalblessing", EffectKind.MOVE):
            pkmn = side.find_revived_pokemon(msg.pokemon.nickname)
            if pkmn is None:
                # e.g. a zoroark that fainted without its illusion being revealed
                logger.warning(
                    "Unknown pokemon was revived: {}".format(msg.pokemon.nickname)
                )
                return
        if condition.fainted:
            pkmn.hp = 0
        else:
            pkmn.hp = condition.hp
            pkmn.max_hp = condition.max_hp

    # a revived pokemon comes back without a status
    # and fainting ends its terastallization
    if kwargs.is_from("revivalblessing", EffectKind.MOVE):
        logger.info(
            "{} was revived - clearing its status and terastallization".format(
                pkmn.name
            )
        )
        pkmn.status = None
        pkmn.terastallized = False

    # increase the amount of turns toxic has been active
    if (
        not battle.gen.toxic_count_increments_end_of_turn
        and condition.status == constants.Status.TOXIC
        and kwargs.is_from(constants.Status.POISON)
    ):
        side.side_conditions[constants.TOXIC_COUNT] += 1

    # a berry is gone before it does something, and it may not have been this pokemon's berry
    # |-enditem|p1a: Pelipper|Sitrus Berry|[from] stealeat|[move] Bug Bite|[of] p2a: Illumise
    # |-heal|p2a: Illumise|100/100|[from] item: Sitrus Berry
    from_eaten_berry = kwargs.from_ is not None and kwargs.from_.id.endswith("berry")

    if (
        kwargs.from_ is not None
        and kwargs.from_.kind == EffectKind.ITEM
        and not from_eaten_berry
        and kwargs.of is not None
        and kwargs.of.side == other_side.name
    ):
        # |-damage|p2a: Weedle|50/100|[from] item: Rocky Helmet|[of] p1a: Ferrothorn
        # |-heal|p2a: Heatran|90/100|[from] item: Shell Bell|[of] p1a: Slowbro
        holder = pkmn if isinstance(msg, Heal) else other_side.active
        item = kwargs.from_.id
        logger.info("Setting {}'s item to: {}".format(holder.name, item))
        holder.item = item

    if kwargs.is_from("healingwish"):
        logger.info(
            "{} was healed from healing wish, setting side condition to 0".format(
                side.active.name
            )
        )
        side.side_conditions[constants.HEALING_WISH] = 0

    # healing wish and lunar dance cure status without a '-curestatus' message
    if kwargs.is_from("healingwish") or kwargs.is_from("lunardance"):
        logger.info("Curing {}'s status".format(pkmn.name))
        pkmn.status = None
    if kwargs.is_from("lunardance"):
        logger.info("Restoring the pp of {}'s moves".format(pkmn.name))
        for mv in pkmn.moves:
            mv.current_pp = mv.max_pp
        pkmn.used_unknown_z_move = False

    # set the ability for the other side (the side not taking damage, '-damage' only)
    if (
        kwargs.from_ is not None
        and kwargs.from_.kind == EffectKind.ABILITY
        and kwargs.of is not None
        and kwargs.of.side == other_side.name
        and isinstance(msg, Damage)
    ):
        ability = kwargs.from_.id
        logger.info(
            "Setting {}'s ability to: {}".format(other_side.active.name, ability)
        )
        other_side.active.ability = ability

    # set the ability of the side (the side being healed, '-heal' only)
    if (
        kwargs.from_ is not None
        and kwargs.from_.kind == EffectKind.ABILITY
        and kwargs.of is not None
        and kwargs.of.side == other_side.name
        and isinstance(msg, Heal)
    ):
        ability = kwargs.from_.id
        logger.info("Setting {}'s ability to: {}".format(pkmn.name, ability))
        pkmn.ability = ability

    # give that pokemon an item if this string specifies one
    if (
        kwargs.from_ is not None
        and kwargs.from_.kind == EffectKind.ITEM
        and not from_eaten_berry
        and kwargs.of is None
        and pkmn.item is not None
    ):
        item = kwargs.from_.id
        logger.info("Setting {}'s item to: {}".format(pkmn.name, item))
        pkmn.item = item

    if kwargs.is_from(constants.CONFUSION):
        # a dance copied by dancer can be stopped too, the next move is the pokemon's own
        side.dancer_activated = False
        side.moved_this_turn = True
        remove_destiny_bond(pkmn)
        # glaive rush's drawback ends before the pokemon hits itself
        if constants.GLAIVE_RUSH in pkmn.volatile_statuses:
            logger.info("Removing glaiverush from {}".format(pkmn.name))
            remove_volatile(pkmn, constants.GLAIVE_RUSH)
        tried_to_move_with_truant(battle, pkmn)

    # gen 1 if you are trapping the opponent and hit yourself in confusion, the opponent is released
    if (
        battle.gen.partial_trapping_mechanics
        and kwargs.is_from(constants.CONFUSION)
        and (
            constants.PARTIALLY_TRAPPED in other_side.active.volatile_statuses
            or other_side.active.volatile_status_durations[constants.PARTIALLY_TRAPPED]
            > 0
        )
    ):
        logger.info(
            f"{pkmn.name} hit itself in confusion, releasing partially trapped volatile on {other_side.active.name}"
        )
        remove_volatile(other_side.active, constants.PARTIALLY_TRAPPED)
        other_side.active.volatile_status_durations[constants.PARTIALLY_TRAPPED] = 0


def faint(battle, msg: Faint):
    side = battle.side(msg.pokemon.side)
    side.active.hp = 0
    side.active.revert_temporary_forme()
    release_trapped_pokemon(battle.other_side(side).active)


def fail(battle, msg: Fail):
    # |-fail|p2a: Dragapult|unboost|[from] ability: Clear Body|[of] p2a: Dragapult
    kwargs = msg.kwargs
    if (
        kwargs.from_ is not None
        and kwargs.from_.kind == EffectKind.ABILITY
        and kwargs.of is not None
    ):
        ability_side = battle.side(kwargs.of.side)
        ability = kwargs.from_.id
        logger.info(
            "Setting {}'s ability to: {}".format(ability_side.active.name, ability)
        )
        ability_side.active.ability = ability


# moves that use another move: pressure takes its extra pp from the calling move
MOVE_CALLING_MOVES = {
    "assist",
    "copycat",
    "mefirst",
    "metronome",
    "mirrormove",
    "naturepower",
    "sleeptalk",
}

# pressure only affects moves that target the pokemon that has it
TARGETS_UNAFFECTED_BY_PRESSURE = {
    "self",
    "allySide",
    "allyTeam",
    "allies",
    "adjacentAlly",
    "adjacentAllyOrSelf",
    "foeSide",
}


def _pressure_applies(pkmn, opposing_pkmn, move_name: str) -> bool:
    return (
        opposing_pkmn is not None
        and opposing_pkmn.ability == "pressure"
        and _would_be_pressured(pkmn, opposing_pkmn, move_name)
    )


def _would_be_pressured(pkmn, opposing_pkmn, move_name: str) -> bool:
    """Whether the move loses one more pp if `opposing_pkmn` has pressure"""
    if (
        opposing_pkmn.hp <= 0
        or constants.GASTRO_ACID in opposing_pkmn.volatile_statuses
        or pkmn.ability == "neutralizinggas"
    ):
        return False

    # curse targets the user unless it is a ghost
    if move_name == "curse":
        return pkmn.has_type("ghost")

    move_json = all_move_json.get(move_name)
    # a z-move whose base move is unknown
    if move_json is None:
        return True

    # some moves are affected even though they do not target the opposing pokemon, e.g. stealth rock
    return (
        "mustpressure" in move_json[constants.FLAGS]
        or move_json[constants.TARGET] not in TARGETS_UNAFFECTED_BY_PRESSURE
    )


def _decrement_pp_for_pressure(opposing_pkmn, move_object):
    # the move itself used the last pp
    if move_object.current_pp <= 0:
        return

    move_object.current_pp -= 1
    # this is undone if `opposing_pkmn` turns out to be a zoroark in disguise
    opposing_pkmn.pressured_moves.append(move_object)


def _remember_unannounced_pressure(battle, side, opposing_pkmn, move_object, move_name):
    """
    gen3 does not announce pressure, but the pp that the bot's move lost shows it.
    See `resolve_unannounced_pressure`
    """
    if (
        not battle.gen.pressure_revealed_on_switch_in
        and side is battle.user
        and opposing_pkmn is not None
        and opposing_pkmn.ability is None
        and "pressure" not in opposing_pkmn.impossible_abilities
        and could_have_ability(opposing_pkmn, "pressure")
        and move_object.current_pp > 0
        and _would_be_pressured(side.active, opposing_pkmn, move_name)
    ):
        opposing_pkmn.maybe_pressured_moves.append(move_object)


def reveal_unannounced_pressure(pkmn):
    logger.info("{} has pressure".format(pkmn.name))
    pkmn.ability = "pressure"
    for move_object in pkmn.maybe_pressured_moves:
        _decrement_pp_for_pressure(pkmn, move_object)
    pkmn.maybe_pressured_moves.clear()


def resolve_unannounced_pressure(battle):
    """Compares the pp of the active pokemon's moves to a request that describes the same moment"""
    active_request = battle.request.active_pokemon_request
    if active_request is None or battle.user.active is None:
        return

    opposing_pkmn = [
        p
        for p in (battle.opponent.active, *battle.opponent.reserve)
        if p is not None and p.maybe_pressured_moves
    ]
    for request_move in active_request.moves:
        move_object = battle.user.active.get_move(request_move.id)
        # a pokemon that is locked into a move only has that move, without its pp
        if move_object is None or request_move.pp is None:
            continue
        candidates = [
            p
            for p in opposing_pkmn
            if any(m is move_object for m in p.maybe_pressured_moves)
        ]
        if len(candidates) != 1:
            continue
        if request_move.pp < move_object.current_pp:
            reveal_unannounced_pressure(candidates[0])
        elif request_move.pp == move_object.current_pp:
            logger.info("{} does not have pressure".format(candidates[0].name))
            candidates[0].impossible_abilities.add("pressure")
            candidates[0].maybe_pressured_moves.clear()


def _continues_locked_move(battle, side, pkmn, move_name: str) -> bool:
    """gen2 does not show that a pokemon did not choose its move, so it has to be worked out"""
    if battle.gen.locked_move_is_marked or side.last_used_move.move != move_name:
        return False
    return (
        constants.LOCKED_MOVE in pkmn.volatile_statuses
        or pkmn.volatile_status_durations["rollout"] > 0
        # the second turn of e.g. solar beam
        or (
            move_name in pkmn.volatile_statuses
            and bool(all_move_json.get(move_name, {}).get("flags", {}).get("charge"))
        )
    )


def _apply_unannounced_move_effects(side, move_name: str, kwargs):
    """
    The effects of moves that nothing else in the protocol shows. A failed move has `[still]`:

    |move|p2a: Lopunny|Healing Wish||[still]
    |-fail|p2a: Lopunny
    """
    if "still" in kwargs:
        return

    pkmn = side.active
    if move_name == "healingwish":
        logger.info(
            "{} used healingwish, setting side_condition to 1".format(pkmn.name)
        )
        side.side_conditions[constants.HEALING_WISH] = 1

    elif move_name == "naturalgift":
        if "zeffect" in kwargs or pkmn.item is None:
            return
        if pkmn.item == constants.UNKNOWN_ITEM:
            logger.info("{} used up its berry".format(pkmn.name))
            pkmn.item = None
        else:
            _remove_active_item(side, pkmn.item)

    elif move_name == constants.WISH:
        logger.info(
            "{} used wish - expecting {} health of recovery next turn".format(
                pkmn.name, pkmn.max_hp / 2
            )
        )
        side.wish = (2, pkmn.max_hp / 2)

    elif move_name == "batonpass":
        side.baton_passing = True


def _may_be_blocked_by_copied_dance(battle, side, msg: Move) -> bool:
    """
    A dance copied with dancer locks a choice item into the dance, so the move that was chosen for the
    same turn fails without being used:

    |move|p1a: Gardevoir|Quiver Dance|p1a: Gardevoir|[from] ability: Dancer
    |move|p1a: Gardevoir|Healing Wish||[still]
    |-fail|p1a: Gardevoir
    """
    dance = side.last_copied_dance
    return (
        dance.pokemon_name == side.active.name
        and dance.turn == battle.turn
        and dance.move != msg.move_id
        and "still" in msg.kwargs
        and msg.target is None
        and msg.kwargs.from_ is None
    )


def _forget_choice_lock(side):
    side.last_used_move = LastUsedMove(
        pokemon_name=None,
        move=side.last_used_move.move,
        turn=side.last_used_move.turn,
    )


def move(battle, msg: Move):
    side = battle.side(msg.user.side)
    pkmn = side.active
    opposing_pkmn = battle.other_side(side).active
    battle.user.item_lost_during_move = None
    battle.opponent.item_lost_during_move = None

    side.last_used_move_is_over = side.dancer_activated or (
        msg.kwargs.from_ is not None and msg.kwargs.from_.id not in CHOSEN_MOVE_SOURCES
    )
    battle.other_side(side).last_used_move_is_over = True
    battle.last_announced_move = msg.move_id

    # `used_move` and `move_name` will be the same EXCEPT when an opponent's
    # damaging z-move is used whose base-move cannot be known.
    # e.g. Inferno Overdrive: `|move|p2a: Charizard|Inferno Overdrive|p1a: Venusaur|[zeffect]`
    #  `used_move` would be None in this scenario
    #
    # Note "an opponent's damaging z-move":
    #   If the bot itself used Twinkle Tackle from Moonblast, both will be set to Moonblast
    # a dance copied by dancer is not one of the pokemon's moves:
    # it uses no pp and does not lock the pokemon into it
    if side.dancer_activated:
        side.dancer_activated = False
        if "still" not in msg.kwargs:
            side.last_copied_dance = LastUsedMove(pkmn.name, msg.move_id, battle.turn)
        logger.info(
            "{} copied {} with dancer, not adding it to its moves".format(
                pkmn.name, msg.move_id
            )
        )
        return

    used_move = get_used_move_id(battle, msg)
    move_name = used_move if used_move is not None else msg.move_id
    kwargs = msg.kwargs
    from_sleeptalk = kwargs.is_from("sleeptalk")

    # can only do zoroark check if we know the used_move
    if used_move is not None:
        zoroark_from_reserves = side.find_pokemon_in_reserves(
            "zoroark"
        ) or side.find_pokemon_in_reserves("zoroarkhisui")

        pkmn = battle.mode.check_zoroark_from_move(
            battle, side, pkmn, msg, used_move, zoroark_from_reserves
        )

    if from_sleeptalk and battle.gen.tracks_consecutive_sleep_talks:
        pkmn.gen_3_consecutive_sleep_talks += 1
        logger.info(
            "{} gen3 consecutive sleep talks: {}".format(
                pkmn.name, pkmn.gen_3_consecutive_sleep_talks
            )
        )
    elif move_name != "sleeptalk":
        pkmn.gen_3_consecutive_sleep_talks = 0

    # in gen1, if you successfully hit with a partially trapping move, the volatile is applied here
    # cannot use the 'cant' message because a slow wrap still needs the volatile/duration applied
    # e.g. |move|p1a: Dragonite|Wrap|p2a: Tauros|
    # does not activate on a miss: |move|p1a: Dragonite|Wrap|p2a: Tauros|[miss]
    if (
        battle.gen.partial_trapping_mechanics
        and all_move_json.get(move_name, {}).get(constants.VOLATILE_STATUS)
        == constants.PARTIALLY_TRAPPED
        and "miss" not in kwargs
    ):
        opposing_pkmn.volatile_status_durations[constants.PARTIALLY_TRAPPED] += 1
        if constants.PARTIALLY_TRAPPED not in opposing_pkmn.volatile_statuses:
            opposing_pkmn.volatile_statuses.append(constants.PARTIALLY_TRAPPED)

        logger.info(
            f"{pkmn.name} successfully used Wrap, incrementing partially trapped volatile on "
            f"{opposing_pkmn.name} to {opposing_pkmn.volatile_status_durations[constants.PARTIALLY_TRAPPED]}"
        )

    # in gen1 if you just moved, you are released from partially trapped
    if battle.gen.partial_trapping_mechanics and (
        pkmn.volatile_status_durations[constants.PARTIALLY_TRAPPED] > 0
        or constants.PARTIALLY_TRAPPED in pkmn.volatile_statuses
    ):
        logger.info(f"{pkmn.name} used a move, removing partially trapped volatile")
        remove_volatile(pkmn, constants.PARTIALLY_TRAPPED)
        pkmn.volatile_status_durations[constants.PARTIALLY_TRAPPED] = 0

    # gen1 stat modification glitches.
    # swordsdance and agility nullify the effects of burn and paralysis respectively
    # This is implemented by setting a custom volatile
    if battle.gen.stat_modification_glitches:
        if (
            move_name == "swordsdance" or move_name == "meditate"
        ) and pkmn.status == constants.Status.BURN:
            logger.info(
                "{} used swordsdance with burn, nullifying the effects of burn".format(
                    pkmn.name
                )
            )
            pkmn.volatile_statuses.append("gen1burnnullify")
        elif move_name == "agility" and pkmn.status == constants.Status.PARALYZED:
            logger.info(
                "{} used agility while paralyzed, nullifying the effects of paralysis".format(
                    pkmn.name
                )
            )
            pkmn.volatile_statuses.append("gen1paralysisnullify")

    if kwargs.from_ is not None and kwargs.from_.id in MOVE_CALLING_MOVES:
        calling_move = pkmn.get_move(kwargs.from_.id)
        if calling_move is not None and _pressure_applies(
            pkmn, opposing_pkmn, move_name
        ):
            logger.info(
                "Decrementing the PP of {}'s {} because of pressure".format(
                    pkmn.name, calling_move.name
                )
            )
            _decrement_pp_for_pressure(opposing_pkmn, calling_move)
        elif calling_move is not None:
            _remember_unannounced_pressure(
                battle, side, opposing_pkmn, calling_move, move_name
            )

    # the rest is about the move that the pokemon chose, but a called move has the same effects
    if from_sleeptalk or (
        kwargs.from_ is not None and kwargs.from_.id in MOVE_CALLING_MOVES
    ):
        _apply_unannounced_move_effects(side, move_name, kwargs)

    if from_sleeptalk:
        move_object = pkmn.get_move(move_name)
        if move_object is None and used_move is not None:
            pkmn.add_move(move_name)
            logger.info(
                "Added unrevealed {} to {}'s moves because it was called by sleeptalk".format(
                    move_name, pkmn.name
                )
            )
        return

    elif kwargs.from_ is not None and kwargs.from_.id not in CHOSEN_MOVE_SOURCES:
        if kwargs.from_.kind == EffectKind.ABILITY:
            ability = kwargs.from_.id
            logger.info("Setting {}'s ability to: {}".format(pkmn.name, ability))
            pkmn.ability = ability
        return

    side.moved_this_turn = True
    remove_destiny_bond(pkmn)
    # |move|p1a: Slaking|Earthquake|p2a: Heatran
    tried_to_move_with_truant(battle, pkmn)

    # glaive rush's drawback ends silently when the pokemon next tries to move
    if constants.GLAIVE_RUSH in pkmn.volatile_statuses:
        logger.info("Removing glaiverush from {}".format(pkmn.name))
        remove_volatile(pkmn, constants.GLAIVE_RUSH)

    if (
        constants.ENCORE in pkmn.volatile_statuses
        and not battle.gen.taunt_and_encore_extended_after_moving
    ):
        pkmn.volatile_status_durations[constants.ENCORE] += 1
        logger.info(
            "Incrementing encore duration for {} to {}".format(
                pkmn.name, pkmn.volatile_status_durations[constants.ENCORE]
            )
        )

    continues_locked_move = kwargs.is_from(
        constants.LOCKED_MOVE
    ) or _continues_locked_move(battle, side, pkmn, move_name)

    # the second turn of a preparation move like Phantom Force ends its volatile status
    # other moves do not end the volatile they share a name with, e.g. substitute, uproar, or using
    # confusion while confused
    if move_name in pkmn.volatile_statuses and all_move_json.get(move_name, {}).get(
        "flags", {}
    ).get("charge"):
        logger.info("Removing volatile status {} from {}".format(move_name, pkmn.name))
        remove_volatile(pkmn, move_name)

    if move_name == "struggle":
        logger.info("Not adding struggle to {}'s moves".format(pkmn.name))
        return

    # if used_move is None then we don't know what the opponent used: don't add a move
    if used_move is not None:
        pkmn.moves_used_since_switch_in.add(move_name)

    # add the move to it's moves if it hasn't been seen
    # decrement the PP by one, and by one more if it is affected by pressure
    # if the move is unknown, do nothing
    move_object = pkmn.get_move(move_name)
    if used_move is None:
        logger.info(
            "{} used {} without revealing which move it came from".format(
                pkmn.name, move_name
            )
        )
        pkmn.used_unknown_z_move = True
    elif move_object is None:
        move_object = pkmn.add_move(move_name)
    else:
        logger.info("{} already has the move {}".format(pkmn.name, move_name))
    pkmn.forget_moves_of_undetected_zoroark()

    may_be_blocked = _may_be_blocked_by_copied_dance(battle, side, msg)
    if may_be_blocked and pkmn.item in constants.CHOICE_ITEMS:
        logger.info(
            "{} is locked into {}, it did not use {}".format(
                pkmn.name, side.last_copied_dance.move, move_name
            )
        )
        pkmn.acted_since_switch_in = True
        _forget_choice_lock(side)
        return

    # a move that locks the pokemon into it only uses pp on the turn that it was selected
    # e.g. outrage, or the second turn of solar beam
    if used_move is not None and move_object is not None and not continues_locked_move:
        move_object.current_pp -= 1
        if _pressure_applies(pkmn, opposing_pkmn, move_name):
            logger.info("{}'s {} is affected by pressure".format(pkmn.name, move_name))
            _decrement_pp_for_pressure(opposing_pkmn, move_object)
        else:
            _remember_unannounced_pressure(
                battle, side, opposing_pkmn, move_object, move_name
            )

    # if this pokemon used two different moves without switching,
    # set a flag to signify that it cannot have a choice item
    # transform replaces the user's moves, which ends the choice lock on it
    # trick and switcheroo end it as well: receiving a choice item resets the choice lock
    if (
        side is battle.opponent
        and used_move is not None
        and side.last_used_move.pokemon_name == side.active.name
        and side.last_used_move.move != move_name
        and side.last_used_move.move != "transform"
        and side.last_used_move.move not in constants.ITEM_SWAPPING_MOVES
    ):
        logger.info(
            "{} used two different moves - it cannot have a choice item".format(
                pkmn.name
            )
        )
        pkmn.can_have_choice_item = False
        if pkmn.item in constants.CHOICE_ITEMS and pkmn.item_inferred:
            logger.warning(
                "{} has a choice item, but used two different moves - setting it's item to UNKNOWN".format(
                    pkmn.name
                )
            )
            pkmn.item = constants.UNKNOWN_ITEM

    if unlikely_to_have_choice_item(move_name):
        logger.info(
            "{} using {} makes it unlikely to have a choice item. Setting can_have_choice_item to False".format(
                pkmn.name, move_name
            )
        )
        pkmn.can_have_choice_item = False

    try:
        if (
            all_move_json[move_name][constants.CATEGORY]
            == constants.MoveCategory.STATUS
        ):
            logger.info(
                "{} used a status-move. Adding `assaultvest` to impossible items".format(
                    pkmn.name
                )
            )
            pkmn.impossible_items.add(constants.ASSAULT_VEST)
    except KeyError:
        pass

    if not from_sleeptalk:
        pkmn.acted_since_switch_in = True

    logger.info("Setting {}'s last used move: {}".format(pkmn.name, move_name))
    if not from_sleeptalk:
        side.last_used_move = LastUsedMove(
            pokemon_name=pkmn.name,
            move=(
                move_name if move_name in all_move_json else constants.DO_NOTHING_MOVE
            ),
            turn=battle.turn,
        )

    # using another move next turn does not mean that it has no choice item
    if may_be_blocked:
        _forget_choice_lock(side)

    _apply_unannounced_move_effects(side, move_name, kwargs)


def setboost(battle, msg: SetBoost):
    pkmn = battle.side(msg.pokemon.side).active
    stat = constants.STAT_ABBREVIATION_LOOKUPS[msg.stat]
    amount = msg.amount

    pkmn.boosts[stat] = amount


def boost(battle, msg: Boost):
    pkmn = battle.side(msg.pokemon.side).active
    stat = constants.STAT_ABBREVIATION_LOOKUPS[msg.stat]
    amount = msg.amount

    pkmn.boosts[stat] = min(pkmn.boosts[stat] + amount, constants.MAX_BOOSTS)
    logger.info(
        "{}'s {} was boosted by {} to {}".format(
            pkmn.name, stat, amount, pkmn.boosts[stat]
        )
    )


def unboost(battle, msg: Unboost):
    pkmn = battle.side(msg.pokemon.side).active
    stat = constants.STAT_ABBREVIATION_LOOKUPS[msg.stat]
    amount = msg.amount

    pkmn.boosts[stat] = max(pkmn.boosts[stat] - amount, -1 * constants.MAX_BOOSTS)
    logger.info(
        "{}'s {} was unboosted by {} to {}".format(
            pkmn.name, stat, amount, pkmn.boosts[stat]
        )
    )


def status(battle, msg: Status):
    side = battle.side(msg.pokemon.side)
    other_side = battle.other_side(side)
    pkmn = side.active

    kwargs = msg.kwargs
    if kwargs.from_ is not None and kwargs.from_.kind == EffectKind.ITEM:
        pkmn.item = kwargs.from_.id

    if msg.status == constants.Status.SLEEP:
        if kwargs.is_from("rest", EffectKind.MOVE):
            logger.info("Setting rest_turns to 3 for {}".format(pkmn.name))
            pkmn.rest_turns = 3
        else:
            logger.info("Setting sleep_turns to 0 for {}".format(pkmn.name))
            pkmn.sleep_turns = 0

    status_name = msg.status
    logger.info("{} got status: {}".format(pkmn.name, status_name))
    pkmn.status = status_name

    # a pokemon can be badly poisoned and use rest, which replaces the status without curing it
    side.side_conditions[constants.TOXIC_COUNT] = 0
    side.toxic_orb_activated_this_turn = kwargs.is_from("toxicorb", EffectKind.ITEM)

    if status_name is not None and not battle.gen.berries_wait_for_forced_switches:
        rule_out_lum_berry(battle, pkmn, other_side.active)

    # |-status|p1a: Caterpie|brn|[from] ability: Flame Body|[of] p2a: Caterpie
    if (
        kwargs.from_ is not None
        and kwargs.from_.kind == EffectKind.ABILITY
        and kwargs.of is not None
        and kwargs.of.side == other_side.name
    ):
        ability = kwargs.from_.id
        logger.info("Setting {}'s ability to: {}".format(pkmn.name, ability))
        other_side.active.ability = ability


def activate(battle, msg: Activate):
    side = battle.side(msg.pokemon.side)
    pkmn = side.active
    other_pkmn = battle.other_side(side).active

    effect = msg.effect
    kwargs = msg.kwargs

    if effect.id == constants.SUBSTITUTE and "damage" in kwargs:
        logger.info(
            "{}'s substitute took damage, setting substitute_hit to True".format(
                pkmn.name
            )
        )
        pkmn.substitute_hit = True

    # |-activate|p1a: Iron Thorns|ability: Quark Drive
    # |-activate|p1a: Iron Thorns|ability: Quark Drive|[fromitem]
    if (
        effect.id in ("quarkdrive", "protosynthesis")
        and "fromitem" not in kwargs
        and not pkmn.acted_since_switch_in
    ):
        # both sides switched in, and the opposing pokemon changed the field after `switch_or_drag`
        # ruled the item out
        pkmn.impossible_items.discard("boosterenergy")

    # |-activate|p2a: Pawmot|item: Leppa Berry|Revival Blessing|[consumed]
    if effect.id in PP_RESTORED_BY_BERRY and msg.args:
        restored_move = pkmn.get_move(normalize_name(msg.args[0]))
        if restored_move is not None:
            restored_pp = PP_RESTORED_BY_BERRY[effect.id]
            if pkmn.ability == "ripen":
                restored_pp *= 2
            restored_move.current_pp = min(
                restored_move.current_pp + restored_pp, restored_move.max_pp
            )
            logger.info(
                "{}'s {} has {} pp after eating {}".format(
                    pkmn.name,
                    restored_move.name,
                    restored_move.current_pp,
                    effect.id,
                )
            )

    # |-activate|p2a: Great Tusk|move: Spite|Knock Off|4
    if effect.id in ("spite", "eeriespell") and len(msg.args) >= 2:
        spited_move = pkmn.get_move(normalize_name(msg.args[0]))
        if spited_move is not None:
            spited_move.current_pp = max(0, spited_move.current_pp - int(msg.args[1]))
            logger.info(
                "{}'s {} has {} pp left after {}".format(
                    pkmn.name, spited_move.name, spited_move.current_pp, effect.id
                )
            )

    # |-activate|p2a: Garchomp|move: Grudge|Outrage
    if effect.id == "grudge" and msg.args:
        drained_move = pkmn.get_move(normalize_name(msg.args[0]))
        if drained_move is not None:
            drained_move.current_pp = 0
            logger.info(
                "{}'s {} has no pp left after grudge".format(
                    pkmn.name, drained_move.name
                )
            )

    # gen1-4: |-activate|p2a: Wobbuffet|move: Mimic|Spikes
    if effect.id == "mimic" and msg.args:
        pkmn.mimic_move(
            normalize_name(msg.args[0]), 5 if battle.gen.mimic_copies_5_pp else None
        )

    # |-activate|p1a: Aggron|trapped
    if effect.id == constants.TRAPPED and (
        constants.TRAPPED not in pkmn.volatile_statuses
    ):
        logger.info("{} is trapped".format(pkmn.name))
        pkmn.volatile_statuses.append(constants.TRAPPED)

    # |-activate|p1a: Sylveon|move: Phantom Force|[broken]
    # |-activate|p1a: Sylveon|move: Feint
    if battle.gen.breaking_protect_resets_count and (
        "broken" in kwargs or effect.id == "feint"
    ):
        logger.info("{}'s protect was broken, resetting protect".format(pkmn.name))
        side.side_conditions[constants.PROTECT] = 0
        side.used_protect_this_turn = False

    # |-activate|p2a: Gengar|move: Poltergeist|Leftovers
    if effect.kind == EffectKind.MOVE and effect.id == "poltergeist":
        item = normalize_name(msg.args[0])
        logger.info("{} has the item {}".format(pkmn.name, item))
        pkmn.item = item

    # the longer a pokemon has been confused, the more likely it is that the confusion ends
    # |-activate|p2a: Slowking|confusion
    if effect.id == constants.CONFUSION:
        pkmn.volatile_status_durations[constants.CONFUSION] += 1
        logger.info(
            "Incrementing confusion duration for {} to {}".format(
                pkmn.name, pkmn.volatile_status_durations[constants.CONFUSION]
            )
        )

    # gen5+: |-activate|p1a: Dusclops|Skill Swap|Overgrow|Pressure|[of] p2a: Venusaur
    # gen3/gen4: |-activate|p1a: Dusclops|Skill Swap|||[of] p2a: Venusaur
    if effect.id == "skillswap":
        swap_abilities(pkmn, other_pkmn, msg.args)

    if effect.kind == EffectKind.ABILITY:
        ability = effect.id
        logger.info("Setting {}'s ability to {}".format(pkmn.name, ability))
        pkmn.ability = ability

        # |-activate|p1a: Greninja|ability: Battle Bond
        set_ability_triggered(battle, pkmn, ability)

        # |-activate|p1a: Gardevoir|ability: Dancer
        # |move|p1a: Gardevoir|Quiver Dance||[still]
        if ability == "dancer":
            side.dancer_activated = True

        if ability in ["mummy", "lingeringaroma"]:
            # |-activate|p2a: Cofagrigus|ability: Mummy|p1a: Garchomp|[ability] Rough Skin
            original_ability = normalize_name(kwargs.get("ability"))
            replace_ability(other_pkmn, ability, original_ability)

    elif effect.kind == EffectKind.ITEM and "consumed" not in kwargs:
        item = effect.id
        logger.info("Setting {}'s item to {}".format(pkmn.name, item))
        pkmn.item = item

    if effect.kind == EffectKind.MOVE:
        move_name = effect.id
        if (
            move_name in all_move_json
            and all_move_json[move_name].get("volatileStatus")
            == constants.PARTIALLY_TRAPPED
        ):
            logger.info("{} was partially trapped by {}".format(pkmn.name, move_name))
            pkmn.volatile_statuses.append(constants.PARTIALLY_TRAPPED)
            pkmn.volatile_status_durations[constants.PARTIALLY_TRAPPED] = (
                battle.gen.partial_trapping_turns
            )


def anim(battle, msg: Anim):
    pkmn = battle.side(msg.pokemon.side).active

    anim_name = normalize_name(msg.move)
    if anim_name in pkmn.volatile_statuses:
        logger.info(
            "Removing volatile status {} from {} because of -anim".format(
                anim_name, pkmn.name
            )
        )
        remove_volatile(pkmn, anim_name)


def prepare(battle, msg: Prepare):
    pkmn = battle.side(msg.pokemon.side).active

    being_prepared = normalize_name(msg.move)

    # chilly reception's volatile only announces the move and ends with the turn,
    # it does nothing that needs to be tracked
    # |-prepare|p1a: Slowking|Chilly Reception|[premajor]
    if being_prepared == "chillyreception":
        return

    if being_prepared in pkmn.volatile_statuses:
        logger.warning(
            "{} already has the volatile status {}".format(pkmn.name, being_prepared)
        )
    else:
        logger.info(
            "Adding the volatile status {} to {}".format(being_prepared, pkmn.name)
        )
        pkmn.volatile_statuses.append(being_prepared)


def terastallize(battle, msg: Terastallize):
    pkmn = battle.side(msg.pokemon.side).active

    pkmn.terastallized = True
    pkmn.tera_type = normalize_name(msg.tera_type)
    logger.info(
        "{} terastallized. Tera type: {}, Original types: {}".format(
            pkmn.name, pkmn.tera_type, pkmn.types
        )
    )


def start_volatile_status(battle, msg: Start):
    side = battle.side(msg.pokemon.side)
    pkmn = side.active

    effect = msg.effect
    kwargs = msg.kwargs
    volatile_status = effect.id

    # for some reason futuresight is sent with the `-start` message
    # `-start` is typically reserved for volatile statuses
    if volatile_status in FUTURE_MOVES:
        side.future_sight = (3, pkmn.name)
        return

    # gen5+: |-start|p2a: Clefable|Mimic|Spikes
    if volatile_status == "mimic":
        if msg.args:
            pkmn.mimic_move(normalize_name(msg.args[0]), None)
        return

    # |-start|p1a: Pelipper|stockpile2
    if volatile_status.startswith("stockpile"):
        remove_stockpile(pkmn)

    # gen7+ PS shows the active pokemon's types at the end of every turn. For the bot's own
    # disguised zoroark those are the types of the pokemon it is disguised as, not its own
    # |-start|p2a: Dunsparce|typechange|Ground|[silent]
    if (
        volatile_status == constants.TYPECHANGE
        and side is battle.user
        and pkmn.nickname is not None
        and msg.pokemon.nickname != pkmn.nickname
    ):
        logger.info(
            "Ignoring typechange for {}'s disguise {}".format(
                pkmn.name, msg.pokemon.nickname
            )
        )
        return

    # PS cannot change a terastallized pokemon's types, but burn up and double shock still show it
    # |-start|p2a: Pawmot|typechange|Electric|[from] move: Double Shock
    if volatile_status == constants.TYPECHANGE and pkmn.terastallized:
        logger.info("Ignoring typechange for {}: it is terastallized".format(pkmn.name))
        return

    if volatile_status.startswith("perish"):
        logger.info(
            "{} got {}. Removing other `perish` volatiles".format(
                pkmn.name, volatile_status
            )
        )
        logger.info("Starting volatiles: {}".format(pkmn.volatile_statuses))
        pkmn.volatile_statuses = [
            vs for vs in pkmn.volatile_statuses if not vs.startswith("perish")
        ]
        pkmn.volatile_statuses.append(volatile_status)
        logger.info("Ending volatiles: {}".format(pkmn.volatile_statuses))
        return

    if volatile_status not in pkmn.volatile_statuses:
        logger.info(
            "Starting the volatile status {} on {}".format(volatile_status, pkmn.name)
        )
        pkmn.volatile_statuses.append(volatile_status)

    if volatile_status == constants.SUBSTITUTE:
        if kwargs.is_from("shedtail", EffectKind.MOVE):
            logger.info(
                "{} started a substitute from shed tail - setting shed_tailing to True".format(
                    pkmn.name
                )
            )
            side.shed_tailing = True
        logger.info(
            "{} started a substitute - setting substitute_hit to False".format(
                pkmn.name
            )
        )
        pkmn.substitute_hit = False

    if volatile_status == constants.SLOW_START:
        logger.info(
            "{} started slow start - setting slow_start to {}".format(
                pkmn.name, SLOW_START_TURNS
            )
        )
        pkmn.volatile_status_durations[constants.SLOW_START] = SLOW_START_TURNS

    # the turn it starts in does not count for a pokemon that has already moved
    if (
        volatile_status in (constants.TAUNT, constants.ENCORE)
        and battle.gen.taunt_and_encore_extended_after_moving
    ):
        pkmn.volatile_status_durations[volatile_status] = (
            -1 if side.moved_this_turn else 0
        )

    if volatile_status == constants.HEAL_BLOCK:
        pkmn.volatile_status_durations[constants.HEAL_BLOCK] = (
            PSYCHIC_NOISE_HEAL_BLOCK_TURNS
            if battle.last_announced_move == "psychicnoise"
            else HEAL_BLOCK_TURNS
        )

    # |-start|p1a: Primarina|Throat Chop|[silent]
    if volatile_status == constants.THROAT_CHOP:
        pkmn.volatile_status_durations[constants.THROAT_CHOP] = THROAT_CHOP_TURNS

    if volatile_status == constants.CONFUSION:
        pkmn.volatile_status_durations[constants.CONFUSION] = 0
        if not battle.gen.berries_wait_for_forced_switches:
            rule_out_lum_berry(battle, pkmn, battle.other_side(side).active)
        # gen2: |-start|p1a: Snorlax|confusion|[silent]
        if "fatigue" in kwargs or (
            not battle.gen.locked_move_is_marked
            and "silent" in kwargs
            and constants.LOCKED_MOVE in pkmn.volatile_statuses
        ):
            logger.info(
                "{} got confused from fatigue, removing lockedmove from volatile statuses".format(
                    pkmn.name
                )
            )
            remove_locked_move(pkmn)

    if volatile_status == constants.DYNAMAX:
        pkmn.hp *= 2
        pkmn.max_hp *= 2
        logger.info(
            "{} started dynamax - doubling their HP to {}/{}".format(
                pkmn.name, pkmn.hp, pkmn.max_hp
            )
        )

    if effect.kind == EffectKind.ABILITY:
        pkmn.ability = volatile_status

    # |-start|p1a: Greninja|typechange|Water|[from] ability: Protean
    if (
        kwargs.from_ is not None
        and kwargs.from_.kind == EffectKind.ABILITY
        and kwargs.of is None
    ):
        pkmn.ability = kwargs.from_.id

    if volatile_status == constants.TYPECHANGE:
        # |-start|p1a: Starmie|typechange|[from] move: Reflect Type|[of] p2a: Dragapult
        if kwargs.is_from("reflecttype", EffectKind.MOVE) and kwargs.of is not None:
            new_types = deepcopy(battle.side(kwargs.of.side).active.types)
        else:
            # |-start|p1a: Greninja|typechange|Water|[from] ability: Protean
            new_types = [normalize_name(t) for t in msg.args[0].split("/")]

        logger.info("Setting {}'s types to {}".format(pkmn.name, new_types))
        pkmn.types = new_types


def end_volatile_status(battle, msg: End):
    pkmn = battle.side(msg.pokemon.side).active

    kwargs = msg.kwargs
    volatile_status = msg.effect.id
    if volatile_status == constants.SUBSTITUTE:
        logger.info("Substitute ended for {}".format(pkmn.name))
        pkmn.substitute_hit = False

    if volatile_status == "protosynthesis" or volatile_status == "quarkdrive":
        for vs in pkmn.volatile_statuses:
            if vs.startswith(volatile_status):
                logger.info("Removing {} from {}".format(vs, pkmn.name))
                pkmn.volatile_statuses.remove(vs)
    elif constants.PARTIALLY_TRAPPED in kwargs:
        remove_volatile(pkmn, constants.PARTIALLY_TRAPPED)
        pkmn.volatile_status_durations[constants.PARTIALLY_TRAPPED] = 0
    elif volatile_status == "illusion":
        # |replace|p1a: Zoroark|Zoroark, L84, M
        # |-end|p1a: Zoroark|Illusion
        # illusion is never started as a volatile, this avoids a warning
        logger.info("Illusion ended for {}".format(pkmn.name))
    elif volatile_status == "stockpile":
        # |-end|p1a: Pelipper|Stockpile
        logger.info("Stockpile ended for {}".format(pkmn.name))
        remove_stockpile(pkmn)
    elif volatile_status in FUTURE_MOVES:
        # |-start|p2a: Slowking|move: Future Sight
        # |-end|p1a: Grumpig|move: Future Sight
        # futuresight is tracked as a side's counter decremented in `upkeep`, not a volatile.
        # The `-end` is the attack landing on its target, this avoids a warning
        logger.info("Future sight landed on {}".format(pkmn.name))
    elif volatile_status not in pkmn.volatile_statuses:
        logger.warning(
            "{} does not have the volatile status '{}'. Volatiles: {}".format(
                pkmn, volatile_status, pkmn.volatile_statuses
            )
        )
    else:
        logger.info(
            "Removing the volatile status {} from {}".format(volatile_status, pkmn.name)
        )
        remove_volatile(pkmn, volatile_status)
        if volatile_status in pkmn.volatile_status_durations:
            pkmn.volatile_status_durations[volatile_status] = 0
            logger.info(
                "Setting {}'s {} duration to 0".format(pkmn.name, volatile_status)
            )
        if volatile_status == constants.DYNAMAX:
            pkmn.hp /= 2
            pkmn.max_hp /= 2
            logger.info(
                "{} ended dynamax - halving their HP to {}/{}".format(
                    pkmn.name, pkmn.hp, pkmn.max_hp
                )
            )


def curestatus(battle, msg: CureStatus):
    side = battle.side(msg.pokemon.side)

    ident = msg.pokemon
    pkmn_name = ident.nickname
    pkmn_by_nickname = next(
        (p for p in [side.active] + side.reserve if p.nickname == ident.nickname),
        None,
    )

    if ident.is_active or normalize_name(pkmn_name) == side.active.name:
        pkmn = side.active
    elif pkmn_by_nickname is not None:
        pkmn = pkmn_by_nickname
    else:
        try:
            pkmn = next(
                filter(lambda x: x.name == normalize_name(pkmn_name), side.reserve)
            )
        except StopIteration:
            logger.warning(
                "The pokemon {} does not exist in the party, defaulting to the active pokemon".format(
                    normalize_name(pkmn_name)
                )
            )
            pkmn = side.active

    # even if rest wasn't the cause of sleep, this should be set to 0
    if pkmn.status == constants.Status.SLEEP:
        logger.info(
            "{} is being cured of sleep, setting rest_turns & sleep_turns to 0".format(
                pkmn.name
            )
        )
        pkmn.rest_turns = 0
        pkmn.sleep_turns = 0
    elif pkmn.status == constants.Status.TOXIC:
        side.side_conditions[constants.TOXIC_COUNT] = 0

    pkmn.status = None


def cureteam(battle, msg: CureTeam):
    """Cure every pokemon on the opponent's team of it's status"""
    side = battle.side(msg.pokemon.side)

    side.active.status = None
    for pkmn in filter(lambda p: isinstance(p, Pokemon), side.reserve):
        pkmn.status = None
        pkmn.rest_turns = 0
        pkmn.sleep_turns = 0


def weather(battle, msg: Weather):
    # The weather message on its own `|-weather|RainDance` does not contain information about
    #  which side caused it unless it was from an ability
    #  `|-weather|RainDance|[from] ability: Drizzle|[of] p2a: Politoed`
    #
    # If that information is present, we can infer certain things about the Side
    kwargs = msg.kwargs
    side = None
    side_name = None
    if kwargs.of is not None:
        if kwargs.of.side == battle.opponent.name:
            side = battle.opponent
            side_name = "opponent"
        else:
            side = battle.user
            side_name = "user"

    weather_name = msg.weather.id
    logger.info("Weather {} is active".format(weather_name))
    battle.weather = weather_name

    if weather_name == "none":
        logger.info("Resetting weather source to None")
        battle.weather_source = None
    elif side is not None and side_name is not None:
        battle.weather_source = f"{side_name}:{side.active.name}"

        other_pkmn = battle.other_side(side).active
        if (
            kwargs.from_ is not None
            and kwargs.from_.kind == EffectKind.ABILITY
            and other_pkmn is not None
            and not other_pkmn.acted_since_switch_in
        ):
            # both sides switched in, and `switch_or_drag` ruled these out before this weather
            # started. An ability that starts the same weather is not announced
            if weather_name in constants.PRIMAL_WEATHERS:
                other_pkmn.impossible_abilities -= (
                    WEATHER_ABILITIES_REVEALED_ON_SWITCH_IN
                )
            else:
                other_pkmn.impossible_abilities.discard(kwargs.from_.id)

    elif "upkeep" not in kwargs:
        # started by a move, which does not say whose it was
        battle.weather_source = None

    if "upkeep" in kwargs and battle.weather_turns_remaining > 0:
        battle.weather_turns_remaining -= 1
    elif "upkeep" in kwargs:
        logger.debug("Weather {} permanently active".format(weather_name))
    elif weather_name in constants.PRIMAL_WEATHERS:
        battle.weather_turns_remaining = -1
    elif (
        battle.gen.ability_weather_is_permanent
        and kwargs.from_ is not None
        and kwargs.from_.kind == EffectKind.ABILITY
    ):
        battle.weather_turns_remaining = -1
    elif (
        side is not None
        and weather_name == constants.Weather.SUN
        and side.active.item == "heatrock"
    ):
        logger.info("{} has heatrock, assuming 8 turns of sun".format(side.active.name))
        battle.weather_turns_remaining = 8
    elif (
        side is not None
        and weather_name == constants.Weather.RAIN
        and side.active.item == "damprock"
    ):
        logger.info(
            "{} has damprock, assuming 8 turns of rain".format(side.active.name)
        )
        battle.weather_turns_remaining = 8
    elif (
        side is not None
        and weather_name == constants.Weather.SAND
        and side.active.item == "smoothrock"
    ):
        logger.info(
            "{} has smoothrock, assuming 8 turns of sand".format(side.active.name)
        )
        battle.weather_turns_remaining = 8
    elif (
        side is not None
        and weather_name in constants.HAIL_OR_SNOW
        and side.active.item == "icyrock"
    ):
        logger.info("{} has icyrock, assuming 8 turns of hail".format(side.active.name))
        battle.weather_turns_remaining = 8
    else:
        battle.weather_turns_remaining = 5

    logger.info("Weather turns remaining: {}".format(battle.weather_turns_remaining))
    if battle.weather_turns_remaining == 0:
        logger.info(
            "Weather {} did not end when expected, giving 3 more turns".format(
                weather_name
            )
        )
        battle.weather_turns_remaining = 3
        if (
            battle.weather_source is not None
            and battle.weather_source != ""
            and battle.weather_source.startswith("opponent")
        ):
            side = battle.opponent
            pkmn_name = battle.weather_source.split(":")[-1]
            pkmn = (
                side.active
                if side.active.name == pkmn_name
                else side.find_pokemon_in_reserves(pkmn_name)
            )
            if pkmn is not None and pkmn.item == constants.UNKNOWN_ITEM:
                if weather_name == constants.Weather.SUN:
                    item = "heatrock"
                elif weather_name == constants.Weather.RAIN:
                    item = "damprock"
                elif weather_name == constants.Weather.SAND:
                    item = "smoothrock"
                elif weather_name in constants.HAIL_OR_SNOW:
                    item = "icyrock"
                else:
                    item = constants.UNKNOWN_ITEM

                logger.info(
                    "Weather not ending means that opponent's {} has a {}".format(
                        pkmn.name, item
                    )
                )
                pkmn.item = item

    if (
        side is not None
        and kwargs.from_ is not None
        and kwargs.from_.kind == EffectKind.ABILITY
    ):
        ability = kwargs.from_.id
        logger.info("Setting {} ability to {}".format(side.active.name, ability))
        side.active.ability = ability


def _set_room(battle, field_name, active: bool):
    if field_name == constants.MAGIC_ROOM:
        battle.magic_room = active
    elif field_name == constants.WONDER_ROOM:
        battle.wonder_room = active


def fieldstart(battle, msg: FieldStart):
    """Set the battle's field condition"""
    field_name = msg.effect.id

    # some field effects show up as a `-fieldstart` item but are separate from the other fields
    if field_name == constants.TRICK_ROOM:
        logger.info("Setting trickroom")
        battle.trick_room = True
        battle.trick_room_turns_remaining = 5
    elif field_name == constants.GRAVITY:
        logger.info("Setting gravity")
        battle.gravity = True
    elif field_name not in TERRAINS:
        # e.g. magic room and wonder room. They can be active at the same time as a terrain
        logger.info("{} started".format(field_name))
        _set_room(battle, field_name, True)
    else:
        logger.info("Setting the field to {}".format(field_name))
        battle.field = field_name
        battle.field_turns_remaining = 5


def fieldend(battle, msg: FieldEnd):
    """Remove the battle's field condition"""
    field_name = msg.effect.id

    # some field effects show up as a `-fieldend` item but are separate from the other fields
    if field_name == constants.TRICK_ROOM:
        logger.info("Removing trick room")
        battle.trick_room = False
        battle.trick_room_turns_remaining = 0
    elif field_name == constants.GRAVITY:
        logger.info("Removing gravity")
        battle.gravity = False
    elif field_name not in TERRAINS:
        logger.info("{} ended".format(field_name))
        _set_room(battle, field_name, False)
    else:
        logger.info("Setting the field to None")
        battle.field = None
        battle.field_turns_remaining = 0


def sidestart(battle, msg: SideStart):
    # Inconsistencies in the protocol mean parse after the `:` to get the side condition
    # |-sidestart|p2: Name|Reflect
    # |-sidestart|p2: Name|move: Light Screen
    # |-sidestart|p2: Name|Spikes
    # |-sidestart|p1: Name|move: Stealth Rock
    #
    # Some side conditions have an explicit duration such as lightscreen, reflect, etc.
    # Others are incremented by 1

    condition = msg.effect.id
    side = battle.side(msg.side)

    if condition in SIDE_CONDITION_DEFAULT_DURATION:
        increment_amount = SIDE_CONDITION_DEFAULT_DURATION[condition]
        if condition == constants.TAILWIND:
            increment_amount = battle.gen.tailwind_duration
        if (
            condition in ["reflect", "lightscreen", "auroraveil"]
            and side.active.item == "lightclay"
        ):
            increment_amount += 3

        side.side_conditions[condition] = increment_amount
        logger.info(
            "Setting side condition {} to {} for {}".format(
                condition, SIDE_CONDITION_DEFAULT_DURATION[condition], side.active.name
            )
        )
    else:
        side.side_conditions[condition] += 1
        logger.info(
            "Incremented side condition {} to {} for {}".format(
                condition, side.side_conditions[condition], side.active.name
            )
        )


def sideend(battle, msg: SideEnd):
    """Remove a side effect such as stealth rock or sticky web"""
    condition = msg.effect.id

    if battle.is_opponent_side(msg.side):
        logger.info("Side condition {} ending for opponent".format(condition))
        battle.opponent.side_conditions[condition] = 0
    else:
        logger.info("Side condition {} ending for user".format(condition))
        battle.user.side_conditions[condition] = 0


def swapsideconditions(battle, _: SwapSideConditions):
    user_sc = battle.user.side_conditions
    opponent_sc = battle.opponent.side_conditions
    for side_condition in constants.COURT_CHANGE_SWAPS:
        user_sc[side_condition], opponent_sc[side_condition] = (
            opponent_sc[side_condition],
            user_sc[side_condition],
        )


def set_item(battle, msg: Item):
    """Set the opponent's item"""
    kwargs = msg.kwargs

    # frisk reveals the item of the pokemon opposing the frisker
    # gen4/5 do not identify the pokemon holding the item:
    # |-item||Life Orb|[from] ability: Frisk|[of] p2a: Furret
    if kwargs.is_from("frisk", EffectKind.ABILITY) and kwargs.of is not None:
        side = battle.other_side(battle.side(kwargs.of.side))
    else:
        side = battle.side(msg.pokemon.side)
    other_side = battle.other_side(side)

    item = normalize_name(msg.item)
    from_item_swapping_move = (
        kwargs.from_ is not None
        and kwargs.from_.kind == EffectKind.MOVE
        and kwargs.from_.id in constants.ITEM_SWAPPING_MOVES
    )

    # a scarf that was known or inferred is overwritten
    if side.active.item == "choicescarf" and item != "choicescarf":
        side.active.on_choice_scarf_lost()

    if (
        kwargs.from_ is not None
        and side.active.removed_item is None
        and item != side.active.item
        and side.active.item not in [constants.UNKNOWN_ITEM]
    ):
        logger.info(
            "{}'s removed item is {}".format(side.active.name, side.active.item)
        )
        side.active.removed_item = side.active.item

    # the item came from the other side's active pokemon
    if from_item_swapping_move and item == "choicescarf":
        other_side.active.on_choice_scarf_lost()

    # when the bot gets tricked we set the opponent's removed item
    if (
        from_item_swapping_move
        and side is battle.user
        and other_side.active.removed_item is None
    ):
        logger.info("Setting opponent's removed_item to {}".format(item))
        other_side.active.removed_item = item

    # receiving an item from trick/switcheroo ends any choice lock,
    # so the move used before it no longer locks this pokemon
    if from_item_swapping_move:
        logger.info("{} is no longer locked into a move".format(side.active.name))
        _forget_choice_lock(side)

    if item in constants.SLOWING_ITEMS:
        side.active.forget_speed_range()
        if from_item_swapping_move:
            other_side.active.forget_speed_range()

    # an item can be used up as soon as it is received, which is shown before it is received
    # |-enditem|p2a: Cloyster|White Herb
    # |-item|p2a: Cloyster|White Herb|[from] move: Trick
    if from_item_swapping_move and side.item_lost_during_move == item:
        logger.info("{} already used up its {}".format(side.active.name, item))
        side.active.item = None
    else:
        logger.info("Setting {}'s item to {}".format(side.active.name, item))
        side.active.item = item

    # a pokemon that had its item knocked off can be given a new one, e.g. by trick
    side.active.knocked_off = False

    # if we inferred an item but the item was overwritten, unset this flag
    side.active.item_inferred = False

    # gen2 thief does not have an `-enditem` either
    # |-item|p2a: Delibird|Leftovers|[from] move: Thief|[of] p1a: Dewgong
    if (
        kwargs.is_from("thief", EffectKind.MOVE)
        and kwargs.of is not None
        and battle.side(kwargs.of.side).active.item is not None
    ):
        _remove_active_item(battle.side(kwargs.of.side), item)

    # magician takes the item without an `-enditem` for the pokemon it was taken from
    # |-item|p1a: Hoopa|Silk Scarf|[from] ability: Magician|[of] p2a: Ambipom
    if kwargs.is_from("magician", EffectKind.ABILITY) and kwargs.of is not None:
        _remove_active_item(battle.side(kwargs.of.side), item)


def remove_item(battle, msg: EndItem):
    """Remove the opponent's item"""
    side = battle.side(msg.pokemon.side)

    _remove_active_item(side, normalize_name(msg.item))
    side.item_lost_during_move = normalize_name(msg.item)

    if msg.kwargs.is_from("knockoff"):
        logger.info("Knockoff removed {}'s item".format(side.active.name))
        side.active.knocked_off = True


def _remove_active_item(side, item):
    logger.info("Removing {}'s item: {}".format(side.active.name, item))
    side.active.item = None

    if item == "choicescarf":
        side.active.on_choice_scarf_lost()
    elif item in constants.SLOWING_ITEMS:
        side.active.forget_speed_range()

    if side.active.removed_item is None:
        logger.info("Setting {}'s removed item to {}".format(side.active.name, item))
        side.active.removed_item = item

    # kept while the ability is unknown because it matters if the ability turns out to be unburden
    if "unburden" not in side.active.volatile_statuses and could_have_ability(
        side.active, "unburden"
    ):
        logger.info("Adding unburden volatile to {}".format(side.active.name))
        side.active.volatile_statuses.append("unburden")


def immune(battle, msg: Immune):
    side = battle.side(msg.pokemon.side)
    pkmn = side.active

    kwargs = msg.kwargs
    if kwargs.from_ is not None and kwargs.from_.kind == EffectKind.ABILITY:
        ability = kwargs.from_.id
        logger.info("Setting {}'s ability to {}".format(side.active.name, ability))
        side.active.ability = ability

    zoroark_from_reserves = side.find_pokemon_in_reserves(
        "zoroark"
    ) or side.find_pokemon_in_reserves("zoroarkhisui")

    expected_damage_rolls, _ = poke_engine_get_damage_rolls(
        deepcopy(battle), battle.user.last_used_move.move, "none", True
    )

    # Zoroark checks
    if (
        side is battle.opponent
        and not side.active.name.startswith("zoroark")
        and not battle.user.last_used_move_is_over
        and battle.user.last_used_move.move in all_move_json
        and battle.user.last_used_move.move
        not in constants.MOVES_SKIPPING_ZOROARK_IMMUNE_CHECK
        and all_move_json[battle.user.last_used_move.move][constants.CATEGORY]
        != constants.MoveCategory.STATUS
        and type_effectiveness_modifier(
            all_move_json[battle.user.last_used_move.move][constants.TYPE],
            side.active.types,
        )
        != 0
        and kwargs.from_ is None
        and not all(x == 0 for x in expected_damage_rolls)
        and battle.user.future_sight[0] != 1
        and not (
            side.active.terastallized
            and type_effectiveness_modifier(
                all_move_json[battle.user.last_used_move.move][constants.TYPE],
                [side.active.tera_type],
            )
            == 0
        )
    ):
        battle.mode.check_zoroark_from_immune(battle, side, pkmn, zoroark_from_reserves)


def update_ability(battle, msg: Ability):
    side = battle.side(msg.pokemon.side)
    other_side = battle.other_side(side)

    ability = normalize_name(msg.ability)
    kwargs = msg.kwargs

    # |-ability|p1a: Zacian|Intrepid Sword|boost
    if "boost" in msg.args:
        set_ability_triggered(battle, side.active, ability)

    if (
        kwargs.from_ is not None
        and kwargs.from_.kind in (EffectKind.ABILITY, EffectKind.MOVE)
        and msg.args
    ):
        # |-ability|p2a: Porygon2|Levitate|Trace|[from] ability: Trace|[of] p1a: Claydol
        # |-ability|p2a: Venusaur|Insomnia|Overgrow|[from] move: Worry Seed
        replace_ability(side.active, ability, normalize_name(msg.args[0]))

        # it starts to loaf around next turn if it has moved already
        if (
            ability == "truant"
            and not side.switched_in_this_turn
            and side.last_used_move.turn == battle.turn
            and "truant" not in side.active.volatile_statuses
        ):
            side.active.volatile_statuses.append("truant")

        if (
            kwargs.from_.id in ("trace", "roleplay", "entrainment")
            and kwargs.of is not None
            and kwargs.of.side == other_side.name
        ):
            logger.info(
                "Setting {}'s ability to {}".format(other_side.active.name, ability)
            )
            other_side.active.ability = ability
    elif ability == "asone":
        if side.active.name == "calyrexice":
            ability = "asoneglastrier"
        elif side.active.name == "calyrexshadow":
            ability = "asonespectrier"
        else:
            logger.warning(
                "Unknown asone ability for {} - defaulting to asoneglastrier".format(
                    side.active.name
                )
            )
            ability = "asoneglastrier"
    elif side.active.ability in ["asoneglastrier", "asonespectrier"]:
        logger.info(
            "{} has the ability {}, will not change to {}".format(
                side.active.name, side.active.ability, ability
            )
        )
        ability = side.active.ability

    logger.info("Setting {}'s ability to {}".format(side.active.name, ability))
    side.active.ability = ability


def illusion_end(battle, msg: Replace):
    side = battle.side(msg.pokemon.side)

    if (
        side is battle.opponent
        and side.active.name not in ["zoroark", "zoroarkhisui"]
        and side.active.zoroark_disguised_as is None
    ):
        logger.info("Illusion ending for opponent")
        zoroark = Pokemon.from_details(msg.details)
        for pkmn in side.reserve:
            if pkmn == zoroark:
                zoroark = pkmn
                break
        side.reveal_zoroark(zoroark)
        battle.ruled_out_sets.undo_since_switch_in()

    elif side is battle.opponent and side.active.name in ["zoroark", "zoroarkhisui"]:
        # zoroark was inferred before its illusion ended, but the guess of which zoroark
        # (and its level) can be wrong. The replace message has the real details
        _correct_zoroark_details(side.active, Pokemon.from_details(msg.details))

    if side is battle.opponent:
        side.active.nickname = msg.pokemon.nickname
    side.active.zoroark_disguised_as = None


def _correct_zoroark_details(pkmn: Pokemon, actual: Pokemon):
    if pkmn.name == actual.name and pkmn.level == actual.level:
        return

    logger.info(
        "Correcting {} (level {}) to {} (level {})".format(
            pkmn.name, pkmn.level, actual.name, actual.level
        )
    )
    hp_percent = float(pkmn.hp) / pkmn.max_hp
    pkmn.name = actual.name
    pkmn.base_name = actual.base_name
    pkmn.level = actual.level
    pkmn.base_stats = actual.base_stats
    pkmn.stats = calculate_stats(
        pkmn.base_stats, pkmn.level, nature=pkmn.nature, evs=pkmn.evs
    )
    pkmn.max_hp = pkmn.stats.pop(constants.HITPOINTS)
    pkmn.hp = hp_percent * pkmn.max_hp
    pkmn.types = actual.types


def form_change(battle, msg: FormeChange):
    side = battle.side(msg.pokemon.side)

    logger.info("Form Change: {} -> {}".format(side.active.name, msg.details.species))
    side.active.forme_change(msg.details.species, permanent=msg.permanent)
    if side is battle.user:
        side.re_initialize_active_pokemon_from_request(battle.request)


def zpower(battle, msg: ZPower):
    side = battle.side(msg.pokemon.side)

    logger.info("{} Used a Z-Move, setting item to None".format(side.active.name))
    side.active.item = None


def clearnegativeboost(battle, msg: ClearNegativeBoost):
    pkmn = battle.side(msg.pokemon.side).active

    for stat, value in pkmn.boosts.items():
        if value < 0:
            logger.info("Setting {}'s {} boost to 0".format(pkmn.name, stat))
            pkmn.boosts[stat] = 0


def clearpositiveboost(battle, msg: ClearPositiveBoost):
    pkmn = battle.side(msg.target.side).active

    for stat, value in pkmn.boosts.items():
        if value > 0:
            logger.info("Setting {}'s {} boost to 0".format(pkmn.name, stat))
            pkmn.boosts[stat] = 0


def clearboost(battle, msg: ClearBoost):
    pkmn = battle.side(msg.pokemon.side).active

    for stat, value in pkmn.boosts.items():
        logger.info("Setting {}'s {} boost to 0".format(pkmn.name, stat))
        pkmn.boosts[stat] = 0


def clearallboost(battle, _: ClearAllBoost):
    pkmn = battle.user.active
    for stat, value in pkmn.boosts.items():
        if value != 0:
            logger.info("Setting {}'s {} boost to 0".format(pkmn.name, stat))
            pkmn.boosts[stat] = 0

    pkmn = battle.opponent.active
    for stat, value in pkmn.boosts.items():
        if value != 0:
            logger.info("Setting {}'s {} boost to 0".format(pkmn.name, stat))
            pkmn.boosts[stat] = 0


def singleturn(battle, msg: SingleTurn):
    side = battle.side(msg.pokemon.side)

    move_name = msg.effect.id
    if move_name in constants.STALLING_MOVES:
        # the number of consecutive turns, `upkeep` resets it after a turn without protect
        side.used_protect_this_turn = True
        side.side_conditions[constants.PROTECT] += 1
        logger.info(
            "{} used a protect move, set protect side condition to {}".format(
                side.active.name, side.side_conditions[constants.PROTECT]
            )
        )

    # |-singleturn|p1a: Skarmory|move: Roost
    elif move_name == constants.ROOST:
        # set to 2 because the `upkeep` function will decrement by 1 on every end-of-turn
        side.active.volatile_statuses.append(constants.ROOST)
        logger.info(
            "{} has acquired the 'roost' volatilestatus".format(side.active.name)
        )


def copyboost(battle, msg: CopyBoost):
    # |-copyboost|p1a: Dragonite|p2a: Garchomp|[from] move: Psych Up
    # the first pokemon takes the second pokemon's boosts
    pkmn = battle.side(msg.pokemon.side).active
    target = battle.side(msg.target.side).active
    pkmn.boosts = deepcopy(target.boosts)
    logger.info(
        "{} copied {}'s boosts: {}".format(pkmn.name, target.name, dict(pkmn.boosts))
    )

    # PS removes the crit volatiles silently and re-adds the copied ones with a [silent] `-start`
    if battle.gen.copyboost_copies_crit_volatiles:
        for volatile in constants.CRIT_VOLATILES:
            remove_volatile(pkmn, volatile)
            if volatile in target.volatile_statuses:
                pkmn.volatile_statuses.append(volatile)


def swapboost(battle, msg: SwapBoost):
    # |-swapboost|p1a: Shuckle|p2a: Dragonite|def, spd|[from] move: Guard Swap
    pkmn = battle.side(msg.pokemon.side).active
    target = battle.side(msg.target.side).active
    if msg.stats is None:
        stats = list(constants.STAT_ABBREVIATION_LOOKUPS.values())
    else:
        stats = [constants.STAT_ABBREVIATION_LOOKUPS[s] for s in msg.stats]

    for stat in stats:
        pkmn.boosts[stat], target.boosts[stat] = target.boosts[stat], pkmn.boosts[stat]
    logger.info("{} and {} swapped boosts: {}".format(pkmn.name, target.name, stats))


def invertboost(battle, msg: InvertBoost):
    # |-invertboost|p2a: Dragonite|[from] move: Topsy-Turvy
    pkmn = battle.side(msg.pokemon.side).active
    for stat in list(pkmn.boosts):
        pkmn.boosts[stat] = -pkmn.boosts[stat]
    logger.info("{}'s boosts were inverted: {}".format(pkmn.name, dict(pkmn.boosts)))


def endability(battle, msg: EndAbility):
    # |-endability|p2a: Pawmot
    # gastro acid suppresses the ability until the pokemon switches out
    pkmn = battle.side(msg.pokemon.side).active
    if constants.GASTRO_ACID not in pkmn.volatile_statuses:
        logger.info("{}'s ability is suppressed by gastro acid".format(pkmn.name))
        pkmn.volatile_statuses.append(constants.GASTRO_ACID)


def mustrecharge(battle, msg: MustRecharge):
    # Bot's side does not get mustrecharge because the request JSON
    # will contain the only available `recharge` move
    if battle.is_opponent_side(msg.pokemon.side):
        side = battle.opponent
        logger.info("{} must recharge".format(side.active.name))
        side.active.volatile_statuses.append("mustrecharge")
    else:
        side = battle.user

    side.recharges_next_turn = True

    # Truant and mustrecharge together means that you only recharge next turn
    if "truant" in side.active.volatile_statuses:
        logger.info(
            "{} must recharge with truant, removing truant".format(side.active.name)
        )
        remove_volatile(side.active, "truant")


def cant(battle, msg: Cant):
    side = battle.side(msg.pokemon.side)
    other_side = battle.other_side(side)
    opponent = side is battle.opponent

    # a pokemon that could not move is still locked into the move it used last.
    # the last used move is not changed to belong to it: if this pokemon has just
    # switched in that would make the switch look like a move used by this pokemon
    side.last_used_move = LastUsedMove(
        pokemon_name=side.last_used_move.pokemon_name,
        move=side.last_used_move.move,
        turn=battle.turn,
    )
    side.active.acted_since_switch_in = True
    side.active.volatile_status_durations["rollout"] = 0

    # e.g. dazzling is shown for the pokemon that has the ability, not for the one that could not move
    if not side.dancer_activated and (
        msg.reason.kind != EffectKind.ABILITY or msg.reason.id == "truant"
    ):
        side.moved_this_turn = True

    # a dance copied by dancer can be stopped too, e.g. by sleep
    side.dancer_activated = False

    remove_destiny_bond(side.active)

    # glaive rush's drawback ends before anything that stops the pokemon from moving
    if constants.GLAIVE_RUSH in side.active.volatile_statuses:
        logger.info("Removing glaiverush from {}".format(side.active.name))
        remove_volatile(side.active, constants.GLAIVE_RUSH)

    # a two-turn move's charge ends when the pokemon cannot move
    # |-prepare|p1a: Venusaur|Solar Beam
    # |cant|p1a: Venusaur|par
    for volatile in list(side.active.volatile_statuses):
        if all_move_json.get(volatile, {}).get("flags", {}).get("charge"):
            logger.info(
                "{} could not move, removing prepared move {}".format(
                    side.active.name, volatile
                )
            )
            remove_volatile(side.active, volatile)

    reason = msg.reason

    # |cant|p1a: Slaking|ability: Truant
    if reason.kind == EffectKind.ABILITY and reason.id == "truant":
        logger.info(
            "{} got 'cant' from truant, removing truant volatile".format(
                side.active.name
            )
        )
        # it is still there when truant alternates at the end of the turn
        if not battle.gen.truant_alternates_end_of_turn:
            remove_volatile(side.active, "truant")
        if side.active.ability is None:
            side.active.ability = "truant"

    # sleep, freeze and recharging stop the pokemon before truant is checked
    # |cant|p1a: Slaking|par
    elif reason.id not in ("recharge", constants.Status.SLEEP, constants.Status.FROZEN):
        tried_to_move_with_truant(battle, side.active)

    # |cant|p2a: Tauros|recharge
    if reason.id == "recharge":
        if (
            battle.gen.truant_alternates_end_of_turn
            and loafs_around(side.active)
            and "truant" not in side.active.volatile_statuses
        ):
            # it was left out because recharging took its place, and it ends with this turn
            side.active.volatile_statuses.append("truant")

        logger.info(
            "{} got 'cant' from recharge, removing mustrecharge volatile".format(
                side.active.name
            )
        )
        if opponent and "mustrecharge" not in side.active.volatile_statuses:
            logger.warning(
                "{} did not have mustrecharge but recharged".format(side.active.name)
            )

        remove_volatile(side.active, "mustrecharge")

    # the move that could not be used belongs to the pokemon that could not use it
    # |cant|p2a: Politoed|move: Taunt|Toxic
    if (
        reason.kind == EffectKind.MOVE
        and msg.move is not None
        and normalize_name(msg.move) in all_move_json
    ):
        move_name = normalize_name(msg.move)
        move_object = side.active.get_move(move_name)
        if move_object is None:
            side.active.add_move(move_name)
            logger.info(
                "Adding {} to {}'s moves from 'cant'".format(
                    move_name, side.active.name
                )
            )

    if reason.id == constants.Status.SLEEP:
        logger.info("{} got 'cant' from sleep".format(side.active.name))
        if side.active.rest_turns > 1:
            side.active.rest_turns -= 1
            logger.info(
                "Decrementing {}'s rest_turns to {}".format(
                    side.active.name, side.active.rest_turns
                )
            )
        elif side.active.rest_turns == 1:
            logger.critical(
                "{} has rest_turns==1 and got 'cant' from sleep".format(
                    side.active.name
                )
            )
            exit(1)
        else:
            side.active.sleep_turns += 1
            logger.info(
                "Incrementing {}'s sleep_turns to {}".format(
                    side.active.name, side.active.sleep_turns
                )
            )

    # gen1 if you get `cant` from full paralysis while the opponent is partiallytrapped, they are freed
    if (
        battle.gen.partial_trapping_mechanics
        and reason.id == constants.Status.PARALYZED
        and (
            constants.PARTIALLY_TRAPPED in other_side.active.volatile_statuses
            or other_side.active.volatile_status_durations[constants.PARTIALLY_TRAPPED]
            > 0
        )
    ):
        logger.info(
            f"{side.active.name} got 'cant' while target {other_side.active.name} was partially trapped, "
            f"removing partiallytrapped volatile from {other_side.active.name}"
        )
        remove_volatile(other_side.active, constants.PARTIALLY_TRAPPED)
        other_side.active.volatile_status_durations[constants.PARTIALLY_TRAPPED] = 0


MAX_TOXIC_COUNT = 15
MAX_LOCKED_MOVE_TURNS = 3
ROLLOUT_TURNS = 5


def upkeep(battle, _: Upkeep):
    if battle.trick_room:
        battle.trick_room_turns_remaining -= 1
        logger.info(
            "Trick Room turns remaining: {}".format(battle.trick_room_turns_remaining)
        )

    if battle.field is not None and battle.field_turns_remaining > 0:
        battle.field_turns_remaining -= 1
        logger.info(
            "{} turns remaining: {}".format(battle.field, battle.field_turns_remaining)
        )

    if battle.field is not None and battle.field_turns_remaining == 0:
        logger.info(
            "{} did not end when expected, giving 3 more turns".format(battle.field)
        )
        battle.field_turns_remaining = 3

    if constants.ROOST in battle.user.active.volatile_statuses:
        logger.info(
            "Removing 'roost' from {}'s volatiles".format(battle.user.active.name)
        )
        battle.user.active.volatile_statuses = [
            v for v in battle.user.active.volatile_statuses if v != constants.ROOST
        ]

    if constants.ROOST in battle.opponent.active.volatile_statuses:
        logger.info(
            "Removing 'roost' from {}'s volatiles".format(battle.opponent.active.name)
        )
        battle.opponent.active.volatile_statuses = [
            v for v in battle.opponent.active.volatile_statuses if v != constants.ROOST
        ]

    for side in [battle.user, battle.opponent]:
        side_string = "opponent" if side == battle.opponent else "user"

        if (
            constants.ENCORE in side.active.volatile_statuses
            and battle.gen.taunt_and_encore_extended_after_moving
        ):
            side.active.volatile_status_durations[constants.ENCORE] += 1
            logger.info(
                "Incrementing encore duration for {} to {}".format(
                    side_string,
                    side.active.volatile_status_durations[constants.ENCORE],
                )
            )

        if constants.TAUNT in side.active.volatile_statuses:
            side.active.volatile_status_durations[constants.TAUNT] += 1
            logger.info(
                "Incrementing taunt duration for {} to {}".format(
                    side_string,
                    side.active.volatile_status_durations[constants.TAUNT],
                )
            )

        if constants.LOCKED_MOVE in side.active.volatile_statuses:
            side.active.volatile_status_durations[constants.LOCKED_MOVE] += 1
            logger.info(
                "Incremented lockedmove for {} to {}".format(
                    side_string,
                    side.active.volatile_status_durations[constants.LOCKED_MOVE],
                )
            )
            # it also ends if the pokemon could not move, e.g. it flinched
            if (
                not side.locked_move_continues
                or side.active.status == constants.Status.SLEEP
                or side.active.volatile_status_durations[constants.LOCKED_MOVE]
                >= MAX_LOCKED_MOVE_TURNS
            ):
                remove_locked_move(side.active)
        side.locked_move_continues = False

        if side.side_conditions[constants.REFLECT] > 0:
            side.side_conditions[constants.REFLECT] -= 1
            logger.info(
                "Decrementing reflect for {} to {}".format(
                    side_string, side.side_conditions[constants.REFLECT]
                )
            )
            if side.side_conditions[constants.REFLECT] == 0:
                logger.info(
                    "reflect did not end for {} when expected, giving it 3 more turns".format(
                        side_string
                    )
                )
                side.side_conditions[constants.REFLECT] = 3

        if side.side_conditions[constants.LIGHT_SCREEN] > 0:
            side.side_conditions[constants.LIGHT_SCREEN] -= 1
            logger.info(
                "Decrementing lightscreen for {} to {}".format(
                    side_string, side.side_conditions[constants.LIGHT_SCREEN]
                )
            )
            if side.side_conditions[constants.LIGHT_SCREEN] == 0:
                logger.info(
                    "lightscreen did not end for {} when expected, giving it 3 more turns".format(
                        side_string
                    )
                )
                side.side_conditions[constants.LIGHT_SCREEN] = 3

        if side.side_conditions[constants.AURORA_VEIL] > 0:
            side.side_conditions[constants.AURORA_VEIL] -= 1
            logger.info(
                "Decrementing auroraveil for {} to {}".format(
                    side_string, side.side_conditions[constants.AURORA_VEIL]
                )
            )
            if side.side_conditions[constants.AURORA_VEIL] == 0:
                logger.info(
                    "auroraveil did not end for {} when expected, giving it 3 more turns".format(
                        side_string
                    )
                )
                side.side_conditions[constants.AURORA_VEIL] = 3

        if side.side_conditions[constants.TAILWIND] > 0:
            side.side_conditions[constants.TAILWIND] -= 1
            logger.info(
                "Decrementing tailwind for {} to {}".format(
                    side_string, side.side_conditions[constants.TAILWIND]
                )
            )

        if side.side_conditions[constants.MIST] > 0:
            side.side_conditions[constants.MIST] -= 1
            logger.info(
                "Decrementing mist for {} to {}".format(
                    side_string, side.side_conditions[constants.MIST]
                )
            )

        if side.side_conditions[constants.SAFEGUARD] > 0:
            side.side_conditions[constants.SAFEGUARD] -= 1
            logger.info(
                "Decrementing safeguard for {} to {}".format(
                    side_string, side.side_conditions[constants.SAFEGUARD]
                )
            )

        pkmn = side.active
        if constants.YAWN in pkmn.volatile_statuses:
            previous_duration = pkmn.volatile_status_durations[constants.YAWN]
            if previous_duration == 0:
                pkmn.volatile_status_durations[constants.YAWN] = 1
            elif previous_duration == 1:
                pkmn.volatile_status_durations[constants.YAWN] = 0
                remove_volatile(pkmn, constants.YAWN)
                logger.info("Removed yawn volatile from {}".format(pkmn.name))
            else:
                raise ValueError(
                    "Got yawn duration {} for {}".format(previous_duration, pkmn.name)
                )
            logger.info(
                "{} had yawn at the end of the turn, changed duration from {} to {}".format(
                    pkmn.name,
                    previous_duration,
                    pkmn.volatile_status_durations[constants.YAWN],
                )
            )
        count_down_volatiles(battle, pkmn)
        # the turn it switched in does not count
        if (
            constants.SLOW_START in pkmn.volatile_statuses
            and not side.switched_in_this_turn
        ):
            pkmn.volatile_status_durations[constants.SLOW_START] -= 1
            logger.info(
                "Decremented slow start duration for {} to {}".format(
                    pkmn.name, pkmn.volatile_status_durations[constants.SLOW_START]
                )
            )

        if (
            battle.gen.tracks_consecutive_sleep_talks
            and pkmn.status == constants.Status.SLEEP
            and side.last_used_move.move != "sleeptalk"
        ):
            pkmn.gen_3_consecutive_sleep_talks = 0
            logger.info(
                "{} is asleep but didn't use sleeptalk, decrementing gen_3_consecutive_sleep_talks to 0".format(
                    pkmn.name
                )
            )

    for side in (battle.user, battle.opponent):
        if (
            not side.used_protect_this_turn
            and side.side_conditions[constants.PROTECT] > 0
        ):
            logger.info(
                "{} did not use protect this turn, resetting protect".format(
                    side.active.name
                )
            )
            side.side_conditions[constants.PROTECT] = 0
        side.used_protect_this_turn = False

        # not based on the damage because that can be prevented, e.g. by poison heal or magic guard.
        # toxic orb activates after the point at which toxic deals damage
        if (
            battle.gen.toxic_count_increments_end_of_turn
            and side.active.status == constants.Status.TOXIC
            and side.active.hp > 0
            and not side.toxic_orb_activated_this_turn
        ):
            side.side_conditions[constants.TOXIC_COUNT] = min(
                side.side_conditions[constants.TOXIC_COUNT] + 1, MAX_TOXIC_COUNT
            )
            logger.info(
                "Setting toxic count to {} for {}".format(
                    side.side_conditions[constants.TOXIC_COUNT], side.active.name
                )
            )
        side.toxic_orb_activated_this_turn = False

        alternate_truant_at_end_of_turn(battle, side)

    if battle.user.wish[0] > 0:
        battle.user.wish = (battle.user.wish[0] - 1, battle.user.wish[1])
        logger.info("Decrementing wish to {} for the bot".format(battle.user.wish[0]))

    if battle.opponent.wish[0] > 0:
        battle.opponent.wish = (battle.opponent.wish[0] - 1, battle.opponent.wish[1])
        logger.info(
            "Decrementing wish to {} for the opponent".format(battle.opponent.wish[0])
        )

    if battle.user.future_sight[0] > 0:
        battle.user.future_sight = (
            battle.user.future_sight[0] - 1,
            battle.user.future_sight[1],
        )
        logger.info(
            "Decrementing future_sight to {} for the bot".format(
                battle.user.future_sight[0]
            )
        )

    if battle.opponent.future_sight[0] > 0:
        battle.opponent.future_sight = (
            battle.opponent.future_sight[0] - 1,
            battle.opponent.future_sight[1],
        )
        logger.info(
            "Decrementing future_sight to {} for the opponent".format(
                battle.opponent.future_sight[0]
            )
        )

    opp_pkmn = battle.opponent.active
    # misty terrain prevents the status
    if (
        opp_pkmn.status is None
        and opp_pkmn.hp > 0
        and battle.field != constants.Terrain.MISTY
        and not item_may_be_suppressed(battle, opp_pkmn)
    ):
        # it does nothing if the pokemon is immune to the status
        for orb, immune_types, immune_abilities in (
            ("flameorb", ("fire",), constants.IMMUNE_TO_BURN_ABILITIES),
            (
                "toxicorb",
                ("poison", "steel"),
                {"leafguard", "shieldsdown", *constants.IMMUNE_TO_POISON_ABILITIES},
            ),
        ):
            if not any(opp_pkmn.has_type(t) for t in immune_types) and not any(
                could_have_ability(opp_pkmn, a) for a in immune_abilities
            ):
                opp_pkmn.impossible_items.add(orb)


def mega(battle, msg: Mega):
    side = battle.side(msg.pokemon.side)

    side.active.is_mega = True
    forced_mega_ability = normalize_name(
        pokedex[side.active.name][constants.ABILITIES]["0"]
    )
    side.active.ability = forced_mega_ability
    logger.info(
        "Mega-Pokemon: {} with ability {}".format(side.active.name, forced_mega_ability)
    )


def transform(battle, msg: Transform):
    side = battle.side(msg.pokemon.side)
    other_side = battle.other_side(side)

    transformed_into_name = other_side.active.name
    logger.info(
        "{} transformed into {}".format(side.active.name, transformed_into_name)
    )
    side.active.boosts = deepcopy(other_side.active.boosts)
    logger.info(
        "Copied {}'s boosts: {}".format(side.active.name, dict(side.active.boosts))
    )

    if constants.TRANSFORM not in side.active.volatile_statuses:
        side.active.volatile_statuses.append(constants.TRANSFORM)
        side.active.moves_before_transform = side.active.moves

    transformed_into = other_side.active
    side.active.stats = deepcopy(transformed_into.stats)
    side.active.moves = deepcopy(transformed_into.moves)
    side.active.types = deepcopy(transformed_into.types)
    side.active.boosts = deepcopy(transformed_into.boosts)

    for index, mv in enumerate(side.active.moves):
        if (
            mv.name.startswith(constants.HIDDEN_POWER)
            and not battle.gen.transform_copies_hidden_power_type
        ):
            # the bot learns the type of its own from the request
            side.active.moves[index] = mv = PokemonMove(constants.HIDDEN_POWER)
        mv.set_copied_pp()

    kwargs = msg.kwargs
    if kwargs.from_ is not None and kwargs.from_.kind == EffectKind.ABILITY:
        side.active.original_ability = kwargs.from_.id
    elif side.active.ability is not None:
        side.active.original_ability = side.active.ability

    side.active.ability = deepcopy(transformed_into.ability)


def turn(battle, msg: Turn):
    battle.turn = msg.number
    battle.user.switched_in_this_turn = False
    battle.opponent.switched_in_this_turn = False
    battle.user.moved_this_turn = False
    battle.opponent.moved_this_turn = False

    if battle.gen.berries_wait_for_forced_switches:
        for side in (battle.user, battle.opponent):
            if side.active is not None and (
                side.active.status is not None
                or constants.CONFUSION in side.active.volatile_statuses
            ):
                rule_out_lum_berry(battle, side.active, battle.other_side(side).active)

    logger.info("")
    logger.info("Turn: {}".format(battle.turn))


def process_first_battle_updates(battle: Battle):
    """To be called with the messages from the start of the battle, after the first request is applied"""
    process_battle_updates(battle)
    # a ditto that leads has transformed before the first request, which lists the moves it copied.
    # They were taken for its own moves
    battle.user.active.moves_before_transform = None
    battle.user.sync_active_from_request(battle.request)


def noinit(battle, msg: NoInit):
    # |noinit|rename|NEWID|TITLE
    if msg.reason == "rename":
        battle.battle_tag = msg.args[0]
        logger.info("Renamed battle to {}".format(battle.battle_tag))


def update_battle(battle: Battle, msg: str):
    msg_lines = msg.split("\n")
    for line in msg_lines:
        parsed = parse_line(line)
        if parsed is None:
            continue

        if isinstance(parsed, RequestMessage):
            # an empty request means there is nothing to decide
            if parsed.request is None:
                process_battle_updates(battle)
                return False

            request(battle, parsed)
            process_battle_updates(battle)
            # the request describes the battle after the messages that came before it
            resolve_unannounced_pressure(battle)
            resolve_unrevealed_sticky_barb(battle)
            battle.user.sync_active_from_request(battle.request)
            return not battle.wait
        else:
            battle.msg_list.append(line)

    return False


MESSAGE_HANDLERS = {
    Switch: switch_or_drag,
    Faint: faint,
    Fail: fail,
    Heal: heal,
    Damage: damage,
    SetHp: sethp,
    Move: move,
    SetBoost: setboost,
    Boost: boost,
    Unboost: unboost,
    Status: status,
    Activate: activate,
    Anim: anim,
    Prepare: prepare,
    Start: start_volatile_status,
    End: end_volatile_status,
    CureStatus: curestatus,
    CureTeam: cureteam,
    Weather: weather,
    FieldStart: fieldstart,
    FieldEnd: fieldend,
    SideStart: sidestart,
    SideEnd: sideend,
    SwapSideConditions: swapsideconditions,
    Item: set_item,
    EndItem: remove_item,
    Immune: immune,
    Ability: update_ability,
    FormeChange: form_change,
    Replace: illusion_end,
    Transform: transform,
    Mega: mega,
    Terastallize: terastallize,
    ZPower: zpower,
    ClearNegativeBoost: clearnegativeboost,
    ClearPositiveBoost: clearpositiveboost,
    ClearBoost: clearboost,
    ClearAllBoost: clearallboost,
    SingleTurn: singleturn,
    MustRecharge: mustrecharge,
    EndAbility: endability,
    CopyBoost: copyboost,
    SwapBoost: swapboost,
    InvertBoost: invertboost,
    Upkeep: upkeep,
    Cant: cant,
    Inactive: inactive,
    InactiveOff: inactiveoff,
    Turn: turn,
    NoInit: noinit,
}


def apply_message(battle: Battle, msg: Message):
    handler = MESSAGE_HANDLERS.get(type(msg))
    if handler is not None:
        handler(battle, msg)


def _left_before_life_orb_recoil(messages: list[Message], side_name: str) -> bool:
    """
    Whether the move that these messages came after made its user leave or faint before the recoil,
    e.g. because of red card, explosion, or rocky helmet
    """
    for msg in messages:
        if isinstance(msg, (Move, Switch, Upkeep)):
            return False
        if isinstance(msg, Faint) and msg.pokemon.side == side_name:
            return True
        if isinstance(msg, EndItem) and normalize_name(msg.item) == "redcard":
            return True
    return False


def rule_out_life_orb(pkmn: Pokemon):
    """
    To be called when the pokemon damaged its target with a move: life orb would have revealed itself.
    It stays hidden when the move misses, fails, is blocked, or (gen4) only hits a substitute
    """
    if any(could_ever_have_ability(pkmn, a) for a in ("sheerforce", "magicguard")):
        return
    logger.info(
        "{} dealt damage with a move - not guessing lifeorb anymore".format(pkmn.name)
    )
    pkmn.impossible_items.add(constants.LIFE_ORB)


def rule_out_gem(pkmn: Pokemon, msg: Move, messages: list[Message]):
    """
    A gem is used up by the first damaging move of its type, but not if that move misses, fails, or is
    blocked, or on the turn that it charges

    To be called after `msg` was applied, with the messages that came after it
    """
    move_json = all_move_json.get(msg.move_id)
    if (
        move_json is None
        or move_json[constants.CATEGORY] == constants.MoveCategory.STATUS
        or "still" in msg.kwargs
        or (
            msg.kwargs.from_ is not None
            and msg.kwargs.from_.id not in CHOSEN_MOVE_SOURCES
        )
        or _move_was_unsuccessful(msg, messages)
    ):
        return

    gem = "{}gem".format(move_json[constants.TYPE])
    logger.info("{} did not use a {}, it cannot have one".format(pkmn.name, gem))
    pkmn.impossible_items.add(gem)


def move_sticky_barb(battle: Battle, attacking_side, move_name: str):
    """
    Sticky barb goes to a pokemon without an item that makes contact with its holder. PS does not show it

    To be called when the move dealt damage
    """
    attacker = attacking_side.active
    defending_side = battle.other_side(attacking_side)
    if (
        attacker.item is not None
        or attacker.ability == "longreach"
        or "contact" not in all_move_json[move_name][constants.FLAGS]
    ):
        return

    if (
        attacking_side is battle.user
        and defending_side.active.item == constants.UNKNOWN_ITEM
    ):
        battle.maybe_took_sticky_barb = (attacker, defending_side.active)
        return

    if defending_side.active.item != "stickybarb":
        return

    logger.info(
        "{} got the sticky barb of {}".format(attacker.name, defending_side.active.name)
    )
    _remove_active_item(defending_side, "stickybarb")
    attacker.item = "stickybarb"
    attacker.item_inferred = False
    attacker.knocked_off = False


def resolve_unrevealed_sticky_barb(battle: Battle):
    """
    To be called with the request that follows the messages: it shows whether the bot's pokemon took a
    sticky barb that the opponent had not revealed
    """
    if battle.maybe_took_sticky_barb is None:
        return
    attacker, defender = battle.maybe_took_sticky_barb
    battle.maybe_took_sticky_barb = None

    if attacker.item is None and any(
        p.item == "stickybarb"
        and normalize_name(p.details.species) in (attacker.name, attacker.base_name)
        for p in battle.request.side.pokemon
    ):
        logger.info("{} got the sticky barb of {}".format(attacker.name, defender.name))
        attacker.item = "stickybarb"
        attacker.item_inferred = False
        attacker.knocked_off = False
        defender.item = None
        if defender.removed_item is None:
            defender.removed_item = "stickybarb"


# end-of-turn damage that happens after leftovers would have healed
DAMAGE_AFTER_LEFTOVERS = {
    "leechseed",
    # hurts the pokemon that leech seed would have healed
    "liquidooze",
    "psn",
    "tox",
    "brn",
    "nightmare",
    "curse",
    "saltcure",
    "baddreams",
}
# leftovers does nothing while a pokemon has one of these
LEFTOVERS_BLOCKING_VOLATILES = {"healblock", "embargo"}


def _is_blocked_by_protect(msg: Message) -> bool:
    return (
        isinstance(msg, Activate)
        and msg.effect.id in constants.PROTECT_ACTIVATE_EFFECTS
    )


def _move_was_unsuccessful(msg: Move, messages: list[Message]) -> bool:
    """
    :param messages: the messages that came after the move
    """
    if "miss" in msg.kwargs or "notarget" in msg.kwargs:
        return True
    for message in messages:
        if isinstance(message, (Move, Cant, Switch, Upkeep)):
            return False
        # anything that comes after the damage is a consequence of the move hitting
        if isinstance(message, Damage) and message.kwargs.from_ is None:
            return False
        if (
            isinstance(message, (Miss, Immune))
            or (isinstance(message, Fail) and message.action is None)
            or _is_blocked_by_protect(message)
        ):
            return True
    return False


def update_locked_move(battle: Battle, msg: Move, messages: list[Message]):
    """
    A pokemon is locked into moves like outrage for 2 or 3 turns

    To be called after `msg` was applied, with the messages that came after it
    """
    side = battle.side(msg.user.side)
    pkmn = side.active
    if (
        battle.gen.locked_move_is_marked
        and msg.kwargs.from_ is None
        and constants.LOCKED_MOVE in pkmn.volatile_statuses
    ):
        # the pokemon chose this move, so its previous lock is over. That is not always announced:
        # the confusion it causes is not shown for a pokemon that is confused already
        remove_locked_move(pkmn)

    # gen2 rollout goes on for 5 turns as long as it hits. Later generations mark it like outrage
    if not battle.gen.locked_move_is_marked:
        turns = pkmn.volatile_status_durations["rollout"]
        rolls_on = (
            msg.move_id == "rollout"
            and msg.kwargs.from_ is None
            and turns < ROLLOUT_TURNS - 1
            and not _move_was_unsuccessful(msg, messages)
        )
        pkmn.volatile_status_durations["rollout"] = turns + 1 if rolls_on else 0

    move_self = all_move_json.get(msg.move_id, {}).get(constants.SELF) or {}
    if move_self.get(constants.VOLATILE_STATUS) != constants.LOCKED_MOVE:
        return
    # the z-move of outrage is only used once, a dance copied by dancer as well
    if "zeffect" in msg.kwargs or not (
        msg.kwargs.from_ is None or msg.kwargs.is_from(constants.LOCKED_MOVE)
    ):
        return

    was_locked = constants.LOCKED_MOVE in pkmn.volatile_statuses
    side.locked_move_continues = True
    if battle.gen.locked_move_must_hit and _move_was_unsuccessful(msg, messages):
        side.locked_move_continues = (
            battle.gen.locked_move_ends_at_end_of_turn
            and was_locked
            and any(
                _is_blocked_by_protect(m)
                for m in itertools.takewhile(
                    lambda m: not isinstance(m, (Move, Cant, Switch, Upkeep)), messages
                )
            )
        )

    if not was_locked and side.locked_move_continues:
        logger.info("Adding lockedmove to {}".format(pkmn.name))
        pkmn.volatile_statuses.append(constants.LOCKED_MOVE)
    elif (
        was_locked
        and not battle.gen.locked_move_ends_at_end_of_turn
        and (
            not side.locked_move_continues
            or pkmn.volatile_status_durations[constants.LOCKED_MOVE]
            >= MAX_LOCKED_MOVE_TURNS - 1
        )
    ):
        remove_locked_move(pkmn)


def _explains_unseen_leftovers(battle: Battle, msg: Message) -> bool:
    """
    Whether this message, which was not applied yet, means that the opponent's leftovers would not
    have shown up this turn even though it may end the turn with less than its max hp
    """
    pkmn = battle.opponent.active
    if isinstance(msg, Damage) and battle.is_opponent_side(msg.pokemon.side):
        # there was nothing to heal yet when it was the leftovers' turn
        return pkmn.hp == pkmn.max_hp and (
            constants.PARTIALLY_TRAPPED in msg.kwargs
            or (
                msg.kwargs.from_ is not None
                and msg.kwargs.from_.id in DAMAGE_AFTER_LEFTOVERS
            )
        )
    if isinstance(msg, End) and battle.is_opponent_side(msg.pokemon.side):
        # these end after the leftovers were already blocked
        return msg.effect.id in LEFTOVERS_BLOCKING_VOLATILES
    if isinstance(msg, FieldEnd):
        return msg.effect.id == constants.MAGIC_ROOM
    if isinstance(msg, Upkeep):
        return item_may_be_suppressed(battle, pkmn) or any(
            v in pkmn.volatile_statuses for v in LEFTOVERS_BLOCKING_VOLATILES
        )
    return False


def rule_out_leftovers(pkmn: Pokemon):
    """
    To be called at the end of a turn where leftovers and black sludge would have revealed themselves
    if the pokemon was missing hp
    """
    # a pokemon that fainted does not heal. It may be revived later
    if 0 < pkmn.hp < pkmn.max_hp:
        logger.info(
            "{} has less than maxhp during upkeep, no longer guessing leftovers or blacksludge".format(
                pkmn.name
            )
        )
        pkmn.impossible_items.add(constants.LEFTOVERS)
        pkmn.impossible_items.add(constants.BLACK_SLUDGE)


def process_battle_updates(battle: Battle):
    messages = parse_lines(battle.msg_list)
    check_speed_ranges(battle, messages)
    unseen_leftovers_explained = False
    for i, msg in enumerate(messages):
        unseen_leftovers_explained |= _explains_unseen_leftovers(battle, msg)
        apply_message(battle, msg)

        if isinstance(msg, Move):
            update_locked_move(battle, msg, messages[i + 1 :])

        if isinstance(msg, Move) and battle.is_opponent_side(msg.user.side):
            if msg.move_id == constants.HIDDEN_POWER:
                check_opponent_hiddenpower(battle, messages[i + 1])
            check_choicescarf(battle, messages)
            restore_sets_proven_by_moves(battle)
            item_works = not item_may_be_suppressed(battle, battle.opponent.active)
            if item_works:
                rule_out_gem(battle.opponent.active, msg, messages[i + 1 :])
            damage_dealt = get_damage_dealt(battle, msg, messages[i + 1 :])
            if damage_dealt:
                if item_works and not _left_before_life_orb_recoil(
                    messages[i + 1 :], battle.opponent.name
                ):
                    rule_out_life_orb(battle.opponent.active)
                update_dataset_possibilities(battle, damage_dealt, "damage_dealt")
                move_sticky_barb(battle, battle.opponent, damage_dealt.move)

        elif isinstance(msg, Move):
            damage_dealt = get_damage_dealt(battle, msg, messages[i + 1 :])
            if damage_dealt:
                update_dataset_possibilities(battle, damage_dealt, "damage_received")
                move_sticky_barb(battle, battle.user, damage_dealt.move)

        elif (
            isinstance(msg, Switch)
            and not msg.is_drag
            and battle.is_opponent_side(msg.pokemon.side)
        ):
            check_heavydutyboots(battle, messages[i + 1 :])

        elif isinstance(msg, Upkeep):
            if not unseen_leftovers_explained:
                rule_out_leftovers(battle.opponent.active)
            unseen_leftovers_explained = False

    battle.msg_list.clear()


async def async_update_battle(battle, msg):
    return update_battle(battle, msg)
