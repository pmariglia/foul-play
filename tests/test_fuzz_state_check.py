from copy import deepcopy

import pytest

from fp import constants
from fp.config import FoulPlayConfig
from fp.battle.request import Request
from fp.battle.state import Battle, Pokemon
from fuzz.detectors import ProtocolObserver, Severity
from fuzz.state_check import StateChecker, compare

STATS = {"atk": 200, "def": 180, "spa": 160, "spd": 170, "spe": 190}


def ps_pokemon(species, **kwargs):
    return {
        "name": species.title(),
        "species": [species],
        "formes": [species],
        "level": 80,
        "hp": 250,
        "maxhp": 250,
        "status": "",
        "toxicStage": 0,
        "item": "leftovers",
        "ability": "pressure",
        "abilityTriggered": False,
        "types": Pokemon(species, 80).types,
        "teraType": "fire",
        "terastallized": "",
        "transformed": False,
        "stats": dict(STATS),
        "moves": [
            {"id": "tackle", "pp": 56},
            {"id": "protect", "pp": 16},
            {"id": "toxic", "pp": 16},
            {"id": "rest", "pp": 8},
        ],
        "active": False,
        "disguised": False,
        "unknowable": False,
        **kwargs,
    }


def ps_side(active, reserve):
    return {
        "pokemon": [ps_pokemon(active, active=True), ps_pokemon(reserve)],
        "boosts": {b: 0 for b in constants.STAT_ABBREVIATION_LOOKUPS},
        "volatiles": {},
        "sideConditions": {},
        "slotConditions": {},
        "looksLike": 0,
    }


@pytest.fixture
def ps():
    return {
        "gen": 9,
        "turn": 3,
        "requestState": "move",
        "weather": "",
        "terrain": "",
        "pseudoWeather": {},
        "sides": {
            "p1": ps_side("weedle", "caterpie"),
            "p2": ps_side("pidgey", "rattata"),
        },
    }


def request_for(ps_side_):
    return Request.from_json(
        {
            "rqid": 5,
            "active": [
                {
                    "moves": [
                        {"move": m["id"], "id": m["id"], "pp": m["pp"]}
                        for m in ps_side_["pokemon"][0]["moves"]
                    ]
                }
            ],
            "side": {
                "id": "p1",
                "pokemon": [
                    {
                        "ident": "p1: {}".format(p["name"]),
                        "details": "{}, L80".format(p["name"]),
                        "condition": "{}/{}".format(p["hp"], p["maxhp"]),
                        "active": p["active"],
                        "stats": p["stats"],
                        "moves": [m["id"] for m in p["moves"]],
                        "baseAbility": p["ability"],
                        "ability": p["ability"],
                        "item": p["item"],
                        "teraType": p["teraType"],
                    }
                    for p in ps_side_["pokemon"]
                ],
            },
        }
    )


@pytest.fixture
def battle(ps):
    """The bot is p1 and knows nothing about the opponent apart from its two pokemon"""
    battle = Battle("battle-1")
    battle.generation = "gen9"
    battle.user.name = "p1"
    battle.opponent.name = "p2"
    battle.request = request_for(ps["sides"]["p1"])
    battle.rqid = battle.request.rqid
    battle.user.initialize_first_turn_user_from_request(battle.request)
    battle.opponent.active = Pokemon("pidgey", 80)
    battle.opponent.reserve = [Pokemon("rattata", 80)]
    return battle


def keys(battle, ps):
    return {m.key for m in compare(battle, ps, "p1")}


def test_correct_state_has_no_mismatches(battle, ps):
    assert compare(battle, ps, "p1") == []


