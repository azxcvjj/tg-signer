import pytest

from tg_signer.sign_notifications import (
    BOT_TOKEN_ENV,
    CHAT_ID_ENV,
    SignNotificationSettings,
    SignNotificationSettingsStore,
    TelegramBotNotifier,
    format_daily_summary,
)
from tg_signer.sign_record_store import DailyTaskResult


def make_result(*, account="alice", task="daily", status="success", error=None):
    return DailyTaskResult(
        run_date="2026-08-03",
        account=account,
        task_name=task,
        status=status,
        started_at="2026-08-03T00:03:00+08:00",
        finished_at="2026-08-03T00:03:12+08:00",
        matched_keyword="签到成功" if status == "success" else None,
        error_message=error,
    )


def test_settings_store_normalizes_and_never_persists_bot_secret(tmp_path):
    store = SignNotificationSettingsStore(tmp_path)
    saved = store.save(
        SignNotificationSettings(
            success_keywords=[" 签到成功 ", "签到成功", "已领取"],
            confirmation_timeout=12,
            daily_summary_enabled=True,
            daily_summary_time="09:30",
            immediate_failure_alert=True,
        )
    )

    assert saved.success_keywords == ["签到成功", "已领取"]
    assert store.load() == saved
    content = store.path.read_text("utf-8")
    assert "BOT_TOKEN" not in content
    assert "CHAT_ID" not in content


def test_format_daily_summary_includes_account_and_not_executed_count():
    text = format_daily_summary(
        "2026-08-03",
        [("alice", "ok"), ("bob", "broken"), ("alice", "pending")],
        [
            make_result(account="alice", task="ok"),
            make_result(
                account="bob", task="broken", status="failed", error="动作超时"
            ),
        ],
    )

    assert "✅ 成功：1" in text
    assert "❌ 失败：1" in text
    assert "⏳ 未执行：1" in text
    assert "[bob] broken：动作超时" in text


@pytest.mark.asyncio
async def test_notifier_retries_twice_and_reuses_proxy(monkeypatch):
    attempts = []
    client_kwargs = []

    class Response:
        @property
        def is_success(self):
            return len(attempts) == 3

        def json(self):
            return {"ok": self.is_success, "description": "temporary"}

    class Client:
        def __init__(self, **kwargs):
            client_kwargs.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, data):
            attempts.append((url, data))
            return Response()

    async def no_sleep(_seconds):
        return None

    monkeypatch.setenv(BOT_TOKEN_ENV, "secret-token")
    monkeypatch.setenv(CHAT_ID_ENV, "12345")
    monkeypatch.setattr("tg_signer.sign_notifications.httpx.AsyncClient", Client)
    monkeypatch.setattr("tg_signer.sign_notifications.asyncio.sleep", no_sleep)

    assert await TelegramBotNotifier(proxy="socks5://127.0.0.1:1080").send("test")
    assert len(attempts) == 3
    assert all(item["proxy"] == "socks5://127.0.0.1:1080" for item in client_kwargs)
    assert attempts[-1][1] == {"chat_id": "12345", "text": "test"}


def test_settings_reject_empty_keywords_and_bad_time():
    with pytest.raises(ValueError, match="成功关键词"):
        SignNotificationSettings(success_keywords=[]).normalized()
    with pytest.raises(ValueError, match="HH:MM"):
        SignNotificationSettings(daily_summary_time="8:00").normalized()
