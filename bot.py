"""Kick chat song requests -> Discord voice channel."""
import asyncio
import contextvars
import hashlib
import heapq
import itertools
import json
import logging
import os
import random
import re
import shutil
import struct
import sys
import tempfile
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import getproxies

import aiohttp
import discord
from discord import app_commands

import autoplay
from kick_chat import KickChat, LoginNeeded
from overlay import Overlay
from panel import FILTERS, LOOP_NAMES, Panel, SettingsView, load_icons

# Defaults. Mods change these while the bot runs, with /settings; see SETTINGS below.
MAX_MINUTES = 10
MAX_PER_USER = 2
MAX_QUEUE = 50
VOTES_TO_SKIP = 3  # Kick chat; in Discord it is half of the listeners
VIEWER_PLAYLIST_SONGS = 5  # Kick viewers; mods and Discord can add whole playlists
LEAVE_MINUTES = 10
PROGRESS_SECONDS = 5  # Discord limits message edits, so not below 3
# name of the value above -> (label, explanation, lowest, highest)
SETTINGS = {
    "MAX_PER_USER": ("Songs per person", "Waiting songs one person can have", 1, 50),
    "MAX_QUEUE": ("Queue length", "Most songs waiting at once", 1, 200),
    "MAX_MINUTES": ("Song length", "Longest song allowed, in minutes", 1, 60),
    "VIEWER_PLAYLIST_SONGS": ("Playlist songs for viewers", "Songs a Kick viewer can add from one playlist", 1, 200),
    "VOTES_TO_SKIP": ("Kick votes to skip", "Votes needed in Kick chat to skip a song", 1, 100),
    "LEAVE_MINUTES": ("Leave when alone", "Minutes alone before leaving, 0 = never", 0, 240),
    "PROGRESS_SECONDS": ("Progress bar speed", "Seconds between progress bar moves", 3, 60),
}
LEAVE_CHECK_SECONDS = 15
UPCOMING = 3  # songs autoplay lines up
AUTOPLAY_RETRY = 120  # seconds before searching again when nothing was found
DISCORD_TAG = " (Discord)"  # marks requesters from Discord; Kick names have no spaces

log = logging.getLogger("songbot")
HERE = Path(__file__).parent
DATA = Path(os.getenv("DATA_DIR") or HERE)  # what the bot saves; the Docker image sets DATA_DIR
SAVED_FOLDER = DATA / "songs"  # songs played before, so they needn't be downloaded again
SAVED_BYTES = 10 ** 9  # 1 GB; 0 = don't save songs
HELP = ("!sr <name, link or playlist>, !song, !queue, !when, !voteskip, !remove. "
        "Mods: !skip, !clear, !sr on/off, !remove <number>, !block <name>, !unblock <name>, !blocksong")
BAD_LINK = "Use: !sr <song name, playlist, or YouTube/SoundCloud/Spotify link>"
UA = {"User-Agent": "Mozilla/5.0", "Accept": "application/json, text/html"}
YTDLP = [sys.executable, "-m", "yt_dlp", "-q", "--no-warnings", "--ignore-config",
         "--no-playlist", "--socket-timeout", "15"]
AUDIO_FORMAT = "bestaudio[acodec=opus]/bestaudio/best[height<=360]/best"


class Rejected(Exception):
    """Song can't be played; the message says why."""


@dataclass
class Song:
    id: str
    title: str
    seconds: int
    url: str
    opus: bool
    user: str
    name: str = ""
    artist: str = ""
    fetched: float = field(default_factory=time.monotonic)
    stream_url: str = ""
    stream_opus: bool = False


class Source(discord.FFmpegOpusAudio):
    """Counts the 20 ms frames sent, so we know how far into the song we are."""
    frames = 0
    replaced = False

    def read(self):
        self.frames += 1
        try:
            data = super().read()
        except Exception:
            if not self.replaced:
                raise
            data = b""
        # Killed in the middle of a read by reload(): silence, or the player thinks the song ended.
        return data or (discord.player.OPUS_SILENCE if self.replaced else b"")


