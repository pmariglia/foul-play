"""
Everything needed to play on https://pkmn.bot (`--bot-mode arena`)

The arena speaks the Showdown protocol with some differences, described in
https://pkmn.bot/llms.txt. `ArenaWebsocketClient` adapts its messages to what the rest of
the bot expects from Showdown, and `run_arena` plays the battles the arena starts.
"""

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

import websockets

from fp.battle.protocol_messages import Player, RequestMessage, parse_line, parse_lines
from fp.config import FoulPlayConfig
from fp.modes import battle_mode
from fp.run_battle import pokemon_battle
from fp.teams import TeamListIterator, load_team
from fp.websocket_client import LoginError, PSWebsocketClient

logger = logging.getLogger(__name__)

RECONNECT_SECONDS = 5
LOGIN_DEFERRED_SECONDS = 60
LOGIN_TIMEOUT_SECONDS = 30
LOGGED_IN_ELSEWHERE = 4001


class LoginDeferred(Exception):
    """The credentials are fine, but there were too many logins from this address"""


@dataclass(frozen=True)
class ArenaBattle:
    battle_tag: str
    # the bot cannot rebuild a battle that it did not see from the start
    in_progress: bool

    @property
    def ladder(self) -> str:
        # battle-gen9ou-123
        return self.battle_tag.split("-")[1]


def opening_is_in_progress(lines: list[str]) -> bool:
    """Whether a battle's opening goes past the first decision, as it does after a reconnect"""
    message_types = [line.split("|")[1] for line in lines if line.count("|") >= 1]
    if "teampreview" in message_types:
        return "start" in message_types

    if "turn" not in message_types:
        return False
    after_first_turn = message_types[message_types.index("turn") + 1 :]
    return any(t not in ("", "t:") for t in after_first_turn)


def split_opening(msg: str) -> list[str]:
    """
    The arena sends a battle's opening as one message. Split it the way Showdown sends it:
    the title first and the rest after it
    """
    lines = msg.split("\n")
    names = {
        m.side.value: m.username
        for m in parse_lines(lines)
        if isinstance(m, Player) and m.username
    }
    title = "|title|{} vs. {}".format(names.get("p1", ""), names.get("p2", ""))
    rest = [line for line in lines[1:] if not line.startswith(("|init|", "|title|"))]
    return [
        "\n".join([lines[0], "|init|battle", title]),
        "\n".join([lines[0], *rest]),
    ]


class ArenaWebsocketClient(PSWebsocketClient):
    def __init__(self):
        # messages to hand out before reading more from the websocket
        self.pending = deque()

    @classmethod
    async def create(cls, username, password, address):
        self = cls()
        self.username = username
        self.password = password
        self.address = address
        self.websocket = await websockets.connect(address)
        return self

    async def receive_message(self):
        if self.pending:
            return self.pending.popleft()

        msg = await super().receive_message()
        if msg.startswith("|popup|"):
            logger.warning("Arena: {}".format(msg.removeprefix("|popup|")))
        return msg

    async def send_message(self, room, message_list):
        command = message_list[0]
        # there is no chat or timer on the arena
        if not command.startswith("/") or command.startswith("/timer"):
            return

        # the arena only documents decisions that are sent with /choose
        if command.startswith(("/switch ", "/team ")):
            command = "/choose " + command.removeprefix("/")
        await super().send_message(room, [command, *message_list[1:]])

    async def login(self):
        logger.info("Logging in to the arena...")
        await asyncio.wait_for(self._login(), LOGIN_TIMEOUT_SECONDS)
        logger.info("Successfully logged in")
        return self.username

    async def _login(self):
        await self.get_id_and_challstr()
        # sent directly because `send_message` logs what it sends, and this has the token
        await self.websocket.send("|/trn {},0,{}".format(self.username, self.password))

        while True:
            msg = await self.receive_message()
            for line in msg.split("\n"):
                split_line = line.split("|")
                if len(split_line) < 4:
                    continue
                if split_line[1] == "updateuser" and split_line[3] == "1":
                    return
                if split_line[1] == "nametaken":
                    if split_line[3].startswith("Too many login attempts"):
                        raise LoginDeferred(split_line[3])
                    raise LoginError("Could not log-in: {}".format(split_line[3]))

    async def leave_battle(self, battle_tag):
        # battles are not left on the arena, and no |deinit| is ever sent
        pass

    async def wait_for_battle(self) -> ArenaBattle:
        """Wait for the arena to start a battle, or to send one that was interrupted"""
        while True:
            msg = await self.receive_message()
            lines = msg.split("\n")
            if not lines[0].startswith(">battle-") or "|init|battle" not in lines:
                continue

            self.pending.extend(split_opening(msg))
            return ArenaBattle(
                battle_tag=lines[0].removeprefix(">").strip(),
                in_progress=opening_is_in_progress(lines),
            )


