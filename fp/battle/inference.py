from copy import deepcopy
import logging
from math import ceil

from fp import constants
from fp.data import all_move_json
from fp.data import pokedex
from fp.battle.state import DamageDealt
from fp.battle.state import StatRange
from fp.search.poke_engine_helpers import poke_engine_get_damage_rolls
from fp.battle.helpers import (
    normalize_name,
)
from fp.battle.helpers import (
    is_not_very_effective,
    is_super_effective,
    is_neutral_effectiveness,
)
from fp.battle.state import boost_multiplier
from fp.battle.protocol_types import EffectKind
from fp.battle.protocol_messages import (
    Activate,
    Boost,
    Cant,
    Crit,
    Damage,
    EndItem,
    Heal,
    Message,
    Mega,
    UltraBurst,
    Miss,
    Move,
    Replace,
    Resisted,
    Status,
    SuperEffective,
    Switch,
    Unboost,
    Unknown,
    Upkeep,
)


logger = logging.getLogger(__name__)

WEATHER_SPEED_ABILITIES = {"swiftswim", "chlorophyll", "sandrush", "slushrush"}

# effects that can change turn order irrespective of speed
TURN_ORDER_ACTIVATIONS = {"quickclaw", "quickdraw", "custapberry"}


def _is_turn_separator(msg: Message) -> bool:
    # a bare `|` line separates the actions within a turn
    return isinstance(msg, Unknown) and msg.type == ""


def _is_switch(msg: Message) -> bool:
    return isinstance(msg, Switch) and not msg.is_drag


def _is_end_of_move(msg: Message) -> bool:
    return (
        isinstance(msg, (Move, Upkeep, Miss))
        or _is_switch(msg)
        or _is_turn_separator(msg)
    )


def _is_confusion_activation(msg: Message) -> bool:
    return isinstance(msg, Activate) and msg.effect.id == constants.CONFUSION


def _changes_turn_order(msg: Message) -> bool:
    return (isinstance(msg, Activate) and msg.effect.id in TURN_ORDER_ACTIVATIONS) or (
        isinstance(msg, EndItem) and normalize_name(msg.item) in TURN_ORDER_ACTIVATIONS
    )


def _is_revival_blessing_heal(msg: Message) -> bool:
    return isinstance(msg, Heal) and msg.kwargs.is_from(
        "revivalblessing", EffectKind.MOVE
    )


def _speed_boost_before_first_move(messages: list[Message]) -> bool:
    # |-terastallize|p1a: Ogerpon|Grass
    # |-boost|p1a: Ogerpon|spe|1
    for msg in messages:
        if isinstance(msg, Move):
            return False
        if isinstance(msg, (Boost, Unboost)) and msg.stat == "spe":
            return True
    return False


def _turn_order_is_unreliable(battle, messages: list[Message]) -> bool:
    """
    Whether the order of the moves in these messages may not come from speed and priority alone,
    in which case it cannot be used to infer anything about speed
    """
    if (
        neutralizing_gas_is_active(battle)
        or gastro_acid_is_active(battle)
        or transformed_pokemon_is_active(battle)
        or bots_weather_speed_is_uncertain(battle)
        # the boosts from before the turn are used, which are not the ones that decided the order
        or _speed_boost_before_first_move(messages)
        # a choice scarf does nothing
        or battle.magic_room
        or any(
            side.active is not None and side.active.item in constants.MOVE_LAST_ITEMS
            for side in (battle.user, battle.opponent)
        )
    ):
        return True

    return any(
        # if either side switched, there is nothing to compare
        _is_switch(msg)
        # the speed that decided the order may be from before or after changing forme
        or isinstance(msg, (Mega, UltraBurst))
        # a pokemon that could not move or hit itself in confusion
        # may have chosen a priority move
        or isinstance(msg, Cant)
        or _is_confusion_activation(msg)
        # quick claw, quick draw, or custap berry
        or _changes_turn_order(msg)
        # choosing a revival blessing target splits the turn across two requests,
        # so the moves seen here are not the whole turn
        or _is_revival_blessing_heal(msg)
        for msg in messages
    )


def could_ever_have_ability(pokemon, ability: str) -> bool:
    # includes an ability its species does not have, e.g. from trace
    return pokemon.ability == ability or ability in [
        normalize_name(a) for a in pokedex[pokemon.name][constants.ABILITIES].values()
    ]


def could_have_ability(pokemon, ability: str) -> bool:
    if pokemon.ability is not None:
        return pokemon.ability == ability
    return could_ever_have_ability(pokemon, ability)


def item_may_be_suppressed(battle, pokemon) -> bool:
    """Whether the pokemon's item may do nothing, so that not seeing it does not mean anything"""
    return (
        battle.magic_room
        or "embargo" in pokemon.volatile_statuses
        or could_have_ability(pokemon, "klutz")
    )


