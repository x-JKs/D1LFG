"""Xbox mobile sign-in and session management."""

import base64
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
import win32crypt
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils

CLIENT_ID = "000000004c12ae6f"
SCOPE = "service::user.auth.xboxlive.com::MBI_SSL"
IS_NORMAL_BUILD = (
    getattr(sys, "frozen", False)
    and Path(sys.executable).name.lower() == "destinyxboxlfg.exe"
)
PORTABLE_ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
DATA_DIR = (
    Path(os.environ["LOCALAPPDATA"]) / "DestinyXboxLFG"
    if IS_NORMAL_BUILD
    else PORTABLE_ROOT / "settings"
)
DATA_FILE = DATA_DIR / "mobile-login.dat"


def _iso_expiry(value, default_seconds=3600):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return time.time() + default_seconds


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class XboxAuth:
    def __init__(self):
        self.state = self._load()

    def _load(self):
        try:
            raw = win32crypt.CryptUnprotectData(
                DATA_FILE.read_bytes(), None, None, None, 0
            )[1]
            return json.loads(raw)
        except Exception:
            return {}

    def _save(self):
        DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(self.state, separators=(",", ":")).encode()
        DATA_FILE.write_bytes(
            win32crypt.CryptProtectData(raw, None, None, None, None, 0)
        )

    def sign_out(self):
        self.state = {}
        DATA_FILE.unlink(missing_ok=True)

    def _key(self):
        if "private_key" in self.state:
            n = int(self.state["private_key"], 16)
            return ec.derive_private_key(n, ec.SECP256R1())
        key = ec.generate_private_key(ec.SECP256R1())
        self.state["private_key"] = format(key.private_numbers().private_value, "064x")
        self._save()
        return key

    def _jwk(self, key):
        p = key.public_key().public_numbers()
        return {
            "kty": "EC",
            "crv": "P-256",
            "alg": "ES256",
            "use": "sig",
            "x": _b64url(p.x.to_bytes(32, "big")),
            "y": _b64url(p.y.to_bytes(32, "big")),
        }

    def _signature(self, key, url, body):
        timestamp = (int(time.time()) + 11644473600) * 10000000
        path = httpx.URL(url).path
        payload = (1).to_bytes(4, "big") + b"\0" + timestamp.to_bytes(8, "big") + b"\0"
        for part in ("POST", path, "", body):
            payload += part.encode() + b"\0"
        der = key.sign(payload, ec.ECDSA(hashes.SHA256()))
        r, s = utils.decode_dss_signature(der)
        raw = (
            (1).to_bytes(4, "big")
            + timestamp.to_bytes(8, "big")
            + r.to_bytes(32, "big")
            + s.to_bytes(32, "big")
        )
        return base64.b64encode(raw).decode()

    async def _signed_post(self, client, url, payload, device=False):
        key = self._key()
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        headers = {
            "Content-Type": "application/json",
            "Signature": self._signature(key, url, body),
        }
        if device:
            headers["x-xbl-contract-version"] = "1"
        response = await client.post(url, content=body.encode(), headers=headers)
        if response.is_error:
            raise RuntimeError(
                f"Xbox sign-in failed ({response.status_code}): {response.text[:250]}"
            )
        return response.json()

    async def start_login(self, client):
        response = await client.post(
            "https://login.live.com/oauth20_connect.srf",
            data={
                "client_id": CLIENT_ID,
                "scope": SCOPE,
                "response_type": "device_code",
            },
        )
        response.raise_for_status()
        return response.json()

    async def finish_login(self, client, code_info, on_wait=None):
        deadline = time.time() + int(code_info.get("expires_in", 900))
        interval = max(5, int(code_info.get("interval", 5)))
        while time.time() < deadline:
            await __import__("asyncio").sleep(interval)
            response = await client.post(
                "https://login.live.com/oauth20_token.srf",
                data={
                    "client_id": CLIENT_ID,
                    "device_code": code_info["device_code"],
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                },
            )
            data = response.json()
            if "access_token" in data:
                self.state.update(
                    msa_access=data["access_token"],
                    msa_refresh=data["refresh_token"],
                    msa_exp=time.time() + data.get("expires_in", 3600),
                )
                self._save()
                return await self.header(client)
            error = data.get("error", "")
            if error == "slow_down":
                interval += 5
            elif error not in ("authorization_pending", "slow_down"):
                raise RuntimeError(
                    f"Microsoft sign-in failed: {error or response.status_code}"
                )
            if on_wait:
                on_wait()
        raise RuntimeError("Sign-in code expired. Try again.")

    async def _refresh_msa(self, client):
        if self.state.get("msa_exp", 0) > time.time() + 120:
            return
        refresh = self.state.get("msa_refresh")
        if not refresh:
            raise RuntimeError("Sign-in required")
        response = await client.post(
            "https://login.live.com/oauth20_token.srf",
            data={
                "client_id": CLIENT_ID,
                "scope": SCOPE,
                "grant_type": "refresh_token",
                "refresh_token": refresh,
            },
        )
        response.raise_for_status()
        data = response.json()
        self.state.update(
            msa_access=data["access_token"],
            msa_refresh=data.get("refresh_token", refresh),
            msa_exp=time.time() + data.get("expires_in", 3600),
        )
        self._save()

    async def header(self, client):
        await self._refresh_msa(client)
        if self.state.get("xsts_exp", 0) > time.time() + 300:
            return (
                self.state["xsts_header"],
                self.state.get("gamertag", ""),
                self.state.get("xuid", ""),
            )
        if self.state.get("device_exp", 0) <= time.time() + 3600:
            key = self._key()
            payload = {
                "Properties": {
                    "AuthMethod": "ProofOfPossession",
                    "Id": "{" + str(uuid.uuid4()) + "}",
                    "DeviceType": "iOS",
                    "SerialNumber": "{" + str(uuid.uuid4()) + "}",
                    "Version": "15.6.1",
                    "ProofKey": self._jwk(key),
                },
                "RelyingParty": "http://auth.xboxlive.com",
                "TokenType": "JWT",
            }
            data = await self._signed_post(
                client,
                "https://device.auth.xboxlive.com/device/authenticate",
                payload,
                True,
            )
            self.state.update(
                device_token=data["Token"],
                device_exp=_iso_expiry(data.get("NotAfter"), 86400),
            )
            self._save()
        payload = {
            "AccessToken": "t=" + self.state["msa_access"],
            "AppId": CLIENT_ID,
            "DeviceToken": self.state["device_token"],
            "Sandbox": "RETAIL",
            "UseModernGamertag": True,
            "SiteName": "user.auth.xboxlive.com",
            "RelyingParty": "http://xboxlive.com",
            "ProofKey": self._jwk(self._key()),
        }
        data = await self._signed_post(
            client, "https://sisu.xboxlive.com/authorize", payload
        )
        auth = data["AuthorizationToken"]
        user = auth["DisplayClaims"]["xui"][0]
        self.state.update(
            xsts_header=f"XBL3.0 x={user['uhs']};{auth['Token']}",
            xsts_exp=_iso_expiry(auth.get("NotAfter")),
            gamertag=user.get("mgt") or user.get("gtg") or "",
            xuid=user.get("xid", ""),
        )
        self._save()
        return self.state["xsts_header"], self.state["gamertag"], self.state["xuid"]
