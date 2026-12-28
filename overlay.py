"""Shares the current song with the OBS overlay, read-only: /now-playing and /cover."""
import asyncio
import logging
import os
import re
from urllib.parse import quote

import aiohttp
from aiohttp import web

PORT = 8788
log = logging.getLogger("songbot")


async def fetch_cover(http, song):
    """-> (image bytes, content type), or None."""
    params = None
    if song.id.startswith("spotify:"):
        params = "https://open.spotify.com/oembed", "https://open.spotify.com/track/" + song.id[8:]
    elif m := re.search(r"youtube\.com/watch\?v=([\w-]{11})", song.url):
        url = f"https://i.ytimg.com/vi/{m[1]}/mqdefault.jpg"
    elif "soundcloud.com/" in song.url:
        params = "https://soundcloud.com/oembed", song.url
    else:
        return None
    try:
        if params:
            async with http.get(params[0], params={"format": "json", "url": params[1]}) as r:
                r.raise_for_status()
                url = (await r.json(content_type=None))["thumbnail_url"]
        async with http.get(url) as r:
            r.raise_for_status()
            if r.content_type.startswith("image/"):
                return await r.read(), r.content_type
    except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError) as e:
        log.info("No cover for %s: %r", song.title, e)
    return None


class Overlay:
    def __init__(self, bot):
        self.bot, self.song, self.cover, self.runner = bot, None, None, None

    async def start(self):
        app = web.Application()
        app.router.add_get("/now-playing", self.now_playing)
        app.router.add_get("/cover", self.get_cover)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        host = os.getenv("OVERLAY_HOST") or "127.0.0.1"
        try:
            await web.TCPSite(self.runner, host, PORT).start()
            log.info("OBS overlay data on %s port %s", host, PORT)
        except OSError as e:  # the music matters more than the overlay
            log.warning("OBS overlay is off, can't use port %s: %s", PORT, e)

    async def close(self):
        if self.runner:
            await self.runner.cleanup()
        if self.cover:
            self.cover.cancel()

    async def now_playing(self, request):
        bot, song = self.bot, self.bot.current
        playing = bool(song and bot.source and bot.vc and not bot.vc.is_paused())
        data = {"playing": playing}
        if playing:
            if song is not self.song:  # new song: fetch its cover once
                if self.cover:
                    self.cover.cancel()
                self.song = song
                self.cover = asyncio.create_task(fetch_cover(bot.http_session, song))
            # null while the cover is loading, "" when there is none
            cover = None if not self.cover.done() else "id=" + quote(song.id, safe="") if self.cover.result() else ""
            data.update(title=song.name or song.title, artist=song.artist, cover=cover,
                        positionMs=int(min(bot.position(), song.seconds) * 1000),
                        durationMs=song.seconds * 1000)
        return web.json_response(data, headers={"Access-Control-Allow-Origin": "*",
                                                "Cache-Control": "no-store"})

    async def get_cover(self, request):
        ready = self.cover and self.cover.done() and not self.cover.cancelled() and self.cover.result()
        if not ready or request.query.get("id") != self.song.id:
            raise web.HTTPNotFound()
        return web.Response(body=ready[0], content_type=ready[1],
                            headers={"Cache-Control": "no-store"})