def could_move_last_in_priority_bracket(pokemon, move_name) -> bool:
    return (
        move_name in all_move_json
        and all_move_json[move_name][constants.CATEGORY]
        == constants.MoveCategory.STATUS
        and could_ever_have_ability(pokemon, "myceliummight")
    )


def can_have_priority_modified(battle, pokemon, move_name):
    return (
        could_ever_have_ability(pokemon, "prankster")
        or (move_name == "grassyglide" and battle.field == constants.Terrain.GRASSY)
        or could_move_last_in_priority_bracket(pokemon, move_name)
        # gale wings gives flying moves +1 priority. From gen7 that is only at full HP,
        # but the HP when the move was used is not known here
        or (
            move_name in all_move_json
            and all_move_json[move_name][constants.TYPE] == "flying"
            and could_ever_have_ability(pokemon, "galewings")
        )
        # triage gives healing moves, including draining moves like giga drain, +3 priority
        or (
            move_name in all_move_json
            and all_move_json[move_name].get("flags", {}).get("heal")
            and could_ever_have_ability(pokemon, "triage")
        )
    )


def neutralizing_gas_is_active(battle):
    # neutralizing gas suppresses abilities that modify speed (e.g. slowstart, swiftswim),
    # so turn order cannot be reasoned about without knowing exactly which are suppressed
    return any(
        side.active is not None and side.active.ability == "neutralizinggas"
        for side in (battle.user, battle.opponent)
    )


def gastro_acid_is_active(battle):
    # like neutralizing gas: a suppressed ability does not modify speed
    return any(
        side.active is not None
        and constants.GASTRO_ACID in side.active.volatile_statuses
        for side in (battle.user, battle.opponent)
    )


def bots_weather_speed_is_uncertain(battle):
    """
    Whether the weather may or may not boost the bot's speed, because the opponent's unknown ability
    could be suppressing it. gen3/gen4 do not announce cloud nine and air lock
    """
    return (
        battle.effective_weather is not None
        and battle.user.active is not None
        and battle.user.active.ability in WEATHER_SPEED_ABILITIES
        and battle.opponent.active is not None
        and any(
            could_have_ability(battle.opponent.active, a)
            for a in constants.WEATHER_SUPPRESSING_ABILITIES
        )
    )


def transformed_pokemon_is_active(battle):
    # a transformed pokemon has the stats of the other side: the bot's are a guess when it
    # transformed into the opponent.
    # ditto's speed is unreliable: quick powder doubles it before it transforms,
    # and transforming replaces its stats, so turn order says nothing useful about it
    return any(
        side.active is not None
        and (
            side.active.name == "ditto"
            or constants.TRANSFORM in side.active.volatile_statuses
        )
        for side in (battle.user, battle.opponent)
    )


def can_have_speed_modified(battle, pokemon):
    return (
        (pokemon.item is None and could_ever_have_ability(pokemon, "unburden"))
        or (
            battle.effective_weather in constants.RAINY_WEATHERS
            and could_have_ability(pokemon, "swiftswim")
        )
        or (
            battle.effective_weather in constants.SUNNY_WEATHERS
            and could_have_ability(pokemon, "chlorophyll")
        )
        or (
            battle.effective_weather == constants.Weather.SAND
            and could_have_ability(pokemon, "sandrush")
        )
        or (
            battle.effective_weather in constants.HAIL_OR_SNOW
            and could_have_ability(pokemon, "slushrush")
        )
        or (
            battle.field == constants.Terrain.ELECTRIC
            and could_have_ability(pokemon, "surgesurfer")
        )
        or (pokemon.status is not None and could_have_ability(pokemon, "quickfeet"))
        or _simple_can_modify_speed(battle, pokemon)
    )


def _simple_can_modify_speed(battle, pokemon):
    return (
        battle.gen.simple_doubles_effective_stages
        and pokemon.boosts[constants.SPEED] != 0
        and could_have_ability(pokemon, "simple")
    )


def get_used_move_id(battle, msg: Move) -> str | None:
    """
    The move that was chosen for a |move| message, or None if it cannot be known.
    A generic damaging Z-Move does not say which move it came from, but the bot
    knows which move it chose itself
    """
    # the only way this _doesn't_ return is if the move from the protocol does
    # not map to a base move with 100% certainty. e.g. "inferno overdrive"
    if msg.base_move_id is not None:
        return msg.base_move_id

    # the bot only knows the move it chose itself, and a move called by another
    # move (e.g. a damaging move called by Z-Sleep Talk) was not the one it chose
    if battle.is_opponent_side(msg.user.side) or msg.kwargs.from_ is not None:
        return None

    selected_move = battle.user.last_selected_move.move
    if selected_move.startswith(constants.SWITCH_STRING + " "):
        return None
    return normalize_name(selected_move)


