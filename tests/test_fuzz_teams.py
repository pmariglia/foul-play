import asyncio
import random

import pytest

from fp.teams.team_converter import export_to_dict, export_to_packed
from fuzz import teams
from fuzz.harness import requires_team, team_dict


def usage(raw_count, **kwargs):
    return {
        "Raw count": raw_count,
        "Abilities": {"levitate": 1},
        "Items": {"leftovers": 1},
        "Spreads": {"Timid:0/0/4/252/0/252": 1},
        "Moves": {"tackle": 5, "surf": 4, "psychic": 3, "rest": 2, "protect": 1},
        "Tera Types": {"water": 1},
        **kwargs,
    }


USAGE_STATS = {"Pokemon-{}".format(i): usage(i) for i in range(1, 21)}


def species_in(packed_team):
    return [p.split("|")[1] for p in packed_team.split("]")]


async def species_clause(packed_team):
    species = species_in(packed_team)
    problems = [] if len(species) == len(set(species)) else ["species clause"]
    return problems, packed_team


def make_team(seed, validate=species_clause):
    return asyncio.run(teams.random_team(random.Random(seed), USAGE_STATS, validate))


def test_team_is_full_and_every_pokemon_was_accepted():
    for seed in range(20):
        assert 6 == len(set(species_in(make_team(seed))))


def test_same_seed_makes_the_same_team():
    assert make_team("a") == make_team("a")
    assert make_team("a") != make_team("b")


def test_illegal_pokemon_are_drawn_again():
    async def only_low_numbers(packed_team):
        problems, export = await species_clause(packed_team)
        if any(int(s.split("-")[1]) > 6 for s in species_in(packed_team)):
            problems.append("banned")
        return problems, export

    species = species_in(make_team("a", only_low_numbers))
    assert {"Pokemon-{}".format(i) for i in range(1, 7)} == set(species)


def test_says_why_no_team_could_be_made():
    async def reject(packed_team):
        return ["everything is banned"], ""

    with pytest.raises(RuntimeError, match="everything is banned"):
        make_team("a", reject)


def test_random_pokemon():
    pkmn = teams.random_pokemon(random.Random(0), {"Latios": usage(1)})
    moves = pkmn.pop("moves")
    assert 4 == len(set(moves))
    assert set(moves) < set(usage(1)["Moves"])
    assert {
        "name": "",
        "species": "Latios",
        "item": "leftovers",
        "ability": "levitate",
        "nature": "Timid",
        "evs": {
            "hp": "0",
            "atk": "0",
            "def": "4",
            "spa": "252",
            "spd": "0",
            "spe": "252",
        },
        "tera_type": "water",
    } == pkmn


def test_nothing_means_no_item_no_move_and_no_tera_type():
    stats = usage(
        1,
        Items={"nothing": 1},
        Moves={"tackle": 1, "nothing": 1, "": 1},
        **{"Tera Types": {"nothing": 1}},
    )
    pkmn = teams.random_pokemon(random.Random(0), {"Latios": stats})
    assert ("", ["tackle"], "") == (pkmn["item"], pkmn["moves"], pkmn["tera_type"])


def test_unused_choices_are_never_drawn():
    rng = random.Random(0)
    drawn = {teams._draw_one(rng, {"a": 100, "b": 1, "c": 0}) for _ in range(500)}
    assert {"a", "b"} == drawn


@pytest.mark.parametrize(
    "pokemon_format, expected",
    [
        ("gen9ou", True),
        ("gen4ou", True),
        ("gen9randombattle", False),
        ("gen9battlefactory", False),
    ],
)
def test_requires_team(pokemon_format, expected):
    assert expected == requires_team(pokemon_format)


def test_team_dict():
    export = "Latios @ Leftovers\nAbility: Levitate\nEVs: 252 SpA\nTimid Nature\n- Surf"
    assert export_to_dict(export) == team_dict({"p1": export, "p2": ""}, "p1")
    assert "latios" in export_to_packed(export)
    # formats where PS makes the teams, and artifacts from before the fuzzer made teams
    assert team_dict({}, "p1") is None
    assert team_dict(None, "p1") is None
