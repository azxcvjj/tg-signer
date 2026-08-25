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
        self.cancelled = False

    async def create(self, **kwargs):
        del kwargs
        self.calls += 1
        if self.delay:
            try:
                await asyncio.sleep(self.delay)
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        if self.error:
            raise self.error
        message = SimpleNamespace(content=self.result)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class TimeoutOnceCompletions(FakeCompletions):
    async def create(self, **kwargs):
        self.calls += 1
        if self.calls == 1:
            await asyncio.sleep(0.05)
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
    assert primary.calls == 2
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

    with pytest.raises(RuntimeError, match="主模型首次请求及并行竞速均失败"):
        await tools.choose_option_by_image(b"image", "question", [(0, "A")])
    assert primary.calls == 2
    assert fallback.calls == 1


@pytest.mark.asyncio
async def test_choose_image_race_uses_primary_retry_winner(monkeypatch):
    primary = TimeoutOnceCompletions(result='{"option": 0}')
    fallback = FakeCompletions(result='{"option": 1}', delay=0.1)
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

    assert (
        await tools.choose_option_by_image(b"image", "question", [(0, "A"), (1, "B")])
        == 0
    )
    assert primary.calls == 2
    assert fallback.calls == 1
    assert fallback.cancelled


def test_timeout_error_detection_supports_openai_compatible_clients():
    APITimeoutError = type("APITimeoutError", (Exception,), {})

    assert AITools._is_timeout_error(TimeoutError())
    assert AITools._is_timeout_error(asyncio.TimeoutError())
    assert AITools._is_timeout_error(APITimeoutError())
    assert not AITools._is_timeout_error(ConnectionError())


def test_transient_error_detection_supports_network_errors():
    APIConnectionError = type("APIConnectionError", (Exception,), {})

    assert AITools._is_transient_error(TimeoutError())
    assert AITools._is_transient_error(APIConnectionError())
    assert not AITools._is_transient_error(ValueError())


@pytest.mark.asyncio
async def test_choose_image_does_not_retry_clear_primary_error(monkeypatch):
    class SensitiveError(Exception):
        status_code = 422

    primary = FakeCompletions(error=SensitiveError("primary"))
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
    assert primary.calls == 1
    assert fallback.calls == 1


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
