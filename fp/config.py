import argparse
import logging
import os
import sys
from enum import Enum, auto
from logging.handlers import RotatingFileHandler
from typing import Optional

from fp.format_spec import FormatSpec

ARENA_WEBSOCKET_URI = "wss://pkmn.bot/showdown/websocket"


class CustomFormatter(logging.Formatter):
    def format(self, record):
        lvl = "{}".format(record.levelname)
        return "{} {}".format(lvl.ljust(8), record.msg)


class CustomRotatingFileHandler(RotatingFileHandler):
    def __init__(self, file_name, **kwargs):
        self.base_dir = "logs"
        if not os.path.exists(self.base_dir):
            os.mkdir(self.base_dir)

        super().__init__("{}/{}".format(self.base_dir, file_name), **kwargs)

    def do_rollover(self, new_file_name):
        new_file_name = new_file_name.replace("/", "_")
        self.baseFilename = "{}/{}".format(self.base_dir, new_file_name)
        self.doRollover()


def init_logging(level, log_to_file):
    websockets_logger = logging.getLogger("websockets")
    websockets_logger.setLevel(logging.INFO)
    requests_logger = logging.getLogger("urllib3")
    requests_logger.setLevel(logging.INFO)

    # Gets the root logger to set handlers/formatters
    logger = logging.getLogger()
    logger.setLevel(logging.DEBUG)
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setLevel(level)
    stdout_handler.setFormatter(CustomFormatter())
    logger.addHandler(stdout_handler)
    FoulPlayConfig.stdout_log_handler = stdout_handler

    if log_to_file:
        file_handler = CustomRotatingFileHandler("init.log")
        file_handler.setLevel(logging.DEBUG)  # file logs are always debug
        file_handler.setFormatter(CustomFormatter())
        logger.addHandler(file_handler)
        FoulPlayConfig.file_log_handler = file_handler


class SaveReplay(Enum):
    always = auto()
    never = auto()
    on_loss = auto()
    on_win = auto()


class BotModes(Enum):
    challenge_user = auto()
    accept_challenge = auto()
    search_ladder = auto()
    arena = auto()


