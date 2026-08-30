import asyncio
import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal, Optional

from tg_signer.automation import UserAutomation
from tg_signer.core import UserSigner, get_proxy, sign_task_running
from tg_signer.sign_notifications import (
    SignNotificationSettingsStore,
    TelegramBotNotifier,
    format_daily_summary,
)
from tg_signer.sign_record_store import SignRecordStore
from tg_signer.utils import get_now

logger = logging.getLogger("tg-signer")

RUNTIME_STATE_FILE = "webui_tasks.json"
AUTOMATION_RUNTIME_STATE_FILE = "webui_automation_tasks.json"
RuntimeState = Literal["stopped", "starting", "running", "stopping", "error"]


@dataclass(frozen=True)
class TaskSpec:
    task_name: str
    account: str
    workdir: Path
    session_dir: Path
    num_of_dialogs: int = 50

    def normalized(self) -> "TaskSpec":
        return TaskSpec(
            task_name=self.task_name.strip(),
            account=self.account.strip(),
            workdir=self.workdir.expanduser().resolve(),
            session_dir=self.session_dir.expanduser().resolve(),
            num_of_dialogs=max(int(self.num_of_dialogs), 1),
        )

    @property
    def key(self) -> tuple[str, str, str, str]:
        spec = self.normalized()
        return (
            str(spec.workdir),
            str(spec.session_dir),
            spec.account,
            spec.task_name,
        )


@dataclass
class TaskSnapshot:
    state: RuntimeState = "stopped"
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    error: Optional[str] = None
    run_once_active: bool = False
    run_once_error: Optional[str] = None


@dataclass
class _ManagedTask:
    spec: TaskSpec
    snapshot: TaskSnapshot
    task: Optional[asyncio.Task] = None
    run_once_task: Optional[asyncio.Task] = None


WorkerFactory = Callable[..., UserSigner]


def list_session_accounts(session_dir: Path | str) -> list[str]:
    root = Path(session_dir).expanduser()
    if not root.is_dir():
        return []
    return sorted(path.name.removesuffix(".session") for path in root.glob("*.session"))


