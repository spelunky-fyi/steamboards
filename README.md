# steamboards

Tools for pulling leaderboard data from steamworks for Spelunky HD.

A small TCP service (port 16000) that answers `INFO <date>` and `FETCH <date>`
requests (e.g. `INFO 06/30/2026`) with leaderboard metadata / entries for the
Spelunky HD daily challenge, for consumption by mossranking.

## Authentication

Steam disabled the old username/password login that this service used to rely
on (`steam`/`steamctl` return `InvalidPassword` even with a correct password).
The service now logs in with a **SteamClient-scoped new-auth refresh token**.

### Generating a token

You need an account with the Steam Guard mobile authenticator (you'll approve
the login on your phone).

```bash
python -m venv .venv-token
.venv-token/bin/pip install -r requirements-token.txt
.venv-token/bin/python scripts/get_steam_token.py
```

Enter your username/password, then **approve the prompt in the Steam mobile
app**. It writes `steam_token.txt` (`username\nrefresh_token`, chmod 600).

### Supplying the token to the service

Either (pick one):

- **Bake it into the image (matches the existing deploy).** Put the two values
  in `steamboards.env` (copied into the image at build time):

  ```
  STEAM_USERNAME=youraccount
  STEAM_REFRESH_TOKEN=<the token from steam_token.txt line 2>
  ```

- **Mount the token file** (avoids rebuilding to rotate). Set
  `STEAM_TOKEN_FILE` and bind-mount `steam_token.txt` to that path, e.g. add to
  the `docker run` line: `-v /path/to/steam_token.txt:/steamboards/steam_token.txt:ro`.

The refresh token is long-lived (~200 days). When it expires the service logs
that login failed; re-run `scripts/get_steam_token.py` and redeploy.

## Deploy

```bash
./deploy.sh   # git pull, docker build, systemctl restart
```