def get_move_information(battle, msg: Move):
    # Given a |move| message, extract the side that used the move and the move object
    # The move object is None if the move that was chosen cannot be known
    move_id = get_used_move_id(battle, msg)
    if move_id is None:
        return msg.user.side, None
    try:
        return msg.user.side, all_move_json[move_id]
    except KeyError:
        logger.warning(
            "Unknown move {} - using standard 0 priority move".format(move_id)
        )
        return msg.user.side, {constants.ID: "unknown", constants.PRIORITY: 0}


def check_speed_ranges(battle, messages: list[Message]):
    """
    Intention:
        This function is intended to set the min or max possible speed that the opponent's
        active Pokemon could possibly have given a turn that just happened.

        For example: if both the bot and the opponent use an equal priority move but the
        opponent moves first, then the opponent's min_speed attribute will be set to the
        bots actual speed. This is because the opponent must have at least that much speed
        for it to have gone first.

        These min/max speeds are set without knowledge of items. If the opponent goes first
        when having a choice scarf then min speed will still be set to the bots speed. When
        it comes time to guess a Pokemon's possible set(s), the item must be taken into account
        as well when determining the final speed of a Pokemon. Abilities are NOT taken into
        consideration because their speed modifications are subject to certain conditions
        being present, whereas a choice scarf ALWAYS boosts speed.

        If there is a situation where an ability could have modified the turn order (either by
        changing a move's priority or giving a Pokemon more speed) then this check should be
        skipped. Examples are:
            - either side switched
            - the opponent COULD have a speed-boosting weather ability AND that weather is up
            - the opponent COULD have prankster and it used a status move
            - Grassy Glide is used when Grassy Terrain is up
            - neutralizing gas is active
            - the slower pokemon COULD have mycelium might and used a status move
    """
    if _turn_order_is_unreliable(battle, messages):
        return

    moves = [get_move_information(battle, m) for m in messages if isinstance(m, Move)]
    number_of_moves = len(moves)
    if number_of_moves not in [1, 2]:
        return

    # `mv is None` means a damaging z-move with an unknown base move
    # a Z-Move has the priority of the move it came from, so if that move
    # is unknown, it cannot be known whether both moves had the same priority
    if any(mv is None for _, mv in moves):
        return

    if (
        number_of_moves == 1
        and moves[0][0] == battle.opponent.name
        and moves[0][1][constants.ID] != "pursuit"
    ):
        moves.append(
            (
                battle.user.name,
                all_move_json[normalize_name(battle.user.last_selected_move.move)],
            )
        )

    # if the bot knocked out the opponent there's nothing to do here
    elif number_of_moves == 1:
        return

    if (
        moves[0][1][constants.PRIORITY] != moves[1][1][constants.PRIORITY]
        or moves[0][1][constants.ID] == "encore"
    ):
        return

    bot_went_first = moves[0][0] == battle.user.name

    if (
        battle.opponent.active is None
        or battle.opponent.active.item == "choicescarf"
        or can_have_speed_modified(battle, battle.opponent.active)
        or (
            not bot_went_first
            and can_have_priority_modified(
                battle, battle.opponent.active, moves[0][1][constants.ID]
            )
        )
        or (
            bot_went_first
            and can_have_priority_modified(
                battle, battle.user.active, moves[0][1][constants.ID]
            )
        )
        or could_move_last_in_priority_bracket(
            battle.opponent.active if bot_went_first else battle.user.active,
            moves[1][1][constants.ID],
        )
        or _simple_can_modify_speed(battle, battle.user.active)
    ):
        return

    bot_speed = battle.get_effective_speed(battle.user)

    opponent = battle.opponent.active
    opponent_boost = boost_multiplier(opponent.boosts[constants.SPEED])
    modifier = 1
    if opponent.item in constants.SPEED_HALVING_ITEMS:
        modifier /= 2
    if any(
        v in opponent.volatile_statuses for v in ("protosynthesisspe", "quarkdrivespe")
    ):
        modifier *= 1.5
    if constants.SLOW_START in opponent.volatile_statuses:
        modifier /= 2
    if battle.opponent.side_conditions[constants.TAILWIND]:
        modifier *= 2
    paralyzed = opponent.status == constants.Status.PARALYZED
    opponent_multiplier = opponent_boost * modifier
    if paralyzed:
        opponent_multiplier /= battle.gen.paralysis_speed_divisor

    def effective_speed(speed):
        return battle.apply_speed_modifiers(speed * opponent_boost, modifier, paralyzed)

    # we want to swap which attribute gets updated in trickroom because the slower pokemon goes first
    if battle.trick_room:
        bot_went_first = not bot_went_first

    if bot_went_first:
        # effective speeds are rounded down, so this is the highest speed whose effective speed
        # is not above the bot's
        speed_threshold = ceil((bot_speed + 1) / opponent_multiplier - 1e-6) - 1
        while effective_speed(speed_threshold + 1) <= bot_speed:
            speed_threshold += 1
        opponent_max_speed = min(
            battle.opponent.active.speed_range.max, speed_threshold
        )
        battle.opponent.active.speed_range = StatRange(
            min=battle.opponent.active.speed_range.min, max=opponent_max_speed
        )
        logger.info(
            "Updated {}'s max speed to {}".format(
                battle.opponent.active.name, battle.opponent.active.speed_range.max
            )
        )

    else:
        speed_threshold = int(bot_speed / opponent_multiplier + 1e-6)
        # a lower speed can be rounded up to the same effective speed
        while speed_threshold > 0 and effective_speed(speed_threshold - 1) >= bot_speed:
            speed_threshold -= 1
        opponent_min_speed = max(
            battle.opponent.active.speed_range.min, speed_threshold
        )
        battle.opponent.active.speed_range = StatRange(
            min=opponent_min_speed, max=battle.opponent.active.speed_range.max
        )
        logger.info(
            "Updated {}'s min speed to {}".format(
                battle.opponent.active.name, battle.opponent.active.speed_range.min
            )
        )


