import asyncio
import json
import sys

import pytest
import websockets

from fp import arena
from fp.arena import (
    ArenaRunner,
    ArenaWebsocketClient,
    LoginDeferred,
    opening_is_in_progress,
    split_opening,
)
from fp.config import BotModes, FoulPlayConfig, SaveReplay, _FoulPlayConfig
from fp.websocket_client import LoginError

TAG = "battle-gen9randombattle-1"
OPENING = """>{}
|init|battle
|t:|1
|gametype|singles
|player|p1|My Bot||
|player|p2|Other Bot||
|gen|9
|tier|[Gen 9] Random Battle
|
|t:|1
|start
|switch|p1a: Caterpie|Caterpie, L100, M|100/100
|switch|p2a: Weedle|Weedle, L100, M|100/100
|turn|1""".format(TAG)
PREVIEW = """>battle-gen9ou-1
|init|battle
|player|p1|My Bot||
|player|p2|Other Bot||
|clearpoke
|poke|p1|Caterpie, M|
|poke|p2|Weedle, M|
|teampreview"""


class FakeWebsocket:
    def __init__(self, messages=()):
        self.messages = list(messages)
        self.sent = []

    async def recv(self):
        return self.messages.pop(0)

    async def send(self, message):
        self.sent.append(message)


def make_client(messages=()):
    client = ArenaWebsocketClient()
    client.username = "My Bot"
    client.password = "pka_secret"
    client.websocket = FakeWebsocket(messages)
    return client


@pytest.fixture(autouse=True)
def config(monkeypatch):
    for name, value in {
        "username": "My Bot",
        "password": "pka_secret",
        "pokemon_format": "gen9randombattle",
        "team_list": None,
        "team_name": "gen9/ou/example",
        "log_to_file": False,
        "save_replay": SaveReplay.never,
        "user_id": None,
    }.items():
        monkeypatch.setattr(FoulPlayConfig, name, value, raising=False)


class TestLogin:
    def test_logs_in_with_token_without_logging_it(self, caplog):
        caplog.set_level("DEBUG")
        client = make_client(
            [
                "|updateuser| Guest 1|0|1|{}",
                "|challstr|4|abc",
                "|updateuser| My Bot|1|1|{}",
            ]
        )
        assert "My Bot" == asyncio.run(client.login())
        assert ["|/trn My Bot,0,pka_secret"] == client.websocket.sent
        assert "pka_secret" not in caplog.text

    @pytest.mark.parametrize(
        "reason, error",
        [
            ("Unknown bot name or invalid token.", LoginError),
            ("Too many login attempts. Try again in a minute.", LoginDeferred),
        ],
    )
    def test_refused_login(self, reason, error):
        client = make_client(["|challstr|4|abc", "|nametaken|My Bot|" + reason])
        with pytest.raises(error):
            asyncio.run(client.login())


class TestSendMessage:
    @pytest.mark.parametrize(
        "message_list, expected",
        [
            (["/switch 3", "7"], ["room|/choose switch 3|7"]),
            (["/team 2134|7"], ["room|/choose team 2134|7"]),
            (["/choose move tackle", "7"], ["room|/choose move tackle|7"]),
            (["hf"], []),
            (["/timer on"], []),
        ],
    )
    def test_translates_commands(self, message_list, expected):
        client = make_client()
        asyncio.run(client.send_message("room", message_list))
        assert expected == client.websocket.sent


class TestOpening:
    @pytest.mark.parametrize(
        "opening, expected",
        [
            (OPENING, False),
            (OPENING + "\n|\n|t:|2", False),
            (OPENING + "\n|\n|t:|2\n|move|p2a: Weedle|Tackle|p1a: Caterpie", True),
            (OPENING + "\n|upkeep\n|turn|2", True),
            (PREVIEW, False),
            (PREVIEW + "\n|start\n|turn|1", True),
        ],
    )
    def test_in_progress(self, opening, expected):
        assert expected == opening_is_in_progress(opening.split("\n"))

    def test_split_adds_the_title_and_keeps_the_rest(self):
        title, rest = split_opening(OPENING)
        assert ">{}\n|init|battle\n|title|My Bot vs. Other Bot".format(TAG) == title
        assert OPENING.replace("|init|battle\n", "") == rest

    def test_startup_code_reads_side_and_opponent(self):
        client = make_client(["|updatesearch|{}", OPENING])
        runner = ArenaRunner(lambda: None)

        async def start():
            found = await client.wait_for_battle()
            return found, await runner.mode.start_battle_common(
                client, "gen9randombattle"
            )

        found, (battle, msg) = asyncio.run(start())
        assert (TAG, False) == (found.battle_tag, found.in_progress)
        assert "p1" == battle.user.name
        assert "Other Bot" == battle.opponent.account_name
        assert "|start" in msg


