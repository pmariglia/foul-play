import logging
from copy import deepcopy
import pytest

import asyncio
import json
from collections import defaultdict
from types import SimpleNamespace

from fp import constants
from fp.config import FoulPlayConfig
from fp.format_spec import FormatSpec
from fp.modes.base import _switch_active_with_zoroark_from_reserves
from fp.modes.battle_factory import BattleFactoryMode
from fp.modes.random_battle import RandomBattleMode
from fp.modes.standard_battle import StandardBattleMode
from fp.search.poke_engine_helpers import battle_to_poke_engine_state
from fp.data import pokedex
from fp.generations import generation_mechanics
from fp.data.sets import (
    BattleFactoryTeamDatasets,
    TeamDatasets,
    PredictedPokemonSet,
    PokemonSet,
    PokemonMoveset,
)
from fp.battle.helpers import calculate_stats
from fp.battle.helpers import normalize_name

from fp.battle.request import Request
from fp.battle.state import Battle
from fp.battle.protocol import resolve_unannounced_pressure
from fp.battle.state import Pokemon
from fp.battle.state import Move
from fp.battle.state import LastUsedMove
from fp.battle.state import StatRange
from fp.battle.state import DamageDealt
from fp.battle.state import boost_multiplier_lookup

from fp.battle.protocol import (
    process_first_battle_updates,
    request,
    fieldstart,
    fieldend,
    illusion_end,
    clearboost,
    remove_item,
    set_item,
    ITEMS_REVEALED_ON_SWITCH_IN,
    sidestart,
)
from fp.battle.protocol import fail
from fp.battle.protocol import terastallize
from fp.battle.protocol import activate
from fp.battle.protocol import prepare
from fp.battle.protocol import switch_or_drag
from fp.battle.protocol import clearallboost
from fp.battle.protocol import heal
from fp.battle.protocol import damage
from fp.battle import protocol_messages
from fp.battle.protocol_messages import Upkeep, parse_as, parse_lines
from fp.battle.protocol import swapsideconditions
from fp.battle.protocol import move
from fp.battle.protocol import cant
from fp.battle.protocol import apply_message
from fp.battle.protocol import boost
from fp.battle.protocol import setboost
from fp.battle.protocol import unboost
from fp.battle.protocol import status
from fp.battle.protocol import weather
from fp.battle.protocol import curestatus
from fp.battle.protocol import start_volatile_status
from fp.battle.protocol import end_volatile_status
from fp.battle.protocol import immune
from fp.battle.protocol import update_ability
from fp.battle.protocol import form_change
from fp.battle.protocol import zpower
from fp.battle.protocol import clearnegativeboost
from fp.battle.protocol import clearpositiveboost
from fp.battle.inference import check_speed_ranges
from fp.battle.inference import check_choicescarf
from fp.battle.inference import check_heavydutyboots
from fp.battle.inference import get_damage_dealt
from fp.battle.inference import update_dataset_possibilities
from fp.battle.protocol import singleturn
from fp.battle.protocol import transform
from fp.battle.protocol import process_battle_updates
from fp.battle.protocol import resolve_unrevealed_sticky_barb
from fp.battle.protocol import turn
from fp.battle.protocol import upkeep
from fp.battle.protocol import inactive
from fp.battle.protocol import sethp
from fp.battle.protocol import faint
from fp.battle.protocol import anim
from fp.battle.protocol import cureteam
from fp.battle.protocol import sideend
from fp.battle.protocol import mustrecharge
from fp.battle.protocol import endability
from fp.battle.protocol import copyboost
from fp.battle.protocol import swapboost
from fp.battle.protocol import invertboost
from fp.battle.protocol import mega
from fp.battle.protocol import update_battle
from fp.battle.protocol import async_update_battle


class TestRequestMessage:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.active = Pokemon("pikachu", 100)
        self.request_json = {
            "active": [
                {
                    "moves": [
                        {
                            "move": "Storm Throw",
                            "id": "stormthrow",
                            "pp": 16,
                            "maxpp": 16,
                            "target": "normal",
                            "disabled": False,
                        },
                        {
                            "move": "Ice Punch",
                            "id": "icepunch",
                            "pp": 24,
                            "maxpp": 24,
                            "target": "normal",
                            "disabled": False,
                        },
                        {
                            "move": "Bulk Up",
                            "id": "bulkup",
                            "pp": 32,
                            "maxpp": 32,
                            "target": "self",
                            "disabled": False,
                        },
                        {
                            "move": "Knock Off",
                            "id": "knockoff",
                            "pp": 32,
                            "maxpp": 32,
                            "target": "normal",
                            "disabled": False,
                        },
                    ]
                }
            ],
            "side": {
                "name": "NiceNameNerd",
                "id": "p1",
                "pokemon": [
                    {
                        "ident": "p1: Throh",
                        "details": "Throh, L83, M",
                        "condition": "335/335",
                        "active": True,
                        "stats": {
                            "atk": 214,
                            "def": 189,
                            "spa": 97,
                            "spd": 189,
                            "spe": 122,
                        },
                        "moves": ["stormthrow", "icepunch", "bulkup", "knockoff"],
                        "baseAbility": "moldbreaker",
                        "item": "leftovers",
                        "pokeball": "pokeball",
                        "ability": "moldbreaker",
                    },
                    {
                        "ident": "p1: Empoleon",
                        "details": "Empoleon, L77, F",
                        "condition": "256/256",
                        "active": False,
                        "stats": {
                            "atk": 137,
                            "def": 180,
                            "spa": 215,
                            "spd": 200,
                            "spe": 137,
                        },
                        "moves": ["icebeam", "grassknot", "scald", "flashcannon"],
                        "baseAbility": "torrent",
                        "item": "choicespecs",
                        "pokeball": "pokeball",
                        "ability": "torrent",
                    },
                    {
                        "ident": "p1: Emboar",
                        "details": "Emboar, L79, M",
                        "condition": "303/303",
                        "active": False,
                        "stats": {
                            "atk": 240,
                            "def": 148,
                            "spa": 204,
                            "spd": 148,
                            "spe": 148,
                        },
                        "moves": ["headsmash", "superpower", "flareblitz", "grassknot"],
                        "baseAbility": "reckless",
                        "item": "assaultvest",
                        "pokeball": "pokeball",
                        "ability": "reckless",
                    },
                    {
                        "ident": "p1: Zoroark",
                        "details": "Zoroark, L77, M",
                        "condition": "219/219",
                        "active": False,
                        "stats": {
                            "atk": 166,
                            "def": 137,
                            "spa": 229,
                            "spd": 137,
                            "spe": 206,
                        },
                        "moves": [
                            "sludgebomb",
                            "darkpulse",
                            "flamethrower",
                            "focusblast",
                        ],
                        "baseAbility": "illusion",
                        "item": "choicespecs",
                        "pokeball": "pokeball",
                        "ability": "illusion",
                    },
                    {
                        "ident": "p1: Reuniclus",
                        "details": "Reuniclus, L78, M",
                        "condition": "300/300",
                        "active": False,
                        "stats": {
                            "atk": 106,
                            "def": 162,
                            "spa": 240,
                            "spd": 178,
                            "spe": 92,
                        },
                        "moves": ["calmmind", "shadowball", "psyshock", "recover"],
                        "baseAbility": "magicguard",
                        "item": "lifeorb",
                        "pokeball": "pokeball",
                        "ability": "magicguard",
                    },
                    {
                        "ident": "p1: Moltres",
                        "details": "Moltres, L77",
                        "condition": "265/265",
                        "active": False,
                        "stats": {
                            "atk": 159,
                            "def": 183,
                            "spa": 237,
                            "spd": 175,
                            "spe": 183,
                        },
                        "moves": ["fireblast", "toxic", "hurricane", "roost"],
                        "baseAbility": "flamebody",
                        "item": "leftovers",
                        "pokeball": "pokeball",
                        "ability": "flamebody",
                    },
                ],
            },
            "rqid": 2,
        }

    def test_request_sets_force_switch_to_false(self):
        split_request_message = ["", "request", json.dumps(self.request_json)]
        request(
            self.battle,
            parse_as(protocol_messages.RequestMessage, split_request_message),
        )
        assert False is self.battle.force_switch

    def test_force_switch_properly_sets_the_force_switch_flag(self):
        self.request_json.pop("active")
        self.request_json["forceSwitch"] = [True]
        split_request_message = ["", "request", json.dumps(self.request_json)]
        request(
            self.battle,
            parse_as(protocol_messages.RequestMessage, split_request_message),
        )
        assert True is self.battle.force_switch

    def test_wait_properly_sets_wait_flag(self):
        self.request_json.pop("active")
        self.request_json["wait"] = True
        split_request_message = ["", "request", json.dumps(self.request_json)]
        request(
            self.battle,
            parse_as(protocol_messages.RequestMessage, split_request_message),
        )
        assert True is self.battle.wait

    def test_wait_does_not_initialize_pokemon(self):
        self.request_json.pop("active")
        self.request_json["wait"] = True
        split_request_message = ["", "request", json.dumps(self.request_json)]
        request(
            self.battle,
            parse_as(protocol_messages.RequestMessage, split_request_message),
        )
        assert 0 == len(self.battle.user.reserve)


class TestSwitchOrDrag:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pikachu", 100)

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.reserve = []

    def test_50_100_g_message(self):
        split_msg = ["", "switch", "p1a: pikachu", "Pikachu, L100, M", "50/100g"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert "pikachu" == self.battle.user.active.name
        assert 0.5 == self.battle.user.active.hp / self.battle.user.active.max_hp

    def test_adds_intimidate_to_impossible_abilities_when_switching_in(self):
        split_msg = ["", "switch", "p2a: caterpie", "Caterpie, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert "caterpie" == self.battle.opponent.active.name
        assert "intimidate" in self.battle.opponent.active.impossible_abilities

    def test_does_not_add_sandstream_to_impossible_abilities_if_sand_active(self):
        split_msg = ["", "switch", "p2a: caterpie", "Caterpie, L100, M", "100/100"]
        self.battle.weather = constants.Weather.SAND
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert "caterpie" == self.battle.opponent.active.name
        assert "sandstream" not in self.battle.opponent.active.impossible_abilities

    def test_does_not_add_sandstream_to_impossible_abilities_if_heavy_rain_is_active(
        self,
    ):
        split_msg = ["", "switch", "p2a: caterpie", "Caterpie, L100, M", "100/100"]
        self.battle.weather = constants.Weather.HEAVY_RAIN
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert "caterpie" == self.battle.opponent.active.name
        assert "sandstream" not in self.battle.opponent.active.impossible_abilities

    @pytest.mark.parametrize(
        "ability", ["drought", "drizzle", "sandstream", "snowwarning"]
    )
    def test_does_not_add_weather_ability_to_impossible_abilities_in_strong_winds(
        self, ability
    ):
        split_msg = ["", "switch", "p2a: caterpie", "Caterpie, L100, M", "100/100"]
        self.battle.weather = constants.Weather.DELTA_STREAM
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert "caterpie" == self.battle.opponent.active.name
        assert ability not in self.battle.opponent.active.impossible_abilities

    def test_does_not_add_pressure_to_impossible_abilities_gen3(self):
        self.battle.generation = "gen3"
        self.battle.mode = RandomBattleMode()
        split_msg = ["", "switch", "p2a: caterpie", "Caterpie, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert "caterpie" == self.battle.opponent.active.name
        assert "pressure" not in self.battle.opponent.active.impossible_abilities

    def test_does_not_add_impossible_ability_if_other_side_has_neutralizinggas(self):
        self.battle.user.active.ability = "neutralizinggas"
        split_msg = ["", "switch", "p2a: caterpie", "Caterpie, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert "caterpie" == self.battle.opponent.active.name
        assert "intimidate" not in self.battle.opponent.active.impossible_abilities

    def test_adds_impossible_items_when_switching_in(self):
        split_msg = ["", "switch", "p2a: caterpie", "Caterpie, L100, M", "100/100"]

        for item in set(ITEMS_REVEALED_ON_SWITCH_IN) - {"boosterenergy"}:
            assert item not in self.battle.opponent.active.impossible_items

        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        for item in set(ITEMS_REVEALED_ON_SWITCH_IN) - {"boosterenergy"}:
            assert item in self.battle.opponent.active.impossible_items

    def test_cramorantgulping_reverts_to_cramorant_in_switchout(self):
        self.battle.opponent.active = Pokemon("cramorant", 100)
        self.battle.opponent.active.forme_change("Cramorant-Gulping", permanent=False)
        split_msg = ["", "switch", "p2a: caterpie", "Caterpie, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert "caterpie" == self.battle.opponent.active.name
        assert "cramorant" in [p.name for p in self.battle.opponent.reserve]
        assert "cramorantgulping" not in [p.name for p in self.battle.opponent.reserve]

    def test_user_switching_in_zaciancrowned_properly_re_initializes_stats(self):
        self.battle.request = Request.from_json(
            {
                "rqid": 1,
                "wait": True,
                "side": {
                    "name": "Bot",
                    "id": "p1",
                    "pokemon": [
                        {
                            "ident": "p1: Zacian",
                            "details": "Zacian-Crowned",
                            "condition": "211/325",
                            "active": True,
                            "stats": {
                                "atk": 399,
                                "def": 267,
                                "spa": 176,
                                "spd": 266,
                                "spe": 434,
                            },
                            "moves": [
                                "behemothblade",
                                "swordsdance",
                                "wildcharge",
                                "closecombat",
                            ],
                            "baseAbility": "intrepidsword",
                            "item": "rustedsword",
                            "pokeball": "pokeball",
                            "ability": "intrepidsword",
                            "commanding": False,
                            "reviving": False,
                            "teraType": "Flying",
                            "terastallized": "",
                        }
                    ],
                },
            }
        )
        self.battle.user.active = Pokemon("weedle", 100)
        zacian_crowned_reserve = Pokemon("zaciancrowned", 100)
        zacian_crowned_reserve.stats = {
            constants.ATTACK: 359,  # should be replaced with 399
            constants.DEFENSE: 267,
            constants.SPECIAL_ATTACK: 176,
            constants.SPECIAL_DEFENSE: 266,
            constants.SPEED: 434,
        }
        self.battle.user.reserve = [zacian_crowned_reserve]
        split_msg = ["", "switch", "p1a: Zacian", "Zacian-Crowned", "211/325"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))
        assert 399 == self.battle.user.active.stats[constants.ATTACK]

    def test_switch_properly_switches_zoroark_for_user_when_last_selected_move_was_zoroark(
        self,
    ):
        self.battle.request = Request.from_json(
            {
                "rqid": 1,
                "wait": True,
                "side": {
                    "name": "Bot",
                    "id": "p1",
                    "pokemon": [
                        {
                            "ident": "p1: Zoroark",
                            "details": "Zoroark, L100, M",
                            "condition": "100/100",
                            "active": True,
                            "stats": {"atk": 1, "def": 1, "spa": 1, "spd": 1, "spe": 1},
                            "moves": ["tackle"],
                            "baseAbility": "illusion",
                            "item": "",
                        },
                        {
                            "ident": "p1: Weedle",
                            "details": "Weedle, L100, M",
                            "condition": "100/100",
                            "active": False,
                            "stats": {"atk": 1, "def": 1, "spa": 1, "spd": 1, "spe": 1},
                            "moves": ["tackle"],
                            "baseAbility": "illusion",
                            "item": "",
                        },
                    ],
                },
            }
        )
        self.battle.reserve = [
            Pokemon("zoroark", 100),
            Pokemon("weedle", 100),
        ]
        self.battle.user.last_selected_move = LastUsedMove(
            "caterpie", "switch zoroark", 0
        )
        split_msg = ["", "switch", "p1a: Weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert "zoroark" == self.battle.user.active.name

    def test_being_dragged_into_zoroark_properly_sets_zoroark(self):
        self.battle.request = Request.from_json(
            {
                "rqid": 1,
                "wait": True,
                "side": {
                    "name": "Bot",
                    "id": "p1",
                    "pokemon": [
                        {
                            "ident": "p1: Zoroark",
                            "details": "Zoroark, L100, M",
                            "condition": "100/100",
                            "active": True,
                            "stats": {"atk": 1, "def": 1, "spa": 1, "spd": 1, "spe": 1},
                            "moves": ["tackle"],
                            "baseAbility": "illusion",
                            "item": "",
                        },
                        {
                            "ident": "p1: Weedle",
                            "details": "Weedle, L100, M",
                            "condition": "100/100",
                            "active": False,
                            "stats": {"atk": 1, "def": 1, "spa": 1, "spd": 1, "spe": 1},
                            "moves": ["tackle"],
                            "baseAbility": "illusion",
                            "item": "",
                        },
                    ],
                },
            }
        )
        self.battle.reserve = [
            Pokemon("zoroark", 100),
            Pokemon("weedle", 100),
        ]
        split_msg = ["", "drag", "p1a: Weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert "zoroark" == self.battle.user.active.name

    def test_being_dragged_into_not_zoroark_properly_sets_not_zoroark(self):
        self.battle.request = Request.from_json(
            {
                "rqid": 1,
                "wait": True,
                "side": {
                    "name": "Bot",
                    "id": "p1",
                    "pokemon": [
                        {
                            "ident": "p1: Zoroark",
                            "details": "Zoroark, L100, M",
                            "condition": "100/100",
                            "active": False,
                            "stats": {"atk": 1, "def": 1, "spa": 1, "spd": 1, "spe": 1},
                            "moves": ["tackle"],
                            "baseAbility": "illusion",
                            "item": "",
                        },
                        {
                            "ident": "p1: Weedle",
                            "details": "Weedle, L100, M",
                            "condition": "100/100",
                            "active": True,
                            "stats": {"atk": 1, "def": 1, "spa": 1, "spd": 1, "spe": 1},
                            "moves": ["tackle"],
                            "baseAbility": "illusion",
                            "item": "",
                        },
                    ],
                },
            }
        )
        self.battle.reserve = [
            Pokemon("zoroark", 100),
            Pokemon("weedle", 100),
        ]
        split_msg = ["", "drag", "p1a: Weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert "weedle" == self.battle.user.active.name

    def test_switch_properly_resets_types_when_pkmn_was_typechanged(self):
        self.battle.opponent.active.volatile_statuses.append(constants.TYPECHANGE)
        self.battle.opponent.active.types = ["fire"]
        active = self.battle.opponent.active
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert ["bug"] == active.types

    def test_switch_properly_resets_ability_when_pkmn_had_ability_changed(self):
        self.battle.opponent.active.ability = "lingeringarmoa"
        self.battle.opponent.active.original_ability = "intimidate"
        active = self.battle.opponent.active
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert "intimidate" == active.ability

    def test_increments_rest_turns_by_consequtive_sleeptalks(self):
        self.battle.generation = "gen3"
        self.battle.mode = RandomBattleMode()
        active = self.battle.opponent.active
        active.gen_3_consecutive_sleep_talks = 1
        active.rest_turns = 1
        active.status = constants.Status.SLEEP
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 0 == active.gen_3_consecutive_sleep_talks
        assert 2 == active.rest_turns

    def test_decrements_sleep_turns_by_consequtive_sleeptalks(self):
        self.battle.generation = "gen3"
        self.battle.mode = RandomBattleMode()
        active = self.battle.opponent.active
        active.gen_3_consecutive_sleep_talks = 1
        active.sleep_turns = 1
        active.status = constants.Status.SLEEP
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 0 == active.gen_3_consecutive_sleep_talks
        assert 0 == active.rest_turns

    def test_switch_properly_resets_rest_turns_to_2_in_gen5(self):
        self.battle.generation = "gen5"
        active = self.battle.opponent.active
        active.rest_turns = 1
        active.status = constants.Status.SLEEP
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 3 == active.rest_turns

    def test_switch_properly_resets_sleep_turns_to_0_in_gen5(self):
        self.battle.opponent.active.volatile_statuses.append(constants.TYPECHANGE)
        self.battle.generation = "gen5"
        active = self.battle.opponent.active
        active.sleep_turns = 1
        active.status = constants.Status.SLEEP
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 0 == active.sleep_turns

    def test_switch_does_not_reset_sleep_turns_to_0_in_gen4(self):
        self.battle.opponent.active.volatile_statuses.append(constants.TYPECHANGE)
        self.battle.generation = "gen4"
        self.battle.mode = RandomBattleMode()
        active = self.battle.opponent.active
        active.sleep_turns = 1
        active.status = constants.Status.SLEEP
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 1 == active.sleep_turns

    def test_switch_opponents_pokemon_successfully_creates_new_pokemon_for_active(self):
        new_pkmn = Pokemon("weedle", 100)
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert new_pkmn == self.battle.opponent.active

    def test_bot_switching_properly_heals_pokemon_if_it_had_regenerator(self):
        current_active = self.battle.user.active
        self.battle.user.active.ability = "regenerator"
        self.battle.user.active.hp = 1
        self.battle.user.active.max_hp = 300
        split_msg = ["", "switch", "p1a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 101 == current_active.hp  # 100 hp from regenerator heal

    def test_bot_switching_with_regenerator_does_not_overheal(self):
        current_active = self.battle.user.active
        self.battle.user.active.ability = "regenerator"
        self.battle.user.active.hp = 250
        self.battle.user.active.max_hp = 300
        split_msg = ["", "switch", "p1a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 300 == current_active.hp  # 50 hp from regenerator heal

    def test_fainted_pokemon_switching_does_not_heal(self):
        current_active = self.battle.user.active
        self.battle.user.active.ability = "regenerator"
        self.battle.user.active.hp = 0
        self.battle.user.active.fainted = True
        self.battle.user.active.max_hp = 300
        split_msg = ["", "switch", "p1a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 0 == current_active.hp  # no regenerator heal when you are fainted

    def test_nickname_attribute_is_set_when_switching(self):
        # |switch|p2a: Sus|Amoonguss, F|100/100
        split_msg = ["", "switch", "p2a: Sus", "Amoonguss, F", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert self.battle.opponent.active.name == "amoonguss"
        assert self.battle.opponent.active.nickname == "Sus"

    def test_switch_resets_toxic_count_for_opponent(self):
        self.battle.opponent.side_conditions[constants.TOXIC_COUNT] = 1
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 0 == self.battle.opponent.side_conditions[constants.TOXIC_COUNT]

    def test_switch_resets_toxic_count_for_opponent_when_there_is_no_toxic_count(self):
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 0 == self.battle.opponent.side_conditions[constants.TOXIC_COUNT]

    def test_switch_resets_toxic_count_for_user(self):
        self.battle.user.side_conditions[constants.TOXIC_COUNT] = 1
        split_msg = ["", "switch", "p1a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 0 == self.battle.user.side_conditions[constants.TOXIC_COUNT]

    def test_switch_opponents_pokemon_successfully_places_previous_active_pokemon_in_reserve(
        self,
    ):
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert self.opponent_active in self.battle.opponent.reserve

    def test_switch_opponents_pokemon_creates_reserve_of_length_1_when_reserve_was_previously_empty(
        self,
    ):
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 1 == len(self.battle.opponent.reserve)

    def test_switch_into_already_seen_pokemon_does_not_create_a_new_pokemon(self):
        already_seen_pokemon = Pokemon("weedle", 100)
        self.battle.opponent.reserve.append(already_seen_pokemon)
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 1 == len(self.battle.opponent.reserve)

    def test_user_switching_causes_pokemon_to_switch(self):
        already_seen_pokemon = Pokemon("weedle", 100)
        self.battle.user.reserve.append(already_seen_pokemon)
        split_msg = ["", "switch", "p1a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert Pokemon("weedle", 100) == self.battle.user.active

    def test_user_switching_causes_active_pokemon_to_be_placed_in_reserve(self):
        already_seen_pokemon = Pokemon("weedle", 100)
        self.battle.user.reserve.append(already_seen_pokemon)
        split_msg = ["", "switch", "p1a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert Pokemon("pikachu", 100) == self.battle.user.reserve[0]

    def test_user_switching_removes_volatile_statuses(self):
        user_active = self.battle.user.active
        already_seen_pokemon = Pokemon("weedle", 100)
        self.battle.user.reserve.append(already_seen_pokemon)
        user_active.volatile_statuses = ["flashfire", "encore", "taunt"]
        user_active.volatile_status_durations["encore"] = 1
        user_active.volatile_status_durations["taunt"] = 2
        split_msg = ["", "switch", "p1a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert [] == user_active.volatile_statuses
        assert 0 == user_active.volatile_status_durations["encore"]
        assert 0 == user_active.volatile_status_durations["taunt"]

    def test_already_seen_pokemon_is_the_same_object_as_the_one_in_the_reserve(self):
        already_seen_pokemon = Pokemon("weedle", 100)
        self.battle.opponent.reserve.append(already_seen_pokemon)
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert already_seen_pokemon is self.battle.opponent.active

    def test_silvally_steel_replaces_silvally(self):
        already_seen_pokemon = Pokemon("silvally", 100)
        self.battle.opponent.reserve.append(already_seen_pokemon)
        split_msg = [
            "",
            "switch",
            "p2a: silvally",
            "Silvally-Steel, L100, M",
            "100/100",
        ]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        expected_pokemon = Pokemon("silvallysteel", 100)

        assert expected_pokemon == self.battle.opponent.active

    def test_silvally_steel_with_nickname_replaces_silvally(self):
        already_seen_pokemon = Pokemon("silvally", 100)
        self.battle.opponent.reserve.append(already_seen_pokemon)
        split_msg = [
            "",
            "switch",
            "p2a: notsilvally",
            "Silvally-Steel, L100, M",
            "100/100",
        ]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        expected_pokemon = Pokemon("silvallysteel", 100)

        assert expected_pokemon == self.battle.opponent.active

    def test_silvally_replaces_reserve_silvally_with_different_name(self):
        already_seen_pokemon = Pokemon("silvally", 100)
        already_seen_pokemon.unknown_forme = True
        self.battle.opponent.reserve.append(already_seen_pokemon)
        split_msg = [
            "",
            "switch",
            "p2a: notsilvally",
            "Silvally-Steel, L100, M",
            "100/100",
        ]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        expected_pokemon = Pokemon("silvallysteel", 100)

        assert expected_pokemon == self.battle.opponent.active
        assert already_seen_pokemon not in self.battle.opponent.reserve

    def test_silvally_switching_in_preserves_previous_hp(self):
        already_seen_pokemon = Pokemon("silvallysteel", 100)
        already_seen_pokemon.hp = already_seen_pokemon.max_hp / 2
        self.battle.opponent.reserve.append(already_seen_pokemon)
        split_msg = [
            "",
            "switch",
            "p2a: notsilvally",
            "Silvally-Steel, L100, M",
            "50/100",
        ]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert self.battle.opponent.active.max_hp / 2 == self.battle.opponent.active.hp

    def test_arceus_ghost_switching_in(self):
        already_seen_pokemon = Pokemon("arceus", 100)
        self.battle.opponent.reserve.append(already_seen_pokemon)
        split_msg = ["", "switch", "p2a: Arceus", "Arceus-Ghost", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        expected_pokemon = Pokemon("arceus-ghost", 100)

        assert expected_pokemon == self.battle.opponent.active

    def test_existing_boosts_on_opponents_active_pokemon_are_cleared_when_switching(
        self,
    ):
        self.opponent_active.boosts[constants.ATTACK] = 1
        self.opponent_active.boosts[constants.SPEED] = 1
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert {} == self.opponent_active.boosts

    def test_existing_boosts_on_bots_active_pokemon_are_cleared_when_switching(self):
        pkmn = self.battle.user.active
        pkmn.boosts[constants.ATTACK] = 1
        pkmn.boosts[constants.SPEED] = 1
        split_msg = ["", "switch", "p1a: pidgey", "Pidgey, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert {} == pkmn.boosts

    def test_switching_into_the_same_pokemon_does_not_put_that_pokemon_in_the_reserves(
        self,
    ):
        # this is specifically for Zororak
        split_msg = ["", "switch", "p2a: caterpie", "Caterpie, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert not self.battle.opponent.reserve

    def test_switching_sets_last_move_to_none(self):
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        expected_last_move = LastUsedMove(None, "switch weedle", 0)

        assert expected_last_move == self.battle.opponent.last_used_move

    def test_ditto_switching_sets_ability_to_imposter_via_original_ability(self):
        ditto = Pokemon("ditto", 100)
        ditto.ability = "some_ability"
        ditto.original_ability = "imposter"
        ditto.volatile_statuses.append(constants.TRANSFORM)
        self.battle.opponent.active = ditto
        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        if self.battle.opponent.reserve[0] != ditto:
            pytest.fail("Ditto was not moved to reserves")

        assert "imposter" == ditto.ability

    def test_ditto_switching_sets_moves_to_empty_list(self):
        ditto = Pokemon("ditto", 100)
        ditto.moves = [Move("tackle"), Move("stringshot")]
        ditto.volatile_statuses.append(constants.TRANSFORM)
        self.battle.opponent.active = ditto

        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        if self.battle.opponent.reserve[0] != ditto:
            pytest.fail("Ditto was not moved to reserves")

        assert [] == ditto.moves

    def test_ditto_switching_sets_moves_to_empty_list_for_user(self):
        ditto = Pokemon("ditto", 100)
        ditto.moves = [Move("tackle"), Move("stringshot")]
        ditto.volatile_statuses.append(constants.TRANSFORM)
        self.battle.user.active = ditto

        split_msg = ["", "switch", "p1a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        if self.battle.user.reserve[0] != ditto:
            pytest.fail("Ditto was not moved to reserves")

        assert [] == ditto.moves

    def test_ditto_switching_resets_stats(self):
        ditto = Pokemon("ditto", 100)
        ditto.stats = {
            constants.ATTACK: 1,
            constants.DEFENSE: 2,
            constants.SPECIAL_ATTACK: 3,
            constants.SPECIAL_DEFENSE: 4,
            constants.SPEED: 5,
        }
        ditto.volatile_statuses.append(constants.TRANSFORM)
        self.battle.opponent.active = ditto

        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        if self.battle.opponent.reserve[0] != ditto:
            pytest.fail("Ditto was not moved to reserves")

        expected_stats = calculate_stats(ditto.base_stats, ditto.level)

        assert expected_stats == ditto.stats

    def test_ditto_switching_resets_boosts(self):
        ditto = Pokemon("ditto", 100)
        ditto.boosts = {
            constants.ATTACK: 1,
            constants.DEFENSE: 2,
            constants.SPECIAL_ATTACK: 3,
            constants.SPECIAL_DEFENSE: 4,
            constants.SPEED: 5,
        }
        ditto.volatile_statuses.append(constants.TRANSFORM)
        self.battle.opponent.active = ditto

        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        if self.battle.opponent.reserve[0] != ditto:
            pytest.fail("Ditto was not moved to reserves")

        assert {} == ditto.boosts

    def test_ditto_switching_resets_types(self):
        ditto = Pokemon("ditto", 100)
        ditto.types = ["fairy", "flying"]
        ditto.volatile_statuses.append(constants.TRANSFORM)
        self.battle.opponent.active = ditto

        split_msg = ["", "switch", "p2a: weedle", "Weedle, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        if self.battle.opponent.reserve[0] != ditto:
            pytest.fail("Ditto was not moved to reserves")

        assert ["normal"] == ditto.types

    def test_temporary_forme_switching_back_in_gets_the_formes_stats(self):
        # minior turned into minior-meteor on its first switch-in
        # and is minior (its core forme) again when it switches back in
        minior = Pokemon("minior", 79)
        minior.forme_change("Minior-Meteor")
        assert "miniormeteor" == minior.name
        self.battle.opponent.reserve = [minior]

        split_msg = ["", "switch", "p2a: Minior", "Minior, L79", "26/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        core = Pokemon("minior", 79)
        assert "minior" == self.battle.opponent.active.name
        assert core.base_stats == self.battle.opponent.active.base_stats
        assert (
            core.stats[constants.SPECIAL_ATTACK]
            == self.battle.opponent.active.stats[constants.SPECIAL_ATTACK]
        )
        assert (
            core.stats[constants.SPEED]
            == self.battle.opponent.active.stats[constants.SPEED]
        )

    def test_shed_tail_switching_in_gets_shed_tailing_flag_set_to_false(self):
        self.battle.user.shed_tailing = True

        split_msg = [
            "",
            "switch",
            "p1a: Pikachu",
            "Pikachu, L100, M",
            "100/100",
            "[from] Shed Tail",
        ]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert not self.battle.user.shed_tailing

    def test_shed_tail_switching_in_only_keeps_substitute(self):
        self.battle.user.active.volatile_statuses = [
            constants.SUBSTITUTE,
            constants.LEECH_SEED,
        ]
        self.battle.user.active.boosts[constants.SPEED] = 1
        self.battle.user.active.boosts[constants.ATTACK] = -2

        split_msg = [
            "",
            "switch",
            "p1a: Pikachu",
            "Pikachu, L100, M",
            "100/100",
            "[from] Shed Tail",
        ]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert 0 == self.battle.user.active.boosts[constants.SPEED]
        assert 0 == self.battle.user.active.boosts[constants.ATTACK]
        assert [constants.SUBSTITUTE] == self.battle.user.active.volatile_statuses

    def test_baton_pass_keeps_gastroacid(self):
        self.battle.user.active.volatile_statuses = [constants.GASTRO_ACID]

        split_msg = [
            "",
            "switch",
            "p1a: Pikachu",
            "Pikachu, L100, M",
            "100/100",
            "[from] Baton Pass",
        ]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert [constants.GASTRO_ACID] == self.battle.user.active.volatile_statuses

    def test_switching_out_removes_gastroacid(self):
        self.battle.user.active.volatile_statuses = [constants.GASTRO_ACID]

        split_msg = ["", "switch", "p1a: Pikachu", "Pikachu, L100, M", "100/100"]
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, split_msg))

        assert [] == self.battle.user.active.volatile_statuses


class TestHealOrDamage:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.user_active = Pokemon("caterpie", 100)
        self.opponent_active = Pokemon("caterpie", 100)

        # manually set hp to 200 for testing purposes
        self.opponent_active.max_hp = 200
        self.opponent_active.hp = 200

        self.battle.opponent.active = self.opponent_active
        self.battle.user.active = self.user_active

    def test_50_100_g_message(self):
        split_msg = [
            "",
            "-heal",
            "p1a: Pikachu",
            "50/100g",
        ]
        heal(self.battle, parse_as(protocol_messages.Heal, split_msg))
        assert 0.5 == self.battle.user.active.hp / self.battle.user.active.max_hp

    def test_opponent_damage_with_pixel_hp_denominator(self):
        split_msg = ["", "-damage", "p2a: Caterpie", "24/48y"]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert 100 == self.battle.opponent.active.hp

    def test_heal_from_healing_wish_clears_side_condition(self):
        # |-heal|p1a: Caterpie|100/100|[from] move: Healing Wish
        self.battle.opponent.side_conditions[constants.HEALING_WISH] = 1
        split_msg = [
            "",
            "-heal",
            "p2a: Caterpie",
            "100/100",
            "[from] move: Healing Wish",
        ]
        heal(self.battle, parse_as(protocol_messages.Heal, split_msg))
        assert 0 == self.battle.opponent.side_conditions[constants.HEALING_WISH]

    @pytest.mark.parametrize("side", ["p1", "p2"])
    @pytest.mark.parametrize("move", ["Healing Wish", "Lunar Dance"])
    def test_heal_from_healing_wish_or_lunar_dance_cures_status(self, side, move):
        # |-heal|p2a: Caterpie|100/100|[from] move: Healing Wish
        pkmn = self.battle.side(side).active
        pkmn.status = constants.Status.BURN
        split_msg = [
            "",
            "-heal",
            f"{side}a: Caterpie",
            "100/100",
            f"[from] move: {move}",
        ]
        heal(self.battle, parse_as(protocol_messages.Heal, split_msg))
        assert pkmn.status is None

    def test_sets_ability_when_the_information_is_present(self):
        split_msg = [
            "",
            "-heal",
            "p2a: Quagsire",
            "68/100",
            "[from] ability: Water Absorb",
            "[of] p1a: Genesect",
        ]
        heal(self.battle, parse_as(protocol_messages.Heal, split_msg))
        assert "waterabsorb" == self.battle.opponent.active.ability

    def test_sets_ability_when_the_bot_is_damaged_from_opponents_ability(self):
        split_msg = [
            "",
            "-damage",
            "p1a: Lamdorus",
            "167/319",
            "[from] ability: Iron Barbs",
            "[of] p2a: Ferrothorn",
        ]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert "ironbarbs" == self.battle.opponent.active.ability

    def test_sets_ability_when_the_opponent_is_damaged_from_bots_ability(self):
        split_msg = [
            "",
            "-damage",
            "p2a: Lamdorus",
            "167/319",
            "[from] ability: Iron Barbs",
            "[of] p1a: Ferrothorn",
        ]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert "ironbarbs" == self.battle.user.active.ability

    def test_sets_item_when_it_causes_the_bot_damage(self):
        split_msg = [
            "",
            "-damage",
            "p1a: Kartana",
            "167/319",
            "[from] item: Rocky Helmet",
            "[of] p2a: Ferrothorn",
        ]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert "rockyhelmet" == self.battle.opponent.active.item

    def test_sets_item_when_it_causes_the_opponent_damage(self):
        split_msg = [
            "",
            "-damage",
            "p2a: Kartana",
            "167/319",
            "[from] item: Rocky Helmet",
            "[of] p1a: Ferrothorn",
        ]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert "rockyhelmet" == self.battle.user.active.item

    def test_does_not_set_item_when_item_is_none(self):
        # |-heal|p2a: Drifblim|37/100|[from] item: Sitrus Berry
        split_msg = [
            "",
            "-heal",
            "p2a: Drifblim",
            "37/100",
            "[from] item: Sitrus Berry",
        ]
        self.battle.opponent.active.item = None
        heal(self.battle, parse_as(protocol_messages.Heal, split_msg))
        assert None is self.battle.opponent.active.item

    def test_damage_sets_opponents_active_pokemon_to_correct_hp(self):
        split_msg = ["", "-damage", "p2a: Caterpie", "80/100"]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert 160 == self.battle.opponent.active.hp

    def test_damage_sets_bots_active_pokemon_to_correct_hp(self):
        split_msg = ["", "-damage", "p1a: Caterpie", "150/250"]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert 150 == self.battle.user.active.hp

    def test_damage_sets_bots_active_pokemon_to_correct_maxhp(self):
        split_msg = ["", "-damage", "p1a: Caterpie", "150/250"]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert 250 == self.battle.user.active.max_hp

    def test_damage_sets_bots_active_pokemon_to_zero_hp(self):
        split_msg = ["", "-damage", "p1a: Caterpie", "0 fnt"]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert 0 == self.battle.user.active.hp

    def test_fainted_message_properly_faints_opponents_pokemon(self):
        split_msg = ["", "-damage", "p2a: Caterpie", "0 fnt"]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert 0 == self.battle.opponent.active.hp

    def test_damage_caused_by_an_item_properly_sets_opponents_item(self):
        split_msg = ["", "-damage", "p2a: Caterpie", "100/100", "[from] item: Life Orb"]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert "lifeorb" == self.battle.opponent.active.item

    def test_gen2_damage_caused_by_toxic_increases_side_condition_toxic_counter_for_opponent(
        self,
    ):
        self.battle.generation = "gen2"
        split_msg = ["", "-damage", "p2a: Caterpie", "94/100 tox", "[from] psn"]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert 1 == self.battle.opponent.side_conditions[constants.TOXIC_COUNT]

    def test_gen2_damage_caused_by_toxic_increases_side_condition_toxic_counter_for_user(
        self,
    ):
        self.battle.generation = "gen2"
        split_msg = ["", "-damage", "p1a: Caterpie", "94/100 tox", "[from] psn"]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert 1 == self.battle.user.side_conditions[constants.TOXIC_COUNT]

    def test_gen2_toxic_count_increases_to_2(self):
        self.battle.generation = "gen2"
        self.battle.opponent.side_conditions[constants.TOXIC_COUNT] = 1
        split_msg = ["", "-damage", "p2a: Caterpie", "94/100 tox", "[from] psn"]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert 2 == self.battle.opponent.side_conditions[constants.TOXIC_COUNT]

    def test_gen2_damage_caused_by_non_toxic_damage_does_not_increase_toxic_count(self):
        self.battle.generation = "gen2"
        split_msg = [
            "",
            "-damage",
            "p2a: Caterpie",
            "50/100 tox",
            "[from] item: Life Orb",
        ]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert 0 == self.battle.opponent.side_conditions[constants.TOXIC_COUNT]

    def test_healing_from_ability_sets_ability_to_opponent(self):
        split_msg = [
            "",
            "-heal",
            "p2a: Caterpie",
            "50/100",
            "[from] ability: Volt Absorb",
            "[of] p1a: Caterpie",
        ]
        heal(self.battle, parse_as(protocol_messages.Heal, split_msg))
        assert "voltabsorb" == self.battle.opponent.active.ability

    def test_healing_from_ability_does_not_set_bots_ability(self):
        self.battle.user.active.ability = None
        split_msg = [
            "",
            "-heal",
            "p2a: Caterpie",
            "50/100",
            "[from] ability: Volt Absorb",
            "[of] p1a: Caterpie",
        ]
        heal(self.battle, parse_as(protocol_messages.Heal, split_msg))
        assert self.battle.user.active.ability is None

    def test_healing_from_revivalblessing_for_opponent_pkmn(self):
        amoongus_reserve = Pokemon("amoonguss", 100)
        amoongus_reserve.nickname = "Sus"
        amoongus_reserve.hp = 0
        amoongus_reserve.fainted = True
        self.battle.opponent.reserve = [amoongus_reserve]

        # |-heal|p1: Amoonguss|50/100|[from] move: Revival Blessing
        split_msg = ["", "-heal", "p2a: Sus", "50/100", "[from] move: Revival Blessing"]
        heal(self.battle, parse_as(protocol_messages.Heal, split_msg))
        assert amoongus_reserve.hp == int(amoongus_reserve.max_hp / 2)

    def test_healing_from_revivalblessing_for_bot_pkmn(self):
        amoongus_reserve = Pokemon("amoonguss", 100)
        amoongus_reserve.nickname = "Sus"
        amoongus_reserve.hp = 0
        amoongus_reserve.fainted = True
        self.battle.user.reserve = [amoongus_reserve]

        split_msg = [
            "",
            "-heal",
            "p1a: Sus",
            "150/301",
            "[from] move: Revival Blessing",
        ]
        heal(self.battle, parse_as(protocol_messages.Heal, split_msg))
        assert amoongus_reserve.hp == int(amoongus_reserve.max_hp / 2)

    @pytest.mark.parametrize(
        "side_attr,ident,condition",
        [
            ("opponent", "p2a: Sus", "50/100"),
            ("user", "p1a: Sus", "150/301"),
        ],
    )
    def test_revivalblessing_clears_status_and_terastallization(
        self, side_attr, ident, condition
    ):
        amoongus_reserve = Pokemon("amoonguss", 100)
        amoongus_reserve.nickname = "Sus"
        amoongus_reserve.hp = 0
        amoongus_reserve.fainted = True
        amoongus_reserve.status = constants.Status.BURN
        amoongus_reserve.terastallized = True
        amoongus_reserve.tera_type = "water"
        getattr(self.battle, side_attr).reserve = [amoongus_reserve]

        split_msg = ["", "-heal", ident, condition, "[from] move: Revival Blessing"]
        heal(self.battle, parse_as(protocol_messages.Heal, split_msg))

        assert amoongus_reserve.status is None
        assert not amoongus_reserve.terastallized
        assert "water" == amoongus_reserve.tera_type

    def test_gen1_pkmn_trapping_foe_releases_target_after_hitting_self_in_confusion(
        self,
    ):
        # |-damage|p1a: Rhydon|376/413|[from] confusion
        self.battle.generation = "gen1"
        self.battle.user.active.volatile_statuses.append(constants.CONFUSION)
        self.battle.opponent.active.volatile_statuses.append(
            constants.PARTIALLY_TRAPPED
        )
        self.battle.opponent.active.volatile_status_durations[
            constants.PARTIALLY_TRAPPED
        ] = 1
        split_msg = ["", "-damage", "p1a: Rhydon", "376/413", "[from] confusion"]
        damage(self.battle, parse_as(protocol_messages.Damage, split_msg))
        assert (
            constants.PARTIALLY_TRAPPED
            not in self.battle.opponent.active.volatile_statuses
        )
        assert (
            0
            == self.battle.opponent.active.volatile_status_durations[
                constants.PARTIALLY_TRAPPED
            ]
        )


class TestActivate:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.user_active = Pokemon("caterpie", 100)
        self.opponent_active = Pokemon("caterpie", 100)

        # manually set hp to 200 for testing purposes
        self.opponent_active.max_hp = 200
        self.opponent_active.hp = 200

        self.battle.opponent.active = self.opponent_active
        self.battle.user.active = self.user_active

    def test_mummy_activating_with_previous_ability_keyword(self):
        self.battle.user.active.ability = "intimidate"
        self.battle.opponent.active.ability = None
        split_msg = [
            "",
            "-activate",
            "p2a: Caterpie",
            "ability: Mummy",
            "p1a: Caterpie",
            "[ability] Intimidate",
        ]
        activate(self.battle, parse_as(protocol_messages.Activate, split_msg))

        assert "mummy" == self.battle.opponent.active.ability
        assert "mummy" == self.battle.user.active.ability
        assert "intimidate" == self.battle.user.active.original_ability

    def test_lingeringarmoa_activating_to_change_abilities(self):
        self.battle.user.active.ability = "intimidate"
        self.battle.opponent.active.ability = (
            None  # lets say ability is unknown beforehand
        )
        split_msg = [
            "",
            "-activate",
            "p2a: Caterpie",
            "ability: Lingering Aroma",
            "p1a: Caterpie",
            "[ability] Intimidate",
        ]
        activate(self.battle, parse_as(protocol_messages.Activate, split_msg))

        # sets ability but retains original ability
        assert "lingeringaroma" == self.battle.user.active.ability
        assert "intimidate" == self.battle.user.active.original_ability

        # sets ability on the other pkmn
        assert "lingeringaroma" == self.battle.opponent.active.ability

    def test_activating_partially_trapped_whirlpool(self):
        split_msg = [
            "",
            "-activate",
            "p2a: Caterpie",
            "move: Whirlpool",
            "[of] p1a: Luvdisc",
        ]
        activate(self.battle, parse_as(protocol_messages.Activate, split_msg))
        assert (
            constants.PARTIALLY_TRAPPED in self.battle.opponent.active.volatile_statuses
        )

    def test_activating_partially_trapped_magmastorm(self):
        split_msg = [
            "",
            "-activate",
            "p2a: Caterpie",
            "move: Magma Storm",
            "[of] p1a: Luvdisc",
        ]
        activate(self.battle, parse_as(protocol_messages.Activate, split_msg))
        assert (
            constants.PARTIALLY_TRAPPED in self.battle.opponent.active.volatile_statuses
        )

    def test_does_not_activate_partiallytrapped_when_not_a_partiallytrapping_move(self):
        # this isn't something that would cause an `-activate`, but just to make sure the logic is correct
        split_msg = [
            "",
            "-activate",
            "p2a: Caterpie",
            "move: Tackle",
            "[of] p1a: Luvdisc",
        ]
        activate(self.battle, parse_as(protocol_messages.Activate, split_msg))
        assert (
            constants.PARTIALLY_TRAPPED
            not in self.battle.opponent.active.volatile_statuses
        )

    def test_does_not_set_consumed_item(self):
        split_msg = [
            "",
            "-activate",
            "p2a: Caterpie",
            "item: Custap Berry",
            "[consumed]",
        ]
        self.battle.opponent.active.item = None
        activate(self.battle, parse_as(protocol_messages.Activate, split_msg))
        assert self.battle.opponent.active.item is None

    def test_sets_item_when_poltergeist_activates(self):
        split_msg = [
            "",
            "-activate",
            "p2a: Mandibuzz",
            "Move: Poltergeist",
            "Leftovers",
        ]
        activate(self.battle, parse_as(protocol_messages.Activate, split_msg))
        assert "leftovers" == self.battle.opponent.active.item

    def test_sets_item_when_poltergeist_activates_and_move_is_lowercase(self):
        split_msg = [
            "",
            "-activate",
            "p2a: Mandibuzz",
            "move: Poltergeist",
            "Leftovers",
        ]
        activate(self.battle, parse_as(protocol_messages.Activate, split_msg))
        assert "leftovers" == self.battle.opponent.active.item

    def test_sets_item_from_activate(self):
        split_msg = [
            "",
            "-activate",
            "p2a: Mandibuzz",
            "item: Safety Goggles",
            "Stun Spore",
        ]
        activate(self.battle, parse_as(protocol_messages.Activate, split_msg))
        assert "safetygoggles" == self.battle.opponent.active.item

    def test_sets_ability_from_activate(self):
        split_msg = ["", "-activate", "p2a: Ferrothorn", "ability: Iron Barbs"]
        activate(self.battle, parse_as(protocol_messages.Activate, split_msg))
        assert "ironbarbs" == self.battle.opponent.active.ability

    def test_sets_substitute_hit_from_activate(self):
        split_msg = ["", "-activate", "p2a: Heatran", "Substitute", "[damage]"]
        activate(self.battle, parse_as(protocol_messages.Activate, split_msg))
        assert self.battle.opponent.active.substitute_hit

    def test_sets_substitute_hit_from_activate_with_move_prefix(self):
        # gen6+ sends the substitute effect with its `move: ` prefix
        split_msg = ["", "-activate", "p2a: Heatran", "move: Substitute", "[damage]"]
        activate(self.battle, parse_as(protocol_messages.Activate, split_msg))
        assert self.battle.opponent.active.substitute_hit


class TestPrepare:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.user_active = Pokemon("caterpie", 100)
        self.opponent_active = Pokemon("caterpie", 100)

        # manually set hp to 200 for testing purposes
        self.opponent_active.max_hp = 200
        self.opponent_active.hp = 200

        self.battle.opponent.active = self.opponent_active
        self.battle.user.active = self.user_active

    def test_prepare_sets_volatile_status_on_pokemon(self):
        # |-prepare|p1a: Dragapult|Phantom Force
        split_msg = ["", "-prepare", "p2a: Caterpie", "Phantom Force"]
        prepare(self.battle, parse_as(protocol_messages.Prepare, split_msg))
        assert "phantomforce" in self.battle.opponent.active.volatile_statuses

    def test_prepare_does_not_set_chillyreception_volatile(self):
        # |-prepare|p2a: Slowking|Chilly Reception|[premajor]
        split_msg = ["", "-prepare", "p2a: Caterpie", "Chilly Reception", "[premajor]"]
        prepare(self.battle, parse_as(protocol_messages.Prepare, split_msg))
        assert [] == self.battle.opponent.active.volatile_statuses


class TestClearAllBoosts:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.user_active = Pokemon("caterpie", 100)
        self.opponent_active = Pokemon("caterpie", 100)

        # manually set hp to 200 for testing purposes
        self.opponent_active.max_hp = 200
        self.opponent_active.hp = 200

        self.battle.opponent.active = self.opponent_active
        self.battle.user.active = self.user_active

    def test_clears_bots_boosts(self):
        split_msg = ["", "-clearallboost"]
        self.battle.user.active.boosts = {constants.ATTACK: 1, constants.DEFENSE: 1}
        clearallboost(self.battle, parse_as(protocol_messages.ClearAllBoost, split_msg))
        assert 0 == self.battle.user.active.boosts[constants.ATTACK]
        assert 0 == self.battle.user.active.boosts[constants.DEFENSE]

    def test_clears_opponents_boosts(self):
        split_msg = ["", "-clearallboost"]
        self.battle.opponent.active.boosts = {constants.ATTACK: 1, constants.DEFENSE: 1}
        clearallboost(self.battle, parse_as(protocol_messages.ClearAllBoost, split_msg))
        assert 0 == self.battle.opponent.active.boosts[constants.ATTACK]
        assert 0 == self.battle.opponent.active.boosts[constants.DEFENSE]

    def test_clears_opponents_and_botsboosts(self):
        split_msg = ["", "-clearallboost"]
        self.battle.user.active.boosts = {constants.ATTACK: 1, constants.DEFENSE: 1}
        self.battle.opponent.active.boosts = {constants.ATTACK: 1, constants.DEFENSE: 1}
        clearallboost(self.battle, parse_as(protocol_messages.ClearAllBoost, split_msg))
        assert 0 == self.battle.user.active.boosts[constants.ATTACK]
        assert 0 == self.battle.user.active.boosts[constants.DEFENSE]
        assert 0 == self.battle.opponent.active.boosts[constants.ATTACK]
        assert 0 == self.battle.opponent.active.boosts[constants.DEFENSE]


class TestMove:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

        self.battle.user.active = Pokemon("clefable", 100)

    def _dancer_copies(self, move_name):
        # |-activate|p2a: Caterpie|ability: Dancer
        # |move|p2a: Caterpie|Quiver Dance||[still]
        activate(
            self.battle,
            parse_as(
                protocol_messages.Activate,
                ["", "-activate", "p2a: Caterpie", "ability: Dancer"],
            ),
        )
        move(
            self.battle,
            parse_as(
                protocol_messages.Move,
                ["", "move", "p2a: Caterpie", move_name, "", "[still]"],
            ),
        )

    def test_move_copied_by_dancer_is_not_added_to_the_pokemons_moves(self):
        self.battle.opponent.active.add_move("tackle")
        self.battle.opponent.last_used_move = LastUsedMove("caterpie", "tackle", 1)

        self._dancer_copies("Quiver Dance")

        assert ["tackle"] == [m.name for m in self.battle.opponent.active.moves]
        assert "dancer" == self.battle.opponent.active.ability
        # a copied dance does not break a choice lock
        assert self.battle.opponent.active.can_have_choice_item
        assert not self.battle.opponent.dancer_activated

    def test_move_after_a_copied_dance_is_added(self):
        self._dancer_copies("Quiver Dance")
        move(
            self.battle,
            parse_as(
                protocol_messages.Move,
                ["", "move", "p2a: Caterpie", "Tackle", "p1a: Clefable"],
            ),
        )

        assert ["tackle"] == [m.name for m in self.battle.opponent.active.moves]

    def test_dance_stopped_by_cant_does_not_skip_the_next_move(self):
        activate(
            self.battle,
            parse_as(
                protocol_messages.Activate,
                ["", "-activate", "p2a: Caterpie", "ability: Dancer"],
            ),
        )
        cant(
            self.battle,
            parse_as(protocol_messages.Cant, ["", "cant", "p2a: Caterpie", "slp"]),
        )
        move(
            self.battle,
            parse_as(
                protocol_messages.Move,
                ["", "move", "p2a: Caterpie", "Tackle", "p1a: Clefable"],
            ),
        )

        assert ["tackle"] == [m.name for m in self.battle.opponent.active.moves]

    def test_infer_zoroark_from_move_not_possible_on_pkmn_battle_factory(self):
        self.battle.mode = BattleFactoryMode()
        self.battle.generation = "gen9"
        self.battle.mode.team_datasets = BattleFactoryTeamDatasets("ru")
        self.battle.mode.team_datasets.initialize(
            FormatSpec.from_format_string("gen9battlefactory"),
            ["zoroarkhisui", "gyarados"],
        )  # gen9 RU should always have these pokemon
        zoroark_sets = {
            "zoroarkhisui": {
                "ghost|illusion|lifeorb|timid|0,0,0,252,4,252|nastyplot|terablast|shadowball|protect": 1
            }
        }
        self.battle.mode.team_datasets.raw_pkmn_sets.update(zoroark_sets)
        self.battle.mode.team_datasets._add_to_pkmn_sets(zoroark_sets)

        self.battle.opponent.reserve = [Pokemon("zoroarkhisui", 100)]
        self.battle.opponent.reserve[0].add_move("nastyplot")

        self.battle.opponent.active = Pokemon("gyarados", 100)
        self.battle.opponent.active.add_move("terablast")
        self.battle.opponent.active.moves_used_since_switch_in.add("terablast")
        self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK] = 2

        split_msg = [
            "",
            "move",
            "p2a: Gyarados",
            "Shadow Ball",
        ]  # Gyarados does not get shadowball in gen9 battle factory
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "zoroarkhisui" == self.battle.opponent.active.name

        # nastyplot was previously revealed on zoroarkhisui
        # terablast was used by gyarados since switching in, but should be re-associated with zoroarkhisui
        # shadowball is the move used to deduce it was a zoroarkhisui and should be added to zoroarkhisui's moves
        assert [
            Move("nastyplot"),
            Move("terablast"),
            Move("shadowball"),
        ] == self.battle.opponent.active.moves
        # the boosts that existed on gyarados should be on the active zoroarkhisui now
        assert {constants.SPECIAL_ATTACK: 2} == dict(self.battle.opponent.active.boosts)

        assert "gyarados" == self.battle.opponent.reserve[0].name
        # terablast was used by gyarados since switching in so it should be dis-associated with gyarados
        assert [] == self.battle.opponent.reserve[0].moves
        assert {} == dict(self.battle.opponent.reserve[0].boosts)

    def test_infer_zoroarkhisui_from_move_not_possible_on_pkmn_randbats_when_zoroark_unrevealed(
        self,
    ):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )

        self.battle.opponent.active = Pokemon("gyarados", 79)
        self.battle.opponent.active.add_move("terablast")
        self.battle.opponent.active.moves_used_since_switch_in.add("terablast")
        self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK] = 2

        split_msg = [
            "",
            "move",
            "p2a: Gyarados",
            "Poltergeist",
        ]  # Gyarados does not get Poltergeist in gen9randbats
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "zoroarkhisui" == self.battle.opponent.active.name

        # since this is randbats, just make sure we aren't setting level to 100
        # dont want to assert a specific level because the levels may change
        assert 100 != self.battle.opponent.active.level

        # terablast was used by gyarados since switching in, but should be re-associated with zoroarkhisui
        # poltergeist is the move used to deduce it was a zoroarkhisui and should be added to zoroarkhisui's moves
        assert [
            Move("terablast"),
            Move("poltergeist"),
        ] == self.battle.opponent.active.moves
        # the boosts that existed on gyarados should be on the active zoroarkhisui now
        assert {constants.SPECIAL_ATTACK: 2} == dict(self.battle.opponent.active.boosts)

        assert "gyarados" == self.battle.opponent.reserve[0].name
        # terablast was used by gyarados since switching in so it should be dis-associated with gyarados
        assert [] == self.battle.opponent.reserve[0].moves
        assert {} == dict(self.battle.opponent.reserve[0].boosts)

    @pytest.mark.parametrize(
        "terastallized_at_switch_in,zoroark_terastallized",
        [
            (False, True),  # zoroark terastallized while disguised
            (True, False),  # the real gyarados terastallized earlier in the battle
        ],
    )
    def test_inferring_zoroark_from_move_moves_tera_only_if_it_happened_while_disguised(
        self, terastallized_at_switch_in, zoroark_terastallized
    ):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )

        gyarados = Pokemon("gyarados", 79)
        if not terastallized_at_switch_in:
            gyarados.remember_before_switch_in()
        gyarados.terastallized = True
        gyarados.tera_type = "ground"
        if terastallized_at_switch_in:
            gyarados.remember_before_switch_in()
        self.battle.opponent.active = gyarados

        split_msg = ["", "move", "p2a: Gyarados", "Poltergeist"]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        zoroark = self.battle.opponent.active
        assert "zoroarkhisui" == zoroark.name
        assert zoroark_terastallized == zoroark.terastallized
        assert (zoroark.tera_type == "ground") == zoroark_terastallized
        assert gyarados.terastallized != zoroark_terastallized
        assert (gyarados.tera_type == "ground") != zoroark_terastallized

    def test_infer_zoroark_regular_from_move_not_possible_on_pkmn_randbats_when_zoroark_unrevealed(
        self,
    ):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )

        self.battle.opponent.active = Pokemon("gyarados", 79)
        self.battle.opponent.active.add_move("terablast")
        self.battle.opponent.active.moves_used_since_switch_in.add("terablast")
        self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK] = 2

        split_msg = [
            "",
            "move",
            "p2a: Gyarados",
            "Dark Pulse",
        ]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "zoroark" == self.battle.opponent.active.name

        # since this is randbats, just make sure we aren't setting level to 100
        # dont want to assert a specific level because the levels may change
        assert 100 != self.battle.opponent.active.level

        assert [
            Move("terablast"),
            Move("darkpulse"),
        ] == self.battle.opponent.active.moves
        assert {constants.SPECIAL_ATTACK: 2} == dict(self.battle.opponent.active.boosts)

        assert "gyarados" == self.battle.opponent.reserve[0].name
        assert [] == self.battle.opponent.reserve[0].moves
        assert {} == dict(self.battle.opponent.reserve[0].boosts)

    def test_corrects_wrongly_guessed_zoroark_that_is_still_active(self):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )
        gyarados = Pokemon("gyarados", 79)
        self.battle.opponent.active = gyarados
        self.battle.opponent.reserve = []
        self.battle.user.last_selected_move = LastUsedMove("weedle", "tackle", 0)

        def use(move_name):
            self.battle.msg_list = ["|move|p2a: Gyarados|{}|".format(move_name)]
            process_battle_updates(self.battle)

        # both can have this one
        use("Nasty Plot")
        zoroark = self.battle.opponent.active
        assert zoroark.name == "zoroarkhisui"

        use("Sludge Bomb")
        assert self.battle.opponent.active is zoroark
        assert zoroark.name == "zoroark"
        assert zoroark.types == ["dark"]
        assert zoroark.zoroark_disguised_as == "gyarados"
        assert [m.name for m in zoroark.moves] == ["nastyplot", "sludgebomb"]
        # the wrong guess does not stay behind
        assert self.battle.opponent.reserve == [gyarados]

        self.battle.msg_list = [
            "|replace|p2a: Zoroark|Zoroark, L83, M",
            "|faint|p2a: Zoroark",
        ]
        process_battle_updates(self.battle)
        # a revealed zoroark is not a guess anymore
        zoroark.hp = 1
        use("Poltergeist")
        assert self.battle.opponent.active is zoroark
        assert zoroark.name == "zoroark"
        assert zoroark.level == 83
        assert self.battle.opponent.reserve == [gyarados]

    def test_infer_zoroark_corrects_wrongly_guessed_zoroarkhisui_in_reserves(
        self,
    ):
        # zoroarkhisui was guessed from a u-turn that both zoroark formes can have,
        # but only regular zoroark gets dark pulse
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )

        guessed_zoroark = Pokemon("zoroarkhisui", 100)
        guessed_zoroark.add_move("uturn")
        self.battle.opponent.reserve.append(guessed_zoroark)
        self.battle.opponent.active = Pokemon("ironmoth", 78)
        for mv in ["sludgewave", "fierydance", "energyball", "morningsun"]:
            self.battle.opponent.active.add_move(mv)
        self.battle.opponent.active.remember_before_switch_in()

        split_msg = [
            "",
            "move",
            "p2a: Iron Moth",
            "Dark Pulse",
            "p1a: Chimecho",
        ]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "zoroark" == self.battle.opponent.active.name
        assert guessed_zoroark is self.battle.opponent.active
        assert 100 != self.battle.opponent.active.level
        assert ["uturn", "darkpulse"] == [
            m.name for m in self.battle.opponent.active.moves
        ]
        assert ["ironmoth"] == [p.name for p in self.battle.opponent.reserve]
        assert 4 == len(self.battle.opponent.reserve[0].moves)

    def test_does_not_correct_zoroark_in_reserves_if_other_forme_cannot_have_its_moves(
        self,
    ):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )

        # poltergeist is only on zoroarkhisui, so it cannot be regular zoroark
        zoroark_hisui = Pokemon("zoroarkhisui", 100)
        zoroark_hisui.add_move("poltergeist")
        self.battle.opponent.reserve.append(zoroark_hisui)
        self.battle.opponent.active = Pokemon("ironmoth", 78)

        split_msg = [
            "",
            "move",
            "p2a: Iron Moth",
            "Dark Pulse",
            "p1a: Chimecho",
        ]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "ironmoth" == self.battle.opponent.active.name
        assert "zoroarkhisui" == self.battle.opponent.reserve[0].name

    def test_infer_zoroark_regular_from_move_in_gen7_randbats_without_zoroarkhisui(
        self,
    ):
        # gen7randombattle has no zoroarkhisui, but it shares regular zoroark's sets
        # through the base-species fallback
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen7"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen7randombattle")
        )

        self.battle.opponent.active = Pokemon("ninjask", 88)

        split_msg = [
            "",
            "move",
            "p2a: Ninjask",
            "Trick",
            "p1a: Weedle",
        ]  # Ninjask does not get Trick in gen7randbats
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "zoroark" == self.battle.opponent.active.name
        assert ["ninjask"] == [p.name for p in self.battle.opponent.reserve]

    def test_does_not_infer_zoroark_if_move_can_be_on_active_pkmn(
        self,
    ):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )

        self.battle.opponent.active = Pokemon("tornadustherian", 79)
        self.battle.opponent.active.add_move("terablast")
        self.battle.opponent.active.moves_used_since_switch_in.add("terablast")
        self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK] = 2

        split_msg = [
            "",
            "move",
            "p2a: Tornadus Therian",
            "Nasty Plot",
        ]  # Tornadus Therian gets nastyplot so no inferring zoroark
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "tornadustherian" == self.battle.opponent.active.name
        assert [] == self.battle.opponent.reserve

    def test_does_not_infer_zoroark_if_the_sets_with_the_move_were_ruled_out(self):
        # e.g. the damage of a previous move did not match any set that has u-turn
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen5"
        datasets = self.battle.mode.datasets
        datasets.initialize(FormatSpec.from_format_string("gen5randombattle"))
        self.battle.opponent.active = Pokemon("purugly", 89)
        sets = datasets.get_pkmn_sets_from_pkmn_name(self.battle.opponent.active)
        sets[:] = [s for s in sets if "uturn" not in s.pkmn_moveset.moves]
        assert sets

        split_msg = ["", "move", "p2a: Purugly", "U-turn", "p1a: Beartic"]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "purugly" == self.battle.opponent.active.name
        assert [] == self.battle.opponent.reserve

    def test_does_not_infer_zoroark_when_struggle(
        self,
    ):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )

        self.battle.opponent.active = Pokemon("tornadustherian", 79)
        self.battle.opponent.active.add_move("terablast")
        self.battle.opponent.active.moves_used_since_switch_in.add("terablast")
        self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK] = 2

        split_msg = [
            "",
            "move",
            "p2a: Tornadus Therian",
            "Struggle",
        ]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "tornadustherian" == self.battle.opponent.active.name
        assert [] == self.battle.opponent.reserve

    def test_does_not_infer_from_struggle(self):
        self.battle.mode = BattleFactoryMode()
        self.battle.generation = "gen9"
        self.battle.mode.team_datasets = BattleFactoryTeamDatasets("ru")
        self.battle.mode.team_datasets.initialize(
            FormatSpec.from_format_string("gen9battlefactory"),
            ["zoroarkhisui", "gyarados"],
        )  # gen9 RU should always have these pokemon

        self.battle.opponent.reserve = [Pokemon("zoroarkhisui", 100)]
        self.battle.opponent.active = Pokemon("gyarados", 100)

        split_msg = [
            "",
            "move",
            "p2a: Gyarados",
            "Struggle",
        ]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        # nothing changes
        assert "gyarados" == self.battle.opponent.active.name
        assert "zoroarkhisui" == self.battle.opponent.reserve[0].name

    def test_sets_healing_wish_side_condition_when_healing_wish_is_used(self):
        split_msg = ["", "move", "p2a: Caterpie", "Healing Wish", "p2a: Caterpie"]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        assert 1 == self.battle.opponent.side_conditions[constants.HEALING_WISH]

    def test_swordsdance_sets_burn_nullify_volatile_when_burned(self):
        self.battle.generation = "gen1"
        split_msg = ["", "move", "p2a: Caterpie", "Swords Dance"]
        self.battle.opponent.active.status = constants.Status.BURN

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "gen1burnnullify" in self.battle.opponent.active.volatile_statuses

    def test_meditate_sets_burn_nullify_volatile_when_burned(self):
        self.battle.generation = "gen1"
        split_msg = ["", "move", "p2a: Caterpie", "Meditate"]
        self.battle.opponent.active.status = constants.Status.BURN

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "gen1burnnullify" in self.battle.opponent.active.volatile_statuses

    def test_agility_sets_paralysis_nullify_when_paralyzed(self):
        self.battle.generation = "gen1"
        split_msg = ["", "move", "p2a: Caterpie", "Agility"]
        self.battle.opponent.active.status = constants.Status.PARALYZED

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "gen1paralysisnullify" in self.battle.opponent.active.volatile_statuses

    def test_adds_move_to_opponent(self):
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        m = Move("String Shot")

        assert m in self.battle.opponent.active.moves

    def test_adds_truant_when_truant_pkmn(self):
        self.battle.opponent.active.ability = "truant"
        split_msg = ["", "move", "p2a: Slaking", "Earthquake"]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        assert "truant" in self.battle.opponent.active.volatile_statuses

    def test_adds_truant_when_slaking_pkmn(self):
        self.battle.opponent.active.name = "slaking"
        split_msg = ["", "move", "p2a: Slaking", "Earthquake"]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        assert "truant" in self.battle.opponent.active.volatile_statuses

    def test_does_not_set_move_for_magicbounce(self):
        split_msg = [
            "",
            "move",
            "p2a: Caterpie",
            "String Shot",
            "[from] ability: Magic Bounce",
        ]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        m = Move("String Shot")

        assert m not in self.battle.opponent.active.moves
        assert "magicbounce" == self.battle.opponent.active.ability

    def test_does_not_set_move_for_magicbounce_when_still(self):
        # |move|p2a: Espeon|Leech Seed||[from] ability: Magic Bounce|[still]
        split_msg = [
            "",
            "move",
            "p2a: Caterpie",
            "String Shot",
            "",
            "[from] ability: Magic Bounce",
            "[still]",
        ]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        m = Move("String Shot")

        assert m not in self.battle.opponent.active.moves

    def test_new_move_has_one_pp_less_than_max(self):
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        m = self.battle.opponent.active.get_move("String Shot")
        expected_pp = m.max_pp - 1

        assert expected_pp == m.current_pp

    def test_new_move_has_two_pp_less_than_max_if_against_pressure(self):
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]
        self.battle.user.active.ability = "pressure"

        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        m = self.battle.opponent.active.get_move("String Shot")
        expected_pp = m.max_pp - 2

        assert expected_pp == m.current_pp

    def test_unknown_move_does_not_try_to_decrement(self):
        split_msg = ["", "move", "p2a: Caterpie", "some-random-unknown-move"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

    def test_add_revealed_move_does_not_add_move_twice(self):
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]

        self.battle.opponent.active.moves.append(Move("String Shot"))
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert 1 == len(self.battle.opponent.active.moves)

    def test_increments_gen3_consecutive_sleeptalk_turns_when_using_sleeptalk(self):
        split_msg = [
            "",
            "move",
            "p2a: Caterpie",
            "Earthquake",
            "[from] move: Sleep Talk",
        ]
        self.battle.opponent.active.status = constants.Status.SLEEP
        self.battle.generation = "gen3"

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert 1 == self.battle.opponent.active.gen_3_consecutive_sleep_talks

    def test_does_not_reset_consecutive_sleeptalk_turns_in_gen3_when_move_is_sleeptalk(
        self,
    ):
        split_msg = ["", "move", "p2a: Caterpie", "Sleep Talk"]
        self.battle.opponent.active.status = constants.Status.SLEEP
        self.battle.opponent.active.gen_3_consecutive_sleep_talks = 1
        self.battle.generation = "gen3"

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert 1 == self.battle.opponent.active.gen_3_consecutive_sleep_talks

    def test_resets_consecutive_sleeptalk_turns_in_gen3_when_move_is_non_sleeptalk(
        self,
    ):
        split_msg = ["", "move", "p2a: Caterpie", "Earthquake"]
        self.battle.opponent.active.status = constants.Status.SLEEP
        self.battle.opponent.active.gen_3_consecutive_sleep_talks = 1
        self.battle.generation = "gen3"

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert 0 == self.battle.opponent.active.gen_3_consecutive_sleep_talks

    def test_does_not_decrement_pp_if_move_is_called_by_sleeptalk(self):
        split_msg = [
            "",
            "move",
            "p2a: Caterpie",
            "String Shot",
            "[from] move: Sleep Talk",
        ]
        m = Move("String Shot")
        m.current_pp = 5
        self.battle.opponent.active.moves.append(m)
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert 5 == m.current_pp

    def test_sets_move_if_doesnt_exist_from_sleeptalk(self):
        split_msg = [
            "",
            "move",
            "p2a: Caterpie",
            "String Shot",
            "[from] move: Sleep Talk",
        ]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert Move("stringshot") in self.battle.opponent.active.moves
        assert (
            self.battle.opponent.active.moves[0].current_pp
            == self.battle.opponent.active.moves[0].max_pp
        )

    def test_sets_move_if_doesnt_exist_from_move_sleeptalk(self):
        split_msg = [
            "",
            "move",
            "p2a: Caterpie",
            "String Shot",
            "[from] move: Sleep Talk",
        ]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert Move("stringshot") in self.battle.opponent.active.moves
        assert (
            self.battle.opponent.active.moves[0].current_pp
            == self.battle.opponent.active.moves[0].max_pp
        )

    def test_does_not_decrement_pp_if_move_is_called_by_move_sleeptalk(self):
        split_msg = [
            "",
            "move",
            "p2a: Caterpie",
            "String Shot",
            "[from] move: Sleep Talk",
        ]
        m = Move("String Shot")
        m.current_pp = 5
        self.battle.opponent.active.moves.append(m)
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert 5 == m.current_pp

    def test_does_not_decrement_pp_if_move_called_by_sleeptalk_misses(self):
        split_msg = [
            "",
            "move",
            "p2a: Caterpie",
            "String Shot",
            "p1a: Caterpie",
            "[from] move: Sleep Talk",
            "[miss]",
        ]
        m = Move("String Shot")
        m.current_pp = 5
        self.battle.opponent.active.moves.append(m)
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert 5 == m.current_pp

    def test_decrements_seen_move_pp_if_seen_again(self):
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]
        m = Move("String Shot")
        m.current_pp = 5
        self.battle.opponent.active.moves.append(m)
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert 4 == m.current_pp

    def test_decrements_seen_move_pp_by_two_if_opponent_has_pressure(self):
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]
        m = Move("String Shot")
        m.current_pp = 5
        self.battle.user.active.ability = "pressure"
        self.battle.opponent.active.moves.append(m)
        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert 3 == m.current_pp

    @pytest.mark.parametrize(
        "move_name, pp_used",
        [
            ("earthquake", 2),
            ("toxic", 2),
            ("raindance", 2),
            ("stealthrock", 2),
            ("spikes", 2),
            ("terablast", 2),
            ("stickyweb", 1),
            ("recover", 1),
            ("swordsdance", 1),
            ("protect", 1),
            ("reflect", 1),
            ("healbell", 1),
            ("sleeptalk", 1),
        ],
    )
    def test_pressure_only_affects_moves_that_target_the_opposing_pokemon(
        self, move_name, pp_used
    ):
        self.battle.user.active.ability = "pressure"
        split_msg = ["", "move", "p2a: Caterpie", move_name, ""]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        m = self.battle.opponent.active.get_move(move_name)
        assert pp_used == m.max_pp - m.current_pp

    @pytest.mark.parametrize("ability, pp_used", [(None, 1), ("pressure", 2)])
    @pytest.mark.parametrize(
        "messages",
        [
            [
                "|move|p2a: Caterpie|Outrage|p1a: Pikachu",
                "|move|p2a: Caterpie|Outrage|p1a: Pikachu|[from] lockedmove",
                "|move|p2a: Caterpie|Outrage|p1a: Pikachu|[from] lockedmove|[miss]",
            ],
            [
                "|move|p2a: Caterpie|Solar Beam||[still]",
                "|move|p2a: Caterpie|Solar Beam|p1a: Pikachu|[from] lockedmove",
            ],
        ],
    )
    def test_locked_move_only_uses_pp_on_the_first_turn(
        self, messages, ability, pp_used
    ):
        self.battle.user.active.ability = ability
        for message in messages:
            split_msg = message.split("|")
            move(self.battle, parse_as(protocol_messages.Move, split_msg))

        (m,) = self.battle.opponent.active.moves
        assert pp_used == m.max_pp - m.current_pp

    def test_pressure_does_not_make_the_pp_negative(self):
        self.battle.user.active.ability = "pressure"
        self.battle.opponent.active.add_move("stringshot").current_pp = 1
        split_msg = ["", "move", "p2a: Caterpie", "String Shot", ""]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert 0 == self.battle.opponent.active.get_move("stringshot").current_pp
        assert [] == self.battle.user.active.pressured_moves

    @pytest.mark.parametrize("types, pp_used", [(["ghost"], 2), (["bug"], 1)])
    def test_pressure_only_affects_curse_from_a_ghost(self, types, pp_used):
        self.battle.user.active.ability = "pressure"
        self.battle.opponent.active.types = types
        split_msg = ["", "move", "p2a: Caterpie", "Curse", ""]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        m = self.battle.opponent.active.get_move("curse")
        assert pp_used == m.max_pp - m.current_pp

    @pytest.mark.parametrize("called, pp_used", [("Earthquake", 2), ("Recover", 1)])
    def test_pressure_takes_pp_from_the_move_that_called_the_move(
        self, called, pp_used
    ):
        self.battle.user.active.ability = "pressure"
        for split_msg in (
            ["", "move", "p2a: Caterpie", "Sleep Talk", "p2a: Caterpie"],
            ["", "move", "p2a: Caterpie", called, "", "[from] move: Sleep Talk"],
        ):
            move(self.battle, parse_as(protocol_messages.Move, split_msg))

        sleeptalk = self.battle.opponent.active.get_move("sleeptalk")
        assert pp_used == sleeptalk.max_pp - sleeptalk.current_pp
        called_move = self.battle.opponent.active.get_move(called)
        assert called_move.max_pp == called_move.current_pp

    @pytest.mark.parametrize("reason", ["fainted", "gastroacid", "neutralizinggas"])
    def test_pressure_has_no_effect_when_it_is_not_active(self, reason):
        self.battle.user.active.ability = "pressure"
        if reason == "fainted":
            self.battle.user.active.hp = 0
        elif reason == "gastroacid":
            self.battle.user.active.volatile_statuses.append("gastroacid")
        else:
            self.battle.opponent.active.ability = "neutralizinggas"
        split_msg = ["", "move", "p2a: Caterpie", "String Shot", ""]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        m = self.battle.opponent.active.get_move("stringshot")
        assert 1 == m.max_pp - m.current_pp

    def test_properly_sets_last_used_move(self):
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        expected_last_used_move = LastUsedMove(
            pokemon_name="caterpie", move="stringshot", turn=0
        )

        assert expected_last_used_move == self.battle.opponent.last_used_move

    def test_using_status_move_makes_assaultvest_impossible(self):
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]
        self.battle.opponent.last_used_move = LastUsedMove("caterpie", "tackle", 0)

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert constants.ASSAULT_VEST in self.battle.opponent.active.impossible_items

    def test_using_nonstatus_move_does_not_make_assultvest_impossible(self):
        split_msg = ["", "move", "p2a: Caterpie", "Tackle"]
        self.battle.opponent.last_used_move = LastUsedMove("caterpie", "tackle", 0)

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert (
            constants.ASSAULT_VEST not in self.battle.opponent.active.impossible_items
        )

    def test_removes_volatilestatus_if_pkmn_has_it_when_using_move(self):
        self.battle.opponent.active.volatile_statuses = ["phantomforce"]
        split_msg = ["", "move", "p2a: Caterpie", "Phantom Force", "[from] lockedmove"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert [] == self.battle.opponent.active.volatile_statuses

    @pytest.mark.parametrize(
        "name, volatile",
        [
            ("Uproar", "uproar"),
            ("Confusion", constants.CONFUSION),
            ("Syrup Bomb", "syrupbomb"),
        ],
    )
    def test_keeps_volatile_with_the_name_of_the_move(self, name, volatile):
        # |move|p2a: Basculegion|Uproar|p1a: Alomomola|[from] lockedmove
        self.battle.opponent.active.volatile_statuses = [volatile]
        split_msg = ["", "move", "p2a: Caterpie", name, "p1a: Pikachu"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert [volatile] == self.battle.opponent.active.volatile_statuses

    def test_using_substitute_again_does_not_remove_existing_substitute(self):
        # |move|p1a: Girafarig|Substitute|p1a: Girafarig
        # |-fail|p1a: Girafarig|move: Substitute
        self.battle.opponent.active.volatile_statuses = [constants.SUBSTITUTE]
        split_msg = ["", "move", "p2a: Caterpie", "Substitute", "p2a: Caterpie"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert [constants.SUBSTITUTE] == self.battle.opponent.active.volatile_statuses

    def test_using_leechseed_while_seeded_does_not_remove_leechseed(self):
        self.battle.opponent.active.volatile_statuses = [constants.LEECH_SEED]
        split_msg = ["", "move", "p2a: Caterpie", "Leech Seed", "p1a: Pikachu"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert [constants.LEECH_SEED] == self.battle.opponent.active.volatile_statuses

    def test_gen4_increments_encore_duration_when_using_move_having_been_encored(self):
        self.battle.generation = "gen4"
        self.battle.opponent.active.volatile_statuses = ["encore"]
        self.battle.opponent.active.volatile_status_durations["encore"] = 0
        split_msg = ["", "move", "p2a: Caterpie", "Tackle"]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        assert 1 == self.battle.opponent.active.volatile_status_durations["encore"]

    @pytest.mark.parametrize("volatile", [constants.TAUNT, constants.ENCORE])
    def test_does_not_increment_duration_when_using_move(self, volatile):
        self.battle.opponent.active.volatile_statuses = [volatile]
        self.battle.opponent.active.volatile_status_durations[volatile] = 0
        split_msg = ["", "move", "p2a: Caterpie", "Tackle"]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        assert 0 == self.battle.opponent.active.volatile_status_durations[volatile]

    def test_removes_destinybond_if_it_exists_in_volatiles_when_using_destinybond(self):
        self.battle.opponent.active.volatile_statuses = ["destinybond"]
        split_msg = ["", "move", "p2a: Caterpie", "Destiny Bond"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert [] == self.battle.opponent.active.volatile_statuses

    def test_removes_destinybond_if_it_exists_in_volatiles_when_not_using_destinybond(
        self,
    ):
        self.battle.opponent.active.volatile_statuses = ["destinybond"]
        split_msg = ["", "move", "p2a: Caterpie", "Tackle"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert [] == self.battle.opponent.active.volatile_statuses

    def test_removes_glaiverush_when_the_pkmn_moves_again(self):
        self.battle.opponent.active.volatile_statuses = [constants.GLAIVE_RUSH]
        split_msg = ["", "move", "p2a: Caterpie", "Tackle"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert [] == self.battle.opponent.active.volatile_statuses

    def test_glaiverush_is_active_after_using_glaive_rush(self):
        for msg in parse_lines(
            [
                "|move|p2a: Caterpie|Glaive Rush|p1a: Weedle",
                "|-singlemove|p2a: Caterpie|Glaive Rush|[silent]",
            ]
        ):
            apply_message(self.battle, msg)

        assert constants.GLAIVE_RUSH in self.battle.opponent.active.volatile_statuses

    def test_sets_can_have_choice_item_to_false_if_two_different_moves_are_used_when_the_pkmn_has_an_unknown_item(
        self,
    ):
        self.battle.opponent.active.can_have_choice_item = True
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]
        self.battle.opponent.last_used_move = LastUsedMove("caterpie", "tackle", 0)

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert not self.battle.opponent.active.can_have_choice_item

    def test_using_a_different_move_after_transform_keeps_inferred_choice_item(self):
        self.battle.opponent.active.can_have_choice_item = True
        self.battle.opponent.active.item = "choicescarf"
        self.battle.opponent.active.item_inferred = True
        split_msg = ["", "move", "p2a: Caterpie", "Tackle"]
        self.battle.opponent.last_used_move = LastUsedMove("caterpie", "transform", 0)

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert self.battle.opponent.active.can_have_choice_item
        assert "choicescarf" == self.battle.opponent.active.item

    def test_using_a_boosting_status_move_sets_can_have_choice_item_to_false(self):
        self.battle.opponent.active.can_have_choice_item = True
        split_msg = ["", "move", "p2a: Caterpie", "Dragon Dance"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert not self.battle.opponent.active.can_have_choice_item

    def test_using_a_boosting_physical_move_does_not_set_can_have_choice_item_to_false(
        self,
    ):
        self.battle.opponent.active.can_have_choice_item = True
        split_msg = ["", "move", "p2a: Caterpie", "Scale Shot"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert self.battle.opponent.active.can_have_choice_item

    def test_using_a_boosting_special_move_does_not_set_can_have_choice_item_to_false(
        self,
    ):
        self.battle.opponent.active.can_have_choice_item = True
        split_msg = ["", "move", "p2a: Caterpie", "Scale Shot"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert self.battle.opponent.active.can_have_choice_item

    def test_sets_item_to_unknown_if_the_pokemon_choice_item_was_inferred_but_two_different_moves_are_used(
        self,
    ):
        self.battle.opponent.active.can_have_choice_item = True
        self.battle.opponent.active.item = "choiceband"
        self.battle.opponent.active.item_inferred = True
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]
        self.battle.opponent.last_used_move = LastUsedMove("caterpie", "tackle", 0)

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_set_item_to_unknow_if_choice_item_was_not_inferred_and_two_different_moves_were_used(
        self,
    ):
        self.battle.opponent.active.can_have_choice_item = True
        self.battle.opponent.active.item = "choiceband"
        self.battle.opponent.active.item_inferred = False
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]
        self.battle.opponent.last_used_move = LastUsedMove("caterpie", "tackle", 0)

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert constants.CHOICE_BAND == self.battle.opponent.active.item

    def test_does_not_set_item_to_unknown_if_the_known_item_is_not_a_choice_item_and_two_different_moves_are_used(
        self,
    ):
        self.battle.opponent.active.can_have_choice_item = True
        self.battle.opponent.active.item = "leftovers"
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]
        self.battle.opponent.last_used_move = LastUsedMove("caterpie", "tackle", 0)

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert "leftovers" == self.battle.opponent.active.item

    def test_does_not_set_can_have_choice_item_to_false_if_the_same_move_is_used_when_the_pkmn_has_an_unknown_item(
        self,
    ):
        self.battle.opponent.active.can_have_choice_item = True
        split_msg = ["", "move", "p2a: Caterpie", "Tackle"]
        self.battle.opponent.last_used_move = LastUsedMove("caterpie", "tackle", 0)

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert self.battle.opponent.active.can_have_choice_item

    def test_sets_can_have_choice_item_to_false_even_if_item_is_known(self):
        # if the item is known - this flag doesn't matter anyways
        self.battle.opponent.active.can_have_choice_item = True
        self.battle.opponent.active.item = "leftovers"
        split_msg = ["", "move", "p2a: Caterpie", "String Shot"]
        self.battle.opponent.last_used_move = LastUsedMove("caterpie", "tackle", 0)

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        assert not self.battle.opponent.active.can_have_choice_item

    def test_wish_sets_battler_wish(self):
        split_msg = ["", "move", "p1a: Clefable", "Wish", "p1a: Clefable"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        expected_wish = (2, self.battle.user.active.max_hp / 2)

        assert expected_wish == self.battle.user.wish

    def test_failed_wish_does_not_set_wish(self):
        self.battle.user.wish = (1, 100)
        split_msg = ["", "move", "p1a: Clefable", "Wish", "", "[still]"]

        move(self.battle, parse_as(protocol_messages.Move, split_msg))

        expected_wish = (1, 100)

        assert expected_wish == self.battle.user.wish

    def test_activating_partially_trapped_gen1(self):
        self.battle.generation = "gen1"
        split_msg = [
            "",
            "move",
            "p1a: Caterpie",
            "Wrap",
            "p2a: Weedle",
        ]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        assert (
            1
            == self.battle.opponent.active.volatile_status_durations[
                constants.PARTIALLY_TRAPPED
            ]
        )

    def test_does_not_activate_partiallytrapped_on_miss(self):
        self.battle.generation = "gen1"
        split_msg = [
            "",
            "move",
            "p1a: Caterpie",
            "Wrap",
            "p2a: Weedle",
            "[miss]",
        ]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        assert (
            0
            == self.battle.opponent.active.volatile_status_durations[
                constants.PARTIALLY_TRAPPED
            ]
        )

    def test_removes_existing_partiallytrapped_volatile_after_successfully_using_a_move(
        self,
    ):
        self.battle.generation = "gen1"
        self.battle.opponent.active.volatile_statuses = [
            constants.PARTIALLY_TRAPPED,
        ]
        self.battle.opponent.active.volatile_status_durations[
            constants.PARTIALLY_TRAPPED
        ] = 2
        split_msg = [
            "",
            "move",
            "p2a: Caterpie",
            "Tackle",
            "p1a: Weedle",
        ]
        move(self.battle, parse_as(protocol_messages.Move, split_msg))
        assert (
            constants.PARTIALLY_TRAPPED
            not in self.battle.opponent.active.volatile_statuses
        )
        assert (
            0
            == self.battle.opponent.active.volatile_status_durations[
                constants.PARTIALLY_TRAPPED
            ]
        )

    def test_opponent_status_z_move_reveals_and_decrements_the_base_move(self):
        move(
            self.battle,
            parse_lines(
                ["|move|p2a: Caterpie|Z-Hold Hands|null|[anim]Hold Hands|[notarget]"]
            )[0],
        )

        assert [Move("holdhands")] == self.battle.opponent.active.moves
        holdhands = self.battle.opponent.active.get_move("holdhands")
        assert holdhands.max_pp - 1 == holdhands.current_pp
        assert "holdhands" == self.battle.opponent.last_used_move.move

    def test_opponent_signature_z_move_reveals_the_base_move(self):
        self.battle.opponent.active = Pokemon("pikachu", 100)
        move(
            self.battle,
            parse_lines(["|move|p2a: Pikachu|Catastropika|p1a: Clefable|[zeffect]"])[0],
        )

        assert [Move("volttackle")] == self.battle.opponent.active.moves
        assert "volttackle" == self.battle.opponent.last_used_move.move

    def test_opponent_damaging_z_move_does_not_reveal_a_move(self):
        move(
            self.battle,
            parse_lines(
                ["|move|p2a: Caterpie|Inferno Overdrive|p1a: Clefable|[zeffect]"]
            )[0],
        )

        assert [] == self.battle.opponent.active.moves
        assert set() == self.battle.opponent.active.moves_used_since_switch_in
        assert constants.DO_NOTHING_MOVE == self.battle.opponent.last_used_move.move

    def test_opponent_damaging_z_move_does_not_rule_out_choice_item_from_last_move(
        self,
    ):
        self.battle.opponent.last_used_move = LastUsedMove("caterpie", "tackle", 0)
        move(
            self.battle,
            parse_lines(
                ["|move|p2a: Caterpie|Inferno Overdrive|p1a: Clefable|[zeffect]"]
            )[0],
        )

        assert self.battle.opponent.active.can_have_choice_item

    def test_damaging_move_called_by_opponent_z_sleep_talk_does_not_reveal_a_move(
        self,
    ):
        move(
            self.battle,
            parse_lines(
                [
                    "|move|p2a: Caterpie|Inferno Overdrive|p1a: Clefable|[from]move: Sleep Talk"
                ]
            )[0],
        )

        assert [] == self.battle.opponent.active.moves

    def test_bot_damaging_z_move_uses_the_selected_move(self):
        self.battle.user.last_selected_move = LastUsedMove("clefable", "moonblast", 0)
        move(
            self.battle,
            parse_lines(["|move|p1a: Clefable|Twinkle Tackle|p2a: Caterpie|[zeffect]"])[
                0
            ],
        )

        assert [Move("moonblast")] == self.battle.user.active.moves
        assert "moonblast" == self.battle.user.last_used_move.move


class TestTrickRoom:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

    def test_starts_trickroom_properly(self):
        split_msg = [
            "",
            "-fieldstart",
            "move: Trick Room",
            "p1a: Bronzong",
        ]

        fieldstart(self.battle, parse_as(protocol_messages.FieldStart, split_msg))

        assert True is self.battle.trick_room
        assert 5 == self.battle.trick_room_turns_remaining

    def test_removes_trickroom_properly(self):
        split_msg = [
            "",
            "-fieldend",
            "move: Trick Room",
        ]

        fieldend(self.battle, parse_as(protocol_messages.FieldEnd, split_msg))

        assert False is self.battle.trick_room
        assert 0 == self.battle.trick_room_turns_remaining


class TestWeather:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.user_active = Pokemon("caterpie", 100)
        self.battle.user.active = self.user_active

    def test_starts_weather_properly(self):
        split_msg = [
            "",
            "-weather",
            "RainDance",
            "[from] ability: Drizzle",
            "[of] p2a: Caterpie",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "raindance" == self.battle.weather
        assert "opponent:caterpie" == self.battle.weather_source

    @pytest.mark.parametrize(
        "weather_message,ability,expected_weather",
        [
            ("DesolateLand", "Desolate Land", constants.Weather.DESOLATE_LAND),
            ("PrimordialSea", "Primordial Sea", constants.Weather.HEAVY_RAIN),
            ("DeltaStream", "Delta Stream", constants.Weather.DELTA_STREAM),
        ],
    )
    def test_primal_weather_lasts_until_its_source_leaves(
        self, weather_message, ability, expected_weather
    ):
        split_msg = [
            "",
            "-weather",
            weather_message,
            "[from] ability: {}".format(ability),
            "[of] p2a: Caterpie",
        ]
        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert expected_weather == self.battle.weather
        assert -1 == self.battle.weather_turns_remaining
        assert normalize_name(ability) == self.battle.opponent.active.ability

        for _ in range(8):
            upkeep_msg = ["", "-weather", weather_message, "[upkeep]"]
            weather(self.battle, parse_as(protocol_messages.Weather, upkeep_msg))

        assert expected_weather == self.battle.weather
        assert -1 == self.battle.weather_turns_remaining

    def test_weather_source_is_not_confused_by_nickname_containing_side_id(self):
        split_msg = [
            "",
            "-weather",
            "RainDance",
            "[from] ability: Drizzle",
            "[of] p1a: p2",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "user:caterpie" == self.battle.weather_source
        assert "drizzle" == self.battle.user.active.ability
        assert self.battle.opponent.active.ability != "drizzle"

    def test_sets_weather_turns_remaining_from_ability_gen4(self):
        self.battle.generation = "gen4"
        split_msg = [
            "",
            "-weather",
            "RainDance",
            "[from] ability: Drizzle",
            "[of] p2a: Caterpie",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "raindance" == self.battle.weather
        assert -1 == self.battle.weather_turns_remaining
        assert "opponent:caterpie" == self.battle.weather_source

    def test_sets_weather_turns_remaining_from_ability_gen6(self):
        self.battle.generation = "gen6"
        split_msg = [
            "",
            "-weather",
            "RainDance",
            "[from] ability: Drizzle",
            "[of] p2a: Caterpie",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "raindance" == self.battle.weather
        assert 5 == self.battle.weather_turns_remaining
        assert "opponent:caterpie" == self.battle.weather_source

    def test_sets_weather_turns_remaining_from_user_ability(self):
        self.battle.generation = "gen6"
        split_msg = [
            "",
            "-weather",
            "RainDance",
            "[from] ability: Drizzle",
            "[of] p1a: Weedle",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "raindance" == self.battle.weather
        assert 5 == self.battle.weather_turns_remaining
        assert "user:caterpie" == self.battle.weather_source

    def test_sets_rain_to_8_turns_from_ability_gen6_with_extension_item(self):
        self.battle.generation = "gen6"
        self.battle.opponent.active.item = "damprock"
        split_msg = [
            "",
            "-weather",
            "RainDance",
            "[from] ability: Drizzle",
            "[of] p2a: Caterpie",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "raindance" == self.battle.weather
        assert 8 == self.battle.weather_turns_remaining
        assert "opponent:caterpie" == self.battle.weather_source

    def test_sets_sun_to_8_turns_from_ability_gen6_with_extension_item(self):
        self.battle.generation = "gen6"
        self.battle.opponent.active.item = "heatrock"
        split_msg = [
            "",
            "-weather",
            "SunnyDay",
            "[from] ability: Drought",
            "[of] p2a: Caterpie",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "sunnyday" == self.battle.weather
        assert 8 == self.battle.weather_turns_remaining
        assert "opponent:caterpie" == self.battle.weather_source

    def test_sets_sand_to_8_turns_from_ability_gen6_with_extension_item(self):
        self.battle.generation = "gen6"
        self.battle.opponent.active.item = "smoothrock"
        split_msg = [
            "",
            "-weather",
            "SandStorm",
            "[from] ability: Sand Stream",
            "[of] p2a: Caterpie",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "sandstorm" == self.battle.weather
        assert 8 == self.battle.weather_turns_remaining
        assert "opponent:caterpie" == self.battle.weather_source

    def test_sets_hail_to_8_turns_from_ability_gen6_with_extension_item(self):
        self.battle.generation = "gen6"
        self.battle.opponent.active.item = "icyrock"
        split_msg = [
            "",
            "-weather",
            "Hail",
            "[from] ability: Snow Warning",
            "[of] p2a: Caterpie",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "hail" == self.battle.weather
        assert "opponent:caterpie" == self.battle.weather_source
        assert 8 == self.battle.weather_turns_remaining

    def test_sets_weather_turns_remaining_from_move_gen4(self):
        self.battle.generation = "gen4"
        split_msg = [
            "",
            "-weather",
            "RainDance",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "raindance" == self.battle.weather
        assert 5 == self.battle.weather_turns_remaining

    def test_decrements_weather(self):
        self.battle.generation = "gen4"
        self.battle.weather = constants.Weather.RAIN
        self.battle.weather_turns_remaining = 5
        split_msg = [
            "",
            "-weather",
            "RainDance",
            "[upkeep]",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "raindance" == self.battle.weather
        assert 4 == self.battle.weather_turns_remaining

    def test_does_not_decrement_weather_if_set_to_negative_1(self):
        self.battle.generation = "gen4"
        self.battle.weather = constants.Weather.RAIN
        self.battle.weather_turns_remaining = -1
        split_msg = [
            "",
            "-weather",
            "RainDance",
            "[upkeep]",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "raindance" == self.battle.weather
        assert -1 == self.battle.weather_turns_remaining

    def test_sets_weather_to_3_when_expecting_0_and_sets_appropriate_extension_item(
        self,
    ):
        self.battle.generation = "gen6"
        self.battle.weather = constants.Weather.RAIN
        self.battle.weather_source = "opponent:caterpie"
        self.battle.opponent.active.item = constants.UNKNOWN_ITEM
        self.battle.weather_turns_remaining = 1
        split_msg = [
            "",
            "-weather",
            "RainDance",
            "[upkeep]",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "damprock" == self.battle.opponent.active.item
        assert "raindance" == self.battle.weather
        assert 3 == self.battle.weather_turns_remaining

    def test_sets_sun_to_3_when_expecting_0_and_sets_appropriate_extension_item(
        self,
    ):
        self.battle.generation = "gen6"
        self.battle.weather = constants.Weather.SUN
        self.battle.weather_source = "opponent:caterpie"
        self.battle.opponent.active.item = constants.UNKNOWN_ITEM
        self.battle.weather_turns_remaining = 1
        split_msg = [
            "",
            "-weather",
            "SunnyDay",
            "[upkeep]",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "heatrock" == self.battle.opponent.active.item
        assert "sunnyday" == self.battle.weather
        assert 3 == self.battle.weather_turns_remaining

    def test_sets_weather_ability_on_opponent_when_it_is_present(self):
        split_msg = [
            "",
            "-weather",
            "RainDance",
            "[from] ability: Drizzle",
            "[of] p2a: Pelipper",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "drizzle" == self.battle.opponent.active.ability

    def test_sets_weather_ability_on_user_when_it_is_present(self):
        split_msg = [
            "",
            "-weather",
            "RainDance",
            "[from] ability: Drizzle",
            "[of] p1a: Pelipper",
        ]

        weather(self.battle, parse_as(protocol_messages.Weather, split_msg))

        assert "drizzle" == self.battle.user.active.ability


# |-setboost|p2a: Linoone|atk|6|[from] move: Belly Drum
class TestSetBoost:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

    def test_set_boost_to_6_from_bellydrum(self):
        split_msg = [
            "",
            "-setboost",
            "p2a: Linoone",
            "atk",
            "6",
            "[from] move: Belly Drum",
        ]
        setboost(self.battle, parse_as(protocol_messages.SetBoost, split_msg))

        expected_boosts = {constants.ATTACK: 6}

        assert expected_boosts == self.battle.opponent.active.boosts

    def test_set_boost_to_6_even_when_at_negative_from_bellydrum(self):
        self.battle.opponent.active.boosts[constants.ATTACK] = -3
        split_msg = [
            "",
            "-setboost",
            "p2a: Linoone",
            "atk",
            "6",
            "[from] move: Belly Drum",
        ]
        setboost(self.battle, parse_as(protocol_messages.SetBoost, split_msg))

        expected_boosts = {constants.ATTACK: 6}

        assert expected_boosts == self.battle.opponent.active.boosts


class TestBoostAndUnboost:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

    def test_opponent_boost_properly_updates_opponent_pokemons_boosts(self):
        split_msg = ["", "-boost", "p2a: Weedle", "atk", "1"]
        boost(self.battle, parse_as(protocol_messages.Boost, split_msg))

        expected_boosts = {constants.ATTACK: 1}

        assert expected_boosts == self.battle.opponent.active.boosts

    def test_unboost_works_properly_on_opponent(self):
        split_msg = ["", "-unboost", "p2a: Weedle", "atk", "1"]
        unboost(self.battle, parse_as(protocol_messages.Unboost, split_msg))

        expected_boosts = {constants.ATTACK: -1}

        assert expected_boosts == self.battle.opponent.active.boosts

    def test_unboost_does_not_lower_below_negative_6(self):
        self.battle.opponent.active.boosts[constants.ATTACK] = -6
        split_msg = ["", "-unboost", "p2a: Weedle", "atk", "2"]
        unboost(self.battle, parse_as(protocol_messages.Unboost, split_msg))

        expected_boosts = {constants.ATTACK: -6}

        assert expected_boosts == dict(self.battle.opponent.active.boosts)

    def test_unboost_lowers_one_when_it_hits_the_limit(self):
        self.battle.opponent.active.boosts[constants.ATTACK] = -5
        split_msg = ["", "-unboost", "p2a: Weedle", "atk", "2"]
        unboost(self.battle, parse_as(protocol_messages.Unboost, split_msg))

        expected_boosts = {constants.ATTACK: -6}

        assert expected_boosts == dict(self.battle.opponent.active.boosts)

    def test_boost_does_not_lower_below_negative_6(self):
        self.battle.opponent.active.boosts[constants.ATTACK] = 6
        split_msg = ["", "-boost", "p2a: Weedle", "atk", "2"]
        boost(self.battle, parse_as(protocol_messages.Boost, split_msg))

        expected_boosts = {constants.ATTACK: 6}

        assert expected_boosts == dict(self.battle.opponent.active.boosts)

    def test_boost_lowers_one_when_it_hits_the_limit(self):
        self.battle.opponent.active.boosts[constants.ATTACK] = 5
        split_msg = ["", "-boost", "p2a: Weedle", "atk", "2"]
        boost(self.battle, parse_as(protocol_messages.Boost, split_msg))

        expected_boosts = {constants.ATTACK: 6}

        assert expected_boosts == dict(self.battle.opponent.active.boosts)

    def test_unboost_works_properly_on_user(self):
        split_msg = ["", "-unboost", "p1a: Caterpie", "atk", "1"]
        unboost(self.battle, parse_as(protocol_messages.Unboost, split_msg))

        expected_boosts = {constants.ATTACK: -1}

        assert expected_boosts == self.battle.user.active.boosts

    def test_user_boosts_updates_properly(self):
        split_msg = ["", "-boost", "p1a: Caterpie", "atk", "1"]
        boost(self.battle, parse_as(protocol_messages.Boost, split_msg))

        expected_boosts = {constants.ATTACK: 1}

        assert expected_boosts == self.battle.user.active.boosts

    def test_multiple_boost_properly_updates(self):
        split_msg = ["", "-boost", "p2a: Weedle", "atk", "1"]
        boost(self.battle, parse_as(protocol_messages.Boost, split_msg))
        boost(self.battle, parse_as(protocol_messages.Boost, split_msg))

        expected_boosts = {constants.ATTACK: 2}

        assert expected_boosts == self.battle.opponent.active.boosts


class TestStatus:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.battle.opponent.active = Pokemon("caterpie", 100)
        self.battle.user.active = Pokemon("caterpie", 100)

    def test_sets_ability_when_status_comes_from_flamebody(self):
        split_msg = [
            "",
            "-status",
            "p1a: Caterpie",
            "brn",
            "[from] ability: Flame Body",
            "[of] p2a: Caterpie",
        ]
        status(self.battle, parse_as(protocol_messages.Status, split_msg))
        assert "flamebody" == self.battle.opponent.active.ability

    def test_sleep_from_ability_resets_sleep_turns(self):
        self.battle.user.active.sleep_turns = 2
        split_msg = [
            "",
            "-status",
            "p1a: Caterpie",
            "slp",
            "[from] ability: Effect Spore",
            "[of] p2a: Caterpie",
        ]
        status(self.battle, parse_as(protocol_messages.Status, split_msg))
        assert 0 == self.battle.user.active.sleep_turns
        assert "effectspore" == self.battle.opponent.active.ability

    def test_sets_ability_when_status_comes_from_effectspore(self):
        split_msg = [
            "",
            "-status",
            "p1a: Caterpie",
            "brn",
            "[from] ability: Effect Spore",
            "[of] p2a: Caterpie",
        ]
        status(self.battle, parse_as(protocol_messages.Status, split_msg))
        assert "effectspore" == self.battle.opponent.active.ability

    def test_opponents_active_pokemon_has_status_properly_set(self):
        split_msg = ["", "-status", "p2a: Caterpie", "brn"]
        status(self.battle, parse_as(protocol_messages.Status, split_msg))

        assert self.battle.opponent.active.status == constants.Status.BURN

    def test_getting_status_causes_lumberry_to_be_an_impossible_item(self):
        split_msg = ["", "-status", "p2a: Caterpie", "brn"]
        status(self.battle, parse_as(protocol_messages.Status, split_msg))

        assert "lumberry" in self.battle.opponent.active.impossible_items

    def test_rest_turns_set_to_3_on_rest(self):
        split_msg = ["", "-status", "p2a: Caterpie", "slp", "[from] move: Rest"]
        status(self.battle, parse_as(protocol_messages.Status, split_msg))

        assert self.battle.opponent.active.status == constants.Status.SLEEP
        assert self.battle.opponent.active.rest_turns == 3

    def test_rest_turns_at_0_and_sleep_turns_at_0_from_nonrest_sleep(self):
        split_msg = ["", "-status", "p2a: Caterpie", "slp", "[from] move: Sleep powder"]
        status(self.battle, parse_as(protocol_messages.Status, split_msg))

        assert self.battle.opponent.active.status == constants.Status.SLEEP
        assert self.battle.opponent.active.rest_turns == 0
        assert self.battle.opponent.active.sleep_turns == 0

    def test_bots_active_pokemon_has_status_properly_set(self):
        split_msg = ["", "-status", "p1a: Caterpie", "brn"]
        status(self.battle, parse_as(protocol_messages.Status, split_msg))

        assert self.battle.user.active.status == constants.Status.BURN

    def test_status_from_item_properly_sets_that_item(self):
        split_msg = ["", "-status", "p2a: Caterpie", "brn", "[from] item: Flame Orb"]
        status(self.battle, parse_as(protocol_messages.Status, split_msg))

        assert self.battle.opponent.active.item == "flameorb"


class TestCureStatus:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

        self.opponent_reserve = Pokemon("pikachu", 100)
        self.battle.opponent.reserve = [self.opponent_active, self.opponent_reserve]

        self.battle.user.active = Pokemon("weedle", 100)

    def test_curestatus_resets_toxic_count(self):
        self.battle.opponent.active.status = constants.Status.TOXIC
        self.battle.opponent.side_conditions[constants.TOXIC_COUNT] = 3
        split_msg = ["", "-curestatus", "p2: Caterpie", "tox", "[msg]"]
        curestatus(self.battle, parse_as(protocol_messages.CureStatus, split_msg))

        assert None is self.battle.opponent.active.status
        assert 0 == self.battle.opponent.side_conditions[constants.TOXIC_COUNT]

    def test_curestatus_works_on_active_pokemon(self):
        self.opponent_active.status = constants.Status.BURN
        split_msg = ["", "-curestatus", "p2: Caterpie", "brn", "[msg]"]
        curestatus(self.battle, parse_as(protocol_messages.CureStatus, split_msg))

        assert None is self.opponent_active.status

    def test_curestatus_works_on_active_pokemon_for_bot(self):
        self.battle.user.active.status = constants.Status.BURN
        split_msg = ["", "-curestatus", "p1: Weedle", "brn", "[msg]"]
        curestatus(self.battle, parse_as(protocol_messages.CureStatus, split_msg))

        assert None is self.battle.user.active.status

    def test_curestatus_works_on_reserve_pokemon(self):
        self.opponent_reserve.status = constants.Status.BURN
        split_msg = ["", "-curestatus", "p2: Pikachu", "brn", "[msg]"]
        curestatus(self.battle, parse_as(protocol_messages.CureStatus, split_msg))

        assert None is self.opponent_reserve.status

    def test_curestatus_works_on_nicknamed_reserve_pokemon(self):
        self.opponent_reserve.nickname = "Sparky"
        self.opponent_reserve.status = constants.Status.BURN
        self.opponent_active.status = constants.Status.BURN
        split_msg = ["", "-curestatus", "p2: Sparky", "brn", "[msg]"]
        curestatus(self.battle, parse_as(protocol_messages.CureStatus, split_msg))

        assert None is self.opponent_reserve.status
        assert constants.Status.BURN == self.opponent_active.status

    def test_curestatus_sets_sleep_and_rest_turns_to_0(self):
        self.opponent_reserve.status = constants.Status.SLEEP
        self.opponent_reserve.sleep_turns = 1
        self.opponent_reserve.rest_turns = 1
        split_msg = ["", "-curestatus", "p2: Pikachu", "slp", "[msg]"]
        curestatus(self.battle, parse_as(protocol_messages.CureStatus, split_msg))

        assert 0 == self.opponent_reserve.sleep_turns
        assert 0 == self.opponent_reserve.rest_turns


class TestStartFutureSight:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

    def test_sets_futuresight_on_side_that_used_the_move(self):
        split_msg = ["", "-start", "p2a: Caterpie", "Future Sight"]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert self.battle.opponent.future_sight == (3, "caterpie")

    def test_does_not_set_futuresight_as_a_volatilestatus(self):
        split_msg = ["", "-start", "p2a: Caterpie", "Future Sight"]
        self.battle.opponent.active.volatile_statuses = []
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert [] == self.battle.opponent.active.volatile_statuses


class TestSetItem:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

    @pytest.mark.parametrize(
        "thief_ident,victim_side,thief_side",
        [
            ("p1a: Weedle", "opponent", "user"),
            ("p2a: Caterpie", "user", "opponent"),
        ],
    )
    def test_magician_removes_the_item_from_the_pokemon_it_was_taken_from(
        self, thief_ident, victim_side, thief_side
    ):
        # |-item|p1a: Hoopa|Silk Scarf|[from] ability: Magician|[of] p2a: Ambipom
        victim_ident = "p2a: Caterpie" if victim_side == "opponent" else "p1a: Weedle"
        getattr(self.battle, victim_side).active.item = "silkscarf"
        getattr(self.battle, thief_side).active.item = None
        split_msg = [
            "",
            "-item",
            thief_ident,
            "Silk Scarf",
            "[from] ability: Magician",
            "[of] {}".format(victim_ident),
        ]
        set_item(self.battle, parse_as(protocol_messages.Item, split_msg))

        victim = getattr(self.battle, victim_side).active
        assert "silkscarf" == getattr(self.battle, thief_side).active.item
        assert victim.item is None
        assert "silkscarf" == victim.removed_item

    def test_frisk_does_not_remove_the_item_of_the_pokemon_it_reveals(self):
        self.battle.opponent.active.item = constants.UNKNOWN_ITEM
        split_msg = [
            "",
            "-item",
            "p2a: Caterpie",
            "Leftovers",
            "[from] ability: Frisk",
            "[of] p1a: Weedle",
        ]
        set_item(self.battle, parse_as(protocol_messages.Item, split_msg))

        assert "leftovers" == self.battle.opponent.active.item

    def test_gen5_frisk_from_opponent_sets_user_item(self):
        split_msg = [
            "",
            "-item",
            "",
            "Leftovers",
            "[from] ability: Frisk",
            "[of] p2a: Caterpie",
        ]
        set_item(self.battle, parse_as(protocol_messages.Item, split_msg))

        assert "leftovers" == self.battle.user.active.item
        assert "leftovers" != self.battle.opponent.active.item

    def test_gen5_frisk_from_user_sets_opponent_item(self):
        split_msg = [
            "",
            "-item",
            "",
            "Leftovers",
            "[from] ability: Frisk",
            "[of] p1a: Weedle",
        ]
        set_item(self.battle, parse_as(protocol_messages.Item, split_msg))

        assert "leftovers" == self.battle.opponent.active.item
        assert "leftovers" != self.battle.user.active.item

    def test_frisk_from_user_sets_opponent_item(self):
        split_msg = [
            "",
            "-item",
            "p2a: Caterpie",
            "Leftovers",
            "[from] ability: Frisk",
            "[of] p1a: Weedle",
        ]
        set_item(self.battle, parse_as(protocol_messages.Item, split_msg))

        assert "leftovers" == self.battle.opponent.active.item
        assert "leftovers" != self.battle.user.active.item

    def test_sets_remove_item_when_tricked(self):
        split_msg = ["", "-item", "p2a: Caterpie", "Leftovers", "[from] move: Trick"]
        self.battle.opponent.active.item = "choicescarf"
        set_item(self.battle, parse_as(protocol_messages.Item, split_msg))

        assert "leftovers" == self.battle.opponent.active.item
        assert "choicescarf" == self.battle.opponent.active.removed_item

    def test_does_not_set_removed_item_when_removed_item_already_exists(self):
        split_msg = ["", "-item", "p2a: Caterpie", "Choice Scarf", "[from] move: Trick"]
        self.battle.opponent.active.item = "leftovers"
        self.battle.opponent.active.removed_item = (
            "choicescarf"  # should not be overwritten with leftovers
        )
        set_item(self.battle, parse_as(protocol_messages.Item, split_msg))

        assert "choicescarf" == self.battle.opponent.active.item
        assert "choicescarf" == self.battle.opponent.active.removed_item

    def test_does_not_set_removed_item_if_unknown(self):
        split_msg = ["", "-item", "p2a: Caterpie", "Choice Scarf", "[from] move: Trick"]
        self.battle.opponent.active.item = constants.UNKNOWN_ITEM
        self.battle.opponent.active.removed_item = None
        set_item(self.battle, parse_as(protocol_messages.Item, split_msg))

        assert "choicescarf" == self.battle.opponent.active.item
        assert None is self.battle.opponent.active.removed_item

    def test_two_trick_protocol_messages_properly_sets_opponents_removed_item(self):
        split_msg_1 = ["", "-item", "p2a: Caterpie", "Leftovers", "[from] move: Trick"]
        split_msg_2 = ["", "-item", "p1a: Weedle", "Choice Specs", "[from] move: Trick"]
        self.battle.opponent.active.item = constants.UNKNOWN_ITEM
        self.battle.opponent.active.removed_item = None
        self.battle.user.active.item = "leftovers"
        self.battle.user.active.removed_item = None
        set_item(self.battle, parse_as(protocol_messages.Item, split_msg_1))
        set_item(self.battle, parse_as(protocol_messages.Item, split_msg_2))

        assert "leftovers" == self.battle.opponent.active.item
        assert "choicespecs" == self.battle.user.active.item

        assert "choicespecs" == self.battle.opponent.active.removed_item

    def test_two_trick_protocol_messages_does_not_overwrite_removed_item_for_opponent(
        self,
    ):
        # trick had already previously swapped items so removed_item is already set for the opponent
        split_msg_1 = [
            "",
            "-item",
            "p2a: Caterpie",
            "Choice Specs",
            "[from] move: Trick",
        ]
        split_msg_2 = ["", "-item", "p1a: Weedle", "Leftovers", "[from] move: Trick"]
        self.battle.opponent.active.item = "leftovers"
        self.battle.opponent.active.removed_item = "choicespecs"
        self.battle.user.active.item = "choicespecs"
        self.battle.user.active.removed_item = None
        set_item(self.battle, parse_as(protocol_messages.Item, split_msg_1))
        set_item(self.battle, parse_as(protocol_messages.Item, split_msg_2))

        assert "choicespecs" == self.battle.opponent.active.item
        assert "leftovers" == self.battle.user.active.item

        # unchanged because removed_item was already set
        assert "choicespecs" == self.battle.opponent.active.removed_item

    def test_receiving_an_item_after_being_knocked_off_clears_knocked_off(self):
        self.battle.user.active.item = "choiceband"
        remove_item(
            self.battle,
            parse_as(
                protocol_messages.EndItem,
                [
                    "",
                    "-enditem",
                    "p1a: Weedle",
                    "Choice Band",
                    "[from] move: Knock Off",
                    "[of] p2a: Caterpie",
                ],
            ),
        )
        set_item(
            self.battle,
            parse_as(
                protocol_messages.Item,
                ["", "-item", "p1a: Weedle", "Sitrus Berry", "[from] move: Trick"],
            ),
        )

        assert "sitrusberry" == self.battle.user.active.item
        assert not self.battle.user.active.knocked_off


class TestStartVolatileStatus:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

    def test_sets_slowstart_duration_when_slowstart_activates(self):
        split_msg = ["", "-start", "p2a: Caterpie", "Slow Start"]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert (
            5
            == self.battle.opponent.active.volatile_status_durations[
                constants.SLOW_START
            ]
        )

    def test_volatile_status_is_set_on_opponent_pokemon(self):
        split_msg = ["", "-start", "p2a: Caterpie", "Encore"]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        expected_volatile_statuese = ["encore"]

        assert (
            expected_volatile_statuese == self.battle.opponent.active.volatile_statuses
        )

    def test_substitute_gets_substitute_hit_flag_set_to_false(self):
        self.battle.user.active.max_hp = 100
        self.battle.user.active.hp = 100

        self.battle.opponent.active.hp = 100
        self.battle.user.active.hp = 100

        messages = [
            "|move|p2a: Pikachu|Substitute|p2a: Pikachu",
            "|-start|p2a: Pikachu|Substitute",
            "|-damage|p2a: Pikachu|75/100",  # damage from sub should not be caught
        ]

        split_msg = messages[1].split("|")

        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))
        assert not self.battle.opponent.active.substitute_hit

    def test_substitute_gets_shed_tailing_flag_set_to_true(self):
        self.battle.user.active.max_hp = 100
        self.battle.user.active.hp = 100

        self.battle.opponent.active.hp = 100
        self.battle.user.active.hp = 100

        messages = [
            "|move|p1a: Cyclizar|Shed Tail|p1a: Cyclizar",
            "|-start|p1a: Cyclizar|Substitute|[from] move: Shed Tail",
            "|-damage|p1a: Cyclizar|50/100",  # damage from sub should not be caught
        ]

        split_msg = messages[1].split("|")

        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))
        assert self.battle.user.shed_tailing

    def test_flashfire_sets_ability_on_opponent(self):
        split_msg = ["", "-start", "p2a: Caterpie", "ability: Flash Fire"]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert "flashfire" == self.battle.opponent.active.ability

    def test_flashfire_sets_ability_on_bot(self):
        split_msg = ["", "-start", "p1a: Caterpie", "ability: Flash Fire"]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert "flashfire" == self.battle.user.active.ability

    def test_volatile_status_is_set_on_user_pokemon(self):
        split_msg = ["", "-start", "p1a: Weedle", "Encore"]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        expected_volatile_statuese = ["encore"]

        assert expected_volatile_statuese == self.battle.user.active.volatile_statuses

    def test_adds_volatile_status_from_move_string(self):
        split_msg = ["", "-start", "p1a: Weedle", "move: Taunt"]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        expected_volatile_statuese = ["taunt"]

        assert expected_volatile_statuese == self.battle.user.active.volatile_statuses

    def test_does_not_add_the_same_volatile_status_twice(self):
        self.battle.opponent.active.volatile_statuses = ["encore"]
        split_msg = ["", "-start", "p2a: Caterpie", "Encore"]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        expected_volatile_statuese = ["encore"]

        assert (
            expected_volatile_statuese == self.battle.opponent.active.volatile_statuses
        )

    def test_doubles_hp_when_dynamax_starts_for_opponent(self):
        split_msg = ["", "-start", "p2a: Caterpie", "Dynamax"]
        hp, maxhp = self.battle.opponent.active.hp, self.battle.opponent.active.max_hp
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert hp * 2 == self.battle.opponent.active.hp
        assert maxhp * 2 == self.battle.opponent.active.max_hp

    def test_doubles_hp_when_dynamax_starts_for_bot(self):
        split_msg = ["", "-start", "p1a: Caterpie", "Dynamax"]
        hp, maxhp = self.battle.user.active.hp, self.battle.user.active.max_hp
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert hp * 2 == self.battle.user.active.hp
        assert maxhp * 2 == self.battle.user.active.max_hp

    def test_terastallize(self):
        split_msg = ["", "-terastallize", "p2a: Caterpie", "Fire"]
        terastallize(self.battle, parse_as(protocol_messages.Terastallize, split_msg))

        assert self.battle.opponent.active.terastallized

    def test_terastallize_sets_tera_type(self):
        split_msg = ["", "-terastallize", "p2a: Caterpie", "Fire"]
        terastallize(self.battle, parse_as(protocol_messages.Terastallize, split_msg))

        assert "fire" == self.battle.opponent.active.tera_type

    def test_sets_ability(self):
        # |-start|p1a: Cinderace|typechange|Fighting|[from] ability: Libero
        split_msg = [
            "",
            "-start",
            "p2a: Cinderace",
            "typechange",
            "Fighting",
            "[from] ability: Libero",
        ]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert "libero" == self.battle.opponent.active.ability

    def test_typechange_starts_volatilestatus(self):
        # |-start|p1a: Cinderace|typechange|Fighting|[from] ability: Libero
        split_msg = [
            "",
            "-start",
            "p2a: Cinderace",
            "typechange",
            "Fighting",
            "[from] ability: Libero",
        ]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert constants.TYPECHANGE in self.battle.opponent.active.volatile_statuses

    def test_getting_confused_makes_lumberry_impossible(self):
        split_msg = [
            "",
            "-start",
            "p2a: Cinderace",
            "Confusion",
        ]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert "lumberry" in self.battle.opponent.active.impossible_items

    def test_getting_confused_from_fatigue_removes_lockedmove(self):
        self.battle.opponent.active.volatile_statuses.append("lockedmove")
        self.battle.opponent.active.volatile_status_durations[constants.LOCKED_MOVE] = 1
        split_msg = ["", "-start", "p2a: Cinderace", "Confusion", "[fatigue]"]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert (
            constants.LOCKED_MOVE not in self.battle.opponent.active.volatile_statuses
        )
        assert (
            0
            == self.battle.opponent.active.volatile_status_durations[
                constants.LOCKED_MOVE
            ]
        )

    def test_typechange_changes_the_type_of_the_user(self):
        # |-start|p1a: Cinderace|typechange|Fighting|[from] ability: Libero
        split_msg = [
            "",
            "-start",
            "p2a: Cinderace",
            "typechange",
            "Fighting",
            "[from] ability: Libero",
        ]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert ["fighting"] == self.battle.opponent.active.types

    def test_typechange_shown_for_bots_disguised_zoroark_is_ignored(self):
        # PS shows the disguise's types at the end of the turn
        self.battle.user.active = Pokemon("zoroark", 83)
        self.battle.user.active.nickname = "Zoroark"
        split_msg = ["", "-start", "p1a: Dunsparce", "typechange", "Ground", "[silent]"]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert ["dark"] == self.battle.user.active.types
        assert constants.TYPECHANGE not in self.battle.user.active.volatile_statuses

    def test_typechange_on_a_terastallized_pokemon_is_ignored(self):
        # PS fails to set the types but double shock still sends the message
        self.battle.opponent.active = Pokemon("pawmot", 80)
        self.battle.opponent.active.terastallized = True
        self.battle.opponent.active.tera_type = "electric"
        split_msg = [
            "",
            "-start",
            "p2a: Pawmot",
            "typechange",
            "Electric",
            "[from] move: Double Shock",
        ]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert ["electric", "fighting"] == self.battle.opponent.active.types
        assert constants.TYPECHANGE not in self.battle.opponent.active.volatile_statuses

    def test_typechange_for_bots_own_pokemon_is_applied(self):
        self.battle.user.active = Pokemon("cinderace", 100)
        self.battle.user.active.nickname = "Cinderace"
        split_msg = [
            "",
            "-start",
            "p1a: Cinderace",
            "typechange",
            "Fighting",
            "[from] ability: Libero",
        ]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert ["fighting"] == self.battle.user.active.types

    def test_typechange_works_with_reflect_type(self):
        # |-start|p1a: Starmie|typechange|[from] move: Reflect Type|[of] p2a: Dragapult
        self.battle.user.active = Pokemon("dragapult", 100)
        split_msg = [
            "",
            "-start",
            "p2a: Starmie",
            "typechange",
            "[from] move: Reflect Type",
            "[of] p1a: Dragapult",
        ]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert ["dragon", "ghost"] == self.battle.opponent.active.types

    def test_typechange_with_reflect_type_on_a_nicknamed_pokemon(self):
        self.battle.user.active = Pokemon("dragapult", 100)
        split_msg = [
            "",
            "-start",
            "p2a: Starmie",
            "typechange",
            "[from] move: Reflect Type",
            "[of] p1a: Ghost Jet",
        ]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert ["dragon", "ghost"] == self.battle.opponent.active.types

    def test_typechange_from_multiple_types(self):
        # |-start|p2a: Moltres|typechange|???/Flying|[from] move: Burn Up
        split_msg = [
            "",
            "-start",
            "p2a: Moltres",
            "typechange",
            "???/Flying",
            "[from] move: Burn Up",
        ]
        start_volatile_status(self.battle, parse_as(protocol_messages.Start, split_msg))

        assert ["???", "flying"] == self.battle.opponent.active.types


class TestEndVolatileStatus:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

    def test_removes_partiallytrapped(self):
        self.battle.opponent.active.volatile_statuses = [constants.PARTIALLY_TRAPPED]
        split_msg = ["", "-end", "p2a: Caterpie", "whirlpool", "[partiallytrapped]"]
        end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        assert [] == self.battle.opponent.active.volatile_statuses

    def test_futuresight_end_does_not_warn_about_missing_volatile(self, caplog):
        self.battle.user.future_sight = (1, "weedle")
        split_msg = ["", "-end", "p2a: Caterpie", "move: Future Sight"]
        with caplog.at_level(logging.WARNING):
            end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        assert "does not have the volatile status" not in caplog.text
        assert [] == self.battle.opponent.active.volatile_statuses
        # the counter is decremented by `upkeep`, not by the `-end`
        assert (1, "weedle") == self.battle.user.future_sight

    def test_illusion_end_does_not_warn_about_missing_volatile(self, caplog):
        self.battle.opponent.active = Pokemon("zoroark", 84)
        split_msg = ["", "-end", "p2a: Zoroark", "Illusion"]
        with caplog.at_level(logging.WARNING):
            end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        assert "does not have the volatile status" not in caplog.text
        assert [] == self.battle.opponent.active.volatile_statuses

    def test_removes_partiallytrapped_silent(self):
        self.battle.opponent.active.volatile_statuses = [constants.PARTIALLY_TRAPPED]
        split_msg = [
            "",
            "-end",
            "p2a: Caterpie",
            "whirlpool",
            "[partiallytrapped]",
            "[silent]",
        ]
        end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        assert [] == self.battle.opponent.active.volatile_statuses

    def test_removes_slowstart_volatile_duration(self):
        self.battle.opponent.active.volatile_statuses = ["slowstart"]
        self.battle.opponent.active.volatile_status_durations[constants.SLOW_START] = 1
        split_msg = [
            "",
            "-end",
            "p2a: Caterpie",
            "Slow Start",
            "[silent]",
        ]
        end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        assert [] == self.battle.opponent.active.volatile_statuses
        assert (
            0
            == self.battle.opponent.active.volatile_status_durations[
                constants.SLOW_START
            ]
        )

    def test_removes_taunt_volatile_duration(self):
        self.battle.opponent.active.volatile_statuses = ["taunt"]
        self.battle.opponent.active.volatile_status_durations[constants.TAUNT] = 1
        split_msg = [
            "",
            "-end",
            "p2a: Caterpie",
            "Taunt",
            "[silent]",
        ]
        end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        assert [] == self.battle.opponent.active.volatile_statuses
        assert (
            0 == self.battle.opponent.active.volatile_status_durations[constants.TAUNT]
        )

    def test_removes_yawn_volatile_duration(self):
        self.battle.opponent.active.volatile_statuses = ["yawn"]
        self.battle.opponent.active.volatile_status_durations[constants.YAWN] = 1
        split_msg = [
            "",
            "-end",
            "p2a: Caterpie",
            "Yawn",
            "[silent]",
        ]
        end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        assert [] == self.battle.opponent.active.volatile_statuses
        assert (
            0 == self.battle.opponent.active.volatile_status_durations[constants.YAWN]
        )

    def test_removes_volatile_status_from_opponent(self):
        self.battle.opponent.active.volatile_statuses = ["encore"]
        split_msg = ["", "-end", "p2a: Caterpie", "Encore"]
        end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        expected_volatile_statuses = []

        assert (
            expected_volatile_statuses == self.battle.opponent.active.volatile_statuses
        )

    def test_removes_protosynthesisspa_when_protocol_says_protosynthesis(self):
        self.battle.opponent.active.volatile_statuses = ["protosynthesisspa"]
        split_msg = ["", "-end", "p2a: Caterpie", "Protosynthesis"]
        end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        expected_volatile_statuses = []

        assert (
            expected_volatile_statuses == self.battle.opponent.active.volatile_statuses
        )

    def test_removes_quarkdriveatk_when_protocol_says_quark_drive(self):
        self.battle.opponent.active.volatile_statuses = ["quarkdriveatk"]
        split_msg = ["", "-end", "p2a: Caterpie", "Quark Drive"]
        end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        expected_volatile_statuses = []

        assert (
            expected_volatile_statuses == self.battle.opponent.active.volatile_statuses
        )

    def test_removes_volatile_status_from_user(self):
        self.battle.user.active.volatile_statuses = ["encore"]
        split_msg = ["", "-end", "p1a: Weedle", "Encore"]
        end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        expected_volatile_statuses = []

        assert expected_volatile_statuses == self.battle.user.active.volatile_statuses

    def test_halves_opponent_hp_when_dynamax_ends(self):
        self.battle.opponent.active.volatile_statuses = ["dynamax"]
        hp, maxhp = self.battle.opponent.active.hp, self.battle.opponent.active.max_hp
        split_msg = ["", "-end", "p2a: Weedle", "Dynamax"]
        end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        assert hp / 2 == self.battle.opponent.active.hp
        assert maxhp / 2 == self.battle.opponent.active.max_hp

    def test_halves_bots_hp_when_dynamax_ends(self):
        self.battle.user.active.volatile_statuses = ["dynamax"]
        hp, maxhp = self.battle.user.active.hp, self.battle.user.active.max_hp
        split_msg = ["", "-end", "p1a: Weedle", "Dynamax"]
        end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))

        assert hp / 2 == self.battle.user.active.hp
        assert maxhp / 2 == self.battle.user.active.max_hp

    def test_ending_substitute_sets_substitute_hit_to_false(self):
        self.battle.opponent.active.substitute_hit = True

        split_msg = ["", "-end", "p2a: Weedle", "Substitute"]
        end_volatile_status(self.battle, parse_as(protocol_messages.End, split_msg))
        assert not self.battle.opponent.active.substitute_hit


class TestUpdateAbility:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

    def test_sets_as_one_spectrier(self):
        self.battle.opponent.active.name = "calyrexshadow"
        split_msg = ["", "-ability", "p2a: Calyrex", "As One"]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg))
        assert "asonespectrier" == self.battle.opponent.active.ability

    def test_sets_as_one_glastrier(self):
        self.battle.opponent.active.name = "calyrexice"
        split_msg = ["", "-ability", "p2a: Calyrex", "As One"]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg))
        assert "asoneglastrier" == self.battle.opponent.active.ability

    def test_does_not_update_asoneglastrier_to_unnerve(self):
        self.battle.opponent.active.name = "calyrexice"
        split_msg = ["", "-ability", "p2a: Calyrex", "As One"]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg))
        split_msg = ["", "-ability", "p2a: Calyrex", "Unnerve"]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg))
        assert "asoneglastrier" == self.battle.opponent.active.ability

    def test_does_not_update_asonespectrier_to_unnerve(self):
        self.battle.opponent.active.name = "calyrexshadow"
        split_msg = ["", "-ability", "p2a: Calyrex", "As One"]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg))
        split_msg = ["", "-ability", "p2a: Calyrex", "Unnerve"]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg))
        assert "asonespectrier" == self.battle.opponent.active.ability

    def test_alternate_set_trace_ability(self):
        # |-ability|p2a: Porygon2|Levitate|Trace|[from] ability: Trace|[of] p1a: Claydol
        self.battle.generation = "gen3"
        self.battle.user.active.ability = "levitate"
        self.battle.opponent.active.ability = None
        split_msg = [
            "",
            "-ability",
            "p2a: Caterpie",
            "Levitate",
            "Trace",
            "[from] ability: Trace",
            "[of] p1a: Caterpie",
        ]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg))
        assert "levitate" == self.battle.opponent.active.ability
        assert "trace" == self.battle.opponent.active.original_ability

    def test_trace_sets_the_traced_pokemons_ability(self):
        self.battle.user.active.ability = None
        split_msg = [
            "",
            "-ability",
            "p2a: Caterpie",
            "Levitate",
            "Trace",
            "[from] ability: Trace",
            "[of] p1a: Weedle",
        ]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg))

        assert "levitate" == self.battle.opponent.active.ability
        assert "trace" == self.battle.opponent.active.original_ability
        assert "levitate" == self.battle.user.active.ability

    def test_wandering_spirit_does_not_set_ability_of_the_other_pokemon(self):
        self.battle.user.active.ability = None
        split_msg = [
            "",
            "-ability",
            "p2a: Caterpie",
            "Wandering Spirit",
            "Intimidate",
            "[from] ability: Wandering Spirit",
            "[of] p1a: Weedle",
        ]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg))

        assert "wanderingspirit" == self.battle.opponent.active.ability
        assert "intimidate" == self.battle.opponent.active.original_ability
        assert self.battle.user.active.ability is None

    def test_sets_original_ability_from_trace(self):
        self.battle.user.active.ability = "intimidate"
        self.battle.opponent.active.ability = None

        split_msg = [
            "",
            "-ability",
            "p2a: Caterpie",
            "Intimidate",
            "Trace",
            "[from] ability: Trace",
            "[of] p1a: Caterpie",
        ]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg))

        assert "intimidate" == self.battle.opponent.active.ability
        assert "trace" == self.battle.opponent.active.original_ability

    def test_sets_original_ability_from_trace_with_intimidate(self):
        self.battle.user.active.ability = "intimidate"
        self.battle.opponent.active.ability = None

        # PS protocol sends 2 `-ability` messages here so just make sure everything is set properly
        split_msg_1 = ["", "-ability", "p2a: Caterpie", "Intimidate", "boost"]
        split_msg_2 = [
            "",
            "-ability",
            "p2a: Caterpie",
            "Intimidate",
            "Trace",
            "[from] ability: Trace",
            "[of] p1a: Caterpie",
        ]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg_1))
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg_2))

        assert "intimidate" == self.battle.opponent.active.ability
        assert "trace" == self.battle.opponent.active.original_ability

    def test_sets_original_ability_from_trace_with_intimidate_for_bot(self):
        self.battle.user.active.ability = "trace"
        self.battle.opponent.active.ability = None

        # PS protocol sends 2 `-ability` messages here so just make sure everything is set properly
        split_msg_1 = ["", "-ability", "p1a: Caterpie", "Intimidate", "boost"]
        split_msg_2 = [
            "",
            "-ability",
            "p1a: Caterpie",
            "Intimidate",
            "Trace",
            "[from] ability: Trace",
            "[of] p2a: Caterpie",
        ]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg_1))
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg_2))

        assert "intimidate" == self.battle.opponent.active.ability
        assert "trace" == self.battle.user.active.original_ability
        assert "intimidate" == self.battle.user.active.ability

    def test_update_ability_from_ability_string_properly_updates_ability(self):
        split_msg = ["", "-ability", "p2a: Caterpie", "Lightning Rod", "boost"]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg))

        expected_ability = "lightningrod"

        assert expected_ability == self.battle.opponent.active.ability

    def test_update_ability_from_ability_string_properly_updates_ability_for_bot(self):
        split_msg = ["", "-ability", "p1a: Caterpie", "Lightning Rod", "boost"]
        update_ability(self.battle, parse_as(protocol_messages.Ability, split_msg))

        expected_ability = "lightningrod"

        assert expected_ability == self.battle.user.active.ability


class TestSwapSideConditions:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

    def get_expected_empty_dict(self):
        # The defaultdict's start empty, but swapping them adds the values of 0 to them
        return {k: 0 for k in constants.COURT_CHANGE_SWAPS}

    def test_does_nothing_when_no_side_conditions_are_present(self):
        split_msg = ["", "-swapsideconditions"]
        swapsideconditions(
            self.battle, parse_as(protocol_messages.SwapSideConditions, split_msg)
        )

        expected_dict = self.get_expected_empty_dict()

        assert expected_dict == self.battle.user.side_conditions
        assert expected_dict == self.battle.opponent.side_conditions

    def test_swaps_one_layer_of_spikes(self):
        split_msg = ["", "-swapsideconditions"]

        self.battle.user.side_conditions[constants.SPIKES] = 1

        swapsideconditions(
            self.battle, parse_as(protocol_messages.SwapSideConditions, split_msg)
        )

        expected_user_side_conditions = self.get_expected_empty_dict()

        expected_opponent_side_conditions = self.get_expected_empty_dict()
        expected_opponent_side_conditions[constants.SPIKES] = 1

        assert expected_user_side_conditions == self.battle.user.side_conditions
        assert expected_opponent_side_conditions == self.battle.opponent.side_conditions

    def test_swaps_one_layer_of_spikes_with_two_layers_of_spikes(self):
        split_msg = ["", "-swapsideconditions"]

        self.battle.user.side_conditions[constants.SPIKES] = 2
        self.battle.opponent.side_conditions[constants.SPIKES] = 1

        swapsideconditions(
            self.battle, parse_as(protocol_messages.SwapSideConditions, split_msg)
        )

        expected_user_side_conditions = self.get_expected_empty_dict()
        expected_user_side_conditions[constants.SPIKES] = 1

        expected_opponent_side_conditions = self.get_expected_empty_dict()
        expected_opponent_side_conditions[constants.SPIKES] = 2

        assert expected_user_side_conditions == self.battle.user.side_conditions
        assert expected_opponent_side_conditions == self.battle.opponent.side_conditions

    def test_swaps_multiple_side_conditions_on_either_side(self):
        split_msg = ["", "-swapsideconditions"]

        self.battle.user.side_conditions[constants.SPIKES] = 2
        self.battle.user.side_conditions[constants.REFLECT] = 3
        self.battle.user.side_conditions[constants.TAILWIND] = 2

        self.battle.opponent.side_conditions[constants.SPIKES] = 1
        self.battle.opponent.side_conditions[constants.LIGHT_SCREEN] = 2

        swapsideconditions(
            self.battle, parse_as(protocol_messages.SwapSideConditions, split_msg)
        )

        expected_user_side_conditions = self.get_expected_empty_dict()
        expected_user_side_conditions[constants.SPIKES] = 1
        expected_user_side_conditions[constants.LIGHT_SCREEN] = 2

        expected_opponent_side_conditions = self.get_expected_empty_dict()
        expected_opponent_side_conditions[constants.SPIKES] = 2
        expected_opponent_side_conditions[constants.REFLECT] = 3
        expected_opponent_side_conditions[constants.TAILWIND] = 2

        assert expected_user_side_conditions == self.battle.user.side_conditions
        assert expected_opponent_side_conditions == self.battle.opponent.side_conditions


class TestIllusionEnd:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

    def test_zoroark_is_switched_in_pkmn(self):
        self.battle.opponent.active = Pokemon("meloetta", 100)
        self.battle.opponent.reserve = []
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L82, M"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert "zoroark" == self.battle.opponent.active.name

    def test_pkmn_disguised_as_gets_original_hp(self):
        self.battle.opponent.active = Pokemon("meloetta", 100)
        self.battle.opponent.active.max_hp = 100
        self.battle.opponent.active.hp = 100
        self.battle.opponent.active.remember_before_switch_in()
        self.battle.opponent.active.hp = 50
        self.battle.opponent.reserve = []
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L82, M"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert "meloetta" == self.battle.opponent.reserve[0].name
        assert 100 == self.battle.opponent.reserve[0].hp

    def test_pkmn_disguised_as_gets_original_status(self):
        self.battle.opponent.active = Pokemon("meloetta", 100)
        self.battle.opponent.active.remember_before_switch_in()
        self.battle.opponent.active.status = constants.Status.PARALYZED
        self.battle.opponent.reserve = []
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L82, M"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert "meloetta" == self.battle.opponent.reserve[0].name
        assert self.battle.opponent.reserve[0].status is None

    def test_wrongly_guessed_zoroark_forme_and_level_are_corrected(self):
        # zoroark-hisui was guessed from a move, but it was regular zoroark
        guessed = Pokemon("zoroarkhisui", 80)
        guessed.zoroark_disguised_as = "florgesorange"
        guessed.hp = guessed.max_hp / 2
        guessed.boosts[constants.SPECIAL_ATTACK] = 2
        guessed.add_move("focusblast")
        self.battle.opponent.active = guessed
        self.battle.opponent.reserve = []
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L83, M"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        expected = Pokemon("zoroark", 83)
        active = self.battle.opponent.active
        assert active is guessed
        assert "zoroark" == active.name
        assert 83 == active.level
        assert ["dark"] == active.types
        assert expected.max_hp == active.max_hp
        assert expected.max_hp / 2 == active.hp
        assert expected.stats == active.stats
        assert 2 == active.boosts[constants.SPECIAL_ATTACK]
        assert [Move("focusblast")] == active.moves
        assert active.zoroark_disguised_as is None

    def test_correctly_guessed_zoroark_is_unchanged(self):
        guessed = Pokemon("zoroark", 83)
        guessed.zoroark_disguised_as = "florgesorange"
        guessed.hp = 100
        self.battle.opponent.active = guessed
        self.battle.opponent.reserve = []
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L83, M"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert "zoroark" == self.battle.opponent.active.name
        assert 100 == self.battle.opponent.active.hp

    def test_terastallizing_while_disguised_moves_tera_to_zoroark(self):
        meloetta = Pokemon("meloetta", 100)
        meloetta.remember_before_switch_in()
        meloetta.terastallized = True
        meloetta.tera_type = "poison"
        self.battle.opponent.active = meloetta
        self.battle.opponent.reserve = []
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L82, M"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert self.battle.opponent.active.terastallized
        assert "poison" == self.battle.opponent.active.tera_type
        assert not meloetta.terastallized
        assert meloetta.tera_type is None

    def test_disguise_terastallized_before_switching_in_keeps_its_tera(self):
        meloetta = Pokemon("meloetta", 100)
        meloetta.terastallized = True
        meloetta.tera_type = "poison"
        meloetta.remember_before_switch_in()
        self.battle.opponent.active = meloetta
        self.battle.opponent.reserve = []
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L82, M"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert not self.battle.opponent.active.terastallized
        assert meloetta.terastallized
        assert "poison" == meloetta.tera_type

    def test_zoroark_disguising_as_pokemon_results_in_that_pkmn_in_reserve(
        self,
    ):
        """
        Weirdly worded test, but basically:

        If Zoroark was disguised as a previously unseen pkmn, that pkmn should be in the reserve
        Normally theres some fuckery around levels but PokemonShowdown has Illusion Level Mod
        """
        self.battle.opponent.active = Pokemon("meloetta", 100)
        self.battle.opponent.reserve = []
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L82, M"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert [Pokemon("meloetta", 100)] == self.battle.opponent.reserve

    def test_moves_used_while_disguised_are_associated_with_zoroark(
        self,
    ):
        """
        zoroark (disguised as meloetta) used focusblast and flamethrower since it switched in
        meloetta previously had hypervoice revealed
        zoroark previously had flamethrower and nastysplot revealed

        illusion ending in this scenario should apply focusblast to zoroark since that is the
        un-revealed zoroark move. meloetta should have focusblast and flamethrower removed
        """
        meloetta = Pokemon("meloetta", 100)
        meloetta.moves = [Move("hypervoice")]
        meloetta.remember_before_switch_in()
        meloetta.moves += [Move("focusblast"), Move("flamethrower")]
        meloetta.moves_used_since_switch_in = ["focusblast", "flamethrower"]
        zoroark = Pokemon("zoroark", 82)
        zoroark.moves = [
            Move("flamethrower"),
            Move("nastyplot"),
        ]
        self.battle.opponent.active = meloetta
        self.battle.opponent.reserve = [zoroark]
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L82, M"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert Pokemon("zoroark", 82) == self.battle.opponent.active
        assert [Pokemon("meloetta", 100)] == self.battle.opponent.reserve
        assert [Move("hypervoice")] == meloetta.moves
        assert [
            Move("flamethrower"),
            Move("nastyplot"),
            Move("focusblast"),
        ] == zoroark.moves

    def test_moves_used_while_disguised_are_associated_with_previously_nonexistent_zoroark(
        self,
    ):
        meloetta = Pokemon("meloetta", 100)
        meloetta.moves = [Move("hypervoice")]
        meloetta.remember_before_switch_in()
        meloetta.moves += [Move("focusblast"), Move("flamethrower")]
        meloetta.moves_used_since_switch_in = ["focusblast", "flamethrower"]
        self.battle.opponent.active = meloetta
        self.battle.opponent.reserve = []
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L82, M"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert Pokemon("zoroark", 82) == self.battle.opponent.active
        assert [Pokemon("meloetta", 100)] == self.battle.opponent.reserve
        assert [Move("hypervoice")] == meloetta.moves
        assert [
            Move("focusblast"),
            Move("flamethrower"),
        ] == self.battle.opponent.active.moves

    def test_removes_zoroark_from_reserve_if_it_is_in_there(self):
        zoroark = Pokemon("zoroark", 82)
        self.battle.opponent.active = Pokemon("meloetta", 100)
        self.battle.opponent.reserve = [zoroark]
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L82, M"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert zoroark not in self.battle.opponent.reserve

    def test_does_not_set_base_name_for_illusion_ending(self):
        self.battle.opponent.active = Pokemon("meloetta", 100)
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L84, F"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert "zoroark" == self.battle.opponent.active.base_name

    def test_pulls_zoroark_out_of_reserves_if_it_is_in_there(self):
        self.battle.opponent.active = Pokemon("meloetta", 100)
        zoroark = Pokemon("zoroark", 100)
        zoroark.moves = [
            Move("flamethrower"),
            Move("nastyplot"),
            Move("focusblast"),
            Move("darkpulse"),
        ]
        self.battle.opponent.reserve = [zoroark]
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, F"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert "zoroark" == self.battle.opponent.active.base_name
        assert 4 == len(self.battle.opponent.active.moves)

    def test_does_nothing_if_zoroark_was_already_active_pkmn(self):
        """
        Logically this seems impossible but the client has places where it tries to infer a
        zoroark based events that happen before the zoroark is revealed. If that was done
        the zoroark would've been set as the active pkmn and the illusion ending event should
        do nothing
        """
        self.battle.opponent.active = Pokemon("zoroark", 100)
        self.battle.opponent.active.zoroark_disguised_as = "meloetta"
        self.battle.opponent.active.moves = [
            Move("flamethrower"),
            Move("nastyplot"),
            Move("focusblast"),
            Move("darkpulse"),
        ]
        self.battle.opponent.reserve = [Pokemon("meloetta", 100)]
        split_msg = ["", "replace", "p2a: Zoroark", "Zoroark, L84, F"]
        illusion_end(self.battle, parse_as(protocol_messages.Replace, split_msg))

        assert "zoroark" == self.battle.opponent.active.base_name
        assert None is self.battle.opponent.active.zoroark_disguised_as
        assert "meloetta" == self.battle.opponent.reserve[0].name
        assert 4 == len(self.battle.opponent.active.moves)


class TestFail:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

    def test_failed_effect_due_to_clearbody_sets_ability(self):
        split_msg = [
            "",
            "-fail",
            "p2a: Caterpie",
            "unboost",
            "[from] ability: Clear Body",
            "[of] p2a: Caterpie",
        ]
        fail(self.battle, parse_as(protocol_messages.Fail, split_msg))
        assert "clearbody" == self.battle.opponent.active.ability


class TestFormChange:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

    def test_changes_with_formechange_message(self):
        self.battle.opponent.active = Pokemon("meloetta", 100)
        split_msg = [
            "",
            "-formechange",
            "p2a: Meloetta",
            "Meloetta - Pirouette",
            "[msg]",
        ]
        form_change(self.battle, parse_as(protocol_messages.FormeChange, split_msg))

        assert "meloettapirouette" == self.battle.opponent.active.name

    def test_preserves_boosts(self):
        self.battle.opponent.active = Pokemon("meloetta", 100)
        self.battle.opponent.active.boosts = {constants.ATTACK: 2}
        split_msg = [
            "",
            "-formechange",
            "p2a: Meloetta",
            "Meloetta - Pirouette",
            "[msg]",
        ]
        form_change(self.battle, parse_as(protocol_messages.FormeChange, split_msg))

        assert 2 == self.battle.opponent.active.boosts[constants.ATTACK]

    def test_preserves_status(self):
        self.battle.opponent.active = Pokemon("meloetta", 100)
        self.battle.opponent.active.status = constants.Status.BURN
        split_msg = [
            "",
            "-formechange",
            "p2a: Meloetta",
            "Meloetta - Pirouette",
            "[msg]",
        ]
        form_change(self.battle, parse_as(protocol_messages.FormeChange, split_msg))

        assert constants.Status.BURN == self.battle.opponent.active.status

    def test_preserves_item(self):
        self.battle.opponent.active = Pokemon("aegislash", 100)
        self.battle.opponent.active.item = "airballoon"
        split_msg = [
            "",
            "-formechange",
            "p2a: Aegislash",
            "Aegislash-Blade",
            "[from] ability: Stance Change",
        ]
        form_change(self.battle, parse_as(protocol_messages.FormeChange, split_msg))

        assert "airballoon" == self.battle.opponent.active.item

    def test_preserves_base_name_when_form_changes(self):
        self.battle.opponent.active = Pokemon("meloetta", 100)
        split_msg = [
            "",
            "-formechange",
            "p2a: Meloetta",
            "Meloetta - Pirouette",
            "[msg]",
        ]
        form_change(self.battle, parse_as(protocol_messages.FormeChange, split_msg))

        assert "meloetta" == self.battle.opponent.active.base_name

    def test_multiple_forme_changes_does_not_ruin_base_name(self):
        self.battle.user.active = Pokemon("pikachu", 100)
        self.battle.opponent.active = Pokemon("pikachu", 100)
        self.battle.opponent.reserve = []
        self.battle.opponent.reserve.append(Pokemon("wishiwashi", 100))

        m1 = ["", "switch", "p2a: Wishiwashi", "Wishiwashi, L100, M", "100/100"]
        m2 = [
            "",
            "-formechange",
            "p2a: Wishiwashi",
            "Wishiwashi-School",
            "",
            "[from] ability: Schooling",
        ]
        m3 = ["", "switch", "p2a: Pikachu", "Pikachu, L100, M", "100/100"]
        m4 = ["", "switch", "p2a: Wishiwashi", "Wishiwashi, L100, M", "100/100"]
        m5 = [
            "",
            "-formechange",
            "p2a: Wishiwashi",
            "Wishiwashi-School",
            "",
            "[from] ability: Schooling",
        ]
        m6 = ["", "switch", "p2a: Pikachu", "Pikachu, L100, M", "100/100"]
        m7 = ["", "switch", "p2a: Wishiwashi", "Wishiwashi, L100, M", "100/100"]
        m8 = [
            "",
            "-formechange",
            "p2a: Wishiwashi",
            "Wishiwashi-School",
            "",
            "[from] ability: Schooling",
        ]

        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, m1))
        form_change(self.battle, parse_as(protocol_messages.FormeChange, m2))
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, m3))
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, m4))
        form_change(self.battle, parse_as(protocol_messages.FormeChange, m5))
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, m6))
        switch_or_drag(self.battle, parse_as(protocol_messages.Switch, m7))
        form_change(self.battle, parse_as(protocol_messages.FormeChange, m8))

        pkmn = Pokemon("wishiwashischool", 100)
        assert pkmn not in self.battle.opponent.reserve


class TestClearNegativeBoost:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

    def test_clears_negative_boosts(self):
        self.battle.opponent.active.boosts = {constants.ATTACK: -1}
        split_msg = ["", "-clearnegativeboost", "p2a: caterpie", "[silent]"]
        clearnegativeboost(
            self.battle, parse_as(protocol_messages.ClearNegativeBoost, split_msg)
        )

        assert 0 == self.battle.opponent.active.boosts[constants.ATTACK]

    def test_clears_multiple_negative_boosts(self):
        self.battle.opponent.active.boosts = {constants.ATTACK: -1, constants.SPEED: -1}
        split_msg = ["", "-clearnegativeboost", "p2a: caterpie", "[silent]"]
        clearnegativeboost(
            self.battle, parse_as(protocol_messages.ClearNegativeBoost, split_msg)
        )

        assert 0 == self.battle.opponent.active.boosts[constants.ATTACK]
        assert 0 == self.battle.opponent.active.boosts[constants.SPEED]

    def test_does_not_clear_positive_boost(self):
        self.battle.opponent.active.boosts = {constants.ATTACK: 1}
        split_msg = ["", "-clearnegativeboost", "p2a: caterpie", "[silent]"]
        clearnegativeboost(
            self.battle, parse_as(protocol_messages.ClearNegativeBoost, split_msg)
        )

        assert 1 == self.battle.opponent.active.boosts[constants.ATTACK]

    def test_clears_only_negative_boosts(self):
        self.battle.opponent.active.boosts = {
            constants.ATTACK: 1,
            constants.SPECIAL_ATTACK: 1,
            constants.SPEED: 1,
            constants.DEFENSE: -1,
            constants.SPECIAL_DEFENSE: -1,
        }
        split_msg = ["", "-clearnegativeboost", "p2a: caterpie", "[silent]"]
        clearnegativeboost(
            self.battle, parse_as(protocol_messages.ClearNegativeBoost, split_msg)
        )

        expected_boosts = {
            constants.ATTACK: 1,
            constants.SPECIAL_ATTACK: 1,
            constants.SPEED: 1,
            constants.DEFENSE: 0,
            constants.SPECIAL_DEFENSE: 0,
        }

        assert expected_boosts == self.battle.opponent.active.boosts


class TestClearPositiveBoost:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.user_active = Pokemon("marshadow", 100)
        self.battle.user.active = self.user_active

        self.opponent_active = Pokemon("primeape", 100)
        self.battle.opponent.active = self.opponent_active

    def clearpositiveboost(self, target, source):
        split_msg = [
            "",
            "-clearpositiveboost",
            target,
            source,
            "move: Spectral Thief",
        ]
        clearpositiveboost(
            self.battle, parse_as(protocol_messages.ClearPositiveBoost, split_msg)
        )

    def test_clears_positive_boosts(self):
        self.battle.opponent.active.boosts = {
            constants.ATTACK: 2,
            constants.SPEED: 1,
        }
        self.clearpositiveboost("p2a: Primeape", "p1a: Marshadow")

        assert 0 == self.battle.opponent.active.boosts[constants.ATTACK]
        assert 0 == self.battle.opponent.active.boosts[constants.SPEED]

    def test_does_not_clear_negative_boosts(self):
        self.battle.opponent.active.boosts = {
            constants.ATTACK: 2,
            constants.DEFENSE: -1,
        }
        self.clearpositiveboost("p2a: Primeape", "p1a: Marshadow")

        assert {
            constants.ATTACK: 0,
            constants.DEFENSE: -1,
        } == self.battle.opponent.active.boosts

    def test_does_not_change_the_source(self):
        self.battle.user.active.boosts = {constants.ATTACK: 1}
        self.battle.opponent.active.boosts = {constants.ATTACK: 2}
        self.clearpositiveboost("p2a: Primeape", "p1a: Marshadow")

        assert 1 == self.battle.user.active.boosts[constants.ATTACK]

    def test_clears_the_users_boosts_when_the_user_is_the_target(self):
        self.battle.user.active.boosts = {constants.SPECIAL_ATTACK: 6}
        self.clearpositiveboost("p1a: Marshadow", "p2a: Primeape")

        assert 0 == self.battle.user.active.boosts[constants.SPECIAL_ATTACK]


class TestClearBoost:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

    def test_clears_boost(self):
        self.battle.opponent.active.boosts = {constants.ATTACK: 2}
        split_msg = ["", "-clearboost", "p2a: caterpie", "[silent]"]
        clearboost(self.battle, parse_as(protocol_messages.ClearBoost, split_msg))

        assert 0 == self.battle.opponent.active.boosts[constants.ATTACK]

    def test_clears_multiple_boosts(self):
        self.battle.opponent.active.boosts = {
            constants.ATTACK: 2,
            constants.SPEED: 1,
            constants.SPECIAL_ATTACK: -3,
        }
        split_msg = ["", "-clearboost", "p2a: caterpie", "[silent]"]
        clearboost(self.battle, parse_as(protocol_messages.ClearBoost, split_msg))

        assert 0 == self.battle.opponent.active.boosts[constants.ATTACK]
        assert 0 == self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK]
        assert 0 == self.battle.opponent.active.boosts[constants.SPEED]


class TestZPower:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

        self.username = "CoolUsername"

        self.battle.username = self.username

    def test_sets_item_to_none(self):
        split_msg = ["", "-zpower", "p2a: Pkmn"]
        self.battle.opponent.active.item = "some_item"
        zpower(self.battle, parse_as(protocol_messages.ZPower, split_msg))

        assert None is self.battle.opponent.active.item

    def test_does_not_set_item_when_the_bot_moves(self):
        split_msg = ["", "-zpower", "p1a: Pkmn"]
        self.battle.opponent.active.item = "some_item"
        zpower(self.battle, parse_as(protocol_messages.ZPower, split_msg))

        assert "some_item" == self.battle.opponent.active.item


class TestSideStart:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

        self.username = "CoolUsername"

        self.battle.username = self.username

    def test_stealthrock_gets_1_layer(self):
        split_msg = ["", "-sidestart", "p2", "Stealth Rock"]
        sidestart(self.battle, parse_as(protocol_messages.SideStart, split_msg))
        assert 1 == self.battle.opponent.side_conditions[constants.STEALTH_ROCK]

    def test_spikes_increments_by_1(self):
        split_msg = ["", "-sidestart", "p2", "Spikes"]
        self.battle.opponent.side_conditions[constants.SPIKES] = 1
        sidestart(self.battle, parse_as(protocol_messages.SideStart, split_msg))
        assert 2 == self.battle.opponent.side_conditions[constants.SPIKES]

    def test_reflect_gets_5_turns(self):
        split_msg = ["", "-sidestart", "p2", "Reflect"]
        sidestart(self.battle, parse_as(protocol_messages.SideStart, split_msg))
        assert 5 == self.battle.opponent.side_conditions[constants.REFLECT]

    def test_lightscreen_gets_5_turns(self):
        split_msg = ["", "-sidestart", "p2", "move: Light Screen"]
        sidestart(self.battle, parse_as(protocol_messages.SideStart, split_msg))
        assert 5 == self.battle.opponent.side_conditions[constants.LIGHT_SCREEN]

    def test_lightscreen_gets_8_turns_with_lightclay(self):
        split_msg = ["", "-sidestart", "p2", "move: Light Screen"]
        self.battle.opponent.active.item = "lightclay"
        sidestart(self.battle, parse_as(protocol_messages.SideStart, split_msg))
        assert 8 == self.battle.opponent.side_conditions[constants.LIGHT_SCREEN]

    def test_auroraveil_gets_8_turns_with_lightclay(self):
        split_msg = ["", "-sidestart", "p2", "move: Aurora Veil"]
        self.battle.opponent.active.item = "lightclay"
        sidestart(self.battle, parse_as(protocol_messages.SideStart, split_msg))
        assert 8 == self.battle.opponent.side_conditions[constants.AURORA_VEIL]

    def test_tailwind_gets_4_turns(self):
        split_msg = ["", "-sidestart", "p2", "move: Tail Wind"]
        sidestart(self.battle, parse_as(protocol_messages.SideStart, split_msg))
        assert 4 == self.battle.opponent.side_conditions[constants.TAILWIND]


class TestSingleTurn:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

        self.username = "CoolUsername"

        self.battle.username = self.username

    def test_sets_protect_side_condition_for_opponent_when_used(self):
        split_msg = ["", "-singleturn", "p2a: Caterpie", "Protect"]
        singleturn(self.battle, parse_as(protocol_messages.SingleTurn, split_msg))

        assert 1 == self.battle.opponent.side_conditions[constants.PROTECT]

    def test_sets_protect_side_condition_when_endure_is_used(self):
        split_msg = ["", "-singleturn", "p2a: Caterpie", "Endure"]
        singleturn(self.battle, parse_as(protocol_messages.SingleTurn, split_msg))

        assert 1 == self.battle.opponent.side_conditions[constants.PROTECT]

    def test_does_not_set_for_non_protect_move(self):
        split_msg = ["", "-singleturn", "p2a: Caterpie", "Roost"]
        singleturn(self.battle, parse_as(protocol_messages.SingleTurn, split_msg))

        assert 0 == self.battle.opponent.side_conditions[constants.PROTECT]

    def test_sets_protect_side_condition_for_bot_when_used(self):
        split_msg = ["", "-singleturn", "p1a: Weedle", "Protect"]
        singleturn(self.battle, parse_as(protocol_messages.SingleTurn, split_msg))

        assert 1 == self.battle.user.side_conditions[constants.PROTECT]

    def test_sets_protect_side_condition_when_prefixed_by_move(self):
        split_msg = ["", "-singleturn", "p2a: Caterpie", "move: Protect"]
        singleturn(self.battle, parse_as(protocol_messages.SingleTurn, split_msg))

        assert 1 == self.battle.opponent.side_conditions[constants.PROTECT]


class TestTransform:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("Ditto", 100)
        self.battle.opponent.active = self.opponent_active

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

        self.username = "CoolUsername"

        self.battle.username = self.username

        self.user_active_stats = {
            "atk": 103,
            "def": 214,
            "spa": 118,
            "spd": 132,
            "spe": 132,
        }
        self.user_active_ability = "levitate"
        self.user_active_moves = [
            "dracometeor",
            "darkpulse",
            "flashcannon",
            "fireblast",
        ]
        self.request_json = {
            "rqid": 1,
            "active": [
                {
                    "moves": [
                        {
                            "move": "Draco Meteor",
                            "id": "dracometeor",
                            "pp": 5,
                            "maxpp": 5,
                            "target": "normal",
                            "disabled": False,
                        },
                        {
                            "move": "Dark Pulse",
                            "id": "darkpulse",
                            "pp": 5,
                            "maxpp": 5,
                            "target": "any",
                            "disabled": False,
                        },
                        {
                            "move": "Flash Cannon",
                            "id": "flashcannon",
                            "pp": 5,
                            "maxpp": 5,
                            "target": "normal",
                            "disabled": False,
                        },
                        {
                            "move": "Fire Blast",
                            "id": "fireblast",
                            "pp": 5,
                            "maxpp": 5,
                            "target": "normal",
                            "disabled": False,
                        },
                    ],
                    "canDynamax": True,
                    "maxMoves": {
                        "maxMoves": [
                            {"move": "maxwyrmwind", "target": "adjacentFoe"},
                            {"move": "maxdarkness", "target": "adjacentFoe"},
                            {"move": "maxsteelspike", "target": "adjacentFoe"},
                            {"move": "maxflare", "target": "adjacentFoe"},
                        ]
                    },
                }
            ],
            "side": {
                "name": "BigBluePikachu",
                "id": "p2",
                "pokemon": [
                    {
                        "ident": "p1: Weedle",
                        "details": "Weedle",
                        "condition": "299/299",
                        "active": True,
                        "stats": self.user_active_stats,
                        "moves": self.user_active_moves,
                        "baseAbility": self.user_active_ability,
                        "item": "choicescarf",
                        "pokeball": "pokeball",
                        "ability": self.user_active_ability,
                    },
                    {
                        "ident": "p1: Charmander",
                        "details": "Charmander",
                        "condition": "299/299",
                        "active": False,
                        "stats": {"atk": 1, "def": 2, "spa": 3, "spd": 4, "spe": 5},
                        "moves": ["flamethrower", "firespin", "scratch", "growl"],
                        "baseAbility": "blaze",
                        "item": "sitrusberry",
                        "pokeball": "pokeball",
                        "ability": "blaze",
                    },
                ],
            },
        }

        self.battle.request = Request.from_json(self.request_json)

    def test_transform_sets_ability_to_opposing_pokemons_ability(self):
        self.battle.user.active.ability = self.user_active_ability
        self.battle.opponent.active.ability = None
        split_msg = [
            "",
            "-transform",
            "p2a: Ditto",
            "p1a: Weedle",
            "[from] ability: Imposter",
        ]

        if self.battle.user.active.ability == self.battle.opponent.active.ability:
            pytest.fail("Abilities were equal before transform")

        transform(self.battle, parse_as(protocol_messages.Transform, split_msg))

        assert self.user_active_ability == self.battle.opponent.active.ability
        assert "imposter" == self.battle.opponent.active.original_ability

    def test_transform_sets_moves_to_opposing_pokemons_moves(self):
        self.battle.user.active.moves = [
            Move("dracometeor"),
            Move("darkpulse"),
            Move("flashcannon"),
            Move("fireblast"),
        ]
        split_msg = [
            "",
            "-transform",
            "p2a: Ditto",
            "p1a: Weedle",
            "[from] ability: Imposter",
        ]

        if self.battle.user.active.moves == self.battle.opponent.active.moves:
            pytest.fail("Moves were equal before transform")

        transform(self.battle, parse_as(protocol_messages.Transform, split_msg))

        assert self.battle.user.active.moves == self.battle.opponent.active.moves

    def test_transform_sets_types_to_opposing_pokemons_types(self):
        self.battle.user.active.types = ["flying", "dragon"]
        self.battle.opponent.active.types = ["normal"]
        split_msg = [
            "",
            "-transform",
            "p2a: Ditto",
            "p1a: Weedle",
            "[from] ability: Imposter",
        ]

        transform(self.battle, parse_as(protocol_messages.Transform, split_msg))

        assert self.battle.user.active.types == self.battle.opponent.active.types

    def test_transform_sets_boosts_to_opposing_pokemons_boosts(self):
        self.battle.user.active.boosts = defaultdict(
            lambda: 0,
            {
                constants.ATTACK: 1,
                constants.DEFENSE: 2,
                constants.SPECIAL_ATTACK: 3,
                constants.SPECIAL_DEFENSE: 4,
                constants.SPEED: 5,
            },
        )
        self.battle.opponent.active.boosts = {}

        split_msg = [
            "",
            "-transform",
            "p2a: Ditto",
            "p1a: Weedle",
            "[from] ability: Imposter",
        ]

        transform(self.battle, parse_as(protocol_messages.Transform, split_msg))

        assert self.battle.user.active.boosts == self.battle.opponent.active.boosts

    def test_transform_sets_transform_volatile_status(self):
        self.battle.user.active.volatile_statuses = []
        split_msg = [
            "",
            "-transform",
            "p2a: Ditto",
            "p1a: Weedle",
            "[from] ability: Imposter",
        ]

        transform(self.battle, parse_as(protocol_messages.Transform, split_msg))

        assert constants.TRANSFORM in self.battle.opponent.active.volatile_statuses

    def test_transform_sets_volatile_for_bots_side(self):
        self.battle.user.active.volatile_statuses = []
        split_msg = [
            "",
            "-transform",
            "p1a: Weedle",
            "p1a: Weedle",
            "[from] ability: Imposter",
        ]

        transform(self.battle, parse_as(protocol_messages.Transform, split_msg))

        assert constants.TRANSFORM in self.battle.user.active.volatile_statuses


class TestItemSwappingMoves:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.battle.user.active = Pokemon("fluttermane", 74)
        self.battle.opponent.active = Pokemon("seviper", 93)

    def _apply(self, lines):
        for line in lines:
            apply_message(self.battle, parse_lines([line])[0])

    def test_inferred_choice_item_is_kept_after_switcheroo_gives_a_choice_item(self):
        # the choicescarf was inferred when seviper moved first with switcheroo
        self.battle.opponent.active.item = "choicescarf"
        self.battle.opponent.active.item_inferred = True

        self._apply(
            [
                "|move|p2a: Seviper|Switcheroo|p1a: Flutter Mane",
                "|-activate|p2a: Seviper|move: Trick|[of] p1a: Flutter Mane",
                "|-item|p1a: Flutter Mane|Choice Scarf|[from] move: Switcheroo",
                "|-item|p2a: Seviper|Choice Specs|[from] move: Switcheroo",
                "|move|p2a: Seviper|Gunk Shot|p1a: Flutter Mane",
            ]
        )

        assert "choicespecs" == self.battle.opponent.active.item
        assert self.battle.opponent.active.can_have_choice_item

    @pytest.mark.parametrize("item_swapping_move", ["Trick", "Switcheroo"])
    def test_different_move_after_item_swapping_move_does_not_rule_out_choice_item(
        self, item_swapping_move
    ):
        self._apply(
            [
                "|move|p2a: Seviper|{}|p1a: Flutter Mane".format(item_swapping_move),
                "|move|p2a: Seviper|Gunk Shot|p1a: Flutter Mane",
            ]
        )

        assert self.battle.opponent.active.can_have_choice_item

    def test_different_moves_still_rule_out_choice_item(self):
        self._apply(
            [
                "|move|p2a: Seviper|Gunk Shot|p1a: Flutter Mane",
                "|move|p2a: Seviper|Flamethrower|p1a: Flutter Mane",
            ]
        )

        assert not self.battle.opponent.active.can_have_choice_item

    @pytest.mark.parametrize("item_swapping_move", ["Trick", "Switcheroo"])
    def test_opponent_removed_item_is_the_item_the_bot_received(
        self, item_swapping_move
    ):
        self._apply(
            [
                "|move|p2a: Seviper|{}|p1a: Flutter Mane".format(item_swapping_move),
                "|-activate|p2a: Seviper|move: Trick|[of] p1a: Flutter Mane",
                "|-item|p1a: Flutter Mane|Choice Scarf|[from] move: {}".format(
                    item_swapping_move
                ),
                "|-item|p2a: Seviper|Choice Specs|[from] move: {}".format(
                    item_swapping_move
                ),
            ]
        )

        assert "choicescarf" == self.battle.opponent.active.removed_item
        assert "choicespecs" == self.battle.opponent.active.item

    def _bot_tricks_choice_scarf_onto_opponent_after_gunkshot(self):
        self.battle.opponent.active.add_move("gunkshot")
        self.battle.opponent.active.add_move("flamethrower")
        self._apply(
            [
                "|move|p2a: Seviper|Gunk Shot|p1a: Flutter Mane",
                "|move|p1a: Flutter Mane|Trick|p2a: Seviper",
                "|-activate|p1a: Flutter Mane|move: Trick|[of] p2a: Seviper",
                "|-item|p2a: Seviper|Choice Scarf|[from] move: Trick",
                "|-item|p1a: Flutter Mane|Leftovers|[from] move: Trick",
            ]
        )

    def test_opponent_is_not_choice_locked_after_bot_tricks_a_choice_item_onto_it(
        self,
    ):
        self._bot_tricks_choice_scarf_onto_opponent_after_gunkshot()

        self.battle.opponent.choice_lock_moves()

        assert not self.battle.opponent.active.get_move("gunkshot").disabled
        assert not self.battle.opponent.active.get_move("flamethrower").disabled

    def test_different_move_after_bot_tricks_a_choice_item_onto_opponent_keeps_the_item(
        self,
    ):
        self._bot_tricks_choice_scarf_onto_opponent_after_gunkshot()

        self._apply(["|move|p2a: Seviper|Flamethrower|p1a: Flutter Mane"])

        assert "choicescarf" == self.battle.opponent.active.item
        assert self.battle.opponent.active.can_have_choice_item

    def test_opponent_is_choice_locked_into_the_move_it_uses_after_being_tricked(
        self,
    ):
        self._bot_tricks_choice_scarf_onto_opponent_after_gunkshot()

        self._apply(["|move|p2a: Seviper|Flamethrower|p1a: Flutter Mane"])
        self.battle.opponent.choice_lock_moves()

        assert self.battle.opponent.active.get_move("gunkshot").disabled
        assert not self.battle.opponent.active.get_move("flamethrower").disabled

    def test_revealed_item_is_not_inferred(self):
        self.battle.opponent.active.item = "choicescarf"
        self.battle.opponent.active.item_inferred = True

        self._apply(["|-item|p2a: Seviper|Choice Specs|[from] move: Switcheroo"])

        assert "choicespecs" == self.battle.opponent.active.item
        assert not self.battle.opponent.active.item_inferred


class TestCantAfterSwitchIn:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.battle.user.active = Pokemon("weedle", 100)

        self.battle.opponent.active = Pokemon("caterpie", 100)
        self.battle.opponent.last_used_move = LastUsedMove("caterpie", "tackle", 0)

        krookodile = Pokemon("krookodile", 79)
        krookodile.add_move("stoneedge")
        krookodile.add_move("earthquake")
        krookodile.add_move("fakeout")
        krookodile.item = "choicescarf"
        krookodile.item_inferred = True
        self.battle.opponent.reserve = [krookodile]

    def _apply(self, lines):
        for line in lines:
            apply_message(self.battle, parse_lines([line])[0])

    def test_choice_item_is_kept_when_locked_move_is_used_after_cant(self):
        self._apply(
            [
                "|switch|p2a: Krookodile|Krookodile, L79, F|100/100",
                "|cant|p2a: Krookodile|slp",
                "|move|p2a: Krookodile|Stone Edge|p1a: Weedle",
            ]
        )

        assert "choicescarf" == self.battle.opponent.active.item
        assert self.battle.opponent.active.can_have_choice_item

    def test_moves_are_not_choice_locked_after_cant(self):
        # switching in ended the choice lock, and `cant` does not start a new one
        self._apply(
            [
                "|switch|p2a: Krookodile|Krookodile, L79, F|100/100",
                "|cant|p2a: Krookodile|slp",
            ]
        )

        self.battle.opponent.choice_lock_moves()

        assert not self.battle.opponent.active.get_move("stoneedge").disabled
        assert not self.battle.opponent.active.get_move("earthquake").disabled

    def test_moves_are_choice_locked_after_cant_following_a_move(self):
        self._apply(
            [
                "|switch|p2a: Krookodile|Krookodile, L79, F|100/100",
                "|move|p2a: Krookodile|Stone Edge|p1a: Weedle",
                "|cant|p2a: Krookodile|par",
            ]
        )

        self.battle.opponent.choice_lock_moves()

        assert not self.battle.opponent.active.get_move("stoneedge").disabled
        assert self.battle.opponent.active.get_move("earthquake").disabled

    def test_first_turn_moves_are_usable_after_switching_in(self):
        self._apply(["|switch|p2a: Krookodile|Krookodile, L79, F|100/100"])

        self.battle.opponent.lock_active_pkmn_first_turn_moves()

        assert not self.battle.opponent.active.get_move("fakeout").disabled

    def test_first_turn_moves_are_locked_after_cant(self):
        self._apply(
            [
                "|switch|p2a: Krookodile|Krookodile, L79, F|100/100",
                "|cant|p2a: Krookodile|slp",
            ]
        )

        self.battle.opponent.lock_active_pkmn_first_turn_moves()

        assert self.battle.opponent.active.get_move("fakeout").disabled

    def test_first_turn_moves_are_locked_after_a_move(self):
        self._apply(
            [
                "|switch|p2a: Krookodile|Krookodile, L79, F|100/100",
                "|move|p2a: Krookodile|Stone Edge|p1a: Weedle",
            ]
        )

        self.battle.opponent.lock_active_pkmn_first_turn_moves()

        assert self.battle.opponent.active.get_move("fakeout").disabled

    def test_first_turn_moves_are_usable_after_switching_back_in(self):
        self._apply(
            [
                "|switch|p2a: Krookodile|Krookodile, L79, F|100/100",
                "|move|p2a: Krookodile|Stone Edge|p1a: Weedle",
                "|switch|p2a: Caterpie|Caterpie, L100|100/100",
                "|switch|p2a: Krookodile|Krookodile, L79, F|100/100",
            ]
        )

        self.battle.opponent.lock_active_pkmn_first_turn_moves()

        assert not self.battle.opponent.active.get_move("fakeout").disabled


class TestCant:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

    def test_adds_move_that_could_not_be_used_from_taunt(self):
        cant(
            self.battle,
            parse_as(
                protocol_messages.Cant,
                ["", "cant", "p2a: Caterpie", "move: Taunt", "Toxic"],
            ),
        )
        assert Move("toxic") in self.battle.opponent.active.moves

    def test_removes_glaiverush_when_the_pkmn_cannot_move(self):
        self.battle.opponent.active.volatile_statuses = [constants.GLAIVE_RUSH]
        cant(
            self.battle,
            parse_as(protocol_messages.Cant, ["", "cant", "p2a: Caterpie", "par"]),
        )
        assert [] == self.battle.opponent.active.volatile_statuses

    def test_does_not_add_move_from_throat_chop(self):
        # the pokemon that was hit by throat chop did not use throat chop
        cant(
            self.battle,
            parse_as(
                protocol_messages.Cant,
                ["", "cant", "p2a: Caterpie", "move: Throat Chop"],
            ),
        )
        assert Move("throatchop") not in self.battle.opponent.active.moves

    def test_cant_removes_a_charged_two_turn_move(self):
        self.battle.opponent.active.volatile_statuses = ["solarbeam"]
        cant(
            self.battle,
            parse_as(protocol_messages.Cant, ["", "cant", "p2a: Caterpie", "slp"]),
        )
        assert [] == self.battle.opponent.active.volatile_statuses

    def test_cant_keeps_volatiles_that_are_not_prepared_moves(self):
        self.battle.user.active.volatile_statuses = ["substitute", "leechseed"]
        cant(
            self.battle,
            parse_as(protocol_messages.Cant, ["", "cant", "p1a: Weedle", "par"]),
        )
        assert ["substitute", "leechseed"] == self.battle.user.active.volatile_statuses

    def test_increments_sleep_turns_when_cant_from_sleep(self):
        self.battle.user.active.sleep_turns = 0
        self.battle.user.active.status = constants.Status.SLEEP
        cant(
            self.battle,
            parse_as(protocol_messages.Cant, ["", "cant", "p1a: Weedle", "slp"]),
        )
        assert 1 == self.battle.user.active.sleep_turns

    def test_removes_truant_when_cant_from_truant(self):
        self.battle.user.active.sleep_turns = 0
        self.battle.user.active.volatile_statuses.append("truant")
        cant(
            self.battle,
            parse_as(
                protocol_messages.Cant, ["", "cant", "p1a: Slaking", "ability: Truant"]
            ),
        )
        assert "truant" not in self.battle.user.active.volatile_statuses

    def test_removes_mustrecharge_when_cant_from_recharge(self):
        self.battle.user.active.sleep_turns = 0
        self.battle.user.active.volatile_statuses.append("mustrecharge")
        cant(
            self.battle,
            parse_as(protocol_messages.Cant, ["", "cant", "p1a: Slaking", "recharge"]),
        )
        assert "mustrecharge" not in self.battle.user.active.volatile_statuses

    def test_only_decrements_rest_turns_when_cant_from_sleep_with_a_rest_turn(self):
        self.battle.user.active.sleep_turns = 0
        self.battle.user.active.rest_turns = 3
        self.battle.user.active.status = constants.Status.SLEEP
        cant(
            self.battle,
            parse_as(protocol_messages.Cant, ["", "cant", "p1a: Weedle", "slp"]),
        )
        assert 0 == self.battle.user.active.sleep_turns
        assert 2 == self.battle.user.active.rest_turns

    def test_gen1_pkmn_trapping_foe_releases_target_after_fully_paralyzed(
        self,
    ):
        self.battle.generation = "gen1"
        self.battle.opponent.active.volatile_statuses.append(
            constants.PARTIALLY_TRAPPED
        )
        self.battle.opponent.active.volatile_status_durations[
            constants.PARTIALLY_TRAPPED
        ] = 1
        split_msg = ["", "cant", "p1a: Rhydon", "par"]
        cant(self.battle, parse_as(protocol_messages.Cant, split_msg))
        assert (
            constants.PARTIALLY_TRAPPED
            not in self.battle.opponent.active.volatile_statuses
        )
        assert (
            0
            == self.battle.opponent.active.volatile_status_durations[
                constants.PARTIALLY_TRAPPED
            ]
        )


class TestUpkeep:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

    def test_gen3_increments_taunt_duration_end_of_turn(self):
        self.battle.generation = "gen3"
        self.battle.opponent.active.volatile_statuses = [constants.TAUNT]
        self.battle.opponent.active.volatile_status_durations[constants.TAUNT] = 0
        upkeep(self.battle, Upkeep())
        assert (
            1 == self.battle.opponent.active.volatile_status_durations[constants.TAUNT]
        )

    @pytest.mark.parametrize("volatile", [constants.TAUNT, constants.ENCORE])
    def test_gen5_increments_duration_end_of_turn(self, volatile):
        self.battle.generation = "gen5"
        self.battle.opponent.active.volatile_statuses = [volatile]
        self.battle.opponent.active.volatile_status_durations[volatile] = 0
        upkeep(self.battle, Upkeep())
        assert 1 == self.battle.opponent.active.volatile_status_durations[volatile]

    def test_gen4_does_not_increment_encore_duration_end_of_turn(self):
        self.battle.generation = "gen4"
        self.battle.opponent.active.volatile_statuses = [constants.ENCORE]
        self.battle.opponent.active.volatile_status_durations[constants.ENCORE] = 1
        upkeep(self.battle, Upkeep())
        assert (
            1 == self.battle.opponent.active.volatile_status_durations[constants.ENCORE]
        )

    @pytest.mark.parametrize(
        "volatile",
        [constants.HEAL_BLOCK, constants.THROAT_CHOP, constants.PARTIALLY_TRAPPED],
    )
    def test_counts_down_volatile_end_of_turn(self, volatile):
        active = self.battle.opponent.active
        active.volatile_statuses = [volatile]
        active.volatile_status_durations[volatile] = 2
        upkeep(self.battle, Upkeep())
        assert 1 == active.volatile_status_durations[volatile]
        # it should have ended, so it has to be longer than expected
        upkeep(self.battle, Upkeep())
        assert 1 == active.volatile_status_durations[volatile]

    def test_gen1_does_not_count_down_partiallytrapped(self):
        self.battle.generation = "gen1"
        active = self.battle.opponent.active
        active.volatile_statuses = [constants.PARTIALLY_TRAPPED]
        active.volatile_status_durations[constants.PARTIALLY_TRAPPED] = 3
        upkeep(self.battle, Upkeep())
        assert 3 == active.volatile_status_durations[constants.PARTIALLY_TRAPPED]

    def test_slowstart_does_not_count_the_turn_it_switched_in(self):
        self.battle.user.switched_in_this_turn = True
        self.battle.user.active.volatile_statuses.append(constants.SLOW_START)
        self.battle.user.active.volatile_status_durations[constants.SLOW_START] = 5
        upkeep(self.battle, Upkeep())
        assert (
            5 == self.battle.user.active.volatile_status_durations[constants.SLOW_START]
        )

    def test_decrements_slowstart_volatile_duration(self):
        self.battle.user.active.volatile_statuses.append(constants.SLOW_START)
        self.battle.user.active.volatile_status_durations[constants.SLOW_START] = 5
        upkeep(self.battle, Upkeep())
        assert (
            4 == self.battle.user.active.volatile_status_durations[constants.SLOW_START]
        )

    def test_increments_lockedmove_end_of_turn(self):
        self.battle.opponent.active.volatile_statuses.append(constants.LOCKED_MOVE)
        self.battle.opponent.locked_move_continues = True
        self.battle.opponent.active.volatile_status_durations[constants.LOCKED_MOVE] = 0
        upkeep(self.battle, Upkeep())
        assert (
            1
            == self.battle.opponent.active.volatile_status_durations[
                constants.LOCKED_MOVE
            ]
        )

    def test_decrements_reflect_end_of_turn(self):
        self.battle.opponent.side_conditions[constants.REFLECT] = 5
        upkeep(self.battle, Upkeep())
        assert 4 == self.battle.opponent.side_conditions[constants.REFLECT]

    def test_decrementing_reflect_to_0_extends_by_3(self):
        self.battle.opponent.side_conditions[constants.REFLECT] = 1
        upkeep(self.battle, Upkeep())
        assert 3 == self.battle.opponent.side_conditions[constants.REFLECT]

    def test_decrements_lightscreen_end_of_turn(self):
        self.battle.opponent.side_conditions[constants.LIGHT_SCREEN] = 5
        upkeep(self.battle, Upkeep())
        assert 4 == self.battle.opponent.side_conditions[constants.LIGHT_SCREEN]

    def test_decrementing_lightscreen_to_0_extends_by_3(self):
        self.battle.opponent.side_conditions[constants.LIGHT_SCREEN] = 1
        upkeep(self.battle, Upkeep())
        assert 3 == self.battle.opponent.side_conditions[constants.LIGHT_SCREEN]

    def test_decrements_auroraveil_end_of_turn(self):
        self.battle.opponent.side_conditions[constants.AURORA_VEIL] = 5
        upkeep(self.battle, Upkeep())
        assert 4 == self.battle.opponent.side_conditions[constants.AURORA_VEIL]

    def test_decrementing_auroraveil_to_0_extends_by_3(self):
        self.battle.opponent.side_conditions[constants.AURORA_VEIL] = 1
        upkeep(self.battle, Upkeep())
        assert 3 == self.battle.opponent.side_conditions[constants.AURORA_VEIL]

    def test_decrements_tailwind_end_of_turn(self):
        self.battle.opponent.side_conditions[constants.TAILWIND] = 2
        upkeep(self.battle, Upkeep())
        assert 1 == self.battle.opponent.side_conditions[constants.TAILWIND]

    def test_field_turns_remaining_is_decremented(self):
        self.battle.field_turns_remaining = 5
        self.battle.field = constants.Terrain.GRASSY
        upkeep(self.battle, Upkeep())
        assert 4 == self.battle.field_turns_remaining

    def test_0_turns_remaining_field_sets_turns_remaining_to_3(self):
        self.battle.field_turns_remaining = 1
        self.battle.field = constants.Terrain.GRASSY
        upkeep(self.battle, Upkeep())
        assert 3 == self.battle.field_turns_remaining

    def test_none_field_does_not_change_field_or_turns_remaining(self):
        self.battle.field_turns_remaining = 0
        self.battle.field = None
        upkeep(self.battle, Upkeep())
        assert 0 == self.battle.field_turns_remaining

    def test_resets_sleep_turns_to_zero_after_not_using_sleeptalk(self):
        self.battle.generation = "gen3"
        self.battle.user.active.status = constants.Status.SLEEP
        self.battle.user.active.gen_3_consecutive_sleep_talks = 1

        cant(
            self.battle,
            parse_as(protocol_messages.Cant, ["", "cant", "p1a: Weedle", "slp"]),
        )
        upkeep(self.battle, Upkeep())

        assert 0 == self.battle.user.active.gen_3_consecutive_sleep_talks

    def test_does_not_reset_sleep_turns_when_sleeptalk_used(self):
        self.battle.generation = "gen3"
        self.battle.user.active.status = constants.Status.SLEEP
        self.battle.user.active.gen_3_consecutive_sleep_talks = 1

        cant(
            self.battle,
            parse_as(protocol_messages.Cant, ["", "cant", "p1a: Weedle", "slp"]),
        )
        move(
            self.battle,
            parse_as(protocol_messages.Move, ["", "move", "p1a: Weedle", "Sleeptalk"]),
        )
        move(
            self.battle,
            parse_as(
                protocol_messages.Move,
                ["", "move", "p1a: Weedle", "Tackle", "[from] move: Sleep Talk"],
            ),
        )
        upkeep(self.battle, Upkeep())

        assert 2 == self.battle.user.active.gen_3_consecutive_sleep_talks
        assert "sleeptalk" == self.battle.user.last_used_move.move

    def test_increments_yawn_duration(self):
        self.battle.user.active.volatile_statuses.append(constants.YAWN)
        upkeep(self.battle, Upkeep())
        assert 1 == self.battle.user.active.volatile_status_durations[constants.YAWN]

    def test_decrements_trickroom_in_upkeep(self):
        self.battle.trick_room = True
        self.battle.trick_room_turns_remaining = 5
        upkeep(self.battle, Upkeep())
        assert 4 == self.battle.trick_room_turns_remaining

    def test_swaps_out_yawn_for_yawnSleepThisTurn_opponent(self):
        self.battle.opponent.active.volatile_statuses.append(constants.YAWN)
        self.battle.opponent.active.volatile_status_durations[constants.YAWN] = 0
        upkeep(self.battle, Upkeep())
        assert constants.YAWN in self.battle.opponent.active.volatile_statuses
        assert (
            1 == self.battle.opponent.active.volatile_status_durations[constants.YAWN]
        )

    def test_removes_yawnSleepNextTurn(self):
        self.battle.user.active.volatile_statuses.append(constants.YAWN)
        self.battle.user.active.volatile_status_durations[constants.YAWN] = 1
        upkeep(self.battle, Upkeep())
        assert 0 == self.battle.user.active.volatile_status_durations[constants.YAWN]
        assert constants.YAWN not in self.battle.user.active.volatile_statuses

    def test_reduces_protect_for_bot(self):
        self.battle.user.side_conditions[constants.PROTECT] = 1

        upkeep(self.battle, Upkeep())

        assert self.battle.user.side_conditions[constants.PROTECT] == 0

    def test_does_not_reduce_protect_when_it_is_0(self):
        self.battle.user.side_conditions[constants.PROTECT] = 0

        upkeep(self.battle, Upkeep())

        assert self.battle.user.side_conditions[constants.PROTECT] == 0

    def test_reduces_wish_if_it_is_larger_than_0_for_the_opponent(self):
        self.battle.opponent.wish = (2, 100)

        upkeep(self.battle, Upkeep())

        assert self.battle.opponent.wish == (1, 100)

    def test_reduces_wish_if_it_is_larger_than_0_for_the_bot(self):
        self.battle.user.wish = (2, 100)

        upkeep(self.battle, Upkeep())

        assert self.battle.user.wish == (1, 100)

    def test_does_not_reduce_wish_if_it_is_0(self):
        self.battle.user.wish = (0, 100)

        upkeep(self.battle, Upkeep())

        assert self.battle.user.wish == (0, 100)

    def test_reduces_future_sight_if_it_is_larger_than_0_for_the_bot(self):
        self.battle.user.future_sight = (2, "pokemon_name")

        upkeep(self.battle, Upkeep())

        assert self.battle.user.future_sight == (1, "pokemon_name")

    def test_does_not_reduce_future_sight_if_it_is_0(self):
        self.battle.user.future_sight = (0, "pokemon_name")

        upkeep(self.battle, Upkeep())

        assert self.battle.user.future_sight == (0, "pokemon_name")

    def test_adds_flameorb_toxicorb_if_status_is_none_at_end_of_turn(self):
        self.battle.opponent.active.status = None
        upkeep(self.battle, Upkeep())
        assert "flameorb" in self.battle.opponent.active.impossible_items
        assert "toxicorb" in self.battle.opponent.active.impossible_items

    def test_does_not_add_flameorb_toxicorb_if_status_exists_at_end_of_turn(self):
        self.battle.opponent.active.status = constants.Status.FROZEN
        upkeep(self.battle, Upkeep())
        assert "flameorb" not in self.battle.opponent.active.impossible_items
        assert "toxicorb" not in self.battle.opponent.active.impossible_items


class TestCheckSpeedRanges:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("caterpie", 100)
        self.battle.user.active = self.user_active

        self.username = "CoolUsername"

        self.battle.username = self.username

    def test_user_slowstart_halves_speed_threshold(self):
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.user.active.volatile_statuses.append(constants.SLOW_START)
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        messages = [
            "|move|p2a: Caterpie|Tackle|p1a: Caterpie",
            "|move|p1a: Caterpie|Tackle|p2a: Caterpie",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert 150 == self.battle.opponent.active.speed_range.min

    def test_opponent_slowstart_doubles_speed_threshold(self):
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.opponent.active.volatile_statuses.append(constants.SLOW_START)
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        messages = [
            "|move|p2a: Caterpie|Tackle|p1a: Caterpie",
            "|move|p1a: Caterpie|Tackle|p2a: Caterpie",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert 600 == self.battle.opponent.active.speed_range.min

    def test_neutralizing_gas_makes_this_check_not_happen(self):
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.opponent.active.ability = "neutralizinggas"
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)
        speed_range = deepcopy(self.battle.opponent.active.speed_range)

        messages = [
            "|move|p2a: Caterpie|Tackle|p1a: Caterpie",
            "|move|p1a: Caterpie|Tackle|p2a: Caterpie",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert speed_range == self.battle.opponent.active.speed_range

    def test_gastroacid_makes_this_check_not_happen(self):
        # a suppressed ability (e.g. swiftswim) no longer modifies speed
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.opponent.active.volatile_statuses.append(constants.GASTRO_ACID)
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)
        speed_range = deepcopy(self.battle.opponent.active.speed_range)

        messages = [
            "|move|p2a: Caterpie|Tackle|p1a: Caterpie",
            "|move|p1a: Caterpie|Tackle|p2a: Caterpie",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert speed_range == self.battle.opponent.active.speed_range

    def test_protosynthesis_speed_is_accounted_for_in_speed_range_check(self):
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.user.active.boosts[constants.SPEED] = 1
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        self.battle.opponent.active.stats[constants.SPEED] = 370
        self.battle.opponent.active.volatile_statuses.append("protosynthesisspe")

        messages = [
            "|move|p2a: Pikachu|U-turn|p1a: Caterpie",
            "|-damage|p1a: Caterpie|0 fnt",
            "|faint|p2a: Caterpie",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert 300 == self.battle.opponent.active.speed_range.min  # unchanged

    def test_revival_blessing_makes_this_check_not_happen(self):
        # the bot used revival blessing first, then picked a target in a separate request,
        # so only the opponent's move is in the messages that follow
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.user.last_selected_move = LastUsedMove(
            "caterpie", "revivalblessing", 0
        )
        self.battle.user.reserve = [Pokemon("pikachu", 100)]
        self.battle.user.reserve[0].nickname = "Pikachu"
        speed_range = deepcopy(self.battle.opponent.active.speed_range)

        messages = [
            "|-heal|p1: Pikachu|50/100|[from] move: Revival Blessing",
            "|move|p2a: Caterpie|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|50/100",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert speed_range == self.battle.opponent.active.speed_range

    def test_recharging_makes_this_check_not_happen(self):
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.stats[constants.SPEED] = 100
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "agility", 0)

        messages = [
            "|cant|p1a: Caterpie|recharge",
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|1/100",
            "|upkeep",
            "|turn|7",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert 0 == self.battle.opponent.active.speed_range.min  # unchanged

    def test_hit_self_in_confusion_makes_this_check_not_happen(self):
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.stats[constants.SPEED] = 100
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "agility", 0)

        messages = [
            "|-activate|p1a: Caterpie|confusion",
            "|-damage|p1a: Caterpie|15/100|[from] confusion",
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|1/100",
            "|upkeep",
            "|turn|7",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert 0 == self.battle.opponent.active.speed_range.min  # unchanged

    def test_boosting_speed_after_opponent_does_not_mess_up_speed_range_check(self):
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.stats[constants.SPEED] = 100
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "agility", 0)

        messages = [
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|1/100",
            "|move|p1a: Caterpie|Agility|p1a: Caterpie",
            "|-boost|p1a: Caterpie|spe|2",
            "|upkeep",
            "|turn|7",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert 150 == self.battle.opponent.active.speed_range.min

    def test_boosting_speed_before_opponent_does_not_mess_up_speed_range_check(self):
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.stats[constants.SPEED] = 100
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "agility", 0)

        messages = [
            "|move|p1a: Caterpie|Agility|p1a: Caterpie",
            "|-boost|p1a: Caterpie|spe|2",
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|1/100",
            "|upkeep",
            "|turn|7",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert 150 == self.battle.opponent.active.speed_range.max

    def test_opponent_knocking_out_user_sets_speed_range_if_bot_used_same_priority_move(
        self,
    ):
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.stats[constants.SPEED] = 100
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        messages = [
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|0 fnt",
            "|faint|p1a: Caterpie",
            "|upkeep",
            "|turn|7",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert 150 == self.battle.opponent.active.speed_range.min

    def test_quick_claw_activating_makes_this_check_not_happen(self):
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.stats[constants.SPEED] = 100
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        messages = [
            "|-activate|p2a: Pikachu|item: Quick Claw",
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|0 fnt",
            "|faint|p1a: Caterpie",
            "|upkeep",
            "|turn|7",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert 0 == self.battle.opponent.active.speed_range.min

    def test_quick_claw_nickname_does_not_prevent_this_check(self):
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.stats[constants.SPEED] = 100
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        messages = [
            "|move|p2a: Quick Claw|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|0 fnt",
            "|faint|p1a: Caterpie",
            "|upkeep",
            "|turn|7",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert 150 == self.battle.opponent.active.speed_range.min

    def test_user_knocking_out_opponent_does_nothing(
        self,
    ):
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.stats[constants.SPEED] = 100
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        messages = [
            "|move|p1a: Caterpie|Tackle|p2a: Pikachu",
            "|-damage|p2a: Pikachu|0 fnt",
            "|faint|p2a: Pikachu",
            "|upkeep",
            "|turn|7",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert 0 == self.battle.opponent.active.speed_range.min

    def test_suckerpunch_and_thunderclap_sets_speed_ranges(self):
        # opponent should have min speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.stats[constants.SPEED] = 175

        messages = [
            "|move|p2a: Raging Bolt|Thunderclap|p1a: Kingambit"
            "|-damage|p1a: Kingambit|46/100",
            "|-enditem|p1a: Kingambit|Air Balloon",
            "|move|p1a: Kingambit|Sucker Punch||[still]",
            "|-fail|p1a: Kingambit",
            "|",
            "|upkeep",
            "|turn|7",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert 150 == self.battle.opponent.active.speed_range.min

    def test_sets_minspeed_when_opponent_goes_first(self):
        # opponent should have min speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert (
            self.battle.user.active.stats[constants.SPEED]
            == self.battle.opponent.active.speed_range.min
        )

    def test_sets_maxspeed_when_opponent_goes_first_in_trickroom(self):
        # opponent should have min speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.trick_room = True

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert (
            self.battle.user.active.stats[constants.SPEED]
            == self.battle.opponent.active.speed_range.max
        )

    def test_nothing_happens_with_priority_move_in_trickroom(self):
        # opponent should have min speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.trick_room = True

        messages = [
            "|move|p2a: Caterpie|Aqua Jet|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert float("inf") == self.battle.opponent.active.speed_range.max
        assert 0 == self.battle.opponent.active.speed_range.min

    def test_accounts_for_paralysis_when_calculating_speed_range(self):
        # opponent should have min speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.status = constants.Status.PARALYZED

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        # bot_speed * 2 should be the minspeed it has b/c it went first with paralysis
        expected_min_speed = int(self.battle.user.active.stats[constants.SPEED] * 2)

        assert expected_min_speed == self.battle.opponent.active.speed_range.min

    def test_accounts_for_paralysis_on_bots_side_when_calculating_speed_range(self):
        # opponent should have min speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.user.active.status = constants.Status.PARALYZED

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        # bot_speed / 2 should be the minspeed it has b/c it went first with paralysis
        expected_min_speed = int(self.battle.user.active.stats[constants.SPEED] / 2)

        assert expected_min_speed == self.battle.opponent.active.speed_range.min

    def test_accounts_for_tailwind_on_opponent_side_when_calculating_speed_ranges(self):
        # opponent should have min speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.opponent.side_conditions[constants.TAILWIND] = 1

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        # bot_speed / 2 should be the minspeed it has b/c it went first with tailwind up
        expected_min_speed = int(self.battle.user.active.stats[constants.SPEED] / 2)

        assert expected_min_speed == self.battle.opponent.active.speed_range.min

    def test_accounts_for_tailwind_on_bot_side_when_calculating_speed_ranges(self):
        # opponent should have min speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.user.side_conditions[constants.TAILWIND] = 1

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        # bot_speed * 2 should be the minspeed it has b/c it went first with tailwind up
        expected_min_speed = int(self.battle.user.active.stats[constants.SPEED] * 2)

        assert expected_min_speed == self.battle.opponent.active.speed_range.min

    def test_accounts_for_tailwind_on_both_side_when_calculating_speed_ranges(self):
        # opponent should have min speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.user.side_conditions[constants.TAILWIND] = 1
        self.battle.opponent.side_conditions[constants.TAILWIND] = 1

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        # bot_speed / 2 should be the minspeed it has b/c it went first with tailwind up
        expected_min_speed = int(self.battle.user.active.stats[constants.SPEED] / 2)

        # bot_speed * 2 should be the minspeed it has b/c it went first with tailwind up
        expected_min_speed = int(expected_min_speed * 2)

        assert expected_min_speed == self.battle.opponent.active.speed_range.min

    def test_does_not_set_minspeed_when_opponent_could_have_unburden_activated(self):
        # opponent should have min speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.item = None
        self.battle.opponent.active.name = "hawlucha"  # can possibly have unburden

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert 0 == self.battle.opponent.active.speed_range.min

    def test_sets_maxspeed_when_bot_goes_first(self):
        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150

        messages = [
            "|move|p1a: Caterpie|Stealth Rock|",
            "|move|p2a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert (
            self.battle.user.active.stats[constants.SPEED]
            == self.battle.opponent.active.speed_range.max
        )

    def test_minspeed_is_not_set_when_rain_is_up_and_opponent_can_have_swiftswim(self):
        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.weather = constants.Weather.RAIN
        self.battle.opponent.active.name = "seismitoad"

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert 0 == self.battle.opponent.active.speed_range.min

    def test_minspeed_is_set_when_only_rain_is_up(self):
        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.weather = constants.Weather.RAIN

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert (
            self.battle.user.active.stats[constants.SPEED]
            == self.battle.opponent.active.speed_range.min
        )

    def test_minspeed_is_set_when_rain_is_not_up_but_opponent_could_have_swiftswim(
        self,
    ):
        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.name = "seismitoad"

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert (
            self.battle.user.active.stats[constants.SPEED]
            == self.battle.opponent.active.speed_range.min
        )

    def test_minspeed_is_not_set_when_opponent_has_choicescarf(self):
        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.item = "choicescarf"

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert 0 == self.battle.opponent.active.speed_range.min

    def test_minspeed_is_correctly_set_when_bot_has_choicescarf(self):
        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.user.active.item = "choicescarf"

        messages = [
            "|move|p1a: Caterpie|Stealth Rock|",
            "|move|p2a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert (
            self.battle.user.active.stats[constants.SPEED] * 1.5
            == self.battle.opponent.active.speed_range.max
        )

    def test_minspeed_is_correctly_set_when_bot_has_choicescarf_and_opponent_is_boosted(
        self,
    ):
        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 317
        self.battle.opponent.active.stats[constants.SPEED] = 383
        self.battle.user.active.item = "choicescarf"
        self.battle.opponent.active.boosts[constants.SPEED] = 1

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        # this is meant to show the rounding inherent with way pokemon floors values
        # floor(317 / 1.5) = 211
        # floor(211*1.5) = 316
        expected_speed = int(self.battle.user.active.stats[constants.SPEED] / 1.5)
        expected_speed = int(expected_speed * 1.5)

        assert expected_speed == self.battle.opponent.active.speed_range.min

    def test_minspeed_interaction_with_boosted_speed(self):
        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.opponent.active.boosts[constants.SPEED] = 1

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        # the minspeed should take into account the fact that the opponent has a boost
        # therefore, the minimum (unboosted) speed must be divided by the boost multiplier
        expected_min_speed = int(
            150
            / boost_multiplier_lookup[
                self.battle.opponent.active.boosts[constants.SPEED]
            ]
        )

        assert expected_min_speed == self.battle.opponent.active.speed_range.min

    def test_minspeed_interaction_with_bots_boosted_speed(self):
        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.user.active.boosts[constants.SPEED] = 1

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        # the minspeed should take into account the fact that the opponent has a boost
        # therefore, the minimum (unboosted) speed must be divided by the boost multiplier
        expected_min_speed = int(
            150
            * boost_multiplier_lookup[self.battle.user.active.boosts[constants.SPEED]]
            / boost_multiplier_lookup[
                self.battle.opponent.active.boosts[constants.SPEED]
            ]
        )

        assert expected_min_speed == self.battle.opponent.active.speed_range.min

    def test_minspeed_interaction_with_bot_and_opponents_boosted_speed(self):
        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.user.active.boosts[constants.SPEED] = 1
        self.battle.opponent.active.boosts[constants.SPEED] = 3

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        # the minspeed should take into account the fact that the opponent has a boost
        # therefore, the minimum (unboosted) speed must be divided by the boost multiplier
        expected_min_speed = int(
            150
            * boost_multiplier_lookup[self.battle.user.active.boosts[constants.SPEED]]
            / boost_multiplier_lookup[
                self.battle.opponent.active.boosts[constants.SPEED]
            ]
        )

        assert expected_min_speed == self.battle.opponent.active.speed_range.min

    def test_opponents_unknown_move_is_used_as_a_zero_priority_move(self):
        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150

        messages = [
            "|move|p2a: Caterpie|unknown-move|",
            "|move|p1a: Caterpie|unknown-move|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert 150 == self.battle.opponent.active.speed_range.min

    def test_bots_unknown_move_is_used_as_a_zero_priority_move(self):
        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150

        messages = [
            "|move|p1a: Caterpie|unknown-move|",
            "|move|p2a: Caterpie|unknown-move|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        assert 150 == self.battle.opponent.active.speed_range.max

    def test_opponent_has_unknown_choicescarf_causing_it_to_be_faster(self):
        # Situation:
        #   The opponent's pokemon has a choice scarf but the bot doesn't know that - it only sees it's item as unknown
        #   The choicescarf causes the opponent to go first, when it wouldn't have gone first normally
        #   If the opponent didn't have a choicescarf it COULD still be naturally faster than the bot's pokemon
        #   This means the check_choicescarf function won't assign a choicescarf
        # Expected Result:
        #   min_speed should be set to the bot's speed. The set inferral DOES take into account items when validating
        #   the final speed

        # opponent should have max speed equal to the bot's speed
        self.battle.user.active.stats[constants.SPEED] = 150

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))
        expected_min_speed = 150
        assert expected_min_speed == self.battle.opponent.active.speed_range.min

    def test_opponent_using_grassyglide_in_grassy_terrain_does_not_cause_minspeed_to_be_set(
        self,
    ):
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.field = constants.Terrain.GRASSY

        messages = [
            "|move|p2a: Caterpie|Grassy Glide|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))
        assert 0 == self.battle.opponent.active.speed_range.min

    def test_bot_using_grassyglide_in_grassy_terrain_does_not_cause_maxspeed_to_be_set(
        self,
    ):
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.field = constants.Terrain.GRASSY

        messages = [
            "|move|p1a: Caterpie|Grassy Glide|",
            "|move|p2a: Caterpie|Stealth Rock|",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))
        assert float("inf") == self.battle.opponent.active.speed_range.max

    def test_move_from_magicbounce_after_switching_does_not_set_speed_range(self):
        user_reserve_weedle = Pokemon("Weedle", 100)
        self.battle.user.reserve = [user_reserve_weedle]

        messages = [
            "|switch|p1a: Caterpie|Caterpie, F|255/255",
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|p2a: Caterpie|[from] ability: Magic Bounce",
        ]

        check_speed_ranges(self.battle, parse_lines(messages))

        # speed ranges should be unchanged because this was a switch-in
        assert float("inf") == self.battle.opponent.active.speed_range.max
        assert 0 == self.battle.opponent.active.speed_range.min

    def test_opponent_status_z_move_uses_the_base_move_priority(self):
        # Baby-Doll Eyes has +1 priority, so moving first says nothing about speed
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)
        speed_range = deepcopy(self.battle.opponent.active.speed_range)

        messages = [
            "|-zpower|p2a: Caterpie",
            "|move|p2a: Caterpie|Z-Baby-Doll Eyes|p1a: Caterpie|[anim]Baby-Doll Eyes",
            "|move|p1a: Caterpie|Tackle|p2a: Caterpie",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert speed_range == self.battle.opponent.active.speed_range

    def test_opponent_damaging_z_move_skips_the_check(self):
        # the priority of the move that Inferno Overdrive came from is unknown
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)
        speed_range = deepcopy(self.battle.opponent.active.speed_range)

        messages = [
            "|-zpower|p2a: Caterpie",
            "|move|p2a: Caterpie|Inferno Overdrive|p1a: Caterpie|[zeffect]",
            "|move|p1a: Caterpie|Tackle|p2a: Caterpie",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert speed_range == self.battle.opponent.active.speed_range

    def test_bot_damaging_z_move_uses_the_selected_move_priority(self):
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        messages = [
            "|-zpower|p1a: Caterpie",
            "|move|p1a: Caterpie|Breakneck Blitz|p2a: Caterpie|[zeffect]",
            "|move|p2a: Caterpie|Tackle|p1a: Caterpie",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert 150 == self.battle.opponent.active.speed_range.max

    def test_bot_damaging_z_move_from_priority_move_skips_the_check(self):
        self.battle.user.active.stats[constants.SPEED] = 150
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "quickattack", 0)
        speed_range = deepcopy(self.battle.opponent.active.speed_range)

        messages = [
            "|-zpower|p1a: Caterpie",
            "|move|p1a: Caterpie|Breakneck Blitz|p2a: Caterpie|[zeffect]",
            "|move|p2a: Caterpie|Tackle|p1a: Caterpie",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert speed_range == self.battle.opponent.active.speed_range

    def test_opponent_ditto_makes_this_check_not_happen(self):
        self.battle.opponent.active = Pokemon("ditto", 100)
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)
        speed_range = deepcopy(self.battle.opponent.active.speed_range)

        messages = [
            "|move|p2a: Ditto|Transform|p1a: Caterpie",
            "|-transform|p2a: Ditto|p1a: Caterpie",
            "|move|p1a: Caterpie|Tackle|p2a: Ditto",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert speed_range == self.battle.opponent.active.speed_range

    def test_bot_ditto_makes_this_check_not_happen(self):
        self.battle.user.active = Pokemon("ditto", 100)
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.user.last_selected_move = LastUsedMove("ditto", "transform", 0)
        speed_range = deepcopy(self.battle.opponent.active.speed_range)

        messages = [
            "|move|p2a: Caterpie|Tackle|p1a: Ditto",
            "|move|p1a: Ditto|Transform|p2a: Caterpie",
            "|-transform|p1a: Ditto|p2a: Caterpie",
        ]
        check_speed_ranges(self.battle, parse_lines(messages))
        assert speed_range == self.battle.opponent.active.speed_range


class TestGuessChoiceScarf:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("caterpie", 100)
        self.battle.user.active = self.user_active

        self.username = "CoolUsername"

        self.battle.username = self.username

    def test_fainting_pkmn_with_priority_modified_does_not_infer_scarf(self):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )
        self.battle.user.active.ability = "myceliummight"
        self.battle.user.active.name = "toedscruel"
        self.battle.user.last_selected_move = LastUsedMove("toedscruel", "toxic", 0)

        messages = [
            "|move|p2a: Porygon2|Ice Beam|p1a: Toedscruel",
            "|-supereffective|p1a: Toedscruel",
            "|-damage|p1a: Toedscruel|0 fnt",
            "|faint|p1a: Toedscruel",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_guess_choicescarf_when_user_slowstart_halves_its_speed(self):
        # regigigas with slowstart is slower than it's stats suggest
        self.battle.user.active.stats[constants.SPEED] = (
            210  # without slowstart, faster than max speed caterpie (207)
        )
        self.battle.user.active.volatile_statuses.append(constants.SLOW_START)

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_guess_choicescarf_when_user_paralysis_quarters_speed_in_gen5(
        self,
    ):
        # paralysis quarters speed before gen7: 420 / 4 = 105, slower than max speed caterpie (207)
        self.battle.generation = "gen5"
        self.battle.user.active.stats[constants.SPEED] = 420
        self.battle.user.active.status = constants.Status.PARALYZED

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_guesses_choicescarf_when_user_paralysis_halves_speed_in_gen9(self):
        # paralysis halves speed from gen7: 420 / 2 = 210, faster than max speed caterpie (207)
        self.battle.user.active.stats[constants.SPEED] = 420
        self.battle.user.active.status = constants.Status.PARALYZED

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert "choicescarf" == self.battle.opponent.active.item

    def test_does_not_guess_choicescarf_when_neutralizing_gas_is_active(self):
        self.battle.user.active.stats[constants.SPEED] = 210
        self.battle.user.active.ability = "neutralizinggas"

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_guesses_choicescarf_when_opponent_should_always_be_slower(self):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert "choicescarf" == self.battle.opponent.active.item

    def test_guesses_choicescarf_when_enemy_knocks_out_user(self):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)
        messages = [
            "|move|p2a: Caterpie|Tackle| p1a: Caterpie",
            "|-damage|p1a: Caterpie|0 fnt",
            "|faint|p1a: Forretress",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert "choicescarf" == self.battle.opponent.active.item

    def test_does_not_guess_choicescarf_when_user_hits_self_in_confusion(self):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)
        messages = [
            "|-activate|p1a: Caterpie|confusion",
            "|-damage|p1a: Caterpie|15/100|[from] confusion",
            "|move|p2a: Caterpie|Tackle| p1a: Caterpie",
            "|-damage|p1a: Caterpie|0 fnt",
            "|faint|p1a: Forretress",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_guess_choicescarf_when_opponent_knocks_out_user_with_priority_move(
        self,
    ):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)
        messages = [
            "|move|p2a: Caterpie|Quick Attack| p1a: Caterpie",
            "|-damage|p1a: Caterpie|0 fnt",
            "|faint|p1a: Caterpie",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_guess_choicescarf_when_user_recharged(
        self,
    ):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )
        messages = [
            "|cant|p1a: Caterpie|recharge",
            "|move|p2a: Caterpie|Tackle| p1a: Caterpie",
            "|-damage|p1a: Caterpie|0 fnt",
            "|faint|p1a: Caterpie",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_guess_choicescarf_when_opponent_could_have_prankster(self):
        self.battle.opponent.active.name = "grimmsnarl"  # grimmsnarl could have prankster - it's non-damaging moves get +1 priority
        self.battle.user.active.stats[constants.SPEED] = (
            245  # opponent's speed should not be greater than 240 (max speed grimmsnarl)
        )

        messages = [
            "|move|p2a: Grimmsnarl|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    @pytest.mark.parametrize(
        "move_name,expected_item",
        [
            # triage gives healing moves +3 priority, so going first says nothing about speed
            ("Draining Kiss", constants.UNKNOWN_ITEM),
            ("Play Rough", "choicescarf"),
        ],
    )
    def test_choicescarf_guess_when_opponent_could_have_triage(
        self, move_name, expected_item
    ):
        self.battle.opponent.active.name = "comfey"
        self.battle.user.active.stats[constants.SPEED] = (
            330  # opponent's speed should not be greater than 328 (max speed comfey)
        )

        messages = [
            "|move|p2a: Comfey|{}|".format(move_name),
            "|move|p1a: Caterpie|Tackle|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert expected_item == self.battle.opponent.active.item

    @pytest.mark.parametrize(
        "move_name,expected_item",
        [
            # gale wings gives flying moves +1 priority, so going first says nothing about speed
            ("Brave Bird", constants.UNKNOWN_ITEM),
            ("Flare Blitz", "choicescarf"),
        ],
    )
    def test_choicescarf_guess_when_opponent_could_have_galewings(
        self, move_name, expected_item
    ):
        self.battle.opponent.active.name = "talonflame"
        self.battle.user.active.stats[constants.SPEED] = (
            390  # opponent's speed should not be greater than 386 (max speed talonflame)
        )

        messages = [
            "|move|p2a: Talonflame|{}|".format(move_name),
            "|move|p1a: Caterpie|Tackle|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert expected_item == self.battle.opponent.active.item

    def test_does_not_guess_choicescarf_when_opponent_is_speed_boosted(self):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )
        self.battle.opponent.active.boosts[constants.SPEED] = 1

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_guess_choicescarf_when_opponent_uses_grassyglide_in_grassy_terrain(
        self,
    ):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )
        self.battle.field = constants.Terrain.GRASSY

        messages = [
            "|move|p2a: Caterpie|Grassy Glide|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_guess_choicescarf_when_bot_is_speed_unboosted(self):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )
        self.battle.user.active.boosts[constants.SPEED] = -1

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_guess_scarf_in_trickroom(self):
        self.battle.trick_room = True
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_guess_scarf_under_trickroom_when_opponent_could_be_slower(self):
        self.battle.trick_room = True
        self.battle.user.active.stats[constants.SPEED] = (
            205  # opponent caterpie speed is 113 - 207
        )

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_guesses_scarf_in_trickroom_when_opponent_cannot_be_slower(self):
        self.battle.trick_room = True
        self.battle.user.active.stats[constants.SPEED] = (
            110  # opponent caterpie speed is 113 - 207
        )

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert "choicescarf" == self.battle.opponent.active.item

    def test_unknown_moves_defaults_to_0_priority(self):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )

        messages = [
            "|move|p2a: Caterpie|unknown-move|",
            "|move|p1a: Caterpie|unknown-move|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert "choicescarf" == self.battle.opponent.active.item

    def test_priority_move_with_unknown_move_does_not_cause_guess(self):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )

        messages = [
            "|move|p2a: Caterpie|Quick Attack|",
            "|move|p1a: Caterpie|unknown-move|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_guess_item_when_bot_moves_first(self):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )

        messages = [
            "|move|p1a: Caterpie|Stealth Rock|",
            "|move|p2a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_guess_item_when_moves_are_different_priority(self):
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )

        messages = [
            "|move|p2a: Caterpie|Quick Attack|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_guess_item_when_opponent_can_be_faster(self):
        self.battle.user.active.stats[constants.SPEED] = (
            200  # opponent's speed can be 207 (max speed caterpie)
        )

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_swiftswim_causing_opponent_to_be_faster_results_in_not_guessing_choicescarf(
        self,
    ):
        self.battle.opponent.active.ability = "swiftswim"
        self.battle.weather = constants.Weather.RAIN
        self.battle.user.active.stats[constants.SPEED] = (
            300  # opponent's speed can be 414 (max speed caterpie plus swiftswim)
        )

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_pokemon_possibly_having_swiftswim_in_rain_does_not_result_in_a_choicescarf_guess(
        self,
    ):
        self.battle.opponent.active.name = "seismitoad"  # can have swiftswim
        self.battle.weather = constants.Weather.RAIN
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed can be 414 (max speed caterpie plus swiftswim)
        )

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_seismitoad_choicescarf_is_guessed_when_ability_has_been_revealed(self):
        self.battle.opponent.active.name = (
            "seismitoad"  # set ID so lookup says it has swiftswim
        )
        self.battle.opponent.active.ability = "waterabsorb"  # but ability has been revealed so if it is faster a choice item should be inferred
        self.battle.weather = constants.Weather.RAIN
        self.battle.user.active.stats[constants.SPEED] = (
            300  # opponent's speed can be 414 (max speed caterpie plus swiftswim). Yes it is still a caterpie
        )

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert "choicescarf" == self.battle.opponent.active.item

    def test_possible_surgesurfer_does_not_result_in_scarf_inferral(self):
        self.battle.opponent.active.name = (
            "raichualola"  # set ID so lookup says it has surgesurfer
        )
        self.battle.field = constants.Terrain.ELECTRIC
        self.battle.user.active.stats[constants.SPEED] = (
            300  # opponent's speed can be 414 (max speed caterpie plus swiftswim). Yes it is still a caterpie
        )

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_surgesurfer_pokemon_choice_item_is_guessed_if_ability_is_revealed_to_be_otherwise(
        self,
    ):
        self.battle.opponent.active.name = (
            "raichualola"  # set ID so lookup says it has surgesurfer
        )
        self.battle.opponent.active.ability = "some_weird_ability"
        self.battle.field = constants.Terrain.ELECTRIC
        self.battle.user.active.stats[constants.SPEED] = (
            300  # opponent's speed can be 414 (max speed caterpie plus swiftswim). Yes it is still a caterpie
        )

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert "choicescarf" == self.battle.opponent.active.item

    def test_pokemon_with_possible_quickfeet_does_not_have_choice_scarf_inferred(self):
        self.battle.opponent.active.name = (
            "ursaring"  # set ID so lookup says it has quickfeet
        )
        self.battle.opponent.active.status = constants.Status.PARALYZED
        self.battle.user.active.stats[constants.SPEED] = 210

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_pokemon_with_possible_quickfeet_does_have_choice_scarf_inferred_if_ability_revealed_to_something_else(
        self,
    ):
        self.battle.opponent.active.name = (
            "ursaring"  # set ID so lookup says it has quickfeet
        )
        self.battle.opponent.active.ability = (
            "some_other_ability"  # ability cant be quickfeet
        )
        self.battle.opponent.active.status = constants.Status.PARALYZED
        self.battle.user.active.stats[constants.SPEED] = 210

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert "choicescarf" == self.battle.opponent.active.item

    def test_does_not_guess_choicescarf_when_item_is_none(self):
        self.battle.opponent.active.item = None
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert None is self.battle.opponent.active.item

    def test_does_not_guess_choicescarf_when_item_is_known(self):
        self.battle.opponent.active.item = "leftovers"
        self.battle.user.active.stats[constants.SPEED] = (
            210  # opponent's speed should not be greater than 207 (max speed caterpie)
        )

        messages = [
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert "leftovers" == self.battle.opponent.active.item

    def test_uses_randombattle_spread_when_guessing_for_randombattle(self):
        self.battle.mode = RandomBattleMode()

        # opponent's speed should be 193 WITHOUT a choicescarf
        # HOWEVER, max-speed should still outspeed this value
        self.battle.user.active.stats[constants.SPEED] = 195

        self.opponent_active = Pokemon(
            "floetteeternal", 80
        )  # randombattle level for Floette-E
        self.battle.opponent.active = self.opponent_active

        messages = [
            "|move|p2a: Floette-Eternal|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert "choicescarf" == self.battle.opponent.active.item

    def test_choicescarf_is_not_checked_when_switching_happens(self):
        self.battle.user.active.stats[constants.SPEED] = 210
        user_reserve_weedle = Pokemon("Weedle", 100)
        user_reserve_weedle.stats[constants.SPEED] = 75
        self.battle.user.reserve = [user_reserve_weedle]

        messages = [
            "|switch|p1a: Caterpie|Caterpie, F|255/255",
            "|move|p2a: Caterpie|Stealth Rock|",
            "|move|p1a: Caterpie|Stealth Rock|p2a: Caterpie|[from] ability: Magic Bounce",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_opponent_damaging_z_move_does_not_infer_scarf(self):
        # max speed caterpie is 207, but Inferno Overdrive may have come from a priority move
        self.battle.user.active.stats[constants.SPEED] = 210
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        messages = [
            "|-zpower|p2a: Caterpie",
            "|move|p2a: Caterpie|Inferno Overdrive|p1a: Caterpie|[zeffect]",
            "|move|p1a: Caterpie|Tackle|p2a: Caterpie",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_opponent_ditto_does_not_infer_scarf(self):
        # ditto can go first with quick powder instead of a choicescarf
        self.battle.opponent.active = Pokemon("ditto", 100)
        self.battle.user.active.stats[constants.SPEED] = 300
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        messages = [
            "|move|p2a: Ditto|Transform|p1a: Caterpie",
            "|-transform|p2a: Ditto|p1a: Caterpie",
            "|move|p1a: Caterpie|Tackle|p2a: Ditto",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_infers_scarf_when_opponent_could_not_have_gone_first(self):
        # max speed caterpie is 207
        self.battle.user.active.stats[constants.SPEED] = 210
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        messages = [
            "|move|p2a: Caterpie|Tackle|p1a: Caterpie",
            "|move|p1a: Caterpie|Tackle|p2a: Caterpie",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert "choicescarf" == self.battle.opponent.active.item

    def test_does_not_infer_scarf_after_revival_blessing_split_the_turn(self):
        # the bot used revival blessing first, then picked a target in a separate request,
        # so only the opponent's move is in the messages that follow
        self.battle.user.active.stats[constants.SPEED] = 210
        self.battle.user.last_selected_move = LastUsedMove(
            "caterpie", "revivalblessing", 0
        )
        self.battle.user.reserve = [Pokemon("pikachu", 100)]
        self.battle.user.reserve[0].nickname = "Pikachu"

        messages = [
            "|-heal|p1: Pikachu|50/100|[from] move: Revival Blessing",
            "|move|p2a: Caterpie|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|50/100",
            "|upkeep",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_infer_scarf_when_quick_draw_activates(self):
        # quick draw is an ability, so the opponent's item is still unknown
        self.battle.user.active.stats[constants.SPEED] = 210
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        messages = [
            "|-activate|p2a: Caterpie|ability: Quick Draw",
            "|move|p2a: Caterpie|Tackle|p1a: Caterpie",
            "|move|p1a: Caterpie|Tackle|p2a: Caterpie",
        ]

        check_choicescarf(self.battle, parse_lines(messages))

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item


class TestCheckHeavyDutyBoots:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None
        self.opponent_reserve_pkmn = Pokemon("weedle", 100)
        self.battle.opponent.reserve.append(self.opponent_reserve_pkmn)
        self.battle.opponent.active.item = constants.UNKNOWN_ITEM

        self.user_active = Pokemon("caterpie", 100)
        self.battle.user.active = self.user_active

        self.user_reserve_pkmn = Pokemon("weedle", 100)
        self.battle.user.reserve.append(self.user_reserve_pkmn)
        self.battle.user.active.item = constants.UNKNOWN_ITEM

        self.username = "CoolUsername"

        self.battle.username = self.username
        self.battle.generation = "gen9"

    def test_basic_case_of_switching_in_and_not_taking_damage_sets_heavydutyboots(self):
        self.battle.opponent.side_conditions[constants.STEALTH_ROCK] = 1
        self.battle.msg_list = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Weedle|90/100",
        ]

        process_battle_updates(self.battle)

        assert "heavydutyboots" == self.battle.opponent.active.item

    def test_parser_deals_with_empty_line(self):
        self.battle.opponent.side_conditions[constants.STEALTH_ROCK] = 1
        self.battle.msg_list = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Weedle|90/100",
            "",
        ]

        process_battle_updates(self.battle)

        assert "heavydutyboots" == self.battle.opponent.active.item

    def test_parser_deals_with_empty_line_with_toxicspikes(self):
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1
        self.battle.msg_list = [
            "|switch|p2a: Pikachu|Pikachu, M|100/100",
            "",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Pikachu|90/100",
            "",
        ]

        process_battle_updates(self.battle)

        assert "heavydutyboots" == self.battle.opponent.active.item

    def test_having_an_item_bypasses_this_check(self):
        self.battle.opponent.side_conditions[constants.STEALTH_ROCK] = 1
        self.battle.opponent.active.item = None
        messages = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Weedle|90/100",
        ]

        check_heavydutyboots(self.battle, parse_lines(messages))

        assert None is self.battle.opponent.active.item

    def test_double_switch_where_other_side_takes_damage_does_not_set_hdb_for_the_first_side(
        self,
    ):
        self.battle.opponent.side_conditions[constants.STEALTH_ROCK] = 1
        self.battle.msg_list = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|switch|p1a: Weedle|Weedle, M|100/100",
            "|-damage|p1a: Weedle|88/100|[from] Stealth Rock",
        ]

        process_battle_updates(self.battle)

        assert "heavydutyboots" == self.battle.opponent.active.item

    def test_basic_case_of_switching_in_and_taking_damage_does_not_set_heavydutyboots(
        self,
    ):
        self.battle.opponent.side_conditions[constants.STEALTH_ROCK] = 1
        self.battle.msg_list = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|-damage|p2a: Weedle|88/100|[from] Stealth Rock"
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Weedle|78/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_basic_case_of_switching_in_and_taking_damage_sets_heavydutyboots_to_impossible(
        self,
    ):
        self.battle.opponent.side_conditions[constants.STEALTH_ROCK] = 1
        self.battle.msg_list = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|-damage|p2a: Weedle|88/100|[from] Stealth Rock"
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Weedle|78/100",
        ]

        process_battle_updates(self.battle)

        assert (
            constants.HEAVY_DUTY_BOOTS in self.battle.opponent.active.impossible_items
        )

    def test_not_taking_damage_from_spikes_sets_heavydutyboots(self):
        self.battle.opponent.side_conditions[constants.SPIKES] = 1
        self.battle.msg_list = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Weedle|78/100",
        ]

        process_battle_updates(self.battle)

        assert "heavydutyboots" == self.battle.opponent.active.item

    def test_taking_damage_from_spikes_does_not_set_heavydutyboots(self):
        self.battle.opponent.side_conditions[constants.SPIKES] = 1
        self.battle.msg_list = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|-damage|p2a: Weedle|88/100|[from] Spikes" "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Weedle|78/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_taking_damage_from_spikes_sets_heavydutyboots_to_impossible(self):
        self.battle.opponent.side_conditions[constants.SPIKES] = 1
        self.battle.msg_list = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|-damage|p2a: Weedle|88/100|[from] Spikes" "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Weedle|78/100",
        ]

        process_battle_updates(self.battle)

        assert (
            constants.HEAVY_DUTY_BOOTS in self.battle.opponent.active.impossible_items
        )

    def test_not_getting_poisoned_by_toxicspikes_sets_heavydutyboots(self):
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1
        self.battle.opponent.active = Pokemon("pikachu", 100)
        self.battle.msg_list = [
            "|switch|p2a: Pikachu|Pikachu, M|100/100",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Pikachu|78/100",
        ]

        process_battle_updates(self.battle)

        assert "heavydutyboots" == self.battle.opponent.active.item

    def test_comatose_does_not_trigger_heavydutyboots_check_on_toxicspikes(self):
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1
        self.battle.msg_list = [
            "|switch|p2a: Komala|Komala, F|100/100",
            "|-ability|p2a: Komala|Comatose",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_purifyingsalt_does_not_trigger_heavydutyboots_check_on_toxicspikes(self):
        # purifying salt is not announced on switch-in
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1
        self.battle.msg_list = [
            "|switch|p2a: Garganacl|Garganacl, M|100/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_not_getting_poisoned_by_toxicspikes_does_not_set_heavydutyboots_if_already_poisoned(
        self,
    ):
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1
        pikachu = Pokemon("pikachu", 100)
        pikachu.status = constants.Status.POISON
        self.battle.opponent.reserve.append(pikachu)
        self.battle.msg_list = [
            "|switch|p2a: Pikachu|Pikachu, M|100/100 psn",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Pikachu|78/100 psn",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_infer_headydutyboots_if_levitate_is_possible_with_tspikes(self):
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1
        self.battle.opponent.active = Pokemon("azelf", 100)
        self.battle.msg_list = [
            "|switch|p2a: Azelf|Azelf, M|100/100",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Azelf|78/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_does_not_infer_headydutyboots_if_levitate_is_possible_with_spikes(self):
        self.battle.opponent.side_conditions[constants.SPIKES] = 1
        self.battle.opponent.active = Pokemon("azelf", 100)
        self.battle.msg_list = [
            "|switch|p2a: Azelf|Azelf, M|100/100",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Azelf|78/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_getting_poisoned_by_two_layers_of_toxicspikes_does_not_set_heavydutyboots(
        self,
    ):
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1
        self.battle.opponent.active = Pokemon("pikachu", 100)
        self.battle.msg_list = [
            "|switch|p2a: Pikachu|Pikachu, M|100/100",
            "|-status|p2a: Pikachu|tox",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Pikachu|78/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_getting_toxiced_by_toxic_afterwards_still_sets_heavydutyboots(self):
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1
        self.battle.opponent.active = Pokemon("pikachu", 100)
        self.battle.msg_list = [
            "|switch|p2a: Pikachu|Pikachu, M|100/100",
            "|move|p1a: Caterpie|Toxic",
            "|-status|p2a: Pikachu|tox",
        ]

        process_battle_updates(self.battle)

        assert "heavydutyboots" == self.battle.opponent.active.item

    def test_toxicorb_poisoning_at_the_end_of_the_turn_does_not_infer_heavydutyboots(
        self,
    ):
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1
        self.battle.msg_list = [
            "|switch|p1a: Pikachu|Pikachu, M|100/100",
            "|switch|p2a: Pikachu|Pikachu, M|100/100",
            "|",
            "|-status|p2a: Pikachu|tox|[from] item: Toxic Orb",
        ]

        process_battle_updates(self.battle)

        assert "toxicorb" == self.battle.opponent.active.item

    def test_having_airballoon_does_notcause_a_heavydutyboost_inferral(self):
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1

        self.battle.msg_list = [
            "|switch|p2a: Pikachu|Pikachu, M|100/100",
            "|-item|p2a: Pikachu|Air Balloon",
        ]

        process_battle_updates(self.battle)

        assert "airballoon" == self.battle.opponent.active.item

    def test_flying_type_does_not_trigger_heavydutyboots_check_on_toxicspikes(self):
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1

        self.battle.msg_list = [
            "|switch|p2a: Pidgey|Pidgey, M|100/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_tera_flying_type_does_not_trigger_heavydutyboots_check_on_toxicspikes(
        self,
    ):
        caterpie = Pokemon("caterpie", 100)
        caterpie.types = ["normal", "water"]
        caterpie.tera_type = "flying"
        caterpie.terastallized = True
        self.battle.opponent.reserve.append(caterpie)
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1

        self.battle.msg_list = [
            "|switch|p2a: Caterpie|Caterpie, M|100/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_tera_flying_type_does_not_trigger_heavydutyboots_check_on_spikes(
        self,
    ):
        caterpie = Pokemon("caterpie", 100)
        caterpie.types = ["normal", "water"]
        caterpie.tera_type = "flying"
        caterpie.terastallized = True
        self.battle.opponent.reserve.append(caterpie)
        self.battle.opponent.side_conditions[constants.SPIKES] = 1

        self.battle.msg_list = [
            "|switch|p2a: Caterpie|Caterpie, M|100/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_tera_steel_type_does_not_trigger_heavydutyboots_check_on_toxicspikes(self):
        caterpie = Pokemon("caterpie", 100)
        caterpie.types = ["normal", "water"]
        caterpie.tera_type = "steel"
        caterpie.terastallized = True
        self.battle.opponent.reserve.append(caterpie)
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1

        self.battle.msg_list = [
            "|switch|p2a: Caterpie|Caterpie, M|100/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_getting_poisoned_by_toxicspikes_does_not_set_heavydutyboots(self):
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1
        self.battle.opponent.active = Pokemon("pikachu", 100)
        self.battle.msg_list = [
            "|switch|p2a: Pikachu|Pikachu, M|100/100",
            "|-status|p2a: Pikachu|psn",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Pikachu|78/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_nothing_is_set_when_there_are_no_hazards_on_the_field(self):
        self.battle.msg_list = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Weedle|78/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_pokemon_that_could_have_magicguard_does_not_set_heavydutyboots_when_no_damage_is_taken(
        self,
    ):
        # clefable could have magicguard so HDB should not be set even though no damage was taken on switch
        self.battle.opponent.active = Pokemon("Clefable", 100)
        self.battle.msg_list = [
            "|switch|p2a: Clefable|Clefable, M|100/100",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Clefable|78/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_being_caught_in_stickyweb_does_not_set_set_heavydutyboots(self):
        self.battle.opponent.side_conditions[constants.STICKY_WEB] = 1
        self.battle.msg_list = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|-activate|p2a: Weedle|move: Sticky Web",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Weedle|78/100",
        ]

        process_battle_updates(self.battle)

        assert constants.UNKNOWN_ITEM == self.battle.opponent.active.item

    def test_being_caught_in_stickyweb_sets_heavydutyboots_to_impossible(self):
        self.battle.opponent.side_conditions[constants.STICKY_WEB] = 1
        self.battle.msg_list = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|-activate|p2a: Weedle|move: Sticky Web",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Weedle|78/100",
        ]

        process_battle_updates(self.battle)

        assert (
            constants.HEAVY_DUTY_BOOTS in self.battle.opponent.active.impossible_items
        )

    def test_not_being_caught_in_stickyweb_sets_item_to_heavydutyboots(self):
        self.battle.opponent.side_conditions[constants.STICKY_WEB] = 1
        self.battle.msg_list = [
            "|switch|p2a: Weedle|Weedle, M|100/100",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Weedle|78/100",
        ]

        process_battle_updates(self.battle)

        assert "heavydutyboots" == self.battle.opponent.active.item

    def test_not_taking_spikes_with_possible_magicguard_does_not_set_heavydutyboots(
        self,
    ):
        self.battle.opponent.side_conditions[constants.SPIKES] = 1
        self.battle.opponent.reserve.append(Pokemon("Clefable", 100))
        self.battle.msg_list = [
            "|switch|p2a: Clefable|Clefable, M|100/100",
            "|move|p1a: Caterpie|Tackle",
            "|-damage|p2a: Clefable|78/100",
        ]

        process_battle_updates(self.battle)

        assert "heavydutyboots" != self.battle.opponent.active.item
        assert "heavydutyboots" not in self.battle.opponent.active.impossible_items


class TestRemoveItem:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

        self.username = "CoolUsername"

        self.battle.username = self.username

    def test_adds_unburden_when_appropriate(self):
        self.battle.opponent.active.name = "hawlucha"
        self.battle.opponent.active.item = "sitrusberry"
        split_msg = ["", "-enditem", "p2a: Hawlucha", "Sitrus Berry"]

        remove_item(self.battle, parse_as(protocol_messages.EndItem, split_msg))
        assert "unburden" in self.battle.opponent.active.volatile_statuses

    def test_basic_removes_item(self):
        self.battle.opponent.active.item = "airballoon"
        split_msg = ["", "-enditem", "p2a: Caterpie", "Air Balloon"]

        remove_item(self.battle, parse_as(protocol_messages.EndItem, split_msg))
        assert None is self.battle.opponent.active.item

    def test_sets_removed_item_when_item_ends(self):
        self.battle.opponent.active.item = "airballoon"
        split_msg = ["", "-enditem", "p2a: Caterpie", "Air Balloon"]

        remove_item(self.battle, parse_as(protocol_messages.EndItem, split_msg))
        assert "airballoon" == self.battle.opponent.active.removed_item


class TestImmune:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

        self.username = "CoolUsername"

        self.battle.username = self.username

    def test_randbats_does_not_infer_zoroark_from_tera_immunity_on_judgment(self):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )
        self.battle.opponent.reserve = []

        self.battle.opponent.active = Pokemon("enamorustherian", 83)
        self.battle.opponent.active.tera_type = "ground"
        self.battle.opponent.active.terastallized = True

        self.battle.user.active = Pokemon("arceuselectric", 70)
        self.battle.user.last_used_move = LastUsedMove("arceuselectric", "judgment", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Enamorus-Therian",
        ]
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        # tera-type renders immune to electric-judgment
        # make sure no zoroark-hisui is inferred here thinking judgment is a normal type
        assert "enamorustherian" == self.battle.opponent.active.name
        assert 0 == len(self.battle.opponent.reserve)

    def test_randbats_infer_zoroark_from_immunity_when_in_reserves(self):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )

        self.battle.opponent.reserve = [Pokemon("zoroarkhisui", 80)]
        self.battle.opponent.reserve[0].add_move("nastyplot")

        self.battle.opponent.active = Pokemon("gyarados", 100)
        self.battle.opponent.active.add_move("terablast")
        self.battle.opponent.active.moves_used_since_switch_in.add("terablast")
        self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK] = 2

        self.battle.user.last_used_move = LastUsedMove("weedle", "shadowball", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Gyarados",
        ]
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        assert "zoroarkhisui" == self.battle.opponent.active.name
        assert 100 != self.battle.opponent.active.level

        # nastyplot was previously revealed on zoroarkhisui
        # terablast was used by gyarados since switching in, but should be re-associated with zoroarkhisui
        assert [
            Move("nastyplot"),
            Move("terablast"),
        ] == self.battle.opponent.active.moves
        # the boosts that existed on gyarados should be on the active zoroarkhisui now
        assert {constants.SPECIAL_ATTACK: 2} == dict(self.battle.opponent.active.boosts)

        assert 1 == len(self.battle.opponent.reserve)
        assert "gyarados" == self.battle.opponent.reserve[0].name
        # terablast was used by gyarados since switching in so it should be dis-associated with gyarados
        assert [] == self.battle.opponent.reserve[0].moves
        assert {} == dict(self.battle.opponent.reserve[0].boosts)

    def test_randbats_infer_zoroarkhisui_from_immunity_when_not_in_reserves(self):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )
        self.battle.opponent.reserve = []

        self.battle.opponent.active = Pokemon("gyarados", 100)
        self.battle.opponent.active.add_move("terablast")
        self.battle.opponent.active.moves_used_since_switch_in.add("terablast")
        self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK] = 2

        self.battle.user.last_used_move = LastUsedMove("weedle", "shadowball", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Gyarados",
        ]
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        assert "zoroarkhisui" == self.battle.opponent.active.name
        assert 100 != self.battle.opponent.active.level

        assert [Move("terablast")] == self.battle.opponent.active.moves
        assert {constants.SPECIAL_ATTACK: 2} == dict(self.battle.opponent.active.boosts)

        assert 1 == len(self.battle.opponent.reserve)
        assert "gyarados" == self.battle.opponent.reserve[0].name
        assert [] == self.battle.opponent.reserve[0].moves
        assert {} == dict(self.battle.opponent.reserve[0].boosts)

    def test_randbats_infer_zoroark_from_immunity_when_not_in_reserves(self):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )
        self.battle.opponent.reserve = []

        self.battle.opponent.active = Pokemon("gyarados", 100)
        self.battle.opponent.active.add_move("terablast")
        self.battle.opponent.active.moves_used_since_switch_in.add("terablast")
        self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK] = 2

        self.battle.user.last_used_move = LastUsedMove("weedle", "psychic", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Gyarados",
        ]
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        assert "zoroark" == self.battle.opponent.active.name
        assert 100 != self.battle.opponent.active.level

        assert [Move("terablast")] == self.battle.opponent.active.moves
        assert {constants.SPECIAL_ATTACK: 2} == dict(self.battle.opponent.active.boosts)

        assert 1 == len(self.battle.opponent.reserve)
        assert "gyarados" == self.battle.opponent.reserve[0].name
        assert [] == self.battle.opponent.reserve[0].moves
        assert {} == dict(self.battle.opponent.reserve[0].boosts)

    @pytest.mark.parametrize("move", ["endeavor", "dreameater", "synchronoise"])
    def test_randbats_does_not_infer_zoroark_from_non_type_immunity(self, move):
        # e.g. endeavor gets '-immune' when the target's HP is not higher than the user's
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )
        self.battle.opponent.reserve = []

        self.battle.opponent.active = Pokemon("glalie", 100)
        self.battle.user.active.hp = 1

        self.battle.user.last_used_move = LastUsedMove("weedle", move, 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Glalie",
        ]
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        assert "glalie" == self.battle.opponent.active.name
        assert 0 == len(self.battle.opponent.reserve)

    def test_gen4_does_not_infer_zoroark(self):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen4"
        self.battle.mode.datasets.initialize(FormatSpec.from_format_string("gen4"))
        self.battle.opponent.reserve = []

        self.battle.opponent.active = Pokemon("gyarados", 100)
        self.battle.opponent.active.add_move("terablast")
        self.battle.opponent.active.moves_used_since_switch_in.add("terablast")
        self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK] = 2

        self.battle.user.last_used_move = LastUsedMove("weedle", "psychic", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Gyarados",
        ]
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        assert "gyarados" == self.battle.opponent.active.name
        assert 0 == len(self.battle.opponent.reserve)

    def test_gen5_does_not_infer_zoroark_hisui(self):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen5"
        self.battle.mode.datasets.initialize(FormatSpec.from_format_string("gen5"))
        self.battle.opponent.reserve = []

        self.battle.opponent.active = Pokemon("gyarados", 100)
        self.battle.opponent.active.add_move("terablast")
        self.battle.opponent.active.moves_used_since_switch_in.add("terablast")
        self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK] = 2

        self.battle.user.last_used_move = LastUsedMove("weedle", "tackle", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Gyarados",
        ]
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        assert "gyarados" == self.battle.opponent.active.name
        assert 0 == len(self.battle.opponent.reserve)

    def test_does_not_infer_zoroark_if_pkmn_terastallized_to_gain_immunity(self):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )
        self.battle.opponent.reserve = []

        self.battle.opponent.active = Pokemon("gyarados", 100)
        self.battle.opponent.active.terastallized = True
        self.battle.opponent.active.tera_type = "dark"

        self.battle.user.last_used_move = LastUsedMove("weedle", "psychic", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Gyarados",
        ]
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        assert "gyarados" == self.battle.opponent.active.name
        assert 0 == len(self.battle.opponent.reserve)

    def test_does_not_infer_zoroark_if_pkmn_naturally_immune(self):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )
        self.battle.opponent.reserve = []

        self.battle.opponent.active = Pokemon("urshifu", 100)

        self.battle.user.last_used_move = LastUsedMove("weedle", "psychic", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Urshifu",
        ]
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        assert "urshifu" == self.battle.opponent.active.name
        assert 0 == len(self.battle.opponent.reserve)

    def test_does_not_infer_zoroark_if_futuresight_ending(self):
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen9"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen9randombattle")
        )
        self.battle.opponent.reserve = []

        self.battle.opponent.active = Pokemon("Urshifu", 100)
        self.battle.user.future_sight = (1, "weedle")

        self.battle.user.last_used_move = LastUsedMove("weedle", "tackle", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Urshifu",
        ]
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        assert "urshifu" == self.battle.opponent.active.name
        assert 0 == len(self.battle.opponent.reserve)

    def test_infers_zoroark_from_immunity_that_pkmn_does_not_have(self):
        self.battle.mode = BattleFactoryMode()
        self.battle.generation = "gen9"
        self.battle.mode.team_datasets = BattleFactoryTeamDatasets("ru")
        self.battle.mode.team_datasets.initialize(
            FormatSpec.from_format_string("gen9battlefactory"),
            ["zoroarkhisui", "gyarados"],
        )  # gen9 RU should always have these pokemon

        self.battle.opponent.reserve = [Pokemon("zoroarkhisui", 100)]
        self.battle.opponent.reserve[0].add_move("nastyplot")

        self.battle.opponent.active = Pokemon("gyarados", 100)
        self.battle.opponent.active.add_move("terablast")
        self.battle.opponent.active.moves_used_since_switch_in.add("terablast")
        self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK] = 2

        self.battle.user.last_used_move = LastUsedMove("weedle", "shadowball", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Gyarados",
        ]  # Gyarados is not immune to shadowball
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        assert "zoroarkhisui" == self.battle.opponent.active.name

        # nastyplot was previously revealed on zoroarkhisui
        # terablast was used by gyarados since switching in, but should be re-associated with zoroarkhisui
        assert [
            Move("nastyplot"),
            Move("terablast"),
        ] == self.battle.opponent.active.moves
        # the boosts that existed on gyarados should be on the active zoroarkhisui now
        assert {constants.SPECIAL_ATTACK: 2} == dict(self.battle.opponent.active.boosts)

        assert "gyarados" == self.battle.opponent.reserve[0].name
        # terablast was used by gyarados since switching in so it should be dis-associated with gyarados
        assert [] == self.battle.opponent.reserve[0].moves
        assert {} == dict(self.battle.opponent.reserve[0].boosts)

    def test_does_not_infer_zoroark_when_tera_type_renders_it_immune(self):
        self.battle.mode = BattleFactoryMode()
        self.battle.generation = "gen9"
        self.battle.mode.team_datasets = BattleFactoryTeamDatasets("ru")
        self.battle.mode.team_datasets.initialize(
            FormatSpec.from_format_string("gen9battlefactory"),
            ["zoroarkhisui", "gyarados"],
        )  # gen9 RU should always have these pokemon

        self.battle.opponent.reserve = [Pokemon("zoroarkhisui", 100)]

        self.battle.opponent.active = Pokemon("gyarados", 100)
        self.battle.opponent.active.tera_type = "ghost"
        self.battle.opponent.active.terastallized = True

        self.battle.user.last_used_move = LastUsedMove("weedle", "rapidspin", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Gyarados",
        ]  # Gyarados is immune to rapidspin when terastallized into a ghost type
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        # nothing changed
        assert "gyarados" == self.battle.opponent.active.name
        assert "zoroarkhisui" == self.battle.opponent.reserve[0].name

    def test_does_not_infer_zoroark_when_pkmn_is_actually_immune(self):
        self.battle.mode = BattleFactoryMode()
        self.battle.generation = "gen9"
        self.battle.mode.team_datasets = BattleFactoryTeamDatasets("ru")
        self.battle.mode.team_datasets.initialize(
            FormatSpec.from_format_string("gen9battlefactory"),
            ["zoroarkhisui", "maushold"],
        )  # gen9 RU should always have these pokemon

        self.battle.opponent.reserve = [Pokemon("zoroarkhisui", 100)]
        self.battle.opponent.active = Pokemon("maushold", 100)

        self.battle.user.last_used_move = LastUsedMove("weedle", "shadowball", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Maushold",
        ]  # Maushold is immune to shadowball - no inferring zoroarkhisui
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        # did not change
        assert "maushold" == self.battle.opponent.active.name
        assert "zoroarkhisui" == self.battle.opponent.reserve[0].name

    def test_does_not_infer_zoroark_when_the_zoroark_is_not_immune(self):
        self.battle.mode = BattleFactoryMode()
        self.battle.generation = "gen9"
        self.battle.mode.team_datasets = BattleFactoryTeamDatasets("ru")
        self.battle.mode.team_datasets.initialize(
            FormatSpec.from_format_string("gen9battlefactory"),
            ["zoroarkhisui", "salamence"],
        )  # gen9 RU should always have these pokemon

        self.battle.opponent.reserve = [Pokemon("zoroarkhisui", 100)]
        self.battle.opponent.active = Pokemon("salamence", 100)

        self.battle.user.last_used_move = LastUsedMove("weedle", "earthquake", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Salamence",
        ]  # Salamence is immune to earthquake - no inferring zoroarkhisui
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        # did not change
        assert "salamence" == self.battle.opponent.active.name
        assert "zoroarkhisui" == self.battle.opponent.reserve[0].name

    def test_does_not_infer_zoroark_when_ability_renders_immune(self):
        self.battle.mode = BattleFactoryMode()
        self.battle.generation = "gen9"
        self.battle.mode.team_datasets = BattleFactoryTeamDatasets("ru")
        self.battle.mode.team_datasets.initialize(
            FormatSpec.from_format_string("gen9battlefactory"),
            ["zoroarkhisui", "rotomheat"],
        )  # gen9 RU should always have these pokemon

        self.battle.opponent.reserve = [Pokemon("zoroarkhisui", 100)]
        self.battle.opponent.active = Pokemon("rotomheat", 100)

        self.battle.user.last_used_move = LastUsedMove("weedle", "earthquake", 0)
        split_msg = [
            "",
            "-immune",
            "p2a: Rotom",
            "[from] ability: Levitate",
        ]  # rotomheat is immune to earthquake via levitate - no inferring zoroarkhisui
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        # did not change
        assert "rotomheat" == self.battle.opponent.active.name
        assert "zoroarkhisui" == self.battle.opponent.reserve[0].name

    def test_sets_ability_for_opponent(self):
        split_msg = ["", "-immune", "p2a: Caterpie", "[from] ability: Volt Absorb"]
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        expected_ability = "voltabsorb"

        assert expected_ability == self.battle.opponent.active.ability

    def test_sets_ability_for_bot(self):
        split_msg = ["", "-immune", "p1a: Caterpie", "[from] ability: Volt Absorb"]
        immune(self.battle, parse_as(protocol_messages.Immune, split_msg))

        expected_ability = "voltabsorb"

        assert expected_ability == self.battle.user.active.ability


class TestInactive:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("weedle", 100)
        self.battle.user.active = self.user_active

        self.username = "CoolUsername"

        self.battle.username = self.username

    def test_sets_time_to_15_seconds(self):
        split_msg = ["", "inactive", "Time left: 135 sec this turn", "135 sec total"]
        inactive(self.battle, parse_as(protocol_messages.Inactive, split_msg))

        assert 135 == self.battle.time_remaining

    def test_sets_to_60_seconds(self):
        split_msg = ["", "inactive", "Time left: 60 sec this turn", "60 sec total"]
        inactive(self.battle, parse_as(protocol_messages.Inactive, split_msg))

        assert 60 == self.battle.time_remaining

    def test_capture_group_failing(self):
        self.battle.time_remaining = 1
        split_msg = ["", "inactive", "some random message"]
        inactive(self.battle, parse_as(protocol_messages.Inactive, split_msg))

        assert 1 == self.battle.time_remaining

    def test_capture_group_failing_but_message_starts_with_username(self):
        self.battle.time_remaining = 1
        split_msg = ["", "inactive", "Time left: some random message"]
        inactive(self.battle, parse_as(protocol_messages.Inactive, split_msg))

        assert 1 == self.battle.time_remaining

    def test_different_inactive_message_does_not_change_time(self):
        self.battle.time_remaining = 1
        split_msg = ["", "inactive", "Some Other Person has 10 seconds left"]
        inactive(self.battle, parse_as(protocol_messages.Inactive, split_msg))

        assert 1 == self.battle.time_remaining


class TestInactiveOff:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"

        self.opponent_active = Pokemon("caterpie", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.active.ability = None

        self.user_active = Pokemon("caterpie", 100)
        self.battle.user.active = self.user_active
        self.battle.user.active.previous_hp = self.battle.user.active.hp

        self.username = "CoolUsername"

        self.battle.username = self.username

        self.battle.user.last_used_move = LastUsedMove("caterpie", "tackle", 0)

    def test_turns_timer_off(self):
        self.battle.time_remaining = 60
        self.battle.msg_list = [
            "|move|p2a: Caterpie|Tackle|",
            "|-damage|p1a: Caterpie|186/252",
            "|move|p1a: Caterpie|Tackle|",
            "|-damage|p2a: Caterpie|85/100",
            "|upkeep",
            "|inactiveoff|Battle timer is now OFF.",  # this line is being tested
            "|turn|4",
        ]
        process_battle_updates(self.battle)
        assert self.battle.time_remaining is None


class TestGetDamageDealt:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("Caterpie", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("Pikachu", 100)

    def test_assigns_damage_dealt_from_opponent_to_bot(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        messages = [
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|200/250",  # 50 / 250 = 0.20 of total health
            "|",
            "|move|p1a: Caterpie|Tackle|p2a: Pikachu",
            "|-damage|p2a: Pikachu|90/100",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )

        expected_damage_amount_dealt = DamageDealt(
            attacker="pikachu",
            defender="caterpie",
            move="tackle",
            percent_damage=0.20,
            crit=False,
        )
        assert expected_damage_amount_dealt == damage_dealt

    def test_confusion_damage_after_an_absorbed_move_is_not_damage_dealt(self):
        # sap sipper absorbs giga drain, then the target hits itself in confusion
        self.battle.opponent.active = Pokemon("goodrahisui", 82)
        messages = [
            "|move|p1a: Caterpie|Giga Drain|p2a: Goodra",
            "|-ability|p2a: Goodra|Sap Sipper|boost",
            "|-boost|p2a: Goodra|atk|1",
            "|-activate|p2a: Goodra|confusion",
            "|-damage|p2a: Goodra|63/100|[from] confusion",
            "|",
            "|upkeep",
        ]

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, messages[0].split("|")),
            parse_lines(messages[1:]),
        )

        assert damage_dealt is None

    def test_assigns_damage_when_bots_pokemon_has_no_last_used_move(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        messages = [
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|200/250",  # 50 / 250 = 0.20 of total health
            "|",
            "|move|p1a: Caterpie|Tackle|p2a: Pikachu",
            "|-damage|p2a: Pikachu|90/100",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )

        expected_damage_amount_dealt = DamageDealt(
            attacker="pikachu",
            defender="caterpie",
            move="tackle",
            percent_damage=0.20,
            crit=False,
        )
        assert expected_damage_amount_dealt == damage_dealt

    def test_supereffective_damage_is_captured(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        messages = [
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|supereffective|p1a: Caterpie",
            "|-damage|p1a: Caterpie|100/250",  # 150 / 250 = 0.60 of total health
            "|",
            "|move|p1a: Caterpie|Tackle|p2a: Pikachu",
            "|-damage|p2a: Pikachu|90/100",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )

        expected_damage_amount_dealt = DamageDealt(
            attacker="pikachu",
            defender="caterpie",
            move="tackle",
            percent_damage=0.60,
            crit=False,
        )
        assert expected_damage_amount_dealt == damage_dealt

    def test_crit_sets_crit_flag(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        messages = [
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|-crit|p1a: Caterpie",  # should set crit to True
            "|-damage|p1a: Caterpie|100/250",  # 150 / 250 = 0.60 of total health
            "|",
            "|move|p1a: Caterpie|Tackle|p2a: Pikachu",
            "|-damage|p2a: Pikachu|90/100",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )

        expected_damage_amount_dealt = DamageDealt(
            attacker="pikachu",
            defender="caterpie",
            move="tackle",
            percent_damage=0.60,
            crit=True,
        )
        assert expected_damage_amount_dealt == damage_dealt

    def test_crit_that_broke_a_substitute_does_not_set_crit_flag(self):
        self.battle.user.active.max_hp = 240
        self.battle.user.active.hp = 56

        messages = [
            "|move|p2a: Pikachu|Scale Shot|p1a: Caterpie",
            "|-crit|p1a: Caterpie",
            "|-activate|p1a: Caterpie|move: Substitute|[damage]",
            "|-end|p1a: Caterpie|Substitute",
            "|-damage|p1a: Caterpie|25/240",
            "|-damage|p1a: Caterpie|0 fnt",
            "|faint|p1a: Caterpie",
            "|-hitcount|p1: Caterpie|4",
        ]

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, messages[0].split("|")),
            parse_lines(messages[1:]),
        )

        assert damage_dealt.percent_damage == round(31 / 240, 4)
        assert not damage_dealt.crit

    def test_crit_after_a_substitute_broke_sets_crit_flag(self):
        self.battle.user.active.max_hp = 240
        self.battle.user.active.hp = 56

        messages = [
            "|move|p2a: Pikachu|Scale Shot|p1a: Caterpie",
            "|-activate|p1a: Caterpie|move: Substitute|[damage]",
            "|-end|p1a: Caterpie|Substitute",
            "|-crit|p1a: Caterpie",
            "|-damage|p1a: Caterpie|25/240",
            "|-hitcount|p1: Caterpie|2",
        ]

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, messages[0].split("|")),
            parse_lines(messages[1:]),
        )

        assert damage_dealt.crit

    def test_stop_after_the_end_of_this_move(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        messages = [
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|200/250",  # 50 / 250 = 0.20 of total health
            "|",
            "|move|p1a: Caterpie|Tackle|p2a: Pikachu",
            "|-damage|p2a: Pikachu|90/100",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )

        expected_damage_amount_dealt = DamageDealt(
            attacker="pikachu",
            defender="caterpie",
            move="tackle",
            percent_damage=0.20,
            crit=False,
        )
        assert expected_damage_amount_dealt == damage_dealt

    def test_does_not_assign_anything_when_move_does_no_damage(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        messages = [
            "|move|p2a: Pikachu|Recover|p2a: Pikachu",
            "|-heal|p2a: Pikachu|200/250",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )
        assert damage_dealt is None

    def test_does_not_catch_second_moves_damage_after_a_heal(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        messages = [
            "|move|p2a: Pikachu|Recover|p2a: Pikachu",
            "|-heal|p2a: Pikachu|200/250",
            "|move|p1a: Caterpie|Tackle|p2a: Pikachu",
            "|-damage|p2a: Pikachu|90/100",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )
        assert damage_dealt is None

    def test_does_not_set_damage_when_status_move_occurs(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        messages = [
            "|move|p2a: Pikachu|Thunder Wave|p1a: Caterpie",
            "|-status|p1a: Caterpie|par",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )
        assert damage_dealt is None

    def test_assigns_damage_from_move_that_causes_status_as_secondary(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        messages = [
            "|move|p2a: Pikachu|Thunderbolt|p1a: Caterpie",
            "|-damage|p1a: Caterpie|200/250",  # 50 / 250 = 0.20 of total health
            "|-status|p1a: Caterpie|par",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )

        expected_damage_amount_dealt = DamageDealt(
            attacker="pikachu",
            defender="caterpie",
            move="thunderbolt",
            percent_damage=0.20,
            crit=False,
        )
        assert expected_damage_amount_dealt == damage_dealt

    def test_assigns_damage_to_bot_on_faint(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        self.battle.user.active.hp = 1

        messages = [
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|0 fnt",  # 1 / 250 of health was done
            "|faint|p1a: Caterpie",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )

        expected_damage_amount_dealt = DamageDealt(
            attacker="pikachu",
            defender="caterpie",
            move="tackle",
            percent_damage=1 / 250,
            crit=False,
        )
        assert expected_damage_amount_dealt == damage_dealt

    def test_assigns_damage_to_opponent_on_faint(self):
        self.battle.opponent.active.max_hp = 250
        self.battle.opponent.active.hp = 2.5

        messages = [
            "|move|p1a: Caterpie|Tackle|p2a: Pikachu",
            "|-damage|p2a: Pikachu|0 fnt",
            "|faint|p2a: Pikachu",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )

        expected_damage_amount_dealt = DamageDealt(
            attacker="caterpie",
            defender="pikachu",
            move="tackle",
            percent_damage=0.01,
            crit=False,
        )
        assert expected_damage_amount_dealt == damage_dealt

    def test_assigns_damage_to_opponent_on_faint_from_1_hp(self):
        self.battle.opponent.active.max_hp = 250
        self.battle.opponent.active.hp = 250

        self.battle.opponent.active.hp = 1

        messages = [
            "|move|p1a: Caterpie|Tackle|p2a: Pikachu",
            "|-damage|p2a: Pikachu|0 fnt",  # 1 / 250 of health was done
            "|faint|p1a: Pikachu",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )

        expected_damage_amount_dealt = DamageDealt(
            attacker="caterpie",
            defender="pikachu",
            move="tackle",
            percent_damage=1 / 250,
            crit=False,
        )
        assert expected_damage_amount_dealt == damage_dealt

    def test_assigns_nothing_on_substitute(self):
        self.battle.user.active.max_hp = 100
        self.battle.user.active.hp = 100

        self.battle.opponent.active.hp = 100
        self.battle.user.active.hp = 100

        messages = [
            "|move|p2a: Pikachu|Substitute|p2a: Pikachu",
            "|-start|p2a: Pikachu|Substitute",
            "|-damage|p2a: Pikachu|75/100",  # damage from sub should not be caught
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )
        assert damage_dealt is None

    def test_lifeorb_does_not_assign_damage(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        messages = [
            "|move|p2a: Pikachu|Tackle|p1a: Caterpie",
            "|-damage|p1a: Caterpie|200/250",  # 0.2 of total health
            "|-damage|p2a: Pikachu|90/100|[from] item: Life Orb",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )

        expected_damage_dealt = DamageDealt(
            attacker="pikachu",
            defender="caterpie",
            move="tackle",
            percent_damage=0.20,
            crit=False,
        )
        assert damage_dealt == expected_damage_dealt

    def test_doing_damage_to_opponent_gets_correct_percentage(self):
        # start at 100% health
        self.battle.opponent.active.max_hp = 250
        self.battle.opponent.active.hp = 250

        messages = [
            "|move|p1a: Caterpie|Tackle|p2a: Pikachu",
            "|-damage|p2a: Pikachu|85/100",  # 0.15 of total health
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )

        expected_damage_dealt = DamageDealt(
            attacker="caterpie",
            defender="pikachu",
            move="tackle",
            percent_damage=0.15,
            crit=False,
        )
        assert expected_damage_dealt == damage_dealt

    def test_entire_message_finishing(self):
        # start at 100% health
        self.battle.opponent.active.max_hp = 250
        self.battle.opponent.active.hp = 250

        messages = [
            "|move|p1a: Caterpie|Parting Shot|p2a: Pikachu",
            "|-unboost|p2a: Pikachu|atk|1",
            "|-unboost|p2a: Pikachu|spa|1",
            "",
        ]

        split_msg = messages[0].split("|")

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_as(protocol_messages.Move, split_msg),
            parse_lines(messages[1:]),
        )

        assert damage_dealt is None

    def test_opponent_z_move_has_no_damage_dealt(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        messages = [
            "|move|p2a: Pikachu|Catastropika|p1a: Caterpie|[zeffect]",
            "|-damage|p1a: Caterpie|50/250",
        ]

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_lines(messages)[0],
            parse_lines(messages[1:]),
        )

        assert damage_dealt is None

    def test_bot_z_move_has_no_damage_dealt(self):
        self.battle.user.last_selected_move = LastUsedMove("caterpie", "tackle", 0)

        messages = [
            "|move|p1a: Caterpie|Breakneck Blitz|p2a: Pikachu|[zeffect]",
            "|-damage|p2a: Pikachu|10/100",
        ]

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_lines(messages)[0],
            parse_lines(messages[1:]),
        )

        assert damage_dealt is None

    def test_returns_none_when_the_damage_breaks_an_illusion(self):
        self.battle.user.active.max_hp = 250
        self.battle.user.active.hp = 250

        messages = [
            "|move|p1a: Caterpie|Ice Beam|p2a: Pikachu",
            "|-damage|p2a: Pikachu|33/100",
            "|replace|p2a: Zoroark|Zoroark-Hisui, L80, M",
            "|-end|p2a: Zoroark|Illusion",
            "|",
            "|move|p2a: Zoroark|Bitter Malice|p1a: Caterpie",
        ]

        damage_dealt = get_damage_dealt(
            self.battle,
            parse_lines(messages)[0],
            parse_lines(messages[1:]),
        )

        assert damage_dealt is None


class TestUpdateDatasetPossibilities:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = RandomBattleMode()
        self.dataset_possibilities_calls = 0

        def dataset_possibilities(_battle):
            self.dataset_possibilities_calls += 1
            return [], None, False

        self.battle.mode.dataset_possibilities = dataset_possibilities

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("Caterpie", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("Pikachu", 100)

    def _damage_dealt(self, move):
        self.battle.opponent.last_used_move = LastUsedMove("pikachu", move, 1)
        return DamageDealt(
            attacker="pikachu",
            defender="caterpie",
            move=move,
            percent_damage=0.2,
            crit=False,
        )

    def test_checks_a_regular_damaging_move(self):
        update_dataset_possibilities(
            self.battle, self._damage_dealt("tackle"), "damage_dealt"
        )
        assert self.dataset_possibilities_calls == 1

    @pytest.mark.parametrize(
        "move",
        [
            "beatup",
            "avalanche",
            "endeavor",
            "finalgambit",
            "superfang",
            "naturesmadness",
            "ruination",
            "stompingtantrum",
            "temperflare",
        ],
    )
    def test_skips_moves_the_damage_calc_cannot_reproduce(self, move):
        update_dataset_possibilities(
            self.battle, self._damage_dealt(move), "damage_dealt"
        )
        assert self.dataset_possibilities_calls == 0

    @pytest.mark.parametrize(
        "move,field,terastallized,expected_calls",
        [
            ("earthquake", constants.Terrain.GRASSY, True, 0),
            ("bulldoze", constants.Terrain.GRASSY, True, 0),
            ("magnitude", constants.Terrain.GRASSY, True, 0),
            ("earthquake", constants.Terrain.GRASSY, False, 1),
            ("earthquake", None, True, 1),
            ("earthquake", constants.Terrain.ELECTRIC, True, 1),
            ("highhorsepower", constants.Terrain.GRASSY, True, 1),
        ],
    )
    def test_skips_moves_weakened_by_grassy_terrain_from_terastallized_attacker(
        self, move, field, terastallized, expected_calls
    ):
        self.battle.field = field
        self.battle.opponent.active.terastallized = terastallized
        update_dataset_possibilities(
            self.battle, self._damage_dealt(move), "damage_dealt"
        )
        assert self.dataset_possibilities_calls == expected_calls

    def test_skips_move_weakened_by_grassy_terrain_from_terastallized_bot(self):
        self.battle.field = constants.Terrain.GRASSY
        self.battle.user.active.terastallized = True
        self.battle.user.last_used_move = LastUsedMove("caterpie", "earthquake", 1)
        damage_dealt = DamageDealt(
            attacker="caterpie",
            defender="pikachu",
            move="earthquake",
            percent_damage=0.2,
            crit=False,
        )
        update_dataset_possibilities(self.battle, damage_dealt, "damage_received")
        assert self.dataset_possibilities_calls == 0

    @pytest.mark.parametrize(
        "move,expected_calls",
        [
            ("tackle", 0),  # 40 base power
            ("bodyslam", 1),  # 85 base power
        ],
    )
    def test_skips_low_base_power_moves_from_terastallized_attacker(
        self, move, expected_calls
    ):
        self.battle.opponent.active.terastallized = True
        update_dataset_possibilities(
            self.battle, self._damage_dealt(move), "damage_dealt"
        )
        assert self.dataset_possibilities_calls == expected_calls

    def test_skips_low_base_power_moves_from_terastallized_bot(self):
        self.battle.user.active.terastallized = True
        self.battle.user.last_used_move = LastUsedMove("caterpie", "tackle", 1)
        damage_dealt = DamageDealt(
            attacker="caterpie",
            defender="pikachu",
            move="tackle",
            percent_damage=0.2,
            crit=False,
        )
        update_dataset_possibilities(self.battle, damage_dealt, "damage_received")
        assert self.dataset_possibilities_calls == 0

    def test_skips_terapagos_stellar_attacking(self):
        # poke-engine does not model the stellar tera type
        self.battle.opponent.active = Pokemon("terapagosstellar", 100)
        self.battle.opponent.last_used_move = LastUsedMove(
            "terapagosstellar", "terastarstorm", 1
        )
        damage_dealt = DamageDealt(
            attacker="terapagosstellar",
            defender="caterpie",
            move="terastarstorm",
            percent_damage=0.2,
            crit=False,
        )
        update_dataset_possibilities(self.battle, damage_dealt, "damage_dealt")
        assert self.dataset_possibilities_calls == 0

    def test_skips_attacking_terapagos_stellar(self):
        self.battle.opponent.active = Pokemon("terapagosstellar", 100)
        self.battle.user.last_used_move = LastUsedMove("caterpie", "tackle", 1)
        damage_dealt = DamageDealt(
            attacker="caterpie",
            defender="terapagosstellar",
            move="tackle",
            percent_damage=0.2,
            crit=False,
        )
        update_dataset_possibilities(self.battle, damage_dealt, "damage_received")
        assert self.dataset_possibilities_calls == 0

    @pytest.mark.parametrize(
        "disguised_as,expected_calls",
        [
            ("florgesorange", 0),  # inferred from a move: forme and level are guesses
            (None, 1),  # its illusion ended, so the details are known
        ],
    )
    @pytest.mark.parametrize("check_type", ["damage_dealt", "damage_received"])
    def test_skips_zoroark_inferred_from_a_move_until_its_illusion_ends(
        self, disguised_as, expected_calls, check_type
    ):
        self.battle.opponent.active = Pokemon("zoroarkhisui", 80)
        self.battle.opponent.active.zoroark_disguised_as = disguised_as
        self.battle.opponent.last_used_move = LastUsedMove(
            "zoroarkhisui", "focusblast", 1
        )
        self.battle.user.last_used_move = LastUsedMove("caterpie", "focusblast", 1)
        damage_dealt = DamageDealt(
            attacker="zoroarkhisui",
            defender="caterpie",
            move="focusblast",
            percent_damage=0.2,
            crit=False,
        )
        update_dataset_possibilities(self.battle, damage_dealt, check_type)
        assert self.dataset_possibilities_calls == expected_calls

    @pytest.mark.parametrize(
        "percent_hp,expected_calls",
        [
            (34, 0),  # true HP is 33-34%: overgrow may or may not be active
            (33, 1),  # true HP is at most 33%: overgrow is active and modelled
            (40, 1),  # overgrow is not active
        ],
    )
    def test_skips_pinch_ability_attacker_whose_hp_may_be_under_a_third(
        self, percent_hp, expected_calls
    ):
        self.battle.opponent.active = Pokemon("meganium", 100)
        self.battle.opponent.active.hp = (
            self.battle.opponent.active.max_hp * percent_hp / 100
        )
        self.battle.opponent.last_used_move = LastUsedMove(
            "meganium", "petalblizzard", 1
        )
        damage_dealt = DamageDealt(
            attacker="meganium",
            defender="caterpie",
            move="petalblizzard",
            percent_damage=0.2,
            crit=False,
        )
        update_dataset_possibilities(self.battle, damage_dealt, "damage_dealt")
        assert self.dataset_possibilities_calls == expected_calls

    def test_does_not_skip_attacker_without_a_pinch_ability_near_a_third_hp(self):
        self.battle.opponent.active.hp = self.battle.opponent.active.max_hp * 0.34
        update_dataset_possibilities(
            self.battle, self._damage_dealt("tackle"), "damage_dealt"
        )
        assert self.dataset_possibilities_calls == 1


class TestReverseDamageCalcOpponentMove:
    # which move the reverse damage calc gives the opponent when the bot attacks it
    @pytest.fixture(autouse=True)
    def _setup(self, monkeypatch):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = RandomBattleMode()
        self.battle.mode.dataset_possibilities = lambda _battle: (
            [
                PredictedPokemonSet(
                    pkmn_set=PokemonSet(
                        ability="pressure",
                        item="leftovers",
                        nature="serious",
                        evs=(85,) * 6,
                        count=1,
                        level=75,
                    ),
                    pkmn_moveset=PokemonMoveset(moves=["rest"]),
                )
            ],
            None,
            False,
        )

        self.opponent_moves = []

        def get_damage_rolls(_battle, _user_move, opponent_move, _bot_went_first):
            self.opponent_moves.append(opponent_move)
            return [100, 150], [0, 0]

        monkeypatch.setattr(
            "fp.battle.inference.poke_engine_get_damage_rolls", get_damage_rolls
        )

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("spidops", 96)
        self.battle.user.active.ability = "stakeout"
        self.battle.user.last_selected_move = LastUsedMove("spidops", "knockoff", 0)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("yanmega", 82)
        self.battle.opponent.reserve = [Pokemon("giratina", 75)]
        self.battle.turn = 15

    def _process(self, msg_list):
        self.battle.msg_list = msg_list
        process_battle_updates(self.battle)

    def test_pkmn_dragged_in_last_turn_that_cannot_move_did_not_switch_in(self):
        self._process(
            [
                "|move|p1a: Spidops|Circle Throw|p2a: Yanmega",
                "|-damage|p2a: Yanmega|88/100",
                "|drag|p2a: Giratina|Giratina, L75|100/100 slp",
                "|upkeep",
                "|turn|16",
            ]
        )
        self.opponent_moves.clear()

        self._process(
            [
                "|cant|p2a: Giratina|slp",
                "|move|p1a: Spidops|Knock Off|p2a: Giratina",
                "|-supereffective|p2a: Giratina",
                "|-damage|p2a: Giratina|76/100 slp",
                "|upkeep",
                "|turn|17",
            ]
        )

        assert [constants.DO_NOTHING_MOVE] == self.opponent_moves
        # `cant` still keeps the switch as the opponent's last used move
        assert "switch giratina" == self.battle.opponent.last_used_move.move

    def test_pkmn_switching_in_this_turn_switched_in(self):
        # stakeout applies to a pokemon that switched in this turn
        self._process(
            [
                "|switch|p2a: Giratina|Giratina, L75|100/100",
                "|move|p1a: Spidops|Knock Off|p2a: Giratina",
                "|-supereffective|p2a: Giratina",
                "|-damage|p2a: Giratina|52/100",
                "|upkeep",
                "|turn|16",
            ]
        )

        assert ["switch giratina"] == self.opponent_moves

    def test_pkmn_that_moved_first_used_its_move(self):
        self.battle.opponent.active = self.battle.opponent.reserve.pop()
        self._process(
            [
                "|move|p2a: Giratina|Rest|p2a: Giratina",
                "|move|p1a: Spidops|Knock Off|p2a: Giratina",
                "|-supereffective|p2a: Giratina",
                "|-damage|p2a: Giratina|76/100",
                "|upkeep",
                "|turn|16",
            ]
        )

        assert ["rest"] == self.opponent_moves


class TestNoInit:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("Caterpie", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("Pikachu", 100)

    def test_renames_battle_when_rename_message_occurs(self):
        self.battle.battle_tag = "original_tag"
        new_battle_tag = "new_battle_tag"

        self.battle.msg_list = ["|noinit|rename|{}".format(new_battle_tag)]

        process_battle_updates(self.battle)

        assert self.battle.battle_tag == new_battle_tag


class TestSetHp:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("caterpie", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("pikachu", 100)

    def test_sets_opponent_hp_from_percentage(self):
        self.battle.opponent.active.max_hp = 250
        split_msg = ["", "-sethp", "p2a: Pikachu", "50/100", "[from] move: Pain Split"]
        sethp(self.battle, parse_as(protocol_messages.SetHp, split_msg))

        assert 125 == self.battle.opponent.active.hp

    def test_sets_user_hp_and_maxhp_from_raw_values(self):
        split_msg = [
            "",
            "-sethp",
            "p1a: Caterpie",
            "317/403",
            "[from] move: Pain Split",
            "[silent]",
        ]
        sethp(self.battle, parse_as(protocol_messages.SetHp, split_msg))

        assert 317 == self.battle.user.active.hp
        assert 403 == self.battle.user.active.max_hp

    def test_user_condition_with_status_suffix(self):
        split_msg = ["", "-sethp", "p1a: Caterpie", "150/301 par", "[silent]"]
        sethp(self.battle, parse_as(protocol_messages.SetHp, split_msg))

        assert 150 == self.battle.user.active.hp
        assert 301 == self.battle.user.active.max_hp


class TestFaint:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("caterpie", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("pikachu", 100)

    def test_sets_opponent_active_hp_to_zero(self):
        split_msg = ["", "faint", "p2a: Pikachu"]
        faint(self.battle, parse_as(protocol_messages.Faint, split_msg))

        assert 0 == self.battle.opponent.active.hp

    def test_sets_user_active_hp_to_zero(self):
        split_msg = ["", "faint", "p1a: Caterpie"]
        faint(self.battle, parse_as(protocol_messages.Faint, split_msg))

        assert 0 == self.battle.user.active.hp


class TestAnim:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("caterpie", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("dragapult", 100)

    def test_removes_matching_volatile_status(self):
        self.battle.opponent.active.volatile_statuses = ["phantomforce"]
        split_msg = ["", "-anim", "p2a: Dragapult", "Phantom Force", "p1a: Caterpie"]
        anim(self.battle, parse_as(protocol_messages.Anim, split_msg))

        assert "phantomforce" not in self.battle.opponent.active.volatile_statuses

    def test_does_nothing_when_volatile_not_present(self):
        self.battle.opponent.active.volatile_statuses = ["substitute"]
        split_msg = ["", "-anim", "p2a: Dragapult", "Phantom Force", "p1a: Caterpie"]
        anim(self.battle, parse_as(protocol_messages.Anim, split_msg))

        assert ["substitute"] == self.battle.opponent.active.volatile_statuses


class TestCureTeam:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("caterpie", 100)

        self.battle.opponent.name = "p2"
        self.opponent_active = Pokemon("pikachu", 100)
        self.opponent_reserve = Pokemon("spinarak", 100)
        self.battle.opponent.active = self.opponent_active
        self.battle.opponent.reserve = [self.opponent_reserve]

    def test_cures_status_of_active_and_reserve_pokemon(self):
        self.opponent_active.status = constants.Status.BURN
        self.opponent_reserve.status = constants.Status.SLEEP
        self.opponent_reserve.rest_turns = 2
        self.opponent_reserve.sleep_turns = 1

        split_msg = ["", "-cureteam", "p2a: Pikachu", "[from] move: Heal Bell"]
        cureteam(self.battle, parse_as(protocol_messages.CureTeam, split_msg))

        assert None is self.opponent_active.status
        assert None is self.opponent_reserve.status
        assert 0 == self.opponent_reserve.rest_turns
        assert 0 == self.opponent_reserve.sleep_turns


class TestSideEnd:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("caterpie", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("pikachu", 100)

    def test_resets_side_condition_for_opponent(self):
        self.battle.opponent.side_conditions[constants.STEALTH_ROCK] = 1
        split_msg = ["", "-sideend", "p2", "move: Stealth Rock"]
        sideend(self.battle, parse_as(protocol_messages.SideEnd, split_msg))

        assert 0 == self.battle.opponent.side_conditions[constants.STEALTH_ROCK]

    def test_resets_side_condition_for_user(self):
        self.battle.user.side_conditions[constants.TOXIC_SPIKES] = 2
        split_msg = ["", "-sideend", "p1", "move: Toxic Spikes"]
        sideend(self.battle, parse_as(protocol_messages.SideEnd, split_msg))

        assert 0 == self.battle.user.side_conditions[constants.TOXIC_SPIKES]


class TestCopyBoost:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("dragonite", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("garchomp", 100)

    def _copyboost(self, source, target):
        split_msg = ["", "-copyboost", source, target, "[from] move: Psych Up"]
        copyboost(self.battle, parse_as(protocol_messages.CopyBoost, split_msg))

    def test_user_of_psych_up_copies_the_targets_boosts(self):
        self.battle.user.active.boosts[constants.SPEED] = 1
        self.battle.opponent.active.boosts[constants.ATTACK] = 2
        self.battle.opponent.active.boosts[constants.EVASION] = -1

        self._copyboost("p1a: Dragonite", "p2a: Garchomp")

        assert 2 == self.battle.user.active.boosts[constants.ATTACK]
        assert -1 == self.battle.user.active.boosts[constants.EVASION]
        assert 0 == self.battle.user.active.boosts[constants.SPEED]
        # the target keeps its boosts
        assert 2 == self.battle.opponent.active.boosts[constants.ATTACK]

    def test_opponent_using_psych_up_copies_the_bots_boosts(self):
        self.battle.user.active.boosts[constants.SPECIAL_ATTACK] = 2

        self._copyboost("p2a: Garchomp", "p1a: Dragonite")

        assert 2 == self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK]

    def test_copied_boosts_are_not_shared(self):
        self.battle.opponent.active.boosts[constants.ATTACK] = 2

        self._copyboost("p1a: Dragonite", "p2a: Garchomp")
        self.battle.user.active.boosts[constants.ATTACK] = 6

        assert 2 == self.battle.opponent.active.boosts[constants.ATTACK]

    def test_crit_volatiles_are_copied(self):
        self.battle.user.active.volatile_statuses = ["laserfocus", "confusion"]
        self.battle.opponent.active.volatile_statuses = ["focusenergy"]

        self._copyboost("p1a: Dragonite", "p2a: Garchomp")

        assert ["confusion", "focusenergy"] == self.battle.user.active.volatile_statuses

    def test_crit_volatiles_are_not_copied_in_gen5(self):
        self.battle.generation = "gen5"
        self.battle.user.active.volatile_statuses = ["focusenergy"]

        self._copyboost("p1a: Dragonite", "p2a: Garchomp")

        assert ["focusenergy"] == self.battle.user.active.volatile_statuses


class TestSwapBoost:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("shuckle", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("dragonite", 100)

    def _swapboost(self, *args):
        split_msg = ["", "-swapboost", *args]
        swapboost(self.battle, parse_as(protocol_messages.SwapBoost, split_msg))

    def test_guard_swap_only_swaps_defense_and_special_defense(self):
        self.battle.user.active.boosts[constants.DEFENSE] = 2
        self.battle.user.active.boosts[constants.SPECIAL_DEFENSE] = 1
        self.battle.user.active.boosts[constants.ATTACK] = 1
        self.battle.opponent.active.boosts[constants.DEFENSE] = -1
        self.battle.opponent.active.boosts[constants.ATTACK] = 2

        self._swapboost(
            "p1a: Shuckle", "p2a: Dragonite", "def, spd", "[from] move: Guard Swap"
        )

        assert -1 == self.battle.user.active.boosts[constants.DEFENSE]
        assert 0 == self.battle.user.active.boosts[constants.SPECIAL_DEFENSE]
        assert 1 == self.battle.user.active.boosts[constants.ATTACK]
        assert 2 == self.battle.opponent.active.boosts[constants.DEFENSE]
        assert 1 == self.battle.opponent.active.boosts[constants.SPECIAL_DEFENSE]
        assert 2 == self.battle.opponent.active.boosts[constants.ATTACK]

    def test_power_swap_only_swaps_attack_and_special_attack(self):
        self.battle.opponent.active.boosts[constants.ATTACK] = 2
        self.battle.opponent.active.boosts[constants.SPECIAL_ATTACK] = 1
        self.battle.opponent.active.boosts[constants.SPEED] = 1

        self._swapboost(
            "p2a: Dragonite", "p1a: Shuckle", "atk, spa", "[from] move: Power Swap"
        )

        assert 2 == self.battle.user.active.boosts[constants.ATTACK]
        assert 1 == self.battle.user.active.boosts[constants.SPECIAL_ATTACK]
        assert 0 == self.battle.user.active.boosts[constants.SPEED]
        assert 0 == self.battle.opponent.active.boosts[constants.ATTACK]
        assert 1 == self.battle.opponent.active.boosts[constants.SPEED]

    def test_heart_swap_swaps_every_boost(self):
        self.battle.user.active.boosts[constants.EVASION] = 1
        self.battle.opponent.active.boosts[constants.ATTACK] = 2
        self.battle.opponent.active.boosts[constants.ACCURACY] = -1

        self._swapboost("p1a: Shuckle", "p2a: Dragonite", "[from] move: Heart Swap")

        assert 2 == self.battle.user.active.boosts[constants.ATTACK]
        assert -1 == self.battle.user.active.boosts[constants.ACCURACY]
        assert 0 == self.battle.user.active.boosts[constants.EVASION]
        assert 0 == self.battle.opponent.active.boosts[constants.ATTACK]
        assert 1 == self.battle.opponent.active.boosts[constants.EVASION]


class TestInvertBoost:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("malamar", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("dragonite", 100)

    def test_every_boost_is_inverted(self):
        self.battle.opponent.active.boosts[constants.ATTACK] = 2
        self.battle.opponent.active.boosts[constants.SPEED] = -1
        self.battle.opponent.active.boosts[constants.EVASION] = 1

        split_msg = ["", "-invertboost", "p2a: Dragonite", "[from] move: Topsy-Turvy"]
        invertboost(self.battle, parse_as(protocol_messages.InvertBoost, split_msg))

        assert -2 == self.battle.opponent.active.boosts[constants.ATTACK]
        assert 1 == self.battle.opponent.active.boosts[constants.SPEED]
        assert -1 == self.battle.opponent.active.boosts[constants.EVASION]
        assert 0 == self.battle.opponent.active.boosts[constants.DEFENSE]

    def test_only_the_target_is_inverted(self):
        self.battle.user.active.boosts[constants.ATTACK] = 2

        split_msg = ["", "-invertboost", "p2a: Dragonite", "[from] move: Topsy-Turvy"]
        invertboost(self.battle, parse_as(protocol_messages.InvertBoost, split_msg))

        assert 2 == self.battle.user.active.boosts[constants.ATTACK]


class TestEndAbility:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("caterpie", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("rotomwash", 100)
        self.battle.opponent.active.ability = "levitate"

    def test_gastroacid_volatile_is_added(self):
        # |-endability|p2a: Rotom
        split_msg = ["", "-endability", "p2a: Rotom"]
        endability(self.battle, parse_as(protocol_messages.EndAbility, split_msg))

        assert [constants.GASTRO_ACID] == self.battle.opponent.active.volatile_statuses
        assert "levitate" == self.battle.opponent.active.ability

    def test_gastroacid_volatile_is_not_added_twice(self):
        split_msg = ["", "-endability", "p2a: Rotom"]
        endability(self.battle, parse_as(protocol_messages.EndAbility, split_msg))
        endability(self.battle, parse_as(protocol_messages.EndAbility, split_msg))

        assert [constants.GASTRO_ACID] == self.battle.opponent.active.volatile_statuses


class TestMustRecharge:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("caterpie", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("tauros", 100)

    def test_opponent_gets_mustrecharge_volatile(self):
        split_msg = ["", "-mustrecharge", "p2a: Tauros"]
        mustrecharge(self.battle, parse_as(protocol_messages.MustRecharge, split_msg))

        assert "mustrecharge" in self.battle.opponent.active.volatile_statuses

    def test_user_does_not_get_mustrecharge_volatile(self):
        split_msg = ["", "-mustrecharge", "p1a: Caterpie"]
        mustrecharge(self.battle, parse_as(protocol_messages.MustRecharge, split_msg))

        assert "mustrecharge" not in self.battle.user.active.volatile_statuses

    def test_removes_truant_volatile_when_present(self):
        self.battle.opponent.active.volatile_statuses = ["truant"]
        split_msg = ["", "-mustrecharge", "p2a: Tauros"]
        mustrecharge(self.battle, parse_as(protocol_messages.MustRecharge, split_msg))

        assert "truant" not in self.battle.opponent.active.volatile_statuses
        assert "mustrecharge" in self.battle.opponent.active.volatile_statuses


class TestMega:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen6"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("caterpie", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("gyaradosmega", 100)

    def test_sets_is_mega_and_forced_ability(self):
        split_msg = ["", "-mega", "p2a: Gyarados", "Gyarados", "Gyaradosite"]
        mega(self.battle, parse_as(protocol_messages.Mega, split_msg))

        assert True is self.battle.opponent.active.is_mega
        assert "moldbreaker" == self.battle.opponent.active.ability


class TestUpdateBattle:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("caterpie", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("pikachu", 100)

    def test_user_forme_change_matches_request_pokemon_that_has_since_reverted(self):
        # the request reflects the end of the turn: Terapagos terastallized to Stellar and
        # then fainted, which reverts it to plain Terapagos before the request is sent
        terapagos = Pokemon("terapagosterastal", 77)
        terapagos.nickname = "Terapagos"
        self.battle.user.active = terapagos
        request = {
            "rqid": 3,
            "forceSwitch": [True],
            "side": {
                "name": "Bot",
                "id": "p1",
                "pokemon": [
                    {
                        "ident": "p1: Terapagos",
                        "details": "Terapagos, L77, F",
                        "condition": "0 fnt",
                        "active": True,
                        "stats": {
                            "atk": 145,
                            "def": 175,
                            "spa": 145,
                            "spd": 175,
                            "spe": 137,
                        },
                        "moves": [
                            "terastarstorm",
                            "calmmind",
                            "darkpulse",
                            "rapidspin",
                        ],
                        "baseAbility": "terashift",
                        "item": "heavydutyboots",
                        "ability": "terashift",
                        "teraType": "Stellar",
                    }
                ],
            },
        }
        msg = "\n".join(
            [
                "|detailschange|p1a: Terapagos|Terapagos-Stellar, L77, F, tera:Stellar",
                "|faint|p1a: Terapagos",
                "|detailschange|p1: Terapagos|Terapagos, L77, F|[silent]",
                "|request|{}".format(json.dumps(request)),
            ]
        )
        update_battle(self.battle, msg)

        assert "terapagos" == self.battle.user.active.name
        assert 0 == self.battle.user.active.hp

    def test_user_forme_change_keeps_hp_from_the_turn_not_the_request(self):
        # the request already has the hp after synthesis, at the end of the turn
        ogerpon = Pokemon("ogerponcornerstone", 76)
        ogerpon.nickname = "Ogerpon"
        ogerpon.max_hp = 247
        ogerpon.hp = 226
        self.battle.user.active = ogerpon
        request = {
            "rqid": 12,
            "side": {
                "name": "Bot",
                "id": "p1",
                "pokemon": [
                    {
                        "ident": "p1: Ogerpon",
                        "details": "Ogerpon-Cornerstone-Tera, L76, F, tera:Rock",
                        "condition": "247/247",
                        "active": True,
                        "stats": {
                            "atk": 226,
                            "def": 172,
                            "spa": 135,
                            "spd": 190,
                            "spe": 211,
                        },
                        "moves": ["ivycudgelrock", "synthesis"],
                        "baseAbility": "sturdy",
                        "item": "cornerstonemask",
                        "ability": "sturdy",
                        "teraType": "Rock",
                    }
                ],
            },
        }
        self.battle.request = Request.from_json(request)
        split_msg = [
            "",
            "detailschange",
            "p1a: Ogerpon",
            "Ogerpon-Cornerstone-Tera, L76, F, tera:Rock",
        ]
        form_change(self.battle, parse_as(protocol_messages.FormeChange, split_msg))

        assert "ogerponcornerstonetera" == self.battle.user.active.name
        assert 226 == self.battle.user.active.hp
        assert 172 == self.battle.user.active.stats[constants.DEFENSE]

    def test_user_temporary_forme_change_does_not_take_stats_from_the_request(self):
        # minior's shields down: meteor on switch-in, back to core after taking damage.
        # the request has the core's stats because that is its forme at the end of the turn
        minior = Pokemon("miniororange", 79)
        minior.nickname = "Minior"
        self.battle.user.active = minior
        request = {
            "rqid": 30,
            "side": {
                "name": "Bot",
                "id": "p1",
                "pokemon": [
                    {
                        "ident": "p1: Minior",
                        "details": "Minior-Orange, L79",
                        "condition": "98/224",
                        "active": True,
                        "stats": {
                            "atk": 204,
                            "def": 140,
                            "spa": 204,
                            "spd": 140,
                            "spe": 235,
                        },
                        "moves": ["shellsmash", "earthquake"],
                        "baseAbility": "shieldsdown",
                        "item": "whiteherb",
                        "ability": "shieldsdown",
                        "teraType": "Water",
                    }
                ],
            },
        }
        self.battle.request = Request.from_json(request)

        meteor = [
            "",
            "-formechange",
            "p1a: Minior",
            "Minior-Meteor",
            "",
            "[from] ability: Shields Down",
        ]
        form_change(self.battle, parse_as(protocol_messages.FormeChange, meteor))
        assert "miniormeteor" == self.battle.user.active.name
        assert 204 == self.battle.user.active.stats[constants.DEFENSE]
        assert 140 == self.battle.user.active.stats[constants.SPEED]

        core = [
            "",
            "-formechange",
            "p1a: Minior",
            "Minior-Orange",
            "",
            "[from] ability: Shields Down",
        ]
        form_change(self.battle, parse_as(protocol_messages.FormeChange, core))
        assert "miniororange" == self.battle.user.active.name
        assert 140 == self.battle.user.active.stats[constants.DEFENSE]
        assert 235 == self.battle.user.active.stats[constants.SPEED]

    def _aegislash_request(self, atk):
        return {
            "rqid": 5,
            "wait": True,
            "side": {
                "name": "Bot",
                "id": "p1",
                "pokemon": [
                    {
                        "ident": "p1: Aegislash",
                        # temporary formes are not shown in the request's details
                        "details": "Aegislash, L80, M",
                        "condition": "250/250",
                        "active": True,
                        "stats": {
                            "atk": atk,
                            "def": 123,
                            "spa": 234,
                            "spd": 123,
                            "spe": 145,
                        },
                        "moves": ["shadowball", "kingsshield"],
                        "baseAbility": "stancechange",
                        "item": "leftovers",
                        "ability": "stancechange",
                        "teraType": "Ghost",
                    }
                ],
            },
        }

    def test_user_temporary_forme_gets_its_stats_from_the_request_after_the_turn(self):
        aegislash = Pokemon("aegislash", 80)
        aegislash.nickname = "Aegislash"
        self.battle.user.active = aegislash
        msg = "\n".join(
            [
                "|-formechange|p1a: Aegislash|Aegislash-Blade|[from] ability: Stance Change",
                "|move|p1a: Aegislash|Shadow Ball|p2a: Pikachu",
                "|request|{}".format(json.dumps(self._aegislash_request(atk=234))),
            ]
        )
        update_battle(self.battle, msg)

        assert "aegislashblade" == self.battle.user.active.name
        assert 234 == self.battle.user.active.stats[constants.ATTACK]
        assert 123 == self.battle.user.active.stats[constants.DEFENSE]

    def test_transformed_user_does_not_get_its_stats_from_the_request(self):
        # PS keeps the pokemon's own stats in the request while it is transformed
        aegislash = Pokemon("aegislash", 80)
        aegislash.nickname = "Aegislash"
        aegislash.volatile_statuses.append(constants.TRANSFORM)
        aegislash.stats[constants.ATTACK] = 300
        self.battle.user.active = aegislash
        msg = "|request|{}".format(json.dumps(self._aegislash_request(atk=100)))
        update_battle(self.battle, msg)

        assert 300 == self.battle.user.active.stats[constants.ATTACK]

    def test_non_request_messages_are_queued_and_false_is_returned(self):
        msg = "|move|p1a: Caterpie|Tackle|p2a: Pikachu\n|-damage|p2a: Pikachu|85/100"
        result = update_battle(self.battle, msg)

        assert False is result
        assert [
            "|move|p1a: Caterpie|Tackle|p2a: Pikachu",
            "|-damage|p2a: Pikachu|85/100",
        ] == self.battle.msg_list

    def test_request_message_processes_queued_lines_and_returns_true(self):
        msg = "|faint|p2a: Pikachu\n|request|{}".format(
            json.dumps({"rqid": 2, "side": {"name": "Bot", "id": "p1", "pokemon": []}})
        )
        result = update_battle(self.battle, msg)

        assert True is result
        assert 0 == self.battle.opponent.active.hp
        assert [] == self.battle.msg_list

    def test_request_with_wait_returns_false(self):
        msg = "|request|{}".format(
            json.dumps(
                {
                    "rqid": 2,
                    "wait": True,
                    "side": {"name": "Bot", "id": "p1", "pokemon": []},
                }
            )
        )
        result = update_battle(self.battle, msg)

        assert False is result
        assert True is self.battle.wait

    def test_lines_without_an_action_are_ignored(self):
        msg = "battle-gen9ou-12345"
        result = update_battle(self.battle, msg)

        assert False is result
        assert [] == self.battle.msg_list


class TestAsyncUpdateBattle:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()

        self.battle.user.name = "p1"
        self.battle.user.active = Pokemon("caterpie", 100)

        self.battle.opponent.name = "p2"
        self.battle.opponent.active = Pokemon("pikachu", 100)

    def test_returns_false_and_queues_line_for_non_request_message(self):
        result = asyncio.run(async_update_battle(self.battle, "|faint|p2a: Pikachu"))

        assert False is result
        assert ["|faint|p2a: Pikachu"] == self.battle.msg_list

    def test_returns_true_for_request_message_requiring_action(self):
        msg = "|request|{}".format(
            json.dumps({"rqid": 2, "side": {"name": "Bot", "id": "p1", "pokemon": []}})
        )
        result = asyncio.run(async_update_battle(self.battle, msg))

        assert True is result
        assert 2 == self.battle.rqid


class TestRuleOutLifeOrb:
    """Life orb reveals itself when the opponent's move does damage, so not seeing it rules it out"""

    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pikachu", 100)
        self.battle.opponent.active = Pokemon("caterpie", 100)
        self.battle.user.last_selected_move = LastUsedMove("pikachu", "tackle", 0)
        self.battle.mode = StandardBattleMode()

    def life_orb_is_ruled_out(self, *messages):
        self.battle.msg_list = list(messages)
        process_battle_updates(self.battle)
        return constants.LIFE_ORB in self.battle.opponent.active.impossible_items

    def test_ruled_out_when_the_move_does_damage(self):
        assert self.life_orb_is_ruled_out(
            "|move|p2a: Caterpie|Tackle|p1a: Pikachu",
            "|-damage|p1a: Pikachu|200/211",
        )

    @pytest.mark.parametrize(
        "messages",
        [
            [
                "|move|p2a: Caterpie|Tackle|p1a: Pikachu|[miss]",
                "|-miss|p2a: Caterpie|p1a: Pikachu",
            ],
            [
                "|move|p2a: Caterpie|Tackle|p1a: Pikachu",
                "|-immune|p1a: Pikachu",
            ],
            [
                "|move|p2a: Caterpie|Tackle|p1a: Pikachu",
                "|-activate|p1a: Pikachu|move: Protect",
            ],
            [
                "|move|p2a: Caterpie|Sucker Punch||[still]",
                "|-fail|p2a: Caterpie",
            ],
            [
                "|move|p2a: Caterpie|Tackle|p1: Pikachu|[notarget]",
                "|-fail|p2a: Caterpie",
            ],
            [
                "|move|p2a: Caterpie|Solar Beam||[still]",
                "|-prepare|p2a: Caterpie|Solar Beam",
            ],
            # gen4 does not take recoil from hitting a substitute
            [
                "|move|p2a: Caterpie|Tackle|p1a: Pikachu",
                "|-end|p1a: Pikachu|Substitute",
            ],
        ],
        ids=[
            "miss",
            "immune",
            "protect",
            "failed",
            "notarget",
            "charging",
            "substitute",
        ],
    )
    def test_not_ruled_out_when_the_move_does_no_damage(self, messages):
        assert not self.life_orb_is_ruled_out(
            *messages,
            # damage that did not come from the move
            "|-damage|p1a: Pikachu|180/211 brn|[from] brn",
        )

    def test_not_ruled_out_by_the_bots_own_move(self):
        assert not self.life_orb_is_ruled_out(
            "|move|p1a: Pikachu|Tackle|p2a: Caterpie",
            "|-damage|p2a: Caterpie|50/100",
        )

    def test_life_orb_is_set_when_it_reveals_itself(self):
        self.life_orb_is_ruled_out(
            "|move|p2a: Caterpie|Tackle|p1a: Pikachu",
            "|-damage|p1a: Pikachu|200/211",
            "|-damage|p2a: Caterpie|90/100|[from] item: Life Orb",
        )
        assert constants.LIFE_ORB == self.battle.opponent.active.item

    # mawile could have sheer force and clefable magic guard, which both prevent the recoil
    @pytest.mark.parametrize("name", ["mawile", "clefable"])
    def test_not_ruled_out_when_its_ability_could_prevent_recoil(self, name):
        self.battle.opponent.active = Pokemon(name, 100)
        assert not self.life_orb_is_ruled_out(
            "|move|p2a: {}|Tackle|p1a: Pikachu".format(name.title()),
            "|-damage|p1a: Pikachu|200/211",
        )


class TestRuleOutLeftovers:
    """Leftovers heals at the end of the turn, so not seeing it with missing hp rules it out"""

    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pikachu", 100)
        self.battle.opponent.active = Pokemon("caterpie", 100)

    def leftovers_is_ruled_out(self, *messages):
        self.battle.msg_list = [*messages, "|upkeep"]
        process_battle_updates(self.battle)
        impossible_items = self.battle.opponent.active.impossible_items
        assert (constants.LEFTOVERS in impossible_items) == (
            constants.BLACK_SLUDGE in impossible_items
        )
        return constants.LEFTOVERS in impossible_items

    def test_ruled_out_with_missing_hp(self):
        self.battle.opponent.active.hp -= 50
        assert self.leftovers_is_ruled_out()

    def test_not_ruled_out_at_full_hp(self):
        assert not self.leftovers_is_ruled_out()

    def test_not_ruled_out_when_it_fainted(self):
        assert not self.leftovers_is_ruled_out(
            "|-damage|p2a: Caterpie|0 fnt", "|faint|p2a: Caterpie"
        )
        assert self.battle.opponent.active.impossible_items.isdisjoint(
            {"flameorb", "toxicorb"}
        )

    @pytest.mark.parametrize(
        "source",
        [
            "[from] psn",
            "[from] brn",
            "[from] Leech Seed|[of] p1a: Pikachu",
            "[from] Curse",
            "[from] Salt Cure",
            "[from] move: Whirlpool|[partiallytrapped]",
            "[from] ability: Bad Dreams|[of] p1a: Pikachu",
            "[from] ability: Liquid Ooze|[of] p1a: Pikachu",
        ],
    )
    def test_damage_that_happens_after_leftovers(self, source):
        damage = "|-damage|p2a: Caterpie|{}/100|" + source
        # it was at full hp when leftovers would have healed
        assert not self.leftovers_is_ruled_out(damage.format(94))
        # it was missing hp a turn later
        assert self.leftovers_is_ruled_out(damage.format(88))

    @pytest.mark.parametrize(
        "source", ["", "|[from] Sandstorm", "|[from] Stealth Rock"]
    )
    def test_ruled_out_after_damage_that_happens_before_leftovers(self, source):
        assert self.leftovers_is_ruled_out(
            "|-damage|p2a: Caterpie|94/100" + source,
            "|-damage|p2a: Caterpie|88/100 psn|[from] psn",
        )

    def test_damage_to_the_bot_does_not_matter(self):
        self.battle.opponent.active.hp -= 50
        assert self.leftovers_is_ruled_out(
            "|-damage|p1a: Pikachu|198/211 psn|[from] psn"
        )

    @pytest.mark.parametrize("effect", ["move: Heal Block", "Embargo"])
    def test_not_ruled_out_while_it_is_blocked(self, effect):
        self.battle.opponent.active.hp -= 50
        assert not self.leftovers_is_ruled_out("|-start|p2a: Caterpie|" + effect)
        # it was still blocked on the turn that it ends
        assert not self.leftovers_is_ruled_out("|-end|p2a: Caterpie|" + effect)
        assert self.leftovers_is_ruled_out()


class TestSpeedRangeModifiers:
    """The bot has 200 speed and moves first unless stated otherwise"""

    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pikachu", 100)
        self.battle.user.active.stats[constants.SPEED] = 200
        self.battle.opponent.active = Pokemon("caterpie", 100)
        self.battle.user.last_selected_move = LastUsedMove("pikachu", "tackle", 0)

    def speed_range(self, *messages, bot_first=True):
        if not messages:
            messages = [
                "|move|p1a: Pikachu|Tackle|p2a: Caterpie",
                "|move|p2a: Caterpie|Tackle|p1a: Pikachu",
            ]
            if not bot_first:
                messages.reverse()
        check_speed_ranges(self.battle, parse_lines(messages))
        return tuple(self.battle.opponent.active.speed_range)

    def is_skipped(self, *messages, **kwargs):
        return (0, float("inf")) == self.speed_range(*messages, **kwargs)

    @pytest.mark.parametrize(
        "ability, weather",
        [
            ("chlorophyll", constants.Weather.SUN),
            ("chlorophyll", constants.Weather.DESOLATE_LAND),
            ("swiftswim", constants.Weather.RAIN),
            ("swiftswim", constants.Weather.HEAVY_RAIN),
            ("sandrush", constants.Weather.SAND),
            ("slushrush", constants.Weather.SNOW),
        ],
    )
    def test_bots_weather_ability(self, ability, weather):
        self.battle.user.active.ability = ability
        assert (0, 200) == self.speed_range()
        self.battle.opponent.active.speed_range = StatRange(0, float("inf"))
        self.battle.weather = weather
        assert (0, 400) == self.speed_range()

    def test_bots_quick_feet_with_any_status(self):
        self.battle.user.active.ability = "quickfeet"
        self.battle.user.active.status = constants.Status.TOXIC
        assert (0, 300) == self.speed_range()

    def test_bots_quark_drive(self):
        self.battle.user.active.volatile_statuses.append("quarkdrivespe")
        assert (0, 300) == self.speed_range()

    def test_opponents_quark_drive(self):
        self.battle.opponent.active.volatile_statuses.append("quarkdrivespe")
        assert (0, 133) == self.speed_range()

    def test_bots_unburden_ends_when_it_switches_out(self):
        self.battle.user.active.ability = "unburden"
        self.battle.user.active.item = None
        assert (0, 200) == self.speed_range()
        self.battle.opponent.active.speed_range = StatRange(0, float("inf"))
        self.battle.user.active.volatile_statuses.append("unburden")
        assert (0, 400) == self.speed_range()

    def test_maximum_allows_for_rounding(self):
        # 401 speed is 200 while paralyzed, which ties with the bot
        self.battle.opponent.active.status = constants.Status.PARALYZED
        assert (0, 401) == self.speed_range()

    def test_opponents_speed_ability_is_considered_once_it_is_known(self):
        self.battle.weather = constants.Weather.RAIN
        self.battle.opponent.active.ability = "swiftswim"
        assert self.is_skipped(bot_first=False)

    def test_opponent_that_could_have_quick_feet_with_toxic(self):
        self.battle.opponent.active = Pokemon("ursaring", 100)
        assert not self.is_skipped(bot_first=False)
        self.battle.opponent.active = Pokemon("ursaring", 100)
        self.battle.opponent.active.status = constants.Status.TOXIC
        assert self.is_skipped(bot_first=False)

    def test_bots_status_move_with_mycelium_might(self):
        # it moves after everything with the same priority
        self.battle.user.active.ability = "myceliummight"
        assert self.is_skipped(
            "|move|p2a: Caterpie|Tackle|p1a: Pikachu",
            "|move|p1a: Pikachu|Spore|p2a: Caterpie",
        )
        assert (200, float("inf")) == self.speed_range(bot_first=False)

    def test_traced_prankster(self):
        self.battle.user.active.ability = "prankster"
        assert self.is_skipped(
            "|move|p1a: Pikachu|Toxic|p2a: Caterpie",
            "|move|p2a: Caterpie|Tackle|p1a: Pikachu",
        )

    def test_mega_evolving_that_turn(self):
        assert self.is_skipped(
            "|-mega|p2a: Caterpie|Caterpie|Caterpite",
            "|move|p1a: Pikachu|Tackle|p2a: Caterpie",
            "|move|p2a: Caterpie|Tackle|p1a: Pikachu",
        )

    @pytest.mark.parametrize("side", ["user", "opponent"])
    @pytest.mark.parametrize("generation, skipped", [("gen4", True), ("gen5", False)])
    def test_simple_with_speed_boosts(self, side, generation, skipped):
        # from gen5 the doubled boosts are in the protocol
        self.battle.generation = generation
        active = getattr(self.battle, side).active
        active.ability = "simple"
        active.boosts[constants.SPEED] = -1
        assert skipped == self.is_skipped()


class TestSpeedRangeIsForgotten:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pikachu", 100)
        self.battle.opponent.active = Pokemon("caterpie", 100)

    def test_forme_change_with_another_speed(self):
        eiscue = Pokemon("eiscue", 100)
        eiscue.speed_range = StatRange(100, 200)
        eiscue.forme_change("Eiscue-Noice, L100")
        assert (0, float("inf")) == eiscue.speed_range

    def test_forme_change_with_the_same_speed(self):
        aegislash = Pokemon("aegislash", 100)
        aegislash.speed_range = StatRange(100, 200)
        aegislash.forme_change("Aegislash-Blade, L100")
        assert (100, 200) == aegislash.speed_range

    def test_switching_in_as_another_forme(self):
        minior = Pokemon("minior", 100)
        minior.forme_change("Minior-Meteor, L100")
        minior.speed_range = StatRange(0, 169)
        self.battle.opponent.reserve = [minior]
        switch_or_drag(
            self.battle,
            parse_as(
                protocol_messages.Switch,
                ["", "switch", "p2a: Minior", "Minior, L100", "100/100"],
            ),
        )
        assert "minior" == self.battle.opponent.active.name
        assert (0, float("inf")) == self.battle.opponent.active.speed_range

    @pytest.mark.parametrize(
        "messages",
        [
            ["|-enditem|p2a: Caterpie|Choice Scarf|[from] move: Knock Off"],
            [
                "|-item|p1a: Pikachu|Choice Scarf|[from] move: Trick",
                "|-item|p2a: Caterpie|Leftovers|[from] move: Trick",
            ],
            [
                "|-item|p1a: Pikachu|Choice Scarf|[from] move: Trick",
                "|-enditem|p2a: Caterpie|Choice Scarf|[silent]",
            ],
        ],
        ids=["knockoff", "trick", "trick-without-item"],
    )
    def test_losing_choice_scarf(self, messages):
        self.battle.opponent.active.speed_range = StatRange(300, 400)
        self.battle.msg_list = messages
        process_battle_updates(self.battle)
        assert (200, 400) == self.battle.opponent.active.speed_range

    def test_losing_another_item(self):
        self.battle.opponent.active.speed_range = StatRange(300, 400)
        self.battle.msg_list = ["|-enditem|p2a: Caterpie|Leftovers"]
        process_battle_updates(self.battle)
        assert (300, 400) == self.battle.opponent.active.speed_range


class TestRevealZoroark:
    """Garchomp has leftovers and is at 80%. Then zoroark switches in, disguised as it"""

    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pikachu", 100)
        self.battle.user.last_selected_move = LastUsedMove("pikachu", "tackle", 0)
        self.battle.user.last_used_move = LastUsedMove("pikachu", "tackle", 0)

        self.garchomp = Pokemon("garchomp", 100)
        self.garchomp.hp = self.garchomp.max_hp * 0.8
        self.garchomp.item = "leftovers"
        self.garchomp.status = constants.Status.BURN
        self.garchomp.add_move("earthquake").current_pp = 10
        self.zoroark = Pokemon("zoroark", 100)
        self.zoroark.item = "lifeorb"
        self.battle.opponent.active = Pokemon("weedle", 100)
        self.battle.opponent.reserve = [self.garchomp, self.zoroark]
        self.apply("|switch|p2a: Garchomp|Garchomp, L100|60/100 par")

    def apply(self, *messages):
        self.battle.msg_list = list(messages)
        process_battle_updates(self.battle)

    @pytest.fixture(params=["replace", "inferred"])
    def reveal(self, request):
        def _reveal():
            if request.param == "replace":
                self.apply(
                    "|replace|p2a: Zoroark|Zoroark, L100",
                    "|-end|p2a: Zoroark|Illusion",
                )
            else:
                _switch_active_with_zoroark_from_reserves(
                    self.battle, self.battle.opponent, self.zoroark
                )
            assert self.battle.opponent.active is self.zoroark
            assert 1 == sum(p is self.garchomp for p in self.battle.opponent.reserve)
            assert self.zoroark not in self.battle.opponent.reserve

        return _reveal

    def test_status_at_switch_in_is_zoroarks(self, reveal):
        assert constants.Status.PARALYZED == self.battle.opponent.active.status
        reveal()
        assert constants.Status.PARALYZED == self.zoroark.status
        assert constants.Status.BURN == self.garchomp.status

    def test_hp(self, reveal):
        self.apply("|-damage|p2a: Garchomp|25/100 par")
        reveal()
        assert self.zoroark.max_hp * 0.25 == pytest.approx(self.zoroark.hp)
        assert self.garchomp.max_hp * 0.8 == pytest.approx(self.garchomp.hp)

    def test_disguise_forgets_what_was_learned_about_zoroark(self, reveal):
        assert self.garchomp.impossible_abilities
        self.garchomp.speed_range = StatRange(300, 400)
        self.garchomp.impossible_items.add("lifeorb")
        self.garchomp.can_have_choice_item = False
        self.garchomp.types = ["ghost"]
        reveal()
        assert set() == self.garchomp.impossible_abilities
        assert set() == self.garchomp.impossible_items
        assert (0, float("inf")) == self.garchomp.speed_range
        assert self.garchomp.can_have_choice_item
        assert ["dragon", "ground"] == self.garchomp.types
        assert "lifeorb" in self.zoroark.impossible_items
        assert not self.zoroark.can_have_choice_item

    def test_known_items_stay_where_they_are(self, reveal):
        reveal()
        assert "leftovers" == self.garchomp.item
        assert "lifeorb" == self.zoroark.item

    def test_item_lost_while_disguised_is_zoroarks(self, reveal):
        self.apply("|-enditem|p2a: Garchomp|Life Orb|[from] move: Knock Off")
        reveal()
        assert "leftovers" == self.garchomp.item
        assert self.garchomp.removed_item is None
        assert self.zoroark.item is None
        assert "lifeorb" == self.zoroark.removed_item

    def test_volatiles_and_boosts_are_zoroarks(self, reveal):
        self.apply(
            "|-boost|p2a: Garchomp|spa|2", "|-start|p2a: Garchomp|move: Leech Seed"
        )
        reveal()
        assert 2 == self.zoroark.boosts[constants.SPECIAL_ATTACK]
        assert "leechseed" in self.zoroark.volatile_statuses
        assert {} == dict(self.garchomp.boosts)
        assert [] == self.garchomp.volatile_statuses

    def test_switching_directly_from_the_pokemon_to_its_disguise(self, reveal):
        self.battle.opponent.active = self.garchomp
        self.garchomp.restore_before_switch_in()
        self.apply(
            "|-boost|p2a: Garchomp|atk|1",
            "|switch|p2a: Garchomp|Garchomp, L100|30/100",
        )
        assert self.battle.opponent.active is self.garchomp
        reveal()
        assert self.garchomp.max_hp * 0.8 == pytest.approx(self.garchomp.hp)
        assert self.zoroark.max_hp * 0.3 == pytest.approx(self.zoroark.hp)
        assert 0 == self.garchomp.boosts[constants.ATTACK]
        assert "leftovers" == self.garchomp.item

    def test_pp_taken_by_the_pressure_of_the_disguise_is_given_back(self, reveal):
        self.garchomp.ability = "pressure"
        thunderbolt = self.battle.user.active.add_move("thunderbolt")
        # used against the real garchomp
        self.battle.opponent.active = self.garchomp
        self.apply("|move|p1a: Pikachu|Thunderbolt|p2a: Garchomp")
        assert 2 == thunderbolt.max_pp - thunderbolt.current_pp

        self.apply(
            "|switch|p2a: Weedle|Weedle, L100|100/100",
            "|switch|p2a: Garchomp|Garchomp, L100|60/100 par",
        )
        self.apply("|move|p1a: Pikachu|Thunderbolt|p2a: Garchomp")
        assert 4 == thunderbolt.max_pp - thunderbolt.current_pp
        reveal()
        assert 3 == thunderbolt.max_pp - thunderbolt.current_pp
        assert "pressure" == self.garchomp.ability

    def test_move_known_from_before_and_its_pp(self, reveal):
        used = self.garchomp.get_move("earthquake")
        used.current_pp -= 2
        self.garchomp.moves_used_since_switch_in.add("earthquake")
        reveal()
        assert 10 == self.garchomp.get_move("earthquake").current_pp
        move_ = self.zoroark.get_move("earthquake")
        assert move_.max_pp - 2 == move_.current_pp


class TestProtectCount:
    PROTECT = ["|move|p2a: Umbreon|Protect||", "|-singleturn|p2a: Umbreon|Protect"]
    FAILED_PROTECT = ["|move|p2a: Umbreon|Protect||[still]", "|-fail|p2a: Umbreon"]
    ENDURE = [
        "|move|p2a: Umbreon|Endure|p2a: Umbreon",
        "|-singleturn|p2a: Umbreon|move: Endure",
    ]
    WIDE_GUARD = [
        "|move|p2a: Umbreon|Wide Guard|p2a: Umbreon",
        "|-singleturn|p2a: Umbreon|Wide Guard",
    ]
    FOUL_PLAY = ["|move|p2a: Umbreon|Foul Play|p1a: Pikachu"]
    FLINCH = ["|cant|p2a: Umbreon|flinch"]
    SWITCH = ["|switch|p2a: Weedle|Weedle, L100|100/100"]
    DRAGGED = PROTECT + ["|drag|p2a: Weedle|Weedle, L100|100/100"]

    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pikachu", 100)
        self.battle.user.last_selected_move = LastUsedMove("pikachu", "tackle", 0)
        self.battle.opponent.active = Pokemon("umbreon", 100)

    @pytest.mark.parametrize(
        "turns, expected",
        [
            ([PROTECT], [1]),
            ([PROTECT, PROTECT, PROTECT], [1, 2, 3]),
            ([PROTECT, ENDURE, WIDE_GUARD], [1, 2, 3]),
            ([PROTECT, FOUL_PLAY], [1, 0]),
            ([PROTECT, PROTECT, FOUL_PLAY], [1, 2, 0]),
            ([PROTECT, PROTECT, FAILED_PROTECT, PROTECT], [1, 2, 0, 1]),
            ([PROTECT, PROTECT, FLINCH], [1, 2, 0]),
            ([PROTECT, PROTECT, SWITCH], [1, 2, 0]),
            ([PROTECT, DRAGGED], [1, 0]),
        ],
    )
    def test_count_after_each_turn(self, turns, expected):
        counts = []
        for turn_number, messages in enumerate(turns, start=2):
            self.battle.msg_list = messages + ["|", "|upkeep", f"|turn|{turn_number}"]
            process_battle_updates(self.battle)
            counts.append(self.battle.opponent.side_conditions[constants.PROTECT])

        assert expected == counts
        assert 0 == self.battle.user.side_conditions[constants.PROTECT]

    def test_replacing_a_pokemon_that_fainted_after_using_protect(self):
        self.battle.msg_list = self.PROTECT + [
            "|-damage|p2a: Umbreon|0 fnt|[from] psn",
            "|faint|p2a: Umbreon",
            "|upkeep",
        ]
        process_battle_updates(self.battle)
        self.battle.msg_list = self.SWITCH + ["|turn|2"]
        process_battle_updates(self.battle)

        assert 0 == self.battle.opponent.side_conditions[constants.PROTECT]


class TestToxicCount:
    TOXIC = "|-status|p2a: Umbreon|tox"
    TOXIC_ORB = "|-status|p2a: Umbreon|tox|[from] item: Toxic Orb"
    DAMAGE = "|-damage|p2a: Umbreon|80/100 tox|[from] psn"
    POISON_HEAL = "|-heal|p2a: Umbreon|80/100 tox|[from] ability: Poison Heal"
    REST = "|-status|p2a: Umbreon|slp|[from] move: Rest"
    WAKE_UP = "|-curestatus|p2a: Umbreon|slp|[msg]"
    SWITCH = "|switch|p2a: Weedle|Weedle, L100|100/100"
    SWITCH_TOXIC = "|switch|p2a: Weedle|Weedle, L100|100/100 tox"
    FAINT = "|-damage|p2a: Umbreon|0 fnt|[from] psn"

    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pikachu", 100)
        self.battle.user.last_selected_move = LastUsedMove("pikachu", "tackle", 0)
        self.battle.opponent.active = Pokemon("umbreon", 100)

    def play_turns(self, turns):
        counts = []
        for turn_number, messages in enumerate(turns, start=2):
            self.battle.msg_list = messages + ["|", "|upkeep", f"|turn|{turn_number}"]
            process_battle_updates(self.battle)
            counts.append(self.battle.opponent.side_conditions[constants.TOXIC_COUNT])
        return counts

    @pytest.mark.parametrize(
        "turns, expected",
        [
            ([[TOXIC, DAMAGE], [DAMAGE], [DAMAGE]], [1, 2, 3]),
            # magic guard, or poison heal at full hp
            ([[TOXIC], [], []], [1, 2, 3]),
            ([[TOXIC, POISON_HEAL], [POISON_HEAL]], [1, 2]),
            ([[TOXIC_ORB], [POISON_HEAL], []], [0, 1, 2]),
            ([[TOXIC], [], [REST], [WAKE_UP], [TOXIC]], [1, 2, 0, 0, 1]),
            ([[TOXIC], [], [SWITCH]], [1, 2, 0]),
            ([[TOXIC], [], [SWITCH_TOXIC]], [1, 2, 1]),
            ([["|-status|p2a: Umbreon|psn"], []], [0, 0]),
            ([[TOXIC]] + [[]] * 16, list(range(1, 16)) + [15, 15]),
        ],
    )
    def test_count_after_each_turn(self, turns, expected):
        assert expected == self.play_turns(turns)
        assert 0 == self.battle.user.side_conditions[constants.TOXIC_COUNT]

    def test_replacing_a_pokemon_that_fainted_from_toxic(self):
        self.play_turns([[self.TOXIC]])
        self.battle.msg_list = [self.FAINT, "|faint|p2a: Umbreon", "|upkeep"]
        process_battle_updates(self.battle)
        self.battle.msg_list = [self.SWITCH_TOXIC, "|turn|3"]
        process_battle_updates(self.battle)

        assert 0 == self.battle.opponent.side_conditions[constants.TOXIC_COUNT]
        assert [1] == self.play_turns([[]])

    def test_gen2_counts_the_damage_instead_of_the_turns(self):
        self.battle.generation = "gen2"
        assert [1, 1] == self.play_turns([[self.TOXIC, self.DAMAGE], []])


class TestLockedMove:
    HIT = ["|move|p2a: Garchomp|Outrage|p1a: Pikachu", "|-damage|p1a: Pikachu|90/100"]
    HIT_SUBSTITUTE = [
        "|move|p2a: Garchomp|Outrage|p1a: Pikachu",
        "|-activate|p1a: Pikachu|move: Substitute|[damage]",
    ]
    MISS = [
        "|move|p2a: Garchomp|Outrage|p1a: Pikachu|[from] lockedmove|[miss]",
        "|-miss|p2a: Garchomp|p1a: Pikachu",
    ]
    PROTECTED = [
        "|move|p2a: Garchomp|Outrage|p1a: Pikachu",
        "|-activate|p1a: Pikachu|move: Protect",
    ]
    IMMUNE = [
        "|move|p2a: Garchomp|Outrage|p1a: Pikachu",
        "|-immune|p1a: Pikachu",
    ]
    NO_TARGET = [
        "|move|p2a: Garchomp|Outrage|p1: Pikachu|[from] lockedmove|[notarget]",
        "|-fail|p2a: Garchomp",
    ]
    FATIGUE = HIT + ["|-start|p2a: Garchomp|confusion|[fatigue]"]
    FLINCH = ["|cant|p2a: Garchomp|flinch"]
    FALLS_ASLEEP = HIT + ["|-status|p2a: Garchomp|slp"]
    Z_MOVE = [
        "|-zpower|p2a: Garchomp",
        "|move|p2a: Garchomp|Devastating Drake|p1a: Pikachu|[zeffect]",
        "|-damage|p1a: Pikachu|90/100",
    ]
    HIT_THEN_OTHER_FAILS = HIT + [
        "|move|p1a: Pikachu|Substitute|p1a: Pikachu",
        "|-fail|p1a: Pikachu|move: Substitute",
        "|move|p1a: Pikachu|Thunder Wave||[still]",
        "|-fail|p1a: Pikachu",
    ]

    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pikachu", 100)
        self.battle.user.last_selected_move = LastUsedMove("pikachu", "tackle", 0)
        self.battle.opponent.active = Pokemon("garchomp", 100)

    def is_locked_after_each_turn(self, turns):
        """Before and after the end of every turn, as one string for each turn"""
        locked = []
        for turn_number, messages in enumerate(turns, start=2):
            result = ""
            if locked and locked[-1][1] == "Y" and self.battle.generation != "gen2":
                # PS marks the later turns
                messages = [
                    m + "|[from] lockedmove"
                    if "|Outrage|" in m and "[from] lockedmove" not in m
                    else m
                    for m in messages
                ]
            for chunk in (messages, ["|", "|upkeep", f"|turn|{turn_number}"]):
                self.battle.msg_list = list(chunk)
                process_battle_updates(self.battle)
                volatiles = self.battle.opponent.active.volatile_statuses
                assert volatiles.count(constants.LOCKED_MOVE) <= 1
                result += "Y" if constants.LOCKED_MOVE in volatiles else "n"
            locked.append(result)
        return locked

    @pytest.mark.parametrize(
        "turns, expected",
        [
            ([HIT, HIT, HIT], ["YY", "YY", "nn"]),
            ([HIT, FATIGUE], ["YY", "nn"]),
            ([HIT_SUBSTITUTE], ["YY"]),
            ([HIT_THEN_OTHER_FAILS], ["YY"]),
            ([PROTECTED], ["nn"]),
            ([IMMUNE], ["nn"]),
            ([HIT, MISS], ["YY", "nn"]),
            ([HIT, PROTECTED, HIT, HIT], ["YY", "nn", "YY", "YY"]),
            ([HIT, IMMUNE], ["YY", "nn"]),
            ([HIT, NO_TARGET], ["YY", "nn"]),
            ([HIT, FLINCH], ["YY", "Yn"]),
            ([FALLS_ASLEEP], ["Yn"]),
        ],
    )
    def test_modern_generations(self, turns, expected):
        assert expected == self.is_locked_after_each_turn(turns)
        if expected[-1][1] == "n":
            durations = self.battle.opponent.active.volatile_status_durations
            assert 0 == durations[constants.LOCKED_MOVE]

    @pytest.mark.parametrize(
        "turns, expected",
        [
            ([HIT, HIT, HIT], ["YY", "YY", "Yn"]),
            ([PROTECTED], ["nn"]),
            ([HIT, PROTECTED], ["YY", "YY"]),
            ([HIT, MISS], ["YY", "Yn"]),
            ([HIT, IMMUNE], ["YY", "Yn"]),
        ],
    )
    def test_gen4_ends_at_the_end_of_the_turn(self, turns, expected):
        self.battle.generation = "gen4"
        assert expected == self.is_locked_after_each_turn(turns)

    @pytest.mark.parametrize(
        "turns, expected",
        [
            ([HIT, MISS, HIT], ["YY", "YY", "nn"]),
            ([PROTECTED], ["YY"]),
            ([HIT, FLINCH], ["YY", "Yn"]),
        ],
    )
    def test_gen2_does_not_need_to_hit(self, turns, expected):
        self.battle.generation = "gen2"
        assert expected == self.is_locked_after_each_turn(turns)

    def test_z_move_does_not_lock(self):
        self.battle.generation = "gen7"
        self.battle.opponent.active.add_move("outrage")
        assert ["nn"] == self.is_locked_after_each_turn([self.Z_MOVE])

    def test_z_move_used_by_the_bot_does_not_lock(self):
        self.battle.generation = "gen7"
        self.battle.user.active.add_move("outrage")
        self.battle.user.last_selected_move = LastUsedMove("pikachu", "outrage", 0)
        self.battle.msg_list = [
            m.replace("p2a: Garchomp", "p1a: Pikachu").replace(
                "|p1a: Pikachu|[zeffect]", "|p2a: Garchomp|[zeffect]"
            )
            for m in self.Z_MOVE[:2]
        ]
        process_battle_updates(self.battle)
        assert [] == self.battle.user.active.volatile_statuses


class TestNewLockedMoveWhileConfused:
    FIRST_USE = "|move|p2a: Garchomp|Outrage|p1a: Weedle"
    LATER_USE = "|move|p2a: Garchomp|Outrage|p1a: Weedle|[from] lockedmove"

    def is_locked_after(self, generation, *moves):
        battle = Battle(None)
        battle.generation = generation
        battle.mode = StandardBattleMode()
        battle.user.name = "p1"
        battle.opponent.name = "p2"
        battle.user.active = Pokemon("weedle", 100)
        battle.user.last_selected_move = LastUsedMove("weedle", "tackle", 0)
        battle.opponent.active = Pokemon("garchomp", 100)
        # its confusion from fatigue is not shown because it is confused already
        battle.opponent.active.volatile_statuses = [constants.CONFUSION]
        for move_message in moves:
            battle.msg_list = [move_message, "|-damage|p1a: Weedle|50/100", "|upkeep"]
            process_battle_updates(battle)
        locked = battle.opponent.active.volatile_statuses.count(constants.LOCKED_MOVE)
        assert locked <= 1
        return bool(locked)

    @pytest.mark.parametrize("generation", ["gen3", "gen5", "gen9"])
    @pytest.mark.parametrize(
        "moves, locked",
        [
            # the first one ended after two turns
            ([FIRST_USE, LATER_USE, FIRST_USE], True),
            ([FIRST_USE, LATER_USE, FIRST_USE, LATER_USE], True),
            ([FIRST_USE, LATER_USE, LATER_USE], False),
            (
                [FIRST_USE, LATER_USE, "|move|p2a: Garchomp|Earthquake|p1a: Weedle"],
                False,
            ),
        ],
    )
    def test_move_without_the_marker_starts_a_new_lock(self, generation, moves, locked):
        assert locked == self.is_locked_after(generation, *moves)

    def test_gen2_does_not_have_the_marker(self):
        assert not self.is_locked_after("gen2", *[self.FIRST_USE] * 3)


class TestBoosterEnergy:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pincurchin", 100)
        self.battle.user.last_selected_move = LastUsedMove("pincurchin", "scald", 0)
        self.battle.opponent.active = Pokemon("caterpie", 100)

    def ruled_out_after(self, name, *messages):
        self.battle.opponent.reserve = [Pokemon(name, 100)]
        self.battle.msg_list = [
            "|switch|p2a: Opponent|{}, L100|100/100".format(name),
            *messages,
        ]
        process_battle_updates(self.battle)
        assert name == self.battle.opponent.active.name
        return "boosterenergy" in self.battle.opponent.active.impossible_items

    @pytest.mark.parametrize(
        "name, terrain, weather, ruled_out",
        [
            ("ironthorns", None, None, True),
            ("ironthorns", constants.Terrain.ELECTRIC, None, False),
            ("ironthorns", None, constants.Weather.SUN, True),
            ("greattusk", None, constants.Weather.SUN, False),
            ("greattusk", None, constants.Weather.RAIN, True),
            ("greattusk", constants.Terrain.ELECTRIC, None, True),
            # shows nothing when it holds one
            ("caterpie", None, None, False),
        ],
    )
    def test_not_ruled_out_when_the_field_activates_the_ability(
        self, name, terrain, weather, ruled_out
    ):
        self.battle.field = terrain
        self.battle.weather = weather
        assert ruled_out == self.ruled_out_after(name)

    def test_field_that_changes_after_both_sides_switched_in(self):
        assert not self.ruled_out_after(
            "ironthorns",
            "|-fieldstart|move: Electric Terrain|[from] ability: Electric Surge|[of] p1a: Pincurchin",
            "|-activate|p2a: Opponent|ability: Quark Drive",
            "|-start|p2a: Opponent|quarkdriveatk",
        )

    def test_not_ruled_out_when_neutralizing_gas_suppresses_the_ability(self):
        self.battle.user.active = Pokemon("weezinggalar", 100)
        self.battle.user.active.ability = "neutralizinggas"
        assert not self.ruled_out_after("ironthorns")

    def test_stays_ruled_out_when_the_field_changes_later(self):
        assert self.ruled_out_after(
            "ironthorns",
            "|move|p2a: Opponent|Stone Edge|p1a: Pincurchin",
            "|-damage|p1a: Pincurchin|50/100",
            "|-fieldstart|move: Electric Terrain|[from] ability: Electric Surge|[of] p1a: Pincurchin",
            "|-activate|p2a: Opponent|ability: Quark Drive",
        )


class TestGuessesAboutTheOpponent:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pikachu", 100)
        self.battle.user.last_selected_move = LastUsedMove("pikachu", "tackle", 0)
        self.battle.opponent.active = Pokemon("caterpie", 100)
        self.battle.opponent.reserve = [Pokemon("pelipper", 100)]

    def process(self, *messages):
        self.battle.msg_list = list(messages)
        process_battle_updates(self.battle)

    @pytest.mark.parametrize(
        "messages, ruled_out",
        [
            ([], {"drizzle", "drought"}),
            (
                ["|-weather|RainDance|[from] ability: Drizzle|[of] p1a: Pikachu"],
                {"drought"},
            ),
            # it would have replaced its own weather
            (
                ["|-weather|SunnyDay|[from] ability: Drought|[of] p1a: Pikachu"],
                {"drizzle"},
            ),
            (
                [
                    "|-weather|DesolateLand|[from] ability: Desolate Land|[of] p1a: Pikachu"
                ],
                set(),
            ),
            # its own ability says nothing about the bot's
            (["|-weather|RainDance|[upkeep]"], {"drizzle", "drought"}),
            # it was seen without the weather
            (
                [
                    "|move|p2a: Pelipper|Roost|p2a: Pelipper",
                    "|-weather|RainDance|[from] ability: Drizzle|[of] p1a: Pikachu",
                ],
                {"drizzle", "drought"},
            ),
        ],
    )
    def test_weather_started_after_both_sides_switched_in(self, messages, ruled_out):
        self.process("|switch|p2a: Pelipper|Pelipper, L100, F|100/100", *messages)
        abilities = self.battle.opponent.active.impossible_abilities
        assert ruled_out == abilities & {"drizzle", "drought"}

    @pytest.mark.parametrize(
        "terrain, messages, ruled_out",
        [
            (None, ["|upkeep"], True),
            (constants.Terrain.GRASSY, ["|upkeep"], True),
            (constants.Terrain.MISTY, ["|upkeep"], False),
            # the terrain ends before the orbs activate
            (constants.Terrain.MISTY, ["|-fieldend|Misty Terrain", "|upkeep"], True),
        ],
    )
    def test_status_orbs_in_misty_terrain(self, terrain, messages, ruled_out):
        self.battle.field = terrain
        self.process(*messages)
        items = self.battle.opponent.active.impossible_items
        assert ruled_out == ("flameorb" in items) == ("toxicorb" in items)

    @pytest.mark.parametrize(
        "generation, speed, boost, status, item, expected",
        [
            # 59.75 is rounded to the nearest
            ("gen3", 239, 0, constants.Status.PARALYZED, None, 60),
            ("gen4", 239, 0, constants.Status.PARALYZED, None, 60),
            # 59.5 is rounded down
            ("gen4", 238, 0, constants.Status.PARALYZED, None, 59),
            # paralysis is always rounded down after the other modifiers
            ("gen5", 239, 0, constants.Status.PARALYZED, None, 59),
            ("gen9", 239, 0, constants.Status.PARALYZED, None, 119),
            # boosts are always rounded down
            ("gen4", 91, -1, None, None, 60),
            ("gen9", 101, 1, None, None, 151),
            # 151.5 -> 151 -> 226.5 -> 226
            ("gen9", 101, 1, None, "choicescarf", 226),
        ],
    )
    def test_effective_speed_is_rounded_like_ps(
        self, generation, speed, boost, status, item, expected
    ):
        self.battle.generation = generation
        pkmn = self.battle.user.active
        pkmn.stats[constants.SPEED] = speed
        pkmn.boosts[constants.SPEED] = boost
        pkmn.status = status
        pkmn.item = item
        assert expected == self.battle.get_effective_speed(self.battle.user)

    def _speed_range(self, bot, opponent, bot_first):
        self.battle.generation = "gen4"
        for pkmn, (speed, speed_boost, pkmn_status) in (
            (self.battle.user.active, bot),
            (self.battle.opponent.active, opponent),
        ):
            pkmn.stats[constants.SPEED] = speed
            pkmn.boosts[constants.SPEED] = speed_boost
            pkmn.status = pkmn_status
        moves = [
            "|move|p1a: Pikachu|Tackle|p2a: Caterpie",
            "|move|p2a: Caterpie|Tackle|p1a: Pikachu",
        ]
        self.process(*(moves if bot_first else reversed(moves)))
        return self.battle.opponent.active.speed_range

    def test_speed_tie_caused_by_rounding(self):
        # both have an effective speed of 60, so either can go first
        slowed, paralyzed = (91, -1, None), (239, 0, constants.Status.PARALYZED)
        assert 239 == self._speed_range(slowed, paralyzed, bot_first=False).min

        self.battle.opponent.active = Pokemon("caterpie", 100)
        assert 91 == self._speed_range(paralyzed, slowed, bot_first=True).max


class TestMovesOfUndetectedZoroark:
    def moves_after(self, *used, known=("uturn",)):
        battle = Battle(None)
        battle.generation = "gen5"
        battle.mode = StandardBattleMode()
        battle.user.name = "p1"
        battle.opponent.name = "p2"
        battle.user.active = Pokemon("pikachu", 100)
        battle.user.last_selected_move = LastUsedMove("pikachu", "tackle", 0)
        battle.opponent.active = Pokemon("gligar", 100)
        for name in known:
            battle.opponent.active.add_move(name)
        battle.msg_list = ["|move|p2a: Gligar|{}|p1a: Pikachu".format(m) for m in used]
        process_battle_updates(battle)
        return [m.name for m in battle.opponent.active.moves]

    def test_forgotten_once_the_pokemon_used_four_others(self):
        moves = ["taunt", "earthquake", "toxic", "roost"]
        assert moves == self.moves_after("Taunt", "Earthquake", "Toxic", "Roost")

    def test_forgotten_when_the_last_of_the_four_was_known_already(self):
        moves = ["taunt", "earthquake", "toxic", "roost"]
        used = ("Roost", "Taunt", "Earthquake", "Toxic")
        assert moves == self.moves_after(*used, known=("uturn", *moves[:3]))

    def test_kept_while_it_can_be_its_own(self):
        moves = ["uturn", "taunt", "earthquake", "toxic"]
        assert moves == self.moves_after("Taunt", "Earthquake", "Toxic")

    def test_unclear_which_one_is_wrong(self):
        known = ("uturn", "taunt", "earthquake", "toxic")
        assert [*known, "roost"] == self.moves_after("Roost", known=known)


class TestPpAndUltraBurst:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen7"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pikachu", 100)
        self.battle.user.last_selected_move = LastUsedMove("pikachu", "tackle", 0)
        self.battle.opponent.active = Pokemon("bisharp", 100)

    def process(self, *messages):
        self.battle.msg_list = list(messages)
        process_battle_updates(self.battle)

    def pp_used(self, name):
        move = self.battle.opponent.active.get_move(name)
        return move.max_pp - move.current_pp

    @pytest.mark.parametrize("ability, used", [("static", 1), ("pressure", 2)])
    def test_pursuit_on_a_pokemon_switching_out(self, ability, used):
        self.battle.user.active.ability = ability
        self.process(
            "|-activate|p1a: Pikachu|move: Pursuit",
            "|move|p2a: Bisharp|Pursuit|p1a: Pikachu|[from] Pursuit",
            "|-damage|p1a: Pikachu|50/100",
        )
        assert used == self.pp_used("pursuit")
        assert "pursuit" == self.battle.opponent.last_used_move.move

    @pytest.mark.parametrize("source", ["move: Copycat", "ability: Magic Bounce"])
    def test_moves_that_were_not_chosen_are_still_ignored(self, source):
        self.process("|move|p2a: Bisharp|Toxic|p1a: Pikachu|[from] " + source)
        assert self.battle.opponent.active.get_move("toxic") is None

    @pytest.mark.parametrize(
        "ability, berry, move, pp, expected",
        [
            (None, "Leppa Berry", "Revival Blessing", 0, 1),
            (None, "Leppa Berry", "Tackle", 0, 10),
            (None, "Leppa Berry", "Tackle", 50, 56),
            ("ripen", "Leppa Berry", "Tackle", 0, 20),
            (None, "Mystery Berry", "Tackle", 0, 5),
        ],
    )
    def test_berry_restores_pp(self, ability, berry, move, pp, expected):
        pkmn = self.battle.opponent.active
        pkmn.ability = ability
        move_object = pkmn.add_move(normalize_name(move))
        move_object.current_pp = pp
        self.process(
            "|-enditem|p2a: Bisharp|{}|[eat]".format(berry),
            "|-activate|p2a: Bisharp|item: {}|{}|[consumed]".format(berry, move),
        )
        assert expected == move_object.current_pp

    def test_unknown_z_move_is_remembered(self):
        self.process("|move|p2a: Bisharp|Tackle|p1a: Pikachu")
        assert not self.battle.opponent.active.used_unknown_z_move
        self.process(
            "|-zpower|p2a: Bisharp",
            "|move|p2a: Bisharp|Black Hole Eclipse|p1a: Pikachu|[zeffect]",
        )
        assert self.battle.opponent.active.used_unknown_z_move

    @pytest.mark.parametrize("bursts", [True, False])
    def test_ultra_burst_turn_says_nothing_about_speed(self, bursts):
        self.battle.user.active.stats[constants.SPEED] = 200
        burst = ["|-burst|p1a: Pikachu|Necrozma|Ultranecrozium Z"] if bursts else []
        self.process(
            *burst,
            "|move|p1a: Pikachu|Tackle|p2a: Bisharp",
            "|move|p2a: Bisharp|Tackle|p1a: Pikachu",
        )
        expected = float("inf") if bursts else 200
        assert expected == self.battle.opponent.active.speed_range.max


class TestRuledOutSets:
    SWITCH = "|switch|p2a: Purugly|Purugly, L89, F|100/100"

    @pytest.fixture(autouse=True)
    def _setup(self, monkeypatch):
        self.battle = Battle(None)
        monkeypatch.setattr(FoulPlayConfig, "pokemon_format", "gen5randombattle")
        self.battle.mode = RandomBattleMode()
        self.battle.generation = "gen5"
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string("gen5randombattle")
        )
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("beartic", 88)
        self.battle.user.last_selected_move = LastUsedMove("beartic", "icebeam", 0)
        self.battle.user.active.ability = "swiftswim"
        self.battle.user.active.item = "leftovers"
        self.battle.user.active.add_move("icebeam")
        self.battle.opponent.active = Pokemon("caterpie", 100)
        self.battle.opponent.reserve = [Pokemon("purugly", 89)]
        self.process(self.SWITCH)

    def process(self, *messages):
        self.battle.msg_list = list(messages)
        process_battle_updates(self.battle)

    @property
    def sets(self):
        return self.battle.mode.datasets.get_pkmn_sets_from_pkmn_name(
            Pokemon("purugly", 89)
        )

    def rule_out(self, condition):
        """Like the damage checks do"""
        self.battle.ruled_out_sets.remember(self.sets)
        self.sets[:] = [s for s in self.sets if not condition(s)]
        assert self.sets

    @staticmethod
    def has_uturn(pkmn_set):
        return "uturn" in pkmn_set.pkmn_moveset.moves

    def test_damage_dealt_to_a_disguised_zoroark(self):
        before = list(self.sets)
        self.process(
            "|move|p1a: Beartic|Ice Beam|p2a: Purugly",
            "|-damage|p2a: Purugly|60/100",
        )
        # too much for its sets with thick fat
        assert {"defiant"} == {s.pkmn_set.ability for s in self.sets}

        self.process("|replace|p2a: Zoroark|Zoroark, L81, F")
        assert before == self.sets

    def test_damage_ruled_out_the_sets_with_a_move_that_is_used_later(self):
        max_hp = int(self.battle.user.active.max_hp)
        self.process(
            "|move|p2a: Purugly|Return|p1a: Beartic",
            "|-damage|p1a: Beartic|{}/{}".format(max_hp - 160, max_hp),
        )
        assert self.sets
        assert not any(self.has_uturn(s) for s in self.sets)

        self.process("|move|p2a: Purugly|U-turn|p1a: Beartic")
        assert any(self.has_uturn(s) for s in self.sets)
        assert self.battle.mode.get_all_remaining_sets(self.battle.opponent.active)

    def test_zoroark_reveal_restores_the_sets_of_its_disguise(self):
        before = list(self.sets)
        self.rule_out(self.has_uturn)
        assert len(self.sets) < len(before)

        self.process(
            "|replace|p2a: Zoroark|Zoroark, L81, F",
            "|-end|p2a: Zoroark|Illusion",
        )
        assert before == self.sets

    def test_inferred_zoroark_restores_the_sets_of_its_disguise(self):
        before = list(self.sets)
        self.rule_out(self.has_uturn)

        self.process("|move|p2a: Purugly|Dark Pulse|p1a: Beartic")
        assert "zoroark" == self.battle.opponent.active.name
        assert before == self.sets

    def test_sets_ruled_out_before_the_disguise_stay_ruled_out(self):
        self.rule_out(self.has_uturn)
        without_uturn = list(self.sets)
        self.process("|switch|p2a: Caterpie|Caterpie, L100, F|100/100")
        self.process(self.SWITCH)
        self.rule_out(lambda s: s is without_uturn[0])

        self.process("|replace|p2a: Zoroark|Zoroark, L81, F")
        assert without_uturn == self.sets

    def test_move_that_no_remaining_set_has(self):
        before = list(self.sets)
        self.rule_out(self.has_uturn)
        self.process("|move|p2a: Purugly|U-turn|p1a: Beartic")

        assert "purugly" == self.battle.opponent.active.name
        # in the same order, and still without any other set that was ruled out
        assert before == self.sets

    def test_only_sets_with_every_known_move_are_restored(self):
        before = list(self.sets)
        others = [s for s in before if not self.has_uturn(s)]
        ruled_out_other = others[0]
        self.rule_out(lambda s: self.has_uturn(s) or s is ruled_out_other)
        self.process("|move|p2a: Purugly|U-turn|p1a: Beartic")
        assert not any(s is ruled_out_other for s in self.sets)
        assert len(before) - 1 == len(self.sets)

    def test_nothing_is_restored_while_a_remaining_set_fits(self):
        with_uturn = [s for s in self.sets if self.has_uturn(s)]
        assert len(with_uturn) > 1
        self.rule_out(lambda s: s is with_uturn[0])
        remaining = list(self.sets)
        self.process("|move|p2a: Purugly|U-turn|p1a: Beartic")
        assert remaining == self.sets

    def test_battle_copies_share_the_record(self):
        assert deepcopy(self.battle).ruled_out_sets is self.battle.ruled_out_sets


class TestFalseConclusions:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("espeon", 100)
        self.battle.user.last_selected_move = LastUsedMove("espeon", "psyshock", 0)
        self.battle.opponent.active = Pokemon("heatran", 100)

    def process(self, *messages):
        self.battle.msg_list = list(messages)
        process_battle_updates(self.battle)

    def use_random_battle(self, generation):
        self.battle.generation = generation
        self.battle.mode = RandomBattleMode()
        self.battle.mode.datasets.initialize(
            FormatSpec.from_format_string(generation + "randombattle")
        )

    def test_greninja_ash_is_not_a_zoroark(self):
        self.use_random_battle("gen7")
        self.battle.opponent.active = Pokemon("greninja", 79)
        dark_pulse = "|move|p2a: Greninja|Dark Pulse|p1a: Espeon"
        self.process(
            dark_pulse,
            "|-activate|p2a: Greninja|ability: Battle Bond",
            "|detailschange|p2a: Greninja|Greninja-Ash, L79, M",
        )
        self.process(dark_pulse)
        assert "greninjaash" == self.battle.opponent.active.name
        remaining = self.battle.mode.get_all_remaining_sets(self.battle.opponent.active)
        assert {"battlebond"} == {s.pkmn_set.ability for s in remaining}

    @pytest.mark.parametrize(
        "messages, name",
        [
            (
                [
                    "|move|p1a: Espeon|Psyshock|p2a: Heatran",
                    "|-damage|p2a: Heatran|80/100",
                    "|move|p2a: Heatran|Toxic|p1a: Espeon",
                    "|move|p1a: Espeon|Toxic|p2a: Heatran|[from] ability: Magic Bounce",
                    "|-immune|p2a: Heatran",
                ],
                "heatran",
            ),
            # the poison is from synchronize, the move did damage already
            (
                [
                    "|move|p1a: Espeon|Psyshock|p2a: Heatran",
                    "|-damage|p2a: Heatran|80/100",
                    "|-activate|p1a: Espeon|ability: Synchronize",
                    "|-immune|p2a: Heatran",
                ],
                "heatran",
            ),
            # the same, but because of a move from the opponent
            (
                [
                    "|move|p1a: Espeon|Psyshock|p2a: Heatran|[miss]",
                    "|-miss|p1a: Espeon|p2a: Heatran",
                    "|move|p2a: Heatran|Toxic|p1a: Espeon",
                    "|-status|p1a: Espeon|tox",
                    "|-activate|p1a: Espeon|ability: Synchronize",
                    "|-immune|p2a: Heatran",
                ],
                "heatran",
            ),
            # it is still noticed when the move that was chosen does nothing
            (
                [
                    "|move|p1a: Espeon|Psyshock|p2a: Heatran",
                    "|-immune|p2a: Heatran",
                ],
                "zoroark",
            ),
        ],
    )
    def test_immunity_to_a_reflected_move(self, messages, name):
        self.use_random_battle("gen5")
        self.battle.user.active.add_move("psyshock")
        self.process(*messages)
        assert name == self.battle.opponent.active.name

    @pytest.mark.parametrize(
        "ability, ruled_out",
        [
            ("static", True),
            ("unnerve", False),
            ("asoneglastrier", False),
            ("asonespectrier", False),
        ],
    )
    @pytest.mark.parametrize(
        "message",
        ["|-status|p2a: Heatran|par", "|-start|p2a: Heatran|confusion"],
    )
    def test_lum_berry_and_unnerve(self, message, ability, ruled_out):
        self.battle.user.active.ability = ability
        self.process(message)
        items = self.battle.opponent.active.impossible_items
        assert ruled_out == ("lumberry" in items)

    @pytest.mark.parametrize(
        "generation, message, during_turn, after_turn",
        [
            ("gen9", "|-activate|p2a: Heatran|move: Phantom Force|[broken]", 0, 0),
            ("gen6", "|-activate|p2a: Heatran|move: Feint", 0, 0),
            ("gen5", "|-activate|p2a: Heatran|move: Feint", 1, 1),
            ("gen9", "|-activate|p2a: Heatran|move: Protect", 1, 1),
        ],
    )
    def test_broken_protect(self, generation, message, during_turn, after_turn):
        self.battle.generation = generation
        side_conditions = self.battle.opponent.side_conditions
        self.process(
            "|move|p2a: Heatran|Protect|p2a: Heatran",
            "|-singleturn|p2a: Heatran|Protect",
            message,
        )
        assert during_turn == side_conditions[constants.PROTECT]
        self.process("|upkeep")
        assert after_turn == side_conditions[constants.PROTECT]

    @pytest.mark.parametrize(
        "boost, learns",
        [
            ("|-boost|p2a: Heatran|spe|1", False),
            ("|-boost|p1a: Espeon|spe|1", False),
            ("|-boost|p2a: Heatran|spd|1", True),
        ],
    )
    def test_speed_boost_from_terastallizing(self, boost, learns):
        self.process(
            "|-terastallize|p2a: Heatran|Grass",
            boost,
            "|move|p2a: Heatran|Tackle|p1a: Espeon",
            "|move|p1a: Espeon|Psyshock|p2a: Heatran",
        )
        assert learns == (self.battle.opponent.active.speed_range.min > 0)


class TestGemStickyBarbAndHealingWish:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen5"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("medicham", 100)
        self.battle.user.last_selected_move = LastUsedMove("medicham", "tackle", 0)
        self.battle.opponent.active = Pokemon("drifblim", 100)

    def process(self, *messages):
        self.battle.msg_list = list(messages)
        process_battle_updates(self.battle)

    @pytest.mark.parametrize(
        "move, opponent_item, request_item, taken",
        [
            ("tackle", constants.UNKNOWN_ITEM, "stickybarb", True),
            ("tackle", constants.UNKNOWN_ITEM, "", False),
            # did not make contact, so it came from somewhere else
            ("swift", constants.UNKNOWN_ITEM, "stickybarb", False),
            ("tackle", "leftovers", "stickybarb", False),
        ],
    )
    def test_request_shows_unrevealed_sticky_barb(
        self, move, opponent_item, request_item, taken
    ):
        medicham, drifblim = self.battle.user.active, self.battle.opponent.active
        medicham.item = None
        drifblim.item = opponent_item
        drifblim.types = ["flying"]
        self.process(
            "|move|p1a: Medicham|{}|p2a: Drifblim".format(move),
            "|-damage|p2a: Drifblim|90/100",
            # it may have left the field by the time of the request
            "|switch|p2a: Pidgey|Pidgey, M|100/100",
        )
        self.battle.request = Request.from_json(
            {
                "rqid": 5,
                "side": {
                    "id": "p1",
                    "pokemon": [
                        {
                            "ident": "p1: Medicham",
                            "details": "Medicham, M",
                            "condition": "261/261",
                            "active": True,
                            "stats": {},
                            "moves": [],
                            "baseAbility": "purepower",
                            "item": request_item,
                        }
                    ],
                },
            }
        )
        resolve_unrevealed_sticky_barb(self.battle)
        assert medicham.item == ("stickybarb" if taken else None)
        assert drifblim.item == (None if taken else opponent_item)
        assert drifblim.removed_item == ("stickybarb" if taken else None)

    HIT = "|-damage|p1a: Medicham|50/100"

    @pytest.mark.parametrize(
        "messages, gem, ruled_out",
        [
            (["|move|p2a: Drifblim|Tackle|p1a: Medicham", HIT], "normal", True),
            (["|move|p2a: Drifblim|Acrobatics|p1a: Medicham", HIT], "flying", True),
            (["|move|p2a: Drifblim|Acrobatics|p1a: Medicham", HIT], "normal", False),
            (["|move|p2a: Drifblim|Protect|p2a: Drifblim"], "normal", False),
            (
                [
                    "|move|p2a: Drifblim|Acrobatics|p1a: Medicham",
                    "|-activate|p1a: Medicham|move: Substitute|[damage]",
                ],
                "flying",
                True,
            ),
            (
                [
                    "|move|p2a: Drifblim|Acrobatics|p1: Medicham|[notarget]",
                    "|-fail|p2a: Drifblim",
                ],
                "flying",
                False,
            ),
            (
                [
                    "|move|p2a: Drifblim|Acrobatics|p1a: Medicham|[miss]",
                    "|-miss|p2a: Drifblim|p1a: Medicham",
                ],
                "flying",
                False,
            ),
            (
                [
                    "|move|p2a: Drifblim|Acrobatics|p1a: Medicham",
                    "|-activate|p1a: Medicham|move: Protect",
                ],
                "flying",
                False,
            ),
            (
                [
                    "|move|p2a: Drifblim|Fly||[still]",
                    "|-prepare|p2a: Drifblim|Fly",
                ],
                "flying",
                False,
            ),
            (
                ["|move|p2a: Drifblim|Fly|p1a: Medicham|[from] lockedmove", HIT],
                "flying",
                True,
            ),
        ],
    )
    def test_gem(self, messages, gem, ruled_out):
        self.process(*messages)
        items = self.battle.opponent.active.impossible_items
        assert ruled_out == (gem + "gem" in items)

    @pytest.mark.parametrize("already_waiting", [0, 1])
    def test_failed_healing_wish(self, already_waiting):
        side_conditions = self.battle.opponent.side_conditions
        side_conditions[constants.HEALING_WISH] = already_waiting
        self.process(
            "|move|p2a: Drifblim|Healing Wish||[still]",
            "|-fail|p2a: Drifblim",
        )
        assert already_waiting == side_conditions[constants.HEALING_WISH]

    def test_successful_healing_wish(self):
        self.process(
            "|move|p2a: Drifblim|Healing Wish|p2a: Drifblim",
            "|faint|p2a: Drifblim",
        )
        assert 1 == self.battle.opponent.side_conditions[constants.HEALING_WISH]

    @pytest.mark.parametrize(
        "move_name, attacker_item, attacker_ability, result, moves",
        [
            ("U-turn", None, None, HIT, True),
            ("Shadow Ball", None, None, HIT, False),
            ("U-turn", "leftovers", None, HIT, False),
            # it is not known whether it has an item, so it is not known where the barb is
            ("U-turn", constants.UNKNOWN_ITEM, None, HIT, False),
            ("U-turn", None, "longreach", HIT, False),
            ("U-turn", None, None, "|-miss|p2a: Drifblim|p1a: Medicham", False),
        ],
    )
    def test_sticky_barb_goes_to_the_opponent(
        self, move_name, attacker_item, attacker_ability, result, moves
    ):
        bot, opponent = self.battle.user.active, self.battle.opponent.active
        bot.item = "stickybarb"
        opponent.item = attacker_item
        opponent.ability = attacker_ability
        self.process("|move|p2a: Drifblim|{}|p1a: Medicham".format(move_name), result)
        assert (None if moves else "stickybarb") == bot.item
        assert ("stickybarb" if moves else attacker_item) == opponent.item

    def test_sticky_barb_goes_to_the_bot(self):
        bot, opponent = self.battle.user.active, self.battle.opponent.active
        bot.item = None
        opponent.item = "stickybarb"
        self.process(
            "|move|p1a: Medicham|Tackle|p2a: Drifblim",
            "|-damage|p2a: Drifblim|50/100",
        )
        assert "stickybarb" == bot.item
        assert opponent.item is None
        assert "stickybarb" == opponent.removed_item


class TestRoomsAreNotTerrain:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("gothitelle", 100)
        self.battle.opponent.active = Pokemon("thundurus", 100)

    def process(self, *messages):
        self.battle.msg_list = list(messages)
        process_battle_updates(self.battle)

    @pytest.mark.parametrize("room", ["Magic Room", "Wonder Room"])
    def test_room_can_be_sent_to_the_engine(self, room):
        self.process("|-fieldstart|move: {}|[of] p1a: Gothitelle".format(room))
        assert self.battle.field is None
        battle_to_poke_engine_state(self.battle)

    @pytest.mark.parametrize("room", ["Magic Room", "Wonder Room"])
    def test_room_leaves_the_terrain_alone(self, room):
        self.process("|-fieldstart|move: Electric Terrain")
        self.process("|-fieldstart|move: {}|[of] p1a: Gothitelle".format(room))
        assert constants.Terrain.ELECTRIC == self.battle.field
        self.process("|-fieldend|move: {}".format(room))
        assert constants.Terrain.ELECTRIC == self.battle.field
        assert 5 == self.battle.field_turns_remaining

    @pytest.mark.parametrize("terrain", list(constants.Terrain))
    def test_terrain(self, terrain):
        name = terrain.replace("terrain", " Terrain").title()
        self.process("|-fieldstart|move: {}".format(name))
        assert terrain == self.battle.field
        self.process("|-fieldend|move: {}".format(name))
        assert self.battle.field is None


class TestZoroarkInTeamFormats:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("volcanion", 100)
        self.battle.opponent.active = Pokemon("cinderace", 100)
        self.battle.user.last_selected_move = LastUsedMove("volcanion", "tackle", 0)
        self.battle.opponent.reserve = [Pokemon("zoroarkhisui", 100)]

    def use_shadow_ball(self, mode, usage_stats):
        self.battle.mode = mode
        mode.team_datasets = TeamDatasets()
        mode.team_datasets.raw_pkmn_sets = {
            "cinderace": {"fire|blaze|leftovers|jolly|0,252,0,0,4,252|pyroball": 1},
            "zoroarkhisui": {
                "fire|illusion|lifeorb|timid|0,0,0,252,4,252|shadowball": 1
            },
        }
        mode.team_datasets._add_to_pkmn_sets(mode.team_datasets.raw_pkmn_sets)
        mode.smogon_sets.raw_pkmn_sets = usage_stats
        self.battle.msg_list = ["|move|p2a: Cinderace|Shadow Ball|p1a: Volcanion"]
        process_battle_updates(self.battle)
        return self.battle.opponent.active.name

    @pytest.mark.parametrize(
        "usage_stats, name",
        [
            # rare enough to not be in the team datasets
            ({"cinderace": {"all_moves": {"pyroball", "shadowball"}}}, "cinderace"),
            ({"cinderace": {"all_moves": {"pyroball"}}}, "zoroarkhisui"),
            # nothing is known about the pokemon
            ({}, "cinderace"),
        ],
    )
    def test_standard_battle(self, usage_stats, name):
        assert name == self.use_shadow_ball(StandardBattleMode(), usage_stats)

    def test_battle_factory(self):
        # its datasets are complete and there are no usage stats
        assert "zoroarkhisui" == self.use_shadow_ball(BattleFactoryMode(), {})


class TestReplacedAbilitiesTruantAndOlderGenerations:
    @pytest.fixture(autouse=True)
    def _setup(self, monkeypatch):
        self.monkeypatch = monkeypatch
        self.battle = Battle(None)
        self.battle.mode = StandardBattleMode()
        self.battle.turn = 5
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("dusclops", 100)
        self.battle.user.active.ability = "pressure"
        self.battle.user.reserve = [Pokemon("weedle", 100)]
        self.battle.opponent.active = Pokemon("venusaur", 100)
        self.battle.opponent.reserve = [Pokemon("slaking", 100)]
        self.battle.user.last_selected_move = LastUsedMove("dusclops", "tackle", 0)
        self.set_generation("gen5")

    def set_generation(self, generation):
        self.battle.generation = generation
        self.monkeypatch.setattr(
            FoulPlayConfig, "pokemon_format", generation + "randombattle"
        )

    def process(self, *messages):
        self.battle.msg_list = list(messages)
        process_battle_updates(self.battle)

    @pytest.mark.parametrize("generation", ["gen5", "gen9"])
    def test_skill_swap(self, generation):
        self.set_generation(generation)
        self.process(
            "|move|p1a: Dusclops|Skill Swap|p2a: Venusaur",
            "|-activate|p1a: Dusclops|Skill Swap|Overgrow|Pressure|[of] p2a: Venusaur",
        )
        assert self.battle.user.active.ability == "overgrow"
        assert self.battle.user.active.original_ability == "pressure"
        assert self.battle.opponent.active.ability == "pressure"
        venusaur = self.battle.opponent.active
        self.process("|switch|p2a: Slaking|Slaking, M|100/100")
        assert venusaur.ability == "overgrow"

    def test_unannounced_skill_swap(self):
        self.set_generation("gen4")
        self.process(
            "|move|p1a: Dusclops|Skill Swap|p2a: Venusaur",
            "|-activate|p1a: Dusclops|Skill Swap|||[of] p2a: Venusaur",
        )
        assert self.battle.user.active.ability is None
        assert self.battle.user.active.original_ability == "pressure"
        # it could not be given its own ability back
        assert self.battle.opponent.active.ability is None

    @pytest.mark.parametrize(
        "message, ability, user_ability",
        [
            (
                "|-ability|p2a: Venusaur|Insomnia|Overgrow|[from] move: Worry Seed",
                "insomnia",
                "pressure",
            ),
            (
                "|-ability|p2a: Venusaur|Simple|Overgrow|[from] move: Simple Beam",
                "simple",
                "pressure",
            ),
            (
                "|-ability|p2a: Venusaur|Pressure|Overgrow|[from] move: Entrainment|[of] p1a: Dusclops",
                "pressure",
                "pressure",
            ),
        ],
    )
    def test_ability_replaced_by_move(self, message, ability, user_ability):
        venusaur = self.battle.opponent.active
        self.process(message)
        assert venusaur.ability == ability
        assert venusaur.original_ability == "overgrow"
        assert self.battle.user.active.ability == user_ability
        self.process("|switch|p2a: Slaking|Slaking, M|100/100")
        assert venusaur.ability == "overgrow"

    def test_ability_that_is_replaced_twice(self):
        venusaur = self.battle.opponent.active
        self.process(
            "|-ability|p2a: Venusaur|Insomnia|Overgrow|[from] move: Worry Seed",
            "|-ability|p2a: Venusaur|Simple|Insomnia|[from] move: Simple Beam",
            "|switch|p2a: Slaking|Slaking, M|100/100",
        )
        assert venusaur.ability == "overgrow"

    def slaking_is_out(self, generation):
        self.set_generation(generation)
        self.battle.opponent.active, self.battle.opponent.reserve = (
            Pokemon("slaking", 100),
            [],
        )
        return self.battle.opponent.active

    @pytest.mark.parametrize("generation", ["gen3", "gen4", "gen5", "gen9"])
    def test_loafs_after_moving(self, generation):
        slaking = self.slaking_is_out(generation)
        self.process(
            "|move|p2a: Slaking|Earthquake|p1a: Dusclops", "|upkeep", "|turn|6"
        )
        assert "truant" in slaking.volatile_statuses
        self.process("|cant|p2a: Slaking|ability: Truant", "|upkeep", "|turn|7")
        assert "truant" not in slaking.volatile_statuses

    @pytest.mark.parametrize(
        "generation, reason, loafs",
        [
            ("gen4", "par", True),
            ("gen4", "slp", True),
            ("gen5", "par", True),
            ("gen5", "flinch", True),
            # it was stopped before truant had a say
            ("gen5", "slp", False),
            ("gen5", "frz", False),
        ],
    )
    def test_loafs_after_it_could_not_move(self, generation, reason, loafs):
        slaking = self.slaking_is_out(generation)
        self.process("|cant|p2a: Slaking|" + reason, "|upkeep", "|turn|6")
        assert loafs == ("truant" in slaking.volatile_statuses)

    def test_loafs_after_hitting_itself_in_confusion(self):
        slaking = self.slaking_is_out("gen6")
        self.process(
            "|-activate|p2a: Slaking|confusion",
            "|-damage|p2a: Slaking|80/100|[from] confusion",
        )
        assert "truant" in slaking.volatile_statuses

    @pytest.mark.parametrize("generation", ["gen3", "gen4", "gen5"])
    def test_does_not_loaf_after_switching_in(self, generation):
        self.set_generation(generation)
        self.process("|switch|p2a: Slaking|Slaking, M|100/100", "|upkeep", "|turn|6")
        assert "truant" not in self.battle.opponent.active.volatile_statuses

    @pytest.mark.parametrize("generation, loafs", [("gen3", True), ("gen4", False)])
    def test_sent_out_after_the_end_of_the_turn(self, generation, loafs):
        self.set_generation(generation)
        self.process("|upkeep", "|switch|p2a: Slaking|Slaking, M|100/100", "|turn|6")
        slaking = self.battle.opponent.active
        assert loafs == ("truant" in slaking.volatile_statuses)

    @pytest.mark.parametrize("generation", ["gen4", "gen5"])
    def test_recharging_takes_the_place_of_loafing(self, generation):
        slaking = self.slaking_is_out(generation)
        self.process(
            "|move|p2a: Slaking|Giga Impact|p1a: Dusclops",
            "|-mustrecharge|p2a: Slaking",
            "|upkeep",
            "|turn|6",
        )
        assert "truant" not in slaking.volatile_statuses
        self.process("|cant|p2a: Slaking|recharge", "|upkeep", "|turn|7")
        assert "truant" not in slaking.volatile_statuses

    def test_does_not_loaf_without_truant(self):
        slaking = self.slaking_is_out("gen6")
        self.process(
            "|move|p2a: Slaking|Earthquake|p1a: Dusclops",
            "|-ability|p2a: Slaking|Insomnia|Truant|[from] move: Worry Seed",
        )
        assert "truant" not in slaking.volatile_statuses
        self.process("|move|p2a: Slaking|Earthquake|p1a: Dusclops")
        assert "truant" not in slaking.volatile_statuses

    @pytest.mark.parametrize(
        "generation, name", [("gen4", "hiddenpowerfire70"), ("gen5", "hiddenpower")]
    )
    def test_ditto_copies_hidden_power(self, generation, name):
        self.set_generation(generation)
        self.battle.opponent.active = Pokemon("ditto", 100)
        self.battle.user.active.moves = [Move("hiddenpowerfire70"), Move("rest")]
        self.process("|-transform|p2a: Ditto|p1a: Dusclops")
        assert [m.name for m in self.battle.opponent.active.moves] == [name, "rest"]
        assert self.battle.opponent.active.moves[0].current_pp == 5
        assert self.battle.user.active.moves[0].name == "hiddenpowerfire70"

    @pytest.mark.parametrize(
        "generation, status",
        [("gen2", constants.Status.POISON), ("gen3", constants.Status.TOXIC)],
    )
    def test_toxic_after_switching_out(self, generation, status):
        self.set_generation(generation)
        venusaur = self.battle.opponent.active
        venusaur.status = constants.Status.TOXIC
        self.process("|switch|p2a: Slaking|Slaking, M|100/100")
        assert venusaur.status == status

    def test_gen2_thief(self):
        self.set_generation("gen2")
        self.battle.user.active.item = "leftovers"
        self.process(
            "|-item|p2a: Venusaur|Leftovers|[from] move: Thief|[of] p1a: Dusclops"
        )
        assert self.battle.user.active.item is None
        assert self.battle.opponent.active.item == "leftovers"

    def gen2_pp_used(self, move_name, *turns):
        self.set_generation("gen2")
        self.battle.user.active.ability = None
        for messages in turns:
            self.process(*messages, "|upkeep")
        move = self.battle.opponent.active.get_move(move_name)
        return move.max_pp - move.current_pp

    def test_gen2_two_turn_move_uses_pp_once(self):
        assert 1 == self.gen2_pp_used(
            "solarbeam",
            [
                "|move|p2a: Venusaur|Solar Beam||[still]",
                "|-prepare|p2a: Venusaur|Solar Beam",
            ],
            ["|move|p2a: Venusaur|Solar Beam|p1a: Dusclops"],
        )

    def test_gen2_outrage_uses_pp_once(self):
        turn = ["|move|p2a: Venusaur|Outrage|p1a: Dusclops"]
        assert 1 == self.gen2_pp_used("outrage", turn, turn)

    @pytest.mark.parametrize(
        "turns, used",
        [
            (["hit"] * 5, 1),
            (["hit"] * 6, 2),
            (["hit", "miss", "hit"], 2),
            (["hit", "par", "hit"], 2),
        ],
    )
    def test_gen2_rollout(self, turns, used):
        messages = {
            "hit": ["|move|p2a: Venusaur|Rollout|p1a: Dusclops"],
            "miss": [
                "|move|p2a: Venusaur|Rollout|p1a: Dusclops|[miss]",
                "|-miss|p2a: Venusaur",
            ],
            "par": ["|cant|p2a: Venusaur|par"],
        }
        assert used == self.gen2_pp_used("rollout", *(messages[t] for t in turns))

    def use_tackle_against(self, name, pp_in_request):
        self.set_generation("gen3")
        self.battle.user.active.moves = [Move("tackle")]
        self.battle.opponent.active = Pokemon(name, 100)
        self.process("|move|p1a: Dusclops|Tackle|p2a: Opponent")
        self.battle.request = SimpleNamespace(
            active_pokemon_request=SimpleNamespace(
                moves=[SimpleNamespace(id="tackle", pp=pp_in_request)]
            )
        )
        resolve_unannounced_pressure(self.battle)
        return self.battle.user.active.moves[0], self.battle.opponent.active

    def test_gen3_pressure_is_seen_in_the_pp(self):
        tackle, aerodactyl = self.use_tackle_against("aerodactyl", 54)
        assert tackle.current_pp == 54
        assert aerodactyl.ability == "pressure"

    def test_gen3_pressure_is_ruled_out_by_the_pp(self):
        tackle, aerodactyl = self.use_tackle_against("aerodactyl", 55)
        assert tackle.current_pp == 55
        assert aerodactyl.ability is None
        assert "pressure" in aerodactyl.impossible_abilities

    def test_gen3_pressure_of_a_pokemon_that_cannot_have_it(self):
        _, venusaur = self.use_tackle_against("venusaur", 54)
        assert venusaur.ability is None

    @pytest.mark.parametrize(
        "species, ability",
        [("Zapdos", "pressure"), ("Aerodactyl", None), ("Venusaur", None)],
    )
    def test_gen3_pokemon_that_always_has_pressure(self, species, ability):
        self.set_generation("gen3")
        self.battle.opponent.reserve = [Pokemon(species.lower(), 100)]
        self.process("|switch|p2a: {0}|{0}|100/100".format(species))
        assert self.battle.opponent.active.ability == ability


class TestRemainingFuzzerFindings:
    @pytest.fixture(autouse=True)
    def _setup(self, monkeypatch):
        self.monkeypatch = monkeypatch
        self.battle = Battle(None)
        self.battle.mode = StandardBattleMode()
        self.battle.turn = 5
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("dusclops", 100)
        self.battle.user.active.ability = None
        self.battle.user.reserve = [Pokemon("weedle", 100)]
        self.battle.opponent.active = Pokemon("venusaur", 100)
        self.battle.opponent.active.ability = "overgrow"
        self.battle.opponent.reserve = [Pokemon("slaking", 100)]
        self.battle.user.last_selected_move = LastUsedMove("dusclops", "tackle", 0)
        self.set_generation("gen5")

    def set_generation(self, generation):
        self.battle.generation = generation
        self.monkeypatch.setattr(
            FoulPlayConfig, "pokemon_format", generation + "randombattle"
        )

    def process(self, *messages):
        self.battle.msg_list = list(messages)
        process_battle_updates(self.battle)

    @pytest.mark.parametrize("name", ["frustration", "frustration1", "frustration102"])
    def test_frustration_from_request(self, name):
        pkmn = self.battle.user.active
        assert pkmn.add_move(name).name == "frustration"
        assert pkmn.get_move(name) is pkmn.moves[0]

    @pytest.mark.parametrize("pp, left", [(20, 16), (3, 0)])
    def test_spite(self, pp, left):
        tackle = self.battle.opponent.active.add_move("tackle")
        tackle.current_pp = pp
        self.process("|-activate|p2a: Venusaur|move: Spite|Tackle|4")
        assert tackle.current_pp == left

    def test_grudge(self):
        moves = [self.battle.opponent.active.add_move(m) for m in ("tackle", "growl")]
        self.process("|-activate|p2a: Venusaur|move: Grudge|Tackle")
        assert moves[0].current_pp == 0
        assert moves[1].current_pp == moves[1].max_pp

    def test_spite_on_unknown_move(self):
        self.process("|-activate|p2a: Venusaur|move: Spite|Tackle|4")
        assert self.battle.opponent.active.moves == []

    @pytest.mark.parametrize("source, pp", [("Lunar Dance", 56), ("Healing Wish", 3)])
    def test_lunar_dance_restores_pp(self, source, pp):
        tackle = self.battle.opponent.active.add_move("tackle")
        tackle.current_pp = 3
        self.process("|-heal|p2a: Venusaur|100/100|[from] move: {}".format(source))
        assert tackle.current_pp == pp

    def test_shell_bell_belongs_to_the_healed_pokemon(self):
        self.battle.user.active.item = "leftovers"
        self.process(
            "|-heal|p2a: Venusaur|90/100|[from] item: Shell Bell|[of] p1a: Dusclops"
        )
        assert self.battle.opponent.active.item == "shellbell"
        assert self.battle.user.active.item == "leftovers"

    def test_rocky_helmet_belongs_to_the_other_pokemon(self):
        self.process(
            "|-damage|p1a: Dusclops|200/284|[from] item: Rocky Helmet|[of] p2a: Venusaur"
        )
        assert self.battle.opponent.active.item == "rockyhelmet"

    @pytest.mark.parametrize("move", ["Future Sight", "Doom Desire"])
    def test_future_moves(self, move):
        self.process("|-start|p2a: Venusaur|{}".format(move))
        assert self.battle.opponent.future_sight == (3, "venusaur")
        assert self.battle.opponent.active.volatile_statuses == []
        self.process("|-end|p1a: Dusclops|move: {}".format(move))
        assert self.battle.user.active.volatile_statuses == []

    @pytest.mark.parametrize("generation, turns", [("gen4", 3), ("gen5", 4)])
    def test_tailwind_duration(self, generation, turns):
        self.set_generation(generation)
        self.process("|-sidestart|p2: Opponent|move: Tailwind")
        assert self.battle.opponent.side_conditions[constants.TAILWIND] == turns

    @pytest.mark.parametrize(
        "message, item",
        [
            ("|move|p2a: Venusaur|Natural Gift|p1a: Dusclops", None),
            ("|move|p2a: Venusaur|Natural Gift|p1a: Dusclops|[miss]", None),
            (
                "|move|p2a: Venusaur|Natural Gift||[still]",
                constants.UNKNOWN_ITEM,
            ),
            ("|move|p2a: Venusaur|Tackle|p1a: Dusclops", constants.UNKNOWN_ITEM),
        ],
    )
    def test_natural_gift_uses_up_the_berry(self, message, item):
        self.process(message)
        assert self.battle.opponent.active.item == item

    def test_natural_gift_with_known_berry(self):
        self.battle.opponent.active.item = "lumberry"
        self.process("|move|p2a: Venusaur|Natural Gift|p1a: Dusclops")
        assert self.battle.opponent.active.item is None
        assert self.battle.opponent.active.removed_item == "lumberry"

    def test_stockpile_has_one_volatile(self):
        pkmn = self.battle.opponent.active
        self.process("|-start|p2a: Venusaur|stockpile1")
        self.process("|-start|p2a: Venusaur|stockpile2")
        assert pkmn.volatile_statuses == ["stockpile2"]
        self.process("|-end|p2a: Venusaur|Stockpile")
        assert pkmn.volatile_statuses == []

    @pytest.mark.parametrize(
        "generation, message, pp",
        [
            ("gen2", "|-activate|p2a: Venusaur|move: Mimic|Spikes", 5),
            ("gen4", "|-activate|p2a: Venusaur|move: Mimic|Spikes", 5),
            ("gen5", "|-start|p2a: Venusaur|Mimic|Spikes", 20),
        ],
    )
    def test_mimic(self, generation, message, pp):
        self.set_generation(generation)
        venusaur = self.battle.opponent.active
        tackle = venusaur.add_move("tackle")
        mimic = venusaur.add_move("mimic")
        self.process(message)
        assert [m.name for m in venusaur.moves] == ["tackle", "spikes"]
        assert venusaur.get_move("spikes").current_pp == pp
        assert venusaur.volatile_statuses == []

        tackle.current_pp = 9
        # first seen while mimic is replaced
        self.process("|move|p2a: Venusaur|Growl|p1a: Dusclops")
        self.process("|switch|p2a: Slaking|Slaking, M|100/100")
        assert [m.name for m in venusaur.moves] == ["tackle", "mimic", "growl"]
        assert venusaur.get_move("mimic") is mimic
        assert venusaur.get_move("tackle").current_pp == 9

    @pytest.mark.parametrize(
        "generation, boost, speed",
        [("gen2", -1, 66), ("gen3", -1, 200 / 3), ("gen2", 1, 150)],
    )
    def test_boosted_speed(self, generation, boost, speed):
        self.set_generation(generation)
        pkmn = self.battle.user.active
        pkmn.stats[constants.SPEED] = 100
        pkmn.boosts[constants.SPEED] = boost
        assert pkmn.calculate_boosted_stats()[constants.SPEED] == pytest.approx(speed)

    def went_first_against(self, user_speed):
        self.battle.user.active.stats[constants.SPEED] = user_speed
        self.process(
            "|move|p1a: Dusclops|Tackle|p2a: Venusaur",
            "|-damage|p2a: Venusaur|90/100",
            "|move|p2a: Venusaur|Tackle|p1a: Dusclops",
            "|-damage|p1a: Dusclops|270/284",
        )

    @pytest.mark.parametrize(
        "item, max_speed",
        [
            (constants.UNKNOWN_ITEM, 200),
            ("laggingtail", float("inf")),
            ("ironball", 401),
        ],
    )
    def test_max_speed_with_slowing_item(self, item, max_speed):
        self.battle.opponent.active.item = item
        self.went_first_against(200)
        assert self.battle.opponent.active.speed_range.max == pytest.approx(
            max_speed, abs=1
        )

    def test_forgets_speed_range_when_slowing_item_is_revealed(self):
        self.went_first_against(200)
        assert self.battle.opponent.active.speed_range.max == 200
        self.process("|-enditem|p2a: Venusaur|Iron Ball|[from] move: Knock Off")
        assert self.battle.opponent.active.speed_range.max == float("inf")

    @pytest.mark.parametrize(
        "hp, ability", [(72, None), (71, None), (100, "regenerator")]
    )
    def test_regenerator_after_pain_split(self, hp, ability):
        reuniclus = Pokemon("reuniclus", 88)
        self.battle.opponent.active = reuniclus
        self.process(
            "|-sethp|p2a: Reuniclus|72/100|[from] move: Pain Split|[silent]",
            "|switch|p2a: Slaking|Slaking, M|100/100",
        )
        self.process("|switch|p2a: Reuniclus|Reuniclus, L88, F|{}/100".format(hp))
        assert self.battle.opponent.active is reuniclus
        assert reuniclus.ability == ability

    def test_weather_rock_is_not_given_to_an_older_weather_source(self):
        self.battle.opponent.active = Pokemon("politoed", 100)
        self.process(
            "|-weather|RainDance|[from] ability: Drizzle|[of] p2a: Politoed",
        )
        self.process("|-weather|SunnyDay")
        for _ in range(6):
            self.process("|-weather|SunnyDay|[upkeep]")
        assert self.battle.opponent.active.item == constants.UNKNOWN_ITEM

    def test_mimic_that_copied_hidden_power(self):
        pkmn = self.battle.user.active
        mimic = pkmn.add_move("mimic")
        self.process("|-start|p1a: Dusclops|Mimic|Hidden Power")
        # the request knows its type
        pkmn.moves = [Move("hiddenpowerdark")]
        pkmn.restore_mimic()
        assert pkmn.moves == [mimic]

    def test_transformed_pokemon_says_nothing_about_speed(self):
        self.battle.user.active.volatile_statuses.append(constants.TRANSFORM)
        self.went_first_against(200)
        assert self.battle.opponent.active.speed_range == (0, float("inf"))

    def test_leppa_berry_on_a_copied_move(self):
        venusaur = self.battle.opponent.active
        venusaur.volatile_statuses.append(constants.TRANSFORM)
        venusaur.add_move("tackle").current_pp = 0
        self.process(
            "|-activate|p2a: Venusaur|item: Leppa Berry|Tackle|[consumed]",
        )
        assert venusaur.moves[0].current_pp == 5

    def test_baton_pass_keeps_volatiles_and_their_durations(self):
        venusaur = self.battle.opponent.active
        venusaur.volatile_statuses = ["aquaring", "confusion", "perish2", "encore"]
        venusaur.volatile_status_durations["confusion"] = 2
        venusaur.volatile_status_durations["encore"] = 1
        self.process(
            "|move|p2a: Venusaur|Baton Pass|p2a: Venusaur",
            "|switch|p2a: Slaking|Slaking, M|100/100|[from] Baton Pass",
        )
        slaking = self.battle.opponent.active
        assert slaking.name == "slaking"
        assert set(slaking.volatile_statuses) == {"aquaring", "confusion", "perish2"}
        assert slaking.volatile_status_durations["confusion"] == 2
        assert slaking.volatile_status_durations["encore"] == 0
        assert venusaur.volatile_statuses == []

    @pytest.mark.parametrize(
        "item, ruled_out", [("Red Card", False), ("Air Balloon", True)]
    )
    def test_red_card_hides_life_orb(self, item, ruled_out):
        venusaur = self.battle.opponent.active
        self.process(
            "|move|p2a: Venusaur|Tackle|p1a: Dusclops",
            "|-damage|p1a: Dusclops|270/284",
            "|-enditem|p1a: Dusclops|{}|[of] p2a: Venusaur".format(item),
            "|drag|p2a: Slaking|Slaking, M|100/100",
        )
        assert ruled_out == (constants.LIFE_ORB in venusaur.impossible_items)

    @pytest.mark.parametrize(
        "name, ability, orbs",
        [
            ("slaking", "truant", {"flameorb", "toxicorb"}),
            ("bronzong", "levitate", {"flameorb"}),
            ("charmander", "blaze", {"toxicorb"}),
            ("snorlax", "immunity", {"flameorb"}),
            ("snorlax", None, {"flameorb"}),
        ],
    )
    def test_orbs_do_nothing_to_immune_pokemon(self, name, ability, orbs):
        self.battle.opponent.active = Pokemon(name, 100)
        self.battle.opponent.active.ability = ability
        self.process("|upkeep", "|turn|6")
        impossible = self.battle.opponent.active.impossible_items
        assert orbs == impossible & {"flameorb", "toxicorb"}

    def test_jaboca_berry_is_gone_after_its_damage(self):
        self.process(
            "|-enditem|p2a: Venusaur|Jaboca Berry|[eat]",
            "|-damage|p1a: Dusclops|200/284|[from] item: Jaboca Berry|[of] p2a: Venusaur",
        )
        assert self.battle.opponent.active.item is None
        assert self.battle.opponent.active.removed_item == "jabocaberry"

    @pytest.mark.parametrize(
        "fainted, ruled_out", [("p2a: Venusaur", False), ("p1a: Dusclops", True)]
    )
    def test_life_orb_when_a_pokemon_faints(self, fainted, ruled_out):
        self.process(
            "|move|p2a: Venusaur|Explosion|p1a: Dusclops",
            "|-damage|p1a: Dusclops|1/284",
            "|faint|{}".format(fainted),
        )
        assert ruled_out == (
            constants.LIFE_ORB in self.battle.opponent.active.impossible_items
        )

    @pytest.mark.parametrize(
        "suffix, happens",
        [
            ("|p2a: Venusaur", True),
            ("|p2a: Venusaur|[from] move: Metronome", True),
            ("|p2a: Venusaur|[from] move: Sleep Talk", True),
            ("||[still]", False),
            ("||[from] move: Metronome|[still]", False),
        ],
    )
    def test_unannounced_effects_of_called_moves(self, suffix, happens):
        side = self.battle.opponent
        for name in ("Healing Wish", "Wish", "Baton Pass", "Natural Gift"):
            self.process("|move|p2a: Venusaur|" + name + suffix)
        assert (side.side_conditions[constants.HEALING_WISH] == 1) == happens
        assert (side.wish[0] > 0) == happens
        assert side.baton_passing == happens
        assert (side.active.item is None) == happens

    @pytest.mark.parametrize("inferred", [True, False])
    @pytest.mark.parametrize("revealed", [True, False])
    def test_revived_zoroark(self, inferred, revealed):
        # |-heal|p1: Zoroark|109/219|[from] move: Revival Blessing
        self.battle.generation = "gen9"
        side = self.battle.opponent
        disguise = side.active
        disguise.nickname = "Venusaur"
        disguise.remember_before_switch_in()
        if inferred:
            zoroark = Pokemon("zoroarkhisui", 80)
            side.reserve.append(zoroark)
            _switch_active_with_zoroark_from_reserves(self.battle, side, zoroark)
        if revealed:
            self.process("|replace|p2a: Zoroark|Zoroark-Hisui, L80, M")
        self.process("|faint|p2a: Zoroark", "|switch|p2a: Weedle|Weedle|100/100")

        # it cannot be known which one it is if nothing gave the zoroark away
        self.process("|-heal|p2: Zoroark|50/100|[from] move: Revival Blessing")
        revived = [p.name for p in side.reserve if 0 < p.hp < p.max_hp]
        assert revived == (["zoroarkhisui"] if inferred or revealed else [])

    def test_trump_card_pp_is_not_boosted(self):
        assert Move("trumpcard").max_pp == 5

    @pytest.mark.parametrize("gravity", [True, False])
    def test_air_balloon_is_not_announced_during_gravity(self, gravity):
        if gravity:
            self.process("|-fieldstart|move: Gravity|p2a: Venusaur")
        self.process("|switch|p2a: Cobalion|Cobalion|100/100")
        impossible_items = self.battle.opponent.active.impossible_items
        assert ("airballoon" in impossible_items) != gravity

    @pytest.mark.parametrize("move_name", ["Bug Bite", "Pluck"])
    @pytest.mark.parametrize("item", ["choicespecs", constants.UNKNOWN_ITEM, None])
    def test_eating_the_berry_of_the_other_pokemon(self, move_name, item):
        self.battle.user.active.item = "sitrusberry"
        self.battle.opponent.active.item = item
        self.process(
            "|move|p2a: Venusaur|{}|p1a: Dusclops".format(move_name),
            "|-enditem|p1a: Dusclops|Sitrus Berry|[from] stealeat|[move] {}|[of] p2a: Venusaur".format(
                move_name
            ),
            "|-heal|p2a: Venusaur|100/100|[from] item: Sitrus Berry",
        )
        assert self.battle.user.active.item is None
        assert self.battle.opponent.active.item == item

    @pytest.mark.parametrize("move_name", ["Trick", "Switcheroo"])
    @pytest.mark.parametrize("item", ["White Herb", "Electric Seed", "Room Service"])
    @pytest.mark.parametrize("used", [True, False])
    def test_item_used_up_when_it_is_received(self, move_name, item, used):
        source = "|[from] move: {}".format(move_name)
        self.battle.user.active.item = item.replace(" ", "").lower()
        self.battle.opponent.active.item = "choicespecs"
        self.process(
            "|move|p1a: Dusclops|{}|p2a: Venusaur".format(move_name),
            *(["|-enditem|p2a: Venusaur|" + item] if used else []),
            "|-item|p2a: Venusaur|" + item + source,
            "|-item|p1a: Dusclops|Choice Specs" + source,
        )
        item = item.replace(" ", "").lower()
        assert self.battle.opponent.active.item == (None if used else item)
        assert self.battle.user.active.item == "choicespecs"

    def test_receives_the_same_item_as_one_used_before(self):
        self.battle.user.active.item = "whiteherb"
        self.process(
            "|move|p2a: Venusaur|Leaf Storm|p1a: Dusclops",
            "|-enditem|p2a: Venusaur|White Herb",
            "|move|p1a: Dusclops|Trick|p2a: Venusaur",
            "|-item|p2a: Venusaur|White Herb|[from] move: Trick",
            "|-enditem|p1a: Dusclops|White Herb|[silent]|[from] move: Trick",
        )
        assert self.battle.opponent.active.item == "whiteherb"
        assert self.battle.user.active.item is None

    @pytest.mark.parametrize(
        "item, dance, chosen, used",
        [
            (
                "choicescarf",
                "|p2a: Venusaur|[from] ability: Dancer",
                "||[still]",
                False,
            ),
            # it was locked into another move already
            ("choicescarf", "||[still]", "||[still]", True),
            # it was not blocked
            (
                "choicescarf",
                "|p2a: Venusaur|[from] ability: Dancer",
                "|p1a: Dusclops",
                True,
            ),
            ("leftovers", "|p2a: Venusaur|[from] ability: Dancer", "||[still]", True),
            (
                constants.UNKNOWN_ITEM,
                "|p2a: Venusaur|[from] ability: Dancer",
                "||[still]",
                True,
            ),
        ],
    )
    def test_choice_item_is_locked_into_a_copied_dance(self, item, dance, chosen, used):
        side = self.battle.opponent
        side.active.item = item
        self.process(
            "|-activate|p2a: Venusaur|ability: Dancer",
            "|move|p2a: Venusaur|Quiver Dance" + dance,
            "|move|p2a: Venusaur|Healing Wish" + chosen,
        )
        healing_wish = side.active.get_move("healingwish")
        assert healing_wish.max_pp - healing_wish.current_pp == used
        if not used:
            assert side.last_used_move.pokemon_name is None

    @pytest.mark.parametrize("hits_itself", [True, False])
    def test_copied_dance_stopped_by_confusion(self, hits_itself):
        self.process(
            "|-activate|p2a: Venusaur|ability: Dancer",
            "|-activate|p2a: Venusaur|confusion",
            "|-damage|p2a: Venusaur|36/100|[from] confusion"
            if hits_itself
            else "|move|p2a: Venusaur|Swords Dance|p2a: Venusaur|[from] ability: Dancer",
            "|move|p2a: Venusaur|Quiver Dance|p2a: Venusaur",
        )
        # the second move is the one that was chosen
        pkmn = self.battle.opponent.active
        assert [m.name for m in pkmn.moves] == ["quiverdance"]
        assert pkmn.moves[0].max_pp - pkmn.moves[0].current_pp == 1

    @pytest.mark.parametrize("source, ends", [("confusion", True), ("psn", False)])
    def test_glaive_rush_drawback_ends_when_hitting_itself(self, source, ends):
        pkmn = self.battle.opponent.active
        pkmn.volatile_statuses = [constants.GLAIVE_RUSH]
        self.process("|-damage|p2a: Venusaur|36/100|[from] " + source)
        assert (constants.GLAIVE_RUSH not in pkmn.volatile_statuses) == ends

    def test_failing_after_a_copied_dance_does_not_rule_out_a_choice_item(self):
        self.battle.opponent.active.item = constants.UNKNOWN_ITEM
        self.process(
            "|-activate|p2a: Venusaur|ability: Dancer",
            "|move|p2a: Venusaur|Quiver Dance|p2a: Venusaur|[from] ability: Dancer",
            "|move|p2a: Venusaur|Healing Wish||[still]",
            "|-fail|p2a: Venusaur",
            "|turn|6",
            "|move|p2a: Venusaur|Moonblast|p1a: Dusclops",
        )
        assert self.battle.opponent.active.can_have_choice_item

    def test_iron_ball_halves_speed(self):
        self.battle.user.active.stats[constants.SPEED] = 100
        self.battle.user.active.item = "ironball"
        assert self.battle.get_effective_speed(self.battle.user) == 50

    @pytest.mark.parametrize("room", ["Magic Room", "Wonder Room"])
    def test_rooms(self, room):
        name = room.lower().replace(" ", "_")
        self.battle.field = constants.Terrain.GRASSY
        self.process("|-fieldstart|move: {}|[of] p1a: Dusclops".format(room))
        assert getattr(self.battle, name)
        self.process("|-fieldend|move: {}".format(room))
        assert not getattr(self.battle, name)
        assert self.battle.field == constants.Terrain.GRASSY

    @pytest.mark.parametrize("magic_room", [True, False])
    def test_unseen_items_during_magic_room(self, magic_room):
        self.battle.magic_room = magic_room
        self.battle.opponent.active.hp -= 50
        self.process(
            "|move|p2a: Venusaur|Tackle|p1a: Dusclops",
            "|-damage|p1a: Dusclops|270/284",
            "|-status|p2a: Venusaur|brn",
            "|upkeep",
        )
        for item in ("lifeorb", "normalgem", "lumberry", "leftovers"):
            ruled_out = item in self.battle.opponent.active.impossible_items
            assert ruled_out == (not magic_room), item

    def test_leftovers_on_the_turn_that_magic_room_ends(self):
        self.battle.magic_room = True
        self.battle.opponent.active.hp -= 50
        self.process("|-fieldend|move: Magic Room", "|upkeep")
        assert "leftovers" not in self.battle.opponent.active.impossible_items

    @pytest.mark.parametrize(
        "ability, ruled_out", [("klutz", False), (None, False), ("limber", True)]
    )
    def test_klutz_hides_flame_orb(self, ability, ruled_out):
        self.battle.opponent.active = Pokemon("lopunny", 100)
        self.battle.opponent.active.ability = ability
        self.process("|move|p2a: Lopunny|Splash|p2a: Lopunny", "|upkeep", "|turn|6")
        assert ruled_out == ("flameorb" in self.battle.opponent.active.impossible_items)

    @pytest.mark.parametrize(
        "terrain, safeguard, item",
        [
            (None, 0, "heavydutyboots"),
            (constants.Terrain.MISTY, 0, constants.UNKNOWN_ITEM),
            (None, 3, constants.UNKNOWN_ITEM),
        ],
    )
    def test_boots_when_toxic_spikes_are_prevented(self, terrain, safeguard, item):
        self.set_generation("gen9")
        self.battle.field = terrain
        self.battle.opponent.side_conditions[constants.TOXIC_SPIKES] = 1
        self.battle.opponent.side_conditions[constants.SAFEGUARD] = safeguard
        self.process("|switch|p2a: Slaking|Slaking, M|100/100")
        assert self.battle.opponent.active.item == item


class TestTrapped:
    MEAN_LOOK = [
        "|move|p1a: Umbreon|Mean Look|p2a: Garchomp",
        "|-activate|p2a: Garchomp|trapped",
    ]
    JAW_LOCK = [
        "|move|p1a: Umbreon|Jaw Lock|p2a: Garchomp",
        "|-damage|p2a: Garchomp|90/100",
        "|-activate|p1a: Umbreon|trapped",
        "|-activate|p2a: Garchomp|trapped",
    ]
    NO_RETREAT = [
        "|move|p2a: Garchomp|No Retreat|p2a: Garchomp",
        "|-activate|p2a: Garchomp|trapped",
        "|-start|p2a: Garchomp|move: No Retreat",
    ]
    USER_SWITCHES = ["|switch|p1a: Weedle|Weedle, L100|100/100"]
    USER_FAINTS = ["|-damage|p1a: Umbreon|0 fnt", "|faint|p1a: Umbreon"]
    USER_BATON_PASSES = ["|switch|p1a: Weedle|Weedle, L100|100/100|[from] Baton Pass"]
    OPPONENT_SWITCHES = ["|switch|p2a: Caterpie|Caterpie, L100|100/100"]
    OPPONENT_BATON_PASSES = [
        "|switch|p2a: Caterpie|Caterpie, L100|100/100|[from] Baton Pass"
    ]

    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("umbreon", 100)
        self.battle.user.reserve = [Pokemon("weedle", 100)]
        self.battle.user.last_selected_move = LastUsedMove("umbreon", "meanlook", 0)
        self.battle.opponent.active = Pokemon("garchomp", 100)
        self.battle.opponent.reserve = [Pokemon("caterpie", 100)]

    def trapped_after(self, *messages):
        """Whether the user's and the opponent's active pokemon are trapped"""
        for chunk in messages:
            self.battle.msg_list = list(chunk)
            process_battle_updates(self.battle)
        result = []
        for side in (self.battle.user, self.battle.opponent):
            assert side.active.volatile_statuses.count(constants.TRAPPED) <= 1
            result.append(constants.TRAPPED in side.active.volatile_statuses)
        return tuple(result)

    @pytest.mark.parametrize(
        "messages, expected",
        [
            ([MEAN_LOOK], (False, True)),
            ([JAW_LOCK], (True, True)),
            ([NO_RETREAT], (False, True)),
            ([MEAN_LOOK, USER_SWITCHES], (False, False)),
            ([MEAN_LOOK, USER_FAINTS], (False, False)),
            ([JAW_LOCK, USER_FAINTS], (True, False)),
            ([JAW_LOCK, OPPONENT_SWITCHES], (False, False)),
            ([NO_RETREAT, USER_SWITCHES], (False, True)),
            ([NO_RETREAT, USER_FAINTS], (False, True)),
            ([NO_RETREAT, OPPONENT_SWITCHES], (False, False)),
        ],
    )
    def test_trapped(self, messages, expected):
        assert expected == self.trapped_after(*messages)

    @pytest.mark.parametrize(
        "generation, expected", [("gen4", True), ("gen7", True), ("gen9", False)]
    )
    def test_trapped_pokemon_uses_baton_pass(self, generation, expected):
        self.battle.generation = generation
        assert (False, expected) == self.trapped_after(
            self.MEAN_LOOK, self.OPPONENT_BATON_PASSES
        )
        assert "caterpie" == self.battle.opponent.active.name

    @pytest.mark.parametrize(
        "generation, expected", [("gen4", True), ("gen5", False), ("gen9", False)]
    )
    def test_trapper_uses_baton_pass(self, generation, expected):
        self.battle.generation = generation
        assert (False, expected) == self.trapped_after(
            self.MEAN_LOOK, self.USER_BATON_PASSES
        )
        assert "weedle" == self.battle.user.active.name


class TestDestinyBond:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen5"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("weedle", 100)
        self.battle.user.last_selected_move = LastUsedMove("weedle", "tackle", 0)
        self.battle.opponent.active = Pokemon("qwilfish", 100)
        self.battle.opponent.active.volatile_statuses = ["destinybond"]

    @pytest.mark.parametrize(
        "messages, expected",
        [
            (["|cant|p2a: Qwilfish|flinch"], False),
            (["|cant|p2a: Qwilfish|par"], False),
            (
                [
                    "|-activate|p2a: Qwilfish|confusion",
                    "|-damage|p2a: Qwilfish|90/100|[from] confusion",
                ],
                False,
            ),
            (
                [
                    "|move|p2a: Qwilfish|Destiny Bond|p2a: Qwilfish",
                    "|-singlemove|p2a: Qwilfish|Destiny Bond",
                ],
                True,
            ),
            # it lasts until its user moves again
            (["|cant|p1a: Weedle|par"], True),
            (["|-damage|p2a: Qwilfish|90/100|[from] psn"], True),
        ],
    )
    def test_destiny_bond_ends_when_its_user_tries_to_move(self, messages, expected):
        self.battle.msg_list = messages
        process_battle_updates(self.battle)
        assert expected == (
            "destinybond" in self.battle.opponent.active.volatile_statuses
        )


class TestTemporaryFormes:
    BLADE = (
        "|-formechange|p2a: Aegislash|Aegislash-Blade||[from] ability: Stance Change"
    )
    SHIELD = "|-formechange|p2a: Aegislash|Aegislash||[from] ability: Stance Change"
    SWITCH_OUT = "|switch|p2a: Caterpie|Caterpie, L100|100/100"

    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("weedle", 100)
        self.battle.user.last_selected_move = LastUsedMove("weedle", "tackle", 0)
        self.battle.opponent.active = Pokemon("aegislash", 100)
        self.battle.opponent.reserve = [Pokemon("caterpie", 100)]

    def process(self, *messages):
        self.battle.msg_list = list(messages)
        process_battle_updates(self.battle)

    @pytest.mark.parametrize("messages", [[BLADE], [BLADE, SHIELD, BLADE]])
    def test_reverts_when_switching_out(self, messages):
        pkmn = self.battle.opponent.active
        pkmn.ability = "stancechange"
        stats = dict(pkmn.stats)
        self.process(*messages)
        assert "aegislashblade" == pkmn.name
        assert stats != pkmn.stats

        self.process(self.SWITCH_OUT)
        assert pkmn in self.battle.opponent.reserve
        assert "aegislash" == pkmn.name
        assert pokedex["aegislash"][constants.BASESTATS] == pkmn.base_stats
        assert stats == pkmn.stats
        assert "stancechange" == pkmn.ability

    def test_reverts_when_fainting(self):
        pkmn = self.battle.opponent.active
        self.process(self.BLADE, "|faint|p2a: Aegislash")
        assert "aegislash" == pkmn.name

    def test_types_revert(self):
        pkmn = Pokemon("castform", 100)
        self.battle.opponent.active = pkmn
        self.process(
            "|-formechange|p2a: Castform|Castform-Sunny|[msg]|[from] ability: Forecast"
        )
        assert ["fire"] == pkmn.types
        self.process(self.SWITCH_OUT)
        assert "castform" == pkmn.name
        assert ["normal"] == pkmn.types

    def test_permanent_forme_is_kept(self):
        pkmn = Pokemon("palafin", 100)
        self.battle.opponent.active = pkmn
        self.process("|detailschange|p2a: Palafin|Palafin-Hero, L100, F")
        self.process(self.SWITCH_OUT)
        assert "palafinhero" == pkmn.name

    @pytest.mark.parametrize(
        "tera, leaves, expected",
        [
            (True, SWITCH_OUT, "morpekohangry"),
            (True, "|faint|p2a: Morpeko", "morpeko"),
            (False, SWITCH_OUT, "morpeko"),
        ],
    )
    def test_terastallized_morpeko_keeps_its_forme(self, tera, leaves, expected):
        pkmn = Pokemon("morpeko", 100)
        self.battle.opponent.active = pkmn
        self.process(
            "|-formechange|p2a: Morpeko|Morpeko-Hangry||[from] ability: Hunger Switch",
            *(["|-terastallize|p2a: Morpeko|Electric"] if tera else []),
            leaves,
        )
        assert expected == pkmn.name

    def test_transformed_pokemon_reverts_to_itself(self):
        pkmn = Pokemon("ditto", 100)
        self.battle.opponent.active = pkmn
        self.battle.user.active = Pokemon("aegislash", 100)
        stats = dict(pkmn.stats)
        self.process("|-transform|p2a: Ditto|p1a: Aegislash")
        self.process(self.BLADE.replace("p2a: Aegislash", "p2a: Ditto"))
        self.process(self.SWITCH_OUT)
        assert "ditto" == pkmn.name
        assert ["normal"] == pkmn.types
        assert stats == {k: pkmn.stats[k] for k in stats}


class TestAbilityAfterMegaEvolution:
    TRACE = "|-ability|p2a: {0}|Moxie|Trace|[from] ability: Trace|[of] p1a: Gyarados"
    SWITCH_OUT = "|switch|p2a: Caterpie|Caterpie, L100|100/100"

    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen7"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("gyarados", 100)
        self.battle.user.last_selected_move = LastUsedMove("gyarados", "tackle", 0)
        self.battle.opponent.reserve = [Pokemon("caterpie", 100)]

    def ability_after(self, name, *messages):
        pkmn = Pokemon(name, 100)
        self.battle.opponent.active = pkmn
        self.battle.msg_list = [m.format(name.capitalize()) for m in messages]
        process_battle_updates(self.battle)
        return pkmn.ability

    def test_mega_ability_is_kept_after_switching_out(self):
        assert "pixilate" == self.ability_after(
            "gardevoir",
            self.TRACE,
            "|detailschange|p2a: Gardevoir|Gardevoir-Mega, L100, F",
            "|-mega|p2a: Gardevoir|Gardevoir|Gardevoirite",
            self.SWITCH_OUT,
        )

    def test_ability_traced_by_the_mega_is_lost_when_switching_out(self):
        assert "trace" == self.ability_after(
            "alakazam",
            "|detailschange|p2a: Alakazam|Alakazam-Mega, L100, F",
            "|-mega|p2a: Alakazam|Alakazam|Alakazite",
            self.TRACE,
            self.SWITCH_OUT,
        )

    def test_traced_ability_is_lost_when_switching_out_without_mega_evolving(self):
        assert "trace" == self.ability_after("gardevoir", self.TRACE, self.SWITCH_OUT)


class TestHeavyDutyBootsWhenAnotherPokemonSwitchesIn:
    ROCKS = "|-damage|p2a: {}|88/100|[from] Stealth Rock"
    SPIKES = "|-damage|p2a: {}|88/100|[from] Spikes"
    TOXIC_SPIKES = "|-status|p2a: {}|psn"

    @pytest.mark.parametrize(
        "hazard, damage",
        [
            (constants.STEALTH_ROCK, ROCKS),
            (constants.SPIKES, SPIKES),
            (constants.TOXIC_SPIKES, TOXIC_SPIKES),
        ],
    )
    @pytest.mark.parametrize("first_is_hurt", [True, False])
    def test_hazards_are_only_checked_for_the_pokemon_that_switched_in(
        self, hazard, damage, first_is_hurt
    ):
        battle = Battle(None)
        battle.generation = "gen9"
        battle.mode = StandardBattleMode()
        battle.user.name = "p1"
        battle.opponent.name = "p2"
        battle.user.active = Pokemon("mudsdale", 100)
        battle.user.last_selected_move = LastUsedMove("mudsdale", "roar", 0)
        battle.opponent.active = Pokemon("caterpie", 100)
        rattata = Pokemon("rattata", 100)
        battle.opponent.reserve = [rattata, Pokemon("sentret", 100)]
        battle.opponent.side_conditions[hazard] = 1

        battle.msg_list = [
            "|switch|p2a: Rattata|Rattata, L100, F|100/100",
            *([damage.format("Rattata")] if first_is_hurt else []),
            "|move|p1a: Mudsdale|Roar|p2a: Rattata",
            "|drag|p2a: Sentret|Sentret, L100, F|100/100",
            damage.format("Sentret"),
        ]
        process_battle_updates(battle)

        assert first_is_hurt == (constants.HEAVY_DUTY_BOOTS in rattata.impossible_items)
        assert (not first_is_hurt) == (rattata.item == constants.HEAVY_DUTY_BOOTS)


class TestUnburden:
    @pytest.mark.parametrize(
        "name, ability, expected",
        [
            ("hawlucha", "unburden", True),
            ("hawlucha", None, True),
            ("hawlucha", "moldbreaker", False),
            # not one of its species' abilities, e.g. after transforming
            ("ditto", "unburden", True),
            ("ditto", None, False),
        ],
    )
    @pytest.mark.parametrize("side", ["user", "opponent"])
    def test_only_added_if_the_ability_could_be_unburden(
        self, side, name, ability, expected
    ):
        battle = Battle(None)
        battle.generation = "gen9"
        battle.user.name = "p1"
        battle.opponent.name = "p2"
        pkmn = Pokemon(name, 100)
        pkmn.ability = ability
        getattr(battle, side).active = pkmn

        msg = "|-enditem|{}a: {}|Heavy-Duty Boots|[from] move: Knock Off".format(
            getattr(battle, side).name, name.capitalize()
        )
        remove_item(battle, parse_as(protocol_messages.EndItem, msg.split("|")))
        assert expected == ("unburden" in pkmn.volatile_statuses)


class TestHpAfterSwitchingOutWithRegenerator:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen6"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("tangrowth", 100)
        self.battle.user.last_selected_move = LastUsedMove("tangrowth", "tackle", 0)
        self.battle.opponent.reserve = [Pokemon("caterpie", 100)]

    def heals(self, name, ability, *messages):
        pkmn = Pokemon(name, 100)
        pkmn.ability = ability
        pkmn.max_hp = 300
        pkmn.hp = 100
        self.battle.opponent.active = pkmn
        self.battle.msg_list = [
            *messages,
            "|switch|p2a: Caterpie|Caterpie, L100|100/100",
        ]
        process_battle_updates(self.battle)
        assert pkmn.hp in (100, 200)
        return pkmn.hp == 200

    def test_own_regenerator(self):
        assert self.heals("tangrowth", "regenerator")

    def test_traced_regenerator(self):
        assert self.heals(
            "porygon2",
            None,
            "|-ability|p2a: Porygon2|Regenerator|Trace|[from] ability: Trace|[of] p1a: Tangrowth",
        )

    def test_regenerator_replaced_by_mummy(self):
        assert not self.heals(
            "hooh",
            "regenerator",
            "|-activate|p1a: Tangrowth|ability: Mummy|p2a: Ho-Oh|[ability] Regenerator",
        )

    def test_regenerator_copied_by_transform(self):
        self.battle.user.active.ability = "regenerator"
        assert self.heals("ditto", None, "|-transform|p2a: Ditto|p1a: Tangrowth")

    def test_suppressed_by_gastro_acid(self):
        assert not self.heals("tangrowth", "regenerator", "|-endability|p2a: Tangrowth")

    @pytest.mark.parametrize("gas_hp, expected", [(100, False), (0, True)])
    def test_suppressed_by_neutralizing_gas(self, gas_hp, expected):
        self.battle.user.active = Pokemon("weezing", 100)
        self.battle.user.active.ability = "neutralizinggas"
        self.battle.user.active.hp = gas_hp
        assert expected == self.heals("tangrowth", "regenerator")


def test_forme_change_keeps_the_exact_hp():
    pkmn = Pokemon("mewtwo", 69)
    pkmn.max_hp = 261
    for hp in range(262):
        pkmn.hp = hp
        pkmn.forme_change("Mewtwo-Mega-X")
        assert hp == pkmn.hp


class TestIntimidateNotRevealedOnSwitchIn:
    @pytest.mark.parametrize(
        "messages, ruled_out",
        [
            ([], True),
            (["|-damage|p1a: Weedle|0 fnt", "|faint|p1a: Weedle"], False),
        ],
    )
    def test_needs_a_pokemon_to_intimidate(self, messages, ruled_out):
        battle = Battle(None)
        battle.generation = "gen9"
        battle.mode = StandardBattleMode()
        battle.user.name = "p1"
        battle.opponent.name = "p2"
        battle.user.active = Pokemon("weedle", 100)
        battle.user.last_selected_move = LastUsedMove("weedle", "tackle", 0)
        battle.opponent.active = Pokemon("caterpie", 100)
        battle.opponent.reserve = [Pokemon("arbok", 100)]
        battle.msg_list = [
            "|move|p2a: Caterpie|U-turn|p1a: Weedle",
            *messages,
            "|switch|p2a: Arbok|Arbok, L100, M|100/100|[from] U-turn",
        ]
        process_battle_updates(battle)
        arbok = battle.opponent.active
        assert "arbok" == arbok.name
        assert ruled_out == ("intimidate" in arbok.impossible_abilities)
        # the other abilities do not depend on it
        assert "pressure" in arbok.impossible_abilities


class TestTransformedUserPokemon:
    TRANSFORM = "|-transform|p1a: Ditto|p2a: Garchomp|[from] ability: Imposter"
    COPIED_MOVES = ["earthquake", "outrage", "revivalblessing", "hiddenpowerice60"]

    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.ditto = Pokemon("ditto", 100)
        self.ditto.nickname = "Ditto"
        self.ditto.ability = "imposter"
        self.ditto.add_move("transform").current_pp = 3
        self.battle.user.active = self.ditto
        self.battle.user.reserve = [Pokemon("weedle", 100)]
        self.battle.user.last_selected_move = LastUsedMove("ditto", "earthquake", 0)
        # only one of the opponent's moves is known, and its ability is not
        self.battle.opponent.active = Pokemon("garchomp", 100)
        self.battle.opponent.active.add_move("earthquake")

    def request(self, moves, ability="roughskin"):
        # no moves to choose from: a turn where the bot waits
        return {
            "rqid": 1,
            "wait": True,
            "side": {
                "name": "Bot",
                "id": "p1",
                "pokemon": [
                    {
                        "ident": "p1: Ditto",
                        "details": "Ditto, L100",
                        "condition": "200/200",
                        "active": True,
                        "stats": {"atk": 1, "def": 1, "spa": 1, "spd": 1, "spe": 1},
                        "moves": moves,
                        "baseAbility": "imposter",
                        "ability": ability,
                        "item": "choicescarf",
                        "pokeball": "pokeball",
                        "reviving": False,
                    }
                ],
            },
        }

    def update(self, messages, *args, **kwargs):
        request = "|request|" + json.dumps(self.request(*args, **kwargs))
        update_battle(self.battle, "\n".join([*messages, request]))

    def pp(self):
        return {m.name: m.current_pp for m in self.ditto.moves}

    def test_moves_and_ability_are_taken_from_the_request(self):
        self.update([self.TRANSFORM], self.COPIED_MOVES)
        # a move with 1 pp does not get 5
        assert {
            "earthquake": 5,
            "outrage": 5,
            "revivalblessing": 1,
            "hiddenpowerice60": 5,
        } == self.pp()
        assert "roughskin" == self.ditto.ability
        # its stats are not in the request
        assert 1 != self.ditto.stats[constants.ATTACK]

    def test_pp_of_a_copied_move_is_tracked(self):
        self.update([self.TRANSFORM], self.COPIED_MOVES)
        self.update(["|move|p1a: Ditto|Outrage|p2a: Garchomp"], self.COPIED_MOVES)
        assert 4 == self.pp()["outrage"]

    def test_copied_move_that_was_not_known_when_used(self):
        self.battle.msg_list = [
            self.TRANSFORM,
            "|move|p1a: Ditto|Outrage|p2a: Garchomp",
        ]
        process_battle_updates(self.battle)
        assert {"earthquake": 5, "outrage": 4} == self.pp()

    def test_hidden_power_does_not_keep_the_type_of_its_target(self):
        self.battle.opponent.active.add_move("hiddenpowerfire60")
        self.update([self.TRANSFORM], self.COPIED_MOVES)
        assert set(self.COPIED_MOVES) == set(self.pp())

    def test_own_moves_and_ability_come_back_after_switching_out(self):
        self.update([self.TRANSFORM], self.COPIED_MOVES)
        self.battle.msg_list = ["|switch|p1a: Weedle|Weedle, L100|100/100"]
        process_battle_updates(self.battle)
        assert {"transform": 3} == self.pp()
        assert "imposter" == self.ditto.ability

    def test_ability_stays_unknown_when_the_request_does_not_have_it(self, monkeypatch):
        monkeypatch.setattr(
            "fp.battle.state.current_generation_mechanics",
            lambda: generation_mechanics("gen6"),
        )
        self.update([self.TRANSFORM], self.COPIED_MOVES, ability=None)
        assert self.ditto.ability is None

    def test_leading_ditto_does_not_keep_the_copied_moves(self):
        # the first request comes after the transformation
        self.ditto.moves = [Move(m) for m in self.COPIED_MOVES]
        self.battle.request = Request.from_json(self.request(self.COPIED_MOVES))
        self.battle.msg_list = [self.TRANSFORM]
        process_first_battle_updates(self.battle)
        assert set(self.COPIED_MOVES) == set(self.pp())
        assert "roughskin" == self.ditto.ability

        self.battle.msg_list = ["|switch|p1a: Weedle|Weedle, L100|100/100"]
        process_battle_updates(self.battle)
        assert {} == self.pp()


def test_opponents_moves_come_back_after_it_was_transformed():
    battle = Battle(None)
    battle.generation = "gen9"
    battle.mode = StandardBattleMode()
    battle.user.name = "p1"
    battle.opponent.name = "p2"
    battle.user.active = Pokemon("garchomp", 100)
    battle.user.active.add_move("earthquake")
    battle.user.last_selected_move = LastUsedMove("garchomp", "earthquake", 0)
    mew = Pokemon("mew", 100)
    battle.opponent.active = mew
    battle.msg_list = [
        "|move|p2a: Mew|Transform|p1a: Garchomp",
        "|-transform|p2a: Mew|p1a: Garchomp",
    ]
    process_battle_updates(battle)
    assert [("earthquake", 5)] == [(m.name, m.current_pp) for m in mew.moves]

    battle.msg_list = ["|switch|p2a: Weedle|Weedle, L100|100/100"]
    process_battle_updates(battle)
    assert [("transform", 15)] == [(m.name, m.current_pp) for m in mew.moves]


@pytest.mark.parametrize(
    "name, forme, ability",
    [
        ("palafin", "Palafin-Hero", "zerotohero"),
        ("mimikyu", "Mimikyu-Busted", "disguise"),
        ("terapagos", "Terapagos-Terastal", "terashell"),
    ],
)
def test_permanent_forme_change_sets_the_ability(name, forme, ability):
    pkmn = Pokemon(name, 100)
    pkmn.forme_change(forme)
    assert ability == pkmn.ability


class TestWrongItemAndSpeedGuesses:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen7"
        self.battle.mode = StandardBattleMode()
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("hippowdon", 100)
        self.battle.user.active.ability = "sandstream"
        self.battle.user.last_selected_move = LastUsedMove("hippowdon", "whirlwind", 0)

    def process(self, *messages):
        self.battle.msg_list = list(messages)
        process_battle_updates(self.battle)

    @pytest.mark.parametrize(
        "first_move, item",
        # the turn order was decided by the move that the bot chose, not by the one encore forced
        [("Encore", constants.UNKNOWN_ITEM), ("Toxic", "choicescarf")],
    )
    def test_choice_scarf_is_not_inferred_from_encore(self, first_move, item):
        self.battle.opponent.active = Pokemon("shuckle", 100)
        self.process(
            "|move|p2a: Shuckle|{}|p1a: Hippowdon".format(first_move),
            "|move|p1a: Hippowdon|Earthquake|p2a: Shuckle",
            "|-damage|p2a: Shuckle|73/100",
        )
        assert item == self.battle.opponent.active.item

    @pytest.mark.parametrize("inferred", [True, False])
    def test_min_speed_after_a_choice_scarf_is_swapped_away(self, inferred):
        typhlosion = Pokemon("typhlosion", 100)
        typhlosion.speed_range = StatRange(min=300, max=float("inf"))
        if inferred:
            typhlosion.item = "choicescarf"
            typhlosion.item_inferred = True
        self.battle.opponent.active = typhlosion
        self.process(
            "|-activate|p1a: Hippowdon|move: Trick|[of] p2a: Typhlosion",
            "|-item|p2a: Typhlosion|Life Orb|[from] move: Switcheroo",
            "|-item|p1a: Hippowdon|Choice Scarf|[from] move: Switcheroo",
        )
        # only divided once
        assert 200 == typhlosion.speed_range.min
        assert "lifeorb" == typhlosion.item
        assert "choicescarf" == typhlosion.removed_item

    @pytest.mark.parametrize(
        "ability, ruled_out", [("Sheer Force", False), ("Guts", True)]
    )
    def test_life_orb_with_a_traced_ability(self, ability, ruled_out):
        gardevoir = Pokemon("gardevoir", 100)
        self.battle.opponent.active = gardevoir
        self.process(
            "|-ability|p2a: Gardevoir|{}|Trace|[from] ability: Trace|[of] p1a: Hippowdon".format(
                ability
            ),
            "|move|p2a: Gardevoir|Focus Blast|p1a: Hippowdon",
            "|-damage|p1a: Hippowdon|60/100",
        )
        assert ruled_out == (constants.LIFE_ORB in gardevoir.impossible_items)

    @pytest.mark.parametrize(
        "ailment",
        [
            "|-start|p2a: Garchomp|confusion|[fatigue]",
            "|-status|p2a: Garchomp|par",
        ],
    )
    @pytest.mark.parametrize(
        "generation, ruled_out_immediately", [("gen4", False), ("gen5", True)]
    )
    def test_lum_berry(self, generation, ruled_out_immediately, ailment):
        self.battle.generation = generation
        garchomp = Pokemon("garchomp", 100)
        self.battle.opponent.active = garchomp
        self.process(ailment, "|upkeep")
        assert ruled_out_immediately == ("lumberry" in garchomp.impossible_items)
        self.process("|turn|2")
        assert "lumberry" in garchomp.impossible_items

    def test_lum_berry_is_not_ruled_out_for_a_healthy_pokemon(self):
        self.battle.generation = "gen4"
        self.battle.opponent.active = Pokemon("garchomp", 100)
        self.process("|turn|2")
        assert "lumberry" not in self.battle.opponent.active.impossible_items

    @pytest.mark.parametrize(
        "generation, substitute, source, ruled_out",
        [
            ("gen3", True, "", False),
            ("gen4", True, "", False),
            ("gen4", False, "", True),
            ("gen4", False, "|[from] U-turn", False),
            ("gen5", True, "", True),
            ("gen5", False, "|[from] U-turn", True),
        ],
    )
    def test_intimidate_against_a_substitute(
        self, generation, substitute, source, ruled_out
    ):
        self.battle.generation = generation
        if substitute:
            self.battle.user.active.volatile_statuses.append(constants.SUBSTITUTE)
        self.battle.opponent.active = Pokemon("caterpie", 100)
        self.battle.opponent.reserve = [Pokemon("masquerain", 100)]
        self.process(
            "|switch|p2a: Masquerain|Masquerain, L100, F|100/100{}".format(source)
        )
        assert ruled_out == (
            "intimidate" in self.battle.opponent.active.impossible_abilities
        )

    def _outsped_in_rain(self, name, generation, ability):
        self.battle.generation = generation
        self.battle.weather = constants.Weather.RAIN
        kingdra = Pokemon("kingdra", 100)
        kingdra.ability = "swiftswim"
        self.battle.user.active = kingdra
        self.battle.user.last_selected_move = LastUsedMove("kingdra", "waterfall", 0)
        opponent = Pokemon(name, 100)
        opponent.ability = ability
        self.battle.opponent.active = opponent
        self.process(
            "|move|p2a: Opponent|Hydro Pump|p1a: Kingdra|[miss]",
            "|move|p1a: Kingdra|Waterfall|p2a: Opponent",
        )
        return opponent.speed_range.min / kingdra.stats[constants.SPEED]

    @pytest.mark.parametrize(
        "name, ability, multiplier",
        [
            ("golduck", "cloudnine", 1),
            ("golduck", "damp", 2),
            # it could be either, so nothing can be learned
            ("lickilicky", None, 0),
            ("garchomp", None, 2),
        ],
    )
    @pytest.mark.parametrize("generation", ["gen4", "gen5"])
    def test_min_speed_when_weather_may_be_suppressed(
        self, generation, name, ability, multiplier
    ):
        assert multiplier == self._outsped_in_rain(name, generation, ability)

    def test_suppressed_cloud_nine_does_not_suppress_the_weather(self):
        self.battle.weather = constants.Weather.RAIN
        golduck = Pokemon("golduck", 100)
        golduck.ability = "cloudnine"
        self.battle.opponent.active = golduck
        assert self.battle.effective_weather is None
        golduck.volatile_statuses.append(constants.GASTRO_ACID)
        assert constants.Weather.RAIN == self.battle.effective_weather
        golduck.volatile_statuses.clear()
        golduck.hp = 0
        assert constants.Weather.RAIN == self.battle.effective_weather


class TestEngineDurations:
    @pytest.fixture(autouse=True)
    def setup(self):
        self.battle = Battle(None)
        self.battle.generation = "gen9"
        self.battle.mode = StandardBattleMode()
        self.battle.turn = 1
        self.battle.user.name = "p1"
        self.battle.opponent.name = "p2"
        self.battle.user.active = Pokemon("pikachu", 100)
        self.battle.opponent.active = Pokemon("caterpie", 100)
        self.active = self.battle.opponent.active
        self.durations = self.active.volatile_status_durations

    def process(self, *lines):
        handlers = {
            "move": (move, protocol_messages.Move),
            "cant": (cant, protocol_messages.Cant),
            "-start": (start_volatile_status, protocol_messages.Start),
            "-end": (end_volatile_status, protocol_messages.End),
            "-activate": (activate, protocol_messages.Activate),
            "-damage": (damage, protocol_messages.Damage),
            "-ability": (update_ability, protocol_messages.Ability),
        }
        for line in lines:
            split_msg = line.split("|")
            handler, message = handlers[split_msg[1]]
            handler(self.battle, parse_as(message, split_msg))

    @pytest.mark.parametrize("effect", ["move: Taunt", "Encore"])
    def test_started_on_a_pokemon_that_has_not_moved(self, effect):
        self.process("|move|p1a: Pikachu|Taunt|p2a: Caterpie")
        self.process("|-start|p2a: Caterpie|{}".format(effect))
        assert 0 == self.durations[self.active.volatile_statuses[0]]

    @pytest.mark.parametrize("effect", ["move: Taunt", "Encore"])
    @pytest.mark.parametrize(
        "message",
        [
            "|move|p2a: Caterpie|Tackle|p1a: Pikachu",
            "|cant|p2a: Caterpie|par",
            "|-damage|p2a: Caterpie|50/100|[from] confusion",
        ],
    )
    def test_started_on_a_pokemon_that_has_moved(self, effect, message):
        self.process(message, "|-start|p2a: Caterpie|{}".format(effect))
        assert -1 == self.durations[self.active.volatile_statuses[0]]
        upkeep(self.battle, Upkeep())
        assert 0 == self.durations[self.active.volatile_statuses[0]]

    def test_gen4_taunt_is_not_extended(self):
        self.battle.generation = "gen4"
        self.process(
            "|move|p2a: Caterpie|Tackle|p1a: Pikachu",
            "|-start|p2a: Caterpie|move: Taunt",
        )
        assert 0 == self.durations[constants.TAUNT]

    def test_a_new_turn_forgets_that_a_pokemon_moved(self):
        self.process("|move|p2a: Caterpie|Tackle|p1a: Pikachu")
        turn(self.battle, parse_as(protocol_messages.Turn, ["", "turn", "2"]))
        self.process("|-start|p2a: Caterpie|move: Taunt")
        assert 0 == self.durations[constants.TAUNT]

    @pytest.mark.parametrize(
        "used_move, turns", [("Psychic Noise", 2), ("Heal Block", 5)]
    )
    def test_healblock(self, used_move, turns):
        self.process(
            "|move|p1a: Pikachu|{}|p2a: Caterpie".format(used_move),
            "|-start|p2a: Caterpie|move: Heal Block",
        )
        assert turns == self.durations[constants.HEAL_BLOCK]

    def test_healblock_from_psychicnoise_called_by_sleeptalk(self):
        self.process(
            "|move|p1a: Pikachu|Sleep Talk|p1a: Pikachu",
            "|move|p1a: Pikachu|Psychic Noise|p2a: Caterpie|[from] move: Sleep Talk",
            "|-start|p2a: Caterpie|move: Heal Block",
        )
        assert 2 == self.durations[constants.HEAL_BLOCK]

    def test_throatchop(self):
        self.process("|-start|p2a: Caterpie|Throat Chop|[silent]")
        assert 2 == self.durations[constants.THROAT_CHOP]
        self.process("|-end|p2a: Caterpie|Throat Chop|[silent]")
        assert 0 == self.durations[constants.THROAT_CHOP]

    @pytest.mark.parametrize("generation, turns", [("gen9", 5), ("gen4", 4)])
    def test_partiallytrapped(self, generation, turns):
        self.battle.generation = generation
        self.process("|-activate|p2a: Caterpie|move: Whirlpool|[of] p1a: Pikachu")
        assert turns == self.durations[constants.PARTIALLY_TRAPPED]
        self.process("|-end|p2a: Caterpie|Whirlpool|[partiallytrapped]")
        assert 0 == self.durations[constants.PARTIALLY_TRAPPED]

    def test_confusion_counts_attempts_to_move(self):
        self.process("|-start|p2a: Caterpie|confusion")
        assert 0 == self.durations[constants.CONFUSION]
        self.process(
            "|-activate|p2a: Caterpie|confusion", "|-activate|p2a: Caterpie|confusion"
        )
        assert 2 == self.durations[constants.CONFUSION]
        self.process("|-end|p2a: Caterpie|confusion")
        assert 0 == self.durations[constants.CONFUSION]

    @pytest.mark.parametrize(
        "generation, message, triggered",
        [
            ("gen9", "|-ability|p2a: Caterpie|Intrepid Sword|boost", True),
            ("gen9", "|-ability|p2a: Caterpie|Dauntless Shield|boost", True),
            ("gen9", "|-activate|p2a: Caterpie|ability: Battle Bond", True),
            ("gen9", "|-ability|p2a: Caterpie|Intimidate|boost", False),
            ("gen8", "|-ability|p2a: Caterpie|Intrepid Sword|boost", False),
        ],
    )
    def test_once_per_battle_ability(self, generation, message, triggered):
        self.battle.generation = generation
        self.process(message)
        assert triggered == self.active.ability_triggered
