"""Which song autoplay plays next. Songs are small dicts here: video, title, name, artist."""
import json
import random
import re
import unicodedata

ARTIST_GAP = 5  # songs before the same artist may come again
MIN_SECONDS = 60
# Versions nobody asked for. Allowed when a recent request was of the same kind.
KINDS = {
    "live": r"[(\[][^)\]]*\blive\b|\blive (at|from|on|version|session|performance|concert)\b|[-|–] live\s*(?:$|[^\w\s]|\d)|اجرای زنده",
    "cover": r"[(\[][^)\]]*\bcover\b|\bcover(ed)? (by|version)\b|\bcover$|کاور",
    "karaoke": r"\b(karaoke|instrumental|backing track)\b",
    "edit": r"\b(sped[ -]?up|nightcore|slowed|reverb|8d|bass ?boosted)\b",
    "mix": r"\b(mega ?mix|full album|compilation|playlist|mixtape|greatest hits"
           r"|best songs|\d+ hours?)\b",
}


def kinds(title):
    return {kind for kind, pattern in KINDS.items() if re.search(pattern, title, re.I)}


def words(text):
    """Lowercase words without accents, brackets and "ft. somebody"."""
    text = unicodedata.normalize("NFKD", text).casefold()
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text)
    text = re.sub(r"\b(ft|feat|featuring)\b.*", " ", text)
    return re.findall(r"\w+", text)


def artist_keys(artist):
    """{"nickyjam", "enriqueiglesias"} for "Nicky Jam & Enrique Iglesias"."""
    artist = re.sub(r" and \d+ more$| - topic$", "", artist, flags=re.I)
    parts = re.split(r"[,&/;+]|\s(?:x|y|and|vs\.?|feat\.?|ft\.?|featuring)\s", artist, flags=re.I)
    keys = {re.sub(r"(vevo|official|tv)$", "", "".join(words(p))) for p in parts}
    return keys - {""}


def same_song(a, b):
    """True for the same video, or another version of the song by the same artist."""
    if a["video"] and a["video"] == b["video"]:
        return True

    def name_in(one, other):
        name = set(words(one["name"]))
        return bool(name) and name <= set(words(other["title"]) + words(other["name"]))

    def artist_in(one, other):  # some titles are "Song - Artist", so look everywhere
        text = "".join(words(other["artist"]) + words(other["title"]))
        return any(len(k) > 2 and k in text for k in artist_keys(one["artist"]))
    return (name_in(a, b) or name_in(b, a)) and bool(
        artist_keys(a["artist"]) & artist_keys(b["artist"]) or artist_in(a, b) or artist_in(b, a))


def candidate(entry):
    """Song dict from a YouTube list entry."""
    title = re.sub(r"^\d+\.\s+", "", entry.get("title") or "")
    channel = entry.get("channel") or entry.get("uploader") or ""
    name, artist = title, channel
    if m := re.match(r"(.+?)\s+[-–—|]\s+(.+)", title):
        artist, name = m[1], m[2]
        # Some titles are "Song - Artist"; the channel name tells.
        if artist_keys(channel) & artist_keys(name) and not artist_keys(channel) & artist_keys(artist):
            artist, name = name, artist
    return {"video": entry["id"], "title": title, "name": name, "artist": artist,
            "seconds": entry.get("duration") or 0}


async def radio(run_ytdlp, video):
    """Songs similar to a YouTube video, best first: YouTube Music's radio, else YouTube's mix."""
    entries = []
    for site, prefix in (("music", "RDAMVM"), ("www", "RD")):
        try:
            data = json.loads(await run_ytdlp(
                "--yes-playlist", "--flat-playlist", "-J", "--playlist-end", "50", "--",
                f"https://{site}.youtube.com/watch?v={video}&list={prefix}{video}"))
        except Exception:
            if site == "www":
                raise
            continue
        entries = [e for e in data.get("entries") or [] if e.get("id") and e["id"] != video]
        if entries:
            break
    return [candidate(e) for e in entries]


def pick(lists, played, skipped, disliked, avoid, max_seconds, allowed=frozenset()):
    """Choose a song, or None.

    lists: similar songs for each recent request, latest request first
    played: everything played or lined up, oldest first; skipped: never again
    disliked: {artist key: times skipped}; avoid: video ids; allowed: kinds()
    """
    scores, songs = {}, {}
    for age, similar in enumerate(lists):
        for rank, song in enumerate(similar):
            songs.setdefault(song["video"], song)
            # Songs in several lists add up, so they come first.
            scores[song["video"]] = scores.get(song["video"], 0) + 0.8 ** age / (rank + 5)
    done = [*played, *skipped]
    usable = [s for v, s in songs.items()
              if v not in avoid and MIN_SECONDS <= s["seconds"] <= max_seconds
              and kinds(s["title"]) <= allowed and not any(same_song(s, d) for d in done)]
    for gap in (ARTIST_GAP, 1, 0):  # rather an artist again than silence
        recent = set().union(*(artist_keys(p["artist"]) for p in played[-gap:])) if gap else set()
        fresh = [s for s in usable if not artist_keys(s["artist"]) & recent]
        if fresh:
            break
    else:
        return None

    def weight(song):
        skips = max((disliked.get(k, 0) for k in artist_keys(song["artist"])), default=0)
        return scores[song["video"]] * 0.3 ** min(skips, 5)
    best = sorted(fresh, key=weight, reverse=True)[:12]
    return random.choices(best, [weight(s) for s in best])[0]