def check_opponent_hiddenpower(battle, msg: Message):
    """
    `msg` should be the message *after* |move|...|Hidden Power|...
    and is meant to be called for the opponent's pkmn only

    This function checks if the move was resisted, super-effective, or neutral.
    It then updates pkmn.hidden_power_possibilities based on that information
    """
    attacker = battle.opponent.active
    defender_types = battle.user.active.types
    logger.info(
        "Checking hiddenpower possibilities for opponent's {}".format(attacker.name)
    )
    logger.info(
        "Starting hiddenpower possibilities {}".format(
            attacker.hidden_power_possibilities
        )
    )

    if isinstance(msg, Resisted):
        logger.info("{} resisted hiddenpower".format(defender_types))
        for t in list(attacker.hidden_power_possibilities):
            if not is_not_very_effective(t, defender_types):
                attacker.hidden_power_possibilities.remove(t)

    elif isinstance(msg, SuperEffective):
        logger.info("{} was weak to hiddenpower".format(defender_types))
        for t in list(attacker.hidden_power_possibilities):
            if not is_super_effective(t, defender_types):
                attacker.hidden_power_possibilities.remove(t)

    elif isinstance(msg, Damage):
        logger.info("{} was neutral to hiddenpower".format(defender_types))
        for t in list(attacker.hidden_power_possibilities):
            if not is_neutral_effectiveness(t, defender_types):
                attacker.hidden_power_possibilities.remove(t)

    else:
        logger.info("Cannot update hiddenpower possibilities with: {}".format(msg))
        return

    logger.info(
        "Remaining hiddenpower possibilities: {}".format(
            attacker.hidden_power_possibilities
        )
    )


def check_choicescarf(battle, messages: list[Message]):
    if (
        not battle.gen.choice_scarf_exists
        or battle.user.last_selected_move.move.startswith("switch ")
        or _turn_order_is_unreliable(battle, messages)
    ):
        return

    moves = [get_move_information(battle, m) for m in messages if isinstance(m, Move)]
    number_of_moves = len(moves)

    # if the bot went first we cannot ever infer a choicescarf
    if number_of_moves not in [1, 2] or moves[0][0] == battle.user.name:
        return

    # `mv is None` means a damaging z-move with an unknown base move
    # a Z-Move has the priority of the move it came from, so if that move
    # is unknown, it cannot be known whether both moves had the same priority
    if any(mv is None for _, mv in moves):
        return

    elif number_of_moves == 1:
        moves.append(
            (
                battle.user.name,
                all_move_json[normalize_name(battle.user.last_selected_move.move)],
            )
        )

    if (
        moves[0][1][constants.PRIORITY] != moves[1][1][constants.PRIORITY]
        # the bot's move was replaced after the turn order was decided by the move it chose
        or moves[0][1][constants.ID] == "encore"
    ):
        return

    battle_copy = deepcopy(battle)
    if (
        battle.opponent.active is None
        or battle.opponent.active.item != constants.UNKNOWN_ITEM
        or not battle.opponent.active.can_have_choice_item
        or can_have_speed_modified(battle, battle.opponent.active)
        or can_have_priority_modified(
            battle, battle.opponent.active, moves[0][1][constants.ID]
        )
        or can_have_priority_modified(
            battle, battle.user.active, moves[1][1][constants.ID]
        )
        or _simple_can_modify_speed(battle, battle.user.active)
        or (
            battle_copy.user.active.ability == "unburden"
            and battle_copy.user.active.item is None
        )
    ):
        return

    battle.mode.assume_spread_for_speed_check(battle, battle_copy)
    opponent_effective_speed = battle_copy.get_effective_speed(battle_copy.opponent)
    bot_effective_speed = battle_copy.get_effective_speed(battle_copy.user)

    if battle.trick_room:
        has_scarf = opponent_effective_speed > bot_effective_speed
    else:
        has_scarf = bot_effective_speed > opponent_effective_speed

    if has_scarf:
        logger.info(
            "Opponent {} could not have gone first - setting it's item to choicescarf".format(
                battle.opponent.active.name
            )
        )
        battle.opponent.active.item = "choicescarf"
        battle.opponent.active.item_inferred = True