def parse_link(link):
    """Link -> (source, id), or None if it isn't a supported song/playlist."""
    link = link.strip()
    if not link:
        return None
    if m := re.fullmatch(r"spotify:track:([A-Za-z0-9]{22})", link):
        return ("spotify", m[1])
    if m := re.fullmatch(r"spotify:playlist:([A-Za-z0-9]{22})", link):
        return ("spotify-playlist", m[1])
    link = link if "://" in link else "https://" + link
    try:
        u = urlsplit(link)
        if u.scheme.lower() not in ("http", "https"):
            return None
        host = (u.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return None
    if host in ("open.spotify.com", "play.spotify.com"):
        m = re.fullmatch(r"/(?:intl-[\w-]+/)?(?:embed/)?track/([A-Za-z0-9]{22})/?", u.path)
        if m:
            return ("spotify", m[1])
        m = re.fullmatch(r"/(?:intl-[\w-]+/)?(?:embed/)?playlist/([A-Za-z0-9]{22})/?", u.path)
        return ("spotify-playlist", m[1]) if m else None
    if host in ("spotify.link", "spoti.fi"):
        return ("spotify", f"https://{host}{u.path}") if u.path.strip("/") else None
    if host == "youtu.be":
        vid = u.path.strip("/")
    elif host in ("youtube.com", "m.youtube.com", "music.youtube.com",
                  "youtube-nocookie.com"):
        m = re.fullmatch(r"/(?:shorts|live|embed)/([^/]+)/?", u.path)
        vid = m[1] if m else parse_qs(u.query).get("v", [""])[0]
        if not vid:
            playlist_id = parse_qs(u.query).get("list", [""])[0]
            if re.fullmatch(r"[\w-]{2,100}", playlist_id, re.A):
                return ("youtube-playlist", playlist_id)
    elif host in ("soundcloud.com", "m.soundcloud.com"):
        parts = [p for p in u.path.split("/") if p]
        if len(parts) >= 3 and parts[1] in ("sets", "albums"):
            url = "https://soundcloud.com/" + "/".join(parts)
            if u.query:
                url += "?" + u.query
            return ("soundcloud-playlist", url)
        if len(parts) == 2 and parts[1] not in ("sets", "albums", "likes", "tracks",
                                                "reposts", "followers", "following",
                                                "popular-tracks", "discover", "charts"):
            return ("soundcloud", f"https://soundcloud.com/{parts[0]}/{parts[1]}")
        if len(parts) == 3 and parts[1] not in ("sets", "albums") and parts[2].startswith("s-"):
            return ("soundcloud", f"https://soundcloud.com/{parts[0]}/{parts[1]}/{parts[2]}")
        return None
    elif host in ("on.soundcloud.com", "soundcloud.app.goo.gl", "snd.sc"):
        m = re.fullmatch(r"/([A-Za-z0-9_-]+)/?", u.path)
        return ("soundcloud", f"https://{host}/{m[1]}") if m else None
    else:
        return None
    return ("youtube", vid) if re.fullmatch(r"[\w-]{11}", vid, re.A) else None


async def spotify_track(http, track_id):
    """-> (song name, [artists], seconds), using Spotify's public embed page."""
    try:
        async with http.get(f"https://open.spotify.com/embed/track/{track_id}") as r:
            r.raise_for_status()
            page = await r.text()
    except (aiohttp.ClientError, TimeoutError):
        raise Rejected("Couldn't read that Spotify track.")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    try:
        track = json.loads(m[1])["props"]["pageProps"]["state"]["data"]["entity"]
        name = track["name"]
        artists = [a["name"] for a in track["artists"] if a.get("name")]
        seconds = round((track.get("duration") or 0) / 1000)
        if name and artists:
            return name, artists, seconds
    except (TypeError, KeyError, ValueError):
        pass
    # If Spotify changes its embed data, the page title still has "Song - Artist".
    if m := re.search(r"<title[^>]*>(.*?)</title>", page, re.S):
        label = unescape(m[1]).removesuffix(" | Spotify").strip()
        name, sep, artist = label.rpartition(" - ")
        if sep and name and artist:
            return name, [artist], 0
    raise Rejected("Couldn't read that Spotify track.")


async def spotify_playlist(http, playlist_id):
    """-> (playlist name, tracks) using Spotify's public embed page."""
    try:
        async with http.get(f"https://open.spotify.com/embed/playlist/{playlist_id}") as r:
            r.raise_for_status()
            page = await r.text()
    except (aiohttp.ClientError, TimeoutError):
        raise Rejected("Couldn't read that Spotify playlist.")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    try:
        entity = json.loads(m[1])["props"]["pageProps"]["state"]["data"]["entity"]
        tracks = []
        for item in entity.get("trackList") or []:
            tid = re.fullmatch(r"spotify:track:([A-Za-z0-9]{22})", item.get("uri") or "")
            title = (item.get("title") or "").strip()
            if not tid or not title:
                continue
            subtitle = (item.get("subtitle") or "").strip()
            tracks.append({
                "kind": "spotify", "id": tid[1], "name": title,
                "artists": [subtitle] if subtitle else [],
                "seconds": round((item.get("duration") or 0) / 1000),
            })
        name = (entity.get("name") or entity.get("title") or "Spotify playlist").strip()
    except (TypeError, KeyError, ValueError):
        raise Rejected("Couldn't read that Spotify playlist.")
    if not tracks:
        raise Rejected("That Spotify playlist has no tracks.")
    return name, tracks


async def expand_spotify_link(http, link):
    """Follow an open.spotify.com / spotify.link share link to its (kind, id)."""
    try:
        async with http.get(link) as r:
            r.raise_for_status()
            final = str(r.url)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        raise Rejected("Couldn't open that Spotify link.")
    got = parse_link(final)
    if got and got[0] in ("spotify", "spotify-playlist") and not got[1].startswith("http"):
        return got
    raise Rejected("Couldn't read that Spotify link.")


async def expand_soundcloud_link(http, link):
    """Follow an on.soundcloud.com/snd.sc share link to its (kind, id)."""
    try:
        async with http.get(link) as r:
            r.raise_for_status()
            final = str(r.url)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return ("soundcloud", link)
    got = parse_link(final)
    if got and got[0] in ("soundcloud", "soundcloud-playlist"):
        return got
    return ("soundcloud", link)


async def youtube_playlist(playlist_id):
    """-> (playlist name, video entries) using yt-dlp's flat playlist listing."""
    out = await run_ytdlp(
        "--yes-playlist", "--flat-playlist", "-J",
        "--playlist-end", str(MAX_QUEUE), "--",
        f"https://www.youtube.com/playlist?list={playlist_id}", timeout=120)
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        raise Rejected("Couldn't read that YouTube playlist.")
    name = (data.get("title") or "YouTube playlist").strip()
    tracks = []
    for entry in data.get("entries") or []:
        vid = str(entry.get("id") or "")
        if re.fullmatch(r"[\w-]{11}", vid, re.A):
            tracks.append({"kind": "youtube", "id": vid,
                           "name": entry.get("title") or ""})
    if not tracks:
        raise Rejected("That YouTube playlist has no playable videos.")
    return name, tracks


async def soundcloud_playlist(url):
    """-> (playlist name, track URLs) using yt-dlp's flat playlist listing."""
    out = await run_ytdlp(
        "--yes-playlist", "--flat-playlist", "-J",
        "--playlist-end", str(MAX_QUEUE), "--", url, timeout=120)
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        raise Rejected("Couldn't read that SoundCloud playlist.")
    name = (data.get("title") or "SoundCloud playlist").strip()
    tracks = []
    for entry in data.get("entries") or []:
        link = entry.get("url") or entry.get("webpage_url")
        if link:
            tracks.append({"kind": "soundcloud", "id": link,
                           "name": entry.get("title") or ""})
    if not tracks:
        raise Rejected("That SoundCloud playlist has no playable tracks.")
    return name, tracks


async def playlist_tracks(http, kind, id_):
    if kind == "spotify-playlist":
        return await spotify_playlist(http, id_)
    if kind == "youtube-playlist":
        return await youtube_playlist(id_)
    if kind == "soundcloud-playlist":
        return await soundcloud_playlist(id_)
    raise Rejected("That kind of playlist isn't supported.")


def split_title(d):
    """Best guess of (song name, artist) for a YouTube video."""
    if d.get("track") and d.get("artists"):
        return d["track"], ", ".join(d["artists"][:3])
    title = clean_title(d["title"])
    if m := re.match(r"(.+?)\s+[-\u2013\u2014]\s+(.+)", title):
        return m[2], m[1]
    return title, re.sub(r"( - Topic|VEVO)$", "", d.get("uploader") or "")


def clean_title(title):
    """Without "(Official Video)" and the like."""
    return re.sub(r"\s*[(\[][^)\]]*\b(official|video|audio|lyrics?|remaster(ed)?|visuali[sz]er|4k|hd)\b[^)\]]*[)\]]",
                   "", title, flags=re.I).strip() or title


def ytdlp_cookies():
    """Optional cookies.txt for YouTube's "confirm you're not a bot" check."""
    path = os.getenv("YTDLP_COOKIES")
    if path:
        path = Path(path).expanduser()
        if not path.is_absolute():
            path = DATA / path
        return ["--cookies", str(path)]
    browser = os.getenv("YTDLP_COOKIES_FROM_BROWSER")
    if browser:
        return ["--cookies-from-browser", browser]
    default = DATA / "cookies.txt"
    return ["--cookies", str(default)] if default.is_file() else []


def ytdlp_js_runtimes():
    """yt-dlp only enables Deno by default; also enable Node/Bun when installed."""
    args = []
    for name in ("deno", "node", "bun"):
        path = shutil.which(name)
        if not path:
            # A normal user install of Deno/Bun is not in systemd's PATH.
            for folder in (Path.home() / ".deno" / "bin", Path.home() / ".bun" / "bin"):
                path = shutil.which(name, path=str(folder))
                if path:
                    break
        if path:
            args += ["--js-runtimes", f"{name}:{path}"]
    return args


def add_ytdlp_options(args, extra):
    args = list(args)
    separator = args.index("--") if "--" in args else len(args)
    args[separator:separator] = extra
    return args


class Turns:
    """One yt-dlp at a time, because each can take 350 MB. Lowest number goes first."""

    def __init__(self):
        self.busy = False
        self.waiting = []
        self.order = itertools.count()

    async def __aenter__(self):
        if not self.busy:
            self.busy = True
            return
        turn = asyncio.get_running_loop().create_future()
        heapq.heappush(self.waiting, (ytdlp_priority.get(), next(self.order), turn))
        try:
            await turn
        except asyncio.CancelledError:
            if not turn.cancelled():  # got the turn just before being cancelled
                await self.__aexit__()
            raise

    async def __aexit__(self, *_):
        while self.waiting:
            turn = heapq.heappop(self.waiting)[2]
            if not turn.done():
                return turn.set_result(None)
        self.busy = False


DOWNLOAD, REQUEST, PLAYLIST, AUTOPLAY = range(4)
ytdlp_priority = contextvars.ContextVar("ytdlp_priority", default=REQUEST)  # set per task
ytdlp_turns = Turns()


async def run_ytdlp_process(args, timeout):
    async with ytdlp_turns:  # the timeout starts after the wait
        return await _run_ytdlp_process(args, timeout)


async def _run_ytdlp_process(args, timeout):
    # Separate process: its memory is returned to the system after each lookup.
    p = await asyncio.create_subprocess_exec(
        *YTDLP, *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(p.communicate(), timeout)
    except BaseException as e:
        if p.returncode is None:
            p.kill()
            await p.wait()
        if isinstance(e, TimeoutError):
            raise Rejected("Looking up that song took too long, try again.")
        raise
    return p.returncode, out.decode(errors="replace").strip(), err.decode(errors="replace").strip()


BOT_CHECK_ERRORS = ("not a bot", "sign in to confirm", "login required", "cookies")
ALTERNATE_YOUTUBE_CLIENTS = "youtube:player_client=web_music,web_embedded"


async def run_ytdlp(*args, timeout=60):
    args = add_ytdlp_options(args, ytdlp_cookies() + ytdlp_js_runtimes())
    code, out, error = await run_ytdlp_process(args, timeout)
    if code and any(s in error.lower() for s in BOT_CHECK_ERRORS) and "--extractor-args" not in args:
        # The default unauthenticated YouTube clients sometimes demand a login.
        # yt-dlp's web_music/web_embedded clients usually work without cookies.
        log.info("YouTube asked to sign in; retrying with an alternate player")
        retry = add_ytdlp_options(args, ["--extractor-args", ALTERNATE_YOUTUBE_CLIENTS])
        code, out, error = await run_ytdlp_process(retry, timeout)
    if code or not out:
        log.warning("yt-dlp: %s", error[-500:])
        if any(s in error.lower() for s in BOT_CHECK_ERRORS):
            raise Rejected("YouTube is blocking the bot. Update yt-dlp, install Deno, or add YouTube cookies in .env, then try again.")
        raise Rejected("That song isn't available.")
    return out


LOOKUP_KEYS = ("id", "title", "duration", "live_status", "acodec", "track", "artists", "uploader",
               "webpage_url", "original_url", "extractor", "extractor_key")
SEARCH_KEYS = ("id", "title", "duration", "channel", "uploader", "live_status", "webpage_url", "url")
LOOKUP_SECONDS = 5 * 3600  # YouTube's audio addresses work for about 6 hours
lookups = {}  # webpage_url -> (time, yt-dlp info), so the download needn't look up again


async def ytdlp(target):
    if saved := saved_song(target):
        return saved[0]
    out = await run_ytdlp("-f", AUDIO_FORMAT, "-J", "--", target)
    try:
        full = json.loads(out)
        info = {k: full[k] for k in LOOKUP_KEYS if k in full}
        info["id"], info["title"]
    except (json.JSONDecodeError, KeyError, TypeError):
        raise Rejected("That song isn't available.")
    # Only the chosen format: the full info is some 500 KB.
    chosen = [f for f in full.get("formats") or [] if f.get("format_id") == full.get("format_id")]
    if chosen and info.get("webpage_url"):
        lookups.pop(info["webpage_url"], None)
        lookups[info["webpage_url"]] = time.monotonic(), {**info, "formats": chosen}
        if len(lookups) > 250:
            del lookups[next(iter(lookups))]
    return info


searches = {}  # (site, query, limit) -> (time, entries), so a repeated request is quick


async def search(prefix, query, limit=6):
    found, entries = searches.get((prefix, query, limit), (0, None))
    if entries and time.monotonic() - found < 24 * 3600:
        return entries
    out = await run_ytdlp("-J", "--flat-playlist", "--", f"{prefix}{limit}:{query}")
    try:
        entries = [{k: e[k] for k in SEARCH_KEYS if k in e}
                   for e in json.loads(out).get("entries") or [] if isinstance(e, dict)]
    except (json.JSONDecodeError, AttributeError):
        raise Rejected("Couldn't search YouTube for that song.")
    searches.pop((prefix, query, limit), None)
    searches[prefix, query, limit] = time.monotonic(), entries
    if len(searches) > 300:
        del searches[next(iter(searches))]
    return entries


async def youtube_search(query, limit=6):
    return await search("ytsearch", query, limit)


async def soundcloud_search(query, limit=6):
    return await search("scsearch", query, limit)


async def soundcloud_track(http, link):
    """-> (song name, artist) from SoundCloud's public oEmbed endpoint."""
    try:
        async with http.get("https://soundcloud.com/oembed",
                             params={"format": "json", "url": link}) as r:
            r.raise_for_status()
            info = await r.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        raise Rejected("Couldn't read that SoundCloud track.")
    name = (info.get("title") or "").strip()
    artist = (info.get("author_name") or "").strip()
    suffix = " by " + artist
    if artist and name.endswith(suffix):
        name = name[:-len(suffix)].strip()
    if not name:
        raise Rejected("Couldn't read that SoundCloud track.")
    return name, artist


def normalize(text):
    return " ".join(re.sub(r"[\W_]+", " ", str(text).casefold()).split())


def match_score(entry, name, artists, seconds):
    """How likely is this YouTube search result to be the requested song?"""
    title = entry.get("title") or ""
    t, n = normalize(title), normalize(name)
    channel = normalize(entry.get("channel") or entry.get("uploader") or "")
    score = 50 if n and n in t else 30 * SequenceMatcher(None, n, t).ratio()
    artist_found = False
    for artist in artists:
        a = normalize(artist)
        if not a:
            continue
        if a in t or a in channel:
            score += 25
            artist_found = True
        elif len(a) > 2 and a.split()[0] in channel:
            score += 10
            artist_found = True
    if artists and not artist_found:
        score -= 10
    duration = entry.get("duration")
    if seconds and isinstance(duration, (int, float)) and duration > 0:
        score += max(-20, 25 - 2 * abs(duration - seconds))
    if entry.get("live_status") in ("is_live", "is_upcoming"):
        score -= 80
    for word in ("live", "cover", "karaoke", "instrumental", "remix", "acoustic",
                 "reaction", "nightcore", "sped up", "speed up", "slowed", "reverb", "8d"):
        if re.search(r"\b" + re.escape(word) + r"\b", t) and word not in n:
            score -= 12
    return score


async def find_youtube(name, artists, seconds):
    """Find and verify a playable YouTube result for a name/artist search."""
    query = f"{name} {' '.join(artists[:2])}".strip()
    entries = await youtube_search(query)
    candidates = [e for e in entries if e.get("id")
                  and re.fullmatch(r"[\w-]{11}", str(e["id"]), re.A)]
    if not candidates:
        raise Rejected("Couldn't find that song on YouTube.")
    candidates.sort(key=lambda e: match_score(e, name, artists, seconds), reverse=True)
    error = None
    for entry in candidates[:3]:
        try:
            d = await ytdlp("https://www.youtube.com/watch?v=" + entry["id"])
        except Rejected as e:
            error = e
            if "blocking" in str(e).lower():
                raise
            continue
        if d.get("live_status") in ("is_live", "is_upcoming") or not d.get("duration"):
            continue
        if d["duration"] > MAX_MINUTES * 60:
            error = Rejected(f"Songs can be at most {MAX_MINUTES} minutes.")
            continue
        return d
    raise error or Rejected("Couldn't find a playable version of that song.")


async def find_soundcloud(name, artists, seconds):
    """Fallback for Spotify requests when YouTube has no usable match."""
    entries = await soundcloud_search(f"{name} {' '.join(artists[:2])}".strip())
    candidates = [e for e in entries if e.get("webpage_url")]
    if not candidates:
        raise Rejected("Couldn't find that song on SoundCloud.")
    candidates.sort(key=lambda e: match_score(e, name, artists, seconds), reverse=True)
    error = None
    for entry in candidates[:3]:
        try:
            d = await ytdlp(entry["webpage_url"])
        except Rejected as e:
            error = e
            continue
        if d.get("live_status") in ("is_live", "is_upcoming") or not d.get("duration"):
            continue
        if d["duration"] > MAX_MINUTES * 60:
            error = Rejected(f"Songs can be at most {MAX_MINUTES} minutes.")
            continue
        return d
    raise error or Rejected("Couldn't find a playable version of that song.")


INVIDIOUS_DEFAULTS = (
    "https://yt.chocolatemoo53.com",
    "https://invidious.tiekoetter.com",
    "https://inv.nadeko.net",
    "https://invidious.nerdvpn.de",
)
INVIDIOUS_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}
_invidious_instances = None


async def invidious_instances(http):
    """Configured instances first, then the public Invidious instance list."""
    global _invidious_instances
    if _invidious_instances is not None:
        return _invidious_instances
    configured = ",".join(filter(None, (os.getenv("INVIDIOUS_URL"),
                                        os.getenv("INVIDIOUS_INSTANCES"))))
    urls = [u.strip().rstrip("/") for u in configured.split(",") if u.strip()]
    for url in INVIDIOUS_DEFAULTS:
        if url not in urls:
            urls.append(url)
    try:
        async with http.get("https://api.invidious.io/instances.json?sort_by=type,users",
                            timeout=aiohttp.ClientTimeout(total=10)) as r:
            r.raise_for_status()
            for pair in await r.json(content_type=None):
                info = pair[1] if isinstance(pair, list) and len(pair) > 1 else {}
                url = str(info.get("uri") or "").rstrip("/") if isinstance(info, dict) else ""
                if url and info.get("type") == "https" and url not in urls:
                    urls.append(url)
    except (aiohttp.ClientError, TimeoutError, ValueError, TypeError):
        pass
    _invidious_instances = urls[:8]
    return _invidious_instances


async def invidious_get(http, path, params=None):
    """GET JSON from the first working Invidious instance, returning (data, base URL)."""
    for base in await invidious_instances(http):
        try:
            async with http.get(base + path, params=params,
                                headers=dict(INVIDIOUS_HEADERS, Referer=base + "/"),
                                timeout=aiohttp.ClientTimeout(total=20)) as r:
                r.raise_for_status()
                data = await r.json(content_type=None)
            if isinstance(data, dict) and data.get("error"):
                raise ValueError(data["error"])
            return data, base
        except (aiohttp.ClientError, TimeoutError, ValueError, TypeError) as e:
            log.info("Invidious instance %s failed: %r", base, e)
    raise Rejected("YouTube is blocking the bot and no Invidious instance answered. "
                   "Refresh cookies or set INVIDIOUS_URL in .env.")


async def invidious_search(http, query):
    data, _ = await invidious_get(http, "/api/v1/search",
                                  params={"q": query, "type": "video"})
    if not isinstance(data, list):
        raise Rejected("Couldn't search Invidious for that song.")
    entries = []
    for e in data:
        if isinstance(e, dict) and e.get("videoId") and e.get("title"):
            entries.append({
                "id": e["videoId"], "title": e["title"],
                "duration": e.get("lengthSeconds"), "channel": e.get("author"),
                "uploader": e.get("author"),
                "live_status": "is_live" if e.get("liveNow") else None,
            })
    return entries


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


async def invidious_video(http, video_id):
    """Invidious metadata plus a proxied audio URL for a YouTube video id."""
    data, base = await invidious_get(http, f"/api/v1/videos/{video_id}")
    if not isinstance(data, dict):
        raise Rejected("Couldn't read that video from Invidious.")
    formats = [f for f in data.get("adaptiveFormats") or []
               if str(f.get("type") or "").startswith("audio/")]
    if not formats:
        formats = [f for f in data.get("formatStreams") or [] if f.get("url")]
    if not formats:
        raise Rejected("Invidious didn't return any audio for that video.")
    fmt = max(formats, key=lambda f: _int(f.get("bitrate")))
    kind = str(fmt.get("type") or "").lower()
    opus = "opus" in kind
    itag = fmt.get("itag")
    stream_url = (f"{base}/latest_version?id={video_id}&itag={itag}&local=true"
                  if itag is not None else fmt.get("url"))
    if not stream_url:
        raise Rejected("Invidious didn't return an audio URL for that video.")
    log.info("Using Invidious fallback for YouTube video %s (%s)", video_id, base)
    return {
        "id": data.get("videoId") or video_id,
        "title": data.get("title") or video_id,
        "duration": _int(data.get("lengthSeconds")),
        "live_status": ("is_live" if data.get("liveNow") else
                        "is_upcoming" if data.get("premiere") else "not_live"),
        "acodec": "opus" if opus else "aac",
        "uploader": data.get("author") or "",
        "webpage_url": "https://www.youtube.com/watch?v=" + video_id,
        "stream_url": stream_url,
        "stream_opus": opus,
    }


async def find_invidious(http, query, name, artists, seconds):
    """Search Invidious and return a video that is playable without YouTube cookies."""
    entries = await invidious_search(http, query)
    candidates = [e for e in entries if e.get("id")
                  and re.fullmatch(r"[\w-]{11}", str(e["id"]), re.A)]
    if not candidates:
        raise Rejected("Couldn't find that song on Invidious.")
    candidates.sort(key=lambda e: match_score(e, name, artists, seconds), reverse=True)
    error = None
    for entry in candidates[:3]:
        try:
            d = await invidious_video(http, entry["id"])
        except Rejected as e:
            error = e
            continue
        if d.get("live_status") in ("is_live", "is_upcoming") or not d.get("duration"):
            continue
        if d["duration"] > MAX_MINUTES * 60:
            error = Rejected(f"Songs can be at most {MAX_MINUTES} minutes.")
            continue
        return d
    raise error or Rejected("Couldn't find a playable version of that song.")


def make_song(song_id, d, target, user, song_name, artist):
    if d.get("live_status") in ("is_live", "is_upcoming") or not d.get("duration"):
        raise Rejected("Livestreams can't be requested.")
    if d["duration"] > MAX_MINUTES * 60:
        raise Rejected(f"Songs can be at most {MAX_MINUTES} minutes.")
    return Song(song_id, d["title"], int(d["duration"]),
                d.get("webpage_url") or target, d.get("acodec") == "opus",
                user, song_name, artist,
                stream_url=d.get("stream_url") or "",
                stream_opus=bool(d.get("stream_opus")))


async def resolve_spotify(http, track_id, user, name=None, artists=None, seconds=None):
    if name is None:
        name, artists, seconds = await spotify_track(http, track_id)
    try:
        d = await find_youtube(name, artists, seconds)
    except Rejected as youtube_error:
        try:
            d = await find_soundcloud(name, artists, seconds)
        except Rejected:
            try:
                d = await find_invidious(
                    http, f"{name} {' '.join(artists[:2])}".strip(),
                    name, artists, seconds)
            except Rejected:
                raise youtube_error
    target = "https://www.youtube.com/watch?v=" + d["id"]
    return make_song("spotify:" + track_id, d, target, user,
                     name, ", ".join(artists))


async def resolve(http, kind, id_, user):
    if kind == "spotify" and id_.startswith(("http://", "https://")):
        kind, id_ = await expand_spotify_link(http, id_)
    if kind == "spotify":
        return await resolve_spotify(http, id_, user)
    if kind.endswith("-playlist"):
        _, tracks = await playlist_tracks(http, kind, id_)
        track = tracks[0]
        if track.get("kind", "spotify") == "spotify":
            return await resolve_spotify(http, track["id"], user,
                                         track["name"], track["artists"], track["seconds"])
        return await resolve(http, track["kind"], track["id"], user)

    song_name = artist = None
    if kind == "youtube":
        target = "https://www.youtube.com/watch?v=" + id_
        try:
            d = await ytdlp(target)
        except Rejected as youtube_error:
            try:
                d = await invidious_video(http, id_)
            except Rejected:
                raise youtube_error
        song_id = f"youtube:{d['id']}"
    elif kind == "search":
        try:
            d = await find_youtube(id_, [], 0)
            song_id = f"youtube:{d['id']}"
            target = "https://www.youtube.com/watch?v=" + d["id"]
        except Rejected as youtube_error:
            try:
                d = await find_soundcloud(id_, [], 0)
            except Rejected:
                try:
                    d = await find_invidious(http, id_, id_, [], 0)
                except Rejected:
                    raise youtube_error
            song_id = f"soundcloud:{d['id']}"
            target = d.get("webpage_url") or id_
            if d.get("stream_url"):
                song_id = f"youtube:{d['id']}"
                target = "https://www.youtube.com/watch?v=" + d["id"]
    else:
        target = id_
        try:
            d = await ytdlp(target)
            song_id = f"soundcloud:{d['id']}"
        except Rejected as soundcloud_error:
            # Some label uploads are DRM protected on SoundCloud; match the track on YouTube.
            try:
                name, artist_name = await soundcloud_track(http, target)
                artists = [artist_name] if artist_name else []
                try:
                    d = await find_youtube(name, artists, 0)
                except Rejected:
                    d = await find_invidious(
                        http, f"{name} {artist_name}".strip(), name, artists, 0)
            except Rejected:
                raise soundcloud_error
            song_id = "soundcloud:" + target
            song_name, artist = name, artist_name
    if song_name is None:
        song_name, artist = split_title(d)
    return make_song(song_id, d, target, user, song_name, artist)


async def download_stream(song, folder):
    """Download an Invidious-proxied audio stream without invoking yt-dlp."""
    suffix = ".webm" if song.stream_opus else ".m4a"
    path = Path(folder) / ("audio" + suffix)
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=20, sock_read=60)
    stream = urlsplit(song.stream_url)
    async with aiohttp.ClientSession(trust_env=True, headers=UA, timeout=timeout) as http:
        async with http.get(song.stream_url, headers=dict(
                INVIDIOUS_HEADERS, Accept="*/*",
                Referer=f"{stream.scheme}://{stream.netloc}/")) as r:
            r.raise_for_status()
            with path.open("wb") as f:
                async for chunk in r.content.iter_chunked(64 * 1024):
                    f.write(chunk)
    if not path.is_file() or path.stat().st_size == 0:
        raise Rejected("Invidious returned an empty audio file.")
    return path, song.stream_opus


