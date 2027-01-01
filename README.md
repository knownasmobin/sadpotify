# Sadpotify

A self-hosted song request bot for [Kick](https://kick.com) streamers. Viewers request songs in Kick chat, and the bot plays them in your Discord voice channel.

```text
viewer:     !sr never gonna give you up
Sadpotify:  @viewer Queued #1: Rick Astley - Never Gonna Give You Up, plays now.
```

## Features

- **Requests from Kick and Discord** by song name or by YouTube, Spotify or SoundCloud link, including playlists
- **Player panel in Discord** with 16 buttons: pause, seek, loop, shuffle, volume, sound filters, lyrics and more
- **Autoplay** that keeps similar music going when the queue is empty
- **Vote skip, mod commands and a block list**
- **Live settings:** change limits from Discord without a restart
- **Overlay data for OBS:** current song, singer, cover and progress
- **Survives restarts:** waiting requests, settings and the block list are saved; autoplay waits for a new request
- **Light:** about 60 MB of memory between lookups, and played songs are kept on disk so repeats need no download

Each copy of the bot serves one Kick channel and one Discord server at a time.

## Requirements

- Python 3.13
- [FFmpeg](https://ffmpeg.org/)
- [Deno](https://deno.com/) 2.3+ or [Node.js](https://nodejs.org/) 22+, which [yt-dlp](https://github.com/yt-dlp/yt-dlp) needs for YouTube
- About 500 MB of free memory, because a YouTube lookup needs around 350 MB for a few seconds
- Up to 1 GB of disk space for saved songs (adjustable)

## Installation

### Windows

```powershell
git clone https://github.com/knownasmobin/sadpotify.git
cd sadpotify
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

### Linux (Debian, Ubuntu)

```bash
sudo apt update && sudo apt install -y git python3 python3-venv ffmpeg curl unzip
curl -fsSL https://deno.land/install.sh | sudo DENO_INSTALL=/usr/local sh
git clone https://github.com/knownasmobin/sadpotify.git
cd sadpotify
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

### Docker

The [image](https://github.com/knownasmobin/sadpotify/pkgs/container/sadpotify) for x86-64 and ARM64 includes everything the bot needs. Get the two setup files:

```bash
mkdir sadpotify && cd sadpotify
curl -fsSLO https://raw.githubusercontent.com/knownasmobin/sadpotify/main/compose.yaml
curl -fsSL -o .env https://raw.githubusercontent.com/knownasmobin/sadpotify/main/.env.example
```

Fill in `.env` as described in [Setup](#setup), then start the bot:

```bash
docker compose up -d
```

| Task | Command |
|---|---|
| See the log | `docker compose logs -f` |
| Update the bot and yt-dlp | `docker compose pull && docker compose up -d` |
| Stop | `docker compose down` |

- **Your data** is in the `data` folder: the queue, settings, saved songs and Kick login. A `cookies.txt` for YouTube goes there too. To move an existing installation, stop it and copy its `state.json`, `.kick_token.json` and `songs` into `data`.
- **Kick login:** the address to open is in the log. If the bot runs on a server, first run `ssh -L 8787:localhost:8787 you@SERVER_IP` on your own computer and keep it open, then open the address there.
- **OBS on another computer:** set `OVERLAY_HOST=0.0.0.0` in `.env`. Docker opens the port past firewalls such as `ufw`.
- **Proxy:** `127.0.0.1` means the container itself, so `PROXY` needs an address that the container can reach.

## Setup

### 1. Create the Discord bot

1. Open the [Discord developer portal](https://discord.com/developers/applications), click **New Application** and name it.
2. On the **Bot** page, click **Reset Token** and copy the token.
3. On the **General Information** page, copy the **Application ID**. Put it into this address and open it to invite the bot to your server:

   ```text
   https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot+applications.commands&permissions=3165184
   ```

### 2. Fill in `.env`

```ini
DISCORD_TOKEN=your bot token
KICK_CHANNEL=your Kick channel name
```

### 3. Let the bot reply in Kick chat (optional)

The bot can read Kick chat without a login. Without this step, its answers appear in Discord, where Kick viewers can't see them.

1. Turn on two-factor authentication in your Kick account settings.
2. Open the [Kick developer settings](https://kick.com/settings/developer) with your **streamer** account and create an app:
   - Redirect URL: `http://localhost:8787/callback`
   - Webhooks: off
   - Scopes: only **Write to chat feed**
3. Click **Create a BOT for this app**. Replies are posted as that bot.
4. Add the app's details to `.env`:

   ```ini
   KICK_CLIENT_ID=your client ID
   KICK_CLIENT_SECRET=your client secret
   ```

5. Start the bot and approve the Kick page that opens in your browser. The login is saved in `.kick_token.json`.

> **Keep `.env`, `.kick_token.json` and `cookies.txt` private.** They give access to your accounts. Git and the Docker image leave out all three.

## Usage

1. Start the bot: double-click `start.bat` on Windows, or run `.venv/bin/python bot.py` on Linux.
2. Join a voice channel in Discord and type `/join`.
3. Request a song with `!sr` in Kick chat, or with `/play` in Discord.

### Commands for everyone

| Kick chat | Discord | What it does |
|---|---|---|
| | `/join` | Brings the bot into your voice channel |
| `!sr <name or link>` | `/play`, `/sr` | Requests a song or playlist |
| `!song` | `/song` | Shows the current song and singer |
| `!queue` | `/queue` | Shows what's next |
| `!when` | `/when` | Tells you when your song plays |
| `!remove` | `/remove` | Removes your last waiting song |
| `!voteskip` | `/voteskip` | Votes to skip the current song |
| | `/pause` | Pauses or resumes |
| `!songhelp` | | Lists the commands |

A skip needs 3 votes in Kick chat, or half of the listeners in Discord.

### Commands for mods

| Kick chat | Discord | What it does |
|---|---|---|
| `!skip` | `/skip` | Skips without a vote |
| `!sr on`, `!sr off` | `/requests` | Opens or closes requests |
| `!remove <number>` | `/remove <number>` | Removes any song from the queue |
| `!clear` | `/clear` | Empties the queue; the current song keeps playing |
| `!block <name>`, `!unblock <name>` | `/block`, `/unblock` | Stops someone from requesting, or allows it again |
| `!blocksong [number]` | `/blocksong` | Blocks the current song or a waiting one |
| | `/blocked`, `/unblocksong` | Shows what's blocked, or allows a song again |
| | `/settings` | Changes the limits while the bot runs |
| | `/stop` | Empties the queue and leaves voice |

On Kick, mods are the channel's moderators and the streamer. On Discord, they are members with the **Manage Messages** permission.

### Player panel

Each song gets a "Now playing" message with a progress bar, the next songs and these buttons:

| | | | |
|---|---|---|---|
| Previous (mods) | Pause / Resume | Skip (others vote) | Stop (mods) |
| Back 10 sec | Forward 10 sec (mods) | Restart | Loop: one, all, off |
| Volume down | Volume up | Filter | Lyrics |
| Shuffle | Autoplay | Queue | Save to your DMs |

Only people in the bot's voice channel can use them.

## Configuration

### Settings in Discord

Mods can change these with `/settings`. Changes apply right away and are kept after a restart.

| Setting | Default |
|---|---|
| Waiting songs per person | 2 |
| Queue length | 50 songs |
| Longest song | 10 minutes |
| Songs a Kick viewer can add from one playlist | 5 |
| Votes to skip in Kick chat | 3 |
| Leave when alone in voice | after 10 minutes |
| Progress bar update | every 5 seconds |

`/settings` can also close song requests and turn off the "Now playing" messages in Kick chat. Those are only sent while the channel is live.

### Options in `.env`

| Option | Purpose |
|---|---|
| `DISCORD_TOKEN` | Discord bot token (required) |
| `KICK_CHANNEL` | Kick channel name (required) |
| `KICK_CLIENT_ID`, `KICK_CLIENT_SECRET` | Replies in Kick chat |
| `PROXY` | HTTP proxy, such as `http://127.0.0.1:8080`; the system proxy is used if this is empty |
| `OVERLAY_HOST` | `0.0.0.0` lets other computers read the overlay data |
| `YTDLP_COOKIES` | Path to a YouTube `cookies.txt`; one next to `bot.py` is found automatically |
| `YTDLP_COOKIES_FROM_BROWSER` | Reads cookies from a browser on the same computer, such as `firefox` |
| `INVIDIOUS_URL` | Preferred [Invidious](https://invidious.io/) instances, separated by commas |

Saved songs go into the `songs` folder. At 1 GB, the ones not played for the longest time are deleted. To change the limit, edit `SAVED_BYTES` in `bot.py`; `0` turns saving off.

## OBS overlay

The bot serves the current song on port 8788, for use in your own overlay page. This project doesn't include a page.

`GET /now-playing` returns:

```json
{
  "playing": true,
  "title": "Never Gonna Give You Up",
  "artist": "Rick Astley",
  "cover": "id=youtube%3AdQw4w9WgXcQ",
  "positionMs": 83000,
  "durationMs": 213000
}
```

- When nothing plays, the answer is only `{"playing": false}`.
- Load the cover from `/cover?` followed by the `cover` value. It's `null` while the cover is loading and empty if there is none.

If the bot and OBS run on different computers, set `OVERLAY_HOST=0.0.0.0` and open TCP port 8788 on the bot's computer. Anyone who can reach that port can see what's playing, but can't control the bot.

## Running on a server

The Kick login needs a browser on the same computer as the bot. For a server without one, run the bot on your own computer once, approve the login, then copy `.kick_token.json` to the server. Don't keep both copies running, or every request is answered twice.

To keep the bot running, create `/etc/systemd/system/sadpotify.service` and adjust the user and paths:

```ini
[Unit]
Description=Sadpotify
After=network-online.target
Wants=network-online.target

[Service]
User=youruser
WorkingDirectory=/home/youruser/sadpotify
ExecStart=/home/youruser/sadpotify/.venv/bin/python bot.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now sadpotify
```

## How it works

- **Kick chat** is read through the same public websocket the Kick website uses. It's unofficial, so a change at Kick can break it. Replies use Kick's official API.
- **Spotify links** only supply the song's name and artist. The bot plays the closest match on YouTube, or on SoundCloud if YouTube has none, so it can sometimes pick a different version.
- **Autoplay** follows the last 5 requested songs. It avoids repeating a singer within 5 songs or any of the last 200 songs, and skips covers, live versions and long mixes unless someone requested one.
- **Names from Discord** are never shown in Kick chat.

## Troubleshooting

**Songs suddenly stop working.** YouTube probably changed something. Update yt-dlp and restart the bot:

```powershell
.venv\Scripts\python -m pip install -U "yt-dlp[default]"
```

On Linux, use `.venv/bin/python` instead. With Docker, run `docker compose pull && docker compose up -d`; the image is rebuilt every week with the newest yt-dlp.

**YouTube is blocking the bot.** This is common on shared proxies and servers. Check that Deno or Node.js is installed and yt-dlp is up to date. If it continues, put a `cookies.txt` exported from a browser signed in to YouTube next to `bot.py`. Use a spare account, because YouTube can ban accounts used this way.

**The bot joins, but there's no sound.** Discord voice needs UDP, which HTTP proxies don't carry; use a VPN or your proxy app's TUN mode. The `Voice check` line in the log should say `encryption ready`. If it doesn't, reinstall the versions in `requirements.txt`.

**A Spotify link plays the wrong version.** Request the YouTube link of the version you want.

**A slash command is missing.** Press Ctrl+R in Discord to refresh it.

## Development

Run the tests on Windows:

```powershell
.venv\Scripts\python -m unittest
```

GitHub Actions runs them inside the Docker image on every push and pull request, and publishes the image from `main` if they pass.

| File | Contents |
|---|---|
| `bot.py` | Song lookup, queue, playback and commands |
| `panel.py` | Discord buttons and the settings menu |
| `autoplay.py` | Picks similar songs |
| `kick_chat.py` | Kick login and chat messages |
| `overlay.py` | Overlay data for OBS |

To use other button icons, replace the pictures in `icons`, delete the `songbot_` emojis from your app in the Discord developer portal, and restart the bot.

## License

[MIT](LICENSE)

## Credits and disclaimer

Built with [discord.py](https://github.com/Rapptz/discord.py), [yt-dlp](https://github.com/yt-dlp/yt-dlp) and [FFmpeg](https://ffmpeg.org/). The button icons are from [Lucide](https://lucide.dev) and use the [ISC license](icons/LICENSE).

This project isn't affiliated with Kick, Discord, YouTube, Spotify or SoundCloud. Downloading or streaming music may break a service's terms or copyright law, and songs played on stream can get your videos muted or removed. You're responsible for how you use it.
