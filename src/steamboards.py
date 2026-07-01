import logging
import os
import struct

import steam.client as _steam_client
from dotenv import load_dotenv
from gevent.server import StreamServer
from steam.client import SteamClient
from steam.enums import EResult

load_dotenv("steamboards.env")

# setup logging
logging.basicConfig(format="%(asctime)s | %(message)s", level=logging.INFO)
LOG = logging.getLogger()

# ValvePython/steam's password login no longer works against Steam's current
# auth (returns InvalidPassword even with a correct password). Instead we log
# in with a SteamClient-scoped new-auth refresh token, generated out-of-band by
# scripts/get_steam_token.py. See the project memory "steam-auth-solution".
USERNAME = os.environ.get("STEAM_USERNAME")
REFRESH_TOKEN = os.environ.get("STEAM_REFRESH_TOKEN")
# The token grab script writes "<username>\n<refresh_token>\n" to this file.
TOKEN_FILE = os.environ.get("STEAM_TOKEN_FILE", "steam_token.txt")
if not (USERNAME and REFRESH_TOKEN) and os.path.exists(TOKEN_FILE):
    with open(TOKEN_FILE) as _fh:
        USERNAME = _fh.readline().strip()
        REFRESH_TOKEN = _fh.readline().strip()
if not (USERNAME and REFRESH_TOKEN):
    raise SystemExit(
        "Missing Steam credentials: set STEAM_USERNAME + STEAM_REFRESH_TOKEN "
        "(or provide %s). Generate a token with scripts/get_steam_token.py." % TOKEN_FILE
    )

APP_ID = 239350
LEADERBOARD_FORMAT_STR = "{} DAILY"

# Helpers pulled from the client module namespace so we mirror SteamClient.login
# exactly (it references these unqualified).
MsgProto = _steam_client.MsgProto
EMsg = _steam_client.EMsg
SteamID = _steam_client.SteamID
EOSType = _steam_client.EOSType
ip4_to_int = _steam_client.ip4_to_int
sha1_hash = _steam_client.sha1_hash

client = SteamClient()
# Set True on clean shutdown so handle_disconnect() skips reconnecting.
client._steamboards_shutdown = False


def send_token_logon():
    """Send a ClientLogon carrying the new-auth access token. This is a copy of
    SteamClient.login() that injects ``access_token`` instead of a password.
    Fire-and-forget: the result arrives via the ``logged_on`` / ``error``
    events (same as the library's own relogin flow)."""
    message = MsgProto(EMsg.ClientLogon)
    message.header.steamid = SteamID(type="Individual", universe="Public")
    message.body.protocol_version = 65580
    message.body.client_package_version = 1561159470
    message.body.client_os_type = EOSType.Windows10
    message.body.client_language = "english"
    message.body.should_remember_password = True
    message.body.supports_rate_limit_response = True
    message.body.chat_mode = client.chat_mode
    message.body.obfuscated_private_ip.v4 = (
        ip4_to_int(client.connection.local_address) ^ 0xF00DBAAD
    )
    message.body.account_name = USERNAME
    message.body.access_token = REFRESH_TOKEN

    sentry = client.get_sentry(USERNAME)
    if sentry is None:
        message.body.eresult_sentryfile = EResult.FileNotFound
    else:
        message.body.eresult_sentryfile = EResult.OK
        message.body.sha_sentryfile = sha1_hash(sentry)

    client.username = USERNAME
    client.send(message)


@client.on("error")
def handle_error(result):
    LOG.info("Logon result: %s", repr(result))


@client.on("channel_secured")
def send_login():
    # Fired on the initial connection and on every reconnect. Re-issue the
    # token logon each time (there is no login_key with token auth).
    send_token_logon()


@client.on("connected")
def handle_connected():
    LOG.info("Connected to %s", client.current_server_addr)


@client.on("reconnect")
def handle_reconnect(delay):
    LOG.info("Reconnect in %ds...", delay)


@client.on("disconnected")
def handle_disconnect():
    LOG.info("Disconnected.")

    if not client._steamboards_shutdown:
        LOG.info("Reconnecting...")
        # Triggers a reconnect -> channel_secured -> send_login() re-login.
        client.reconnect(maxdelay=30)


@client.on("logged_on")
def handle_after_logon():
    LOG.info("Logged on as: %s", client.user.name)