def saved_key(url):
    return hashlib.sha1(url.encode()).hexdigest()


def saved_song(url):
    """-> (yt-dlp info, audio file) of a song that was played before, or None."""
    try:
        info = json.loads((SAVED_FOLDER / (saved_key(url) + ".json")).read_text("utf-8"))
        path = SAVED_FOLDER / info["file"]
        return (info, path) if path.is_file() else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_song(url, path, info):
    """Keep a copy of a downloaded song. Makes room by deleting what wasn't played for longest."""
    key, size = saved_key(url), path.stat().st_size
    if size > SAVED_BYTES:
        return
    SAVED_FOLDER.mkdir(exist_ok=True)
    songs = {}
    for file in SAVED_FOLDER.iterdir():
        if re.fullmatch(r"[0-9a-f]{40}", file.stem):  # only our own files
            songs.setdefault(file.stem, []).append((file, file.stat()))
    total = size + sum(st.st_size for files in songs.values() for _, st in files)
    for files in sorted(songs.values(), key=lambda files: max(st.st_mtime for _, st in files)):
        if total <= SAVED_BYTES:
            break
        for file, st in files:
            file.unlink(missing_ok=True)
            total -= st.st_size
    part = SAVED_FOLDER / (key + ".part")
    shutil.copyfile(path, part)
    os.replace(part, SAVED_FOLDER / (key + path.suffix))
    part.write_text(json.dumps({**info, "file": key + path.suffix}), encoding="utf-8")
    os.replace(part, SAVED_FOLDER / (key + ".json"))