async def play_default_choices(client: ArenaWebsocketClient, battle_tag: str):
    """Finish a battle by letting the arena pick the first legal option of every decision"""
    while True:
        msg = await client.receive_message()
        lines = msg.split("\n")
        if lines[0].strip() != ">{}".format(battle_tag):
            continue
        for line in lines[1:]:
            if line == "|tie" or line.startswith(("|tie|", "|win|")):
                return
            parsed = parse_line(line)
            if (
                isinstance(parsed, RequestMessage)
                and parsed.request is not None
                and not parsed.request.wait
            ):
                await client.send_message(
                    battle_tag, ["/choose default", str(parsed.request.rqid)]
                )


class ArenaRunner:
    def __init__(self, after_battle: Callable[[], None]):
        self.after_battle = after_battle
        self.mode = battle_mode(FoulPlayConfig.format_spec.battle_type)
        self.team_iterator = (
            TeamListIterator(FoulPlayConfig.team_list)
            if FoulPlayConfig.team_list is not None
            else None
        )
        self.team_packed = None
        self.team_dict = None
        self.team_file_name = "None"
        # the battle being played, which outlives the connection
        self.current_battle_tag = None
        self.wins = 0
        self.losses = 0
        self.ties = 0

    def pick_team(self):
        if not self.mode.requires_team:
            return
        team_name = (
            self.team_iterator.get_next_team()
            if self.team_iterator is not None
            else FoulPlayConfig.team_name
        )
        self.team_packed, self.team_dict, self.team_file_name = load_team(team_name)

    async def send_team(self, client: ArenaWebsocketClient):
        # the arena hands out the teams of random battles
        if self.mode.requires_team:
            await client.update_team(self.team_packed)

    async def play_battle(self, client: ArenaWebsocketClient):
        arena_battle = await client.wait_for_battle()
        battle_tag = arena_battle.battle_tag
        seen_before = battle_tag == self.current_battle_tag
        self.current_battle_tag = battle_tag

        if arena_battle.ladder != FoulPlayConfig.pokemon_format:
            logger.error(
                "{} is not a {} battle: take the bot off the {} ladder. Playing default choices".format(
                    battle_tag, FoulPlayConfig.pokemon_format, arena_battle.ladder
                )
            )
            await play_default_choices(client, battle_tag)
        elif seen_before or arena_battle.in_progress:
            logger.warning(
                "{} was interrupted: finishing it with default choices".format(
                    battle_tag
                )
            )
            await play_default_choices(client, battle_tag)
        else:
            winner = await pokemon_battle(
                client, FoulPlayConfig.pokemon_format, self.team_dict
            )
            self.record_result(winner)

        self.current_battle_tag = None
        self.after_battle()

    def record_result(self, winner: str | None):
        if winner is None:
            self.ties += 1
            result = "Tied"
        elif winner == FoulPlayConfig.username:
            self.wins += 1
            result = "Won"
        else:
            self.losses += 1
            result = "Lost"
        logger.info("{} with team: {}".format(result, self.team_file_name))
        logger.info("W: {}\tL: {}\tT: {}".format(self.wins, self.losses, self.ties))

    async def play_connection(self):
        """Log in and play until the connection closes"""
        client = await ArenaWebsocketClient.create(
            FoulPlayConfig.username,
            FoulPlayConfig.password,
            FoulPlayConfig.websocket_uri,
        )
        try:
            FoulPlayConfig.user_id = await client.login()
            await self.send_team(client)
            while True:
                await self.play_battle(client)
                self.pick_team()
                await self.send_team(client)
        finally:
            await client.close()

    async def run(self):
        self.pick_team()
        while True:
            delay = RECONNECT_SECONDS
            try:
                await self.play_connection()
            except websockets.ConnectionClosed as e:
                if e.rcvd is not None and e.rcvd.code == LOGGED_IN_ELSEWHERE:
                    logger.error("Another process logged in as this bot: exiting")
                    return
                logger.warning("Disconnected: {}".format(e))
            except LoginDeferred as e:
                delay = LOGIN_DEFERRED_SECONDS
                logger.warning("Login deferred: {}".format(e))
            except (OSError, TimeoutError, websockets.InvalidHandshake) as e:
                logger.warning("Could not connect: {!r}".format(e))

            logger.info("Reconnecting in {} seconds".format(delay))
            await asyncio.sleep(delay)


async def run_arena(after_battle: Callable[[], None]):
    await ArenaRunner(after_battle).run()