def request(rqid, **kwargs):
    return ">{}\n|request|{}".format(
        TAG, json.dumps({"rqid": rqid, "side": {"id": "p1", "pokemon": []}, **kwargs})
    )


class TestRunner:
    def play(self, messages, monkeypatch, current_battle_tag=None):
        played = []

        async def pokemon_battle(client, pokemon_format, team_dict):
            played.append(pokemon_format)
            return "My Bot"

        monkeypatch.setattr(arena, "pokemon_battle", pokemon_battle)
        runner = ArenaRunner(lambda: played.append("checked"))
        runner.current_battle_tag = current_battle_tag
        client = make_client(messages)
        asyncio.run(runner.play_battle(client))
        return runner, played, client.websocket.sent

    def test_plays_new_battle(self, monkeypatch):
        runner, played, sent = self.play([OPENING], monkeypatch)
        assert ["gen9randombattle", "checked"] == played
        assert (1, 0, 0) == (runner.wins, runner.losses, runner.ties)
        assert runner.current_battle_tag is None

    @pytest.mark.parametrize(
        "opening, tag",
        [
            (OPENING + "\n|turn|2", None),
            (OPENING, TAG),
            (OPENING.replace("gen9randombattle", "gen3ou"), None),
        ],
    )
    def test_default_choices_when_it_cannot_play(self, opening, tag, monkeypatch):
        messages = [opening, request(5), request(6, wait=True), request(7)]
        messages.append(">{}\n|win|Other Bot".format(TAG))
        room = opening.split("\n")[0][1:]
        messages = [m.replace(TAG, room) for m in messages]
        _, played, sent = self.play(messages, monkeypatch, tag)
        assert ["checked"] == played
        assert [room + "|/choose default|5", room + "|/choose default|7"] == sent

    def test_no_team_is_sent_for_random_battles(self):
        runner = ArenaRunner(lambda: None)
        client = make_client()
        runner.pick_team()
        asyncio.run(runner.send_team(client))
        assert [] == client.websocket.sent

    def test_reconnects_with_the_same_team_and_exits_on_4001(self, monkeypatch):
        monkeypatch.setattr(FoulPlayConfig, "pokemon_format", "gen9ou")
        monkeypatch.setattr(arena, "RECONNECT_SECONDS", 0)
        teams = []

        async def handler(ws):
            await ws.send("|challstr|4|abc")
            assert "|/trn My Bot,0,pka_secret" == await ws.recv()
            await ws.send("|updateuser| My Bot|1|1|{}")
            teams.append(await ws.recv())
            await ws.close(1001 if len(teams) == 1 else 4001)

        async def main():
            async with websockets.serve(handler, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                monkeypatch.setattr(
                    FoulPlayConfig,
                    "websocket_uri",
                    "ws://127.0.0.1:{}".format(port),
                    raising=False,
                )
                await asyncio.wait_for(ArenaRunner(lambda: None).run(), 10)

        asyncio.run(main())
        assert 2 == len(teams)
        assert teams[0] == teams[1]
        assert teams[0].startswith("|/utm ")


class TestConfig:
    def configure(self, monkeypatch, *args):
        monkeypatch.setattr(sys, "argv", ["run.py", *args])
        config = _FoulPlayConfig()
        config.configure()
        return config

    def test_arena_reads_credentials_from_environment(self, monkeypatch):
        monkeypatch.setenv("ARENA_BOT_NAME", "My Bot")
        monkeypatch.setenv("ARENA_BOT_TOKEN", "pka_secret")
        config = self.configure(
            monkeypatch, "--bot-mode", "arena", "--pokemon-format", "gen9ou"
        )
        assert BotModes.arena == config.bot_mode
        assert "wss://pkmn.bot/showdown/websocket" == config.websocket_uri
        assert ("My Bot", "pka_secret") == (config.username, config.password)

    @pytest.mark.parametrize("mode", ["arena", "search_ladder"])
    def test_missing_credentials(self, mode, monkeypatch):
        monkeypatch.delenv("ARENA_BOT_NAME", raising=False)
        monkeypatch.delenv("ARENA_BOT_TOKEN", raising=False)
        with pytest.raises(SystemExit):
            self.configure(
                monkeypatch, "--bot-mode", mode, "--pokemon-format", "gen9ou"
            )
