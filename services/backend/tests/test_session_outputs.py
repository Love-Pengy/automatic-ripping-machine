"""What a session wrote, added to its `session.*` notification for hooks: media type, artist, album, outputs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from arm_backend.config import Settings
from arm_backend.notification_dispatcher import MessageDispatcher, message_payload
from arm_backend.notification_format import context_from_message
from arm_backend.notifications.bash_runner import build_env
from arm_backend.notifications.message import Message
from arm_backend.session_outputs import session_output_details
from arm_common import (
    Config,
    DiscType,
    Event,
    Job,
    JobStatus,
    MediaType,
    Session,
    SessionApplication,
    SessionApplicationStatus,
    Track,
    TrackKind,
    TranscodeTask,
    TranscodeTaskStatus,
)
from tests._fakes import FakeSession

_JOB = "job_01JZXR7K3M5Q8N4VWA00000001"


def _track(index: int, **kw: Any) -> Track:
    return Track(id=f"trk_{index}", job_id=_JOB, kind=TrackKind.AUDIO_TRACK, index=index, source_ref=str(index), **kw)


def _task(index: int, status: TranscodeTaskStatus = TranscodeTaskStatus.DONE, path: str | None = "") -> TranscodeTask:
    return TranscodeTask(
        id=f"txt_{index}",
        session_application_id="sap_1",
        source_track_id=f"trk_{index}",
        status=status,
        output_path=f"Radiohead/OK Computer/0{index} - song.flac" if path == "" else path,
        attempts=0,
        progress_pct=100,
    )


def _seed(db: FakeSession, *, music: bool = True) -> None:
    db.rows["jobs"] = [
        Job(
            id=_JOB,
            drive_id="drv_x",
            disc_type=DiscType.CD if music else DiscType.DVD,
            media_type=MediaType.MUSIC if music else MediaType.MOVIE,
            title="OK Computer" if music else "Iron Man",
            status=JobStatus.RIPPED,
            metadata_json={
                "music": {
                    "artist": "Radiohead",
                    "album": "OK Computer",
                    "tracks": [{"title": "Airbag"}, {"title": "Paranoid Android"}, {"title": "Subterranean"}],
                }
            }
            if music
            else {},
        )
    ]
    db.rows["sessions"] = [
        Session(
            id="ses_1",
            name="Music to FLAC" if music else "Movies",
            media_type=MediaType.MUSIC if music else MediaType.MOVIE,
            rip_preset_id="rpr_1",
            output_path_template="{album}",
        )
    ]
    db.rows["session_applications"] = [
        SessionApplication(
            id="sap_1", session_id="ses_1", job_id=_JOB, status=SessionApplicationStatus.DONE, overwrite=False
        )
    ]
    db.rows["tracks"] = [
        _track(2, duration_seconds=383),
        _track(1, expected_duration_seconds=284),
        _track(3),
    ]
    db.rows["transcode_tasks"] = [
        _task(2),
        _task(1),
        _task(3, status=TranscodeTaskStatus.FAILED),
    ]


async def test_a_music_session_lists_its_finished_outputs_in_track_order() -> None:
    db = FakeSession()
    _seed(db)

    details = await session_output_details(db, "sap_1")

    assert details == {
        "media_type": "music",
        "artist": "Radiohead",
        "album": "OK Computer",
        "outputs": [
            {
                "path": "Radiohead/OK Computer/01 - song.flac",
                "track_number": 1,
                "title": "Airbag",
                "duration_seconds": 284,
            },
            {
                "path": "Radiohead/OK Computer/02 - song.flac",
                "track_number": 2,
                "title": "Paranoid Android",
                "duration_seconds": 383,
            },
        ],
    }


async def test_a_video_session_has_no_artist_or_album_and_titles_its_outputs() -> None:
    db = FakeSession()
    _seed(db, music=False)
    db.rows["tracks"] = [
        Track(id="trk_1", job_id=_JOB, kind=TrackKind.VIDEO_TITLE, index=1, source_ref="0", title="Extras"),
        Track(id="trk_2", job_id=_JOB, kind=TrackKind.VIDEO_TITLE, index=2, source_ref="1"),
    ]
    db.rows["transcode_tasks"] = [_task(1, path="Iron Man/extras.mkv"), _task(2, path="Iron Man/movie.mkv")]

    details = await session_output_details(db, "sap_1")

    assert details["media_type"] == "movie"
    assert (details["artist"], details["album"]) == ("", "")
    assert [(o["title"], o["path"], o["duration_seconds"]) for o in details["outputs"]] == [
        ("Extras", "Iron Man/extras.mkv", None),
        ("Iron Man", "Iron Man/movie.mkv", None),
    ]


async def test_a_session_with_no_finished_outputs_lists_none() -> None:
    db = FakeSession()
    _seed(db)
    db.rows["transcode_tasks"] = [_task(1, status=TranscodeTaskStatus.FAILED)]

    assert await session_output_details(db, "sap_1") == {
        "media_type": "music",
        "artist": "",
        "album": "",
        "outputs": [],
    }


async def test_an_output_whose_track_is_gone_is_left_out() -> None:
    db = FakeSession()
    _seed(db)
    db.rows["tracks"] = [_track(1)]

    assert [o["track_number"] for o in (await session_output_details(db, "sap_1"))["outputs"]] == [1]


async def test_nothing_is_added_when_the_application_session_or_job_is_gone() -> None:
    db = FakeSession()
    assert await session_output_details(db, "sap_missing") == {}
    _seed(db)
    db.rows["sessions"] = []
    assert await session_output_details(db, "sap_1") == {}
    _seed(db)
    db.rows["jobs"] = []
    assert await session_output_details(db, "sap_1") == {}


def _event(event_type: str, payload: dict[str, Any]) -> Event:
    return Event(id="evt_1", event_type=event_type, emitted_at=datetime.now(UTC), job_id=_JOB, payload_json=payload)


async def test_a_session_events_message_carries_what_the_session_wrote() -> None:
    db = FakeSession()
    _seed(db)
    event = _event("session.completed", {"session_application_id": "sap_1", "status": "done"})

    payload = await message_payload(db, event)

    assert payload["status"] == "done"
    assert payload["artist"] == "Radiohead"
    assert [o["title"] for o in payload["outputs"]] == ["Airbag", "Paranoid Android"]
    assert event.payload_json == {"session_application_id": "sap_1", "status": "done"}  # the event is untouched


async def test_other_events_messages_carry_their_payload_alone() -> None:
    db = FakeSession()
    _seed(db)
    assert await message_payload(db, _event("rip.completed", {"session_application_id": "sap_1"})) == {
        "session_application_id": "sap_1"
    }
    assert await message_payload(db, _event("session.failed", {})) == {}


async def test_hooks_get_the_outputs_as_json_and_the_rest_as_text() -> None:
    db = FakeSession()
    _seed(db)
    db.rows["events"] = [_event("session.completed", {"session_application_id": "sap_1", "status": "done"})]
    db.rows["config"] = [Config(id=1, notifications_enabled=True)]
    seen: list[Message] = []

    class _Listener:
        async def handle(self, _db: Any, message: Message) -> None:
            seen.append(message)

    class _Factory:
        def __call__(self) -> Any:
            class _Ctx:
                async def __aenter__(self) -> FakeSession:
                    return db

                async def __aexit__(self, *a: object) -> None:
                    return None

            return _Ctx()

    await MessageDispatcher(settings=Settings(), db_factory=_Factory(), listeners=[_Listener()])._tick()  # type: ignore[call-arg,arg-type]

    message = seen[0]
    ctx = context_from_message(
        event_type=message.event_type, job=message.job, job_id=message.job_id, payload=message.payload
    )
    env = build_env(ctx, title="t", body="b", inputs={}, media_root="/media", raw_root="/raw")
    assert env["ARM_MEDIA_TYPE"] == "music"
    assert env["ARM_ARTIST"] == "Radiohead"
    assert env["ARM_ALBUM"] == "OK Computer"
    assert json.loads(env["ARM_OUTPUTS"])[1] == {
        "path": "Radiohead/OK Computer/02 - song.flac",
        "track_number": 2,
        "title": "Paranoid Android",
        "duration_seconds": 383,
    }