class TestOpponent:
    def test_true_claims_are_not_mismatches(self, battle, ps):
        active = battle.opponent.active
        active.item = "leftovers"
        active.ability = "pressure"
        active.tera_type = "fire"
        active.add_move("tackle")
        active.add_move("rest")
        active.impossible_items.add("lifeorb")
        active.impossible_abilities.add("intimidate")
        assert keys(battle, ps) == set()

    @pytest.mark.parametrize(
        "attribute, value, key",
        [
            ("item", "lifeorb", "opponent item"),
            ("item", None, "opponent item"),
            ("ability", "keeneye", "opponent ability"),
            ("tera_type", "water", "opponent tera type"),
            ("impossible_items", {"leftovers"}, "opponent impossible item leftovers"),
            (
                "impossible_abilities",
                {"pressure"},
                "opponent impossible ability pressure",
            ),
            ("status", "par", "opponent status"),
            ("hp", 0, "opponent fainted"),
        ],
    )
    def test_false_claim(self, battle, ps, attribute, value, key):
        setattr(battle.opponent.active, attribute, value)
        assert key in keys(battle, ps)

    def test_inferred_item_has_its_own_key(self, battle, ps):
        battle.opponent.active.item = "choicescarf"
        battle.opponent.active.item_inferred = True
        assert keys(battle, ps) == {"opponent inferred item"}

    def test_move_it_does_not_have(self, battle, ps):
        battle.opponent.active.add_move("tackle")
        battle.opponent.active.add_move("fly")
        assert keys(battle, ps) == {"opponent moves"}

    def test_false_claim_about_a_reserve_pokemon(self, battle, ps):
        battle.opponent.reserve[0].item = "lifeorb"
        assert keys(battle, ps) == {"opponent item"}

    def test_pokemon_that_is_not_on_the_team(self, battle, ps):
        battle.opponent.reserve.append(Pokemon("zoroark", 80))
        assert keys(battle, ps) == {"opponent team"}

    def test_hp_within_the_displayed_percentage(self, battle, ps):
        battle.opponent.active.hp = battle.opponent.active.max_hp * 0.51
        ps["sides"]["p2"]["pokemon"][0]["hp"] = 126  # 50.4%, shown as 51%
        assert keys(battle, ps) == set()
        ps["sides"]["p2"]["pokemon"][0]["hp"] = 150
        assert keys(battle, ps) == {"opponent hp"}

    def test_unseen_regenerator_healing_is_an_unknown(self, battle, ps):
        battle.opponent.reserve[0].hp /= 2
        assert keys(battle, ps) == {"opponent hp"}
        ps["sides"]["p2"]["pokemon"][1]["ability"] = "regenerator"
        assert keys(battle, ps) == set()

    def test_speed_range(self, battle, ps):
        stat_range = type(battle.opponent.active.speed_range)
        battle.opponent.active.speed_range = stat_range(min=200, max=float("inf"))
        assert keys(battle, ps) == {"opponent speed range"}
        # the range ignores choice scarf, so 190 * 1.5 fits
        ps["sides"]["p2"]["pokemon"][0]["item"] = "choicescarf"
        assert keys(battle, ps) == set()

    @pytest.mark.parametrize(
        "item, known_item, mismatch",
        [
            ("ironball", constants.UNKNOWN_ITEM, False),
            ("laggingtail", constants.UNKNOWN_ITEM, False),
            ("ironball", "ironball", True),
            ("leftovers", constants.UNKNOWN_ITEM, True),
        ],
    )
    def test_max_speed_with_unknown_slowing_item(
        self, battle, ps, item, known_item, mismatch
    ):
        active = battle.opponent.active
        active.speed_range = type(active.speed_range)(min=0, max=150)
        active.item = known_item
        ps["sides"]["p2"]["pokemon"][0]["item"] = item
        assert ("opponent speed range" in keys(battle, ps)) == mismatch


def test_request_shows_that_own_lock_ended(battle, ps):
    battle.user.active.volatile_statuses.append(constants.LOCKED_MOVE)
    battle.user.active.volatile_status_durations[constants.LOCKED_MOVE] = 2
    assert keys(battle, ps) == set()
    battle.user.update_from_request(battle.request)
    assert battle.user.active.volatile_statuses == []
    assert battle.user.active.volatile_status_durations[constants.LOCKED_MOVE] == 0


def test_request_with_locked_move_keeps_the_lock(battle):
    battle.user.active.volatile_statuses.append(constants.LOCKED_MOVE)
    battle.request = Request.from_json(
        {
            "rqid": 5,
            "active": [
                {"trapped": True, "moves": [{"move": "Outrage", "id": "outrage"}]}
            ],
            "side": {"id": "p1", "pokemon": []},
        }
    )
    battle.user.update_from_request(battle.request)
    assert battle.user.active.volatile_statuses == [constants.LOCKED_MOVE]


