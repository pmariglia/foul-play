from dataclasses import dataclass, replace
from enum import Enum, auto
from typing import Callable

from fp.config import FoulPlayConfig


class StatCalculation(Enum):
    MODERN = auto()
    GEN_1_2 = auto()
    CHAMPIONS = auto()


def _modern_max_pp(base_pp: int) -> int:
    return int(base_pp * 1.6)


def _gen_1_2_max_pp(base_pp: int) -> int:
    # pp could not be higher than 61
    return min(61, _modern_max_pp(base_pp))


def _champions_max_pp(base_pp: int) -> int:
    return int(int(base_pp / 5 + 1) * 4)


@dataclass(frozen=True)
class GenerationMechanics:
    # gen1-4 formats reveal the opponent's pokemon one at a time instead of via team preview
    has_team_preview: bool = True

    # items/abilities that only exist (or can only be inferred) in certain generations
    heavy_duty_boots_exists: bool = True
    choice_scarf_exists: bool = True
    megas_exist: bool = False

    # reverse damage calculation to narrow down sets is unreliable in gen1/gen2
    supports_reverse_damage_checking: bool = True

    # paralysis quarters speed in gen1-6, halves it in gen7+
    paralysis_speed_divisor: int = 2
    # gen3/gen4 paralysis is rounded together with the other speed modifiers, instead of
    # being rounded down after them
    paralysis_is_a_speed_modifier: bool = False

    # gen5+ taunt and encore end after a number of turns, and last a turn longer on a pokemon that has
    # already moved. Before that encore is counted in moves
    taunt_and_encore_extended_after_moving: bool = True

    # the number of turns, including the one it starts in, that the engine expects e.g. whirlpool to last
    partial_trapping_turns: int = 5

    # gen9 dauntless shield, intrepid sword and battle bond only activate once per battle
    has_once_per_battle_abilities: bool = True

    # the damage of toxic increases at the end of every turn, even when the damage is prevented.
    # in gen1/gen2 the damage is dealt after the pokemon moves instead
    toxic_count_increments_end_of_turn: bool = True

    # a pokemon whose protect was broken, e.g. by feint, can use protect again without a chance to fail
    breaking_protect_resets_count: bool = True

    # gen2 does not mark the later turns of e.g. outrage with `[from] lockedmove`
    locked_move_is_marked: bool = True
    # whether a pokemon stops being locked into e.g. outrage when it misses or is blocked
    locked_move_must_hit: bool = True
    # gen3/gen4 the pokemon is locked until the end of the turn, rather than until it has moved.
    # being blocked by protect does not end it either
    locked_move_ends_at_end_of_turn: bool = False

    # gen3/gen4 a berry is only eaten after the pokemon that have to be replaced were replaced
    berries_wait_for_forced_switches: bool = False

    # gen3/gen4 intimidate is not announced if the opposing pokemon has a substitute
    substitute_hides_intimidate: bool = False

    # whether the pokemon that baton pass is used on is trapped if the user was
    baton_pass_passes_trapped: bool = False
    # whether a pokemon stays trapped when the pokemon that trapped it uses baton pass
    baton_pass_keeps_opponent_trapped: bool = False

    # gen3-5 weather set by an ability lasts forever
    ability_weather_is_permanent: bool = False

    # gen3 does not announce pressure on switch-in
    pressure_revealed_on_switch_in: bool = True

    # whether truant alternates at the end of every turn, instead of when the pokemon tries to move
    truant_alternates_end_of_turn: bool = False
    # gen3 a pokemon with truant loafs first if it was sent out after the end of the turn
    truant_starts_on_switch_in: bool = False

    # from gen5 on a transformed pokemon's hidden power keeps the type of the pokemon itself
    transform_copies_hidden_power_type: bool = False

    # gen1/gen2 round what is left of a stat after it was lowered, e.g. to 66% instead of 2/3
    lowered_stats_are_percentages: bool = False

    tailwind_duration: int = 4

    # gen1-4 a move copied by mimic only has 5 pp
    mimic_copies_5_pp: bool = False

    # gen1/gen2 a badly poisoned pokemon is only poisoned after switching out
    toxic_becomes_poison_on_switch_out: bool = False

    # gen5 rest turns are reset upon switching
    rest_turns_reset_on_switch: bool = False

    # gen3 consecutive sleep talks modify rest/sleep turns on switch-out
    tracks_consecutive_sleep_talks: bool = False

    # gen4 simple doubles the effect of stat stages, later it doubles the stages when they are gained
    simple_doubles_effective_stages: bool = False

    # gen1 binding moves (wrap etc.) lock the opponent until released
    partial_trapping_mechanics: bool = False

    # gen1 swordsdance/agility nullify the effects of burn/paralysis
    stat_modification_glitches: bool = False

    # gen6+ psych up also copies focus energy, dragon cheer and laser focus
    copyboost_copies_crit_volatiles: bool = True

    # champions has no regenerator healing on switch-out
    regenerator_heals_on_switch_out: bool = True

    # champions uses different EV budgets than other randombattle formats
    randombattle_evs: tuple[int, int, int, int, int, int] = (85,) * 6
    max_ev: int = 252

    # the request JSON only includes a pokemon's current ability in gen7+
    # gen1-6 only include its base ability
    request_has_current_ability: bool = True

    # the base power appended to hiddenpower move names (e.g. hiddenpowerice60):
    # gen1-5 hiddenpower has 70 base power
    hidden_power_base_damage_string: str = "60"

    stat_calculation: StatCalculation = StatCalculation.MODERN
    max_pp: Callable[[int], int] = _modern_max_pp