def get_damage_dealt(battle, msg: Move, next_messages: list[Message]):
    # the damage of a Z-Move cannot be compared to the damage of the move it came from
    if msg.is_z_move:
        return None

    move_name = msg.move_id
    critical_hit = False

    attacking_side = battle.side(msg.user.side)
    defending_side = battle.other_side(attacking_side)

    damage_dealt = None
    for next_msg in next_messages:
        # exit out since we are done with this pokemon's move
        if _is_end_of_move(next_msg):
            break

        elif isinstance(next_msg, Crit):
            critical_hit = True

        # a multi-hit move's earlier hit landed on a substitute, so a crit seen so far
        # belongs to that hit and not to the first one that damages the pokemon
        elif (
            isinstance(next_msg, Activate)
            and next_msg.effect.id == constants.SUBSTITUTE
            and next_msg.pokemon.side == defending_side.name
        ):
            critical_hit = False

        # the hit broke an illusion: the damage was dealt to zoroark, not the pokemon it was disguised as
        elif (
            isinstance(next_msg, Replace)
            and next_msg.pokemon.side == defending_side.name
        ):
            logger.info("Illusion broken by {}, ignoring its damage".format(move_name))
            return None

        # if '-damage' appears, we want to parse the percentage damage dealt.
        # damage with a `[from]` did not come from the move, e.g. the target hitting itself in confusion
        # |-damage|p2a: Goodra|63/100|[from] confusion
        elif (
            damage_dealt is None
            and isinstance(next_msg, Damage)
            and next_msg.pokemon.side == defending_side.name
            and next_msg.kwargs.from_ is None
        ):
            condition = next_msg.condition
            final_health = condition.hp
            maxhp = condition.max_hp
            # maxhp can be 0 if the targetted pokemon fainted
            # the message would be: "0 fnt"
            if maxhp == 0:
                maxhp = defending_side.active.max_hp

            damage_amount = (
                defending_side.active.hp / defending_side.active.max_hp
            ) * maxhp - final_health
            damage_percentage = round(damage_amount / maxhp, 4)

            logger.info(
                "{} did {}% damage to {} with {}".format(
                    attacking_side.active.name,
                    damage_percentage * 100,
                    defending_side.active.name,
                    move_name,
                )
            )
            damage_dealt = DamageDealt(
                attacker=attacking_side.active.name,
                defender=defending_side.active.name,
                move=move_name,
                percent_damage=damage_percentage,
                crit=critical_hit,
            )

    return damage_dealt