class _FoulPlayConfig:
    websocket_uri: str
    username: str
    password: str | None
    user_id: str
    avatar: str
    bot_mode: BotModes
    pokemon_format: str = ""
    smogon_stats: str = None
    search_time_ms: int
    parallelism: int
    team_preview_search_time_ms: int | None
    team_preview_search_parallelism: int | None
    search_threads: int
    run_count: int
    team_name: str
    team_list: str = None
    user_to_challenge: str
    save_replay: SaveReplay
    room_name: str
    log_level: str
    log_to_file: bool
    stdout_log_handler: logging.StreamHandler
    file_log_handler: Optional[CustomRotatingFileHandler]

    def configure(self):
        parser = argparse.ArgumentParser()
        parser.add_argument(
            "--websocket-uri",
            default=None,
            help="The PokemonShowdown websocket URI, e.g. wss://sim3.psim.us/showdown/websocket. "
            "Required unless bot_mode is `arena`, which defaults to pkmn.bot",
        )
        parser.add_argument(
            "--ps-username",
            default=None,
            help="Required unless bot_mode is `arena`, which defaults to $ARENA_BOT_NAME",
        )
        parser.add_argument("--ps-password", default=None)
        parser.add_argument("--ps-avatar", default=None)
        parser.add_argument(
            "--bot-mode",
            required=True,
            choices=[e.name for e in BotModes],
            help="`arena` plays on pkmn.bot until stopped, with the token in $ARENA_BOT_TOKEN",
        )
        parser.add_argument(
            "--user-to-challenge",
            default=None,
            help="If bot_mode is `challenge_user`, this is required",
        )
        parser.add_argument(
            "--pokemon-format", required=True, help="e.g. gen9randombattle"
        )
        parser.add_argument(
            "--smogon-stats-format",
            default=None,
            help="Overwrite which smogon stats are used to infer unknowns. If not set, defaults to the --pokemon-format value.",
        )
        parser.add_argument(
            "--search-time-ms",
            type=int,
            default=100,
            help="Time to search per state in milliseconds",
        )
        parser.add_argument(
            "--search-parallelism",
            type=int,
            default=1,
            help="Number of states to search in parallel",
        )
        parser.add_argument(
            "--team-preview-search-parallelism",
            type=int,
            default=None,
            help="Number of team-preview states to search in parallel",
        )
        parser.add_argument(
            "--team-preview-search-time-ms",
            type=int,
            default=None,
            help="Time to search per team-preview state in milliseconds",
        )
        parser.add_argument(
            "--search-threads",
            type=int,
            default=1,
            help="Number of threads to use per state",
        )
        parser.add_argument(
            "--run-count",
            type=int,
            default=1,
            help="Number of PokemonShowdown battles to run. Ignored if bot_mode is `arena`",
        )
        parser.add_argument(
            "--team-name",
            default=None,
            help="Which team to use. Can be a filename or a foldername relative to ./fp/teams/teams/. "
            "If a foldername, a random team from that folder will be chosen each battle. "
            "If not set, defaults to the --pokemon-format value.",
        )
        parser.add_argument(
            "--team-list",
            default=None,
            help="A path to a text file containing a list of team names to choose from in order. Takes precedence over --team-name.",
        )
        parser.add_argument(
            "--save-replay",
            default="never",
            choices=[e.name for e in SaveReplay],
            help="When to save replays",
        )
        parser.add_argument(
            "--room-name",
            default=None,
            help="If bot_mode is `accept_challenge`, the room to join while waiting",
        )
        parser.add_argument("--log-level", default="DEBUG", help="Python logging level")
        parser.add_argument(
            "--log-to-file",
            action="store_true",
            help="When enabled, DEBUG logs will be written to a file in the logs/ directory",
        )

        args = parser.parse_args()
        if args.bot_mode == BotModes.arena.name:
            self.apply_arena_defaults(parser, args)
        missing = [
            flag
            for flag, value in (
                ("--websocket-uri", args.websocket_uri),
                ("--ps-username", args.ps_username),
            )
            if value is None
        ]
        if missing:
            parser.error(
                "the following arguments are required: {}".format(", ".join(missing))
            )

        self.websocket_uri = self.get_websocket(args.websocket_uri)
        self.username = args.ps_username
        self.password = args.ps_password
        self.avatar = args.ps_avatar
        self.bot_mode = BotModes[args.bot_mode]
        self.pokemon_format = args.pokemon_format
        self.smogon_stats = args.smogon_stats_format
        self.search_time_ms = args.search_time_ms
        self.parallelism = args.search_parallelism
        self.team_preview_search_time_ms = (
            args.team_preview_search_time_ms or self.search_time_ms
        )
        self.team_preview_search_parallelism = (
            args.team_preview_search_parallelism or self.parallelism
        )
        self.search_threads = args.search_threads
        self.run_count = args.run_count
        self.team_name = args.team_name or self.pokemon_format
        self.team_list = args.team_list
        self.user_to_challenge = args.user_to_challenge
        self.save_replay = SaveReplay[args.save_replay]
        self.room_name = args.room_name
        self.log_level = args.log_level
        self.log_to_file = args.log_to_file

        self.validate_config()

    @staticmethod
    def apply_arena_defaults(parser, args):
        if args.ps_password is not None:
            parser.error("set $ARENA_BOT_TOKEN instead of --ps-password")
        if args.ps_avatar is not None:
            parser.error("--ps-avatar is not supported by the arena")
        if args.save_replay != SaveReplay.never.name:
            parser.error("--save-replay is not supported by the arena")

        args.websocket_uri = args.websocket_uri or ARENA_WEBSOCKET_URI
        args.ps_username = args.ps_username or os.environ.get("ARENA_BOT_NAME")
        args.ps_password = os.environ.get("ARENA_BOT_TOKEN")
        if not args.ps_username:
            parser.error("set $ARENA_BOT_NAME or --ps-username")
        if not args.ps_password:
            parser.error("set $ARENA_BOT_TOKEN to the bot's token")

    @staticmethod
    def get_websocket(websocket_uri) -> str:
        if websocket_uri.lower().strip() in ["ps", "pokemonshowdown"]:
            return "wss://sim3.psim.us/showdown/websocket"
        elif websocket_uri.lower().strip() in ["local", "localhost"]:
            return "ws://localhost:8000/showdown/websocket"
        else:
            return websocket_uri

    @property
    def format_spec(self) -> FormatSpec:
        return FormatSpec.from_format_string(self.pokemon_format)

    def validate_config(self):
        if self.bot_mode == BotModes.challenge_user:
            assert (
                self.user_to_challenge is not None
            ), "If bot_mode is `CHALLENGE_USER`, you must declare USER_TO_CHALLENGE"


FoulPlayConfig = _FoulPlayConfig()
