"""Test-only uvicorn factory for the license e2e: the real app plus one local catalog provider.

The built-in catalog is CC0 only and Jamendo or Freesound need network access and keys, so the CC BY
and BY-NC cases cannot be reached with the real providers offline. This factory adds a provider named
"fixture" that lists a CC BY track, a CC0 track and a BY-NC-SA track, and copies a local audio file for any.
It makes no network call and does not change any application module; only the provider list that
create_app receives is extended.

Served by support/stack.ts with PYTHONPATH set to this directory. E2E_FIXTURE_AUDIO names the MP3 to copy.
"""

import os
import shutil
from pathlib import Path
from typing import Any

import app.main as application
from app.models import AudioCatalogTrack

FIXTURE_TRACKS = {
    "cc-by-track": "https://creativecommons.org/licenses/by/4.0/",
    "cc0-track": "CC0",
    "nc-track": "https://creativecommons.org/licenses/by-nc-sa/4.0/",
}


class FixtureCatalogProvider:
    name = "fixture"

    def search(self, q: str = "", bpm_min: Any = None, bpm_max: Any = None) -> list[AudioCatalogTrack]:
        return [
            AudioCatalogTrack(
                id=track_id,
                provider=self.name,
                title=track_id,
                artist="Fixture",
                bpm=120.0,
                duration_sec=5.0,
                preview_url="",
                download_url="",
                license=license_value,
                attribution="Fixture Artist",
            )
            for track_id, license_value in FIXTURE_TRACKS.items()
        ]

    def lookup_track(self, track_id: str) -> AudioCatalogTrack | None:
        return next((track for track in self.search() if track.id == track_id), None)

    def download_track(self, track_id: str, output_dir: str | Path) -> Path:
        target = Path(output_dir) / f"{track_id}.mp3"
        shutil.copyfile(os.environ["E2E_FIXTURE_AUDIO"], target)
        return target


_original_get_audio_providers = application.get_audio_providers


def _providers_with_fixture(settings: Any) -> list[Any]:
    return [*_original_get_audio_providers(settings), FixtureCatalogProvider()]


application.get_audio_providers = _providers_with_fixture


def create_app() -> Any:
    return application.create_app()
