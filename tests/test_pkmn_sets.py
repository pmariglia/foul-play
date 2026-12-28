import pytest

from fp.data.sets import (
    BattleFactoryTeamDatasets,
    TeamDatasets,
    SmogonSets,
    PredictedPokemonSet,
    PokemonSet,
    PokemonMoveset,
    RandomBattleTeamDatasets,
)
from fp.battle.state import Pokemon, Move, StatRange
from fp.format_spec import FormatSpec


class TestTeamDatasets:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.team_datasets = TeamDatasets()

    def test_team_datasets_initialize_gen5(self):
        self.team_datasets.initialize(
            FormatSpec.from_format_string("gen5ou"),
            {"azelf", "heatran", "rotomwash", "scizor", "tyranitar", "volcarona"},
        )
        assert "gen5ou" == self.team_datasets.pkmn_mode
        assert 6 == len(self.team_datasets.pkmn_sets)

    def test_team_datasets_add_new_pokemon(self):
        self.team_datasets.initialize(
            FormatSpec.from_format_string("gen5ou"), {"dragonite"}
        )
        assert "azelf" not in self.team_datasets.pkmn_sets
        self.team_datasets.add_new_pokemon("azelf")
        assert "azelf" in self.team_datasets.pkmn_sets

    def test_pokemon_not_in_team_datasets_does_not_error(self):
        self.team_datasets.initialize(
            FormatSpec.from_format_string("gen5ou"), {"dragonite"}
        )
        assert "azelf" not in self.team_datasets.pkmn_sets
        self.team_datasets.add_new_pokemon("not_in_team_datasets")
        assert "not_in_team_datasets" not in self.team_datasets.pkmn_sets

    def test_smogon_datasets_add_new_pokemon_with_cosmetic_forme(self):
        self.team_datasets.initialize(
            FormatSpec.from_format_string("gen5ou"), {"dragonite"}
        )
        assert "gastrodon" not in self.team_datasets.pkmn_sets
        assert "gastrodoneast" not in self.team_datasets.pkmn_sets
        self.team_datasets.add_new_pokemon("gastrodoneast")
        assert "gastrodoneast" in self.team_datasets.pkmn_sets
        assert "gastrodon" not in self.team_datasets.pkmn_sets

    def test_removing_initial_set_does_not_change_existing_pokemon_sets(self):
        self.team_datasets.initialize(
            FormatSpec.from_format_string("gen5ou"), {"dragonite"}
        )
        initial_len = len(self.team_datasets.pkmn_sets["dragonite"])
        self.team_datasets.pkmn_sets["dragonite"].pop(-1)
        len_after_pop = len(self.team_datasets.pkmn_sets["dragonite"])
        assert initial_len != len_after_pop
        self.team_datasets.add_new_pokemon("azelf")
        assert len_after_pop == len(self.team_datasets.pkmn_sets["dragonite"])

    @pytest.mark.parametrize("added_later", [False, True])
    def test_possible_moves_include_those_of_removed_sets(self, added_later):
        self.team_datasets.initialize(
            FormatSpec.from_format_string("gen5ou"),
            {"azelf"} if added_later else {"dragonite"},
        )
        if added_later:
            self.team_datasets.add_new_pokemon("dragonite")
        dragonite = Pokemon("dragonite", 100)
        possible_moves = set(self.team_datasets.get_all_possible_moves(dragonite))
        assert "outrage" in possible_moves

        self.team_datasets.get_pkmn_sets_from_pkmn_name(dragonite).clear()

        assert possible_moves == set(
            self.team_datasets.get_all_possible_moves(dragonite)
        )


