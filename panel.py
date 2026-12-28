"""The buttons under the "Now playing" message in Discord."""
import logging
from pathlib import Path

import aiohttp
import discord

log = logging.getLogger("songbot")

LOOP_NAMES = {"off": "Loop off", "song": "Looping this song", "queue": "Looping the queue"}
# name -> (ffmpeg audio filter, how much faster the song plays)
FILTERS = {
    "Off": ("", 1.0),
    "Bass boost": ("bass=g=8", 1.0),
    "Nightcore": ("aresample=48000,asetrate=60000,aresample=48000", 1.25),
    "Slowed": ("aresample=48000,asetrate=40800,aresample=48000", 0.85),
    "8D": ("apulsator=hz=0.09", 1.0),
}


# Discord sizes a button to its text, so shorter names are padded with blanks to the
# same width. Text width in pixels, measured in Discord's button font (gg sans 500, 14px).
WIDTHS = {
    "Previous": 52.04, "Pause": 36.29, "Resume": 48.1, "Skip": 26.0, "Stop": 28.38,
    "10 sec": 37.2, "Restart": 45.42, "Loop": 30.35, "Loop one": 55.62, "Loop all": 48.13,
    "Volume": 45.35, "Filter": 32.4, "Lyrics": 35.84,
    "Shuffle": 43.46, "Autoplay": 54.4, "Queue": 39.06, "Save": 28.41,
}
BUTTON_WIDTH = 56
BLANKS = (("\u2003", 14.0), ("\u2006", 2.334), ("\u200a", 0.875))  # em, 1/6 em and hair space

# Button icons by custom_id. These stand in where the name alone is unclear, until
# load_icons() has replaced them with the pictures from the icons folder (lucide.dev).
ICONS = {"back": "⏪", "forward": "⏩", "quieter": "🔉", "louder": "🔊"}
ICON_FOLDER = Path(__file__).parent / "icons"
ICON_PREFIX = "songbot_"


async def load_icons(client):
    """Upload the icons as the Discord app's own emojis (first start only) and use them."""
    try:
        uploaded = {e.name: e for e in await client.fetch_application_emojis()}
        for file in sorted(ICON_FOLDER.glob("*.png")):
            name = ICON_PREFIX + file.stem
            ICONS[file.stem] = uploaded.get(name) or await client.create_application_emoji(
                name=name, image=file.read_bytes())
    except (discord.DiscordException, aiohttp.ClientError, OSError) as e:
        log.warning("Couldn't load all button icons: %r", e)


def even(label):
    """Fill a label up to BUTTON_WIDTH pixels, so icons and names line up in columns."""
    space, blanks = BUTTON_WIDTH - WIDTHS[label], ""
    for char, width in BLANKS:
        blanks += char * int(space / width)
        space %= width
    # A zero-width character at the end, so Discord doesn't trim the blanks.
    return f"{label}{blanks}\u200b"


def is_mod(i):
    return i.permissions.manage_messages


async def fetch_lyrics(http, name, artist):
    """Lyrics from the free LRCLIB database, or None."""
    params = {"track_name": name}
    if artist:
        params["artist_name"] = artist.split(",")[0]
    async with http.get("https://lrclib.net/api/search", params=params) as r:
        r.raise_for_status()
        results = await r.json()
    return next((t["plainLyrics"] for t in results if t.get("plainLyrics")), None)


class FilterMenu(discord.ui.View):
    def __init__(self, bot):
        super().__init__(timeout=60)
        self.bot = bot
        for name in FILTERS:
            self.menu.add_option(label=name, default=name == bot.filter)

    @discord.ui.select(placeholder="Sound filter")
    async def menu(self, i: discord.Interaction, select):
        self.bot.filter = select.values[0]
        self.bot.reload()
        self.bot.changed()
        await i.response.edit_message(content=f"Filter: {self.bot.filter}", view=None)


class SettingModal(discord.ui.Modal):
    def __init__(self, bot, key, label, text, lowest, highest, value):
        super().__init__(title=label)
        self.bot, self.key = bot, key
        self.number = discord.ui.TextInput(label=text, default=str(value), max_length=3,
                                           placeholder=f"{lowest} to {highest}")
        self.add_item(self.number)

    async def on_submit(self, i):
        if error := self.bot.change_setting(self.key, self.number.value):
            return await i.response.send_message(error, ephemeral=True)
        await SettingsView(self.bot).show(i)