@pytest.mark.parametrize("ability, mismatch", [("owntempo", False), ("pressure", True)])
def test_unseen_end_of_opponents_lock(battle, ps, ability, mismatch):
    battle.opponent.active.volatile_statuses.append(constants.LOCKED_MOVE)
    ps["sides"]["p2"]["pokemon"][0]["ability"] = ability
    assert ("opponent volatile lockedmove" in keys(battle, ps)) == mismatch


def test_rooms(battle, ps):
    ps["pseudoWeather"] = {"magicroom": {"duration": 3}}
    assert keys(battle, ps) == {"field magicroom"}
    battle.magic_room = True
    assert keys(battle, ps) == set()


def test_stockpile_layers(battle, ps):
    ps["sides"]["p2"]["volatiles"]["stockpile"] = {"layers": 2}
    battle.opponent.active.volatile_statuses.append("stockpile2")
    assert keys(battle, ps) == set()
    battle.opponent.active.volatile_statuses.append("stockpile1")
    assert keys(battle, ps) == {"opponent volatile stockpile1"}


@pytest.mark.parametrize("request_state, mismatch", [("move", True), ("switch", False)])
def test_perish_count_is_only_compared_between_turns(
    battle, ps, request_state, mismatch
):
    ps["requestState"] = request_state
    ps["sides"]["p2"]["volatiles"]["perishsong"] = {"duration": 2}
    battle.opponent.active.volatile_statuses.append("perish3")
    assert any("perish" in k for k in keys(battle, ps)) == mismatch


class TestIllusion:
    @pytest.fixture
    def disguised(self, ps):
        """Zoroark is out, looking like rattata"""
        side = ps["sides"]["p2"]
        zoroark = ps_pokemon("zoroark", active=True, disguised=True, unknowable=True)
        side["pokemon"] = [zoroark, ps_pokemon("rattata", unknowable=True)]
        side["looksLike"] = 1
        return ps

    def test_believing_the_disguise_is_fine(self, battle, disguised):
        battle.opponent.active = Pokemon("rattata", 80)
        battle.opponent.active.add_move("nightdaze")
        battle.opponent.reserve = []
        assert keys(battle, disguised) == set()

    def test_seeing_through_the_disguise_is_fine(self, battle, disguised):
        battle.opponent.active = Pokemon("zoroark", 80)
        battle.opponent.reserve = [Pokemon("rattata", 80)]
        assert keys(battle, disguised) == set()

    def test_visible_hp_is_still_compared(self, battle, disguised):
        battle.opponent.active = Pokemon("rattata", 80)
        battle.opponent.active.hp /= 2
        battle.opponent.reserve = []
        assert keys(battle, disguised) == {"opponent hp"}

    def test_wrongly_inferred_zoroark(self, battle, ps):
        battle.opponent.active = Pokemon("zoroark", 80)
        battle.opponent.reserve = []
        assert keys(battle, ps) == {"opponent active", "opponent team"}


class TestUser:
    def test_unknown_is_a_mismatch(self, battle, ps):
        battle.user.active.item = constants.UNKNOWN_ITEM
        assert keys(battle, ps) == {"user tracked item"}

    def test_request_is_applied_first(self, battle, ps):
        battle.user.active.hp -= 10
        # the search uses the request's hp, inference uses the tracked hp
        assert keys(battle, ps) == {"user tracked hp"}

    def test_stats_while_transformed(self, battle, ps):
        battle.user.active.volatile_statuses.append(constants.TRANSFORM)
        weedle = ps["sides"]["p1"]["pokemon"][0]
        weedle["transformed"] = True
        weedle["stats"]["atk"] = 300
        # it still has its own stats
        assert keys(battle, ps) == {"user stats"}
        # the opponent's stats are an estimate, so they do not have to be exact
        battle.user.active.stats[constants.ATTACK] = 310
        assert keys(battle, ps) == set()

    def test_unknown_ability_is_only_allowed_when_it_was_replaced(
        self, battle, ps, monkeypatch
    ):
        monkeypatch.setattr(FoulPlayConfig, "pokemon_format", "gen4ou")
        active = battle.user.active
        active.ability = None
        assert "user tracked ability" in keys(battle, ps)
        # by skill swap, or by transform
        active.original_ability = "limber"
        assert "user ability" not in keys(battle, ps)
        ps["sides"]["p1"]["pokemon"][0]["transformed"] = True
        assert "user ability" not in keys(battle, ps)
        active.ability = "intimidate"
        assert "user ability" in keys(battle, ps)

    def test_missing_reserve_move(self, battle, ps):
        ps["sides"]["p1"]["pokemon"][1]["moves"].append({"id": "fly", "pp": 24})
        assert keys(battle, ps) == {"user moves"}

    def test_does_not_change_the_battle(self, battle, ps):
        battle.user.active.hp -= 10
        before = battle.user.active.hp
        compare(battle, ps, "p1")
        assert battle.user.active.hp == before