class TestSmogonDatasets:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.smogon_sets = SmogonSets()

    def test_smogon_datasets_initialize_gen5(self):
        self.smogon_sets.initialize(
            FormatSpec.from_format_string("gen5ou"),
            {"azelf", "heatran", "scizor", "tyranitar", "volcarona"},
        )
        assert "gen5ou" == self.smogon_sets.pkmn_mode
        assert 5 == len(self.smogon_sets.pkmn_sets)

    def test_was_never_used_with(self):
        self.smogon_sets.initialize(
            FormatSpec.from_format_string("gen5ou"), {"heatran"}
        )
        heatran = Pokemon("heatran", 100)
        assert not self.smogon_sets.was_never_used_with(heatran, "lavaplume")
        assert self.smogon_sets.was_never_used_with(heatran, "surf")
        # there are no stats for it
        unknown = Pokemon("azelf", 100)
        assert not self.smogon_sets.was_never_used_with(unknown, "surf")

    def test_smogon_datasets_initialize_gen4(self):
        self.smogon_sets.initialize(
            FormatSpec.from_format_string("gen4ou"),
            {"azelf", "heatran", "scizor", "tyranitar", "dragonite"},
        )
        assert "gen4ou" == self.smogon_sets.pkmn_mode
        assert 5 == len(self.smogon_sets.pkmn_sets)

    def test_smogon_datasets_add_new_pokemon(self):
        self.smogon_sets.initialize(
            FormatSpec.from_format_string("gen4ou"), {"dragonite"}
        )
        assert "azelf" not in self.smogon_sets.pkmn_sets
        self.smogon_sets.add_new_pokemon("azelf")
        assert "azelf" in self.smogon_sets.pkmn_sets

    def test_smogon_datasets_add_new_pokemon_with_cosmetic_forme(self):
        self.smogon_sets.initialize(
            FormatSpec.from_format_string("gen4ou"), {"dragonite"}
        )
        assert "gastrodon" not in self.smogon_sets.pkmn_sets
        assert "gastrodoneast" not in self.smogon_sets.pkmn_sets
        self.smogon_sets.add_new_pokemon("gastrodoneast")
        assert "gastrodoneast" not in self.smogon_sets.pkmn_sets
        assert "gastrodon" in self.smogon_sets.pkmn_sets

    def test_removing_initial_set_does_not_change_existing_pokemon_sets(self):
        self.smogon_sets.initialize(
            FormatSpec.from_format_string("gen4ou"), {"dragonite"}
        )
        initial_len = len(self.smogon_sets.pkmn_sets["dragonite"])
        self.smogon_sets.pkmn_sets["dragonite"].pop(-1)
        len_after_pop = len(self.smogon_sets.pkmn_sets["dragonite"])
        assert initial_len != len_after_pop
        self.smogon_sets.add_new_pokemon("azelf")
        assert len_after_pop == len(self.smogon_sets.pkmn_sets["dragonite"])

    def test_get_raw_count_returns_none_for_unknown_pokemon(self):
        self.smogon_sets.initialize(
            FormatSpec.from_format_string("gen4ou"), {"dragonite"}
        )
        assert self.smogon_sets.get_raw_count("not_a_real_pokemon") is None

    def test_get_raw_count_returns_count_for_known_pokemon(self):
        self.smogon_sets.initialize(
            FormatSpec.from_format_string("gen4ou"), {"dragonite"}
        )
        assert isinstance(self.smogon_sets.get_raw_count("dragonite"), int)


