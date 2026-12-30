"""Sends messages to Kick chat through Kick's official API."""
import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
import webbrowser
from urllib.parse import urlencode

from aiohttp import web

log = logging.getLogger("songbot")
PORT = 8787
REDIRECT = f"http://localhost:{PORT}/callback"
AUTH = "https://id.kick.com/oauth"
CHAT = "https://api.kick.com/public/v1/chat"


class LoginNeeded(Exception):
    pass


class KickChat:
    def __init__(self, http, client_id, client_secret, token_file):
        self.http = http
        self.app = {"client_id": client_id, "client_secret": client_secret}
        self.file = token_file
        self.token = json.loads(token_file.read_text()) if token_file.exists() else None

    async def _get_token(self, **form):
        async with self.http.post(f"{AUTH}/token", data=self.app | form) as r:
            if r.status in (400, 401):
                raise LoginNeeded(f"Kick refused the login ({r.status})")
            r.raise_for_status()
            self.token = await r.json()
        self.file.write_text(json.dumps(self.token))

    async def login(self):
        """First run only: the streamer approves the app in their browser."""
        if self.token:
            return
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        got = asyncio.get_running_loop().create_future()

        async def callback(request):
            if not secrets.compare_digest(request.query.get("state", "").encode(), state.encode()):
                return web.Response(status=400, text="Wrong login attempt.")
            if not got.done():
                got.set_result(request.query.get("code"))
            return web.Response(text="Done. You can close this tab.")

        server = web.Application()
        server.router.add_get("/callback", callback)
        runner = web.AppRunner(server, access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, os.getenv("KICK_LOGIN_HOST") or "localhost", PORT).start()
            url = f"{AUTH}/authorize?" + urlencode({
                "response_type": "code", "client_id": self.app["client_id"],
                "redirect_uri": REDIRECT, "scope": "chat:write", "state": state,
                "code_challenge": challenge, "code_challenge_method": "S256"})
            log.info("Log in to Kick with your streamer account in the browser: %s", url)
            webbrowser.open(url)
            code = await asyncio.wait_for(got, 300)
        finally:
            await runner.cleanup()
        if not code:
            raise LoginNeeded("Kick login was declined")
        await self._get_token(grant_type="authorization_code", code=code,
                              redirect_uri=REDIRECT, code_verifier=verifier)
        log.info("Kick login done")

    async def send(self, text):
        for retry in (False, True):
            async with self.http.post(
                CHAT,
                json={"type": "bot", "content": text[:500]},
                headers={"Authorization": "Bearer " + self.token["access_token"]},
            ) as r:
                if r.status != 401:
                    r.raise_for_status()
                    return
            if retry:
                break
            try:
                await self._get_token(grant_type="refresh_token",
                                      refresh_token=self.token["refresh_token"])
            except LoginNeeded:
                break
        self.file.unlink(missing_ok=True)  # next start asks for a fresh login
        raise LoginNeeded("Kick login expired, restart the bot to log in again")
