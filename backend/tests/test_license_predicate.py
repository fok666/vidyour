"""Catalog licence rule (D38): one predicate for search and import."""

import logging

import httpx
import pytest

from app.config import Settings
from app.models import AudioCatalogTrack
from app.providers.audio import search_audio_catalog
from app.providers.audio.base import is_allowed_license
from app.providers.audio.jamendo import JamendoAudioProvider


@pytest.mark.parametrize(
    "value",
    [
        "CC0",
        "https://creativecommons.org/publicdomain/zero/1.0/",
        "http://creativecommons.org/publicdomain/zero/1.0/",
        "https://creativecommons.org/publicdomain/mark/1.0/",
        "https://creativecommons.org/licenses/by/3.0/",
        "https://creativecommons.org/licenses/by/4.0/",
    ],
)
def test_predicate_accepts_cc0_public_domain_and_cc_by(value):
    assert is_allowed_license(value) is True


@pytest.mark.parametrize(
    "value",
    [
        "https://creativecommons.org/licenses/by-nc/4.0/",
        "https://creativecommons.org/licenses/by-nd/4.0/",
        "https://creativecommons.org/licenses/by-sa/4.0/",
        "https://creativecommons.org/licenses/by-nc-sa/4.0/",
        "https://creativecommons.org/licenses/by-nc-nd/4.0/",
        "https://example.com/all-rights-reserved",
        "cc0",
        "Creative Commons 0",
        "",
        None,
    ],
)
def test_predicate_refuses_nc_nd_sa_combinations_and_unknown_licences(value):
    assert is_allowed_license(value) is False


class _FixedProvider:
    def __init__(self, name, tracks=None, error=None):
        self.name = name
        self._tracks = tracks or []
        self._error = error

    def search(self, q="", bpm_min=None, bpm_max=None):
        if self._error is not None:
            raise self._error
        return list(self._tracks)

    def download_track(self, track_id, output_dir):
        raise AssertionError("search never downloads")


def _track(track_id, license_value, provider="fixed"):
    return AudioCatalogTrack(
        id=track_id,
        provider=provider,
        title=track_id,
        artist="Artist",
        bpm=120.0,
        duration_sec=30.0,
        preview_url="",
        download_url="",
        license=license_value,
        attribution="Artist",
    )


def test_central_search_lists_only_tracks_with_allowed_licences():
    provider = _FixedProvider(
        "fixed",
        tracks=[
            _track("cc0", "CC0"),
            _track("by", "https://creativecommons.org/licenses/by/4.0/"),
            _track("nc", "https://creativecommons.org/licenses/by-nc-sa/3.0/"),
            _track("nd", "https://creativecommons.org/licenses/by-nd/4.0/"),
            _track("none", ""),
        ],
    )

    tracks = search_audio_catalog(provider="all", providers=[provider])

    assert [track.id for track in tracks] == ["cc0", "by"]


def test_failing_provider_is_logged_and_does_not_hide_the_others(caplog):
    broken = _FixedProvider("broken", error=httpx.ConnectError("boom https://secret.example/?key=abc"))
    working = _FixedProvider("working", tracks=[_track("ok", "CC0", provider="working")])

    with caplog.at_level(logging.WARNING, logger="app.providers.audio.base"):
        tracks = search_audio_catalog(provider="all", providers=[broken, working])

    assert [track.id for track in tracks] == ["ok"]
    messages = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(messages) == 1
    text = messages[0].getMessage()
    assert "broken" in text
    assert "ConnectError" in text
    assert "secret.example" not in text
    assert "abc" not in text


def test_jamendo_search_excludes_nc_nd_sa_with_the_params_its_api_honours():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"results": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        JamendoAudioProvider(
            Settings(_env_file=None, jamendo_client_id="test-client"), client=client
        ).search(q="piano")
    finally:
        client.close()

    params = dict(requests[0].url.params)
    # Jamendo v3 enforces these only through the ccnc/ccnd/ccsa booleans; 0 excludes the clause.
    assert (params["ccnc"], params["ccnd"], params["ccsa"]) == ("0", "0", "0")
    for ignored in ("license", "license_cc", "license_cc_nc", "license_cc_nd"):
        assert ignored not in params
