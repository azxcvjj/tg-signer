import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tg_signer.sign_notifications import (
    SignNotificationSettings,
    SignNotificationSettingsStore,
)
from tg_signer.sign_record_store import DailyTaskResult, SignRecordStore
from tg_signer.webui.task_manager import (
    AUTOMATION_RUNTIME_STATE_FILE,
    RUNTIME_STATE_FILE,
    AutomationTaskManager,
    SignerTaskManager,
    TaskSpec,
    list_session_accounts,
)


class FakeWorker:
    def __init__(self, factory, kwargs):
        self.factory = factory
        self.kwargs = kwargs

    async def run(self, num_of_dialogs):
        self.factory.run_calls.append((self.kwargs, num_of_dialogs))
        self.factory.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.factory.cancelled.set()

    async def run_once(self, num_of_dialogs):
        self.factory.run_once_calls.append((self.kwargs, num_of_dialogs))
        self.factory.run_once_started.set()
        if self.factory.block_run_once:
            try:
                await asyncio.Event().wait()
            finally:
                self.factory.run_once_cancelled.set()


class FakeWorkerFactory:
    def __init__(self):
        self.run_calls = []
        self.run_once_calls = []
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.run_once_started = asyncio.Event()
        self.run_once_cancelled = asyncio.Event()
        self.block_run_once = False

    def __call__(self, **kwargs):
        return FakeWorker(self, kwargs)


def make_spec(tmp_path: Path, task_name="daily", account="alice") -> TaskSpec:
    workdir = tmp_path / ".signer"
    session_dir = tmp_path / "sessions"
    config_file = workdir / "signs" / task_name / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text("{}", encoding="utf-8")
    session_dir.mkdir()
    (session_dir / f"{account}.session").touch()
    return TaskSpec(
        task_name=task_name,
        account=account,
        workdir=workdir,
        session_dir=session_dir,
        num_of_dialogs=23,
    )


@pytest.mark.asyncio
async def test_run_once_rejects_currently_executing_scheduled_task(
    tmp_path, monkeypatch
):
    manager = SignerTaskManager(worker_factory=FakeWorkerFactory())
    spec = make_spec(tmp_path)
    monkeypatch.setattr(
        "tg_signer.webui.task_manager.sign_task_running", lambda *_: True
    )
    with pytest.raises(ValueError, match="正在执行"):
        await manager.run_once(spec)


def make_automation_spec(
    tmp_path: Path, task_name="claim", account="alice"
) -> TaskSpec:
    workdir = tmp_path / ".signer"
    session_dir = tmp_path / "sessions"
    config_file = workdir / "automations" / task_name / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text('{"rules": []}', encoding="utf-8")
    session_dir.mkdir()
    (session_dir / f"{account}.session").touch()
    return TaskSpec(
        task_name=task_name,
        account=account,
        workdir=workdir,
        session_dir=session_dir,
        num_of_dialogs=23,
    )


def test_list_session_accounts(tmp_path):
    (tmp_path / "bob.session").touch()
    (tmp_path / "alice.session").touch()
    (tmp_path / "alice.session-journal").touch()

    assert list_session_accounts(tmp_path) == ["alice", "bob"]


@pytest.mark.asyncio
async def test_start_stop_and_autostart_persistence(tmp_path):
    factory = FakeWorkerFactory()
    manager = SignerTaskManager(factory)
    spec = make_spec(tmp_path)

    await manager.start(spec, autostart=True)
    await asyncio.wait_for(factory.started.wait(), timeout=1)

    snapshot = manager.snapshot(spec)
    assert snapshot.state == "running"
    assert manager.is_autostart(spec)
    assert factory.run_calls[0][1] == 23
    assert factory.run_calls[0][0]["account"] == "alice"

    await manager.stop(spec)
    await asyncio.wait_for(factory.cancelled.wait(), timeout=1)

    assert manager.snapshot(spec).state == "stopped"
    assert not manager.is_autostart(spec)


@pytest.mark.asyncio
async def test_automation_start_stop_and_autostart_persistence(tmp_path):
    factory = FakeWorkerFactory()
    manager = AutomationTaskManager(factory)
    spec = make_automation_spec(tmp_path)

    await manager.start(spec, autostart=True)
    await asyncio.wait_for(factory.started.wait(), timeout=1)

    assert manager.snapshot(spec).state == "running"
    assert manager.is_autostart(spec)
    assert (spec.workdir / AUTOMATION_RUNTIME_STATE_FILE).is_file()
    assert not (spec.workdir / RUNTIME_STATE_FILE).is_file()

    await manager.stop(spec)
    await asyncio.wait_for(factory.cancelled.wait(), timeout=1)

    assert manager.snapshot(spec).state == "stopped"
    assert not manager.is_autostart(spec)


@pytest.mark.asyncio
async def test_automation_accepts_yaml_config(tmp_path):
    factory = FakeWorkerFactory()
    manager = AutomationTaskManager(factory)
    spec = make_automation_spec(tmp_path)
    json_config = spec.workdir / "automations" / spec.task_name / "config.json"
    yaml_config = json_config.with_suffix(".yaml")
    json_config.rename(yaml_config)

    await manager.start(spec, autostart=False)
    await asyncio.wait_for(factory.started.wait(), timeout=1)

    assert manager.snapshot(spec).state == "running"
    await manager.stop(spec)


