"""Run: .venv\\Scripts\\python -m unittest"""
import asyncio
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import discord

import autoplay
import bot
import kick_chat
import overlay
import panel

bot.SAVED_BYTES = 0  # tests that save songs use their own folder
bot.SAVED_FOLDER = Path(tempfile.gettempdir()) / "songbot-test-none"

VID = "dQw4w9WgXcQ"
TRACK = "4uLU6hMCjMI75M1A2tKUQC"
PLAYLIST = "5WN9VE88eUOnKmKItJBuUi"
YT_PLAYLIST = "PLt5yu3-wZAlSLRHmI1qNm0wjyVNWw1pCU"
SC_PLAYLIST = "https://soundcloud.com/the-concept-band/sets/the-royal-concept-ep"


class Parse(unittest.TestCase):
    def test_accepted(self):
        for link in (f"https://www.youtube.com/watch?v={VID}&list=PLx&t=5",
                     f"https://youtu.be/{VID}?si=abc", f"youtu.be/{VID}",
                     f"https://music.youtube.com/watch?v={VID}",
                     f"https://m.youtube.com/shorts/{VID}"):
            self.assertEqual(bot.parse_link(link), ("youtube", VID), link)
        for link in (f"https://open.spotify.com/track/{TRACK}?si=x",
                     f"https://open.spotify.com/intl-de/track/{TRACK}",
                     f"https://open.spotify.com/embed/track/{TRACK}",
                     f"spotify:track:{TRACK}"):
            self.assertEqual(bot.parse_link(link), ("spotify", TRACK), link)
        for link in (f"https://open.spotify.com/playlist/{PLAYLIST}?si=x",
                     f"https://open.spotify.com/intl-de/playlist/{PLAYLIST}",
                     f"https://open.spotify.com/embed/playlist/{PLAYLIST}",
                     f"spotify:playlist:{PLAYLIST}"):
            self.assertEqual(bot.parse_link(link), ("spotify-playlist", PLAYLIST), link)
        self.assertEqual(bot.parse_link("https://spotify.link/abc123"),
                         ("spotify", "https://spotify.link/abc123"))
        for link in (f"https://www.youtube.com/playlist?list={YT_PLAYLIST}",
                     f"https://music.youtube.com/playlist?list={YT_PLAYLIST}",
                     f"youtube.com/playlist?list={YT_PLAYLIST}"):
            self.assertEqual(bot.parse_link(link), ("youtube-playlist", YT_PLAYLIST), link)
        for link, expected in (
            ("https://soundcloud.com/forss/flickermood?si=x", "https://soundcloud.com/forss/flickermood"),
            ("https://m.soundcloud.com/forss/flickermood/", "https://soundcloud.com/forss/flickermood"),
            ("soundcloud.com/forss/flickermood", "https://soundcloud.com/forss/flickermood"),
            ("https://on.soundcloud.com/abc123", "https://on.soundcloud.com/abc123"),
            ("https://soundcloud.com/forss/flickermood/s-secret", "https://soundcloud.com/forss/flickermood/s-secret"),
        ):
            self.assertEqual(bot.parse_link(link), ("soundcloud", expected), link)
        self.assertEqual(bot.parse_link(SC_PLAYLIST), ("soundcloud-playlist", SC_PLAYLIST))

    def test_ignored(self):
        for link in ("", "never", f"https://evil.com/watch?v={VID}",
                     f"https://youtube.com.evil.com/watch?v={VID}",
                     "https://youtu.be/--exec=calc", "http://[bad",
                     "https://www.youtube.com/playlist",
                     f"https://open.spotify.com/album/{TRACK}",
                     "https://soundcloud.com/forss",
                     "https://soundcloud.com/forss/likes",
                     "https://soundcloud.com/forss/sets",
                     "https://soundcloud.com.evil.com/forss/flickermood"):
            self.assertIsNone(bot.parse_link(link), link)


class Names(unittest.TestCase):
    def test_split_title(self):
        for d, want in (
            ({"title": "x", "track": "Hello", "artists": ["Adele"]}, ("Hello", "Adele")),
            ({"title": "Rick Astley - Never Gonna Give You Up (Official Video) (4K Remaster)"},
             ("Never Gonna Give You Up", "Rick Astley")),
            ({"title": "Hello", "uploader": "Adele - Topic"}, ("Hello", "Adele")),
            ({"title": "Alive (Live)", "uploader": None}, ("Alive (Live)", "")),
        ):
            self.assertEqual(bot.split_title(d), want)

    def test_match_score(self):
        track = dict(name="Never Gonna Give You Up", artists=["Rick Astley"], seconds=214)
        good = dict(title="Rick Astley - Never Gonna Give You Up (Official Video)",
                    channel="Rick Astley", duration=214)
        bad = dict(title="Never Gonna Give You Up (Live Cover)", channel="Somebody",
                   duration=214, live_status="is_live")
        wrong = dict(title="A Totally Different Song", channel="Nobody", duration=90)
        self.assertGreater(bot.match_score(good, **track), bot.match_score(bad, **track))
        self.assertGreater(bot.match_score(good, **track), bot.match_score(wrong, **track))