@pytest.mark.parametrize("who, side", [("user", "p1"), ("opponent", "p2")])
class TestPublicState:
    def test_boost(self, battle, ps, who, side):
        ps["sides"][side]["boosts"]["spe"] = 1
        assert keys(battle, ps) == {"{} boost spe".format(who)}
        getattr(battle, who).active.boosts[constants.SPEED] = 1
        assert keys(battle, ps) == set()

    def test_volatile(self, battle, ps, who, side):
        ps["sides"][side]["volatiles"]["confusion"] = {"time": 3}
        assert keys(battle, ps) == {"{} volatile confusion".format(who)}
        getattr(battle, who).active.volatile_statuses.append("confusion")
        assert keys(battle, ps) == set()
        ps["sides"][side]["volatiles"].clear()
        assert keys(battle, ps) == {"{} volatile confusion".format(who)}

    @pytest.mark.parametrize(
        "name, state, foul_play_name",
        [
            ("perishsong", {"duration": 2}, "perish2"),
            ("protosynthesis", {"bestStat": "spe"}, "protosynthesisspe"),
        ],
    )
    def test_differently_named_volatile(
        self, battle, ps, who, side, name, state, foul_play_name
    ):
        ps["sides"][side]["volatiles"][name] = state
        getattr(battle, who).active.volatile_statuses.append(foul_play_name)
        assert keys(battle, ps) == set()

    def test_side_condition_layers(self, battle, ps, who, side):
        ps["sides"][side]["sideConditions"]["spikes"] = {"layers": 2}
        assert keys(battle, ps) == {"{} side condition spikes".format(who)}
        getattr(battle, who).side_conditions["spikes"] = 1
        assert keys(battle, ps) == {"{} side condition spikes layers".format(who)}

    def test_duration_that_depends_on_an_item_is_not_compared(
        self, battle, ps, who, side
    ):
        ps["sides"][side]["sideConditions"]["reflect"] = {"duration": 7}
        getattr(battle, who).side_conditions["reflect"] = 4
        assert keys(battle, ps) == set()

    def test_fixed_duration(self, battle, ps, who, side):
        ps["sides"][side]["sideConditions"]["tailwind"] = {"duration": 3}
        getattr(battle, who).side_conditions["tailwind"] = 2
        assert keys(battle, ps) == {"{} side condition tailwind turns".format(who)}


def test_weather_and_terrain(battle, ps):
    battle.weather = constants.Weather.RAIN
    ps["terrain"] = constants.Terrain.GRASSY
    assert keys(battle, ps) == {"field weather", "field terrain"}


