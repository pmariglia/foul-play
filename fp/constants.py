from enum import StrEnum


class BattleType(StrEnum):
    STANDARD_BATTLE = "standard_battle"
    BATTLE_FACTORY = "battle_factory"
    RANDOM_BATTLE = "random_battle"
    BSS = "bss"


ABILITIES = "abilities"

UNKNOWN_ITEM = "unknownitem"

# a lookup for the opponent's name given the bot's name
# this has to do with the Pokemon-Showdown PROTOCOL
ID_LOOKUP = {"p1": "p2", "p2": "p1"}

ITEM = "item"

CONDITION = "condition"
PP = "pp"

SELF = "self"

DO_NOTHING_MOVE = "splash"

ID = "id"
BASESTATS = "baseStats"
NAME = "name"
TYPES = "types"
TYPE = "type"
WEIGHT = "weightkg"

POKEMON = "pokemon"
FNT = "fnt"

SWITCH_STRING = "switch"
WIN_STRING = "|win|"
TIE_STRING = "|tie"
CHAT_STRING = "|c|"
TIME_LEFT = "Time left:"

ZMOVE = "zmove"
ULTRA_BURST = "ultra"
MEGA = "mega"


PRIORITY = "priority"
BOOSTS = "boosts"

HITPOINTS = "hp"
ATTACK = "attack"
DEFENSE = "defense"
SPECIAL_ATTACK = "special-attack"
SPECIAL_DEFENSE = "special-defense"
SPEED = "speed"
ACCURACY = "accuracy"
EVASION = "evasion"

ABILITY = "ability"

MAX_BOOSTS = 6

STAT_ABBREVIATION_LOOKUPS = {
    "atk": ATTACK,
    "def": DEFENSE,
    "spa": SPECIAL_ATTACK,
    "spd": SPECIAL_DEFENSE,
    "spe": SPEED,
    "accuracy": ACCURACY,
    "evasion": EVASION,
}

HIDDEN_POWER = "hiddenpower"
MAGIC_ROOM = "magicroom"
WONDER_ROOM = "wonderroom"

SPEED_HALVING_ITEMS = {
    "ironball",
    "machobrace",
    "poweranklet",
    "powerband",
    "powerbelt",
    "powerbracer",
    "powerlens",
    "powerweight",
}
# the holder moves last among the pokemon that use a move of the same priority
MOVE_LAST_ITEMS = {"laggingtail", "fullincense"}
SLOWING_ITEMS = SPEED_HALVING_ITEMS | MOVE_LAST_ITEMS


class MoveCategory(StrEnum):
    PHYSICAL = "physical"
    SPECIAL = "special"
    STATUS = "status"


class MoveTarget(StrEnum):
    SELF = "self"
    NORMAL = "normal"


CATEGORY = "category"
TARGET = "target"
FLAGS = "flags"

DAMAGING_CATEGORIES = [MoveCategory.PHYSICAL, MoveCategory.SPECIAL]

VOLATILE_STATUS = "volatileStatus"
LOCKED_MOVE = "lockedmove"

# Side-Effects
REFLECT = "reflect"
LIGHT_SCREEN = "lightscreen"
AURORA_VEIL = "auroraveil"
SAFEGUARD = "safeguard"
MIST = "mist"
TAILWIND = "tailwind"
STICKY_WEB = "stickyweb"
WISH = "wish"
FUTURE_SIGHT = "futuresight"
HEALING_WISH = "healingwish"


class Weather(StrEnum):
    RAIN = "raindance"
    SUN = "sunnyday"
    SAND = "sandstorm"
    HAIL = "hail"
    SNOW = "snowscape"
    DESOLATE_LAND = "desolateland"
    HEAVY_RAIN = "primordialsea"
    DELTA_STREAM = "deltastream"


HAIL_OR_SNOW = {Weather.HAIL, Weather.SNOW}
SUNNY_WEATHERS = {Weather.SUN, Weather.DESOLATE_LAND}
RAINY_WEATHERS = {Weather.RAIN, Weather.HEAVY_RAIN}

WEATHER_SUPPRESSING_ABILITIES = {"cloudnine", "airlock"}
PRIMAL_WEATHERS = {Weather.DESOLATE_LAND, Weather.HEAVY_RAIN, Weather.DELTA_STREAM}

# Hazards
STEALTH_ROCK = "stealthrock"
SPIKES = "spikes"
TOXIC_SPIKES = "toxicspikes"