class TestRandomBattleTeamDatasets:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.datasets = RandomBattleTeamDatasets()
        self.datasets.initialize(FormatSpec.from_format_string("gen9randombattle"))

    def test_greninja_includes_greninjabond_sets(self):
        # PS reports Greninja-Bond as "Greninja"
        pkmn = Pokemon("greninja", 80)

        abilities = {
            s.pkmn_set.ability for s in self.datasets.get_pkmn_sets_from_pkmn_name(pkmn)
        }

        assert {"protean", "battlebond"} == abilities

    def test_revealed_battlebond_leaves_only_greninjabond_sets(self):
        pkmn = Pokemon("greninja", 80)
        pkmn.ability = "battlebond"

        remaining_sets = self.datasets.get_all_remaining_sets(pkmn)

        assert remaining_sets
        assert all(s.pkmn_set.ability == "battlebond" for s in remaining_sets)

    def test_sets_removed_from_the_returned_list_stay_removed(self):
        # the reverse damage calc removes sets from this list
        pkmn = Pokemon("volcanion", 79)
        sets = self.datasets.get_pkmn_sets_from_pkmn_name(pkmn)
        removed = sets.pop(0)

        assert removed not in self.datasets.get_pkmn_sets_from_pkmn_name(pkmn)
        assert removed not in self.datasets.get_all_remaining_sets(pkmn)

    def test_possible_moves_include_those_of_removed_sets(self):
        pkmn = Pokemon("volcanion", 79)
        possible_moves = set(self.datasets.get_all_possible_moves(pkmn))
        assert possible_moves

        self.datasets.get_pkmn_sets_from_pkmn_name(pkmn).clear()

        assert possible_moves == set(self.datasets.get_all_possible_moves(pkmn))

    def test_initialize_restores_removed_sets(self):
        pkmn = Pokemon("volcanion", 79)
        num_sets = len(self.datasets.get_pkmn_sets_from_pkmn_name(pkmn))
        self.datasets.get_pkmn_sets_from_pkmn_name(pkmn).pop(0)

        self.datasets.initialize(FormatSpec.from_format_string("gen9randombattle"))

        assert num_sets == len(self.datasets.get_pkmn_sets_from_pkmn_name(pkmn))

    @pytest.mark.parametrize("name", ["charizard", "rayquaza", "venusaur"])
    def test_megas_without_sets_do_not_duplicate_base_sets(self, name):
        # gen9 randombattle has no mega sets, but the pokedex has these megas
        sets = self.datasets.get_pkmn_sets_from_pkmn_name(Pokemon(name, 80))

        assert self.datasets.pkmn_sets[name] == sets

    def test_greninja_sets_are_not_duplicated(self):
        sets = self.datasets.get_pkmn_sets_from_pkmn_name(Pokemon("greninja", 80))

        expected = (
            self.datasets.pkmn_sets["greninja"]
            + self.datasets.pkmn_sets["greninjabond"]
        )
        assert expected == sets

    def test_mega_sets_are_included_when_the_format_has_them(self):
        self.datasets.initialize(FormatSpec.from_format_string("gen7randombattle"))

        sets = self.datasets.get_pkmn_sets_from_pkmn_name(Pokemon("charizard", 80))

        expected = (
            self.datasets.pkmn_sets["charizard"]
            + self.datasets.pkmn_sets["charizardmegax"]
            + self.datasets.pkmn_sets["charizardmegay"]
        )
        assert expected == sets