def _do_check(
    battle,
    battle_copy,
    possibilites,
    check_type,
    damage_dealt,
    bot_went_first,
    check_lower_bound,
    get_pkmn_set,
    allow_emptying=False,
):
    actual_damage_dealt = damage_dealt.percent_damage * battle_copy.user.active.max_hp

    # the bot sees its own HP exactly, so damage dealt to it has no rounding
    hp_display_allowance = 0

    indicies_to_remove = []
    num_starting_possibilites = len(possibilites)
    for i in range(num_starting_possibilites):
        p = get_pkmn_set(possibilites[i])

        if not battle.opponent.active.ability:
            battle_copy.opponent.active.ability = p.ability
        if battle.opponent.active.item == constants.UNKNOWN_ITEM:
            battle_copy.opponent.active.item = p.item
        battle_copy.opponent.active.set_spread(
            p.nature, ",".join(str(x) for x in p.evs)
        )

        if check_type == "damage_received":
            constant_hp_errror_allowance = battle_copy.opponent.active.level / 20
            actual_damage_dealt = (
                damage_dealt.percent_damage * battle_copy.opponent.active.max_hp
            )

            # the opponent's HP is shown as a whole percentage, so the true damage
            # can be up to 1% of its max HP either side of what was computed
            hp_display_allowance = 0.01 * battle_copy.opponent.active.max_hp

            if bot_went_first:
                opponent_move = constants.DO_NOTHING_MOVE
            else:
                opponent_move = battle_copy.opponent.last_used_move.move

            # a pokemon that could not move keeps a switch from an earlier turn as its
            # last used move. It did nothing this turn: it must not look like it switched in,
            # e.g. for stakeout
            # |drag|p1a: Giratina|Giratina, L75|100/100 slp
            # |turn|16
            # |cant|p1a: Giratina|slp
            if (
                opponent_move.startswith(constants.SWITCH_STRING + " ")
                and battle_copy.opponent.active.acted_since_switch_in
            ):
                opponent_move = constants.DO_NOTHING_MOVE

            damage, _ = poke_engine_get_damage_rolls(
                battle_copy, damage_dealt.move, opponent_move, bot_went_first
            )
        elif check_type == "damage_dealt":
            constant_hp_errror_allowance = battle_copy.user.active.level / 20
            _, damage = poke_engine_get_damage_rolls(
                battle_copy,
                battle_copy.user.last_selected_move.move,
                damage_dealt.move,
                bot_went_first,
            )
        else:
            raise ValueError("Invalid check_type: {}".format(check_type))

        if damage_dealt.crit:
            max_damage = damage[1]
        else:
            max_damage = damage[0]

        damage = [max_damage * 0.85, max_damage]
        lower_bound_violated = check_lower_bound and (
            actual_damage_dealt + hp_display_allowance
            < (damage[0] * 0.975 - constant_hp_errror_allowance)
        )
        upper_bound_violated = actual_damage_dealt - hp_display_allowance > (
            damage[1] * 1.025 + constant_hp_errror_allowance
        )
        if lower_bound_violated or upper_bound_violated:
            logger.debug(
                "{} is invalid based on reverse damage calc. damage_dealt={}, lower={}, upper={}".format(
                    p, actual_damage_dealt, damage[0], damage[1]
                )
            )
            indicies_to_remove.append(i)

    if len(indicies_to_remove) == num_starting_possibilites and not allow_emptying:
        logger.warning("Would remove all possibilities, not removing any")
        logger.info(f"{actual_damage_dealt=}")
        return

    if not indicies_to_remove:
        return

    battle.ruled_out_sets.remember(possibilites)
    for i in reversed(indicies_to_remove):
        possibilites.pop(i)


def restore_sets_proven_by_moves(battle):
    """
    Ruling out a set by its damage is a guess, but the moves the opponent used are certain: if no
    remaining set has them, the sets that do are possible after all
    """
    active = battle.opponent.active
    if battle.ruled_out_sets.is_empty() or active is None:
        return

    possibilities, _, allow_emptying = battle.mode.dataset_possibilities(battle)
    # these fall back to other data when no set is left
    if allow_emptying:
        return
    battle.ruled_out_sets.restore_if_none_fit(
        possibilities, lambda s: s.pkmn_moveset.makes_sense_on_pkmn(active)
    )


def _terastallized_low_base_power_move(battle, attacker, move_name) -> bool:
    if not attacker.terastallized:
        return False

    base_power = all_move_json[move_name]["basePower"]

    # grassy terrain halves these moves' base power before it is raised to 60
    if battle.field == constants.Terrain.GRASSY and move_name in [
        "earthquake",
        "bulldoze",
        "magnitude",
    ]:
        # magnitude's base power is random, so it is listed as 0
        if move_name == "magnitude":
            return True
        base_power /= 2

    return 0 < base_power < 60


def _pinch_ability_may_be_active(pkmn) -> bool:
    # the opponent's HP is shown rounded up to a whole percent, so its true HP can be
    # up to 1% of its max HP lower. When that range spans 1/3 we cannot tell whether
    # overgrow, blaze, etc. boosted the move
    pinch_abilities = {"overgrow", "blaze", "torrent", "swarm"}

    if pkmn.ability:
        abilities = {pkmn.ability}
    else:
        abilities = {
            normalize_name(a) for a in pokedex[pkmn.name][constants.ABILITIES].values()
        }
    return bool(abilities & pinch_abilities) and (
        pkmn.hp - 0.01 * pkmn.max_hp < pkmn.max_hp / 3 < pkmn.hp
    )