class TestStateChecker:
    @pytest.fixture
    def observer(self):
        return ProtocolObserver()

    def counts(self, observer):
        return {(f.severity, f.key): f.count for f in observer.findings}

    def test_reports_a_mismatch_once_while_it_lasts(self, battle, ps, observer):
        states = {rqid: deepcopy(ps) for rqid in range(5, 9)}
        checker = StateChecker("p1", states, observer)
        battle.opponent.active.item = "lifeorb"
        checker.check(battle)
        battle.rqid = 6
        checker.check(battle)
        assert self.counts(observer) == {(Severity.STATE, "opponent item"): 1}

        battle.opponent.active.item = constants.UNKNOWN_ITEM
        battle.rqid = 7
        checker.check(battle)
        battle.opponent.active.item = "lifeorb"
        battle.rqid = 8
        checker.check(battle)
        assert self.counts(observer) == {(Severity.STATE, "opponent item"): 2}

    def test_team_preview_is_skipped(self, battle, ps, observer):
        ps["requestState"] = "teampreview"
        battle.opponent.active = None
        StateChecker("p1", {5: ps}, observer).check(battle)
        assert self.counts(observer) == {}

    def test_request_without_a_recorded_state_is_skipped(self, battle, observer):
        # artifacts from before states were recorded
        StateChecker("p1", {}, observer).check(battle)
        assert self.counts(observer) == {}


@pytest.mark.parametrize(
    "who, ability, is_mismatch",
    [
        ("user", "sturdy", True),
        ("opponent", "unburden", True),
        ("opponent", "sturdy", False),
        ("opponent", None, False),
    ],
)
def test_unburden_without_the_ability(battle, ps, who, ability, is_mismatch):
    active = getattr(battle, who).active
    active.item = None
    ps["sides"]["p1" if who == "user" else "p2"]["pokemon"][0]["item"] = ""
    active.volatile_statuses.append("unburden")
    active.ability = ability
    assert is_mismatch == ("{} volatile unburden".format(who) in keys(battle, ps))


@pytest.mark.parametrize(
    "ps_item, is_mismatch", [("flyiniumz", False), ("leftovers", True)]
)
@pytest.mark.parametrize("who, side", [("user", "p1"), ("opponent", "p2")])
def test_only_a_spent_z_crystal_can_be_missing(
    battle, ps, who, side, ps_item, is_mismatch
):
    getattr(battle, who).active.item = None
    ps["sides"][side]["pokemon"][0]["item"] = ps_item
    name = "user tracked item" if who == "user" else "opponent item"
    assert is_mismatch == (name in keys(battle, ps))


def test_protect_during_the_turn_is_not_a_mismatch(battle, ps):
    ps["sides"]["p2"]["volatiles"]["protect"] = {"duration": 1}
    assert keys(battle, ps) == set()


@pytest.mark.parametrize(
    "used_unknown_z_move, pp_used, mismatch",
    [(False, (1, 0), True), (True, (1, 0), False), (True, (2, 0), False)]
    # only one move can have been the base of the z-move
    + [(True, (3, 0), True), (True, (1, 1), True), (True, (-1, 0), True)],
)
def test_pp_of_a_z_move_with_an_unknown_base(
    battle, ps, used_unknown_z_move, pp_used, mismatch
):
    opponent = battle.opponent.active
    opponent.used_unknown_z_move = used_unknown_z_move
    ps_moves = {m["id"]: m for m in ps["sides"]["p2"]["pokemon"][0]["moves"]}
    for name, used in zip(("tackle", "toxic"), pp_used):
        ps_moves[name]["pp"] = opponent.add_move(name).current_pp - used
    assert mismatch == ("opponent pp" in keys(battle, ps))


def test_unburden_does_nothing_while_an_item_is_held(battle, ps):
    battle.opponent.active.ability = "unburden"
    ps["sides"]["p2"]["volatiles"]["unburden"] = {}
    assert "opponent volatile unburden" not in keys(battle, ps)
    ps["sides"]["p2"]["pokemon"][0]["item"] = ""
    assert "opponent volatile unburden" in keys(battle, ps)


@pytest.mark.parametrize("hp, is_mismatch", [(0, False), (100, True)])
def test_disguised_zoroark_that_fainted(battle, ps, hp, is_mismatch):
    ps["sides"]["p2"]["pokemon"][0] = ps_pokemon(
        "zoroark", active=True, hp=hp, unknowable=True
    )
    assert is_mismatch == ("opponent active" in keys(battle, ps))


