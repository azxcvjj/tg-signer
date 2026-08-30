import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tg_signer.config import SendTextAction, SignChatV3, SignConfigV3
from tg_signer.connection import ConnectionRecoveryError
from tg_signer.core import ChatExecutionResult, sign_task_running
from tg_signer.utils import get_now


def setup_run(signer, monkeypatch):
    signer.user = SimpleNamespace(id=123)
    config = SignConfigV3(
        chats=[SignChatV3(chat_id=123, actions=[SendTextAction(text="/sign")])],
        sign_at="00:01:00",
        sign_interval=0,
    )
    monkeypatch.setattr(signer, "load_config", lambda _: config)
    monkeypatch.setattr(
        signer, "resolve_chat_route_key", AsyncMock(return_value=(123, None))
    )
    handlers = []
    monkeypatch.setattr(
        signer.app, "add_handler", lambda h, group: handlers.append((h, group))
    )
    monkeypatch.setattr(
        signer.app, "remove_handler", lambda h, group: handlers.remove((h, group))
    )

    async def start():
        signer.app.is_connected = signer.app.is_initialized = True

    monkeypatch.setattr(signer.app, "start", start)
    return handlers


@pytest.mark.asyncio
async def test_same_task_run_once_is_rejected_without_duplicating_handlers(
    monkeypatch, signer_factory
):
    signer = signer_factory()
    handlers = setup_run(signer, monkeypatch)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def sign(chat):
        entered.set()
        await release.wait()
        return ChatExecutionResult(success=True)

    monkeypatch.setattr(signer, "sign_a_chat", sign)
    task = asyncio.create_task(signer.normal_run(only_once=True))
    await entered.wait()
    assert len(handlers) == 2
    with pytest.raises(RuntimeError, match="正在执行"):
        await signer.normal_run(only_once=True)
    assert len(handlers) == 2
    release.set()
    await task
    assert not handlers
    assert not sign_task_running(
        signer._session_dir, signer._account, signer.workdir, signer.task_name
    )


@pytest.mark.asyncio
async def test_action_timeout_is_recorded_without_whole_task_retry(
    monkeypatch, signer_factory
):
    signer = signer_factory()
    handlers = setup_run(signer, monkeypatch)
    sign = AsyncMock(side_effect=TimeoutError("possibly accepted by bot"))
    monkeypatch.setattr(signer, "sign_a_chat", sign)
    await signer.normal_run(only_once=True)
    assert sign.await_count == 1
    assert not handlers
    result = signer.sign_record_store.list_task_results(str(get_now().date()))[0]
    assert result.status == "failed"


@pytest.mark.asyncio
async def test_connection_recovery_exhaustion_is_recorded_before_any_action(
    monkeypatch, signer_factory
):
    signer = signer_factory()
    handlers = setup_run(signer, monkeypatch)
    monkeypatch.setattr(
        signer.app,
        "_connect_with_recovery",
        AsyncMock(side_effect=ConnectionRecoveryError("未开始签到")),
    )
    sign = AsyncMock()
    monkeypatch.setattr(signer, "sign_a_chat", sign)
    with pytest.raises(ConnectionRecoveryError):
        await signer.normal_run(only_once=True)
    sign.assert_not_awaited()
    assert not handlers
    assert (
        signer.sign_record_store.list_task_results(str(get_now().date()))[0].status
        == "failed"
    )
