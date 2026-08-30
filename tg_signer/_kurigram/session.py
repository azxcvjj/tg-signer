"""Guard Kurigram's fire-and-forget reconnects for our managed Clients only.

Kurigram 2.2 creates Session objects through a module-level constructor rather
than a session factory. Install a narrow constructor adapter there; other
Pyrogram Clients continue to use the original Session implementation.
"""

import asyncio
import importlib
import logging

from pyrogram.session import Session

logger = logging.getLogger("tg-signer")


class ManagedSession(Session):
    def __init__(self, client, *args, **kwargs):
        super().__init__(client, *args, **kwargs)
        self.retired = False
        self.packet_tasks: set[asyncio.Task] = set()
        client._managed_sessions.add(self)

    async def start(self):
        if self.retired or self.client._closing:
            raise ConnectionError("Session 已退役，不能重新启动")
        await super().start()

    async def restart(self):
        # Never queue Session.stop/start behind Kurigram's restart_lock. A single
        # account-level recovery owns teardown, storage lifetime and reconnection.
        if not self.retired:
            self.client.request_recovery(self)

    async def handle_packet(self, packet):
        if self.retired or self.client._closing:
            return
        task = asyncio.current_task()
        self.packet_tasks.add(task)
        try:
            await super().handle_packet(packet)
        finally:
            self.packet_tasks.discard(task)

    async def stop(self):
        self.retired = True
        self.is_started.clear()
        tasks = [t for t in self.packet_tasks if t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await asyncio.wait_for(super().stop(), timeout=5)
        except (Exception, asyncio.CancelledError):
            # Partial startup can leave no connection, or recv/ping workers stuck.
            # Join all owned workers before the Client is allowed to close SQLite.
            workers = [
                t
                for t in (self.ping_task, self.recv_task)
                if t is not None and t is not asyncio.current_task()
            ]
            for task in workers:
                task.cancel()
            if workers:
                await asyncio.gather(*workers, return_exceptions=True)
            if self.connection is not None:
                await asyncio.wait_for(self.connection.close(), timeout=5)
        self.client._managed_sessions.discard(self)


def managed_session_factory(client, *args, **kwargs):
    cls = ManagedSession if hasattr(client, "_managed_sessions") else Session
    return cls(client, *args, **kwargs)


def install_session_adapter() -> None:
    importlib.import_module("pyrogram.client").Session = managed_session_factory
