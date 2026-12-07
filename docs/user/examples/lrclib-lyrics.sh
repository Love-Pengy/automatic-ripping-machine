#!/usr/bin/env bash
# arm-hook: Write .lrc lyrics files from LRCLIB beside the tracks a music session encoded
# arm-input: MODE       label="Lyrics"                    values=synced,plain default=synced
# arm-input: OVERWRITE  label="Replace existing .lrc files" values=no,yes default=no
# arm-input: LRCLIB_URL label="LRCLIB API URL"            default="https://lrclib.net/api"
#
# Subscribe the channel to session.completed and session.partial, and set its
# timeout to 120 seconds. For each track the session encoded, the script asks
# LRCLIB (lrclib.net, free, no key) by the song's title, artist, album and
# length, and writes the lyrics to <track>.lrc beside the file, where
# Jellyfin, Navidrome and Plex look for them.
#
#   MODE=synced  synced lyrics (each line led by its time) when LRCLIB has
#                them, else the plain lyrics
#   MODE=plain   the lyrics without times
#
# A .lrc file that is already there is yours: it is kept unless
# OVERWRITE=yes. A track LRCLIB has no lyrics for, or lists as instrumental,
# is skipped. The run fails only when LRCLIB cannot be reached, or the time
# runs out, so the reason shows on the channel.
#
# Needs nothing beyond the backend image: bash and the Python standard library.
set -euo pipefail

case "${ARM_EVENT_TYPE:-}" in
session.completed | session.partial) ;;
*) exit 0 ;;
esac
[[ "${ARM_MEDIA_TYPE:-}" == music ]] || exit 0

exec python3 - <<'PY'
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = "ARM lrclib-lyrics hook (https://github.com/shitwolfymakes/automatic-ripping-machine)"
REQUEST_TIMEOUT_S = 10
PAUSE_S = 0.5  # LRCLIB asks for a short pause between requests
BUDGET_S = 110  # stay inside a 120 s channel timeout
MAX_FAILURES_IN_A_ROW = 3
LINE_TIMES = re.compile(r"^\s*(?:\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\])+")
WORD_TIMES = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")
HEADER_LINE = re.compile(r"^\s*\[[A-Za-z#]+:[^\]]*\]\s*$")


class Unreachable(Exception):
    """LRCLIB gave no answer: a network error, a timeout or a server error."""


def plain_from_synced(text):
    """LRC as plain lyrics: header lines dropped, each line's times taken out."""
    lines = (
        WORD_TIMES.sub("", LINE_TIMES.sub("", line)).strip() for line in text.splitlines() if not HEADER_LINE.match(line)
    )
    return "\n".join(lines).strip()


def lookup(base_url, title, artist, album, duration):
    """LRCLIB's answer for one track, or None when it has none (404)."""
    params = {"track_name": title, "artist_name": artist}
    if album:
        params["album_name"] = album
    if isinstance(duration, int) and 1 <= duration <= 3600:
        params["duration"] = duration
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/get?{urllib.parse.urlencode(params)}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise Unreachable(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise Unreachable(str(getattr(exc, "reason", exc))) from exc


def lyrics_text(answer, mode):
    """The text the .lrc file gets in `mode`, or None when there is none."""
    if not isinstance(answer, dict) or answer.get("instrumental") is True:
        return None
    synced = answer.get("syncedLyrics") if isinstance(answer.get("syncedLyrics"), str) else ""
    plain = answer.get("plainLyrics") if isinstance(answer.get("plainLyrics"), str) else ""
    plain = plain.strip() or plain_from_synced(synced)
    text = synced.strip() if mode == "synced" and synced.strip() else plain
    return text or None


def write_atomically(path, text):
    """Write `text` (ending in a newline) to `path` through a temporary file, so no reader sees half of it."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text if text.endswith("\n") else f"{text}\n", encoding="utf-8")
    os.replace(tmp, path)


def main():
    media_root = Path(os.environ.get("ARM_MEDIA_ROOT") or "/media").resolve()
    artist = os.environ.get("ARM_ARTIST", "")
    album = os.environ.get("ARM_ALBUM", "")
    mode = os.environ.get("MODE") or "synced"
    overwrite = os.environ.get("OVERWRITE") == "yes"
    base_url = os.environ.get("LRCLIB_URL") or "https://lrclib.net/api"
    try:
        outputs = json.loads(os.environ.get("ARM_OUTPUTS") or "[]")
    except ValueError:
        print("ARM_OUTPUTS is not JSON; nothing to do", file=sys.stderr)
        return 1
    if not artist:
        print("no artist known for this disc; LRCLIB needs one, so no lyrics were looked up")
        return 0

    deadline = time.monotonic() + BUDGET_S
    counts = {"written": 0, "kept": 0, "not found": 0, "failed": 0, "missing": 0}
    failures_in_a_row = 0
    first = True
    for output in outputs:
        title = (output.get("title") or "").strip()
        audio = (media_root / str(output.get("path", ""))).resolve()
        if not title or not audio.is_relative_to(media_root) or not audio.is_file():
            counts["missing"] += 1
            print(f"skipped {output.get('path')}: no title or no such file")
            continue
        lrc = audio.with_suffix(".lrc")
        if lrc.exists() and not overwrite:
            counts["kept"] += 1
            print(f"kept {lrc.name}: it is already there")
            continue
        if time.monotonic() >= deadline:
            print(f"ran out of time before {audio.name}; raise the channel timeout", file=sys.stderr)
            return 1
        if not first:
            time.sleep(PAUSE_S)
        first = False
        try:
            answer = lookup(base_url, title, artist, album, output.get("duration_seconds"))
        except Unreachable as exc:
            failures_in_a_row += 1
            counts["failed"] += 1
            print(f"LRCLIB failed for {title}: {exc}", file=sys.stderr)
            if failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
                print("LRCLIB cannot be reached; stopping", file=sys.stderr)
                return 1
            continue
        failures_in_a_row = 0
        text = lyrics_text(answer, mode)
        if text is None:
            counts["not found"] += 1
            print(f"no lyrics for {title}")
            continue
        write_atomically(lrc, text)
        counts["written"] += 1
        print(f"wrote {lrc.name}")

    print("lyrics: " + ", ".join(f"{n} {what}" for what, n in counts.items()))
    return 0


sys.exit(main())
PY
