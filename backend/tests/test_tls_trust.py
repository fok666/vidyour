"""App startup trusts the operating system certificate store (corporate TLS proxies)."""

from pathlib import Path

import truststore

from app.config import Settings
from app.main import create_app


def test_create_app_injects_os_trust_store(monkeypatch, tmp_path: Path):
    calls: list[str] = []
    monkeypatch.setattr(truststore, "inject_into_ssl", lambda: calls.append("injected"))
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")

    create_app(app_settings=settings, audio_providers=[])

    assert calls == ["injected"]