class TestPredictSet:
    def test_omits_impossible_ability_when_predicting_set(self):
        self.battle_factory_datasets = BattleFactoryTeamDatasets("ru")
        self.battle_factory_datasets.initialize(
            FormatSpec.from_format_string("gen9battlefactory"),
            {"krookodile"},
        )

        pkmn = Pokemon("krookodile", 100)
        pkmn.ability = None

        all_sets = self.battle_factory_datasets.get_all_remaining_sets(pkmn)
        any_set_has_intimidate = any(
            set_.pkmn_set.ability == "intimidate" for set_ in all_sets
        )
        assert (
            any_set_has_intimidate
        )  # Intimidate is possible before adding it to impossible_abilities

        pkmn.impossible_abilities.add("intimidate")

        all_sets = self.battle_factory_datasets.get_all_remaining_sets(pkmn)
        any_set_has_intimidate = any(
            set_.pkmn_set.ability == "intimidate" for set_ in all_sets
        )
        assert not any_set_has_intimidate

    def test_allows_impossible_ability_when_predicting_set_if_ability_is_explicitly_set(
        self,
    ):
        self.battle_factory_datasets = BattleFactoryTeamDatasets("ru")
        self.battle_factory_datasets.initialize(
            FormatSpec.from_format_string("gen9battlefactory"),
            {"krookodile"},
        )

        pkmn = Pokemon("krookodile", 100)
        pkmn.ability = None

        all_sets = self.battle_factory_datasets.get_all_remaining_sets(pkmn)
        any_set_has_intimidate = any(
            set_.pkmn_set.ability == "intimidate" for set_ in all_sets
        )
        assert (
            any_set_has_intimidate
        )  # Intimidate is possible before adding it to impossible_abilities

        # this doesn't matter because the pkmn's ability is intimidate
        pkmn.impossible_abilities.add("intimidate")
        pkmn.ability = "intimidate"

        all_sets = self.battle_factory_datasets.get_all_remaining_sets(pkmn)
        any_set_has_intimidate = any(
            set_.pkmn_set.ability == "intimidate" for set_ in all_sets
        )
        assert any_set_has_intimidate  # this is True because intimidate is the ability

    def test_uses_removed_item_when_predicting_set(self):
        self.battle_factory_datasets = BattleFactoryTeamDatasets("ou")
        self.battle_factory_datasets.initialize(
            FormatSpec.from_format_string("gen9battlefactory"),
            {"gholdengo"},
        )

        pkmn = Pokemon("gholdengo", 100)

        all_sets = self.battle_factory_datasets.get_all_remaining_sets(pkmn)
        all_sets_have_airballoon = all(
            set_.pkmn_set.item == "airballoon" for set_ in all_sets
        )
        assert not all_sets_have_airballoon

        pkmn.item = None
        pkmn.removed_item = "airballoon"

        sets_after_removed_item = self.battle_factory_datasets.get_all_remaining_sets(
            pkmn
        )

        all_sets_have_airballoon = all(
            set_.pkmn_set.item == "airballoon" for set_ in sets_after_removed_item
        )
        assert all_sets_have_airballoon

    def test_predicts_set_when_there_is_no_removed_item(
        self,
    ):
        self.battle_factory_datasets = BattleFactoryTeamDatasets("ou")
        self.battle_factory_datasets.initialize(
            FormatSpec.from_format_string("gen9battlefactory"),
            {"gholdengo"},
        )

        pkmn = Pokemon("gholdengo", 100)
        pkmn.item = None

        sets_after_removed_item = self.battle_factory_datasets.get_all_remaining_sets(
            pkmn
        )
        assert 0 != len(sets_after_removed_item)

    def test_removed_item_is_used_when_another_item_was_tricked(
        self,
    ):
        team_datasets = TeamDatasets()
        team_datasets.initialize(FormatSpec.from_format_string("gen5ou"), {"starmie"})
        team_datasets.raw_pkmn_sets = {
            "starmie": {
                "|analytic|choicespecs|timid|0,0,0,252,4,252|trick|rapidspin|thunder|surf",
            }
        }
        team_datasets.pkmn_sets = {
            "starmie": [
                PredictedPokemonSet(
                    pkmn_set=PokemonSet(
                        nature="timid",
                        item="choicespecs",
                        ability="analytic",
                        evs=[0, 0, 0, 252, 4, 252],
                        count=1,
                    ),
                    pkmn_moveset=PokemonMoveset(
                        moves=["trick", "rapidspin", "thunder", "surf"],
                    ),
                )
            ]
        }

        pkmn = Pokemon("starmie", 100)
        pkmn.moves = [
            Move("trick"),
            Move("rapidspin"),
            Move("thunder"),
        ]
        pkmn.item = "leftovers"
        pkmn.removed_item = "choicespecs"

        sets_after_removed_item = team_datasets.get_all_remaining_sets(pkmn)
        assert 0 != len(sets_after_removed_item)


class TestSpeedCheckWithChoiceScarf:
    @pytest.fixture
    def scarf_set(self):
        return PokemonSet(
            ability="intimidate",
            item="choicescarf",
            nature="serious",
            evs=(85,) * 6,
            count=1,
        )

    def test_scarf_counts_while_it_could_be_held(self, scarf_set):
        pkmn = Pokemon("garchomp", 100)
        speed = pkmn.stats["speed"]
        pkmn.speed_range = StatRange(speed + 1, float("inf"))
        assert scarf_set.speed_check(pkmn)

    def test_scarf_does_not_count_once_it_is_gone(self, scarf_set):
        pkmn = Pokemon("garchomp", 100)
        speed = pkmn.stats["speed"]
        pkmn.removed_item = "choicescarf"
        pkmn.speed_range = StatRange(0, speed)
        assert scarf_set.speed_check(pkmn)
        pkmn.speed_range = StatRange(speed + 1, float("inf"))
        assert not scarf_set.speed_check(pkmn)
