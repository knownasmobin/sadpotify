# Kick song requests in Discord

Kick chatters type `!sr <song name>` or `!sr <song, artist, Spotify, YouTube or SoundCloud link/playlist>`. The bot plays the songs in your Discord voice channel.

## Install (once)

You need Python 3.13, [ffmpeg](https://ffmpeg.org/) and [Deno](https://deno.com/) or Node.js 22+ (yt-dlp uses it for YouTube). On Windows, open PowerShell in this folder and run:

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

On Linux, see [Linux server](#linux-server).

## Setup (once)

1. Open <https://discord.com/developers/applications>, click **New Application** and name it.
2. On the **Bot** page, click **Reset Token** and copy the token. Never share it: whoever has it controls the bot.
3. Open `.env` in this folder and fill in the first two lines:
   ```
   DISCORD_TOKEN=your token
   KICK_CHANNEL=your Kick channel name
   ```
4. On the **General Information** page, copy the **Application ID**. Put it into this address and open it to invite the bot:
   `https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot+applications.commands&permissions=3165184`

## Replies in Kick chat (optional, once)

Without this, answers to Kick commands appear in the Discord channel where you typed `/join`, so chatters can't see them.

1. Turn on two-factor authentication in your Kick account settings.
2. Open <https://kick.com/settings/developer> with your **streamer** account and create an app. Set the redirect URL to exactly:
   `http://localhost:8787/callback`
   Leave webhooks off. Under scopes, tick only **Write to chat feed**. Then click **Create a BOT for this app**: replies are posted as that bot.
3. Put the Client ID and Client Secret in `.env`:
   ```
   KICK_CLIENT_ID=...
   KICK_CLIENT_SECRET=...
   ```
4. Start the bot. A Kick page opens in your browser: approve it. The login is saved in `.kick_token.json`; keep that file private.

## Use

1. Double-click `start.bat` and keep the window open.
2. Join a voice channel in Discord. `/play` and `/sr` bring the bot into it automatically. Kick requests need `/join` first.

| Kick chat | Discord | Does |
|---|---|---|
| `!sr <name, link or playlist>` | `/play` or `/sr` | Requests a song or playlist; `/play` also joins your voice channel |
| `!when` | `/when` | Tells you when your song plays |
| `!song` | `/song` | Shows the current song's name and singer |
| `!queue` | `/queue` | Shows what's next |
| `!voteskip` | `/voteskip` | Votes to skip: 3 votes in Kick chat, or half of the listeners in Discord |
| `!remove` | `/remove` | Removes your last waiting song |
| `!songhelp` | | Lists the commands |
| | `/join` | Brings the bot into your voice channel |
| | `/pause` | Pauses or resumes |

Mods only:

| Kick chat | Discord | Does |
|---|---|---|
| `!skip` | `/skip` | Skips without a vote |
| `!sr off`, `!sr on` | `/requests` | Closes or opens requests; mods can always request |
| `!remove <number>` | `/remove` | Removes any song by its number in the queue |
| `!block <name>`, `!unblock <name>` | `/block`, `/unblock` | Stops someone from requesting, or allows it again |
| `!blocksong`, `!blocksong <number>` | `/blocksong` | Blocks the current song or a waiting one |
| | `/blocked`, `/unblocksong` | Shows what's blocked; allows a song again |
| | `/settings` | Dashboard to change the limits while the bot runs |
| `!clear` | | Empties the queue |
| | `/stop` | Empties the queue and leaves voice |

### Buttons in Discord

The "Now playing" message has a progress bar (it moves every 5 seconds), buttons and the list of next songs. You must be in the bot's voice channel to use them.

| | | | |
|---|---|---|---|
| Previous (mods) | Pause / Resume | Skip (others vote) | Stop (mods) |
| Back 10 sec | Forward 10 sec (mods) | Restart the song | Loop: one, all, off |
| Volume down | Volume up | Sound filter | Lyrics, only for you |
| Shuffle the queue | Autoplay similar songs | Show the queue | Save the song to your DMs |

On its first start the bot uploads the pictures in the `icons` folder to its own Discord app as emojis. To use other pictures, delete the `songbot_` emojis in the Discord developer portal, replace the files and restart.

**Autoplay** follows the last 5 songs people asked for and lines up 3 songs like them. It doesn't repeat a singer within 5 songs or any of the last 200 songs, and leaves out live versions, covers, karaoke, sped-up edits and long mixes unless one of those requests was one too. A skipped autoplay song doesn't come back, and its singer comes up less until somebody requests them. The panel shows what's up next; while autoplay decides, the menu below the buttons swaps it for another song.

A volume other than 100% or a filter uses a little more CPU, because the song has to be re-encoded.

Kick mods are your channel's moderators and you. Discord mods are people with the **Manage Messages** permission; change that in Server Settings > Integrations.

Each new song is announced in Kick chat while your channel is live, if the bot has a Kick login. Kick requesters are mentioned with @; names of people who request from Discord are never shown in Kick.

The queue, volume, filter, loop, autoplay and block list are saved in `state.json` and come back after a restart; type `/join` to continue. `/stop` empties the queue.

Played songs are kept in the `songs` folder, so a repeated song needs no lookup or download. At 1 GB the bot deletes the ones that weren't played for longest. To change the limit, edit `SAVED_BYTES` at the top of `bot.py` (`0` turns saving off). The folder can be deleted at any time while the bot is stopped.

If nobody but the bot is in the voice channel for 10 minutes, it leaves and keeps the queue; `/join` continues.

Limits: 10 minutes per song, 2 waiting songs per person, 5 songs from a playlist for Kick viewers (mods and Discord can add whole playlists), no livestreams. Spotify, YouTube and SoundCloud playlist links add their individual tracks to the queue (up to the 50-song queue limit). Mods change these limits, the number of votes and the leave time with `/settings`, without a restart.

Spotify links are looked up with Spotify's public track information, then the bot finds the closest YouTube version and plays that (Spotify's audio stream itself needs a Spotify login). If YouTube has no usable version it tries SoundCloud. SoundCloud label tracks that are DRM protected are matched on YouTube instead. Spotify, YouTube and SoundCloud playlist links queue each track separately (up to the 50-song queue limit), so the 2-waiting-song limit applies to those tracks too. Before playing, yt-dlp downloads the audio to a temporary file; this avoids expired links, broken proxy streams and format mismatches for YouTube, SoundCloud and Spotify requests alike.

## Problems

- **Songs suddenly stop working:** YouTube changed something. Update yt-dlp:
  `.venv\Scripts\python -m pip install -U "yt-dlp[default]"`
- **YouTube says "confirm you're not a bot":** make sure Deno or Node.js is installed (`deno --version` or `node --version`), because yt-dlp needs it for YouTube challenges. The bot already retries with alternate YouTube players. If it still happens, export a `cookies.txt` from a browser logged in to YouTube, put it next to `bot.py`, and restart (or set `YTDLP_COOKIES=cookies.txt` in `.env`). Keep the cookies file private. If the browser is on the same machine, `YTDLP_COOKIES_FROM_BROWSER=chrome` in `.env` is an alternative. After the cookies expire, the bot automatically falls back to a public Invidious instance (no API key is needed); set `INVIDIOUS_URL=` in `.env` to a comma-separated list of preferred instances if the default is down.
- **A Spotify song plays the wrong video:** its title/artist is used to search YouTube. Request the exact YouTube version instead for that song.
- **The bot joins voice and sends audio, but nobody hears anything:** a fresh install can pick up davey 0.2, which is incompatible with discord.py 2.7.1's voice encryption. Install the pinned version from `requirements.txt` (`davey>=0.1.0,<0.2.0`) and restart. The log line `Voice check` should say `encryption ready`.
- **Bot joins but there is no sound, or `/join` fails:** Discord voice uses UDP, which an HTTP proxy doesn't carry. Turn on TUN mode (or "VPN mode") in your proxy app.
- **Nothing connects:** set `PROXY=` in `.env`, for example `http://127.0.0.1:2080`.

## OBS overlay

The bot shares the current song, singer, time and cover on port 8788. An overlay page can read it from `/now-playing` and `/cover`; the overlay page itself is not part of this project.

- **Bot and OBS on the same PC:** nothing to set. Use your overlay page as the browser source in OBS.
- **Bot on a server:** put `OVERLAY_HOST=0.0.0.0` in the server's `.env`, open TCP port 8788 in its firewall, restart the bot, and add `?bot=http://SERVER_IP:8788` to the end of the overlay's address in OBS.

Anyone who knows the server's address can then see what's playing, but can't control anything.

## Linux server

Copy the project to `~/songbot`, **without** a Windows `.venv` folder. Bring your `.env` and, if you have one, `.kick_token.json`; both hold secrets, so copy them directly and never through GitHub. Then on the server:

```bash
sudo apt update && sudo apt install -y python3 python3-venv ffmpeg curl unzip
curl -fsSL https://deno.land/install.sh | sudo DENO_INSTALL=/usr/local sh
cd ~/songbot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python bot.py
```

Stop your old copy of the bot before starting the server copy, otherwise both use the same Kick login. For 24/7 running, create a systemd service with `WorkingDirectory` set to the project folder and `ExecStart` set to `.venv/bin/python bot.py`, then enable it with `systemctl`. Only the OBS overlay needs an open port (see above). If YouTube is blocked on the server, fill `PROXY` in `.env`; Discord voice still needs a TUN/VPN connection because an HTTP proxy cannot carry its UDP audio.
