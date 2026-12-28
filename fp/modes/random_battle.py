import logging

from fp import constants
from fp.battle.protocol_messages import Move
from fp.battle.protocol import _correct_zoroark_details, process_first_battle_updates
from fp.battle.helpers import random_battles_evs, type_effectiveness_modifier
from fp.battle.state import Pokemon
from fp.config import FoulPlayConfig
from fp.constants import BattleType
from fp.data import all_move_json
from fp.data.sets import RandomBattleTeamDatasets
from fp.modes.base import (
    BattleMode,
    _switch_active_with_zoroark_from_reserves,
    async_pick_move,
    get_first_request,
    lines_after_battle_start,
)
from fp.search.random_battles import prepare_random_battles
from fp.websocket_client import PSWebsocketClient

logger = logging.getLogger(__name__)


class RandomBattleMode(BattleMode):
    name = BattleType.RANDOM_BATTLE
    requires_team = False

    def __init__(self):
        self.datasets = RandomBattleTeamDatasets()

    async def start_battle(
        self, ps_websocket_client: PSWebsocketClient, pokemon_battle_type, team_dict
    ):
        battle, msg = await self.start_battle_common(
            ps_websocket_client, pokemon_battle_type
        )
        self.datasets.initialize(battle.format_spec)

        while True:
            msg_list = lines_after_battle_start(msg, battle.user.name)
            if msg_list is not None:
                battle.started = True

                # hold onto some messages to apply after we get the request JSON
                battle.msg_list = msg_list
                break
            msg = await ps_websocket_client.receive_message()

        await get_first_request(ps_websocket_client, battle)

        # apply the messages that were held onto
        process_first_battle_updates(battle)

        best_move = await async_pick_move(battle)
        await ps_websocket_client.send_message(battle.battle_tag, best_move)

        return battle

    def search_params(self, battle):
        revealed_pkmn = len(battle.opponent.reserve)
        if battle.opponent.active is not None:
            revealed_pkmn += 1

        opponent_active_num_moves = len(battle.opponent.active.moves)
        in_time_pressure = (
            battle.time_remaining is not None and battle.time_remaining <= 60
        )

        # it is still quite early in the battle and the pkmn in front of us
        # hasn't revealed any moves: search a lot of battles shallowly
        if (
            revealed_pkmn <= 3
            and battle.opponent.active.hp > 0
            and opponent_active_num_moves == 0
        ):
            num_battles_multiplier = 2 if in_time_pressure else 4
            return FoulPlayConfig.parallelism * num_battles_multiplier, int(
                FoulPlayConfig.search_time_ms // 2
            )

        else:
            num_battles_multiplier = 1 if in_time_pressure else 2
            return FoulPlayConfig.parallelism * num_battles_multiplier, int(
                FoulPlayConfig.search_time_ms
            )

    def prepare_battles(self, battle, num_battles):
        return prepare_random_battles(battle, num_battles)

    def get_all_remaining_sets(self, pkmn):
        return self.datasets.get_all_remaining_sets(pkmn)

    def _correct_guessed_zoroark(self, zoroark: Pokemon, move_name: str) -> bool:
        """Turn a guessed zoroark into the other forme if only that one can have all of its moves"""
        other_forme = Pokemon(
            "zoroark" if zoroark.name == "zoroarkhisui" else "zoroarkhisui", 100
        )
        if other_forme.name not in self.datasets.pkmn_sets:
            return False

        other_forme_moves = self.datasets.get_all_possible_moves(other_forme)
        if move_name not in other_forme_moves or any(
            m.name not in other_forme_moves for m in zoroark.moves
        ):
            return False

        other_forme.level = self.datasets.predicted_level(other_forme)
        _correct_zoroark_details(zoroark, other_forme)
        return True

    def check_zoroark_from_move(
        self, battle, side, pkmn, msg: Move, move_name: str, zoroark_from_reserves
    ):
        # in randombattles we can deduce that there is a zoroark in front of us
        # if we see a move that is not in the known moveset, even if there is no
        # zoroark is in the reserves
        if (
            battle.is_opponent_side(msg.user.side)
            and "transform" not in pkmn.volatile_statuses
            and move_name not in self.datasets.get_all_possible_moves(pkmn)
            and msg.kwargs.from_ is None
        ):
            if pkmn.name in ("zoroark", "zoroarkhisui"):
                # it is on the field already, there is no other one to find
                if pkmn.zoroark_disguised_as is not None:
                    self._correct_guessed_zoroark(pkmn, move_name)
                return pkmn

            actual_zoroark = None
            zoroark_hisui = Pokemon("zoroarkhisui", 100)
            zoroark_regular = Pokemon("zoroark", 100)
            if (
                zoroark_from_reserves is not None
                and move_name
                in self.datasets.get_all_possible_moves(zoroark_from_reserves)
            ):
                actual_zoroark = zoroark_from_reserves

            # if we already saw a zoroark in the reserves, use that one
            # this will trigger if the _previously_ guessed zoroark was the wrong forme
            # correct that bad guess here
            elif zoroark_from_reserves is not None:
                if self._correct_guessed_zoroark(zoroark_from_reserves, move_name):
                    actual_zoroark = zoroark_from_reserves

            elif (
                battle.gen.has_team_preview
                and zoroark_from_reserves is None
                and zoroark_hisui.name in self.datasets.pkmn_sets
                and move_name in self.datasets.get_all_possible_moves(zoroark_hisui)
            ):
                actual_zoroark = zoroark_hisui
                actual_zoroark.level = self.datasets.predicted_level(actual_zoroark)
                side.reserve.append(actual_zoroark)

            elif (
                battle.gen.has_team_preview
                and zoroark_from_reserves is None
                and zoroark_regular.name in self.datasets.pkmn_sets
                and move_name in self.datasets.get_all_possible_moves(zoroark_regular)
            ):
                actual_zoroark = zoroark_regular
                actual_zoroark.level = self.datasets.predicted_level(actual_zoroark)
                side.reserve.append(actual_zoroark)

            if actual_zoroark is not None:
                logger.info(
                    "{} using {} means it is {}".format(
                        pkmn.name, move_name, actual_zoroark.name
                    )
                )
                _switch_active_with_zoroark_from_reserves(battle, side, actual_zoroark)

                # the rest of this function uses `pkmn`, so we need to set it to the correct pkmn
                pkmn = actual_zoroark

        return pkmn

    def check_zoroark_from_immune(self, battle, side, pkmn, zoroark_from_reserves):
        # Random Battle: Zoroark may be in the reserves so we need to check the move type
        # that it was immune to
        actual_zoroark = None
        zoroark_hisui = Pokemon("zoroarkhisui", 100)
        zoroark_regular = Pokemon("zoroark", 100)

        # zoroark was in the reserves - just use that one
        if (
            zoroark_from_reserves is not None
            and type_effectiveness_modifier(
                all_move_json[battle.user.last_used_move.move][constants.TYPE],
                zoroark_from_reserves.types,
            )
            == 0
        ):
            actual_zoroark = zoroark_from_reserves

        # hisui zoroark
        elif (
            zoroark_from_reserves is None
            and type_effectiveness_modifier(
                all_move_json[battle.user.last_used_move.move][constants.TYPE],
                zoroark_hisui.types,
            )
            == 0
            and zoroark_hisui.name in self.datasets.pkmn_sets
        ):
            actual_zoroark = zoroark_hisui
            actual_zoroark.level = self.datasets.predicted_level(actual_zoroark)
            side.reserve.append(actual_zoroark)

        # regular zoroark
        elif (
            zoroark_from_reserves is None
            and type_effectiveness_modifier(
                all_move_json[battle.user.last_used_move.move][constants.TYPE],
                zoroark_regular.types,
            )
            == 0
            and zoroark_regular.name in self.datasets.pkmn_sets
        ):
            actual_zoroark = zoroark_regular
            actual_zoroark.level = self.datasets.predicted_level(actual_zoroark)
            side.reserve.append(actual_zoroark)

        # if we found a zoroark from one of those branches
        if actual_zoroark is not None:
            logger.info(
                "{} was immune to {} when it shouldn't be - it is {}".format(
                    pkmn.name,
                    battle.user.last_used_move.move,
                    actual_zoroark.name,
                )
            )
            _switch_active_with_zoroark_from_reserves(battle, side, actual_zoroark)

    def assume_spread_for_speed_check(self, battle, battle_copy):
        evs = ",".join(str(ev) for ev in random_battles_evs())
        battle_copy.opponent.active.set_spread(
            "serious", evs
        )  # random battles have known spreads

    def dataset_possibilities(self, battle):
        possibilites = self.datasets.get_pkmn_sets_from_pkmn_name(
            battle.opponent.active
        )
        return possibilites, None, False
