"""Keep an Xbox real-time connection alive for LFG join requests."""

import asyncio
import json
import threading

import httpx
import websockets


class RealTimeConnection:
    def __init__(self, auth):
        self.auth = auth
        self.ready = threading.Event()
        self.connection_id = None
        self.thread = None
        self.stopping = False
        self.loop = None
        self.socket = None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stopping = False
        self.thread = threading.Thread(
            target=lambda: asyncio.run(self._loop()), daemon=True
        )
        self.thread.start()

    async def _loop(self):
        self.loop = asyncio.get_running_loop()
        while not self.stopping:
            try:
                async with httpx.AsyncClient(timeout=25) as client:
                    header, _, _ = await self.auth.header(client)
                async with websockets.connect(
                    "wss://rta.xboxlive.com/connect",
                    additional_headers={"Authorization": header},
                    subprotocols=["rta.xboxlive.com.V2"],
                    open_timeout=12,
                ) as socket:
                    self.socket = socket
                    await socket.send(
                        json.dumps(
                            [1, 1, "https://sessiondirectory.xboxlive.com/connections/"]
                        )
                    )
                    async for raw in socket:
                        message = json.loads(raw)
                        if (
                            len(message) > 4
                            and message[0] == 1
                            and message[1] == 1
                            and message[2] == 0
                        ):
                            self.connection_id = message[4].get("ConnectionId")
                            if self.connection_id:
                                self.ready.set()
            except Exception:
                pass
            self.socket = None
            self.connection_id = None
            self.ready.clear()
            if not self.stopping:
                await asyncio.sleep(3)

    def stop(self):
        self.stopping = True
        self.connection_id = None
        self.ready.clear()
        if self.loop and self.socket:
            self.loop.call_soon_threadsafe(
                lambda: asyncio.create_task(self.socket.close())
            )