class SignerTaskManager:
    def __init__(self, worker_factory: WorkerFactory = UserSigner) -> None:
        self._worker_factory = worker_factory
        self._tasks: dict[tuple[str, str, str, str], _ManagedTask] = {}
        self._lock = asyncio.Lock()
        self._summary_task: asyncio.Task | None = None
        self._summary_workdir: Path | None = None

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _state_path(workdir: Path | str) -> Path:
        return Path(workdir).expanduser().resolve() / RUNTIME_STATE_FILE

    @staticmethod
    def _validate(spec: TaskSpec) -> TaskSpec:
        spec = spec.normalized()
        if not spec.task_name:
            raise ValueError("任务名称不能为空")
        if not spec.account:
            raise ValueError("账号不能为空")
        config_file = spec.workdir / "signs" / spec.task_name / "config.json"
        if not config_file.is_file():
            raise FileNotFoundError(f"签到配置不存在: {config_file}")
        session_file = spec.session_dir / f"{spec.account}.session"
        if not session_file.is_file():
            raise FileNotFoundError(f"Telegram Session 不存在: {session_file}")
        return spec

    def _make_worker(self, spec: TaskSpec) -> UserSigner:
        return self._worker_factory(
            task_name=spec.task_name,
            account=spec.account,
            proxy=get_proxy(),
            session_dir=str(spec.session_dir),
            workdir=str(spec.workdir),
            loop=asyncio.get_running_loop(),
        )

    async def start(self, spec: TaskSpec, *, autostart: bool = True) -> TaskSnapshot:
        spec = self._validate(spec)
        async with self._lock:
            managed = self._tasks.get(spec.key)
            if managed and managed.task and not managed.task.done():
                self.set_autostart(spec, autostart)
                return managed.snapshot

            snapshot = TaskSnapshot(state="starting", started_at=self._now())
            managed = _ManagedTask(spec=spec, snapshot=snapshot)
            self._tasks[spec.key] = managed
            managed.task = asyncio.create_task(
                self._run_scheduled(managed),
                name=f"tg-signer:{spec.account}:{spec.task_name}",
            )
            self.set_autostart(spec, autostart)
            return snapshot

    async def _run_scheduled(self, managed: _ManagedTask) -> None:
        managed.snapshot.state = "running"
        managed.snapshot.error = None
        try:
            worker = self._make_worker(managed.spec)
            await worker.run(managed.spec.num_of_dialogs)
        except asyncio.CancelledError:
            managed.snapshot.state = "stopped"
            raise
        except Exception as exc:  # noqa: BLE001
            managed.snapshot.state = "error"
            managed.snapshot.error = str(exc)
            logger.exception(
                "WebUI task failed: account=%s task=%s",
                managed.spec.account,
                managed.spec.task_name,
            )
        else:
            managed.snapshot.state = "stopped"
        finally:
            managed.snapshot.finished_at = self._now()

    async def stop(
        self, spec: TaskSpec, *, disable_autostart: bool = True
    ) -> TaskSnapshot:
        spec = spec.normalized()
        async with self._lock:
            managed = self._tasks.get(spec.key)
            if managed is None:
                managed = _ManagedTask(spec=spec, snapshot=TaskSnapshot())
                self._tasks[spec.key] = managed
            active_tasks = [
                task
                for task in (managed.task, managed.run_once_task)
                if task and not task.done()
            ]
            if managed.task in active_tasks:
                managed.snapshot.state = "stopping"
            for task in active_tasks:
                task.cancel()
            if disable_autostart:
                self.set_autostart(spec, False)

        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)
        if managed.snapshot.state == "stopping":
            managed.snapshot.state = "stopped"
            managed.snapshot.finished_at = self._now()
        return managed.snapshot

    async def run_once(self, spec: TaskSpec) -> TaskSnapshot:
        spec = self._validate(spec)
        async with self._lock:
            if sign_task_running(
                spec.session_dir, spec.account, spec.workdir, spec.task_name
            ):
                raise ValueError("该账号的此任务正在执行，请勿重复运行")
            managed = self._tasks.get(spec.key)
            if managed is None:
                managed = _ManagedTask(spec=spec, snapshot=TaskSnapshot())
                self._tasks[spec.key] = managed
            if managed.run_once_task and not managed.run_once_task.done():
                return managed.snapshot
            managed.snapshot.run_once_active = True
            managed.snapshot.run_once_error = None
            managed.run_once_task = asyncio.create_task(
                self._run_once(managed),
                name=f"tg-signer-once:{spec.account}:{spec.task_name}",
            )
            return managed.snapshot

    async def _run_once(self, managed: _ManagedTask) -> None:
        try:
            worker = self._make_worker(managed.spec)
            await worker.run_once(managed.spec.num_of_dialogs)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            managed.snapshot.run_once_error = str(exc)
            logger.exception(
                "WebUI run-once failed: account=%s task=%s",
                managed.spec.account,
                managed.spec.task_name,
            )
        finally:
            managed.snapshot.run_once_active = False

    def snapshot(self, spec: TaskSpec) -> TaskSnapshot:
        managed = self._tasks.get(spec.normalized().key)
        if managed is None:
            return TaskSnapshot()
        return TaskSnapshot(**asdict(managed.snapshot))

    def is_autostart(self, spec: TaskSpec) -> bool:
        return any(
            item.key == spec.normalized().key
            for item in self.load_autostart(spec.workdir)
        )

    def set_autostart(self, spec: TaskSpec, enabled: bool) -> None:
        spec = spec.normalized()
        current = {item.key: item for item in self.load_autostart(spec.workdir)}
        if enabled:
            current[spec.key] = spec
        else:
            current.pop(spec.key, None)
        self._write_autostart(spec.workdir, list(current.values()))

    def load_autostart(self, workdir: Path | str) -> list[TaskSpec]:
        path = self._state_path(workdir)
        if not path.is_file():
            return []
        try:
            with open(path, "r", encoding="utf-8") as fp:
                payload = json.load(fp)
        except (OSError, json.JSONDecodeError):
            logger.warning("Unable to read WebUI task state: %s", path, exc_info=True)
            return []

        specs = []
        for item in payload.get("tasks", []):
            try:
                specs.append(
                    TaskSpec(
                        task_name=item["task_name"],
                        account=item["account"],
                        workdir=path.parent,
                        session_dir=Path(item["session_dir"]),
                        num_of_dialogs=int(item.get("num_of_dialogs", 50)),
                    ).normalized()
                )
            except (KeyError, TypeError, ValueError):
                logger.warning("Ignoring invalid WebUI task state entry: %r", item)
        return specs

    def _write_autostart(self, workdir: Path | str, specs: list[TaskSpec]) -> None:
        path = self._state_path(workdir)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "tasks": [
                {
                    "task_name": spec.task_name,
                    "account": spec.account,
                    "session_dir": str(spec.session_dir),
                    "num_of_dialogs": spec.num_of_dialogs,
                }
                for spec in sorted(
                    specs, key=lambda item: (item.account, item.task_name)
                )
            ],
        }
        temp_path = path.with_suffix(path.suffix + ".tmp")
        with open(temp_path, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=2)
        os.replace(temp_path, path)

    def expected_tasks(self, workdir: Path | str) -> list[tuple[str, str]]:
        resolved_workdir = Path(workdir).expanduser().resolve()
        specs = {item.key: item for item in self.load_autostart(resolved_workdir)}
        for managed in self._tasks.values():
            spec = managed.spec.normalized()
            if spec.workdir != resolved_workdir:
                continue
            if managed.task and not managed.task.done():
                specs[spec.key] = spec
        return sorted({(item.account, item.task_name) for item in specs.values()})

    async def send_test_notification(self) -> bool:
        return await TelegramBotNotifier().send_test()

    async def maybe_send_daily_summary(
        self, workdir: Path | str, *, now: datetime | None = None
    ) -> bool:
        workdir = Path(workdir).expanduser().resolve()
        settings = SignNotificationSettingsStore(workdir).load()
        if not settings.daily_summary_enabled:
            return False
        now = now or get_now()
        if now.strftime("%H:%M") < settings.daily_summary_time:
            return False
        run_date = str(now.date())
        store = SignRecordStore(workdir)
        if store.notification_was_sent(run_date, "daily_summary"):
            return False
        results = store.list_task_results(run_date)
        expected = self.expected_tasks(workdir)
        if not expected and not results:
            return False
        notifier = TelegramBotNotifier()
        if not notifier.configured:
            return False
        text = format_daily_summary(run_date, expected, results)
        if not await notifier.send(text):
            logger.warning("Unable to send daily signer summary")
            return False
        store.mark_notification_sent(run_date, "daily_summary", now.isoformat())
        return True

    async def start_services(self, workdir: Path | str) -> None:
        workdir = Path(workdir).expanduser().resolve()
        if self._summary_task and not self._summary_task.done():
            if self._summary_workdir == workdir:
                return
            self._summary_task.cancel()
            await asyncio.gather(self._summary_task, return_exceptions=True)
        self._summary_workdir = workdir
        self._summary_task = asyncio.create_task(
            self._summary_loop(workdir),
            name="tg-signer-daily-summary",
        )

    async def _summary_loop(self, workdir: Path) -> None:
        while True:
            try:
                await self.maybe_send_daily_summary(workdir)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unable to process daily signer summary")
            await asyncio.sleep(60)

    async def restore_autostart(self, workdir: Path | str) -> list[TaskSpec]:
        restored = []
        for spec in self.load_autostart(workdir):
            try:
                await self.start(spec, autostart=True)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Unable to restore WebUI task: account=%s task=%s",
                    spec.account,
                    spec.task_name,
                )
                continue
            restored.append(spec)
        return restored

    async def shutdown(self) -> None:
        tasks = []
        if self._summary_task and not self._summary_task.done():
            self._summary_task.cancel()
            tasks.append(self._summary_task)
        async with self._lock:
            for managed in self._tasks.values():
                for task in (managed.task, managed.run_once_task):
                    if task and not task.done():
                        task.cancel()
                        tasks.append(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


task_manager = SignerTaskManager()


class AutomationTaskManager(SignerTaskManager):
    def __init__(self, worker_factory: Callable[..., UserAutomation] = UserAutomation):
        super().__init__(worker_factory)

    @staticmethod
    def _state_path(workdir: Path | str) -> Path:
        return Path(workdir).expanduser().resolve() / AUTOMATION_RUNTIME_STATE_FILE

    @staticmethod
    def _validate(spec: TaskSpec) -> TaskSpec:
        spec = spec.normalized()
        if not spec.task_name:
            raise ValueError("任务名称不能为空")
        if not spec.account:
            raise ValueError("账号不能为空")
        task_dir = spec.workdir / "automations" / spec.task_name
        config_files = [
            task_dir / "config.json",
            task_dir / "config.yaml",
            task_dir / "config.yml",
        ]
        if not any(path.is_file() for path in config_files):
            raise FileNotFoundError(f"Automation 配置不存在: {config_files[0]}")
        session_file = spec.session_dir / f"{spec.account}.session"
        if not session_file.is_file():
            raise FileNotFoundError(f"Telegram Session 不存在: {session_file}")
        return spec

    def _make_worker(self, spec: TaskSpec) -> UserAutomation:
        return self._worker_factory(
            task_name=spec.task_name,
            account=spec.account,
            proxy=get_proxy(),
            session_dir=str(spec.session_dir),
            workdir=str(spec.workdir),
            loop=asyncio.get_running_loop(),
        )


automation_task_manager = AutomationTaskManager()
