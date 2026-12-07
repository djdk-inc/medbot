import json
import os
import tempfile
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.rendering.hostile_media import GIF, LISTING, HostileMedia


@pytest.fixture(scope="module")
def media() -> Iterator[HostileMedia]:
    server = HostileMedia()
    server.start()
    yield server
    server.stop()


def fetch(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


@pytest.mark.rendering
def test_run_scratch_is_this_runs_own_temp_root(media: HostileMedia) -> None:
    tmp = os.environ.get("TMPDIR")
    assert tmp is not None
    assert tempfile.gettempdir() == tmp
    assert media.media_dir.is_relative_to(Path(tmp))
    assert f"{Path('work') / 'test-tmp'}" in tmp


@pytest.mark.rendering
def test_media_that_errors_twice_then_serves(media: HostileMedia) -> None:
    url = f"{media.base_url}/media/flaky.gif"
    assert fetch(url)[0] == 500
    assert fetch(url)[0] == 500
    status, body = fetch(url)
    assert status == 200
    assert body == GIF
    assert media.hits("flaky.gif") == 3


@pytest.mark.rendering
def test_media_that_errors_forever(media: HostileMedia) -> None:
    url = f"{media.base_url}/media/dead.gif"
    for _ in range(3):
        assert fetch(url)[0] == 500
    assert media.hits("dead.gif") == 3


@pytest.mark.rendering
def test_listing_names_absent_and_zero_byte_files(media: HostileMedia) -> None:
    status, body = fetch(f"{media.base_url}/listing.json")
    assert status == 200
    assert json.loads(body) == LISTING
    assert not (media.media_dir / "absent.gif").exists()
    assert fetch(f"{media.base_url}/media/absent.gif")[0] == 404
    status, body = fetch(f"{media.base_url}/media/zero.gif")
    assert status == 200
    assert body == b""


@pytest.mark.rendering
def test_extreme_length_text_arrives_whole(media: HostileMedia) -> None:
    status, body = fetch(f"{media.base_url}/media/huge.txt")
    assert status == 200
    text = body.decode("utf-8")
    assert len(text) > 100_000
    assert text.rstrip().endswith("END-OF-HUGE-TEXT-MARKER")