class SettingsView(discord.ui.View):
    """The /settings dashboard: pick a limit to change it, or press a switch."""

    def __init__(self, bot):
        super().__init__(timeout=14 * 60)  # Discord drops private messages' controls after 15
        self.bot = bot
        for key, label, text, *_, value in bot.settings():
            self.menu.add_option(label=f"{label}: {value}", value=key, description=text)
        for button, name, on in ((self.requests, "Song requests", bot.requests_open),
                                 (self.announcements, "Announce songs in Kick", bot.announcements)):
            button.label = f"{name}: {'on' if on else 'off'}"
            button.style = discord.ButtonStyle.success if on else discord.ButtonStyle.secondary

    def embed(self):
        embed = discord.Embed(title="Bot settings", color=0x1DB954,
                              description="Changes work right away and are kept after a restart.")
        for _, label, text, *_, value in self.bot.settings():
            embed.add_field(name=f"{label}: {value}", value=text, inline=False)
        return embed

    async def show(self, i):
        await i.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.select(placeholder="Choose a setting to change")
    async def menu(self, i, select):
        setting = next(s for s in self.bot.settings() if s[0] == select.values[0])
        await i.response.send_modal(SettingModal(self.bot, *setting))

    @discord.ui.button()
    async def requests(self, i, _):
        self.bot.open_requests(not self.bot.requests_open)
        await SettingsView(self.bot).show(i)

    @discord.ui.button()
    async def announcements(self, i, _):
        self.bot.announcements = not self.bot.announcements
        self.bot.changed()
        await SettingsView(self.bot).show(i)


