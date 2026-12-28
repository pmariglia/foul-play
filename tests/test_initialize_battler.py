import pytest

from fp import constants
from fp.config import FoulPlayConfig
from fp.battle.state import Battler, Move, LastUsedMove
from fp.battle.state import Pokemon
from fp.battle.request import Request


class TestUpdateFromRequestJson:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.battler = Battler()

    def test_transformed_active_keeps_its_copied_stats(self):
        # PS keeps the pokemon's own stats in the request while it is transformed
        request = Request.from_json(
            {
                "rqid": 1,
                "side": {
                    "id": "p1",
                    "pokemon": [
                        {
                            "ident": "p1: Ditto",
                            "details": "Ditto, L87",
                            "condition": "200/227",
                            "active": True,
                            "stats": {
                                "atk": 133,
                                "def": 133,
                                "spa": 133,
                                "spd": 133,
                                "spe": 133,
                            },
                            "moves": ["tackle"],
                            "baseAbility": "imposter",
                            "item": "choicescarf",
                            "ability": "intimidate",
                        }
                    ],
                },
            }
        )
        self.battler.active = Pokemon("ditto", 87)
        self.battler.active.volatile_statuses.append(constants.TRANSFORM)
        self.battler.active.stats[constants.ATTACK] = 300
        self.battler.update_from_request(request)

        assert 300 == self.battler.active.stats[constants.ATTACK]
        # everything else still comes from the request
        assert 200 == self.battler.active.hp
        assert "choicescarf" == self.battler.active.item

        # it has its own stats again once it is no longer transformed
        self.battler.active.volatile_statuses.clear()
        self.battler.update_from_request(request)
        assert 133 == self.battler.active.stats[constants.ATTACK]

    def test_basic_updating_attributes_for_active_pkmn(self):
        request_dict = {
            "rqid": 1,
            "active": [
                {
                    "moves": [
                        {
                            "move": "Volt Tackle",
                            "id": "volttackle",
                            "pp": 32,
                            "maxpp": 32,
                            "target": "self",
                            "disabled": False,
                        },
                        {
                            "move": "Thunderbolt",
                            "id": "thunderbolt",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                        {
                            "move": "Hidden Power Ice 60",
                            "id": "hiddenpower",
                            "pp": 16,
                            "maxpp": 16,
                            "target": "allAdjacent",
                            "disabled": False,
                        },
                        {
                            "move": "Nasty Plot",
                            "id": "nastyplot",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                    ],
                }
            ],
            "side": {
                "name": "BigBluePikachu",
                "id": "p2",
                "pokemon": [
                    {
                        "ident": "p2: PikachuNickname",
                        "details": "Pikachu, L84, M",
                        "condition": "152/335",
                        "active": True,
                        "stats": {
                            "atk": 200,
                            "def": 210,
                            "spa": 220,
                            "spd": 230,
                            "spe": 240,
                        },
                        "moves": [
                            "volttackle",
                            "thunderbolt",
                            "hiddenpowerice60",
                            "nastyplot",
                        ],
                        "baseAbility": "static",
                        "item": "lightball",
                        "ability": "static",
                    },
                ],
            },
        }
        self.battler.active = Pokemon("pikachu", 100)

        self.battler.update_from_request(Request.from_json(request_dict))

        assert self.battler.active.nickname == "PikachuNickname"
        assert self.battler.active.status is None
        assert self.battler.active.level == 84
        assert self.battler.active.hp == 152
        assert self.battler.active.max_hp == 335
        assert self.battler.active.ability == "static"
        assert self.battler.active.item == "lightball"
        assert self.battler.active.stats == {
            "attack": 200,
            "defense": 210,
            "special-attack": 220,
            "special-defense": 230,
            "speed": 240,
        }
        assert self.battler.active.moves == [
            Move("volttackle"),
            Move("thunderbolt"),
            Move("hiddenpowerice"),
            Move("nastyplot"),
        ]

    def test_gigatonhammer_un_disabled_if_it_is_last_used_move(self):
        request_dict = {
            "rqid": 1,
            "active": [
                {
                    "moves": [
                        {
                            "move": "Gigaton Hammer",
                            "id": "gigatonhammer",
                            "pp": 31,
                            "maxpp": 32,
                            "target": "self",
                            "disabled": True,
                        },
                        {
                            "move": "Thunderbolt",
                            "id": "thunderbolt",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                        {
                            "move": "Hidden Power Ice 60",
                            "id": "hiddenpower",
                            "pp": 16,
                            "maxpp": 16,
                            "target": "allAdjacent",
                            "disabled": False,
                        },
                        {
                            "move": "Nasty Plot",
                            "id": "nastyplot",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                    ],
                }
            ],
            "side": {
                "name": "BigBluePikachu",
                "id": "p2",
                "pokemon": [
                    {
                        "ident": "p2: PikachuNickname",
                        "details": "Pikachu, L84, M",
                        "condition": "152/335",
                        "active": True,
                        "stats": {
                            "atk": 200,
                            "def": 210,
                            "spa": 220,
                            "spd": 230,
                            "spe": 240,
                        },
                        "moves": [
                            "volttackle",
                            "thunderbolt",
                            "hiddenpowerice60",
                            "nastyplot",
                        ],
                        "baseAbility": "static",
                        "item": "lightball",
                        "ability": "static",
                    },
                ],
            },
        }
        self.battler.active = Pokemon("pikachu", 100)
        self.battler.last_used_move = LastUsedMove(
            pokemon_name="pikachu", move="gigatonhammer", turn=0
        )

        self.battler.update_from_request(Request.from_json(request_dict))

        assert self.battler.active.get_move("gigatonhammer").disabled is False

    def test_gigatonhammer_remains_disabled_when_choice_item_selecting_another_move(
        self,
    ):
        request_dict = {
            "rqid": 1,
            "active": [
                {
                    "moves": [
                        {
                            "move": "Gigaton Hammer",
                            "id": "gigatonhammer",
                            "pp": 31,
                            "maxpp": 32,
                            "target": "self",
                            "disabled": True,
                        },
                        {
                            "move": "Thunderbolt",
                            "id": "thunderbolt",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                        {
                            "move": "Hidden Power Ice 60",
                            "id": "hiddenpower",
                            "pp": 16,
                            "maxpp": 16,
                            "target": "allAdjacent",
                            "disabled": True,
                        },
                        {
                            "move": "Nasty Plot",
                            "id": "nastyplot",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": True,
                        },
                    ],
                }
            ],
            "side": {
                "name": "BigBluePikachu",
                "id": "p2",
                "pokemon": [
                    {
                        "ident": "p2: PikachuNickname",
                        "details": "Pikachu, L84, M",
                        "condition": "152/335",
                        "active": True,
                        "stats": {
                            "atk": 200,
                            "def": 210,
                            "spa": 220,
                            "spd": 230,
                            "spe": 240,
                        },
                        "moves": [
                            "volttackle",
                            "thunderbolt",
                            "hiddenpowerice60",
                            "nastyplot",
                        ],
                        "baseAbility": "static",
                        "item": "lightball",
                        "ability": "static",
                    },
                ],
            },
        }
        self.battler.active = Pokemon("pikachu", 100)
        self.battler.last_used_move = LastUsedMove(
            pokemon_name="pikachu", move="thunderbolt", turn=0
        )

        self.battler.update_from_request(Request.from_json(request_dict))

        assert self.battler.active.get_move("gigatonhammer").disabled is True

    def test_sets_trapped(self):
        request_dict = {
            "rqid": 1,
            "active": [
                {
                    "trapped": True,
                    "moves": [
                        {
                            "move": "Volt Tackle",
                            "id": "volttackle",
                            "pp": 32,
                            "maxpp": 32,
                            "target": "self",
                            "disabled": False,
                        },
                        {
                            "move": "Thunderbolt",
                            "id": "thunderbolt",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                        {
                            "move": "Hidden Power Ice 60",
                            "id": "hiddenpower",
                            "pp": 16,
                            "maxpp": 16,
                            "target": "allAdjacent",
                            "disabled": False,
                        },
                        {
                            "move": "Nasty Plot",
                            "id": "nastyplot",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                    ],
                }
            ],
            "side": {
                "name": "BigBluePikachu",
                "id": "p2",
                "pokemon": [
                    {
                        "ident": "p2: PikachuNickname",
                        "details": "Pikachu, L84, M",
                        "condition": "152/335",
                        "active": True,
                        "stats": {
                            "atk": 200,
                            "def": 210,
                            "spa": 220,
                            "spd": 230,
                            "spe": 240,
                        },
                        "moves": [
                            "volttackle",
                            "thunderbolt",
                            "hiddenpowerice60",
                            "nastyplot",
                        ],
                        "baseAbility": "static",
                        "item": "lightball",
                        "ability": "static",
                    },
                ],
            },
        }
        self.battler.active = Pokemon("pikachu", 100)

        self.battler.update_from_request(Request.from_json(request_dict))

        assert self.battler.trapped

    def test_active_optional_attributes(self):
        request_dict = {
            "rqid": 1,
            "active": [
                {
                    "canMegaEvo": True,
                    "canUltraBurst": True,
                    "canDynamax": True,
                    "canTerastallize": "Electric",
                    "moves": [
                        {
                            "move": "Volt Tackle",
                            "id": "volttackle",
                            "pp": 32,
                            "maxpp": 32,
                            "target": "self",
                            "disabled": False,
                        },
                        {
                            "move": "Thunderbolt",
                            "id": "thunderbolt",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                        {
                            "move": "Hidden Power Ice 60",
                            "id": "hiddenpower",
                            "pp": 16,
                            "maxpp": 16,
                            "target": "allAdjacent",
                            "disabled": False,
                        },
                        {
                            "move": "Nasty Plot",
                            "id": "nastyplot",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                    ],
                }
            ],
            "side": {
                "name": "BigBluePikachu",
                "id": "p2",
                "pokemon": [
                    {
                        "ident": "p2: PikachuNickname",
                        "details": "Pikachu, L84, M",
                        "condition": "152/335",
                        "active": True,
                        "stats": {
                            "atk": 200,
                            "def": 210,
                            "spa": 220,
                            "spd": 230,
                            "spe": 240,
                        },
                        "moves": [
                            "volttackle",
                            "thunderbolt",
                            "hiddenpowerice60",
                            "nastyplot",
                        ],
                        "baseAbility": "static",
                        "item": "lightball",
                        "ability": "static",
                    },
                ],
            },
        }
        self.battler.active = Pokemon("pikachu", 100)

        self.battler.update_from_request(Request.from_json(request_dict))

        assert self.battler.active.can_mega_evo
        assert self.battler.active.can_ultra_burst
        assert self.battler.active.can_dynamax
        assert self.battler.active.can_terastallize

    def test_basic_updating_attributes_for_reserve_pkmn(self):
        request_dict = {
            "rqid": 1,
            "active": [
                {
                    "moves": [
                        {
                            "move": "Volt Tackle",
                            "id": "volttackle",
                            "pp": 32,
                            "maxpp": 32,
                            "target": "self",
                            "disabled": False,
                        },
                        {
                            "move": "Thunderbolt",
                            "id": "thunderbolt",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                        {
                            "move": "Hidden Power Ice 60",
                            "id": "hiddenpower",
                            "pp": 16,
                            "maxpp": 16,
                            "target": "allAdjacent",
                            "disabled": False,
                        },
                        {
                            "move": "Nasty Plot",
                            "id": "nastyplot",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                    ],
                }
            ],
            "side": {
                "name": "BigBluePikachu",
                "id": "p2",
                "pokemon": [
                    {
                        "ident": "p2: MyPikachu",
                        "details": "Pikachu, L84, M",
                        "condition": "152/335",
                        "active": True,
                        "stats": {
                            "atk": 200,
                            "def": 210,
                            "spa": 220,
                            "spd": 230,
                            "spe": 240,
                        },
                        "moves": [
                            "volttackle",
                            "thunderbolt",
                            "hiddenpowerice60",
                            "nastyplot",
                        ],
                        "baseAbility": "static",
                        "item": "lightball",
                        "ability": "static",
                    },
                    {
                        "ident": "p2: RattataNickName",
                        "details": "Rattata",
                        "condition": "100/300 par",
                        "active": False,
                        "stats": {
                            "atk": 100,
                            "def": 110,
                            "spa": 120,
                            "spd": 130,
                            "spe": 140,
                        },
                        "moves": [
                            "tackle",
                            "tailwhip",
                            "hiddenpowerrock60",
                            "growl",
                        ],
                        "baseAbility": "runaway",
                        "item": "leftovers",
                        "ability": "runaway",
                    },
                ],
            },
        }
        self.battler.active = Pokemon("pikachu", 100)
        rattata = Pokemon("rattata", 50)
        self.battler.reserve.append(rattata)

        self.battler.update_from_request(Request.from_json(request_dict))

        assert rattata.level == 100
        assert rattata.status == constants.Status.PARALYZED
        assert rattata.ability == "runaway"
        assert rattata.ability == "runaway"
        assert rattata.item == "leftovers"
        assert rattata.stats == {
            "attack": 100,
            "defense": 110,
            "special-attack": 120,
            "special-defense": 130,
            "speed": 140,
        }
        assert rattata.moves == [
            Move("tackle"),
            Move("tailwhip"),
            Move("hiddenpowerrock"),
            Move("growl"),
        ]

    def test_reserve_pkmn_has_pp_preserved(self):
        request_dict = {
            "rqid": 1,
            "active": [
                {
                    "moves": [
                        {
                            "move": "Volt Tackle",
                            "id": "volttackle",
                            "pp": 32,
                            "maxpp": 32,
                            "target": "self",
                            "disabled": False,
                        },
                        {
                            "move": "Thunderbolt",
                            "id": "thunderbolt",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                        {
                            "move": "Hidden Power Ice 60",
                            "id": "hiddenpower",
                            "pp": 16,
                            "maxpp": 16,
                            "target": "allAdjacent",
                            "disabled": False,
                        },
                        {
                            "move": "Nasty Plot",
                            "id": "nastyplot",
                            "pp": 8,
                            "maxpp": 8,
                            "target": "normal",
                            "disabled": False,
                        },
                    ],
                }
            ],
            "side": {
                "name": "BigBluePikachu",
                "id": "p2",
                "pokemon": [
                    {
                        "ident": "p2: MyPikachu",
                        "details": "Pikachu, L84, M",
                        "condition": "152/335",
                        "active": True,
                        "stats": {
                            "atk": 200,
                            "def": 210,
                            "spa": 220,
                            "spd": 230,
                            "spe": 240,
                        },
                        "moves": [
                            "volttackle",
                            "thunderbolt",
                            "hiddenpowerice60",
                            "nastyplot",
                        ],
                        "baseAbility": "static",
                        "item": "lightball",
                        "ability": "static",
                    },
                    {
                        "ident": "p2: RattataNickName",
                        "details": "Rattata, L84, M",
                        "condition": "100/300",
                        "active": False,
                        "stats": {
                            "atk": 100,
                            "def": 110,
                            "spa": 120,
                            "spd": 130,
                            "spe": 140,
                        },
                        "moves": [
                            "tackle",
                            "tailwhip",
                            "hiddenpowerrock60",
                            "growl",
                        ],
                        "baseAbility": "runaway",
                        "item": "leftovers",
                        "ability": "runaway",
                    },
                ],
            },
        }
        self.battler.active = Pokemon("pikachu", 100)
        rattata = Pokemon("rattata", 100)
        tackle = Move("tackle")
        tackle.max_pp = 32
        tackle.current_pp = 16
        rattata.moves.append(tackle)
        self.battler.reserve.append(rattata)

        self.battler.update_from_request(Request.from_json(request_dict))

        assert 16 == rattata.get_move("tackle").current_pp


class TestAbilityFromRequest:
    """gen1-6 requests only have the base ability, later ones also have the current ability"""

    def update(self, generation, tracked, original, **request_abilities):
        FoulPlayConfig.pokemon_format = "{}randombattle".format(generation)
        battler = Battler()
        battler.active = Pokemon("gardevoir", 80)
        battler.active.ability = tracked
        battler.active.original_ability = original
        battler.update_from_request(
            Request.from_json(
                {
                    "rqid": 1,
                    "side": {
                        "id": "p1",
                        "pokemon": [
                            {
                                "ident": "p1: Gardevoir",
                                "details": "Gardevoir, L80, F",
                                "condition": "200/200",
                                "active": True,
                                "stats": {},
                                "moves": [],
                                "item": "",
                                **request_abilities,
                            }
                        ],
                    },
                }
            )
        )
        return battler.active.ability

    @pytest.mark.parametrize("generation", ["gen3", "gen4", "gen5", "gen6"])
    def test_keeps_a_temporary_ability(self, generation):
        assert "levitate" == self.update(
            generation, "levitate", "trace", baseAbility="trace"
        )

    @pytest.mark.parametrize(
        "ability, original_ability",
        [
            (None, None),  # e.g. after a forme change
            ("trace", None),  # tracked from before it mega-evolved
            ("trace", "trace"),
        ],
    )
    def test_uses_the_base_ability_without_a_temporary_one(
        self, ability, original_ability
    ):
        assert "pixilate" == self.update(
            "gen6", ability, original_ability, baseAbility="pixilate"
        )

    def test_unknown_after_transforming_into_an_unknown_ability(self):
        assert self.update("gen4", None, "limber", baseAbility="limber") is None

    def test_request_is_right_when_it_has_the_current_ability(self):
        assert "levitate" == self.update(
            "gen7", "pressure", "trace", baseAbility="trace", ability="levitate"
        )
