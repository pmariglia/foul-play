import logging

from fp.battle.protocol_messages import Move
from fp.battle.protocol import process_first_battle_updates
from fp.battle.helpers import maximum_ev
from fp.config import FoulPlayConfig
from fp.constants import BattleType
from fp.data.sets import SmogonSets, TeamDatasets
from fp.format_spec import FormatSpec
from fp.modes.base import (
    BattleMode,
    _switch_active_with_zoroark_from_reserves,
    async_pick_move,
    get_first_request,
    lines_after_battle_start,
    team_preview_pokemon,
)
from fp.search import standard_battles
from fp.websocket_client import PSWebsocketClient

logger = logging.getLogger(__name__)


class StandardBattleMode(BattleMode):
    name = BattleType.STANDARD_BATTLE
    requires_team = True

    def __init__(self):
        self.team_datasets = TeamDatasets()
        self.smogon_sets = SmogonSets()

    async def start_battle(
        self, ps_websocket_client: PSWebsocketClient, pokemon_battle_type, team_dict
    ):
        battle, msg = await self.start_battle_common(
            ps_websocket_client, pokemon_battle_type
        )
        battle.user.team_dict = team_dict

        if not battle.gen.has_team_preview:
            while True:
                msg_list = lines_after_battle_start(msg, battle.user.name)
                if msg_list is not None:
                    battle.started = True

                    # hold onto some messages to apply after we get the request JSON
                    battle.msg_list = msg_list
                    break
                msg = await ps_websocket_client.receive_message()

            await get_first_request(ps_websocket_client, battle)

            unique_pkmn_names = set(
                [p.name for p in battle.user.reserve] + [battle.user.active.name]
            )
            self.smogon_sets.initialize(
                FormatSpec.from_format_string(
                    FoulPlayConfig.smogon_stats or pokemon_battle_type
                ),
                unique_pkmn_names,
            )
            self.team_datasets.initialize(battle.format_spec, unique_pkmn_names)

            # apply the messages that were held onto
            process_first_battle_updates(battle)

            best_move = await async_pick_move(battle)
            await ps_websocket_client.send_message(battle.battle_tag, best_move)

        else:
            opponent_pokemon = team_preview_pokemon(msg, battle.opponent.name)
            while opponent_pokemon is None:
                msg = await ps_websocket_client.receive_message()
                opponent_pokemon = team_preview_pokemon(msg, battle.opponent.name)

            await get_first_request(ps_websocket_client, battle)
            battle.initialize_team_preview(opponent_pokemon, pokemon_battle_type)
            battle.during_team_preview()

            unique_pkmn_names = set(
                p.name for p in battle.opponent.reserve + battle.user.reserve
            )

            self.initialize_team_preview_datasets(
                pokemon_battle_type, unique_pkmn_names, msg
            )

            await self.handle_team_preview(battle, ps_websocket_client)

        return battle

    def initialize_team_preview_datasets(
        self, pokemon_battle_type, unique_pkmn_names, msg
    ):
        self.smogon_sets.initialize(
            FormatSpec.from_format_string(
                FoulPlayConfig.smogon_stats or pokemon_battle_type
            ),
            unique_pkmn_names,
        )
        self.team_datasets.initialize(
            FormatSpec.from_format_string(pokemon_battle_type), unique_pkmn_names
        )

    def add_revealed_pokemon(self, battle, pkmn):
        # for standard battles gen4 and lower
        # we want to add the new pokemon to the datasets as they are revealed
        # because there is no teampreview
        if not battle.gen.has_team_preview:
            self.smogon_sets.add_new_pokemon(pkmn.name)
            self.team_datasets.add_new_pokemon(pkmn.name)
            logger.info("Adding new pokemon '{}' to the datasets".format(pkmn.name))

    def search_params(self, battle):
        opponent_active_num_moves = len(battle.opponent.active.moves)
        in_time_pressure = (
            battle.time_remaining is not None and battle.time_remaining <= 60
        )

        if (
            battle.team_preview
            or (battle.opponent.active.hp > 0 and opponent_active_num_moves == 0)
            or opponent_active_num_moves < 3
        ):
            num_battles_multiplier = 1 if in_time_pressure else 2
            return FoulPlayConfig.parallelism * num_battles_multiplier, int(
                FoulPlayConfig.search_time_ms
            )
        else:
            return FoulPlayConfig.parallelism, FoulPlayConfig.search_time_ms

    def prepare_battles(self, battle, num_battles):
        return standard_battles.prepare_battles(battle, num_battles)

    def cannot_have_move(self, pkmn, move_name: str) -> bool:
        # the team datasets are only a sample of the sets that are used
        return move_name not in self.team_datasets.get_all_possible_moves(
            pkmn
        ) and self.smogon_sets.was_never_used_with(pkmn, move_name)

    def check_zoroark_from_move(
        self, battle, side, pkmn, msg: Move, move_name: str, zoroark_from_reserves
    ):
        # we can deduce that there is a zoroark in front of us if we see a move
        # that the pokemon cannot have and a zoroark is in the reserves
        if (
            battle.is_opponent_side(msg.user.side)
            and zoroark_from_reserves is not None
            and "transform" not in pkmn.volatile_statuses
            and self.cannot_have_move(pkmn, move_name)
            and move_name
            in self.team_datasets.get_all_possible_moves(zoroark_from_reserves)
            and msg.kwargs.from_ is None
        ):
            logger.info(
                "{} using {} means it is {}".format(
                    pkmn.name, move_name, zoroark_from_reserves.name
                )
            )
            _switch_active_with_zoroark_from_reserves(
                battle, side, zoroark_from_reserves
            )

            # the rest of this function uses `pkmn`, so we need to set it to the correct pkmn
            pkmn = zoroark_from_reserves

        return pkmn

    def assume_spread_for_speed_check(self, battle, battle_copy):
        if battle.trick_room:
            battle_copy.opponent.active.set_spread(
                "quiet", "0,0,0,0,0,0"
            )  # assume as slow as possible in trickroom
        else:
            battle_copy.opponent.active.set_spread(
                "jolly", f"0,0,0,0,0,{maximum_ev()}"
            )  # assume as fast as possible

    def dataset_possibilities(self, battle):
        possibilites = self.team_datasets.get_pkmn_sets_from_pkmn_name(
            battle.opponent.active
        )
        smogon_possibilities = self.smogon_sets.get_pkmn_sets_from_pkmn_name(
            battle.opponent.active
        )
        return possibilites, smogon_possibilities, True