class Sources(unittest.IsolatedAsyncioTestCase):
    async def test_youtube_and_soundcloud(self):
        targets = []

        async def fake_ytdlp(target):
            targets.append(target)
            return {
                "id": VID if target.startswith("https://www.youtube.com/") else "293",
                "title": "Song", "duration": 120, "live_status": "not_live",
                "acodec": "opus", "track": "Song", "artists": ["Artist"],
                "webpage_url": target,
            }

        with mock.patch.object(bot, "ytdlp", fake_ytdlp):
            youtube = await bot.resolve(None, "youtube", VID, "a")
            soundcloud = await bot.resolve(
                None, "soundcloud", "https://soundcloud.com/forss/flickermood", "a")
        self.assertEqual(targets, [f"https://www.youtube.com/watch?v={VID}",
                                   "https://soundcloud.com/forss/flickermood"])
        self.assertEqual(youtube.id, f"youtube:{VID}")
        self.assertEqual(soundcloud.id, "soundcloud:293")
        self.assertEqual(youtube.name, "Song")

    async def test_name_search_uses_youtube_search(self):
        queries = []

        async def fake_match(name, artists, seconds):
            queries.append((name, artists, seconds))
            return {"id": VID, "title": "Rick Astley - Never Gonna Give You Up",
                    "duration": 213, "live_status": "not_live", "acodec": "opus",
                    "track": "Never Gonna Give You Up", "artists": ["Rick Astley"],
                    "webpage_url": "https://www.youtube.com/watch?v=" + VID}

        with mock.patch.object(bot, "find_youtube", fake_match):
            song = await bot.resolve(None, "search", "Rick Astley Never Gonna Give You Up", "a")
        self.assertEqual(queries, [("Rick Astley Never Gonna Give You Up", [], 0)])
        self.assertEqual(song.id, f"youtube:{VID}")
        self.assertEqual(song.url, "https://www.youtube.com/watch?v=" + VID)
        self.assertEqual((song.name, song.artist), ("Never Gonna Give You Up", "Rick Astley"))

    async def test_youtube_falls_back_to_invidious(self):
        d = {"id": VID, "title": "Rick Astley - Never Gonna Give You Up",
             "duration": 213, "live_status": "not_live", "acodec": "opus",
             "uploader": "Rick Astley",
             "webpage_url": "https://www.youtube.com/watch?v=" + VID,
             "stream_url": "https://invidious.example/latest_version?id=" + VID + "&itag=251&local=true",
             "stream_opus": True}
        invidious = mock.AsyncMock(return_value=d)

        async def blocked(target):
            raise bot.Rejected("YouTube is blocking the bot")

        with mock.patch.object(bot, "ytdlp", blocked), \
                mock.patch.object(bot, "invidious_video", invidious):
            song = await bot.resolve(None, "youtube", VID, "a")
        invidious.assert_awaited_once_with(None, VID)
        self.assertEqual(song.stream_url, d["stream_url"])
        self.assertTrue(song.stream_opus)

    async def test_search_falls_back_to_invidious(self):
        d = {"id": VID, "title": "Rick Astley - Never Gonna Give You Up",
             "duration": 213, "live_status": "not_live", "acodec": "opus",
             "uploader": "Rick Astley",
             "webpage_url": "https://www.youtube.com/watch?v=" + VID,
             "stream_url": "https://invidious.example/stream", "stream_opus": True}

        async def no_match(*args, **kwargs):
            raise bot.Rejected("no match")

        async def invidious(http, query, name, artists, seconds):
            self.assertEqual((query, name, artists, seconds), (query, query, [], 0))
            return d

        with mock.patch.object(bot, "find_youtube", no_match), \
                mock.patch.object(bot, "find_soundcloud", no_match), \
                mock.patch.object(bot, "find_invidious", invidious):
            song = await bot.resolve(None, "search", "Rick Astley Never Gonna Give You Up", "a")
        self.assertEqual(song.id, f"youtube:{VID}")
        self.assertEqual(song.stream_url, d["stream_url"])

    async def test_spotify_picks_the_closest_youtube_version(self):
        async def fake_track(http, track_id):
            return "Song", ["Artist"], 200

        async def fake_search(query, limit=6):
            return [
                {"id": "wrongwrongw", "title": "Cover of Song", "channel": "Random",
                 "duration": 200},
                {"id": "rightright1", "title": "Artist - Song (Official Audio)",
                 "channel": "Artist - Topic", "duration": 201},
            ]

        async def fake_ytdlp(target):
            return {"id": target.rsplit("=", 1)[1],
                    "title": "Artist - Song (Official Audio)", "duration": 201,
                    "live_status": "not_live", "acodec": "opus",
                    "track": "Song", "artists": ["Artist"], "webpage_url": target}

        with mock.patch.object(bot, "spotify_track", fake_track), \
                mock.patch.object(bot, "youtube_search", fake_search), \
                mock.patch.object(bot, "ytdlp", fake_ytdlp):
            song = await bot.resolve(None, "spotify", TRACK, "a")
        self.assertEqual(song.id, "spotify:" + TRACK)
        self.assertEqual(song.url, "https://www.youtube.com/watch?v=rightright1")
        self.assertEqual((song.name, song.artist), ("Song", "Artist"))

    async def test_spotify_falls_back_to_soundcloud(self):
        async def fake_track(http, track_id):
            return "Song", ["Artist"], 200

        async def no_youtube(query, limit=6):
            return []

        async def fake_soundcloud(query, limit=6):
            return [{"id": "293", "title": "Artist - Song", "uploader": "Artist",
                     "duration": 200,
                     "webpage_url": "https://soundcloud.com/artist/song"}]

        async def fake_ytdlp(target):
            return {"id": "293", "title": "Artist - Song", "duration": 200,
                    "live_status": None, "acodec": "mp4a.40.2",
                    "track": "Song", "artists": ["Artist"], "webpage_url": target}

        with mock.patch.object(bot, "spotify_track", fake_track), \
                mock.patch.object(bot, "youtube_search", no_youtube), \
                mock.patch.object(bot, "soundcloud_search", fake_soundcloud), \
                mock.patch.object(bot, "ytdlp", fake_ytdlp):
            song = await bot.resolve(None, "spotify", TRACK, "a")
        self.assertEqual(song.id, "spotify:" + TRACK)
        self.assertEqual(song.url, "https://soundcloud.com/artist/song")

    async def test_soundcloud_drm_falls_back_to_youtube(self):
        sc_link = "https://soundcloud.com/rick-astley-official/never-gonna-give-you-up"
        lookups = []

        async def fake_ytdlp(target):
            if target == sc_link:
                raise bot.Rejected("This video is DRM protected")
            return {}

        async def fake_match(name, artists, seconds):
            lookups.append((name, artists, seconds))
            return {"id": VID, "title": "Rick Astley - Never Gonna Give You Up",
                    "duration": 213, "live_status": "not_live", "acodec": "opus",
                    "uploader": "Rick Astley", "webpage_url":
                    "https://www.youtube.com/watch?v=" + VID}

        with mock.patch.object(bot, "ytdlp", fake_ytdlp), \
                mock.patch.object(bot, "soundcloud_track",
                                  mock.AsyncMock(return_value=("Never Gonna Give You Up", "Rick Astley"))), \
                mock.patch.object(bot, "find_youtube", fake_match):
            song = await bot.resolve(None, "soundcloud", sc_link, "a")
        self.assertEqual(lookups, [("Never Gonna Give You Up", ["Rick Astley"], 0)])
        self.assertEqual(song.id, "soundcloud:" + sc_link)
        self.assertEqual(song.url, "https://www.youtube.com/watch?v=" + VID)
        self.assertEqual((song.name, song.artist), ("Never Gonna Give You Up", "Rick Astley"))


class YtdlpRetry(unittest.IsolatedAsyncioTestCase):
    async def test_bot_check_retries_with_alternate_player(self):
        calls = []

        async def fake_process(args, timeout):
            calls.append(args)
            if len(calls) == 1:
                return 1, "", "ERROR: Sign in to confirm you're not a bot"
            return 0, "played", ""

        with mock.patch.object(bot, "run_ytdlp_process", fake_process), \
                mock.patch.object(bot, "ytdlp_cookies", lambda: ["--cookies", "cookies.txt"]), \
                mock.patch.object(bot, "ytdlp_js_runtimes", lambda: ["--js-runtimes", "deno"]):
            self.assertEqual(await bot.run_ytdlp(
                "--print", "%(title)s", "--", "https://youtu.be/" + VID), "played")
        self.assertEqual(len(calls), 2)
        self.assertIn("--cookies", calls[0])
        self.assertIn("--js-runtimes", calls[0])
        self.assertNotIn("--extractor-args", calls[0])
        self.assertIn(bot.ALTERNATE_YOUTUBE_CLIENTS, calls[1])
        self.assertEqual(calls[1][-1], "https://youtu.be/" + VID)


class OneYtdlpAtATime(unittest.IsolatedAsyncioTestCase):
    async def test_order(self):
        running, most, order = 0, 0, []

        async def fake(args, timeout):
            nonlocal running, most
            running += 1
            most = max(most, running)
            try:
                await asyncio.sleep(0.02)
                order.append(args)
            finally:
                running -= 1

        async def job(name, priority):
            bot.ytdlp_priority.set(priority)
            await bot.run_ytdlp_process(name, 1)

        with mock.patch.object(bot, "_run_ytdlp_process", fake), mock.patch.object(bot, "ytdlp_turns", bot.Turns()):
            tasks = {}
            for name, priority in (("first", bot.AUTOPLAY), ("autoplay", bot.AUTOPLAY), ("playlist", bot.PLAYLIST),
                                   ("gone", bot.DOWNLOAD), ("request", bot.REQUEST), ("download", bot.DOWNLOAD)):
                tasks[name] = asyncio.create_task(job(name, priority))
            await asyncio.sleep(0.01)
            tasks["gone"].cancel()  # while waiting
            await asyncio.sleep(0.02)
            tasks["download"].cancel()  # while running
            await asyncio.gather(*tasks.values(), return_exceptions=True)
            self.assertEqual((order, most), (["first", "request", "playlist", "autoplay"], 1))
            await asyncio.wait_for(job("later", bot.AUTOPLAY), 1)  # free again
            # cancelled in the moment it gets its turn
            await bot.ytdlp_turns.__aenter__()
            unlucky = asyncio.create_task(job("unlucky", bot.REQUEST))
            await asyncio.sleep(0)
            await bot.ytdlp_turns.__aexit__()
            unlucky.cancel()
            await asyncio.gather(unlucky, return_exceptions=True)
            await asyncio.wait_for(job("last", bot.AUTOPLAY), 1)
        self.assertEqual(order[-2:], ["later", "last"])

    async def test_download_reuses_lookup(self):
        url = "https://www.youtube.com/watch?v=" + VID
        full = {"id": VID, "title": "T", "duration": 5, "webpage_url": url, "format_id": "251", "acodec": "opus",
                "description": "long", "formats": [{"format_id": "18"}, {"format_id": "251", "url": "u"}]}
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(bot.lookups, clear=True), \
                mock.patch.object(bot, "run_ytdlp", mock.AsyncMock(return_value=json.dumps(full))) as run:
            song = await bot.resolve(None, "youtube", VID, "a")
            audio = Path(folder) / "audio.webm"
            audio.write_bytes(b"0")
            run.return_value = json.dumps({"filepath": str(audio), "acodec": "opus"})
            self.assertEqual(await bot.download_audio(song, folder), (audio, True))
            saved = json.loads(Path(run.await_args.args[-1]).read_text("utf-8"))
            self.assertEqual((run.await_args.args[-2], saved["formats"], "description" in saved),
                             ("--load-info-json", [full["formats"][1]], False))
            # refused address: looks it up again
            run.side_effect = [bot.Rejected("403"), run.return_value]
            self.assertEqual(await bot.download_audio(song, folder), (audio, True))
            self.assertEqual((run.await_args.args[-2:], bot.lookups), (("--", url), {}))
            run.side_effect = None
            bot.lookups[url] = (bot.time.monotonic() - bot.LOOKUP_SECONDS - 1, saved)  # too old
            await bot.download_audio(song, folder)
            self.assertEqual(run.await_args.args[-2:], ("--", url))


