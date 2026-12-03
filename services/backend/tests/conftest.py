"""Process-wide environment for the backend suite.

`arm_backend.config` builds its `Settings` singleton at import, and the two
required variables must exist before the first test module imports the
package. pytest loads this conftest before it imports any module under this
directory, whichever way the suite is invoked (the testpaths-driven root run,
a single file, any subset or order), so the values are defined here once and
nowhere else. Test modules hard-code "tok-service" in their service-token
headers, so the assignment is unconditional: a value exported by the
developer's shell must not reach the singleton either.
"""

import logging
import os
from collections.abc import Iterator

import pytest

from tests._logs import LineCapture, restored_logging_state

os.environ["DATABASE_URL"] = "postgresql://x:x@localhost/x"
os.environ["ARM_SERVICE_TOKEN"] = "tok-service"


@pytest.fixture(autouse=True)
def _unspaced_musicbrainz_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove the MusicBrainz client's 1 s spacing between requests.

    The client sleeps for real to stay under MusicBrainz's 1 req/s limit, and
    across the metadata tests that adds up to over a minute of waiting. Tests
    of the spacing itself set their own interval on top of this one. The
    import sits in the fixture so `arm_backend` is never imported before the
    environment above is set.
    """
    from arm_backend.metadata import musicbrainz

    monkeypatch.setattr(musicbrainz, "_MIN_INTERVAL_SECONDS", 0.0)


@pytest.fixture(autouse=True)
def _unpaused_musicbrainz_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove the MusicBrainz client's pauses before a retry (1 s, 2 s, 4 s and
    any Retry-After), keeping the number of retries. Every test of a busy or
    unreachable MusicBrainz would otherwise wait 7 s for real. The import sits
    in the fixture for the same reason as above."""
    from arm_backend.metadata import musicbrainz

    monkeypatch.setattr(musicbrainz, "_RETRY_DELAYS_SECONDS", (0.0, 0.0, 0.0))
    monkeypatch.setattr(musicbrainz, "_MAX_RETRY_AFTER_SECONDS", 0.0)


@pytest.fixture(autouse=True)
def _isolated_logging() -> Iterator[None]:
    """Undo what a test does to the root logger and the service-set logger levels.

    Service logging setup replaces the root handlers and levels process-wide; under
    pytest-xdist a leftover would change what later tests on the same worker capture.
    """
    with restored_logging_state():
        yield


@pytest.fixture
def job_log() -> LineCapture:
    """Job-log lines emitted during the test, captured at INFO from the root logger."""
    capture = LineCapture()
    root = logging.getLogger()
    root.addHandler(capture)
    root.setLevel(logging.INFO)
    return capture
