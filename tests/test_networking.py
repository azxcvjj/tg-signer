from types import SimpleNamespace

import httpx
import pytest

from tg_signer.ai_tools import AITools, OpenAIConfigManager, get_openai_client
from tg_signer.networking import (
    http_proxy_routes,
    prefer_telegram_proxy,
    proxy_dict,
    proxy_label,
    proxy_url,
    telegram_proxies,
    validate_proxy,
)
from tg_signer.sign_notifications import BOT_TOKEN_ENV, CHAT_ID_ENV, TelegramBotNotifier


def test_proxy_roundtrip_and_redaction():
    url = "socks5://user:p%40ss@[::1]:1080"
    assert proxy_url(proxy_dict(url)) == url
    assert proxy_dict(url)["password"] == "p@ss"
    assert "user" not in proxy_label(url)
    assert "ss@" not in proxy_label(url)


@pytest.mark.parametrize(
    "value", ["abc", "socks5://host", "http://host:wrong", "ftp://user:secret@host:21"]
)
def test_invalid_proxy_errors_do_not_expose_input(value):
    with pytest.raises(ValueError) as info:
        validate_proxy(value)
    assert value not in str(info.value)


def test_telegram_routes_default_and_sticky_backup(monkeypatch):
    monkeypatch.setenv("TG_PROXY", "socks5://primary:1080")
    monkeypatch.setenv("TG_PROXY_FALLBACK", "socks5://backup:1080")
    assert telegram_proxies() == ["socks5://primary:1080", "socks5://backup:1080"]
    prefer_telegram_proxy("socks5://backup:1080")
    assert http_proxy_routes("telegram")[0] == "socks5://backup:1080"
    assert http_proxy_routes("direct") == [None]
    assert http_proxy_routes("http://custom:7890") == ["http://custom:7890"]


def test_llm_proxy_config_roundtrip_and_env_override(monkeypatch, tmp_path):
    manager = OpenAIConfigManager(tmp_path)
    manager.save_config("test", proxy="telegram", fallback_proxy="http://other:8080")
    assert manager.load_config()["proxy"] == "telegram"
    assert manager.load_config()["fallback_proxy"] == "http://other:8080"
    monkeypatch.setenv("OPENAI_PROXY", "direct")
    assert manager.load_config()["proxy"] == "direct"
    assert manager.load_file_config()["proxy"] == "telegram"


def test_primary_and_fallback_model_routes_are_independent(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "tg_signer.ai_tools.get_openai_client", lambda **kw: calls.append(kw)
    )
    AITools(
        {
            "api_key": "a",
            "proxy": "direct",
            "fallback_api_key": "b",
            "fallback_model": "vision",
            "fallback_proxy": "telegram",
        }
    )
    assert calls[0]["proxy"] == "direct"
    assert calls[1]["proxy"] == "telegram"


def test_openai_http_client_disables_implicit_system_proxy_and_sdk_retry(monkeypatch):
    import openai

    transports = []
    clients = []
    monkeypatch.setattr(
        openai, "DefaultAsyncHttpxClient", lambda **kw: transports.append(kw)
    )
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kw: clients.append(kw))
    get_openai_client(api_key="test", proxy="direct")
    assert transports == [{"proxy": None, "trust_env": False}]
    assert clients[0]["max_retries"] == 0


@pytest.mark.asyncio
async def test_notification_can_use_backup_without_telegram_session(monkeypatch):
    monkeypatch.setenv(BOT_TOKEN_ENV, "test")
    monkeypatch.setenv(CHAT_ID_ENV, "123")
    monkeypatch.setenv("TG_PROXY", "socks5://primary:1080")
    monkeypatch.setenv("TG_PROXY_FALLBACK", "socks5://backup:1080")
    routes = []

    class Client:
        def __init__(self, **kwargs):
            routes.append(kwargs["proxy"])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, *args, **kwargs):
            if len(routes) == 1:
                raise httpx.ConnectError("offline")
            return SimpleNamespace(is_success=True, json=lambda: {"ok": True})

    monkeypatch.setattr("tg_signer.sign_notifications.httpx.AsyncClient", Client)
    assert await TelegramBotNotifier().send("test")
    assert routes == ["socks5://primary:1080", "socks5://backup:1080"]