GEN9 = GenerationMechanics()
GEN9CHAMPIONS = replace(
    GEN9,
    megas_exist=True,
    regenerator_heals_on_switch_out=False,
    randombattle_evs=(11,) * 6,
    max_ev=32,
    stat_calculation=StatCalculation.CHAMPIONS,
    max_pp=_champions_max_pp,
)
GEN8 = replace(GEN9, has_once_per_battle_abilities=False)
GEN7 = replace(
    GEN8,
    heavy_duty_boots_exists=False,
    megas_exist=True,
    baton_pass_passes_trapped=True,
)
GEN6 = replace(GEN7, paralysis_speed_divisor=4, request_has_current_ability=False)
GEN5 = replace(
    GEN6,
    breaking_protect_resets_count=False,
    megas_exist=False,
    ability_weather_is_permanent=True,
    rest_turns_reset_on_switch=True,
    hidden_power_base_damage_string="70",
    copyboost_copies_crit_volatiles=False,
)
GEN4 = replace(
    GEN5,
    truant_alternates_end_of_turn=True,
    transform_copies_hidden_power_type=True,
    tailwind_duration=3,
    mimic_copies_5_pp=True,
    has_team_preview=False,
    rest_turns_reset_on_switch=False,
    taunt_and_encore_extended_after_moving=False,
    partial_trapping_turns=4,
    simple_doubles_effective_stages=True,
    baton_pass_keeps_opponent_trapped=True,
    berries_wait_for_forced_switches=True,
    substitute_hides_intimidate=True,
    paralysis_is_a_speed_modifier=True,
    locked_move_ends_at_end_of_turn=True,
)
GEN3 = replace(
    GEN4,
    truant_starts_on_switch_in=True,
    choice_scarf_exists=False,
    pressure_revealed_on_switch_in=False,
    tracks_consecutive_sleep_talks=True,
)
GEN2 = replace(
    GEN3,
    toxic_becomes_poison_on_switch_out=True,
    lowered_stats_are_percentages=True,
    max_pp=_gen_1_2_max_pp,
    toxic_count_increments_end_of_turn=False,
    locked_move_is_marked=False,
    paralysis_is_a_speed_modifier=False,
    locked_move_must_hit=False,
    locked_move_ends_at_end_of_turn=False,
    ability_weather_is_permanent=False,
    pressure_revealed_on_switch_in=True,
    tracks_consecutive_sleep_talks=False,
    supports_reverse_damage_checking=False,
    stat_calculation=StatCalculation.GEN_1_2,
)
GEN1 = replace(
    GEN2,
    partial_trapping_mechanics=True,
    stat_modification_glitches=True,
)

GENERATIONS = {
    "gen1": GEN1,
    "gen2": GEN2,
    "gen3": GEN3,
    "gen4": GEN4,
    "gen5": GEN5,
    "gen6": GEN6,
    "gen7": GEN7,
    "gen8": GEN8,
    "gen9": GEN9,
    "gen9champions": GEN9CHAMPIONS,
}


def generation_mechanics(generation: str) -> GenerationMechanics:
    return GENERATIONS[generation]


def current_generation_mechanics() -> GenerationMechanics:
    return generation_mechanics(FoulPlayConfig.format_spec.generation)
