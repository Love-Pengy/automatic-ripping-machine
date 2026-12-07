"""The example hook docs/user/examples/lrclib-lyrics.sh, run the way the Backend runs a bash channel, against a
fake LRCLIB."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from arm_backend.notifications.bash_runner import build_env, run_script
from arm_backend.notifications.script_meta import read_script_info
from arm_common.schemas import BashRunResult

_EXAMPLES = Path(__file__).resolve().parents[3] / "docs" / "user" / "examples"
_SCRIPT = "lrclib-lyrics.sh"
_SYNCED = "[00:01.00] First line\n[00:04.50] Second line"
_PLAIN = "First line\nSecond line"


class FakeLrclib:
    """Answers `/api/get` from `answers` by track name (404 when absent); records each query."""

    def __init__(self) -> None:
        self.answers: dict[str, tuple[int, Any]] = {}
        self.queries: list[dict[str, str]] = []
        self.headers: list[dict[str, str]] = []


@pytest.fixture
def lrclib() -> Iterator[tuple[FakeLrclib, str]]:
    fake = FakeLrclib()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - the http.server hook's name
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            fake.queries.append(query)
            fake.headers.append(dict(self.headers))
            status, body = fake.answers.get(query.get("track_name", ""), (404, {"name": "TrackNotFound"}))
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield fake, f"http://127.0.0.1:{server.server_port}/api"
    finally:
        server.shutdown()
        server.server_close()


def _album(media: Path, *names: str) -> list[dict[str, Any]]:
    """An album folder under `media` with one file per name; its outputs as the session event lists them."""
    folder = media / "Radiohead" / "OK Computer"
    folder.mkdir(parents=True, exist_ok=True)
    outputs = []
    for number, name in enumerate(names, start=1):
        path = folder / f"{number:02d} - {name} - flac.flac"
        path.write_bytes(b"fLaC")
        outputs.append(
            {
                "path": path.relative_to(media).as_posix(),
                "track_number": number,
                "title": name,
                "duration_seconds": 200 + number,
            }
        )
    return outputs


async def _run(
    media: Path,
    outputs: list[dict[str, Any]],
    url: str,
    *,
    event_type: str = "session.completed",
    media_type: str = "music",
    artist: str = "Radiohead",
    inputs: dict[str, str] | None = None,
) -> BashRunResult:
    context = {
        "event_type": event_type,
        "media_type": media_type,
        "artist": artist,
        "album": "OK Computer",
        "outputs": json.dumps(outputs),
    }
    env = build_env(
        context,
        title="t",
        body="b",
        inputs={"MODE": "synced", "OVERWRITE": "no", "LRCLIB_URL": url, **(inputs or {})},
        media_root=str(media),
        raw_root="/raw",
    )
    return await run_script(_EXAMPLES / _SCRIPT, title="t", body="b", env=env, timeout_seconds=60)


def _lrc(media: Path, number: int, name: str) -> Path:
    return media / "Radiohead" / "OK Computer" / f"{number:02d} - {name} - flac.lrc"


def test_the_header_declares_its_inputs() -> None:
    info = read_script_info(str(_EXAMPLES), _SCRIPT)
    assert [(i.key, i.default, list(i.values or [])) for i in info.inputs] == [
        ("MODE", "synced", ["synced", "plain"]),
        ("OVERWRITE", "no", ["no", "yes"]),
        ("LRCLIB_URL", "https://lrclib.net/api", []),
    ]
    assert (_EXAMPLES / _SCRIPT).stat().st_mode & 0o111


async def test_synced_lyrics_go_into_a_lrc_file_beside_each_track(
    tmp_path: Path, lrclib: tuple[FakeLrclib, str]
) -> None:
    fake, url = lrclib
    fake.answers["Airbag"] = (200, {"plainLyrics": _PLAIN, "syncedLyrics": _SYNCED, "instrumental": False})
    fake.answers["Paranoid Android"] = (200, {"plainLyrics": "Only plain", "syncedLyrics": None})
    outputs = _album(tmp_path, "Airbag", "Paranoid Android")

    result = await _run(tmp_path, outputs, url)

    assert result.ok, result
    assert _lrc(tmp_path, 1, "Airbag").read_text(encoding="utf-8") == _SYNCED + "\n"
    assert _lrc(tmp_path, 2, "Paranoid Android").read_text(encoding="utf-8") == "Only plain\n"
    assert fake.queries[0] == {
        "track_name": "Airbag",
        "artist_name": "Radiohead",
        "album_name": "OK Computer",
        "duration": "201",
    }
    assert fake.headers[0]["User-Agent"].startswith("ARM lrclib-lyrics hook")
    assert "lyrics: 2 written, 0 kept, 0 not found, 0 failed, 0 missing" in result.stdout
    assert not list(tmp_path.rglob(".*.tmp"))


async def test_plain_mode_writes_the_lyrics_without_times(tmp_path: Path, lrclib: tuple[FakeLrclib, str]) -> None:
    fake, url = lrclib
    fake.answers["Airbag"] = (200, {"plainLyrics": None, "syncedLyrics": f"[ar:Radiohead]\n{_SYNCED}"})
    outputs = _album(tmp_path, "Airbag")

    result = await _run(tmp_path, outputs, url, inputs={"MODE": "plain"})

    assert result.ok, result
    assert _lrc(tmp_path, 1, "Airbag").read_text(encoding="utf-8") == _PLAIN + "\n"


async def test_an_lrc_file_already_there_is_kept_unless_overwrite(
    tmp_path: Path, lrclib: tuple[FakeLrclib, str]
) -> None:
    fake, url = lrclib
    fake.answers["Airbag"] = (200, {"plainLyrics": _PLAIN, "syncedLyrics": _SYNCED})
    outputs = _album(tmp_path, "Airbag")
    _lrc(tmp_path, 1, "Airbag").write_text("[00:00.00] My own\n", encoding="utf-8")

    kept = await _run(tmp_path, outputs, url)

    assert kept.ok, kept
    assert _lrc(tmp_path, 1, "Airbag").read_text(encoding="utf-8") == "[00:00.00] My own\n"
    assert fake.queries == []

    replaced = await _run(tmp_path, outputs, url, inputs={"OVERWRITE": "yes"})

    assert replaced.ok, replaced
    assert _lrc(tmp_path, 1, "Airbag").read_text(encoding="utf-8") == _SYNCED + "\n"


async def test_misses_instrumentals_and_missing_files_are_skipped(
    tmp_path: Path, lrclib: tuple[FakeLrclib, str]
) -> None:
    fake, url = lrclib
    fake.answers["Fitter Happier"] = (200, {"instrumental": True, "plainLyrics": None, "syncedLyrics": None})
    outputs = _album(tmp_path, "Unknown Song", "Fitter Happier")
    outputs.append({"path": "Radiohead/OK Computer/gone.flac", "track_number": 3, "title": "Gone"})
    outputs.append({"path": "../outside.flac", "track_number": 4, "title": "Outside"})

    result = await _run(tmp_path, outputs, url)

    assert result.ok, result
    assert not list(tmp_path.rglob("*.lrc"))
    assert "lyrics: 0 written, 0 kept, 2 not found, 0 failed, 2 missing" in result.stdout


@pytest.mark.parametrize(
    ("event_type", "media_type"),
    [("session.failed", "music"), ("rip.completed", "music"), ("session.completed", "movie")],
)
async def test_other_events_and_video_sessions_do_nothing(
    tmp_path: Path, lrclib: tuple[FakeLrclib, str], event_type: str, media_type: str
) -> None:
    fake, url = lrclib
    outputs = _album(tmp_path, "Airbag")

    result = await _run(tmp_path, outputs, url, event_type=event_type, media_type=media_type)

    assert result.ok, result
    assert fake.queries == []
    assert result.stdout == ""


async def test_a_disc_with_no_artist_is_not_looked_up(tmp_path: Path, lrclib: tuple[FakeLrclib, str]) -> None:
    fake, url = lrclib
    outputs = _album(tmp_path, "Track 01")

    result = await _run(tmp_path, outputs, url, artist="")

    assert result.ok, result
    assert fake.queries == []
    assert "no artist known" in result.stdout


async def test_a_partial_session_gets_lyrics_too(tmp_path: Path, lrclib: tuple[FakeLrclib, str]) -> None:
    fake, url = lrclib
    fake.answers["Airbag"] = (200, {"plainLyrics": _PLAIN})
    outputs = _album(tmp_path, "Airbag")

    result = await _run(tmp_path, outputs, url, event_type="session.partial")

    assert result.ok, result
    assert _lrc(tmp_path, 1, "Airbag").exists()


async def test_an_lrclib_error_on_one_track_is_reported_and_the_rest_go_on(
    tmp_path: Path, lrclib: tuple[FakeLrclib, str]
) -> None:
    fake, url = lrclib
    fake.answers["Airbag"] = (500, {"error": "boom"})
    fake.answers["Paranoid Android"] = (200, {"plainLyrics": _PLAIN})
    outputs = _album(tmp_path, "Airbag", "Paranoid Android")

    result = await _run(tmp_path, outputs, url)

    assert result.ok, result
    assert "LRCLIB failed for Airbag: HTTP 500" in result.stderr
    assert _lrc(tmp_path, 2, "Paranoid Android").exists()
    assert "1 written, 0 kept, 0 not found, 1 failed" in result.stdout


async def test_an_unreachable_lrclib_fails_the_run(tmp_path: Path) -> None:
    outputs = _album(tmp_path, "One", "Two", "Three", "Four")

    # Nothing listens on port 9 (discard) here: every request is refused at once.
    result = await _run(tmp_path, outputs, "http://127.0.0.1:9/api")

    assert not result.ok
    assert result.exit_code == 1
    assert "LRCLIB cannot be reached; stopping" in result.stderr
    assert not list(tmp_path.rglob("*.lrc"))
