from copy import deepcopy
from collections import defaultdict
from collections import namedtuple

from fp import constants
import logging
from math import ceil

from fp.data import all_move_json
from fp.data import pokedex

from fp.battle.ruled_out_sets import RuledOutSets
from fp.battle.helpers import (
    possible_hidden_power_types,
    random_battles_evs,
)
from fp.battle.helpers import normalize_name
from fp.battle.helpers import calculate_stats
from fp.battle.protocol_types import Details, PokemonIdent
from fp.battle.request import Request, RequestPokemon
from fp.format_spec import FormatSpec
from fp.generations import (
    GenerationMechanics,
    current_generation_mechanics,
    generation_mechanics,
)


logger = logging.getLogger(__name__)


LastUsedMove = namedtuple("LastUsedMove", ["pokemon_name", "move", "turn"])
DamageDealt = namedtuple(
    "DamageDealt", ["attacker", "defender", "move", "percent_damage", "crit"]
)
StatRange = namedtuple("Range", ["min", "max"])


# Based on the format, this dict controls which pokemon will be replaced during team preview
# Some pokemon's forms are not revealed in team preview
smart_team_preview = {
    "gen8ou": {
        "urshifu": "urshifurapidstrike"  # urshifu banned in gen8ou
    },
    "gen9ou": {
        "urshifu": "urshifurapidstrike"  # urshifu banned in gen9ou
    },
    "gen9nationaldex": {
        "urshifu": "urshifurapidstrike"  # urshifu banned in gen9nationaldex
    },
    "gen9battlefactory": {
        "zacian": "zaciancrowned"  # only zaciancrowned is used in gen9battlefactory
    },
}


boost_multiplier_lookup = {
    -6: 2 / 8,
    -5: 2 / 7,
    -4: 2 / 6,
    -3: 2 / 5,
    -2: 2 / 4,
    -1: 2 / 3,
    0: 2 / 2,
    1: 3 / 2,
    2: 4 / 2,
    3: 5 / 2,
    4: 6 / 2,
    5: 7 / 2,
    6: 8 / 2,
}
LOWERED_STAT_PERCENTAGES = {-6: 25, -5: 28, -4: 33, -3: 40, -2: 50, -1: 66}


def boost_multiplier(boost: int) -> float:
    if boost < 0 and current_generation_mechanics().lowered_stats_are_percentages:
        return LOWERED_STAT_PERCENTAGES[boost] / 100
    return boost_multiplier_lookup[boost]