class RequestHandler:
    VALID_COMMANDS = set([b"FETCH", b"INFO"])

    def __init__(self, steam_client):
        self.steam_client = steam_client

    def handle_info(self, daily, socket):

        LOG.info("Received INFO for %s", daily)
        leaderboard = self.steam_client.get_leaderboard(
            APP_ID, LEADERBOARD_FORMAT_STR.format(daily)
        )
        if leaderboard.id == 0:
            self.handle_error("Leaderboard NOT FOUND", socket)
            return

        out = "<leaderboard>\n"
        out += f" <url>http://mossranking.com/xml/{leaderboard.id}.xml</url>\n"
        out += f" <lbid>{leaderboard.id}</lbid>\n"
        out += f" <name>{leaderboard.name}</name>\n"
        out += f" <display_name>{leaderboard.name}</display_name>\n"
        out += f" <entries>{leaderboard.entry_count}</entries>\n"
        out += " <sortmethod>2</sortmethod>\n"
        out += " <displaytype>1</displaytype>\n"
        out += "</leaderboard>\n"

        socket.sendall(out.encode("utf-8"))

    def handle_fetch(self, daily, socket):
        LOG.info("Received FETCH for %s", daily)

        leaderboard = self.steam_client.get_leaderboard(
            APP_ID, LEADERBOARD_FORMAT_STR.format(daily)
        )
        if leaderboard.id == 0:
            self.handle_error("Leaderboard NOT FOUND", socket)
            return

        out = "<response>\n"
        out += f"<appID>{APP_ID}</appID>\n"
        out += f"<leaderboardID>{leaderboard.id}</leaderboardID>\n"
        out += f"<name>{leaderboard.name}</name>\n"
        out += f"<entryStart>0</entryStart>\n"
        out += f"<entryEnd>{leaderboard.entry_count}</entryEnd>\n"
        out += f"<resultCount>{leaderboard.entry_count}</resultCount>\n"
        out += " <entries>\n"

        for entry in leaderboard:
            details = struct.unpack(b"<LL", entry.details)

            out += "  <entry>\n"
            out += f"   <steamid>{entry.steam_id_user}</steamid>\n"
            out += f"   <score>{entry.score}</score>\n"
            out += f"   <rank>{entry.global_rank}</rank>\n"
            out += "   <ugcid>-1</ugcid>\n"
            out += "   <details>{:02x}000000{:02x}000000</details>\n".format(
                details[0], details[1]
            )
            out += "  </entry>\n"

        out += " </entries>\n"
        out += "</response>\n"

        socket.sendall(out.encode("utf-8"))

    def handle_error(self, message, socket):
        out = "<response>\n"
        out += " <status>0</status>\n"
        out += f" <message>{message}</message>\n"
        out += "</response>\n"

        socket.sendall(out.encode("utf-8"))

    def __call__(self, socket, address):
        LOG.info("New connection from %s:%s" % address)

        rfileobj = socket.makefile(mode="rb")
        line = rfileobj.readline()
        if not line:
            LOG.info("client disconnected")
            rfileobj.close()
            return

        parts = line.strip().split()
        if len(parts) != 2 or parts[0] not in self.VALID_COMMANDS:
            print(parts)
            LOG.info("Invalid request")
            rfileobj.close()
            return

        cmd, daily = parts
        daily = daily.decode("utf-8")
        if cmd == b"FETCH":
            self.handle_fetch(daily, socket)
        elif cmd == b"INFO":
            self.handle_info(daily, socket)

        rfileobj.close()


if __name__ == "__main__":
    server = StreamServer(("0.0.0.0", 16000), RequestHandler(steam_client=client))
    print("Starting server on port 16000")
    server.start()

    try:
        LOG.info("Connecting to Steam...")
        client.connect()  # channel_secured -> send_login() logs in with the token

        if client.wait_event("logged_on", timeout=30) is None:
            LOG.info(
                "Failed to log in within 30s. The refresh token may be expired "
                "or invalid; regenerate it with scripts/get_steam_token.py."
            )
            raise SystemExit(1)

        client.run_forever()
    except KeyboardInterrupt:
        client._steamboards_shutdown = True
        if client.connected:
            LOG.info("Logout")
            client.logout()
            server.stop()
