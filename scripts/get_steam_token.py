"""Generate a SteamClient-scoped new-auth refresh token for steamboards.

ValvePython/steam's password login no longer works against Steam's current
auth. steamboards instead logs in with a refresh token produced here. Run this
once (and again whenever the token expires, ~200 days) to (re)generate it.

Requirements (NOT needed by the service itself):
    pip install -r requirements-token.txt

Usage:
    python scripts/get_steam_token.py

It prompts for your username/password, you approve the login prompt in the
Steam mobile app, and it writes "<username>\\n<refresh_token>\\n" to
steam_token.txt (chmod 600) in the current directory. Point the service at that
file via STEAM_TOKEN_FILE, or copy the two values into STEAM_USERNAME /
STEAM_REFRESH_TOKEN.

Why SteamClient scope: the token must be requested with
platform_type=SteamClient (+ website_id="Client"). A WebBrowser-scoped token is
rejected by the CM ClientLogon with InvalidPassword.
"""
import asyncio
import base64
import getpass
import os

from aiohttp import FormData
from pysteamauth.auth import Steam
from pysteamauth.pb2.enums_pb2 import ESessionPersistence
from pysteamauth.pb2.steammessages_auth.steamclient_pb2 import (
    CAuthentication_BeginAuthSessionViaCredentials_Request as BeginReq,
    CAuthentication_BeginAuthSessionViaCredentials_Response as BeginResp,
    EAuthTokenPlatformType,
)

GUARD_EMAIL_CODE = 1
GUARD_DEVICE_CODE = 2
GUARD_DEVICE_CONFIRMATION = 3

TOKEN_PATH = os.path.join(os.getcwd(), "steam_token.txt")


async def _begin_steamclient(self, encrypted_password, rsa_timestamp):
    """Request a SteamClient-platform session (client-scoped refresh token)."""
    message = BeginReq(
        account_name=self._login,
        encrypted_password=encrypted_password,
        encryption_timestamp=rsa_timestamp,
        remember_login=True,
        platform_type=EAuthTokenPlatformType.k_EAuthTokenPlatformType_SteamClient,
        website_id="Client",
        persistence=ESessionPersistence.k_ESessionPersistence_Persistent,
        device_friendly_name="steamboards",
    )
    response = await self._requests.bytes(
        method="POST",
        url="https://api.steampowered.com/IAuthenticationService/BeginAuthSessionViaCredentials/v1",
        data=FormData(fields=[
            ("input_protobuf_encoded", str(base64.b64encode(message.SerializeToString()), "utf8")),
        ]),
    )
    return BeginResp.FromString(response)


# pysteamauth defaults to WebBrowser; override to get a client-scoped token.
Steam._begin_auth_session = _begin_steamclient


async def main():
    login = input("Steam username: ").strip()
    password = getpass.getpass("Steam password: ")

    # Dummy shared_secret so the .shared_secret property doesn't raise; unused
    # because we authenticate via device confirmation, not a generated code.
    steam = Steam(login=login, password=password, shared_secret="ZHVtbXlkdW1teWR1bW15ZHVt")

    keys = await steam._getrsakey()
    encrypted_password = steam._encrypt_password(keys)
    auth = await steam._begin_auth_session(
        encrypted_password=encrypted_password, rsa_timestamp=keys.timestamp,
    )

    types = [c.confirmation_type for c in auth.allowed_confirmations]
    if GUARD_DEVICE_CONFIRMATION in types:
        print("\n>>> APPROVE the login prompt in your Steam mobile app. Waiting...")
    elif GUARD_DEVICE_CODE in types or GUARD_EMAIL_CODE in types:
        code_type = GUARD_DEVICE_CODE if GUARD_DEVICE_CODE in types else GUARD_EMAIL_CODE
        code = input("Enter the Steam Guard code: ").strip()
        await steam._update_auth_session(
            client_id=auth.client_id, steamid=auth.steamid, code=code, code_type=code_type,
        )
    else:
        print("Unexpected confirmation types %r; aborting." % types)
        return 1

    refresh_token = ""
    for attempt in range(60):  # ~3 minutes
        try:
            session = await steam._poll_auth_session_status(
                client_id=auth.client_id, request_id=auth.request_id,
            )
        except Exception as exc:  # noqa: BLE001
            print("  poll error (continuing):", repr(exc))
            await asyncio.sleep(3)
            continue
        if session.refresh_token:
            refresh_token = session.refresh_token
            break
        print(f"  ...waiting for approval ({attempt})")
        await asyncio.sleep(3)

    if not refresh_token:
        print("\nTimed out waiting for approval; no token written.")
        return 1

    with open(TOKEN_PATH, "w") as fh:
        fh.write(f"{login}\n{refresh_token}\n")
    os.chmod(TOKEN_PATH, 0o600)
    print(f"\nWrote {TOKEN_PATH} (username + refresh token).")
    print("Deploy it to the service via STEAM_TOKEN_FILE, then restart steamboards.")
    return 0


raise SystemExit(asyncio.run(main()))