class Battle:
    def __init__(self, battle_tag):
        self.battle_tag = battle_tag
        self.user = Battler()
        self.opponent = Battler()
        self.weather = None
        self.weather_turns_remaining = -1
        self.weather_source = ""
        self.field = None
        self.field_turns_remaining = 0
        self.trick_room = False
        self.trick_room_turns_remaining = 0
        self.gravity = False
        # held items have no effect
        self.magic_room = False
        # defense and special defense are swapped
        self.wonder_room = False
        self.team_preview = False

        self.turn = False
        # the last move that was shown, including one that was called by e.g. sleep talk
        self.last_announced_move = None

        self.started = False
        self.rqid = None

        self.force_switch = False
        self.wait = False

        self.battle_type = None
        self.mode = None
        self.ruled_out_sets = RuledOutSets()
        # (the bot's pokemon, the opponent's) when the first may have taken a sticky barb by contact
        self.maybe_took_sticky_barb = None
        self.pokemon_format = ""
        self.generation = None
        self.time_remaining = None

        self.request: Request | None = None
        self.msg_list = []
        self.opponent_team_preview_affinities = None

    @property
    def format_spec(self) -> FormatSpec:
        return FormatSpec.from_format_string(self.pokemon_format)

    @property
    def gen(self) -> GenerationMechanics:
        return generation_mechanics(self.generation)

    @property
    def effective_weather(self):
        """The weather if it has an effect: it does nothing while cloud nine or air lock is active"""
        for side in (self.user, self.opponent):
            if (
                side.active is not None
                and side.active.hp > 0
                and side.active.ability in constants.WEATHER_SUPPRESSING_ABILITIES
                and constants.GASTRO_ACID not in side.active.volatile_statuses
            ):
                return None
        return self.weather

    def side(self, side_id: str) -> "Battler":
        return self.user if side_id == self.user.name else self.opponent

    def other_side(self, battler: "Battler") -> "Battler":
        return self.opponent if battler is self.user else self.user

    def is_opponent_side(self, side_id: str) -> bool:
        return self.side(side_id) is self.opponent

    def initialize_team_preview(self, opponent_pokemon: list[Details], battle_type):
        self.user.reserve.insert(0, self.user.active)
        self.user.active = None

        for details in opponent_pokemon:
            pokemon = Pokemon.from_details(details)

            if pokemon.name in smart_team_preview.get(battle_type, {}):
                new_pokemon_name = smart_team_preview[battle_type][pokemon.name]
                logger.info(
                    "Smart team preview: Replaced {} with {}".format(
                        pokemon.name, new_pokemon_name
                    )
                )
                pokemon = Pokemon(new_pokemon_name, pokemon.level)

            elif details.unknown_forme:
                pokemon.unknown_forme = True

            self.opponent.reserve.append(pokemon)

        self.started = True

    def during_team_preview(self): ...

    def mega_evolve_possible(self):
        return self.gen.megas_exist or self.format_spec.national_dex

    def get_effective_speed(self, battler):
        boosted_speed = battler.active.calculate_boosted_stats()[constants.SPEED]
        modifier = 1

        if (
            self.effective_weather in constants.SUNNY_WEATHERS
            and battler.active.ability == "chlorophyll"
        ):
            modifier *= 2
        elif (
            self.effective_weather in constants.RAINY_WEATHERS
            and battler.active.ability == "swiftswim"
        ):
            modifier *= 2
        elif (
            self.effective_weather == constants.Weather.SAND
            and battler.active.ability == "sandrush"
        ):
            modifier *= 2
        elif (
            self.effective_weather in constants.HAIL_OR_SNOW
            and battler.active.ability == "slushrush"
        ):
            modifier *= 2

        if (
            self.field == constants.Terrain.ELECTRIC
            and battler.active.ability == "surgesurfer"
        ):
            modifier *= 2

        # the volatile is needed because switching out ends the boost
        if (
            battler.active.ability == "unburden"
            and "unburden" in battler.active.volatile_statuses
            and not battler.active.item
        ):
            modifier *= 2
        elif (
            battler.active.ability == "quickfeet" and battler.active.status is not None
        ):
            modifier *= 1.5

        if battler.side_conditions[constants.TAILWIND]:
            modifier *= 2

        if "choicescarf" == battler.active.item:
            modifier *= 1.5
        elif battler.active.item in constants.SPEED_HALVING_ITEMS:
            modifier /= 2

        if any(
            vs in battler.active.volatile_statuses
            for vs in ["quarkdrivespe", "protosynthesisspe"]
        ):
            modifier *= 1.5

        if constants.SLOW_START in battler.active.volatile_statuses:
            modifier *= 0.5

        return self.apply_speed_modifiers(
            boosted_speed,
            modifier,
            paralyzed=constants.Status.PARALYZED == battler.active.status
            and battler.active.ability != "quickfeet",
        )

    def apply_speed_modifiers(self, boosted_speed, modifier, paralyzed: bool) -> int:
        """Rounds like PS: down after the boosts, to the nearest (a half down) after the modifiers"""
        if paralyzed and self.gen.paralysis_is_a_speed_modifier:
            modifier /= self.gen.paralysis_speed_divisor
        speed = ceil(int(boosted_speed + 1e-6) * modifier - 0.5)
        if paralyzed and not self.gen.paralysis_is_a_speed_modifier:
            speed //= self.gen.paralysis_speed_divisor
        return speed


def _ability_from_request(request_pkmn: RequestPokemon) -> str | None:
    if current_generation_mechanics().request_has_current_ability:
        return request_pkmn.ability
    return request_pkmn.base_ability


def _current_ability(pkmn: "Pokemon", request_pkmn: RequestPokemon) -> str | None:
    # when the request does not have the current ability, a temporary one (e.g. from trace or
    # transform) is only known from the protocol messages. It is None if transform copied a
    # pokemon whose ability is unknown
    if (
        not current_generation_mechanics().request_has_current_ability
        and pkmn.original_ability is not None
        and pkmn.ability != pkmn.original_ability
    ):
        return pkmn.ability
    return _ability_from_request(request_pkmn)


