"""holds_audio_tracks reads the kernel's CDROM_DISC_STATUS: an audio or mixed-mode CD is audio, anything else, or
a drive that can't answer, is not."""

from __future__ import annotations

import errno

import pytest

from arm_ripper import drive_poll


def _fake_ioctl(monkeypatch: pytest.MonkeyPatch, answer: int | OSError) -> list[int]:
    requests: list[int] = []

    def _ioctl(_fd: int, request: int) -> int:
        requests.append(request)
        if isinstance(answer, OSError):
            raise answer
        return answer

    monkeypatch.setattr(drive_poll.os, "open", lambda _p, _flags: 99)
    monkeypatch.setattr(drive_poll.os, "close", lambda _fd: None)
    monkeypatch.setattr(drive_poll.fcntl, "ioctl", _ioctl)
    return requests


@pytest.mark.parametrize("status", [drive_poll.CDS_AUDIO, drive_poll.CDS_MIXED])
def test_an_audio_or_mixed_toc_holds_audio_tracks(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    requests = _fake_ioctl(monkeypatch, status)

    assert drive_poll.holds_audio_tracks("/dev/sr0") is True
    assert requests == [drive_poll.CDROM_DISC_STATUS]


@pytest.mark.parametrize(
    "status",
    [101, 102, 103, 104, drive_poll.CDS_NO_INFO, drive_poll.CDS_NO_DISC, drive_poll.CDS_DRIVE_NOT_READY],
)
def test_a_data_disc_or_an_unready_drive_holds_no_audio_tracks(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    _fake_ioctl(monkeypatch, status)

    assert drive_poll.holds_audio_tracks("/dev/sr0") is False


def test_a_failed_ioctl_holds_no_audio_tracks(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_ioctl(monkeypatch, OSError(errno.EIO, "io error"))

    assert drive_poll.holds_audio_tracks("/dev/sr0") is False


def test_a_node_that_cannot_be_opened_holds_no_audio_tracks(monkeypatch: pytest.MonkeyPatch) -> None:
    def _open(_p: str, _flags: int) -> int:
        raise OSError(errno.ENOENT, "no such device")

    monkeypatch.setattr(drive_poll.os, "open", _open)

    assert drive_poll.holds_audio_tracks("/dev/sr0") is False