class Panel(discord.ui.View):
    """Fixed custom_ids keep the buttons working after the bot restarts."""

    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot
        paused = bool(bot.vc and bot.vc.is_paused())
        self.pause.label = even("Resume" if paused else "Pause")
        self.loop.label = even({"off": "Loop", "song": "Loop one", "queue": "Loop all"}[bot.loop_mode])
        for button in self.children:
            if isinstance(button, discord.ui.Button):
                button.emoji = ICONS.get(button.custom_id.removeprefix("song:"))
        # The menu is there while autoplay decides what's next.
        following = bot.next_song()
        if bot.upcoming and following is bot.upcoming[0]:
            self.up_next.placeholder = f"Up next: {bot.song_line(following)}"[:150]
            for song in list(bot.upcoming)[1:]:
                self.up_next.add_option(label=f"Play instead: {bot.song_line(song)}"[:100], value=song.id)
            self.up_next.add_option(label="Find another song", value="another")
        else:
            self.remove_item(self.up_next)
        if paused:
            self.pause.emoji = ICONS.get("resume")
        if bot.loop_mode == "song":
            self.loop.emoji = ICONS.get("loop_one")
        for button, on in ((self.pause, paused), (self.loop, bot.loop_mode != "off"),
                           (self.filters, bot.filter != "Off"), (self.autoplay, bot.autoplay)):
            button.style = discord.ButtonStyle.success if on else discord.ButtonStyle.secondary

    async def interaction_check(self, i):
        bot = self.bot
        if not (bot.vc and bot.current):
            problem = "Nothing playing."
        elif not (i.user.voice and i.user.voice.channel == bot.vc.channel):
            problem = "Join the bot's voice channel to use the buttons."
        elif not bot.source:
            problem = "The song is still loading."
        else:
            return True
        await i.response.send_message(problem, ephemeral=True)
        return False

    async def on_error(self, i, error, item):
        log.error("Button failed: %s", item, exc_info=error)
        send = i.followup.send if i.response.is_done() else i.response.send_message
        await send("That didn't work.", ephemeral=True)

    async def mods_only(self, i):
        if is_mod(i):
            return True
        await i.response.send_message("Only mods can use this button.", ephemeral=True)
        return False

    async def update(self, i):
        self.bot.changed()
        await i.response.edit_message(embed=self.bot.panel_embed(), view=Panel(self.bot))

    # Row 1
    @discord.ui.button(label=even("Previous"), custom_id="song:previous", row=0)
    async def previous(self, i, _):
        if await self.mods_only(i):
            await i.response.defer()
            self.bot.previous()

    @discord.ui.button(label=even("Pause"), custom_id="song:pause", row=0)
    async def pause(self, i, _):
        self.bot.toggle_pause()
        await self.update(i)

    @discord.ui.button(label=even("Skip"), custom_id="song:skip", row=0)
    async def skip(self, i, _):
        text = self.bot.skip() if is_mod(i) else self.bot.vote(("discord", i.user.id))
        await i.response.send_message(discord.utils.escape_markdown(text))

    @discord.ui.button(label=even("Stop"), custom_id="song:stop", row=0)
    async def stop_playing(self, i, _):
        if await self.mods_only(i):
            await i.response.send_message("Stopped.")
            await self.bot.stop_all()

    # Row 2
    @discord.ui.button(label=even("10 sec"), custom_id="song:back", row=1)
    async def back(self, i, _):
        self.bot.reload(self.bot.position() - 10)
        await self.update(i)

    @discord.ui.button(label=even("10 sec"), custom_id="song:forward", row=1)
    async def forward(self, i, _):
        if await self.mods_only(i):  # else it would be a way to skip without a vote
            self.bot.reload(self.bot.position() + 10)
            await self.update(i)

    @discord.ui.button(label=even("Restart"), custom_id="song:restart", row=1)
    async def restart(self, i, _):
        self.bot.reload(0)
        await self.update(i)

    @discord.ui.button(label=even("Loop"), custom_id="song:loop", row=1)
    async def loop(self, i, _):
        modes = list(LOOP_NAMES)
        self.bot.loop_mode = modes[(modes.index(self.bot.loop_mode) + 1) % len(modes)]
        await self.update(i)

    # Row 3
    @discord.ui.button(label=even("Volume"), custom_id="song:quieter", row=2)
    async def quieter(self, i, _):
        self.bot.change_volume(-10)
        await self.update(i)

    @discord.ui.button(label=even("Volume"), custom_id="song:louder", row=2)
    async def louder(self, i, _):
        self.bot.change_volume(10)
        await self.update(i)

    @discord.ui.button(label=even("Filter"), custom_id="song:filter", row=2)
    async def filters(self, i, _):
        await i.response.send_message(view=FilterMenu(self.bot), ephemeral=True)

    @discord.ui.button(label=even("Lyrics"), custom_id="song:lyrics", row=2)
    async def lyrics(self, i, _):
        await i.response.defer(ephemeral=True, thinking=True)
        song = self.bot.current
        try:
            text = await fetch_lyrics(self.bot.http_session, song.name or song.title, song.artist)
        except (aiohttp.ClientError, TimeoutError, ValueError) as e:
            log.warning("Lyrics lookup failed: %r", e)
            return await i.followup.send("Couldn't reach the lyrics site.", ephemeral=True)
        if not text:
            return await i.followup.send("No lyrics found for this song.", ephemeral=True)
        await i.followup.send(embed=discord.Embed(
            title=self.bot.song_line(song)[:256], description=text[:4096]), ephemeral=True)

    # Row 4
    @discord.ui.button(label=even("Shuffle"), custom_id="song:shuffle", row=3)
    async def shuffle(self, i, _):
        self.bot.shuffle()
        await self.update(i)

    @discord.ui.button(label=even("Autoplay"), custom_id="song:autoplay", row=3)
    async def autoplay(self, i, _):
        self.bot.autoplay = not self.bot.autoplay
        await self.update(i)

    @discord.ui.button(label=even("Queue"), custom_id="song:queue", row=3)
    async def show_queue(self, i, _):
        await i.response.send_message(self.bot.queue_text(), ephemeral=True)

    @discord.ui.button(label=even("Save"), custom_id="song:like", row=3)
    async def like(self, i, _):
        await i.response.defer(ephemeral=True, thinking=True)
        song = self.bot.current
        try:
            await i.user.send(f"❤️ {self.bot.song_line(song)}\n{song.url}")
            text = "Sent to your DMs."
        except discord.Forbidden:
            text = f"Your DMs are closed, so here it is: {song.url}"
        await i.followup.send(text, ephemeral=True)

    # Row 5
    @discord.ui.select(custom_id="song:next", row=4)
    async def up_next(self, i, select):
        if not self.bot.swap_next(select.values[0]):
            return await i.response.send_message("That already changed, look again.", ephemeral=True)
        await self.update(i)
