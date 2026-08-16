import asyncio
from types import SimpleNamespace

import pytest

from tg_signer.ai_tools import AITools, OpenAIConfigManager


class FakeCompletions:
    def __init__(self, result=None, error=None, delay=0):
        self.result = result
        self.error = error
        self.delay = delay
        self.calls = 0

    async def create(self, **kwargs):
        del kwargs
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        message = SimpleNamespace(content=self.result)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def fake_client(completions):
    return SimpleNamespace(chat=SimpleNamespace(completions=completions))


@pytest.mark.asyncio
async def test_choose_image_falls_back_after_sensitive_error(monkeypatch):
    class SensitiveError(Exception):
        status_code = 422

    primary = FakeCompletions(error=SensitiveError("image is sensitive"))
    fallback = FakeCompletions(result='{"option": 1}')
    clients = iter([fake_client(primary), fake_client(fallback)])
    monkeypatch.setattr(
        "tg_signer.ai_tools.get_openai_client", lambda **_: next(clients)
    )

    tools = AITools(
        {
            "api_key": "primary",
            "model": "primary-vision",
            "fallback_api_key": "fallback",
            "fallback_model": "fallback-vision",
        }
    )

    result = await tools.choose_option_by_image(
        b"image", "question", [(0, "A"), (1, "B")]
    )

    assert result == 1
    assert primary.calls == 1
    assert fallback.calls == 1


@pytest.mark.asyncio
async def test_choose_image_falls_back_after_primary_timeout(monkeypatch):
    primary = FakeCompletions(result='{"option": 0}', delay=0.05)
    fallback = FakeCompletions(result='{"option": 0}')
    clients = iter([fake_client(primary), fake_client(fallback)])
    monkeypatch.setattr(
        "tg_signer.ai_tools.get_openai_client", lambda **_: next(clients)
    )

    tools = AITools(
        {
            "api_key": "primary",
            "model": "primary-vision",
            "image_timeout": 0.01,
            "fallback_api_key": "fallback",
            "fallback_model": "fallback-vision",
        }
    )
    tools.image_timeout = 0.01

    assert await tools.choose_option_by_image(b"image", "question", [(0, "A")]) == 0
    assert fallback.calls == 1


@pytest.mark.asyncio
async def test_choose_image_reports_both_provider_failures(monkeypatch):
    primary = FakeCompletions(error=TimeoutError("primary"))
    fallback = FakeCompletions(error=ConnectionError("fallback"))
    clients = iter([fake_client(primary), fake_client(fallback)])
    monkeypatch.setattr(
        "tg_signer.ai_tools.get_openai_client", lambda **_: next(clients)
    )

    tools = AITools(
        {
            "api_key": "primary",
            "model": "primary-vision",
            "fallback_api_key": "fallback",
            "fallback_model": "fallback-vision",
        }
    )

    with pytest.raises(RuntimeError, match="主模型与备用模型图像识别均失败"):
        await tools.choose_option_by_image(b"image", "question", [(0, "A")])


def test_config_merges_primary_environment_with_file_fallback(monkeypatch, tmp_path):
    manager = OpenAIConfigManager(tmp_path)
    manager.save_config(
        "file-primary",
        base_url="https://file-primary.example/v1",
        model="file-primary-model",
        fallback_api_key="file-fallback",
        fallback_base_url="https://fallback.example/v1",
        fallback_model="fallback-vision",
    )
    monkeypatch.setenv("OPENAI_API_KEY", "env-primary")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://env-primary.example/v1")
    monkeypatch.setenv("OPENAI_MODEL", "env-primary-model")

    config = manager.load_config()

    assert config["api_key"] == "env-primary"
    assert config["base_url"] == "https://env-primary.example/v1"
    assert config["model"] == "env-primary-model"
    assert config["fallback_api_key"] == "file-fallback"
    assert config["fallback_model"] == "fallback-vision"
