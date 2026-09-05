import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pyrogram.session import Session

import tg_signer.connection as connection
from tg_signer._kurigram.session import ManagedSession, managed_session_factory
from tg_signer.core import BaseClient, get_client


def ready(client):
    client.is_connected = client.is_initialized = True


@pytest.mark.asyncio
async def test_interactive_login_is_not_cancelled_by_start_timeout(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(connection, "START_TIMEOUT", 0.01)
    client = get_client("test", workdir=tmp_path)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def start():
        client._authorizing = True
        entered.set()
        await release.wait()
        client._authorizing = False
        ready(client)

    monkeypatch.setattr(client, "start", start)
    task = asyncio.create_task(client.__aenter__())
    await entered.wait()
    await asyncio.sleep(0.03)
    assert not task.done()
    release.set()
    await task
    await client.__aexit__(None, None, None)


@pytest.mark.asyncio
async def test_authorization_failure_is_not_replayed(monkeypatch, tmp_path):
    client = get_client("test", workdir=tmp_path)
    calls = []

    async def start():
        client._authorization_attempted = True
        calls.append(1)
        raise TimeoutError()

    monkeypatch.setattr(client, "start", start)
    with pytest.raises(connection.ConnectionRecoveryError, match="验证码"):
        await client.__aenter__()
    assert calls == [1]


@pytest.mark.asyncio
async def test_failover_uses_backup_and_concurrent_entries_share_start(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("TG_PROXY", "socks5://127.0.0.1:1080")
    monkeypatch.setenv("TG_PROXY_FALLBACK", "socks5://127.0.0.2:1080")
    monkeypatch.setattr(connection, "RETRY_DELAYS", (0,))
    client = get_client("test", workdir=tmp_path)
    calls = []

    async def start():
        calls.append(client.proxy["hostname"])
        if len(calls) == 1:
            raise TimeoutError()
        ready(client)

    monkeypatch.setattr(client, "start", start)
    await asyncio.gather(client.__aenter__(), client.__aenter__())
    assert calls == ["127.0.0.1", "127.0.0.2"]
    assert client._context_refs == 2
    await asyncio.gather(
        client.__aexit__(None, None, None), client.__aexit__(None, None, None)
    )
    assert client._context_refs == 0


@pytest.mark.asyncio
async def test_entrant_before_last_exit_reuses_initialized_transport(
    monkeypatch, tmp_path
):
    client = get_client("test", workdir=tmp_path)
    ready(client)
    client._context_refs = 1
    start = AsyncMock()
    monkeypatch.setattr(client, "_connect_with_recovery", start)

    # Queue an entrant first, then release the last reference while both wait
    # for lifecycle ownership. The initialized transport is still reusable.
    await client._lifecycle_lock.acquire()
    entrant = asyncio.create_task(client.__aenter__())
    await asyncio.sleep(0)
    exiting = asyncio.create_task(client.__aexit__(None, None, None))
    await asyncio.sleep(0)
    assert client._context_refs == 0
    client._lifecycle_lock.release()
    await asyncio.wait_for(asyncio.gather(entrant, exiting), timeout=1)

    start.assert_not_awaited()
    assert client._context_refs == 1
    assert client.is_connected and client.is_initialized
    await client.__aexit__(None, None, None)
    assert not client.is_connected and not client.is_initialized


@pytest.mark.asyncio
async def test_network_failure_cools_down_waiting_tasks(monkeypatch, tmp_path):
    monkeypatch.setattr(connection, "RECOVERY_BUDGET", 0)
    client = get_client("test", workdir=tmp_path)
    start = AsyncMock(side_effect=TimeoutError())
    monkeypatch.setattr(client, "start", start)
    results = await asyncio.gather(
        client.__aenter__(),
        client.__aenter__(),
        return_exceptions=True,
    )
    assert all(isinstance(r, connection.ConnectionRecoveryError) for r in results)
    assert start.await_count == 1
    assert client._context_refs == 0


@pytest.mark.asyncio
async def test_partial_start_connected_but_not_initialized_is_not_accepted(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(connection, "RECOVERY_BUDGET", 0)
    client = get_client("test", workdir=tmp_path)

    async def start():
        client.is_connected = True
        raise ConnectionError("partial start")

    monkeypatch.setattr(client, "start", start)
    with pytest.raises(connection.ConnectionRecoveryError):
        await client.__aenter__()
    assert not client.is_connected
    assert not client.is_initialized
    assert client._context_refs == 0


@pytest.mark.asyncio
async def test_cancelled_start_joins_workers_before_closing_storage(
    monkeypatch, tmp_path
):
    client = get_client("test", workdir=tmp_path)
    entered = asyncio.Event()
    finished = []

    async def worker():
        try:
            await asyncio.Future()
        finally:
            finished.append("worker")

    async def close():
        assert finished == ["worker"]
        finished.append("storage")

    async def start():
        task = asyncio.create_task(worker())
        client._update_tasks.add(task)
        await asyncio.sleep(0)
        entered.set()
        await asyncio.Future()

    client.storage.conn = object()
    monkeypatch.setattr(client.storage, "close", close)
    monkeypatch.setattr(client, "start", start)
    entry = asyncio.create_task(client.__aenter__())
    await entered.wait()
    entry.cancel()
    with pytest.raises(asyncio.CancelledError):
        await entry
    assert finished == ["worker", "storage"]
    assert client.storage.conn is None
    assert client._context_refs == 0


@pytest.mark.asyncio
async def test_retired_sessions_cannot_restart_or_handle_late_packets(
    monkeypatch, tmp_path
):
    client = get_client("test", workdir=tmp_path)
    session = managed_session_factory(client, 1, "127.0.0.1", 443, b"x" * 256, False)
    assert isinstance(session, ManagedSession)
    monkeypatch.setattr(Session, "stop", AsyncMock())
    handle = AsyncMock()
    monkeypatch.setattr(Session, "handle_packet", handle)
    await session.stop()
    await session.restart()
    await session.handle_packet(b"late")
    assert client._recovery_task is None
    handle.assert_not_awaited()
    with pytest.raises(ConnectionError):
        await session.start()


@pytest.mark.asyncio
async def test_duplicate_restart_requests_coalesce_and_last_exits_cancel_recovery(
    monkeypatch, tmp_path
):
    client = get_client("test", workdir=tmp_path)
    client._context_refs = 2
    ready(client)
    session = SimpleNamespace(retired=False)
    entered = asyncio.Event()

    async def recover():
        entered.set()
        await asyncio.Future()

    monkeypatch.setattr(client, "_connect_with_recovery", recover)
    for _ in range(20):
        client.request_recovery(session)
    recovery = client._recovery_task
    await entered.wait()
    await asyncio.wait_for(
        asyncio.gather(
            client.__aexit__(None, None, None),
            client.__aexit__(None, None, None),
        ),
        timeout=1,
    )
    assert client._context_refs == 0
    assert recovery.cancelled()


@pytest.mark.asyncio
async def test_background_recovery_failure_signals_automation(monkeypatch, tmp_path):
    client = get_client("test", workdir=tmp_path)
    client._context_refs = 1
    monkeypatch.setattr(
        client,
        "_connect_with_recovery",
        AsyncMock(side_effect=connection.ConnectionRecoveryError()),
    )
    client.request_recovery(SimpleNamespace(retired=False))
    await client._recovery_task
    assert client.connection_failed.is_set()
    await client.__aexit__(None, None, None)


@pytest.mark.asyncio
async def test_fatal_start_error_is_not_retried(monkeypatch, tmp_path):
    client = get_client("test", workdir=tmp_path)
    start = AsyncMock(side_effect=ValueError("invalid configuration"))
    monkeypatch.setattr(client, "start", start)
    with pytest.raises(ValueError):
        await client.__aenter__()
    assert start.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query_name", ["SendMessage", "SendMedia", "GetBotCallbackAnswer"]
)
async def test_mutating_calls_have_only_one_transport_attempt(
    monkeypatch, tmp_path, query_name
):
    client = get_client("test", workdir=tmp_path)
    invoke = AsyncMock(return_value=True)
    monkeypatch.setattr(BaseClient, "invoke", invoke)
    query = type(query_name, (), {})()
    await client.invoke(query)
    assert invoke.call_args.kwargs["retries"] == 1
    assert invoke.call_args.kwargs["sleep_threshold"] == 0


@pytest.mark.asyncio
async def test_api_timeout_requests_recovery_but_never_replays_action(
    signer_factory, monkeypatch
):
    signer = signer_factory()
    signer.app.session = SimpleNamespace(retired=False)
    recover = AsyncMock()
    monkeypatch.setattr(signer.app, "_recover_background", recover)
    operation = AsyncMock(side_effect=TimeoutError())
    with pytest.raises(TimeoutError):
        await signer._call_telegram_api("messages.SendMessage", operation)
    await signer.app._recovery_task
    assert operation.await_count == 1
    assert recover.await_count == 1


@pytest.mark.asyncio
async def test_wait_for_recovery_timeout_does_not_cancel_shared_recovery(tmp_path):
    client = get_client("test", workdir=tmp_path)
    release = asyncio.Event()

    async def recover():
        await release.wait()
        ready(client)

    recovery = asyncio.create_task(recover())
    client._recovery_task = recovery
    with pytest.raises(connection.ConnectionRecoveryError, match="等待"):
        await client.wait_for_recovery(timeout=0.01)
    assert not recovery.cancelled()
    release.set()
    await recovery


@pytest.mark.asyncio
async def test_safe_read_waits_for_recovery_and_retries_once(
    signer_factory, monkeypatch
):
    signer = signer_factory()
    signer.app.session = SimpleNamespace(retired=False)

    async def recover():
        await asyncio.sleep(0)
        ready(signer.app)

    monkeypatch.setattr(signer.app, "_recover_background", recover)
    operation = AsyncMock(side_effect=[TimeoutError(), "ok"])

    result = await signer._call_telegram_api(
        "contacts.ResolveUsername",
        operation,
        safe_to_retry=True,
        timeout=1,
    )

    assert result == "ok"
    assert operation.await_count == 2


@pytest.mark.asyncio
async def test_pending_call_waits_for_recovery_without_holding_api_lock(
    signer_factory,
):
    import tg_signer.core as core

    signer = signer_factory()
    release = asyncio.Event()

    async def recover():
        await release.wait()
        ready(signer.app)

    signer.app._recovery_task = asyncio.create_task(recover())
    operation = AsyncMock(return_value="ok")
    pending = asyncio.create_task(signer._call_telegram_api("test", operation))
    await asyncio.sleep(0)

    operation.assert_not_awaited()
    assert not core._API_ASYNC_LOCKS[signer.app.key].locked()

    release.set()
    assert await pending == "ok"
    operation.assert_awaited_once()


@pytest.mark.asyncio
async def test_unsafe_write_is_not_retried_after_recovery(signer_factory, monkeypatch):
    signer = signer_factory()
    signer.app.session = SimpleNamespace(retired=False)

    async def recover():
        ready(signer.app)

    monkeypatch.setattr(signer.app, "_recover_background", recover)
    operation = AsyncMock(side_effect=TimeoutError())

    with pytest.raises(TimeoutError):
        await signer._call_telegram_api("messages.SendMessage", operation)
    await signer.app._recovery_task

    assert operation.await_count == 1
