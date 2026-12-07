"""What a session application wrote, for the notification of its `session.*` event.

The notification dispatcher adds these to the event's payload as it builds the
message: the session's media type, the release's artist and album (a music
job's; empty for anything else) and `outputs`, one entry per finished output in
track order, with its path under the media root, its track number, its title
and its length. Hooks read them as `ARM_MEDIA_TYPE`, `ARM_ARTIST`, `ARM_ALBUM`
and `ARM_OUTPUTS` (JSON), so a hook can act on the files a session wrote
without asking the Backend.
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from arm_backend.transcode_apply import music_tags_for
from arm_common import Job, Session, TranscodeTaskStatus
from arm_common.models import SessionApplication, Track, TranscodeTask


def output_entry(job: Job, track: Track, output_path: str) -> dict[str, Any]:
    """One finished output: its path under the media root, its track number, its title (a music track's song,
    else the track's own title, else the job's) and its length in seconds (measured, else expected; None when
    neither is known)."""
    tags = music_tags_for(job, track)
    title = tags.title if tags is not None else track.title or job.title
    return {
        "path": output_path,
        "track_number": track.index,
        "title": title or "",
        "duration_seconds": track.duration_seconds or track.expected_duration_seconds,
    }


def release_fields(job: Job, tracks: list[Track]) -> dict[str, str]:
    """The release's artist and album as a music job's tags have them; empty strings otherwise."""
    tags = music_tags_for(job, tracks[0]) if tracks else None
    if tags is None:
        return {"artist": "", "album": ""}
    return {"artist": tags.artist or "", "album": tags.album or ""}


async def _finished_outputs(db: AsyncSession, application: SessionApplication) -> list[tuple[Track, str]]:
    """Each finished output of `application` with its track, in track order."""
    tasks = (
        (
            await db.execute(
                select(TranscodeTask)
                .where(col(TranscodeTask.session_application_id) == application.id)
                .where(col(TranscodeTask.status) == TranscodeTaskStatus.DONE)
                .where(col(TranscodeTask.output_path).is_not(None))
            )
        )
        .scalars()
        .all()
    )
    track_ids = [task.source_track_id for task in tasks]
    tracks = (await db.execute(select(Track).where(col(Track.id).in_(track_ids)))).scalars().all() if tasks else []
    by_id = {track.id: track for track in tracks}
    found = [(by_id[task.source_track_id], str(task.output_path)) for task in tasks if task.source_track_id in by_id]
    return sorted(found, key=lambda pair: pair[0].index)


async def session_output_details(db: AsyncSession, application_id: str) -> dict[str, Any]:
    """The media type, artist, album and finished outputs of the session application `application_id`; {} when it,
    its session or its job is gone."""
    application = (
        await db.execute(select(SessionApplication).where(col(SessionApplication.id) == application_id))
    ).scalar_one_or_none()
    if application is None:
        return {}
    session = (await db.execute(select(Session).where(col(Session.id) == application.session_id))).scalar_one_or_none()
    job = (await db.execute(select(Job).where(col(Job.id) == application.job_id))).scalar_one_or_none()
    if session is None or job is None:
        return {}
    outputs = await _finished_outputs(db, application)
    return {
        "media_type": session.media_type.value,
        **release_fields(job, [track for track, _ in outputs]),
        "outputs": [output_entry(job, track, path) for track, path in outputs],
    }
