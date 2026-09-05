"""Account-scoped connection recovery without replaying Telegram operations."""

import asyncio
import logging
import time

from .networking import (
    prefer_telegram_proxy,
    proxy_dict,
    proxy_label,
    proxy_url,
    telegram_proxies,
)
from .sign_notifications import TelegramBotNotifier

logger = logging.getLogger("tg-signer")
START_TIMEOUT = 20.0
RECOVERY_BUDGET = 30 * 60.0
RECOVERY_CALL_WAIT_TIMEOUT = 60.0
RETRY_DELAYS = (30.0, 60.0, 120.0, 300.0)


class ConnectionRecoveryError(ConnectionError):
    pass


class ManagedConnectionMixin:
    def _init_connection_management(self):
        self._managed_sessions = set()
        self._update_tasks = set()
        self._closing = False
        self._starting = False
        self._authorizing = False
        self._authorization_attempted = False
        self._recovery_task = None
        self._notice_tasks = set()
        self._recovery_failed_until = 0.0
        self.connection_failed = asyncio.Event()
        self._deferred_recovery_depth = 0
        self._deferred_recovery_session = None
        self._callback_recovery_lock = asyncio.Lock()
        self._proxy_routes = telegram_proxies(proxy_url(self.proxy))
        self._proxy_index = 0

    async def handle_updates(self, *args, **kwargs):
        if self._closing:
            return
        task = asyncio.current_task()
        self._update_tasks.add(task)
        try:
            return await super().handle_updates(*args, **kwargs)
        finally:
            self._update_tasks.discard(task)

    async def authorize(self, *args, **kwargs):
        self._authorization_attempted = self._authorizing = True
        try:
            return await super().authorize(*args, **kwargs)
        finally:
            self._authorizing = False

    async def authorize_qr(self, *args, **kwargs):
        self._authorization_attempted = self._authorizing = True
        try:
            return await super().authorize_qr(*args, **kwargs)
        finally:
            self._authorizing = False

    async def invoke(self, query, *args, **kwargs):
        name = type(query).__name__
        if name in {"SendMessage", "SendMedia", "GetBotCallbackAnswer"}:
            # Kurigram 2.2 counts retries as total attempts, not extra attempts.
            # Never replay a potentially accepted write after a network timeout.
            kwargs.update(retries=1, retry_delay=0, sleep_threshold=0)
        return await super().invoke(query, *args, **kwargs)

    async def _cleanup_connection(self):
        """Must be called with lifecycle ownership; never close SQLite first."""
        self._closing = True
        self.is_initialized = False
        self.is_connected = False
        sessions = list(self._managed_sessions)
        for session in sessions:
            session.retired = True
        current = asyncio.current_task()
        workers = list(self._update_tasks)
        workers += list(self.dispatcher.handler_worker_tasks)
        if self.updates_watchdog_task:
            workers.append(self.updates_watchdog_task)
        workers = [t for t in workers if t is not current]
        for task in workers:
            task.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        self._update_tasks.clear()
        # Preserve registered handlers across recovery, but not dead workers,
        # locks, queued messages, or stop sentinels from the previous connection.
        self.dispatcher.handler_worker_tasks.clear()
        self.dispatcher.locks_list.clear()
        while not self.dispatcher.updates_queue.empty():
            self.dispatcher.updates_queue.get_nowait()
        self.updates_watchdog_task = None
        self.updates_watchdog_event.clear()
        for session in sessions:
            await session.stop()
        self.sessions.clear()
        self.media_sessions.clear()
        self.session = None
        self.is_initialized = False
        self.is_connected = False
        if getattr(self.storage, "conn", None) is not None:
            try:
                await self.storage.close()
            finally:
                self.storage.conn = None

    async def disconnect(self):
        await self._cleanup_connection()

    async def stop(self, block=True, clear_handlers=False):
        # Retain handlers owned by still-running workers (notably Automation).
        # Always finish cleanup synchronously before releasing lifecycle ownership.
        await self._cleanup_connection()
        if clear_handlers:
            self.dispatcher.groups.clear()
        return self

    async def _cleanup_shielded(self):
        cleanup = asyncio.create_task(self._cleanup_connection())
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise

    def request_recovery(self, session):
        if self._closing or self._starting or session.retired:
            return
        if self._deferred_recovery_depth:
            self._deferred_recovery_session = session
            return
        if self._recovery_task is not None and not self._recovery_task.done():
            return
        self._recovery_task = asyncio.create_task(
            self._recover_background(), name=f"tg-connection:{self.name}"
        )

    async def defer_recovery(self) -> None:
        """Delay Session.restart while a callback result is being correlated."""
        await self._callback_recovery_lock.acquire()
        self._deferred_recovery_depth += 1

    def finish_deferred_recovery(self, *, recover: bool) -> None:
        if self._deferred_recovery_depth <= 0:
            return
        self._deferred_recovery_depth -= 1
        if self._deferred_recovery_depth:
            return
        session = self._deferred_recovery_session
        self._deferred_recovery_session = None
        if recover:
            session = session or self.session
            if session is not None and hasattr(session, "retired"):
                self.request_recovery(session)
        self._callback_recovery_lock.release()

    async def wait_for_recovery(
        self, timeout: float = RECOVERY_CALL_WAIT_TIMEOUT
    ) -> None:
        """Wait for the shared account recovery without cancelling it on timeout."""
        recovery = self._recovery_task
        if recovery is None or recovery.done():
            if self.connection_failed.is_set():
                raise ConnectionRecoveryError("Telegram 连接恢复失败，未发送本次动作")
            return
        try:
            await asyncio.wait_for(asyncio.shield(recovery), timeout=timeout)
        except asyncio.TimeoutError as exc:
            # Resolve the boundary race in favour of a connection that recovered
            # exactly as the task-local timeout elapsed.
            if recovery.done() and self.is_connected and self.is_initialized:
                return
            raise ConnectionRecoveryError(
                f"等待 Telegram 连接恢复超过 {int(timeout)} 秒，未发送本次动作"
            ) from exc
        if self.connection_failed.is_set() or not (
            self.is_connected and self.is_initialized
        ):
            raise ConnectionRecoveryError("Telegram 连接恢复失败，未发送本次动作")

    async def _recover_background(self):
        try:
            async with self._lifecycle_lock:
                if self._context_refs == 0:
                    return
                await self._cleanup_shielded()
                await self._connect_with_recovery()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.connection_failed.set()
            logger.error("账户「%s」连接恢复失败: %s", self.name, type(exc).__name__)

    async def _connect_with_recovery(self):
        if time.monotonic() < self._recovery_failed_until:
            raise ConnectionRecoveryError(
                "Telegram 连接恢复失败，冷却中；未重发签到动作"
            )
        deadline = time.monotonic() + RECOVERY_BUDGET
        failures = 0
        started = time.monotonic()
        self._authorization_attempted = False
        while True:
            self._closing = False
            self._starting = True
            self.proxy = proxy_dict(self._proxy_routes[self._proxy_index])
            try:
                await self._bounded_start()
                prefer_telegram_proxy(self._proxy_routes[self._proxy_index])
                self._recovery_failed_until = 0
                self.connection_failed.clear()
                if failures:
                    seconds = int(time.monotonic() - started)
                    logger.info(
                        "账户「%s」Telegram 连接已恢复，耗时 %s 秒，线路 %s；不重发已执行动作",
                        self.name,
                        seconds,
                        proxy_label(self._proxy_routes[self._proxy_index]),
                    )
                    # A single account-level recovery notice, not one per task.
                    notifier = TelegramBotNotifier()
                    if notifier.configured:
                        notice = asyncio.create_task(
                            notifier.send(
                                f"✅ Telegram 连接已恢复\n账号：{self.name}\n耗时：{seconds} 秒\n"
                                "仅继续尚未开始的任务；已发出的签到动作不会自动重放。"
                            )
                        )
                        self._notice_tasks.add(notice)
                        notice.add_done_callback(self._finish_notice)
                return
            except OSError as exc:
                await self._cleanup_shielded()
                if self._authorization_attempted:
                    raise ConnectionRecoveryError(
                        "登录授权未完成，请手动重试登录；不会自动重复发送验证码"
                    ) from exc
                failures += 1
                if time.monotonic() >= deadline:
                    self._recovery_failed_until = time.monotonic() + 300
                    raise ConnectionRecoveryError(
                        "Telegram 连接恢复超时，未开始签到；请检查主/备用代理"
                    ) from exc
                self._proxy_index = (self._proxy_index + 1) % len(self._proxy_routes)
                # Try the other line immediately before entering the backoff loop.
                delay = (
                    0
                    if failures < len(self._proxy_routes)
                    else RETRY_DELAYS[
                        min(failures - len(self._proxy_routes), len(RETRY_DELAYS) - 1)
                    ]
                )
                logger.warning(
                    "账户「%s」连接失败(%s)，%s 秒后通过 %s 恢复连接（不重发操作）",
                    self.name,
                    type(exc).__name__,
                    delay,
                    proxy_label(self._proxy_routes[self._proxy_index]),
                )
                await asyncio.sleep(min(delay, max(0, deadline - time.monotonic())))
            except BaseException:
                await self._cleanup_shielded()
                raise
            finally:
                self._starting = False

    async def _bounded_start(self):
        task = asyncio.create_task(self._start_with_retry())
        try:
            done, _ = await asyncio.wait({task}, timeout=START_TIMEOUT)
            if not done and not self._authorizing:
                raise TimeoutError("Telegram 连接启动超时")
            # Interactive login may wait for SMS/2FA input. Never time it out and
            # replay authorization just because transport startup has a budget.
            await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def _finish_notice(self, task):
        self._notice_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning("账户「%s」连接恢复通知发送失败", self.name)