def use_saved(url, folder):
    """Copy a saved song into the folder, so it can be deleted while it plays."""
    if not (found := saved_song(url)):
        return None
    info, path = found
    copy = Path(folder) / ("audio" + path.suffix)
    try:
        shutil.copyfile(path, copy)
        os.utime(path)  # just played
    except OSError as e:
        log.warning("Can't use a saved song: %s", e)
        return None
    return copy, info.get("acodec") == "opus"


async def download_audio(song, folder):
    """Get the song's audio file, so FFmpeg never has to stream an expiring URL."""
    ytdlp_priority.set(AUTOPLAY if song.user == "autoplay" else DOWNLOAD)
    if saved := await asyncio.to_thread(use_saved, song.url, folder):
        return saved
    if song.stream_url:
        path, opus = await download_stream(song, folder)
        info = {"id": song_record(song)["video"], "title": song.title, "duration": song.seconds,
                "webpage_url": song.url, "track": song.name, "artists": [song.artist],
                "acodec": "opus" if opus else None}
    else:
        path, info = await download_ytdlp(song, folder)
    try:
        await asyncio.to_thread(save_song, song.url, path, info)
    except OSError as e:
        log.warning("Can't save the song for next time: %s", e)
    return path, info.get("acodec") == "opus"


async def download_ytdlp(song, folder):
    found, info = lookups.get(song.url, (0, None))
    if info and time.monotonic() - found < LOOKUP_SECONDS:
        path = Path(folder) / "info.json"
        path.write_text(json.dumps(info), encoding="utf-8")
        try:
            return await ytdlp_download(folder, "--load-info-json", str(path))
        except Rejected:
            log.info("Saved lookup didn't work, looking %s up again", song.title)
            lookups.pop(song.url, None)
    return await ytdlp_download(folder, "--", song.url)


async def ytdlp_download(folder, *source):
    """-> (audio file, yt-dlp info)"""
    out = await run_ytdlp(
        "-f", AUDIO_FORMAT,
        "-o", str(Path(folder) / "audio.%(ext)s"),
        "--no-simulate", "--print", "after_move:%(.{filepath," + ",".join(LOOKUP_KEYS) + "})j",
        *source, timeout=300)
    for line in reversed(out.splitlines()):
        try:
            info = json.loads(line)
            path = Path(info.pop("filepath"))
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            continue
        if path.is_file():
            return path, info
    raise Rejected("Couldn't download that song.")


async def kick_live(http, slug):
    """True while the Kick channel is streaming. False if Kick doesn't answer."""
    try:
        async with http.get(f"https://kick.com/api/v2/channels/{slug}") as r:
            r.raise_for_status()
            return bool(((await r.json()).get("livestream") or {}).get("is_live"))
    except (aiohttp.ClientError, TimeoutError, ValueError, AttributeError) as e:
        log.warning("Can't tell if the Kick channel is live: %r", e)
        return False


async def kick_messages(http, slug):
    """Yield (username, text, is_mod) from a Kick channel's chat, reconnecting forever."""
    delay = 5
    while True:
        try:
            async with http.get(f"https://kick.com/api/v2/channels/{slug}") as r:
                r.raise_for_status()
                info = await r.json()
            # Same call Kick's own web player makes, so a rotated key is picked up here.
            async with http.post(
                f"https://web.kick.com/api/v1/realtime/channels/{info['id']}/chat/connection",
                json={"client": {"id": str(uuid.uuid4()), "type": "web"},
                      "capabilities": {"accepted_providers": [{"provider": "pusher"}]}},
            ) as r:
                r.raise_for_status()
                cred = (await r.json())["data"]["connections"][0]["credentials"]
            url = (f"wss://ws-{cred['cluster']}.pusher.com/app/{cred['app_key']}"
                   "?protocol=7&client=js&version=8.4.0&flash=false")
            async with http.ws_connect(url, heartbeat=60) as ws:
                await ws.send_json({"event": "pusher:subscribe", "data": {
                    "auth": "", "channel": f"chatrooms.{info['chatroom']['id']}.v2"}})
                async for raw in ws:
                    if raw.type is not aiohttp.WSMsgType.TEXT:
                        continue
                    msg = json.loads(raw.data)
                    event = msg.get("event")
                    if event == "pusher:ping":
                        await ws.send_json({"event": "pusher:pong", "data": {}})
                    elif event == "pusher:error":
                        log.warning("Kick chat error: %s", msg.get("data"))
                    elif event == "pusher_internal:subscription_succeeded":
                        log.info("Reading Kick chat of %s", slug)
                        delay = 5
                    elif event == r"App\Events\ChatMessageEvent":
                        data = json.loads(msg["data"])
                        sender = data["sender"]
                        badges = {b.get("type") for b in (sender.get("identity") or {}).get("badges") or []}
                        yield (sender["username"], data["content"],
                               bool(badges & {"moderator", "broadcaster"}) or sender.get("slug") == slug)
            log.warning("Kick chat closed, reconnecting")
        except (aiohttp.ClientError, TimeoutError, KeyError, IndexError,
                TypeError, ValueError) as e:
            log.warning("Kick chat failed (%r), retrying in %ss", e, delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)


