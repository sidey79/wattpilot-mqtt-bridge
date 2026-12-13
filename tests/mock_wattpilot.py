"""Minimal fake Wattpilot Flex (WebSocket, bcrypt login) for tests. Not the real protocol in full.

Run standalone:  WATTPILOT_PASSWORD=... python3 -m tests.mock_wattpilot [port]
Every received message type is printed to stdout (never the password or hashes).
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sys
import os

import websockets
from wattpilot_api.auth import compute_auth_response, hash_password
from wattpilot_api.models import AuthHashType

SERIAL = "91234567"
NRG = [231, 232, 230, 1, 10, 0, 0, 2300, 0, 0, 0, 2300, 1, 1, 1, 1]
FULL_STATUS = {"esk": False, "cco": 18.0, "fwv": "mock-1.0", "rssi": -60, "frc": 0, "psm": 0, "fre": True, "ftt": 0, "fte": 0, "tds": 1, "wss": "SecretSSID0", "cak": "secret-cloud-key", "car": 2, "wh": 1234.5, "eto": 56789000, "amp": 10, "alw": True, "lmo": 3, "err": 0, "nrg": NRG}


class MockWattpilot:
    def __init__(self, password: str, tick: float = 1.0) -> None:
        self.password = password
        self.tick = tick
        self.received: list[str] = []
        self.login_failures = 0
        self.set_values: dict[str, object] = {}

    async def handler(self, ws: websockets.ServerConnection) -> None:
        await ws.send(json.dumps({"type": "hello", "serial": SERIAL, "hostname": "Wattpilot_" + SERIAL,
                                  "version": "mock", "manufacturer": "fronius", "devicetype": "wattpilot_flex",
                                  "protocol": 2, "secured": True}))
        token1, token2 = secrets.token_hex(16), secrets.token_hex(16)
        await ws.send(json.dumps({"type": "authRequired", "token1": token1, "token2": token2, "hash": "bcrypt"}))
        auth = json.loads(await ws.recv())
        self.received.append(auth.get("type", "?"))
        hashed = hash_password(self.password, SERIAL, AuthHashType.BCRYPT)
        expected = compute_auth_response(token1, token2, auth.get("token3", ""), hashed)
        if auth.get("hash") != expected:
            self.login_failures += 1
            await ws.send(json.dumps({"type": "authError", "message": "Wrong password"}))
            return
        await ws.send(json.dumps({"type": "authSuccess"}))
        await ws.send(json.dumps({"type": "fullStatus", "partial": False, "status": FULL_STATUS}))
        ticker = asyncio.create_task(self._deltas(ws))
        try:
            async for raw in ws:
                msg = json.loads(raw)
                self.received.append(msg.get("type", "?"))
                if msg.get("type") == "securedMsg":
                    await self._set_value(ws, msg)
        finally:
            ticker.cancel()

    async def _set_value(self, ws: websockets.ServerConnection, msg: dict) -> None:
        inner = json.loads(msg["data"])
        if inner.get("type") != "setValue":
            return
        self.set_values[inner["key"]] = inner["value"]
        print(f"setValue {inner['key']}={inner['value']}", flush=True)
        await ws.send(json.dumps({"type": "response", "requestId": msg["requestId"], "success": True,
                                  "status": {inner["key"]: inner["value"]}}))

    async def _deltas(self, ws: websockets.ServerConnection) -> None:
        power = 2300
        while True:
            await asyncio.sleep(self.tick)
            power += 100
            nrg = list(NRG)
            nrg[11] = power
            status = {"nrg": nrg, "wss": f"SecretSSID{power}"}
            await ws.send(json.dumps({"type": "deltaStatus", "status": status}))

    async def serve(self, port: int, host: str = "0.0.0.0"):
        return await websockets.serve(self.handler, host, port)


async def _main(port: int) -> None:
    mock = MockWattpilot(os.environ["WATTPILOT_PASSWORD"])
    server = await mock.serve(port)
    print(f"mock wattpilot on :{port}", flush=True)
    last = 0
    while True:
        await asyncio.sleep(1)
        for t in mock.received[last:]:
            print("received:", t, flush=True)
        last = len(mock.received)
        server  # keep reference


if __name__ == "__main__":
    asyncio.run(_main(int(sys.argv[1]) if len(sys.argv) > 1 else 8080))