class Battler:
    def __init__(self):
        self.active = None
        self.reserve = []
        self.side_conditions = defaultdict(lambda: 0)

        self.name = None
        self.trapped = False
        self.baton_passing = False
        self.shed_tailing = False
        # the item that the active pokemon lost since the last move started
        self.item_lost_during_move = None
        self.dancer_activated = False
        # the last dance that was copied with dancer, which locks the holder of a choice item into it
        self.last_copied_dance = LastUsedMove("", "", 0)
        # an immunity that is shown now is not about `last_used_move`: it did damage already, or
        # something else happened since, e.g. magic bounce reflected a move or synchronize activated
        self.last_used_move_is_over = False
        self.used_protect_this_turn = False
        self.toxic_orb_activated_this_turn = False
        self.switched_in_this_turn = False
        # whether the active pokemon used its turn, even if something stopped it from moving
        self.moved_this_turn = False
        self.recharges_next_turn = False
        self.locked_move_continues = False
        self.wish = (0, 0)
        self.future_sight = (0, "")

        self.account_name = None

        self.team_dict = None

        # last_selected_move: The last move that was selected (Bot only)
        # last_used_move: The last move that was observed publicly (Bot and Opponent)
        # they may seem the same, but `last_selected_move` is important in situations where the bot selects
        #   a move but gets knocked out before it can use it
        self.last_selected_move = LastUsedMove("", "", 0)
        self.last_used_move = LastUsedMove("", "", 0)

    def num_revealed_pkmn(self) -> int:
        return len([p for p in [self.active] + self.reserve if p.revealed])

    def possible_mega_evolutions(self, must_be_revealed=False):
        result = {}
        for pkmn in self.reserve + [self.active]:
            if must_be_revealed and not pkmn.revealed:
                continue
            megas_possible = pkmn.get_mega_pkmn_info()
            for m in megas_possible:
                if pkmn.hp and (
                    pkmn.item == constants.UNKNOWN_ITEM or pkmn.item == m[1]
                ):
                    if pkmn.name not in result:
                        result[pkmn.name] = []
                    result[pkmn.name].append(m)
        return result

    def num_fainted_pkmn(self):
        num_fainted = 0
        for pkmn in self.reserve + [self.active]:
            if not pkmn.is_alive():
                num_fainted += 1

        return num_fainted

    def mega_revealed(self):
        return self.active.is_mega or any(p.is_mega for p in self.reserve)

    def reveal_zoroark(self, zoroark: "Pokemon"):
        """
        Replace the active pokemon with the zoroark that was disguised as it

        Everything that happened since the switch-in happened to zoroark. That is moved to it, and the
        pokemon it was disguised as goes back to what was known before the switch-in
        """
        disguise = self.active
        before = disguise.before_switch_in or Pokemon(disguise.name, disguise.level)

        logger.info(
            "{} is {}, restoring {} to what it was before switching in".format(
                disguise.name, zoroark.name, disguise.name
            )
        )

        for name in disguise.moves_used_since_switch_in:
            used = disguise.get_move(name)
            if used is None:
                continue
            known_before = before.get_move(name) or Move(name)
            move = zoroark.get_move(name) or zoroark.add_move(name)
            move.current_pp = max(
                0, move.current_pp - (known_before.current_pp - used.current_pp)
            )
        zoroark.moves_used_since_switch_in = disguise.moves_used_since_switch_in

        # zoroark does not have the pressure of the pokemon it was disguised as
        for pressured_move in disguise.pressured_moves:
            pressured_move.current_pp += 1

        zoroark.hp = zoroark.max_hp * disguise.hp / disguise.max_hp
        for attribute in (
            "status",
            "boosts",
            "volatile_statuses",
            "volatile_status_durations",
            "substitute_hit",
            "acted_since_switch_in",
            "rest_turns",
            "sleep_turns",
        ):
            setattr(zoroark, attribute, getattr(disguise, attribute))
        if constants.TYPECHANGE in disguise.volatile_statuses:
            zoroark.types = disguise.types

        # these may have been known about the disguise already, only changes are about zoroark
        if disguise.item != before.item:
            zoroark.item = disguise.item
            zoroark.item_inferred = disguise.item_inferred
            zoroark.knocked_off = disguise.knocked_off
        if zoroark.removed_item is None and before.removed_item is None:
            zoroark.removed_item = disguise.removed_item
        if before.can_have_choice_item and not disguise.can_have_choice_item:
            zoroark.can_have_choice_item = False
        zoroark.impossible_items |= disguise.impossible_items - before.impossible_items
        if disguise.terastallized and not before.terastallized:
            zoroark.terastallized = True
            zoroark.tera_type = disguise.tera_type

        if disguise.used_unknown_z_move and not before.used_unknown_z_move:
            zoroark.used_unknown_z_move = True

        disguise.restore_before_switch_in()

        self.reserve = [p for p in self.reserve if p is not zoroark]
        self.reserve.append(disguise)
        self.active = zoroark

    def find_pokemon_in_reserves(self, pkmn_name):
        for reserve_pkmn in self.reserve:
            if reserve_pkmn.name == pkmn_name or reserve_pkmn.base_name == pkmn_name:
                return reserve_pkmn
            if pkmn_name in [
                normalize_name(n)
                for n in pokedex.get(reserve_pkmn.name, {}).get("otherFormes", [])
            ]:
                return reserve_pkmn
        return None

    def find_reserve_pkmn_by_unknown_forme(self, pkmn_name):
        for reserve_pkmn in filter(lambda x: x.unknown_forme, self.reserve):
            pkmn_base_forme = normalize_name(pokedex[pkmn_name].get("changesFrom", ""))
            if pkmn_base_forme == reserve_pkmn.base_name:
                return reserve_pkmn
        return None

    def find_reserve_pokemon_by_nickname(self, pkmn_nickname):
        for reserve_pkmn in self.reserve:
            if pkmn_nickname == reserve_pkmn.nickname:
                return reserve_pkmn
        return None

    def find_revived_pokemon(self, pkmn_nickname):
        pkmn = self.find_reserve_pokemon_by_nickname(pkmn_nickname)
        if pkmn is not None:
            return pkmn
        # the nickname of a zoroark that was only inferred is not known
        return next(
            (
                p
                for p in self.reserve
                if p.nickname is None
                and p.hp <= 0
                and p.name in ("zoroark", "zoroarkhisui")
            ),
            None,
        )

    def lock_active_pkmn_first_turn_moves(self):
        # disable firstimpression and fakeout if the active pokemon has had a turn
        if self.active.acted_since_switch_in:
            for m in self.active.moves:
                if m.name in constants.FIRST_TURN_MOVES:
                    m.disabled = True

    def lock_active_pkmn_status_moves_if_active_has_assaultvest(self):
        if self.active.item == "assaultvest":
            for m in self.active.moves:
                if (
                    all_move_json[m.name][constants.CATEGORY]
                    == constants.MoveCategory.STATUS
                ):
                    m.disabled = True

    def choice_lock_moves(self):
        # if the active pokemon has a choice item and their last used move was by this pokemon -> lock their other moves
        if (
            self.active.item in constants.CHOICE_ITEMS
            and self.last_used_move.pokemon_name == self.active.name
            and self.last_used_move.move not in constants.ITEM_SWAPPING_MOVES
        ):
            for m in self.active.moves:
                if (
                    self.last_used_move.move == constants.HIDDEN_POWER
                    and m.name.startswith(constants.HIDDEN_POWER)
                ):
                    pass
                elif m.name != self.last_used_move.move:
                    m.disabled = True

    def taunt_lock_moves(self):
        if constants.TAUNT in self.active.volatile_statuses:
            for m in self.active.moves:
                if (
                    all_move_json[m.name][constants.CATEGORY]
                    == constants.MoveCategory.STATUS
                ):
                    m.disabled = True

    def locked_move_lock(self):
        if constants.LOCKED_MOVE in self.active.volatile_statuses:
            for m in self.active.moves:
                if m.name != self.last_used_move.move:
                    m.disabled = True

    def lock_moves(self):
        self.choice_lock_moves()
        self.lock_active_pkmn_status_moves_if_active_has_assaultvest()
        self.lock_active_pkmn_first_turn_moves()
        self.taunt_lock_moves()
        self.locked_move_lock()

    def _initialize_user_active_from_request(self, request: Request):
        active_request = request.active_pokemon_request
        self.active.can_mega_evo = active_request.can_mega_evo
        self.active.can_ultra_burst = active_request.can_ultra_burst
        self.active.can_dynamax = active_request.can_dynamax
        self.active.can_terastallize = active_request.can_terastallize or False

        # a locked move has no pp in the request. The end of the lock is not always announced:
        # own tempo prevents the confusion that shows it
        if constants.LOCKED_MOVE in self.active.volatile_statuses and any(
            m.pp is not None for m in active_request.moves
        ):
            logger.info("{} can choose its move again".format(self.active.name))
            self.active.volatile_statuses = [
                v for v in self.active.volatile_statuses if v != constants.LOCKED_MOVE
            ]
            self.active.volatile_status_durations[constants.LOCKED_MOVE] = 0

        # request JSON gives detailed information about the moves
        # available to the active pkmn. Take those as the source of truth
        self.active.moves.clear()
        for index, move in enumerate(active_request.moves):
            # hidden power's ID is always 'hiddenpower' regardless of the type
            # parse it separately from the 'move' key
            if move.id == constants.HIDDEN_POWER:
                self.active.add_move(normalize_name(move.move))
            else:
                self.active.add_move(move.id)
            self.active.moves[-1].disabled = move.disabled
            self.active.moves[-1].current_pp = move.pp if move.pp is not None else 1

            # PokemonShowdown disables these moves in the protocol after they are used once,
            # but poke-engine does not expect them to be disabled
            # poke-engine deals with this by not allowing these moves to be selected if they are the last used move
            if self.last_used_move.move in ["gigatonhammer", "bloodmoon"]:
                for m in self.active.moves:
                    if m.name == self.last_used_move.move and m.disabled:
                        m.disabled = False

            if active_request.can_z_move is not None:
                self.active.moves[index].can_z = active_request.can_z_move[index]

    def _set_trapped_from_request(self, request: Request):
        active_request = request.active_pokemon_request
        if active_request is None:
            self.trapped = False
        else:
            self.trapped = active_request.trapped or active_request.maybe_trapped

    def update_from_request(self, request: Request):
        """
        Updates the battler's information based on the request JSON
        This should be called with a cloned battle/battler so that the original is not modified
        """
        self._set_trapped_from_request(request)

        for index, request_pkmn in enumerate(request.side.pokemon):
            details_pkmn = Pokemon.from_details(request_pkmn.details)
            pkmn_name = details_pkmn.name
            pkmn_level = details_pkmn.level
            pkmn_status = details_pkmn.status
            if request_pkmn.active:
                if self.active.name != pkmn_name and self.active.base_name != pkmn_name:
                    raise ValueError(
                        "Active pokemon mismatch: expected {} or {}, got {}".format(
                            self.active.name, self.active.base_name, pkmn_name
                        )
                    )

                if request.active is not None:
                    self._initialize_user_active_from_request(request)

                pkmn = self.active
            else:
                pkmn = self.find_pokemon_in_reserves(pkmn_name)
                for move_name in request_pkmn.moves:
                    if not pkmn.get_move(move_name):
                        pkmn.add_move(move_name)

            pkmn.index = index + 1
            pkmn.level = pkmn_level
            pkmn.status = pkmn_status
            pkmn.nickname = request_pkmn.ident.nickname
            pkmn.reviving = request_pkmn.reviving
            pkmn.hp = request_pkmn.condition.hp
            pkmn.max_hp = request_pkmn.condition.max_hp
            pkmn.status = request_pkmn.condition.status
            pkmn.ability = _current_ability(pkmn, request_pkmn)
            pkmn.item = request_pkmn.item or None
            if constants.TRANSFORM in pkmn.volatile_statuses:
                # PS keeps the pokemon's own stats in the request while it is transformed.
                # the stats copied from its target are the ones it is using
                continue
            for stat, number in request_pkmn.stats.items():
                pkmn.stats[constants.STAT_ABBREVIATION_LOOKUPS[stat]] = number

    def re_initialize_active_pokemon_from_request(self, request: Request):
        """
        Re-initializes the active pokemon's stats based on the last request JSON that was received
        This is useful when the bot's active pkmn has mega-evolved. We need to get the new stats

        The pokemon is found by nickname when it is known, because the request reflects the end of
        the turn: a forme seen mid-turn may already have changed again (e.g. reverted on fainting).
        For the same reason the hp is not taken from it: the protocol messages carry the bot's exact hp
        """
        pokedex_name = normalize_name(pokedex[self.active.name][constants.NAME])
        if self.active.nickname is not None:
            request_active_pkmn = [
                p
                for p in request.side.pokemon
                if p.ident.nickname == self.active.nickname
            ]
        else:
            request_active_pkmn = [
                p
                for p in request.side.pokemon
                if normalize_name(p.details.species) == pokedex_name
                or normalize_name(p.details.species) == self.active.base_name
            ]
        assert (
            len(request_active_pkmn) == 1
        ), f"Didn't find exactly 1 {pokedex_name}, pokemon: {request.side.pokemon}"
        self._set_active_stats_if_same_forme(request_active_pkmn[0])

    def sync_active_from_request(self, request: Request):
        """
        Takes what the messages do not tell about the active pokemon from a request, once the messages
        it summarizes have been processed: the request and the battle then describe the same moment, so
        - a temporary forme that lasts across turns (e.g. aegislash-blade) gets its exact stats
        - all the moves of a transformed pokemon are known, not only those its target had revealed
        """
        request_active_pkmn = [p for p in request.side.pokemon if p.active]
        if self.active is None or len(request_active_pkmn) != 1:
            return
        pkmn_info = request_active_pkmn[0]
        if (
            self.active.nickname is not None
            and pkmn_info.ident.nickname != self.active.nickname
        ):
            return

        if self.active.ability is None:
            self.active.ability = _current_ability(self.active, pkmn_info)
        self.active.sync_moves(pkmn_info.moves)

        if constants.TRANSFORM in self.active.volatile_statuses:
            # PS keeps the pokemon's own stats in the request while it is transformed
            return

        # no forme check: a temporary forme is not shown in the request's details,
        # but here its stats are for the forme the pokemon is in
        for stat, number in pkmn_info.stats.items():
            self.active.stats[constants.STAT_ABBREVIATION_LOOKUPS[stat]] = number

    def _set_active_stats_if_same_forme(self, pkmn_info: RequestPokemon):
        # a temporary forme change (e.g. minior's shields down) is not shown in the request's details,
        # so the request's stats can only be trusted when it is in the same forme as the active pokemon
        if normalize_name(pkmn_info.details.species) != self.active.name:
            logger.info(
                "Not taking {}'s stats from the request: it is {} there".format(
                    self.active.name, pkmn_info.details.species
                )
            )
            return

        for stat, number in pkmn_info.stats.items():
            self.active.stats[constants.STAT_ABBREVIATION_LOOKUPS[stat]] = number

    def initialize_first_turn_user_from_request(self, request: Request):
        """
        Similar to `update_from_request`, but meant to be used on the first request that is seen
        This function differs in that it adds new pokemon to the Side rather than modifying existing ones
        """
        self._set_trapped_from_request(request)

        self.name = request.side.id
        self.reserve.clear()
        for index, request_pkmn in enumerate(request.side.pokemon):
            nickname = request_pkmn.ident.nickname
            pkmn_item = request_pkmn.item or None
            pkmn = Pokemon.from_details(request_pkmn.details, nickname=nickname)

            # For some reason PS sends "zacian" during team preview
            # when you have a zacian with a rusted sword
            if pkmn.name.startswith("zacian") and pkmn_item == "rustedsword":
                pkmn = Pokemon("zaciancrowned", pkmn.level)
                pkmn.nickname = nickname

            pkmn.ability = _ability_from_request(request_pkmn)
            pkmn.index = index + 1
            pkmn.reviving = request_pkmn.reviving
            pkmn.hp = request_pkmn.condition.hp
            pkmn.max_hp = request_pkmn.condition.max_hp
            pkmn.status = request_pkmn.condition.status
            for stat, number in request_pkmn.stats.items():
                pkmn.stats[constants.STAT_ABBREVIATION_LOOKUPS[stat]] = number

            pkmn.item = pkmn_item
            if request_pkmn.tera_type is not None:
                pkmn.tera_type = normalize_name(request_pkmn.tera_type)

            if request_pkmn.active:
                self.active = pkmn
            else:
                self.reserve.append(pkmn)

            for move_name in request_pkmn.moves:
                if (
                    pkmn.name.startswith("zacian")
                    and pkmn_item == "rustedsword"
                    and move_name == "ironhead"
                ):
                    logger.info(
                        "Zacian with rusted sword: changing ironhead to behemothblade"
                    )
                    move_name = "behemothblade"
                elif (
                    pkmn.name.startswith("zamazenta")
                    and pkmn_item == "rustedshield"
                    and move_name == "ironhead"
                ):
                    logger.info(
                        "Zamazenta with rusted shield: changing ironhead to behemothbash"
                    )
                    move_name = "behemothbash"
                pkmn.add_move(move_name)

        # if there is an active pokemon, we want to look through it's moves
        if request.active is not None:
            self._initialize_user_active_from_request(request)

        # if a team_dict exists, meaning we are playing a format where we selected our own team,
        # set the nature/evs for each pokmeon
        if self.team_dict is not None:
            team_dict_pkmn_names = [p["species"] for p in self.team_dict]
            for pkmn in [self.active] + self.reserve:
                pkmn_other_formes = [
                    normalize_name(n) for n in pokedex[pkmn.name].get("otherFormes", [])
                ]
                if pkmn.name in team_dict_pkmn_names:
                    team_dict_pkmn = next(
                        p for p in self.team_dict if p["species"] == pkmn.name
                    )
                elif pkmn.base_name in team_dict_pkmn_names:
                    team_dict_pkmn = next(
                        p for p in self.team_dict if p["species"] == pkmn.base_name
                    )
                elif any(p in team_dict_pkmn_names for p in pkmn_other_formes):
                    other_forme_in_team = next(
                        p for p in pkmn_other_formes if p in team_dict_pkmn_names
                    )
                    team_dict_pkmn = next(
                        p for p in self.team_dict if p["species"] == other_forme_in_team
                    )
                else:
                    raise ValueError("Could not find {} in team_dict".format(pkmn.name))
                pkmn.nature = team_dict_pkmn["nature"] or "serious"
                pkmn.evs = (
                    int(team_dict_pkmn["evs"]["hp"] or 0),
                    int(team_dict_pkmn["evs"]["atk"] or 0),
                    int(team_dict_pkmn["evs"]["def"] or 0),
                    int(team_dict_pkmn["evs"]["spa"] or 0),
                    int(team_dict_pkmn["evs"]["spd"] or 0),
                    int(team_dict_pkmn["evs"]["spe"] or 0),
                )