class Bot(discord.Client):
    def __init__(self, slug, proxy=None):
        super().__init__(
            intents=discord.Intents(guilds=True, voice_states=True), proxy=proxy,
            max_messages=None, allowed_mentions=discord.AllowedMentions.none())
        self.slug = slug
        self.tree = app_commands.CommandTree(self)
        self.inbox = asyncio.Queue()
        self.playlists = asyncio.Queue()  # looked up separately, they take minutes
        self.pending = []  # usernames whose request is still being looked up
        self.queue = deque()
        self.current = None
        self.source = None
        self.votes = set()
        self.path, self.opus = None, False  # audio file of the current song
        self.offset, self.speed = 0, 1.0  # where self.source started, and its speed
        self.ending = None  # why the current song was cut short: skip, previous or stop
        self.history = deque(maxlen=20)
        self.loop_mode, self.volume, self.filter, self.autoplay = "off", 100, "Off", False
        self.closing = []  # replaced sources still shutting down
        self.panel = None  # the "now playing" message with the buttons
        self.panel_stale = asyncio.Event()
        self.kick = None  # set once logged in to Kick
        self.announced = None  # last song announced in Kick chat
        self.preload = None  # (song, folder, download task) for the next song
        # Autoplay. The first four hold song_record() dicts and are kept in the state file.
        self.requested = deque(maxlen=5)  # what people asked for: autoplay follows these
        self.heard = deque(maxlen=200)  # everything played
        self.skipped = deque(maxlen=500)  # autoplay songs people skipped
        self.disliked = {}  # artist -> how many of their autoplay songs were skipped
        self.upcoming = deque()  # Songs lined up, used when the queue is empty
        self.radios = {}  # YouTube id -> similar songs
        self.unplayable = set()  # YouTube ids that failed or were swapped away
        self.failures = 0  # autoplay songs that failed in a row
        self.filling = None  # task that lines songs up
        self.fill_round = 0  # goes up when a new request makes the lined up songs outdated
        self.fill_after = 0  # time.monotonic() of the next try after finding too little
        self.requests_open = True
        self.announcements = True  # "Now playing" in Kick chat
        self.leaving = False
        self.clears = 0  # goes up when the queue is emptied, so loading playlists stop
        self.blocked_users, self.blocked_songs = [], []  # names; {id, url, title}
        self.state_file = None
        self.outbox = asyncio.Queue(maxsize=5)  # Kick replies; extra ones are dropped
        self.guild = None
        self.channel = None  # where "now playing" is posted
        self.wake = asyncio.Event()
        add_commands(self)
        self.slash_commands = list(self.tree.get_commands())

    @property
    def vc(self):
        return self.guild and self.guild.voice_client

    async def setup_hook(self):
        self.http_session = aiohttp.ClientSession(
            trust_env=True, headers=UA, timeout=aiohttp.ClientTimeout(total=30))
        self.tasks = [asyncio.create_task(c) for c in
                      (self.read_chat(), self.look_up(self.inbox), self.look_up(self.playlists), self.play_loop(), self.send_replies(), self.panel_loop(),
                       self.show_icons(), self.leave_when_alone())]
        for t in self.tasks:
            t.add_done_callback(self.task_died)
        self.overlay = Overlay(self)
        await self.overlay.start()
        self.add_view(Panel(self))  # buttons on messages from before a restart

    async def show_icons(self):
        await load_icons(self)
        self.panel_stale.set()

    async def sync_guild_commands(self, guild):
        # Guild commands update instantly; global commands can take an hour to propagate.
        for command in self.slash_commands:
            self.tree.add_command(command, guild=guild, override=True)
        await self.tree.sync(guild=guild)

    async def sync_commands(self):
        for guild in self.guilds:
            try:
                await self.sync_guild_commands(guild)
            except discord.HTTPException:
                log.exception("Discord command sync failed for %s", guild)
        # Remove the old global copy so Discord doesn't show duplicate commands.
        self.tree.clear_commands(guild=None)
        try:
            await self.tree.sync()
        except discord.HTTPException:
            log.exception("Discord global command cleanup failed")
        log.info("Discord commands synced to %d server(s)", len(self.guilds))

    def task_died(self, task):
        if not task.cancelled() and task.exception():
            log.critical("Bot part crashed", exc_info=task.exception())
            asyncio.create_task(self.close())

    async def close(self):
        self.save_state()
        for t in [*getattr(self, "tasks", []), self.filling]:
            if t:
                t.cancel()
        self.drop_preload()
        if hasattr(self, "overlay"):
            await self.overlay.close()
        await super().close()
        # Lets them delete their downloaded files.
        await asyncio.gather(*getattr(self, "tasks", []), *self.closing, return_exceptions=True)
        if hasattr(self, "http_session"):
            await self.http_session.close()

    async def on_ready(self):
        log.info("Discord ready as %s. Use /join in your server.", self.user)
        await self.sync_commands()

    async def on_guild_join(self, guild):
        try:
            await self.sync_guild_commands(guild)
            log.info("Discord commands synced to new server %s", guild)
        except discord.HTTPException:
            log.exception("Discord command sync failed for new server %s", guild)

    async def read_chat(self):
        async for user, text, mod in kick_messages(self.http_session, self.slug):
            self.on_chat(user, text, mod)

    def on_chat(self, user, text, mod):
        parts = text.strip().split(None, 1)
        cmd = parts[0].lower() if parts else ""
        argument = parts[1].strip() if len(parts) > 1 else ""

        def reply(answer):
            self.reply(user, answer)

        if cmd == "!sr":
            if argument.lower() in ("on", "off"):
                reply(self.open_requests(argument.lower() == "on") if mod
                      else "Only mods can open or close requests.")
            else:
                self.request(user, argument, reply, mod,
                             MAX_QUEUE if mod else VIEWER_PLAYLIST_SONGS)
        elif cmd == "!song":
            reply(self.song(in_kick=True))
        elif cmd == "!queue":
            titles = [f"{n}. {s.title[:60]}" for n, s in enumerate(list(self.queue)[:3], 1)]
            reply(f"{len(self.queue)} waiting. " + " | ".join(titles) if titles else "Queue empty.")
        elif cmd == "!when":
            reply(self.when(user))
        elif cmd == "!voteskip":
            reply(self.vote(("kick", user)))
        elif cmd == "!remove":
            reply(self.remove_number(argument, in_kick=True) if mod and argument else self.remove(user))
        elif cmd == "!songhelp":
            reply(HELP)
        elif cmd == "!skip":
            reply(self.skip() if mod else "Only mods can skip. Use !voteskip")
        elif cmd == "!clear" and mod:
            self.clear_queue()
            reply("Queue cleared.")
        elif cmd == "!block" and mod:
            reply(self.block(argument))
        elif cmd == "!unblock" and mod:
            reply(self.unblock(argument))
        elif cmd == "!blocksong" and mod:
            reply(self.block_song(argument))

    def reply(self, user, text):
        log.info("Reply to %s: %s", user, text)
        try:
            self.outbox.put_nowait(f"@{user} {text}")
        except asyncio.QueueFull:
            pass

    async def send_replies(self):
        """Answer in Kick chat, or in the Discord channel without a Kick login."""
        if (cid := os.getenv("KICK_CLIENT_ID")) and (secret := os.getenv("KICK_CLIENT_SECRET")):
            kick = KickChat(self.http_session, cid, secret, DATA / ".kick_token.json")
            try:
                await kick.login()
                self.kick = kick
            except (LoginNeeded, TimeoutError, OSError, aiohttp.ClientError) as e:
                log.warning("No Kick login (%r), replying in Discord instead", e)
        while True:
            text = await self.outbox.get()
            try:
                if self.kick:
                    await self.kick.send(text)
                elif self.channel:
                    await self.channel.send(discord.utils.escape_markdown(text))
            except LoginNeeded as e:
                log.warning("%s. Replying in Discord until then.", e)
                self.kick = None
            except (aiohttp.ClientError, TimeoutError, discord.HTTPException) as e:
                log.warning("Reply not sent: %r", e)
            await asyncio.sleep(1.5)

    def wait_text(self, index):
        seconds = sum(s.seconds for s in list(self.queue)[:index])
        if self.current:
            seconds += max(0, self.current.seconds - int(self.position()))
        text = f"in about {round(seconds / 60)} min" if seconds >= 60 else "in under a minute"
        return text + (" (paused now)" if self.vc and self.vc.is_paused() else "")

    @staticmethod
    def kick_user(song):
        """The Kick name of the requester, or "" for Discord people, whose names stay
        out of Kick chat, and for autoplay."""
        return "" if song.user == "autoplay" or song.user.endswith(DISCORD_TAG) else song.user

    def song(self, in_kick=False):
        if not self.current:
            return "Nothing playing."
        user = self.kick_user(self.current) if in_kick else self.current.user
        return f"Now playing: {self.song_line(self.current)}" + (f" (requested by {user})" if user else "")

    @staticmethod
    def song_line(song):
        return (song.name or song.title) + (f" by {song.artist}" if song.artist else "")

    def panel_embed(self):
        songs = list(self.queue)
        lines = [f"`{n}.` {describe(s, 60)}" for n, s in enumerate(songs[:10], 1)]
        if len(songs) > 10:
            lines.append(f"*+{len(songs) - 10} more in queue*")
        embed = discord.Embed(title=f"{len(songs)} waiting in queue", color=0x1DB954,
                              description="\n".join(lines) or "Add songs with `/play`.")
        if self.current:
            following = self.next_song()
            if following is self.current:
                text = "this song again"
            elif following:
                text = f"**{discord.utils.escape_markdown(self.song_line(following)[:150])}**"
            else:
                text = "looking for a song..." if self.autoplay else "nothing yet"
            embed.description = (f"{progress_bar(self.position(), self.current.seconds)}\n"
                                 f"Up next: {text}\n\n{embed.description}")
        return embed.set_footer(text=" \u00b7 ".join((
            f"Volume {self.volume}%", LOOP_NAMES[self.loop_mode], f"Filter: {self.filter}",
            f"Autoplay {'on' if self.autoplay else 'off'}",
            *(() if self.requests_open else ("Requests closed",)))))

    def queue_text(self):
        lines = ["Now: " + describe(self.current)] if self.current else []
        songs = [f"{n}. {describe(s, 80)}" for n, s in enumerate(self.queue, 1)]
        while songs and len("\n".join(lines + songs[:1])) < 1950:  # Discord allows 2000
            lines.append(songs.pop(0))
        if songs:
            lines.append(f"...and {len(songs)} more")
        return "\n".join(lines)[:2000] or "Queue empty."

    def save_state(self):
        if not self.state_file:
            return
        # Only what people asked for. After a restart, autoplay waits for a new request.
        songs = [asdict(s) for s in [self.current, *self.queue] if s and s.user != "autoplay"]
        for song in songs:
            del song["fetched"]
        text = json.dumps({
            "queue": songs, "volume": self.volume, "filter": self.filter,
            "loop": self.loop_mode, "autoplay": self.autoplay, "open": self.requests_open,
            "blocked_users": self.blocked_users, "blocked_songs": self.blocked_songs,
            "heard": list(self.heard), "skipped": list(self.skipped), "disliked": self.disliked,
            "announcements": self.announcements, "settings": {k: globals()[k] for k in SETTINGS},
        }, ensure_ascii=False, indent=1)
        try:  # write next to it, then swap, so a crash can't leave half a file
            temp = self.state_file.with_suffix(".tmp")
            temp.write_text(text, encoding="utf-8")
            os.replace(temp, self.state_file)
        except OSError as e:
            log.warning("Can't save %s: %s", self.state_file.name, e)

    def load_state(self, path):
        """Continue where the last run stopped, and keep saving to this file."""
        self.state_file = path
        if not path.exists():
            return
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            queue = deque(Song(**s) for s in state["queue"] if s["user"] != "autoplay")
            volume = max(10, min(150, int(state["volume"])))
            users, songs = list(state["blocked_users"]), list(state["blocked_songs"])
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("Starting fresh, %s is unreadable: %r", path.name, e)
            return
        self.queue, self.volume = queue, volume
        self.blocked_users, self.blocked_songs = users, songs
        self.filter = state.get("filter") if state.get("filter") in FILTERS else "Off"
        self.loop_mode = state.get("loop") if state.get("loop") in LOOP_NAMES else "off"
        self.autoplay = bool(state.get("autoplay"))
        self.requests_open = bool(state.get("open", True))
        self.announcements = bool(state.get("announcements", True))
        for name in ("heard", "skipped"):
            getattr(self, name).extend(r for r in state.get(name) or [] if set(r) == set(RECORD))
        self.disliked = {str(k): int(v) for k, v in (state.get("disliked") or {}).items()}
        for key, value in (state.get("settings") or {}).items():
            self.change_setting(key, value)
        if queue:
            log.info("Restored %d song(s), they play after /join", len(queue))

    def changed(self):
        """Call after anything the panel shows or the state file keeps has changed."""
        self.panel_stale.set()
        self.preload_next()

    async def panel_loop(self):
        """Save the state and redraw the panel after changes, at most every 2 s.
        Without changes, only move the progress bar."""
        while True:
            try:
                await asyncio.wait_for(self.panel_stale.wait(), PROGRESS_SECONDS)
            except TimeoutError:
                if self.panel and self.source and self.vc and not self.vc.is_paused():
                    try:
                        await self.panel.edit(embed=self.panel_embed())
                    except discord.HTTPException as e:
                        log.warning("Can't move the progress bar: %s", e)
                continue
            self.panel_stale.clear()
            self.save_state()
            if self.panel:
                try:
                    await self.panel.edit(embed=self.panel_embed(), view=Panel(self))
                except discord.HTTPException as e:
                    log.warning("Can't update the player panel: %s", e)
            await asyncio.sleep(2)

    def position(self):
        """Seconds into the current song."""
        return self.offset + self.source.frames / 50 * self.speed if self.source else 0

    def make_source(self, position):
        audio_filter, self.speed = FILTERS[self.filter]
        self.offset = position
        filters = [f for f in (audio_filter, self.volume != 100 and f"volume={self.volume / 100}") if f]
        # codec="copy" passes Opus straight through: almost no CPU. Volume/filters must re-encode.
        return Source(
            str(self.path), codec="copy" if self.opus and not filters else None,
            before_options=f"-ss {position:.2f}" if position else None,
            # -copypriorss 0: copied Opus starts exactly at the position, not up to 10 s before.
            options="-vn " + (f"-af {','.join(filters)}" if filters else "-copypriorss 0"))

    def reload(self, position=None):
        """Restart the audio at a position, with the current volume and filter."""
        if not (self.source and self.vc):
            return
        position = self.position() if position is None else position
        paused, old = self.vc.is_paused(), self.source
        new = self.make_source(max(0, min(position, self.current.seconds)))
        old.replaced = True
        self.vc.source = new
        self.source = new
        if paused:  # swapping the source resumes playback
            self.vc.pause()
        # Waiting for ffmpeg to exit can take most of a second, so not on the event loop.
        self.closing.append(asyncio.create_task(asyncio.to_thread(old.cleanup)))

    def change_volume(self, step):
        self.volume = max(10, min(150, self.volume + step))
        self.reload()

    def toggle_pause(self):
        if self.vc and self.vc.is_paused():
            self.vc.resume()
            text = "Resumed."
        elif self.vc and self.vc.is_playing():
            self.vc.pause()
            text = "Paused. Use /pause again to resume."
        else:
            text = "Nothing playing."
        self.changed()
        return text

    def shuffle(self):
        songs = list(self.queue)
        random.shuffle(songs)
        self.queue = deque(songs)

    def previous(self):
        self.ending = "previous"
        self.vc.stop()

    def clear_queue(self):
        self.queue.clear()
        self.clears += 1
        self.changed()

    def open_requests(self, is_open):
        self.requests_open = is_open
        self.changed()
        return "Song requests are open." if is_open else "Song requests are closed."

    def settings(self):
        """[(key, label, explanation, lowest, highest, current value)]"""
        return [(key, *info, globals()[key]) for key, info in SETTINGS.items()]

    def change_setting(self, key, value):
        """Use a new limit from now on. Returns an error text or None."""
        if key not in SETTINGS:
            return "Unknown setting."
        label, _, lowest, highest = SETTINGS[key]
        try:
            value = int(str(value).strip())
        except ValueError:
            value = -1
        if not lowest <= value <= highest:
            return f"{label} must be a whole number from {lowest} to {highest}."
        globals()[key] = value  # everything reads these at the moment of use
        self.changed()
        return None

    async def leave_when_alone(self):
        alone_since = None
        while True:
            await asyncio.sleep(LEAVE_CHECK_SECONDS)
            if not (LEAVE_MINUTES and self.vc and self.vc.is_connected()) or self.listeners():
                alone_since = None
                continue
            alone_since = alone_since or time.monotonic()
            if time.monotonic() - alone_since < LEAVE_MINUTES * 60:
                continue
            alone_since = None
            log.info("Alone for %s minutes, leaving voice", LEAVE_MINUTES)
            # Keep the queue. The current song goes back to the front, see after_song().
            self.ending, self.leaving = "leave", True
            try:
                await self.vc.disconnect(force=True)
                await self.channel.send(f"Nobody was here for {LEAVE_MINUTES} minutes, so I left. "
                                        "The queue is saved: `/join` continues it.")
            except (discord.DiscordException, TimeoutError) as e:
                log.warning("Leaving voice: %r", e)
            finally:
                self.leaving = False

    async def stop_all(self):
        self.history.clear()
        self.requested.clear()
        self.outdate_upcoming()
        self.loop_mode, self.autoplay, self.ending = "off", False, "stop"
        self.clear_queue()
        if self.vc:
            await self.vc.disconnect(force=True)

    def when(self, user):
        if self.current and self.current.user == user:
            return "Your song is playing now."
        for n, song in enumerate(self.queue):
            if song.user == user:
                return f"{song.title} is #{n + 1}, plays {self.wait_text(n)}."
        if user in self.pending:
            return "Still looking up your song."
        return "You have no song waiting."

    def listeners(self):
        """Ids of the people (not bots) in the bot's voice channel."""
        ids = set(self.vc.channel.voice_states) - {self.user and self.user.id}
        return {n for n in ids if not ((m := self.guild.get_member(n)) and m.bot)}

    def vote(self, voter):
        """voter is ("kick", name) or ("discord", id). Each side has its own count."""
        if not (self.current and self.vc):
            return "Nothing playing."
        side = voter[0]
        known = voter in self.votes
        self.votes.add(voter)
        votes = {who for where, who in self.votes if where == side}
        needed = VOTES_TO_SKIP
        if side == "discord":
            here = self.listeners()
            votes &= here  # people who left don't count
            # Half, but never a single person deciding for others.
            needed = max(1, min(len(here), max(2, (len(here) + 1) // 2)))
        if len(votes) >= needed:
            return "Vote passed. " + self.skip()
        if known:
            return f"You already voted ({len(votes)}/{needed})."
        return f"Skip votes: {len(votes)}/{needed}."

    def skip(self):
        if not (self.current and self.vc):
            return "Nothing playing."
        self.ending = "skip"
        if self.current.user == "autoplay":
            record = song_record(self.current)
            self.skipped.append(record)
            for artist in autoplay.artist_keys(record["artist"]):
                self.disliked[artist] = self.disliked.get(artist, 0) + 1
        self.vc.stop()
        return f"Skipped {self.current.title}."

    def remove(self, user):
        for n in reversed(range(len(self.queue))):
            if self.queue[n].user == user:
                title = self.queue[n].title
                del self.queue[n]
                self.changed()
                return f"Removed {title}."
        return "You have no song waiting."

    # Mod tools
    def numbered(self, number):
        """The waiting song with this number in the queue list, or None."""
        number = str(number).strip().lstrip("#")
        n = int(number) if number.isdecimal() and len(number) < 5 else 0
        return self.queue[n - 1] if 1 <= n <= len(self.queue) else None

    def remove_number(self, number, in_kick=False):
        song = self.numbered(number)
        if not song:
            return "No song with that number in the queue."
        self.queue.remove(song)
        self.changed()
        user = self.kick_user(song) if in_kick else song.user
        return f"Removed {song.title}{f' (from {user})' if user else ''}."

    @staticmethod
    def user_key(name):
        return name.strip().lstrip("@").lower().removesuffix(" (discord)")

    def block(self, name):
        key = self.user_key(name)
        if not key:
            return "Use: !block <name>"
        if key not in self.blocked_users:
            self.blocked_users.append(key)
        self.queue = deque(s for s in self.queue if self.user_key(s.user) != key)
        self.changed()
        return f"{key} can't request songs anymore."

    def unblock(self, name):
        key = self.user_key(name)
        if key not in self.blocked_users:
            return "That name isn't blocked."
        self.blocked_users.remove(key)
        self.changed()
        return f"{key} can request songs again."

    def song_blocked(self, song):
        return any(song.id == b["id"] or song.url == b["url"] for b in self.blocked_songs)

    def block_song(self, number=""):
        """Block a waiting song by number, or the current song."""
        song = self.numbered(number) if number else self.current
        if not song:
            return "No song with that number in the queue." if number else "Nothing playing."
        if not self.song_blocked(song):
            self.blocked_songs.append({"id": song.id, "url": song.url, "title": song.title})
        self.queue = deque(s for s in self.queue if not self.song_blocked(s))
        self.changed()
        if song is self.current:
            self.skip()
        return f"Blocked {song.title}."

    def unblock_song(self, number):
        if not 1 <= number <= len(self.blocked_songs):
            return "No blocked song with that number. See /blocked"
        song = self.blocked_songs.pop(number - 1)
        self.changed()
        return f"Unblocked {song['title']}."

    def request(self, user, text, reply, mod=False, playlist_max=None):
        """Queue a song by name or link. Calls reply(text) once, now or after the lookup."""
        text = " ".join(text.split())
        song = parse_link(text) if text else None
        looks_like_link = (
            "://" in text
            or text.lower().startswith(("www.", "youtu.be/", "youtube.com/",
                                        "music.youtube.com/", "m.youtube.com/",
                                        "soundcloud.com/", "m.soundcloud.com/",
                                        "on.soundcloud.com/", "open.spotify.com/",
                                        "play.spotify.com/", "spotify.link/",
                                        "spoti.fi/", "snd.sc/", "spotify:track:",
                                        "spotify:playlist:"))
        )
        waiting = self.pending.count(user) + sum(s.user == user for s in self.queue)
        if not self.vc or not (self.requests_open or mod):
            reply("Song requests are closed.")
        elif self.user_key(user) in self.blocked_users and not mod:
            reply("You can't request songs.")
        elif not text or (song is None and looks_like_link):
            reply(BAD_LINK)
        elif song is None and len(text) > 200:
            reply("That song name is too long. Try a shorter search.")
        elif waiting >= MAX_PER_USER:
            reply(f"You already have {MAX_PER_USER} song{'s' * (MAX_PER_USER != 1)} waiting.")
        elif len(self.queue) + len(self.pending) >= MAX_QUEUE:
            reply("Queue is full.")
        else:
            song = song or ("search", text)
            self.pending.append(user)
            self.inbox.put_nowait((user, *song, reply, playlist_max or MAX_QUEUE))

    async def add_playlist(self, user, kind, playlist_id, limit):
        if not self.vc:
            raise Rejected("Song requests are closed.")
        name, tracks = await playlist_tracks(self.http_session, kind, playlist_id)
        added = failed = 0
        last_error = ""
        clears = self.clears
        for track in tracks:
            if added >= limit or not self.vc or clears != self.clears:
                break
            # Leave room for requests already waiting for their lookup.
            if len(self.queue) + max(0, len(self.pending) - 1) >= MAX_QUEUE:
                break
            try:
                if track.get("kind", "spotify") == "spotify":
                    song = await resolve_spotify(
                        self.http_session, track["id"], user,
                        track["name"], track["artists"], track["seconds"])
                else:
                    song = await resolve(self.http_session, track["kind"], track["id"], user)
            except Rejected as e:
                last_error = str(e)
                failed += 1
                continue
            except Exception:
                log.exception("Playlist track failed: %s", track.get("name"))
                failed += 1
                continue
            if clears != self.clears or not self.vc:  # emptied during this lookup
                break
            if self.song_blocked(song) or any(s.id == song.id for s in [*self.queue, self.current] if s):
                failed += 1
                continue
            self.queue.append(song)
            self.wake.set()
            self.changed()
            added += 1
        if not added:
            raise Rejected(last_error or "Couldn't add any songs from that playlist.")
        label = {"spotify-playlist": "Spotify", "youtube-playlist": "YouTube",
                 "soundcloud-playlist": "SoundCloud"}.get(kind, kind)
        log.info("Queued %d of %d songs from %s playlist %s", added, len(tracks), label, name)
        note = f" Viewers can add {limit} at a time." if limit < min(len(tracks), MAX_QUEUE) else ""
        return f"Queued {added} of {len(tracks)} songs from {label} playlist '{name}'.{note}"

    async def look_up(self, requests):
        """Runs twice, for self.inbox and self.playlists, so playlists don't hold up songs."""
        ytdlp_priority.set(PLAYLIST if requests is self.playlists else REQUEST)
        while True:
            user, kind, id_, reply, playlist_max = await requests.get()
            try:
                if kind == "spotify" and id_.startswith(("http://", "https://")):
                    kind, id_ = await expand_spotify_link(self.http_session, id_)
                elif kind == "soundcloud" and id_.startswith(("http://", "https://")):
                    host = (urlsplit(id_).hostname or "").lower().removeprefix("www.")
                    if host in ("on.soundcloud.com", "snd.sc", "soundcloud.app.goo.gl"):
                        kind, id_ = await expand_soundcloud_link(self.http_session, id_)
                if kind.endswith("-playlist") and requests is self.inbox:
                    self.pending.append(user)  # still pending, "finally" removes one
                    self.playlists.put_nowait((user, kind, id_, reply, playlist_max))
                    continue
                if kind.endswith("-playlist"):
                    answer = await self.add_playlist(user, kind, id_, playlist_max)
                else:
                    song = await resolve(self.http_session, kind, id_, user)
                    if not self.vc:
                        raise Rejected("Song requests are closed.")
                    if self.song_blocked(song):
                        raise Rejected("That song is blocked.")
                    if any(s.id == song.id for s in [*self.queue, self.current] if s):
                        raise Rejected("That song is already queued.")
                    self.queue.append(song)
                    self.wake.set()
                    n = len(self.queue)
                    starts = "now" if n == 1 and not self.current else self.wait_text(n - 1)
                    answer = f"Queued #{n}: {song.title}, plays {starts}."
            except Rejected as e:
                answer = str(e)
            except Exception:
                log.exception("Lookup failed for %s %s", kind, id_)
                answer = "Couldn't look up that song."
            finally:
                self.pending.remove(user)
                self.changed()
            reply(answer)

    async def play_loop(self):
        while True:
            if not self.queue:
                if self.autoplay and self.vc and not self.leaving:
                    if self.upcoming:
                        self.queue.append(self.upcoming.popleft())
                        continue
                    self.fill_upcoming()  # wakes this loop when it has a song
                self.wake.clear()
                await self.wake.wait()
                continue
            if self.leaving or not (self.vc and self.vc.is_connected()):
                await asyncio.sleep(2)
                continue
            song = self.current = self.queue.popleft()
            self.ending = None
            self.votes.clear()
            try:
                await self.play(song)
            except Exception:
                log.exception("Skipping %s", song.title)
                if song.user == "autoplay":
                    self.autoplay_failed(song)
                self.ending = self.ending or "failed"  # don't loop a song that can't play
                await asyncio.sleep(1)
            finally:
                self.current = None
            self.after_song(song)
            self.changed()

    def after_song(self, song):
        """Put the finished song where the buttons say it should go."""
        if self.ending == "previous":
            self.queue.appendleft(song)
            if self.history:
                before = self.history.pop()
                if self.queue[-1] is before:  # looping the queue had moved it to the end
                    self.queue.pop()
                self.queue.appendleft(before)
        elif self.ending == "leave" or self.ending is None and self.loop_mode == "song":
            self.queue.appendleft(song)
        elif self.ending in (None, "skip"):
            self.history.append(song)
            if self.loop_mode == "queue":
                self.queue.append(song)

    def next_song(self):
        """What plays after the current song, or None when that isn't known (yet)."""
        if self.loop_mode == "song" or (self.loop_mode == "queue" and not self.queue):
            return self.current
        if self.queue:
            return self.queue[0]
        return self.upcoming[0] if self.autoplay and self.upcoming else None

    def remember(self, song):
        """Note a song that starts playing, for autoplay."""
        record = song_record(song)
        if not self.heard or self.heard[-1] != record:
            self.heard.append(record)
        if song.user == "autoplay":
            self.failures = 0
        elif not self.requested or self.requested[-1] != record:
            self.requested.append(record)
            for artist in autoplay.artist_keys(record["artist"]):
                self.disliked.pop(artist, None)
            self.outdate_upcoming()

    def outdate_upcoming(self):
        self.upcoming.clear()
        self.fill_round += 1
        self.fill_after = 0

    def fill_upcoming(self):
        """Line up songs for autoplay in the background, if there's room."""
        if ((self.filling and not self.filling.done()) or len(self.upcoming) >= UPCOMING
                or time.monotonic() < self.fill_after or not self.requested):
            return
        self.filling = asyncio.create_task(self._fill_upcoming())

    async def _fill_upcoming(self):
        ytdlp_priority.set(AUTOPLAY)
        try:
            done = -1
            while done != self.fill_round:  # again if a request came in meanwhile
                done = self.fill_round
                await self.line_up(done)
        except Exception:
            log.exception("Autoplay failed")
        if len(self.upcoming) < UPCOMING:
            self.rest_autoplay()

    def rest_autoplay(self):
        self.fill_after = time.monotonic() + AUTOPLAY_RETRY
        asyncio.get_running_loop().call_later(AUTOPLAY_RETRY + 1, self.wake.set)

    def autoplay_failed(self, song):
        """An autoplay song can't be fetched: use another one, but don't keep hammering YouTube."""
        self.unplayable.add(song_record(song)["video"])
        self.upcoming = deque(s for s in self.upcoming if s is not song)
        self.failures += 1
        if self.failures >= 3:
            log.warning("Autoplay: %s songs in a row failed, waiting %s seconds", self.failures, AUTOPLAY_RETRY)
            self.upcoming.clear()
            self.rest_autoplay()
        self.changed()

    async def fetch(self, song, folder):
        try:
            return await download_audio(song, folder)
        except Rejected:
            # Autoplay songs weren't looked up, so Invidious hasn't been tried yet.
            if song.user != "autoplay" or song.stream_url:
                raise
            d = await invidious_video(self.http_session, song_record(song)["video"])
            song.stream_url, song.stream_opus = d.get("stream_url") or "", bool(d.get("stream_opus"))
            if not song.stream_url:
                raise
            return await download_audio(song, folder)

    async def similar(self, record):
        """Songs similar to a record, or [] when YouTube has nothing."""
        try:
            video = record["video"]
            if not video:  # from SoundCloud: use the same song on YouTube
                found = await youtube_search(f"{record['name']} {record['artist']}".strip(), 1)
                video = found[0]["id"] if found else ""
            if video and video not in self.radios:
                if len(self.radios) >= 50:
                    self.radios.pop(next(iter(self.radios)))
                self.radios[video] = await autoplay.radio(run_ytdlp, video)
            return self.radios.get(video, [])
        except (Rejected, ValueError, KeyError) as e:
            log.info("Autoplay found nothing like %s: %s", record["title"], e)
            return []

    async def line_up(self, fill_round):
        # One after another: each lookup is a yt-dlp process.
        lists = [await self.similar(r) for r in reversed(self.requested)]
        allowed = set().union(*(autoplay.kinds(r["title"]) for r in self.requested))
        widened = False
        for _ in range(12):
            if len(self.upcoming) >= UPCOMING or not self.autoplay or fill_round != self.fill_round:
                return
            played = [*self.heard, *map(song_record, self.upcoming)]
            choice = autoplay.pick(lists, played, self.skipped, self.disliked, self.unplayable,
                                   MAX_MINUTES * 60, allowed)
            if not choice:
                if widened:
                    return
                widened = True  # everything near the requests was played: go one step further
                lists += [await self.similar(r) for r in list(self.heard)[-3:]]
                continue
            # No lookup here: only the song that's up next gets fetched, by preload_next().
            vid = choice["video"]
            song = Song(f"youtube:{vid}", choice["title"], int(choice["seconds"]),
                        f"https://www.youtube.com/watch?v={vid}", True, "autoplay",
                        clean_title(choice["name"]), re.sub(r"VEVO$", "", choice["artist"]))
            if self.song_blocked(song):
                self.unplayable.add(vid)
                continue
            self.upcoming.append(song)
            self.wake.set()
            self.changed()

    def swap_next(self, song_id):
        """Play another lined up song next, or drop the next one for a new find.
        False when the choice is outdated."""
        if self.queue or not self.upcoming:
            return False
        if song_id == "another":
            self.unplayable.add(song_record(self.upcoming.popleft())["video"])
        else:
            song = next((s for s in self.upcoming if s.id == song_id), None)
            if not song:
                return False
            self.upcoming.remove(song)
            self.upcoming.appendleft(song)
        self.changed()
        return True

    def preload_next(self):
        """Download the next song while the current one plays, so there's no gap."""
        if not self.source:
            return
        if self.autoplay and not self.queue and self.loop_mode == "off":
            self.fill_upcoming()
        song = self.next_song()
        if self.preload and self.preload[0] is song:
            return
        self.drop_preload()
        if not song or song is self.current:
            return
        folder = tempfile.mkdtemp(prefix="songbot-")
        task = asyncio.create_task(self.fetch(song, folder))
        self.preload = (song, folder, task)

        def check(task):
            if not task.cancelled() and task.exception() and any(s is song for s in self.upcoming):
                log.info("Autoplay can't use %s: %s", song.title, task.exception())
                self.autoplay_failed(song)
        task.add_done_callback(check)

    def drop_preload(self):
        if not self.preload:
            return
        _, folder, task = self.preload
        self.preload = None
        task.cancel()

        async def clean():
            await asyncio.gather(task, return_exceptions=True)
            shutil.rmtree(folder, ignore_errors=True)
        self.closing.append(asyncio.create_task(clean()))

    async def announce(self, song):
        """While the channel is live, tell Kick chat what's playing. Discord has the panel."""
        if not (self.kick and self.announcements) or self.announced == song.id:  # not again when looping
            return
        if not await kick_live(self.http_session, self.slug) or self.current is not song:
            return
        self.announced = song.id
        by = f", requested by @{user}" if (user := self.kick_user(song)) else ""
        try:
            self.outbox.put_nowait(f"Now playing: {self.song_line(song)}{by}")
        except asyncio.QueueFull:
            pass

    async def play(self, song):
        if self.preload and self.preload[0] is song:
            _, folder, download = self.preload
            self.preload = None
        else:
            folder = tempfile.mkdtemp(prefix="songbot-")
            download = asyncio.create_task(self.fetch(song, folder))
        panel = None
        try:
            self.path, self.opus = await download
            if self.ending:  # skipped while downloading
                return
            source = self.make_source(0)
            done = asyncio.Event()
            loop = asyncio.get_running_loop()

            def after(error):
                if error:
                    log.warning("Playback error: %s", error)
                loop.call_soon_threadsafe(done.set)

            self.source = source
            self.vc.play(source, after=after)
            self.checking = asyncio.create_task(self.check_voice(self.vc._connection))
            log.info("Playing %s (by %s)", song.title, song.user)
            self.remember(song)
            self.announcing = asyncio.create_task(self.announce(song))
            self.changed()
            try:
                panel = self.panel = await self.channel.send(
                    "Now playing: " + describe(song), embed=self.panel_embed(), view=Panel(self))
            except discord.HTTPException as e:
                log.warning("Can't post in Discord channel: %s", e)
            await done.wait()
        finally:
            closing, self.closing = self.closing, []
            if self.source:
                closing.append(asyncio.to_thread(self.source.cleanup))
            self.source = self.panel = None
            await asyncio.gather(*closing, return_exceptions=True)  # they hold the file open
            shutil.rmtree(folder, ignore_errors=True)
            if panel:
                try:
                    await panel.edit(embed=None, view=None)  # only the current song has buttons
                except discord.HTTPException as e:
                    log.warning("Can't close the player panel: %s", e)

    async def check_voice(self, conn):
        """Log whether sound can reach Discord: encryption state and UDP round trips."""
        replies = 0

        def received(data):
            nonlocal replies
            replies += data[:2] == b"\0\2"

        try:
            await asyncio.sleep(2)
            conn.add_socket_listener(received)
            try:
                for _ in range(20):  # Discord answers each of these "IP discovery" packets
                    conn.send_packet(struct.pack(">HHI66x", 1, 70, conn.ssrc))
                    await asyncio.sleep(0.1)
                await asyncio.sleep(1)
            finally:
                conn.remove_socket_listener(received)
            log.info("Voice check: encryption %s (version %s), %s/20 test packets answered, %s frames sent",
                     "ready" if conn.can_encrypt else "NOT ready", conn.dave_protocol_version,
                     replies, self.source.frames if self.source else 0)
        except Exception as e:
            log.warning("Voice check failed: %r", e)


RECORD = ("video", "title", "name", "artist")


def song_record(song):
    """The part of a Song that autoplay remembers."""
    m = re.search(r"youtube\.com/watch\?v=([\w-]{11})", song.url)
    return dict(zip(RECORD, (m[1] if m else "", song.title, song.name or song.title, song.artist)))


def progress_bar(position, seconds, width=20):
    position = max(0, min(int(position), seconds))
    dot = position * (width - 1) // max(1, seconds)
    bar = "\u2501" * dot + "\u25cf" + "\u2500" * (width - 1 - dot)
    # Code style: every character is equally wide, so the bar doesn't change length.
    return f"`{position // 60}:{position % 60:02} {bar} {seconds // 60}:{seconds % 60:02}`"


def describe(song, width=200):
    esc = discord.utils.escape_markdown
    return (f"**{esc(song.title[:width])}** ({song.seconds // 60}:{song.seconds % 60:02}), "
            f"requested by {esc(song.user)}")


def add_commands(bot):
    def command(name, text, mods_only=False):
        def deco(f):
            if mods_only:  # adjustable per role in Server Settings > Integrations
                f = app_commands.default_permissions(manage_messages=True)(f)
            bot.tree.command(name=name, description=text)(app_commands.guild_only(f))
        return deco

    def name_of(i):
        return i.user.name + DISCORD_TAG

    async def ensure_voice(i):
        """Connect the bot to the caller's voice channel. Returns an error text or None."""
        if not i.user.voice or not i.user.voice.channel:
            return "Join a voice channel first."
        # ponytail: one server at a time; one queue per server if ever needed
        if bot.vc and bot.guild != i.guild:
            return "Already playing in another server."
        target = i.user.voice.channel
        try:
            if bot.vc:
                if bot.vc.channel != target:
                    await bot.vc.move_to(target)
            else:
                await target.connect(timeout=30, self_deaf=True)
        except (TimeoutError, discord.DiscordException) as e:
            log.warning("Voice connect failed: %r", e)
            return "Couldn't connect to voice. Check the bot's log."
        bot.guild, bot.channel = i.guild, i.channel
        bot.wake.set()
        return None

    async def request_from_discord(i, text):
        await i.response.defer()
        if error := await ensure_voice(i):
            return await i.followup.send(error, ephemeral=True)
        answer = asyncio.get_running_loop().create_future()
        bot.request(name_of(i), text.strip(), answer.set_result, i.permissions.manage_messages)
        await i.followup.send(discord.utils.escape_markdown(await answer))

    @command("join", "Bring the bot into your voice channel and take song requests")
    async def join(i: discord.Interaction):
        await i.response.defer()
        if error := await ensure_voice(i):
            return await i.followup.send(error, ephemeral=True)
        await i.followup.send(
            f"Taking requests from kick.com/{bot.slug}: `!sr <song name or link>` — "
            "or use `/play` and `/sr` here in Discord.")

    @command("sr", "Request a song or playlist (joins your voice channel)")
    async def sr(i: discord.Interaction, song: str):
        await request_from_discord(i, song)

    @command("play", "Join your voice channel and play a song or playlist")
    async def play(i: discord.Interaction, song: str):
        await request_from_discord(i, song)

    @command("song", "Name and singer of the current song")
    async def song(i: discord.Interaction):
        await i.response.send_message(discord.utils.escape_markdown(bot.song()))

    @command("when", "When does your song play?")
    async def when(i: discord.Interaction):
        await i.response.send_message(bot.when(name_of(i)), ephemeral=True)

    @command("remove", "Remove your last waiting song, or as a mod any song by its number")
    async def remove(i: discord.Interaction, number: int | None = None):
        if number is not None and not i.permissions.manage_messages:
            return await i.response.send_message("Only mods can remove songs by number.", ephemeral=True)
        await i.response.send_message(discord.utils.escape_markdown(
            bot.remove(name_of(i)) if number is None else bot.remove_number(number)))

    @command("settings", "Change the limits while the bot is running", mods_only=True)
    async def settings(i: discord.Interaction):
        view = SettingsView(bot)
        await i.response.send_message(embed=view.embed(), view=view, ephemeral=True)

    @command("requests", "Open or close song requests; mods can always request", mods_only=True)
    async def requests(i: discord.Interaction, is_open: bool):
        await i.response.send_message(bot.open_requests(is_open))

    @command("block", "Stop someone from requesting songs", mods_only=True)
    async def block(i: discord.Interaction, name: str):
        await i.response.send_message(discord.utils.escape_markdown(bot.block(name)))

    @command("unblock", "Let someone request songs again", mods_only=True)
    async def unblock(i: discord.Interaction, name: str):
        await i.response.send_message(discord.utils.escape_markdown(bot.unblock(name)))

    @command("blocksong", "Block the current song, or a waiting one by its number", mods_only=True)
    async def blocksong(i: discord.Interaction, number: int | None = None):
        await i.response.send_message(discord.utils.escape_markdown(
            bot.block_song("" if number is None else str(number))))

    @command("unblocksong", "Allow a blocked song again, by its number in /blocked", mods_only=True)
    async def unblocksong(i: discord.Interaction, number: int):
        await i.response.send_message(discord.utils.escape_markdown(bot.unblock_song(number)))

    @command("blocked", "Show blocked people and songs", mods_only=True)
    async def blocked(i: discord.Interaction):
        esc = discord.utils.escape_markdown
        lines = ["People: " + (esc(", ".join(bot.blocked_users)) or "none"), "Songs:"]
        lines += [f"{n}. {esc(b['title'][:80])}" for n, b in enumerate(bot.blocked_songs, 1)] or ["none"]
        await i.response.send_message("\n".join(lines)[:2000], ephemeral=True)

    @command("voteskip", "Vote to skip the current song")
    async def voteskip(i: discord.Interaction):
        if not (bot.vc and i.user.voice and i.user.voice.channel == bot.vc.channel):
            return await i.response.send_message("Join the bot's voice channel to vote.", ephemeral=True)
        await i.response.send_message(bot.vote(("discord", i.user.id)))

    @command("skip", "Skip the current song without a vote", mods_only=True)
    async def skip(i: discord.Interaction):
        await i.response.send_message(bot.skip())

    @command("pause", "Pause or resume")
    async def pause(i: discord.Interaction):
        await i.response.send_message(bot.toggle_pause())

    @command("queue", "Show the song queue")
    async def show_queue(i: discord.Interaction):
        await i.response.send_message(bot.queue_text())

    @command("clear", "Empty the queue; the current song keeps playing", mods_only=True)
    async def clear(i: discord.Interaction):
        bot.clear_queue()
        await i.response.send_message("Queue cleared.")

    @command("stop", "Clear the queue and leave voice", mods_only=True)
    async def stop(i: discord.Interaction):
        await i.response.defer()
        await bot.stop_all()
        await i.followup.send("Stopped.")


def load_env(path):
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, eq, value = line.partition("=")
            if eq and not key.lstrip().startswith("#") and value.strip():
                os.environ[key.strip()] = value.strip().strip("\"'")


def setup_proxy():
    """PROXY from .env, else the proxy Windows/the terminal already uses."""
    proxy = os.getenv("PROXY") or getproxies().get("https")
    if proxy:
        # Read by aiohttp, yt-dlp and ffmpeg.
        os.environ["HTTP_PROXY"] = os.environ["HTTPS_PROXY"] = proxy
        log.info("Using a proxy")
    return proxy


def main():
    discord.utils.setup_logging(level=logging.INFO)
    load_env(HERE / ".env")
    runtimes = ytdlp_js_runtimes()
    if runtimes:
        log.info("yt-dlp JavaScript runtimes: %s", ", ".join(runtimes[1::2]))
    else:
        log.warning("No Deno/Node/Bun found. Deno is needed for YouTube's bot check.")
    token, slug = os.getenv("DISCORD_TOKEN"), os.getenv("KICK_CHANNEL", "")
    slug = slug.rstrip("/").rsplit("/", 1)[-1].lower()
    if not token or not re.fullmatch(r"[\w-]+", slug):
        sys.exit("Fill in DISCORD_TOKEN and KICK_CHANNEL in the .env file first.")
    bot = Bot(slug, setup_proxy())
    bot.load_state(DATA / "state.json")
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