TYPECHANGE = "typechange"

FIRST_TURN_MOVES = {"fakeout", "firstimpression"}

COURT_CHANGE_SWAPS = {
    "spikes",
    "toxicspikes",
    "stealthrock",
    "stickyweb",
    "lightscreen",
    "reflect",
    "auroraveil",
    "tailwind",
}

TRICK_ROOM = "trickroom"
GRAVITY = "gravity"


class Terrain(StrEnum):
    ELECTRIC = "electricterrain"
    GRASSY = "grassyterrain"
    MISTY = "mistyterrain"
    PSYCHIC = "psychicterrain"


# switch-out moves
SWITCH_OUT_MOVES = {
    "uturn",
    "voltswitch",
    "partingshot",
    "teleport",
    "flipturn",
    "chillyreception",
    "shedtail",
}

# volatile statuses
CONFUSION = "confusion"
LEECH_SEED = "leechseed"
SUBSTITUTE = "substitute"
GASTRO_ACID = "gastroacid"
TRAPPED = "trapped"
DESTINY_BOND = "destinybond"
NO_RETREAT = "noretreat"
CRIT_VOLATILES = ("focusenergy", "dragoncheer", "laserfocus")
TAUNT = "taunt"
ROOST = "roost"
PROTECT = "protect"
BANEFUL_BUNKER = "banefulbunker"
SILK_TRAP = "silktrap"
ENDURE = "endure"
SPIKY_SHIELD = "spikyshield"
DYNAMAX = "dynamax"
SLOW_START = "slowstart"
GLAIVE_RUSH = "glaiverush"
TERASTALLIZE = "terastallize"
TRANSFORM = "transform"
YAWN = "yawn"
PARTIALLY_TRAPPED = "partiallytrapped"
HEAL_BLOCK = "healblock"
THROAT_CHOP = "throatchop"
ENCORE = "encore"

PROTECT_VOLATILE_STATUSES = [PROTECT, BANEFUL_BUNKER, SPIKY_SHIELD, SILK_TRAP, ENDURE]
# the names that `-activate` has when a move was blocked
PROTECT_ACTIVATE_EFFECTS = {PROTECT, "matblock", "maxguard", "quickguard", "wideguard"}
# moves that make the next protect less likely to work
STALLING_MOVES = PROTECT_VOLATILE_STATUSES + ["quickguard", "wideguard"]


# non-volatile statuses
class Status(StrEnum):
    SLEEP = "slp"
    BURN = "brn"
    FROZEN = "frz"
    PARALYZED = "par"
    POISON = "psn"
    TOXIC = "tox"


TOXIC_COUNT = "toxic_count"
NON_VOLATILE_STATUSES = set(Status)

IMMUNE_TO_BURN_ABILITIES = {
    "comatose",
    "leafguard",
    "purifyingsalt",
    "shieldsdown",
    "thermalexchange",
    "waterbubble",
    "waterveil",
}
IMMUNE_TO_POISON_ABILITIES = {"immunity", "pastelveil", "comatose", "purifyingsalt"}

# damaging moves where PS sends '-immune' for reasons other than type immunity
# an '-immune' from one of these says nothing about the target being a disguised zoroark
MOVES_SKIPPING_ZOROARK_IMMUNE_CHECK = {
    "endeavor",  # target's HP is not higher than the user's
    "dreameater",  # target is not asleep
    "synchronoise",  # target shares no type with the user
}

# formes that PS reports as their base species in protocol messages (Pokemon.getUpdatedDetails)
# a pokemon seen as the key may actually be any of these formes
PS_HIDDEN_FORMES = {
    "greninja": ["greninjabond"],
    # what greninjabond turns into
    "greninjaash": ["greninjabond"],
    "rockruff": ["rockruffdusk"],
}

ASSAULT_VEST = "assaultvest"
HEAVY_DUTY_BOOTS = "heavydutyboots"
LEFTOVERS = "leftovers"
BLACK_SLUDGE = "blacksludge"
LIFE_ORB = "lifeorb"
CHOICE_SCARF = "choicescarf"
CHOICE_BAND = "choiceband"
CHOICE_SPECS = "choicespecs"
CHOICE_ITEMS = {CHOICE_BAND, CHOICE_SPECS, CHOICE_SCARF}

# receiving a choice item from one of these ends the user's choice lock
ITEM_SWAPPING_MOVES = {"trick", "switcheroo"}