class SavedSongs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.saved = Path(self.root.name) / "songs"
        for name, value in (("SAVED_FOLDER", self.saved), ("SAVED_BYTES", 5000), ("searches", {}), ("lookups", {})):
            patch = mock.patch.object(bot, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def add(self, name, size=1000, age=0):
        path = Path(self.root.name) / "new.webm"
        path.write_bytes(b"x" * size)
        bot.save_song(name, path, {"id": name, "title": name, "acodec": "opus"})
        for file in self.saved.glob(bot.saved_key(name) + "*"):
            bot.os.utime(file, (bot.time.time() - age,) * 2)

    async def test_limit(self):
        for n in range(4):
            self.add(str(n), age=100 - n)
        (self.saved / "mine.txt").write_bytes(b"x" * 9000)  # not ours: not counted or deleted
        folder = Path(self.root.name)
        self.assertEqual(bot.use_saved("0", folder), (folder / "audio.webm", True))  # played again
        self.add("4", 1500)
        self.assertEqual([n for n in range(5) if bot.saved_song(str(n))], [0, 2, 3, 4])
        self.assertLessEqual(sum(f.stat().st_size for f in self.saved.iterdir() if f.name != "mine.txt"), 5200)
        self.assertTrue((self.saved / "mine.txt").exists())
        self.add("big", 6000)
        self.assertIsNone(bot.saved_song("big"))
        (self.saved / (bot.saved_key("4") + ".json")).write_text("{broken")
        self.assertIsNone(bot.saved_song("4"))

    async def test_repeat_needs_no_ytdlp(self):
        url = "https://www.youtube.com/watch?v=" + VID
        info = {"id": VID, "title": "Rick - Up", "duration": 200, "webpage_url": url, "acodec": "opus"}
        calls = []

        async def run(*args, timeout=0):
            calls.append(args)
            if "--flat-playlist" in args:
                return json.dumps({"entries": [{**info, "thumbnails": ["big"]}]})
            if "-J" in args:
                return json.dumps(info)
            path = Path(args[args.index("-o") + 1].replace("%(ext)s", "webm"))
            path.write_bytes(b"audio")
            return json.dumps({**info, "filepath": str(path)})

        with mock.patch.object(bot, "run_ytdlp", run):
            for expected in (3, 3):  # search, lookup, download; then nothing
                song = await bot.resolve(None, "search", "rick up", "a")
                with tempfile.TemporaryDirectory() as folder:
                    path, opus = await bot.download_audio(song, folder)
                    self.assertEqual((path.read_bytes(), path.parent, opus), (b"audio", Path(folder), True))
                self.assertEqual((song.name, song.artist, len(calls)), ("Up", "Rick", expected))


class FakeVoice:
    def __init__(self):
        self.played = []
        self.hold = False  # True: songs keep playing until stop()
        self.after = None
        self._connection = mock.Mock()
        self.channel = mock.Mock(voice_states=dict.fromkeys((1, 2, 3, 4)))
        self.source = None
        self.paused = False

    def is_connected(self):
        return True

    def play(self, source, after):
        self.played.append(source)
        if getattr(source, "broken", False):
            raise RuntimeError("broken song")
        self.after = after
        if not self.hold:
            after(None)

    def stop(self):
        if self.after:
            self.after(None)

    def is_playing(self):
        return not self.paused

    def is_paused(self):
        return self.paused

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    async def disconnect(self, force):
        self.stop()


class FakeSource:
    def __init__(self, path, **options):
        self.url = path
        self.options = options
        self.frames = 0
        self.broken = "broken" in str(path)

    def read(self):
        return b""

    def cleanup(self):
        pass


class Queueing(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = bot.Bot("someone")
        self.bot.http_session = None
        self.voice = FakeVoice()
        self.bot.guild = mock.Mock(voice_client=self.voice)
        self.bot.guild.get_member = lambda n: mock.Mock(bot=n == 99)
        self.bot.channel = mock.AsyncMock()

        async def fake_resolve(_, kind, id_, user):
            id_ = id_.rstrip("_")
            if id_ == "long":
                raise bot.Rejected("too long")
            return bot.Song(id_, id_, 60, id_, True, user, "Name" + id_, "Singer")
        async def fake_download(song, folder):
            path = Path(folder) / (song.url[-11:] + ".webm")
            path.write_bytes(b"0")
            return path, True

        for p in (mock.patch.object(bot, "resolve", fake_resolve),
                  mock.patch.object(bot, "Source", FakeSource),
                  mock.patch.object(bot, "download_audio", fake_download)):
            p.start()
            self.addCleanup(p.stop)

    async def asyncTearDown(self):
        self.bot.drop_preload()
        await asyncio.gather(*self.bot.closing, return_exceptions=True)

    async def run_for(self, *coros, wait=0.05):
        tasks = [asyncio.create_task(c) for c in coros]
        await asyncio.sleep(wait)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def say(self, user, text, mod=False):
        self.bot.on_chat(user, text, mod)

    def sr(self, user, id_):
        self.say(user, f"!sr youtu.be/{id_:_<11}")

    def replies(self):
        out = []
        while not self.bot.outbox.empty():
            out.append(self.bot.outbox.get_nowait())
        return out

    async def test_limits(self):
        self.bot.outbox = asyncio.Queue()
        for user, id_ in (("a", "1"), ("a", "2"), ("a", "3"), ("b", "1"), ("c", "long"), ("b", "4")):
            self.sr(user, id_)
        await self.run_for(self.bot.look_up(self.bot.inbox), self.bot.look_up(self.bot.playlists))
        self.assertEqual([s.id for s in self.bot.queue], ["1", "2", "4"])
        self.assertEqual(self.bot.pending, [])
        self.assertEqual(len(self.replies()), 6)  # every request gets one answer

    async def test_closed_outside_voice(self):
        self.bot.guild = None
        self.sr("a", "1")
        self.assertTrue(self.bot.inbox.empty())
        self.assertEqual(self.replies(), ["@a Song requests are closed."])

    async def test_plain_chat_ignored(self):
        for text in ("", "  ", "hello", f"https://youtu.be/{VID}", f"listen !sr youtu.be/{VID}",
                     f"!srx youtu.be/{VID}"):
            self.say("a", text)
        self.assertEqual(self.replies(), [])
        self.assertTrue(self.bot.inbox.empty())

    async def test_song_name_search(self):
        self.say("a", "!sr   Never Gonna   Give You Up  ")
        self.assertEqual(self.bot.pending, ["a"])
        user, kind, query, *_ = self.bot.inbox.get_nowait()
        self.assertEqual((user, kind, query), ("a", "search", "Never Gonna Give You Up"))
        self.bot.pending.clear()

        self.say("b", "!sr Never Gonna Give You Up")
        await self.run_for(self.bot.look_up(self.bot.inbox), self.bot.look_up(self.bot.playlists))
        self.assertEqual([s.id for s in self.bot.queue], ["Never Gonna Give You Up"])
        self.assertEqual(len(self.replies()), 1)

    async def test_unsupported_link_still_rejected(self):
        self.say("a", "!sr https://example.com/not-a-supported-source")
        self.assertEqual(self.bot.pending, [])
        self.assertEqual(self.replies(), ["@a " + bot.BAD_LINK])

    async def test_spotify_playlist_queues_tracks(self):
        async def fake_playlist(http, playlist_id):
            self.assertEqual(playlist_id, PLAYLIST)
            return "Test playlist", [
                {"id": "a" * 22, "name": "One", "artists": ["Artist"], "seconds": 100},
                {"id": "b" * 22, "name": "Two", "artists": ["Singer"], "seconds": 120},
            ]

        async def fake_track(http, track_id, user, name=None, artists=None, seconds=None):
            return bot.Song("spotify:" + track_id, name, 60, "url", True, user,
                            name, ", ".join(artists))

        answer = asyncio.get_running_loop().create_future()
        self.bot.pending.append("a")
        self.bot.inbox.put_nowait(("a", "spotify-playlist", PLAYLIST, answer.set_result, 50))
        with mock.patch.object(bot, "spotify_playlist", fake_playlist), \
                mock.patch.object(bot, "resolve_spotify", fake_track):
            await self.run_for(self.bot.look_up(self.bot.inbox), self.bot.look_up(self.bot.playlists))
        self.assertEqual([s.id for s in self.bot.queue],
                         ["spotify:" + "a" * 22, "spotify:" + "b" * 22])
        self.assertEqual(answer.result(),
                         "Queued 2 of 2 songs from Spotify playlist 'Test playlist'.")
        self.assertEqual(self.bot.pending, [])

    async def test_youtube_playlist_queues_videos(self):
        async def fake_playlist(http, kind, playlist_id):
            self.assertEqual(kind, "youtube-playlist")
            return "YT list", [
                {"kind": "youtube", "id": VID, "name": "One"},
                {"kind": "youtube", "id": "abcdefghijk", "name": "Two"},
            ]

        answer = asyncio.get_running_loop().create_future()
        self.bot.pending.append("a")
        self.bot.inbox.put_nowait(("a", "youtube-playlist", YT_PLAYLIST, answer.set_result, 50))
        with mock.patch.object(bot, "playlist_tracks", fake_playlist):
            await self.run_for(self.bot.look_up(self.bot.inbox), self.bot.look_up(self.bot.playlists))
        self.assertEqual([s.id for s in self.bot.queue], [VID, "abcdefghijk"])
        self.assertEqual(answer.result(),
                         "Queued 2 of 2 songs from YouTube playlist 'YT list'.")
        self.assertEqual(self.bot.pending, [])

    async def test_soundcloud_playlist_queues_tracks(self):
        async def fake_playlist(http, kind, playlist_id):
            self.assertEqual(kind, "soundcloud-playlist")
            return "SC list", [
                {"kind": "soundcloud", "id": "https://soundcloud.com/a/one"},
                {"kind": "soundcloud", "id": "https://soundcloud.com/a/two"},
            ]

        answer = asyncio.get_running_loop().create_future()
        self.bot.pending.append("a")
        self.bot.inbox.put_nowait(("a", "soundcloud-playlist", SC_PLAYLIST, answer.set_result, 50))
        with mock.patch.object(bot, "playlist_tracks", fake_playlist):
            await self.run_for(self.bot.look_up(self.bot.inbox), self.bot.look_up(self.bot.playlists))
        self.assertEqual([s.id for s in self.bot.queue],
                         ["https://soundcloud.com/a/one", "https://soundcloud.com/a/two"])
        self.assertEqual(answer.result(),
                         "Queued 2 of 2 songs from SoundCloud playlist 'SC list'.")
        self.assertEqual(self.bot.pending, [])

    async def test_plays_in_order(self):
        for n in ("1", "broken", "3"):
            self.sr(n, n)
        await self.run_for(self.bot.look_up(self.bot.inbox), self.bot.look_up(self.bot.playlists), self.bot.play_loop(), wait=1.5)
        self.assertEqual([Path(s.url).stem for s in self.voice.played], ["1", "broken", "3"])
        self.assertIsNone(self.bot.current)

    async def test_commands_while_playing(self):
        self.voice.hold = True
        tasks = [asyncio.create_task(c) for c in (self.bot.look_up(self.bot.inbox), self.bot.look_up(self.bot.playlists), self.bot.play_loop())]
        self.addCleanup(lambda: [t.cancel() for t in tasks])
        for user, id_ in (("a", "1"), ("b", "2"), ("b", "3"), ("c", "4")):
            self.sr(user, id_)
            await asyncio.sleep(0.1)
        self.replies()

        def ask(user, text, mod=False):
            self.say(user, text, mod)
            return self.replies()[0]

        self.assertIn("Now playing: Name1 by Singer (requested by a)", ask("z", "!song"))
        self.assertIn("playing now", ask("a", "!when"))
        self.assertIn("2 is #1, plays in about 1 min", ask("b", "!when"))
        self.bot.source.frames = 30 * 50  # 30 s played
        self.assertIn("4 is #3, plays in about 2 min", ask("c", "!WHEN"))  # 30 + 60 + 60 s
        self.assertIn("no song", ask("d", "!when"))

        self.assertIn("Only mods", ask("x", "!skip"))
        self.assertEqual(self.bot.current.id, "1")
        self.say("x", "!clear")
        self.assertEqual(len(self.bot.queue), 3)

        self.assertIn("1/3", ask("x", "!voteskip"))
        self.assertIn("already voted", ask("x", "!voteskip"))
        self.assertIn("2/3", ask("y", "!voteskip"))
        self.assertIn("Vote passed", ask("z", "!voteskip"))
        await asyncio.sleep(0.1)
        self.assertEqual(self.bot.current.id, "2")
        self.assertIn("1/3", ask("x", "!voteskip"))  # votes start over

        self.assertIn("Skipped", ask("m", "!skip", mod=True))
        await asyncio.sleep(0.1)
        self.assertEqual(self.bot.current.id, "3")
        self.assertIn("Removed 4", ask("c", "!remove"))
        self.assertEqual(len(self.bot.queue), 0)


    async def press(self, name, mod=False, user=1, channel=None):
        """Click a panel button the way Discord does; returns the fake interaction."""
        i = mock.AsyncMock()
        i.user.id, i.user.voice.channel = user, channel or self.voice.channel
        i.permissions = mock.Mock(manage_messages=mod)
        i.response.is_done = mock.Mock(return_value=False)
        view = panel.Panel(self.bot)
        if await view.interaction_check(i):
            await getattr(view, name).callback(i)
        await asyncio.sleep(0.1)
        return i

    async def start(self, *ids):
        self.voice.hold = True
        tasks = [asyncio.create_task(c) for c in (self.bot.look_up(self.bot.inbox), self.bot.look_up(self.bot.playlists), self.bot.play_loop())]
        self.addCleanup(lambda: [t.cancel() for t in tasks])
        for n in ids:
            self.sr("u" + n, n)
            await asyncio.sleep(0.1)

    def state(self):
        return self.bot.current and self.bot.current.id, [s.id for s in self.bot.queue]

    async def test_panel_playback_buttons(self):
        await self.start("1", "2", "3")
        self.assertEqual(self.state(), ("1", ["2", "3"]))
        # Not a mod: no previous, stop or forward, and skip only votes
        for name in ("previous", "stop_playing", "forward"):
            i = await self.press(name)
            self.assertIn("Only mods", i.response.send_message.call_args[0][0])
        i = await self.press("skip")
        self.assertIn("1/2", i.response.send_message.call_args[0][0])
        i = await self.press("pause", channel="elsewhere")
        self.assertIn("Join the bot's", i.response.send_message.call_args[0][0])
        self.assertEqual((self.state(), self.voice.paused), (("1", ["2", "3"]), False))

        await self.press("skip", mod=True)
        self.assertEqual(self.state(), ("2", ["3"]))
        await self.press("previous", mod=True)
        self.assertEqual(self.state(), ("1", ["2", "3"]))
        await self.press("previous", mod=True)  # nothing before it: starts over
        self.assertEqual(self.state(), ("1", ["2", "3"]))

        await self.press("loop")
        self.voice.after(None)  # song ends by itself
        await asyncio.sleep(0.1)
        self.assertEqual(self.state(), ("1", ["2", "3"]))
        await self.press("skip", mod=True)  # skip still moves on
        self.assertEqual(self.state(), ("2", ["3"]))
        await self.press("loop")
        await self.press("skip", mod=True)
        self.assertEqual(self.state(), ("3", ["2"]))
        await self.press("previous", mod=True)
        self.assertEqual(self.state(), ("2", ["3"]))

        await self.press("stop_playing", mod=True)
        self.assertEqual((self.state(), self.bot.loop_mode), ((None, []), "off"))
        i = await self.press("pause")
        self.assertIn("Nothing playing", i.response.send_message.call_args[0][0])

    async def test_panel_sound_buttons(self):
        await self.start("1")
        self.assertEqual(self.bot.source.options["codec"], "copy")
        self.bot.source.frames = 30 * 50
        await self.press("louder")
        new = self.voice.source
        self.assertIs(new, self.bot.source)
        self.assertEqual((new.options["before_options"], new.options["options"], new.options["codec"]),
                         ("-ss 30.00", "-vn -af volume=1.1", None))
        await self.press("quieter")
        self.assertEqual(self.bot.source.options["codec"], "copy")
        await self.press("back")
        self.assertEqual(self.bot.position(), 20)
        await self.press("pause")
        await self.press("forward", mod=True)
        self.assertEqual((self.bot.position(), self.voice.paused), (30, True))
        await self.press("pause")
        self.assertFalse(self.voice.paused)
        await self.press("restart")
        self.assertEqual(self.bot.position(), 0)
        self.bot.filter = "Nightcore"
        self.bot.reload()
        self.bot.source.frames = 8 * 50  # plays 1.25x faster
        self.assertEqual(self.bot.position(), 10)
        self.assertEqual(self.bot.current.id, "1")

    async def test_skip_while_downloading(self):
        gate = asyncio.Event()

        async def slow(song, folder):
            await gate.wait()
            return Path("x"), True
        with mock.patch.object(bot, "download_audio", slow):
            await self.start("1")
            self.say("m", "!skip", mod=True)
            gate.set()
            await asyncio.sleep(0.1)
        self.assertEqual((self.voice.played, self.state()), ([], (None, [])))

    def similar(self, *songs):
        """Fake yt-dlp: every radio holds these (id, title, channel) songs."""
        return mock.patch.object(bot, "run_ytdlp", mock.AsyncMock(return_value=json.dumps({"entries": [
            {"id": id_, "title": title, "channel": channel, "duration": 200}
            for id_, title, channel in songs]})))

    async def start_autoplay(self, *ids):
        """Like start(), with real YouTube addresses, and lookups that keep the titles."""
        async def fake_resolve(_, kind, id_, user):
            self.assertNotEqual(user, "autoplay")  # lining up needs no lookups
            artist, name = f"Artist{id_}", f"Name{id_}"
            title = f"{artist} - {name}"
            return bot.Song(f"youtube:{id_}", title, 200, f"https://www.youtube.com/watch?v={id_}",
                            True, user, name, artist)
        patch = mock.patch.object(bot, "resolve", fake_resolve)
        patch.start()
        self.addCleanup(patch.stop)
        await self.start(*ids)

    async def test_autoplay_lines_up_and_swaps(self):
        await self.start_autoplay("1")
        with self.similar(*SONGS):
            await self.press("autoplay")
            self.assertEqual(len(self.bot.upcoming), 3)
            self.assertEqual(len({s.artist for s in self.bot.upcoming}), 3)
            first, second, third = self.bot.upcoming
            self.assertIs(self.bot.preload[0], first)  # downloaded early
            self.assertIn(f"Up next: **{first.name}", self.bot.panel_embed().description)
            rows = panel.Panel(self.bot).to_components()
            self.assertEqual([len(r["components"]) for r in rows], [4, 4, 4, 4, 1])
            self.assertEqual([o["value"] for o in rows[4]["components"][0]["options"]],
                             [second.id, third.id, "another"])
            self.assertTrue(self.bot.swap_next(third.id))
            self.assertEqual(list(self.bot.upcoming), [third, first, second])
            self.assertFalse(self.bot.swap_next("gone"))
            self.assertTrue(self.bot.swap_next("another"))
            await asyncio.sleep(0.1)
            self.assertIs(self.bot.upcoming[0], first)
            self.assertNotIn(third.id, [s.id for s in self.bot.upcoming])
            self.voice.after(None)
            await asyncio.sleep(0.2)
            self.assertEqual((self.bot.current.id, self.bot.current.user), (first.id, "autoplay"))
            self.assertEqual([r["video"] for r in self.bot.requested], ["1__________"])  # not its own pick
            # A skip is remembered
            await self.press("skip", mod=True)
            self.assertEqual(self.bot.skipped[-1]["name"], first.name)
            self.assertEqual(self.bot.disliked, {autoplay.words(first.artist)[0]: 1})
            # A request goes first and makes the lined up songs outdated
            old = self.bot.fill_round
            self.sr("a", "2")
            await asyncio.sleep(0.1)
            self.assertIs(self.bot.next_song(), self.bot.queue[0])
            self.assertEqual(len(panel.Panel(self.bot).to_components()), 4)
            await self.press("skip", mod=True)
            self.assertEqual(self.bot.current.user, "a")
            self.assertGreater(self.bot.fill_round, old)

    async def test_autoplay_replaces_failed_songs(self):
        await self.start_autoplay("1")
        good, tried = set(), []

        async def download(song, folder):
            tried.append(song.id)
            if song.id not in good:
                raise bot.Rejected("blocked")
            return Path(folder) / "x", True

        with self.similar(*SONGS), mock.patch.object(bot, "download_audio", download), \
                mock.patch.object(bot, "invidious_video", mock.AsyncMock(side_effect=bot.Rejected("no"))):
            await self.press("autoplay")
            await asyncio.sleep(0.2)
            self.assertEqual((len(tried), len(set(tried)), len(self.bot.upcoming)), (3, 3, 0))  # then it rests
            await self.press("louder")
            self.assertEqual(len(tried), 3)
            good.update(f"youtube:{i}" for i, _, _ in SONGS)
            self.bot.fill_after = 0
            self.bot.changed()
            await asyncio.sleep(0.1)
            self.assertEqual((len(tried), len(self.bot.upcoming)), (4, 3))
            self.assertNotIn(tried[3], tried[:3])

    async def test_autoplay_waits_after_finding_nothing(self):
        await self.start_autoplay("1")
        with self.similar() as search:
            await self.press("autoplay")
            count = search.await_count
            await self.press("louder")
            await self.press("quieter")
            self.voice.after(None)
            await asyncio.sleep(0.2)
            self.assertEqual(search.await_count, count)
            self.assertIsNone(self.bot.current)
            self.sr("a", "2")  # still takes requests afterwards
            await asyncio.sleep(0.2)
        self.assertEqual(self.bot.current.user, "a")

    async def test_autoplay_starts_after_silence(self):
        await self.start_autoplay("1")
        with self.similar(), mock.patch.object(bot, "AUTOPLAY_RETRY", -0.9):  # wakes after 0.1 s
            await self.press("autoplay")
            self.voice.after(None)
            await asyncio.sleep(0.05)
            self.bot.radios.clear()
            with self.similar(*SONGS):
                await asyncio.sleep(0.4)
        self.assertEqual(self.bot.current.user, "autoplay")

    async def test_panel_grid(self):
        blank = dict(panel.BLANKS) | {"\u200b": 0}
        for loop in panel.LOOP_NAMES:
            for paused in (False, True):
                self.bot.loop_mode, self.voice.paused = loop, paused
                rows = panel.Panel(self.bot).to_components()
                self.assertEqual([len(r["components"]) for r in rows], [4, 4, 4, 4])
                for b in (b for r in rows for b in r["components"]):
                    name = b["label"].strip("".join(blank))
                    width = panel.WIDTHS[name] + sum(blank.get(c, 0) for c in b["label"].replace(name, ""))
                    self.assertAlmostEqual(width, panel.BUTTON_WIDTH, delta=0.9, msg=name)
                    self.assertLessEqual(len(b["label"]), 80)

    async def test_icons_upload_once_and_show(self):
        old = mock.Mock()
        old.name = "songbot_pause"

        async def create(name, image):
            self.assertTrue(image.startswith(b"\x89PNG") and len(image) < 256 * 1024)
            return discord.PartialEmoji(name=name, id=len(name))
        client = mock.Mock(fetch_application_emojis=mock.AsyncMock(return_value=[old]),
                           create_application_emoji=mock.AsyncMock(side_effect=create))
        with mock.patch.dict(panel.ICONS):
            await panel.load_icons(client)
            self.assertIs(panel.ICONS["pause"], old)  # already uploaded
            self.assertEqual(client.create_application_emoji.await_count, 17)
            panel.ICONS["pause"] = await create("songbot_pause", b"\x89PNG")
            for loop, paused, names in (("off", False, ("loop", "pause")), ("song", True, ("loop_one", "resume"))):
                self.bot.loop_mode, self.voice.paused = loop, paused
                view = panel.Panel(self.bot)
                self.assertTrue(all(b.emoji for b in view.children))
                self.assertEqual((view.loop.emoji.name, view.pause.emoji.name),
                                 tuple("songbot_" + n for n in names))
        client.fetch_application_emojis.side_effect = discord.DiscordException("down")
        await panel.load_icons(client)  # the bot keeps working without icons

    async def test_leaves_when_alone_and_keeps_queue(self):
        await self.start("1", "2")
        self.bot.channel = mock.AsyncMock()
        left = []

        async def disconnect(force):
            left.append(True)
            self.voice.stop()
            await asyncio.sleep(0.05)  # must not start the song again meanwhile
            self.bot.guild.voice_client = None
        self.voice.disconnect = disconnect
        states = self.voice.channel.voice_states
        with mock.patch.multiple(bot, LEAVE_CHECK_SECONDS=0.02, LEAVE_MINUTES=0.1 / 60):
            task = asyncio.create_task(self.bot.leave_when_alone())
            self.addCleanup(task.cancel)
            await asyncio.sleep(0.3)
            self.assertFalse(left)  # people are listening
            states.clear()
            states[99] = None  # another bot doesn't count
            await asyncio.sleep(0.05)
            states[1] = None  # somebody came back in time
            await asyncio.sleep(0.2)
            self.assertFalse(left)
            del states[1]
            with mock.patch.object(bot, "LEAVE_MINUTES", 0):  # 0 = never
                await asyncio.sleep(0.2)
                self.assertFalse(left)
            await asyncio.sleep(0.4)
        self.assertEqual(left, [True])
        self.assertEqual(self.state(), (None, ["1", "2"]))
        self.assertEqual(len(self.voice.played), 1)
        self.assertIn("/join", self.bot.channel.send.await_args.args[0])

    async def test_settings_dashboard(self):
        with mock.patch.multiple(bot, **{k: getattr(bot, k) for k in bot.SETTINGS}), \
                tempfile.TemporaryDirectory() as tmp:
            self.bot.load_state(Path(tmp, "state.json"))
            await self.start("1", "2")
            self.replies()
            view = panel.SettingsView(self.bot)
            self.assertEqual(len(view.menu.options), len(view.embed().fields))
            self.assertLessEqual(max(len(o.description) for o in view.menu.options), 45)  # form label limit

            async def change(key, value):
                i = mock.AsyncMock()
                setting = next(s for s in self.bot.settings() if s[0] == key)
                modal = panel.SettingModal(self.bot, *setting)
                modal.number._value = value
                await modal.on_submit(i)
                return i.response
            for bad in ("0", "abc", "999", "-1", "2.5"):
                r = await change("MAX_PER_USER", bad)
                self.assertIn("from 1 to 50", r.send_message.await_args.args[0])
            self.assertEqual(bot.MAX_PER_USER, 2)
            r = await change("MAX_PER_USER", "1")
            self.assertIn("Songs per person: 1", str(r.edit_message.await_args.kwargs["embed"].to_dict()))
            self.say("u2", "!sr youtu.be/9__________")  # u2 has one song waiting
            self.assertIn("already have 1 song waiting", self.replies()[0])
            await change("MAX_QUEUE", "1")
            self.say("u5", "!sr youtu.be/9__________")
            self.assertIn("full", self.replies()[0])
            await change("MAX_MINUTES", "3")
            with self.assertRaisesRegex(bot.Rejected, "3 minutes"):
                bot.make_song("x", {"title": "t", "duration": 181}, "u", "me", "n", "a")
            await view.requests.callback(mock.AsyncMock())
            await view.announcements.callback(mock.AsyncMock())
            self.assertEqual((self.bot.requests_open, self.bot.announcements), (False, False))
            self.bot.save_state()
            bot.MAX_PER_USER = 2
            new = bot.Bot("someone")
            new.load_state(Path(tmp, "state.json"))
            self.assertEqual((bot.MAX_PER_USER, bot.MAX_QUEUE, new.announcements), (1, 1, False))

    async def test_progress_bar(self):
        self.assertEqual(bot.progress_bar(0, 200), "`0:00 \u25cf" + "\u2500" * 19 + " 3:20`")
        self.assertEqual(bot.progress_bar(999, 200), "`3:20 " + "\u2501" * 19 + "\u25cf 3:20`")
        self.assertEqual({len(bot.progress_bar(n, 200)) for n in range(201)}, {32})
        await self.start("1")
        self.assertIn("\u25cf", self.bot.panel_embed().description)
        self.bot.panel = message = mock.Mock(edit=mock.AsyncMock())
        self.bot.panel_stale.clear()
        with mock.patch.object(bot, "PROGRESS_SECONDS", 0.05):
            task = asyncio.create_task(self.bot.panel_loop())
            await asyncio.sleep(0.3)
            self.assertGreaterEqual(message.edit.await_count, 2)  # moves by itself
            self.voice.paused = True
            await asyncio.sleep(0.1)
            count = message.edit.await_count
            await asyncio.sleep(0.3)
            self.assertEqual(message.edit.await_count, count)  # but not while paused
            task.cancel()

    async def test_queue_text_fits_discord(self):
        self.bot.queue.extend(bot.Song(str(n), "*" * 100, 60, "u", True, "someone") for n in range(50))
        text = self.bot.queue_text()
        self.assertLessEqual(len(text), 2000)
        self.assertRegex(text, r"\.\.\.and \d+ more$")

    async def test_playlists_dont_block_and_are_capped(self):
        gate = asyncio.Event()

        async def fake_playlist(http, kind, id_):
            await gate.wait()
            return "P", [{"kind": "youtube", "id": f"p{n}"} for n in range(20)]
        with mock.patch.object(bot, "playlist_tracks", fake_playlist):
            await self.start()
            self.say("viewer", f"!sr youtube.com/playlist?list={YT_PLAYLIST}")
            self.sr("b", "1")
            await asyncio.sleep(0.1)
            self.assertEqual(self.state(), ("1", []))  # didn't wait for the playlist
            gate.set()
            await asyncio.sleep(0.1)
            self.assertEqual(self.state()[1], [f"p{n}" for n in range(5)])
            self.assertTrue(any("Viewers can add 5" in r for r in self.replies()))
            self.say("mod", f"!sr youtube.com/playlist?list={YT_PLAYLIST}", mod=True)
            await asyncio.sleep(0.1)
            self.assertEqual(len(self.bot.queue), 20)
        self.assertEqual(self.bot.pending, [])

    async def test_clear_stops_a_loading_playlist(self):
        async def slow_resolve(_, kind, id_, user):
            await asyncio.sleep(0.03)
            return bot.Song(id_, id_, 60, id_, True, user)

        async def fake_playlist(http, kind, id_):
            return "P", [{"kind": "youtube", "id": f"p{n}"} for n in range(20)]
        with mock.patch.object(bot, "playlist_tracks", fake_playlist), \
                mock.patch.object(bot, "resolve", slow_resolve):
            await self.start()
            self.say("mod", f"!sr youtube.com/playlist?list={YT_PLAYLIST}", mod=True)
            await asyncio.sleep(0.15)
            self.say("mod", "!clear", mod=True)
            await asyncio.sleep(0.3)
        self.assertEqual(list(self.bot.queue), [])

    async def test_next_song_downloads_early(self):
        await self.start("1", "2", "3")
        song, folder, task = self.bot.preload
        self.assertEqual((song.id, task.done()), ("2", True))
        self.say("m", "!remove 1", mod=True)  # the next song changes, so does the download
        await asyncio.sleep(0.1)
        self.assertEqual(self.bot.preload[0].id, "3")
        self.assertFalse(Path(folder).exists())
        await self.press("skip", mod=True)
        self.assertEqual(self.state(), ("3", []))
        self.assertIsNone(self.bot.preload)

    async def test_state_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp, "state.json")
            self.bot.load_state(file)
            await self.start("1", "2")
            self.bot.volume, self.bot.loop_mode, self.bot.filter = 70, "queue", "8D"
            self.bot.block("Troll")
            self.bot.disliked = {"x": 2}
            self.bot.skipped.append(bot.song_record(self.bot.queue[0]))
            self.bot.open_requests(False)
            self.bot.save_state()
            new = bot.Bot("someone")
            new.load_state(file)
            self.assertEqual([(s.id, s.user, s.artist) for s in new.queue],
                             [("1", "u1", "Singer"), ("2", "u2", "Singer")])
            self.assertEqual((new.volume, new.loop_mode, new.filter, new.requests_open, new.blocked_users),
                             (70, "queue", "8D", False, ["troll"]))
            self.assertEqual((new.disliked, len(new.skipped), len(new.heard), len(new.requested)), ({"x": 2}, 1, 1, 0))
            # Autoplay's own songs don't come back, and it waits for a new request.
            self.bot.current.user, self.bot.autoplay = "autoplay", True
            self.bot.save_state()
            new = bot.Bot("someone")
            new.load_state(file)
            self.assertEqual(([s.id for s in new.queue], new.autoplay), (["2"], True))
            new.fill_upcoming()
            self.assertIsNone(new.filling)
            old = json.loads(file.read_text("utf-8"))  # files from older versions have them
            old["queue"][0]["user"], old["requested"] = "autoplay", old["heard"]
            file.write_text(json.dumps(old), "utf-8")
            new = bot.Bot("someone")
            new.load_state(file)
            self.assertEqual((len(new.queue), len(new.requested)), (0, 0))
            file.write_text("{broken")
            fresh = bot.Bot("someone")
            fresh.load_state(file)
            self.assertEqual((len(fresh.queue), fresh.volume), (0, 100))

    async def test_mod_tools(self):
        await self.start("1", "2", "3", "4")
        self.replies()

        def ask(text, user="x", mod=False):
            self.say(user, text, mod)
            return (self.replies() or [""])[0]
        self.assertEqual(ask("!block u2"), "")  # viewers get nothing
        self.assertIn("no song", ask("!remove 1"))
        self.assertIn("Only mods", ask("!sr off"))
        self.assertIn("Removed 3 (from u3)", ask("!remove 2", mod=True))
        self.assertIn("No song with that number", ask("!remove 9", mod=True))
        self.assertIn("u2 can't", ask("!block @U2", mod=True))
        self.assertEqual(self.state(), ("1", ["4"]))
        self.assertIn("can't request", ask("!sr abc", user="u2"))
        self.assertIn("again", ask("!unblock u2", mod=True))
        self.assertIn("closed", ask("!sr off", mod=True))
        self.assertIn("closed", ask("!sr abc", user="u2"))
        self.sr("u2", "5")
        self.say("boss", "!sr youtu.be/6__________", mod=True)
        await asyncio.sleep(0.1)
        self.assertEqual(self.state(), ("1", ["4", "6"]))
        self.replies()
        self.assertIn("open", ask("!sr on", mod=True))
        self.replies()
        self.assertIn("Blocked 1", ask("!blocksong", mod=True))
        await asyncio.sleep(0.1)
        self.assertEqual(self.state(), ("4", ["6"]))
        self.replies()
        self.sr("u7", "1")
        await asyncio.sleep(0.1)
        self.assertEqual(self.replies(), ["@u7 That song is blocked."])
        self.assertIn("Unblocked 1", self.bot.unblock_song(1))

    async def test_votes_follow_listeners(self):
        await self.start("1", "2")
        states = self.voice.channel.voice_states
        for people, needed in (((1,), 1), ((1, 2), 2), ((1, 2, 3), 2), ((1, 2, 3, 4), 2),
                               ((1, 2, 3, 4, 5, 99), 3)):  # 99 is a bot
            states.clear()
            states.update(dict.fromkeys(people))
            self.bot.votes.clear()
            for voter in range(1, needed):
                self.assertIn(f"{voter}/{needed}", self.bot.vote(("discord", voter)))
            with mock.patch.object(self.bot, "skip", return_value=""):
                self.assertIn("passed", self.bot.vote(("discord", needed)))
        self.bot.votes.clear()
        self.assertIn("1/3", self.bot.vote(("kick", "a")))  # Kick can't use the lower count

    async def test_kick_announcement(self):
        await self.start("1")
        self.assertFalse(any("Now playing" in r for r in self.replies()))  # not logged in
        self.bot.kick = object()
        await self.press("loop")
        for live, expected in ((False, []), (True, ["Now playing: Name1 by Singer, requested by @u1"]),
                               (True, [])):  # offline, live, same song again
            with mock.patch.object(bot, "kick_live", mock.AsyncMock(return_value=live)):
                self.voice.after(None)
                await asyncio.sleep(0.1)
                self.assertEqual(self.replies(), expected)


    async def test_discord_names_stay_out_of_kick(self):
        self.bot.kick = object()
        with mock.patch.object(bot, "kick_live", mock.AsyncMock(return_value=True)):
            await self.start()
            for n in "12":
                self.sr("secret (Discord)", n)
            await asyncio.sleep(0.1)
            sent = self.replies()  # it holds 5 at most
            self.say("viewer", "!song")
            self.say("viewer", "!queue")
            self.say("boss", "!remove 1", mod=True)
        sent += self.replies()
        self.assertIn("Now playing: Name1 by Singer", sent)
        self.assertIn("@viewer Now playing: Name1 by Singer", sent)
        self.assertIn("@boss Removed 2.", sent)
        # sr() answers through the Kick queue here; the real /play answers in Discord
        self.assertFalse([t for t in sent if "secret" in t and not t.startswith("@secret (Discord) ")])
        self.assertIn("secret", self.bot.song())  # /song in Discord still says who


SONGS = [(f"{n}{'s' * 10}", title, "Channel") for n, title in enumerate((
    "Alpha - One", "Beta - Two", "Gamma - Three", "Delta - Four", "Omega - Five", "Sigma - Six", "Kappa - Seven"))]


class Autoplay(unittest.TestCase):
    @staticmethod
    def song(title, channel="", video="", seconds=200):
        return autoplay.candidate({"id": video or title, "title": title, "channel": channel, "duration": seconds})

    def pick_all(self, songs, played=(), skipped=(), disliked=None, allowed=frozenset(), n=60):
        lists = [songs] if isinstance(songs[0], dict) else songs
        got = [autoplay.pick(lists, list(played), list(skipped), disliked or {}, set(), 600, allowed)
               for _ in range(n)]
        return [g and g["title"] for g in got]

    def test_same_song(self):
        s = self.song
        base = s("Luis Fonsi - Despacito ft. Daddy Yankee", "Luis Fonsi")
        for other, same in ((s("Despacito (Live)", "LuisFonsiVEVO"), True),
                            (s("Luis Fonsi, Daddy Yankee - Despacito (Lyrics)", "Some Lyrics"), True),
                            (s("Luis Fonsi, Demi Lovato - Echame La Culpa", "Luis Fonsi"), False),
                            (s("Somebody Else - Despacito", "x"), False)):
            self.assertEqual(autoplay.same_song(base, other), same, other)
        # "Song - Artist" titles, and accents
        a = s("21. El Perdón - Nicky Jam y Enrique Iglesias (Official Music Video)", "NickyJamTV")
        self.assertEqual((a["name"][:9], a["artist"][:9]), ("El Perdón", "Nicky Jam"))
        self.assertTrue(autoplay.same_song(a, s("Nicky Jam - El Perdon", "x")))
        self.assertFalse(autoplay.same_song(s("آهنگ یک", "شادمهر"), s("آهنگ دو", "شادمهر")))

    def test_junk(self):
        for title, kind in (("A - B (Live at Wembley)", "live"), ("A - B - Live", "live"), ("B (cover by C)", "cover"),
                            ("A - B Karaoke", "karaoke"), ("A - B (sped up)", "edit"), ("Top hits 3 hours", "mix")):
            self.assertEqual(autoplay.kinds(title), {kind}, title)
        for title in ("Coldplay - Viva La Vida", "Oasis - Live Forever", "Drake - Nonstop", "Rush Hour", "Undercover"):
            self.assertEqual(autoplay.kinds(title), set(), title)

    def test_pick_rules(self):
        s = self.song
        live, long, short = s("A - Song (Live)"), s("B - Long", seconds=3600), s("C - Short", seconds=20)
        self.assertEqual(set(self.pick_all([live, long, short])), {None})
        self.assertEqual(set(self.pick_all([live], allowed={"live"})), {live["title"]})
        # no artist again within 5 songs, unless nothing else is left
        songs = [s("A - New"), s("B - New")]
        old = [s("A - Old"), *(s(f"X{n} - Y") for n in range(4))]
        self.assertEqual(set(self.pick_all(songs, played=old)), {"B - New"})
        self.assertEqual(set(self.pick_all(songs[:1], played=old)), {"A - New"})
        self.assertEqual(set(self.pick_all(songs[:1], played=[s("A - New (Lyrics)")])), {None})
        self.assertEqual(set(self.pick_all(songs[:1], skipped=[s("A - New")])), {None})

    def test_pick_preferences(self):
        s = self.song
        a, b, c = s("A - 1"), s("B - 1"), s("C - 1")
        got = self.pick_all([[a, b], [c, b]], n=2000)  # b fits both requests
        self.assertGreater(got.count("B - 1"), got.count("C - 1") * 1.3)
        self.assertGreater(got.count("A - 1"), got.count("C - 1"))  # newer request
        self.assertGreater(min(map(got.count, set(got))), 200)  # and still varied
        got = self.pick_all([a, b], disliked={"a": 2}, n=2000)
        self.assertGreater(got.count("B - 1"), got.count("A - 1") * 4)


class OverlayData(unittest.IsolatedAsyncioTestCase):
    async def test_now_playing_and_cover(self):
        song = bot.Song("youtube:a", "T", 60, "u", True, "me", "Name", "Singer")
        fake = mock.Mock(current=song, http_session=None)
        fake.position.return_value = 75.5  # never past the end
        fake.vc.is_paused.return_value = False
        o = overlay.Overlay(fake)

        async def now():
            return json.loads((await o.now_playing(None)).text)
        gate = asyncio.Event()

        async def cover(http, s):
            await gate.wait()
            return b"img", "image/jpeg"
        with mock.patch.object(overlay, "fetch_cover", cover):
            self.assertEqual(await now(), {
                "playing": True, "title": "Name", "artist": "Singer", "cover": None,
                "positionMs": 60000, "durationMs": 60000})
            app = overlay.web.Application()
            app.router.add_get("/cover", o.get_cover)
            async with TestClient(TestServer(app)) as http:
                self.assertEqual((await http.get("/cover?id=youtube%3Aa")).status, 404)  # loading
                gate.set()
                await asyncio.sleep(0.05)
                r = await http.get("/cover?" + (await now())["cover"])
                self.assertEqual((r.status, await r.read(), r.content_type), (200, b"img", "image/jpeg"))
                self.assertEqual((await http.get("/cover?id=other")).status, 404)
        fake.vc.is_paused.return_value = True
        self.assertEqual(await now(), {"playing": False})
        fake.current = fake.vc = fake.source = None
        self.assertEqual(await now(), {"playing": False})


class KickLogin(unittest.IsolatedAsyncioTestCase):
    async def test_login_send_refresh_expire(self):
        sent, valid = [], {"access": "t1", "refresh": True}

        async def token(r):
            form = await r.post()
            if form["grant_type"] == "authorization_code":
                self.assertEqual((form["code"], form["client_secret"]), ("CODE", "secret"))
            elif not valid["refresh"]:
                return web.Response(status=401)
            return web.json_response({"access_token": valid["access"], "refresh_token": "r"})

        async def chat(r):
            if r.headers["Authorization"] != "Bearer " + valid["access"]:
                return web.Response(status=401)
            sent.append(await r.json())
            return web.json_response({})

        app = web.Application()
        app.router.add_post("/token", token)
        app.router.add_post("/chat", chat)
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp, "token.json")
            async with TestServer(app) as server, aiohttp.ClientSession() as http:
                statuses = []

                def browser(url):
                    q = parse_qs(urlsplit(url).query)

                    async def visit():
                        for state in ("forged", q["state"][0]):
                            async with http.get(q["redirect_uri"][0], params={"code": "CODE", "state": state}) as r:
                                statuses.append(r.status)
                    self.visit = asyncio.create_task(visit())

                with mock.patch.multiple(kick_chat, AUTH=str(server.make_url("")).rstrip("/"),
                                         CHAT=str(server.make_url("/chat"))), \
                        mock.patch("webbrowser.open", browser):
                    kick = kick_chat.KickChat(http, "id", "secret", file)
                    await kick.login()
                    await self.visit
                    self.assertEqual(statuses, [400, 200])
                    await kick.send("@a hi")
                    self.assertEqual(sent, [{"type": "bot", "content": "@a hi"}])
                    valid["access"] = "t2"  # old token expired
                    await kick.send("@a again")
                    self.assertEqual(len(sent), 2)
                    self.assertEqual(json.loads(file.read_text())["access_token"], "t2")
                    valid.update(access="t3", refresh=False)
                    with self.assertRaises(kick_chat.LoginNeeded):
                        await kick.send("lost")
                    self.assertFalse(file.exists())


class Playback(unittest.TestCase):
    def test_every_format_volume_and_filter(self):
        """Runs the real FFmpeg, so one without a needed format or filter is noticed."""
        async def make():
            return bot.Bot("x", None)
        b = asyncio.run(make())
        with tempfile.TemporaryDirectory() as folder:
            for name, codec in (("a.webm", "libopus"), ("a.m4a", "aac"), ("a.mp3", "libmp3lame")):
                b.path, b.opus = Path(folder) / name, codec == "libopus"
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=4",
                                "-ac", "2", "-ar", "48000", "-c:a", codec, str(b.path)], check=True)
                for b.filter in bot.FILTERS:
                    for b.volume in (100, 50):
                        with self.subTest(file=name, filter=b.filter, volume=b.volume):
                            source, frames = b.make_source(1), 0
                            while packet := source.read():
                                frames += len(packet) > 10  # smaller ones are silence
                            source.cleanup()
                            self.assertAlmostEqual(frames, 3 * 50 / b.speed, delta=12)


if __name__ == "__main__":
    unittest.main()