def update_dataset_possibilities(
    battle,
    damage_dealt,
    check_type,
):
    if (
        battle.wait
        or not battle.gen.supports_reverse_damage_checking
        # the engine does not have these
        or battle.magic_room
        or battle.wonder_room
        or damage_dealt.move == "frustration"
        or battle.opponent.active is None
        or battle.opponent.active.hp <= 0
        or battle.opponent.active.name
        in [
            "ditto",
            "shedinja",
            "terapagosterastal",
            "terapagosstellar",
            "meloetta",
            "meloettapirouette",
        ]
        or battle.user.active.name
        in [
            "ditto",
            "shedinja",
            "terapagosterastal",
            "terapagosstellar",
            "meloetta",
            "meloettapirouette",
        ]
        # zoroark was inferred from a move: which zoroark it is (and its level) is a guess
        # until its illusion ends
        or battle.opponent.active.zoroark_disguised_as is not None
        or damage_dealt.move not in all_move_json
        or all_move_json[damage_dealt.move][constants.CATEGORY]
        == constants.MoveCategory.STATUS
        or "multiaccuracy" in all_move_json[damage_dealt.move]
        or damage_dealt.move.startswith(constants.HIDDEN_POWER)
        or damage_dealt.percent_damage == 0
        or (
            check_type == "damage_dealt"
            and _pinch_ability_may_be_active(battle.opponent.active)
        )
        or (
            check_type == "damage_dealt"
            and _terastallized_low_base_power_move(
                battle, battle.opponent.active, damage_dealt.move
            )
        )
        or (
            check_type == "damage_received"
            and _terastallized_low_base_power_move(
                battle, battle.user.active, damage_dealt.move
            )
        )
        or (
            check_type == "damage_dealt"
            and battle.opponent.last_used_move.move != damage_dealt.move
        )
        or (
            check_type == "damage_received"
            and battle.user.last_used_move.move != damage_dealt.move
        )
        or damage_dealt.move
        in [
            "pursuit",
            "struggle",
            "counter",
            "mirrorcoat",
            "metalburst",
            "foulplay",
            "meteorbeam",
            "electroshot",
            "ficklebeam",
            "lashout",
            "ragefist",
            "shellsidearm",
            "futuresight",
            "beatup",
            "avalanche",
            "endeavor",
            "finalgambit",
            "superfang",
            "naturesmadness",
            "ruination",
            # double power if the user's last move failed, which is not tracked
            "stompingtantrum",
            "temperflare",
            "acrobatics",
        ]
    ):
        return

    battle_copy = deepcopy(battle)

    possibilites, smogon_possibilities, allow_emptying = (
        battle.mode.dataset_possibilities(battle)
    )

    check_lower_bound = True
    if check_type == "damage_dealt":
        user_percent_hp = round(battle.user.active.hp / battle.user.active.max_hp, 2)
        if abs(damage_dealt.percent_damage - user_percent_hp) < 0.02:
            check_lower_bound = False
        bot_went_first = (
            battle.user.last_used_move.turn == battle.opponent.last_used_move.turn
        )
    elif check_type == "damage_received":
        opponent_percent_hp = round(
            battle.opponent.active.hp / battle.opponent.active.max_hp, 2
        )
        if abs(damage_dealt.percent_damage - opponent_percent_hp) < 0.02:
            check_lower_bound = False
        bot_went_first = (
            battle.opponent.last_used_move.turn != battle.user.last_used_move.turn
        )
    else:
        raise ValueError("Invalid check_type: {}".format(check_type))

    logger.debug(f"{check_type=}")
    logger.debug(f"{check_lower_bound=}")
    logger.debug(f"{bot_went_first=}")

    _do_check(
        battle,
        battle_copy,
        possibilites,
        check_type,
        damage_dealt,
        bot_went_first,
        check_lower_bound,
        get_pkmn_set=lambda p: p.pkmn_set,  # full sets: PredictedPokemonSet
        allow_emptying=allow_emptying,
    )
    restore_sets_proven_by_moves(battle)

    if smogon_possibilities is not None:
        _do_check(
            battle,
            battle_copy,
            smogon_possibilities,
            check_type,
            damage_dealt,
            bot_went_first,
            check_lower_bound,
            get_pkmn_set=lambda p: p,  # smogon: bare PokemonSet trait combinations
            allow_emptying=False,  # never completely empty smogon stats
        )