class Pokemon:
    def __init__(self, name: str, level: int, nature="serious", evs=None):
        if evs is None:
            evs = random_battles_evs()

        self.name = normalize_name(name)
        self.nickname = None
        self.base_name = self.name
        self.index = None
        self.revealed = False
        self.level = level
        self.nature = nature
        self.evs = evs
        self.speed_range = StatRange(min=0, max=float("inf"))
        self.hidden_power_possibilities = possible_hidden_power_types()

        try:
            self.base_stats = pokedex[self.name][constants.BASESTATS]
        except KeyError:
            logger.info("Could not pokedex entry for {}".format(self.name))
            self.name = [k for k in pokedex if self.name.startswith(k)][0]
            logger.info("Using {} instead".format(self.name))
            self.base_stats = pokedex[self.name][constants.BASESTATS]

        self.stats = calculate_stats(
            self.base_stats, self.level, nature=nature, evs=evs
        )

        self.max_hp = self.stats.pop(constants.HITPOINTS)
        self.hp = self.max_hp
        self.substitute_hit = False
        if self.name == "shedinja":
            self.max_hp = 1
            self.hp = 1

        self.ability = None
        self.types = pokedex[self.name][constants.TYPES]
        self.item = constants.UNKNOWN_ITEM
        self.removed_item = None
        self.unknown_forme = False

        self.moves_used_since_switch_in = set()
        # a z-move was used without revealing which move it came from, so one of the moves has less pp
        # than is known
        self.used_unknown_z_move = False
        # the opposing moves that lost an extra pp to this pokemon's pressure since it switched in,
        # one entry for each pp
        self.pressured_moves = []
        # the opposing pokemon's moves that lost one more pp if this pokemon turns out to have pressure
        self.maybe_pressured_moves = []
        self.acted_since_switch_in = False
        self.zoroark_disguised_as = None
        # a copy of this pokemon from before it switched in, see `Battler.reveal_zoroark`
        self.before_switch_in = None
        self.terastallized = False
        self.tera_type = None
        self.forme_changed = False
        # the attributes of the forme that a temporary forme (e.g. aegislash-blade) reverts to
        self.before_temporary_forme = None
        # the pokemon's own moves, kept while it is transformed
        self.moves_before_transform = None
        # (name of the copied move, the mimic move) while mimic has copied a move
        self.mimic_replaced_by = None
        self.original_ability = None
        self.fainted = False
        self.reviving = False
        self.moves = []
        self.status = None
        self.volatile_statuses = []
        self.volatile_status_durations = defaultdict(lambda: 0)
        self.boosts = defaultdict(lambda: 0)
        self.rest_turns = 0
        self.sleep_turns = 0
        self.knocked_off = False
        # whether an ability that only works once per battle was used, e.g. intrepid sword
        self.ability_triggered = False
        self.can_mega_evo = False
        self.can_ultra_burst = False
        self.can_dynamax = False
        self.can_terastallize = False
        self.is_mega = False
        self.mega_name = None
        self.can_have_choice_item = True
        self.item_inferred = False
        self.gen_3_consecutive_sleep_talks = 0
        self.impossible_items = set()
        self.impossible_abilities = set()

    def get_species(self):
        pokedex_data = pokedex[self.name]
        return normalize_name(pokedex_data.get("baseSpecies", self.name))

    def get_mega_pkmn_info(self) -> list[tuple[str, str]]:
        mega_names = []
        if self.name == "rayquaza":
            return [("rayquaza", "none")]
        elif self.name == "floetteeternal":
            return [("floettemega", "floettite")]

        potential_megas = [
            f"{self.name}mega",
            f"{self.name}megax",
            f"{self.name}megay",
        ]
        for mega_forme in potential_megas:
            if mega_forme in pokedex:
                mega_names.append(
                    (
                        mega_forme,
                        normalize_name(pokedex[mega_forme]["requiredItem"]),
                    )
                )

        return mega_names

    def has_type(self, pkmn_type: str):
        if self.terastallized:
            return pkmn_type == self.tera_type
        else:
            return pkmn_type in self.types

    def forme_change(self, new_forme_switch_string, permanent=True):
        if permanent:
            self.before_temporary_forme = None
        elif self.before_temporary_forme is None:
            self.before_temporary_forme = {
                "name": self.name,
                "base_stats": self.base_stats,
                "stats": self.stats,
                "types": self.types,
            }

        new_pokemon = Pokemon.from_switch_string(new_forme_switch_string)
        self.name = new_pokemon.name
        self.set_base_stats(new_pokemon.base_stats)
        self.stats = calculate_stats(
            self.base_stats, self.level, nature=self.nature, evs=self.evs
        )
        # only a permanent forme change comes with another ability. It replaces the pokemon's own
        # ability too, so an earlier one (e.g. trace) does not come back when it switches out
        if permanent:
            self.ability = normalize_name(pokedex[self.name][constants.ABILITIES]["0"])
            self.original_ability = None
        self.types = new_pokemon.types
        self.forme_changed = True

    def revert_temporary_forme(self):
        """To be called when the pokemon leaves the field"""
        before = self.before_temporary_forme
        if before is None:
            return

        if (
            self.terastallized
            and self.name.startswith("morpeko")
            and constants.TRANSFORM not in self.volatile_statuses
            and self.hp > 0
        ):
            # terastallizing keeps morpeko in its forme until it faints
            return

        logger.info("{} reverts to {}".format(self.name, before["name"]))
        self.before_temporary_forme = None
        self.name = before["name"]
        self.set_base_stats(before["base_stats"])
        self.stats = before["stats"]
        self.types = before["types"]

    def set_base_stats(self, base_stats):
        # what is known about the speed of one forme says nothing about another
        if base_stats[constants.SPEED] != self.base_stats[constants.SPEED]:
            self.speed_range = StatRange(min=0, max=float("inf"))
        self.base_stats = base_stats

    def on_choice_scarf_lost(self):
        # both sides of a trade can mention the same scarf
        if self.removed_item == "choicescarf":
            return
        # the minimum was set while an unknown choice scarf may have been boosting its speed
        self.speed_range = StatRange(
            min=int(self.speed_range.min / 1.5), max=self.speed_range.max
        )

    def forget_speed_range(self):
        """
        To be called when it turns out to have, or to have had, an item that made it move later.
        In trick room that made it look faster than it is
        """
        self.speed_range = StatRange(min=0, max=float("inf"))

    def remember_before_switch_in(self):
        self.before_switch_in = None
        self.before_switch_in = deepcopy(self)

    def restore_before_switch_in(self):
        before = self.before_switch_in or Pokemon(self.name, self.level)
        self.__dict__.update(before.__dict__)
        self.before_switch_in = None

    def is_alive(self):
        return self.hp > 0

    def calculate_boosted_stats(self):
        return {
            stat: boost_multiplier(self.boosts[stat]) * self.stats[stat]
            for stat in (
                constants.ATTACK,
                constants.DEFENSE,
                constants.SPECIAL_ATTACK,
                constants.SPECIAL_DEFENSE,
                constants.SPEED,
            )
        }

    @classmethod
    def extract_nickname_from_pokemonshowdown_string(cls, ps_string):
        return PokemonIdent.parse(ps_string).nickname

    @classmethod
    def from_switch_string(cls, switch_string, nickname=None):
        if nickname is not None:
            nickname = cls.extract_nickname_from_pokemonshowdown_string(nickname)

        return cls.from_details(Details.parse(switch_string), nickname=nickname)

    @classmethod
    def from_details(cls, details: Details, nickname=None):
        pkmn = Pokemon(details.species, details.level)
        pkmn.nickname = nickname
        return pkmn

    def set_spread(self, nature, evs):
        if isinstance(evs, str):
            evs = [int(e) for e in evs.split(",")]
        hp_percent = self.hp / self.max_hp
        stats = calculate_stats(self.base_stats, self.level, evs=evs, nature=nature)
        self.nature = nature
        self.evs = evs
        self.max_hp = stats.pop(constants.HITPOINTS)
        # a transformed pokemon only has its own hp, the other stats were copied from its target
        if constants.TRANSFORM not in self.volatile_statuses:
            self.stats = stats
        self.hp = round(self.max_hp * hp_percent)

    def add_move(self, move_name: str):
        try:
            new_move = Move(move_name)
            if constants.TRANSFORM in self.volatile_statuses:
                new_move.set_copied_pp()
            self.moves.append(new_move)
            return new_move
        except KeyError:
            logger.warning("{} is not a known move".format(move_name))
            return None

    def mimic_move(self, move_name: str, pp: int | None):
        """The copied move takes the place of mimic until the pokemon switches out"""
        mimic = self.get_move("mimic")
        if mimic is None or move_name not in all_move_json:
            return
        copied = Move(move_name)
        base_pp = all_move_json[move_name][constants.PP]
        copied.current_pp = base_pp if pp is None else min(pp, base_pp)
        self.mimic_replaced_by = (copied.name, mimic)
        self.moves = [copied if m is mimic else m for m in self.moves]

    def restore_mimic(self):
        if self.mimic_replaced_by is None:
            return
        copied_name, mimic = self.mimic_replaced_by
        copied = self.get_move(copied_name)
        self.moves = [mimic if m is copied else m for m in self.moves]
        self.mimic_replaced_by = None

    def used_since_switch_in(self) -> list["Move"]:
        used = [self.get_move(name) for name in self.moves_used_since_switch_in]
        return [m for m in self.moves if any(m is u for u in used)]

    def forget_moves_of_undetected_zoroark(self):
        """
        A zoroark that switched out without being revealed leaves its moves on the pokemon it was
        disguised as. Four moves used since switching in are all of them, so any other is not its own
        """
        used = self.used_since_switch_in()
        if len(used) == 4 and len(self.moves) > 4:
            logger.info(
                "{} used 4 other moves, forgetting {}".format(
                    self.name, [m.name for m in self.moves if m not in used]
                )
            )
            self.moves = used

    def sync_moves(self, move_names: list[str]):
        """Makes the moves match a complete list of them, keeping the pp that is known"""
        for name in move_names:
            move = self.get_move(name)
            if move is None:
                self.add_move(name)
            elif move.name.startswith(constants.HIDDEN_POWER):
                # hidden power copied by transform does not keep its type
                move.name = Move(name).name
        if constants.TRANSFORM in self.volatile_statuses:
            self.moves = [
                m for m in self.moves if any(self.get_move(n) is m for n in move_names)
            ]

    def remove_move(self, move_name: str):
        for mv in self.moves:
            if mv.name == move_name:
                self.moves.remove(mv)
                return True
        return False

    def get_move(self, move_name: str):
        for m in self.moves:
            if m.name == normalize_name(move_name):
                return m
            elif m.name.startswith(constants.HIDDEN_POWER) and move_name.startswith(
                constants.HIDDEN_POWER
            ):
                return m
            elif any(
                m.name.startswith(n) and move_name.startswith(n)
                for n in ("return", "frustration")
            ):
                return m
        return None

    @classmethod
    def get_dummy(cls):
        p = Pokemon("pikachu", 100)
        p.hp = 0
        p.name = ""
        p.ability = None
        p.fainted = True
        return p

    def __eq__(self, other):
        return self.name == other.name and self.level == other.level

    def __repr__(self):
        return "{}, level {}".format(self.name, self.level)


class Move:
    def __init__(self, name):
        name = normalize_name(name)
        # requests have its base power in the name, e.g. frustration102
        if name.startswith("frustration"):
            name = "frustration"
        if (
            constants.HIDDEN_POWER != name
            and constants.HIDDEN_POWER in name
            and not name.endswith(
                current_generation_mechanics().hidden_power_base_damage_string
            )
        ):
            name = "{}{}".format(
                name, current_generation_mechanics().hidden_power_base_damage_string
            )
        move_json = all_move_json[name]
        self.name = name

        if move_json[constants.PP] == 1:
            self.max_pp = 1
        elif name == "trumpcard":
            # its pp cannot be boosted
            self.max_pp = move_json[constants.PP]
        else:
            self.max_pp = current_generation_mechanics().max_pp(move_json[constants.PP])

        self.disabled = False
        self.can_z = False
        self.current_pp = self.max_pp

    def set_copied_pp(self):
        """The pp of a move that was copied by transform"""
        self.max_pp = min(5, self.max_pp)
        self.current_pp = self.max_pp

    def __eq__(self, other):
        return self.name == other.name

    def __repr__(self):
        return "{}".format(self.name)
