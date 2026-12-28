"""
Random teams for formats where the player brings their own team, e.g. gen9ou

Every pokemon and its ability, item, spread, moves and tera type are drawn from Smogon's usage stats
for the format: the ones that foul-play predicts sets with. The stats do not say which of those go
together, so each pokemon is checked with PS's own team validator and drawn again if it is not legal.
"""

import random
from collections.abc import Awaitable, Callable

from fp.data.sets import SmogonSets
from fp.data.sets.team_datasets import get_pkmn_sets_file, get_ps_sets_file
from fp.format_spec import FormatSpec
from fp.teams import team_converter

TEAM_SIZE = 6
MAX_ATTEMPTS = 1000
STATS = ("hp", "atk", "def", "spa", "spd", "spe")

# draws are weighted by usage to the power of this: 1 is what players use, 0 ignores usage.
# In between, uncommon choices are common enough to be tested
USAGE_EXPONENT = 0.5

# packed team -> what is wrong with it, and the team in PS's export format
Validator = Callable[[str], Awaitable[tuple[list[str], str]]]


def load_usage_stats(pokemon_format: str) -> dict:
    """Downloads the stats if they are not cached"""
    base_name = FormatSpec.from_format_string(pokemon_format).base_name
    smogon_sets = SmogonSets()
    return smogon_sets._get_smogon_stats_json(
        smogon_sets._get_smogon_stats_file_name(base_name)
    )


def download_set_data(pokemon_format: str):
    """
    Cache everything foul-play downloads for this format. To be called before starting workers, which
    would otherwise read files that another worker is still writing
    """
    load_usage_stats(pokemon_format)
    get_ps_sets_file(pokemon_format)
    for file_name in ("pokemon_full_sets.json", "replay_moves.json"):
        get_pkmn_sets_file(pokemon_format, file_name)


def _draw(rng: random.Random, counts: dict[str, float], k: int = 1) -> list[str]:
    """Up to `k` different keys, weighted by usage. `nothing` is how the stats say "none" """
    weights = {name: n**USAGE_EXPONENT for name, n in counts.items() if n > 0}
    drawn = []
    while weights and len(drawn) < k:
        name = rng.choices(list(weights), list(weights.values()))[0]
        del weights[name]
        drawn.append("" if name == "nothing" else name)
    return drawn


def _draw_one(rng: random.Random, counts: dict[str, float]) -> str:
    return next(iter(_draw(rng, counts)), "")


def random_pokemon(rng: random.Random, usage_stats: dict) -> dict:
    """A pokemon in the format of `fp.teams.team_converter`. It may not be legal"""
    species = _draw_one(rng, {p: s["Raw count"] for p, s in usage_stats.items()})
    stats = usage_stats[species]
    # e.g. Timid:0/0/4/252/0/252
    nature, _, evs = _draw_one(rng, stats["Spreads"]).partition(":")
    return {
        "name": "",
        "species": species,
        "item": _draw_one(rng, stats["Items"]),
        "ability": _draw_one(rng, stats["Abilities"]),
        "moves": [m for m in _draw(rng, stats["Moves"], 4) if m],
        "nature": nature,
        "evs": dict(zip(STATS, evs.split("/"))),
        "tera_type": _draw_one(rng, stats.get("Tera Types", {})),
    }


async def random_team(
    rng: random.Random, usage_stats: dict, validate: Validator
) -> str:
    """:returns: a legal team in PS's export format"""
    team = []
    problems = []
    export = ""
    for _ in range(MAX_ATTEMPTS):
        candidate = [*team, random_pokemon(rng, usage_stats)]
        # the whole team is checked: some rules are about the team, e.g. species clause
        problems, candidate_export = await validate(
            team_converter.json_to_packed(candidate)
        )
        if problems:
            continue
        team, export = candidate, candidate_export
        if len(team) == TEAM_SIZE:
            return export
    raise RuntimeError(
        "no legal team after {} attempts, the last problems were: {}".format(
            MAX_ATTEMPTS, "; ".join(problems)
        )
    )
