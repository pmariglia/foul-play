"""
run.py for a local Showdown server started with `--no-security`: logs in by name, without
the public login server (which run.py's login asks for an assertion)

    venv/bin/python run_local.py --websocket-uri ws://localhost:8000/showdown/websocket ...
"""

import asyncio
import logging
import traceback

from fp.main import run_foul_play
from fp.websocket_client import PSWebsocketClient

logger = logging.getLogger(__name__)


async def local_login(self):
    if not self.address.startswith(("ws://localhost", "ws://127.0.0.1")):
        raise RuntimeError("run_local.py only logs in to a local server")
    await self.get_id_and_challstr()
    await self.send_message("", ["/trn " + self.username + ",0,"])
    await asyncio.sleep(1)
    logger.info("Logged in to the local server as {}".format(self.username))
    return self.username


PSWebsocketClient.login = local_login

if __name__ == "__main__":
    try:
        asyncio.run(run_foul_play())
    except Exception:
        logger.error(traceback.format_exc())
        raise
