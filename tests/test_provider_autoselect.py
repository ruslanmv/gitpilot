"""Automatic selection of a local provider never overrides a person's choice."""
from __future__ import annotations

from pathlib import Path

import pytest

from gitpilot import model_catalog
from gitpilot import settings as settings_mod
from gitpilot.settings import AppSettings, LLMProvider

MODELS = {
    LLMProvider.ollama: ["qwen2.5:7b"],
    LLMProvider.ollabridge: ["qwen2.5:7b", "remote-model"],
}


@pytest.fixture
def both_running(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AppSettings:
    for name in ("GITPILOT_PROVIDER", "OLLABRIDGE_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(settings_mod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(settings_mod, "CONFIG_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(
        model_catalog, "list_models_for_provider", lambda provider, _s: (MODELS[provider], None)
    )
    settings = AppSettings()
    settings.provider = LLMProvider.ollabridge
    settings.ollabridge.model = "remote-model"
    settings.ollama.model = "llama3"
    monkeypatch.setattr(settings_mod, "_settings", settings)
    return settings


def test_a_saved_choice_of_ollabridge_is_kept(both_running: AppSettings) -> None:
    settings_mod.set_provider(LLMProvider.ollabridge)
    settings_mod.autoconfigure_local_provider(force=True)
    assert both_running.provider is LLMProvider.ollabridge
    assert both_running.ollabridge.model == "remote-model"


@pytest.mark.parametrize("name", ["GITPILOT_PROVIDER", "OLLABRIDGE_BASE_URL"])
def test_a_choice_in_the_environment_is_kept(both_running, monkeypatch, name: str) -> None:
    monkeypatch.setenv(name, "ollabridge")
    settings_mod.autoconfigure_local_provider(force=True)
    assert both_running.provider is LLMProvider.ollabridge


def test_without_a_choice_ollama_is_used_with_an_installed_model(both_running) -> None:
    both_running.ollabridge.model = "qwen2.5:7b"  # a name that Ollama also has
    settings_mod.autoconfigure_local_provider(force=True)
    assert both_running.provider is LLMProvider.ollama
    assert both_running.ollama.model == "qwen2.5:7b"