@pytest.mark.asyncio
async def test_run_once_does_not_enable_autostart(tmp_path):
    factory = FakeWorkerFactory()
    manager = SignerTaskManager(factory)
    spec = make_spec(tmp_path)

    await manager.run_once(spec)
    await asyncio.wait_for(factory.run_once_started.wait(), timeout=1)
    await asyncio.sleep(0)

    assert factory.run_once_calls[0][1] == 23
    assert not manager.snapshot(spec).run_once_active
    assert not manager.is_autostart(spec)


@pytest.mark.asyncio
async def test_stop_cancels_active_run_once(tmp_path):
    factory = FakeWorkerFactory()
    factory.block_run_once = True
    manager = SignerTaskManager(factory)
    spec = make_spec(tmp_path)

    await manager.run_once(spec)
    await asyncio.wait_for(factory.run_once_started.wait(), timeout=1)
    assert manager.snapshot(spec).run_once_active

    await manager.stop(spec)
    await asyncio.wait_for(factory.run_once_cancelled.wait(), timeout=1)

    assert not manager.snapshot(spec).run_once_active


@pytest.mark.asyncio
async def test_repeated_start_updates_autostart_without_duplicate_worker(tmp_path):
    factory = FakeWorkerFactory()
    manager = SignerTaskManager(factory)
    spec = make_spec(tmp_path)

    await manager.start(spec, autostart=True)
    await asyncio.wait_for(factory.started.wait(), timeout=1)
    await manager.start(spec, autostart=False)

    assert len(factory.run_calls) == 1
    assert not manager.is_autostart(spec)

    await manager.stop(spec)


@pytest.mark.asyncio
async def test_restore_autostart_and_shutdown_preserves_state(tmp_path):
    first_manager = SignerTaskManager(FakeWorkerFactory())
    spec = make_spec(tmp_path)
    first_manager.set_autostart(spec, True)

    factory = FakeWorkerFactory()
    manager = SignerTaskManager(factory)
    restored = await manager.restore_autostart(spec.workdir)
    await asyncio.wait_for(factory.started.wait(), timeout=1)

    assert restored == [spec.normalized()]
    assert manager.snapshot(spec).state == "running"

    await manager.shutdown()

    assert manager.snapshot(spec).state == "stopped"
    assert manager.is_autostart(spec)


def test_autostart_file_contains_no_secrets(tmp_path):
    manager = SignerTaskManager(FakeWorkerFactory())
    spec = make_spec(tmp_path)
    manager.set_autostart(spec, True)

    payload = json.loads((spec.workdir / RUNTIME_STATE_FILE).read_text("utf-8"))

    assert payload == {
        "version": 1,
        "tasks": [
            {
                "task_name": "daily",
                "account": "alice",
                "session_dir": str(spec.session_dir.resolve()),
                "num_of_dialogs": 23,
            }
        ],
    }


@pytest.mark.asyncio
async def test_start_rejects_missing_config_or_session(tmp_path):
    manager = SignerTaskManager(FakeWorkerFactory())
    missing = TaskSpec(
        task_name="missing",
        account="alice",
        workdir=tmp_path / ".signer",
        session_dir=tmp_path,
    )

    with pytest.raises(FileNotFoundError, match="签到配置不存在"):
        await manager.start(missing)

    config_file = missing.workdir / "signs" / "missing" / "config.json"
    config_file.parent.mkdir(parents=True)
    config_file.write_text("{}", encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="Telegram Session 不存在"):
        await manager.start(missing)


@pytest.mark.asyncio
async def test_daily_summary_sends_once_and_includes_expected_tasks(
    tmp_path, monkeypatch
):
    manager = SignerTaskManager(FakeWorkerFactory())
    spec = make_spec(tmp_path)
    manager.set_autostart(spec, True)
    SignNotificationSettingsStore(spec.workdir).save(
        SignNotificationSettings(
            success_keywords=["签到成功"],
            daily_summary_enabled=True,
            daily_summary_time="08:00",
        )
    )
    SignRecordStore(spec.workdir).upsert_task_result(
        DailyTaskResult(
            run_date="2026-08-03",
            account="alice",
            task_name="daily",
            status="failed",
            started_at="2026-08-03T00:03:00+08:00",
            finished_at="2026-08-03T00:03:10+08:00",
            error_message="未匹配成功关键词",
        )
    )
    sent = []

    class FakeNotifier:
        configured = True

        async def send(self, text):
            sent.append(text)
            return True

    monkeypatch.setattr(
        "tg_signer.webui.task_manager.TelegramBotNotifier", FakeNotifier
    )
    now = datetime(2026, 8, 3, 8, 0, tzinfo=timezone.utc)

    assert await manager.maybe_send_daily_summary(spec.workdir, now=now)
    assert not await manager.maybe_send_daily_summary(spec.workdir, now=now)
    assert len(sent) == 1
    assert "[alice] daily：未匹配成功关键词" in sent[0]