def check_heavydutyboots(battle, messages: list[Message]):
    side_to_check = battle.opponent

    # the hazards may affect another pokemon later in the turn, e.g. one that roar drags in
    for i, msg in enumerate(messages):
        if isinstance(msg, Switch) and msg.pokemon.side == side_to_check.name:
            messages = messages[:i]
            break

    if (
        not battle.gen.heavy_duty_boots_exists
        or item_may_be_suppressed(battle, side_to_check.active)
        or side_to_check.active.item != constants.UNKNOWN_ITEM
        or "magicguard"
        in [
            normalize_name(a)
            for a in pokedex[side_to_check.active.name][constants.ABILITIES].values()
        ]
    ):
        return

    if side_to_check.side_conditions[constants.STEALTH_ROCK] > 0:
        pkmn_took_stealthrock_damage = False
        for msg in messages:
            # |-damage|p2a: Weedle|88/100|[from] Stealth Rock
            if (
                isinstance(msg, Damage)
                and msg.pokemon.side == side_to_check.name
                and msg.kwargs.is_from(constants.STEALTH_ROCK)
            ):
                pkmn_took_stealthrock_damage = True

        if not pkmn_took_stealthrock_damage:
            logger.info("{} has heavydutyboots".format(side_to_check.active.name))
            side_to_check.active.item = "heavydutyboots"
            side_to_check.active.item_inferred = True
        else:
            logger.info(
                "{} was affected by stealthrock, it cannot have heavydutyboots".format(
                    side_to_check.active.name
                )
            )
            side_to_check.active.impossible_items.add(constants.HEAVY_DUTY_BOOTS)

    elif (
        side_to_check.side_conditions[constants.SPIKES] > 0
        and "levitate"
        not in [
            normalize_name(a)
            for a in pokedex[side_to_check.active.name][constants.ABILITIES].values()
        ]
        and not side_to_check.active.has_type("flying")
        and side_to_check.active.ability != "levitate"
    ):
        pkmn_took_spikes_damage = False
        for msg in messages:
            # |-damage|p2a: Weedle|88/100|[from] Spikes
            if (
                isinstance(msg, Damage)
                and msg.pokemon.side == side_to_check.name
                and msg.kwargs.is_from(constants.SPIKES)
            ):
                pkmn_took_spikes_damage = True

        if not pkmn_took_spikes_damage:
            logger.info("{} has heavydutyboots".format(side_to_check.active.name))
            side_to_check.active.item = "heavydutyboots"
            side_to_check.active.item_inferred = True
        else:
            logger.info(
                "{} was affected by spikes, it cannot have heavydutyboots".format(
                    side_to_check.active.name
                )
            )
            side_to_check.active.impossible_items.add(constants.HEAVY_DUTY_BOOTS)
    elif (
        side_to_check.side_conditions[constants.TOXIC_SPIKES] > 0
        # these prevent the poison
        and battle.field != constants.Terrain.MISTY
        and side_to_check.side_conditions[constants.SAFEGUARD] <= 0
        and side_to_check.active.status is None
        and not side_to_check.active.has_type("flying")
        and not side_to_check.active.has_type("poison")
        and not side_to_check.active.has_type("steel")
        and side_to_check.active.ability != "levitate"
        and "levitate"
        not in [
            normalize_name(a)
            for a in pokedex[side_to_check.active.name][constants.ABILITIES].values()
        ]
        and side_to_check.active.ability not in constants.IMMUNE_TO_POISON_ABILITIES
        # the ability may not be revealed yet, e.g. comatose is announced after the switch
        and not any(
            normalize_name(a) in constants.IMMUNE_TO_POISON_ABILITIES
            for a in pokedex[side_to_check.active.name][constants.ABILITIES].values()
        )
    ):
        pkmn_took_toxicspikes_poison = False
        for msg in messages:
            # a pokemon can be toxic-ed from sources other than toxicspikes
            # stopping at one of these messages ensures those other sources aren't considered
            if isinstance(msg, (Move, Upkeep)) or _is_turn_separator(msg):
                break

            # |-status|p2a: Pikachu|psn
            if (
                isinstance(msg, Status)
                and (
                    msg.status == constants.Status.POISON
                    or msg.status == constants.Status.TOXIC
                )
                and msg.pokemon.side == side_to_check.name
            ):
                pkmn_took_toxicspikes_poison = True

        if not pkmn_took_toxicspikes_poison:
            logger.info("{} has heavydutyboots".format(side_to_check.active.name))
            side_to_check.active.item = "heavydutyboots"
            side_to_check.active.item_inferred = True
        else:
            logger.info(
                "{} was affected by toxicspikes, it cannot have heavydutyboots".format(
                    side_to_check.active.name
                )
            )
            side_to_check.active.impossible_items.add(constants.HEAVY_DUTY_BOOTS)

    elif (
        side_to_check.side_conditions[constants.STICKY_WEB] > 0
        and not side_to_check.active.has_type("flying")
        and "levitate"
        not in [
            normalize_name(a)
            for a in pokedex[side_to_check.active.name][constants.ABILITIES].values()
        ]
    ):
        pkmn_was_affected_by_stickyweb = False
        for msg in messages:
            # |-activate|p2a: Gengar|move: Sticky Web
            if (
                isinstance(msg, Activate)
                and msg.pokemon.side == side_to_check.name
                and msg.effect.id == constants.STICKY_WEB
            ):
                pkmn_was_affected_by_stickyweb = True

        if not pkmn_was_affected_by_stickyweb:
            logger.info("{} has heavydutyboots".format(side_to_check.active.name))
            side_to_check.active.item = "heavydutyboots"
            side_to_check.active.item_inferred = True
        else:
            logger.debug(
                "{} was affected by sticky web, it cannot have heavydutyboots".format(
                    side_to_check.active.name
                )
            )
            side_to_check.active.impossible_items.add(constants.HEAVY_DUTY_BOOTS)
