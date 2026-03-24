import asyncio
from types import SimpleNamespace

import pytest

from we0_agent.common.client.jina.client import ReaderClient


def test_reader_client_uses_settings_json_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "we0_agent.common.client.jina.client.SettingsStore.current",
        lambda: SimpleNamespace(services=SimpleNamespace(jina=SimpleNamespace(api_key="jina-test-key"))),
    )
    client = ReaderClient()
    try:
        assert client.api_key == "jina-test-key"
    finally:
        asyncio.run(client.aclose())


def test_reader_client_requires_settings_json_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "we0_agent.common.client.jina.client.SettingsStore.current",
        lambda: SimpleNamespace(services=SimpleNamespace(jina=SimpleNamespace(api_key=""))),
    )

    with pytest.raises(ValueError, match="settings.json"):
        ReaderClient()