@pytest.mark.parametrize(
    "ability, ps_ability, is_mismatch",
    [
        ("truant", "truant", True),
        (None, "truant", False),
        # the volatile is left over
        ("insomnia", "insomnia", False),
    ],
)
def test_truant(battle, ps, ability, ps_ability, is_mismatch):
    battle.opponent.active.ability = ability
    ps["sides"]["p2"]["pokemon"][0]["ability"] = ps_ability
    ps["sides"]["p2"]["volatiles"]["truant"] = {}
    assert is_mismatch == ("opponent volatile truant" in keys(battle, ps))


@pytest.mark.parametrize("counter, count", [(127, 1), (63.5, 2), (31.75, 3)])
def test_gen2_protect_count(battle, ps, counter, count):
    ps["gen"] = 2
    ps["sides"]["p1"]["volatiles"]["stall"] = {"counter": counter}
    battle.user.side_conditions[constants.PROTECT] = count
    assert "user protect count" not in keys(battle, ps)
    battle.user.side_conditions[constants.PROTECT] = count + 1
    assert "user protect count" in keys(battle, ps)


def test_gen2_toxic_count(battle, ps):
    ps["gen"] = 2
    active = ps["sides"]["p2"]["pokemon"][0]
    active["status"] = "tox"
    del active["toxicStage"]
    ps["sides"]["p2"]["volatiles"]["residualdmg"] = {"counter": 2}
    battle.opponent.active.status = constants.Status.TOXIC
    assert keys(battle, ps) == {"opponent toxic count"}
    battle.opponent.side_conditions[constants.TOXIC_COUNT] = 2
    assert keys(battle, ps) == set()


def test_toxic_count_of_a_pokemon_that_is_still_being_sent_out(battle, ps):
    ps["sides"]["p2"]["pokemon"][0].update(status="tox", toxicStage=1)
    battle.opponent.active.status = constants.Status.TOXIC
    assert "opponent toxic count" in keys(battle, ps)
    ps["requestState"] = "switch"
    assert "opponent toxic count" not in keys(battle, ps)


@pytest.mark.parametrize("off_by, is_mismatch", [(1, False), (2, True), (-1, True)])
def test_pp_that_may_have_been_lost_to_unannounced_pressure(
    battle, ps, off_by, is_mismatch
):
    # a waiting bot's request does not have the pp
    move = battle.user.reserve[0].moves[0]
    battle.opponent.active.maybe_pressured_moves.append(move)
    move.current_pp += off_by
    assert is_mismatch == ("user pp" in keys(battle, ps))


def test_flinch_is_not_public(battle, ps):
    # e.g. the pokemon that flinched leaves with its eject button
    for side in ("p1", "p2"):
        ps["sides"][side]["volatiles"]["flinch"] = {"duration": 1}
    assert keys(battle, ps) == set()


@pytest.mark.parametrize(
    "volatile, count, ps_volatile, mismatch",
    [
        (constants.TAUNT, 1, {"duration": 2}, False),
        (constants.TAUNT, -1, {"duration": 4}, False),
        (constants.ENCORE, 1, {"duration": 3}, True),
        (constants.HEAL_BLOCK, 1, {"duration": 1}, False),
        (constants.THROAT_CHOP, 2, {"duration": 1}, True),
        (constants.SLOW_START, 5, {"counter": 5}, False),
        (constants.CONFUSION, 1, {"time": 4}, False),
        (constants.CONFUSION, 0, {"time": 1}, True),
        (constants.PARTIALLY_TRAPPED, 4, {"duration": 5}, False),
        (constants.PARTIALLY_TRAPPED, 4, {"duration": 3}, True),
    ],
)
def test_volatile_durations(battle, ps, volatile, count, ps_volatile, mismatch):
    battle.opponent.active.volatile_statuses = [volatile]
    battle.opponent.active.volatile_status_durations[volatile] = count
    ps["sides"]["p2"]["volatiles"] = {volatile: ps_volatile}
    expected = {"opponent volatile {} turns".format(volatile)} if mismatch else set()
    assert keys(battle, ps) == expected


def test_ability_triggered(battle, ps):
    battle.opponent.active.ability_triggered = True
    assert keys(battle, ps) == {"opponent ability triggered"}
    ps["sides"]["p2"]["pokemon"][0]["abilityTriggered"] = True
    assert keys(battle, ps) == set()
