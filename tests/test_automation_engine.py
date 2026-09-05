import asyncio
import contextlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from tg_signer.automation.engine import UserAutomation
from tg_signer.automation.handlers import register_builtin_handlers
from tg_signer.automation.models import Event, RuleStateStore
from tg_signer.config import (
    AutomationConfig,
    FilterConfig,
    HandlerConfig,
    MessageTriggerConfig,
    RuleConfig,
    TimerTriggerConfig,
)


class AutomationHarness(UserAutomation):
    """测试专用实例，避免触发真实 client 初始化与网络依赖。"""

    def __init__(self, tmp_path):
        import logging
        from collections import OrderedDict, defaultdict

        self.task_name = "t"
        self._account = "test_account"
        self._workdir = tmp_path
        self._tasks_dir = "automations"
        self.logger = logging.getLogger("tg-signer")
        _ = self.task_dir  # 触发目录创建
        self.state = RuleStateStore(self.task_dir / "state.json", self.logger)
        self._tick_seconds = 1.0
        self._message_cache = defaultdict(OrderedDict)
        self._message_cache_limit = 200
        self.app = SimpleNamespace(
            key="test-account-key",
            forward_messages=lambda *args, **kwargs: None,
        )


@dataclass
class DummyUser:
    """Message.from_user 的最小替身。"""

    id: int
    username: str | None = None
    is_self: bool = False


@dataclass
class DummyChat:
    """Message.chat 的最小替身。"""

    id: int
    username: str | None = None


@dataclass
class DummyMessage:
    """Message 的最小替身，用于触发/过滤逻辑测试。"""

    text: str | None
    chat: DummyChat
    id: int = 0
    from_user: DummyUser | None = None
    caption: str | None = None
    reply_to_message: "DummyMessage | None" = None


def make_worker(tmp_path):
    """构造 UserAutomation 的测试替身。"""
    return AutomationHarness(tmp_path)


@pytest.mark.asyncio
async def test_rule_waits_for_shared_chat_execution_lock(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from tg_signer.core import get_chat_execution_lock

    worker = make_worker(tmp_path)
    run_unlocked = AsyncMock()
    monkeypatch.setattr(worker, "_run_rule_unlocked", run_unlocked)
    rule = RuleConfig(id="r1", triggers=[], handlers=[])
    event = Event(
        type="message",
        chat_id=123,
        message=DummyMessage(text="hello", chat=DummyChat(id=123)),
        now=datetime.now(timezone.utc),
        trigger_id="trigger",
        rule_id="r1",
    )
    lock = get_chat_execution_lock(worker.app.key, 123, None)
    await lock.acquire()
    task = asyncio.create_task(worker._run_rule(rule, event))
    await asyncio.sleep(0)

    assert not task.done()
    run_unlocked.assert_not_awaited()

    lock.release()
    await task
    run_unlocked.assert_awaited_once_with(rule, event)


def test_match_filter_variants(tmp_path):
    worker = make_worker(tmp_path)
    chat = DummyChat(id=1, username="room")
    user = DummyUser(id=2, username="Neo", is_self=False)
    msg = DummyMessage(text="Hello World", chat=chat, from_user=user)

    assert worker._match_filter(
        FilterConfig(text_rule="contains", text_value="world", ignore_case=True),
        msg,
    )
    assert worker._match_filter(
        FilterConfig(text_rule="exact", text_value="Hello World", ignore_case=True),
        msg,
    )
    assert not worker._match_filter(
        FilterConfig(text_rule="exact", text_value="hello", ignore_case=False),
        msg,
    )
    assert worker._match_filter(
        FilterConfig(text_rule="regex", text_value=r"Hello\s+World"),
        msg,
    )
    assert worker._match_filter(FilterConfig(text_rule="all"), msg)
    assert not worker._match_filter(
        FilterConfig(text_rule="contains", text_value=""), msg
    )


def test_match_message_trigger_and_user(tmp_path):
    worker = make_worker(tmp_path)
    chat = DummyChat(id=1, username="room")
    me = DummyUser(id=99, username="me", is_self=True)
    other = DummyUser(id=2, username="neo", is_self=False)
    replied = DummyMessage(text="hi", chat=chat, from_user=me)
    msg = DummyMessage(text="ok", chat=chat, from_user=other, reply_to_message=replied)

    trigger = MessageTriggerConfig(
        type="message", params={"chat_id": 1, "reply_to_me": True}
    )
    assert worker._match_message_trigger(trigger, msg)

    trigger = MessageTriggerConfig(type="message", params={"from_user_ids": ["neo", 2]})
    assert worker._match_message_trigger(trigger, msg)

    trigger = MessageTriggerConfig(type="message", params={"from_user_ids": ["me"]})
    assert not worker._match_message_trigger(trigger, msg)


def test_match_chat_ids_and_username(tmp_path):
    worker = make_worker(tmp_path)
    chat = DummyChat(id=1, username="room")
    msg = DummyMessage(text="ok", chat=chat)

    assert worker._match_chat(msg, 1, None)
    assert worker._match_chat(msg, "@room", None)
    assert worker._match_chat(msg, None, ["@room", 2])
    assert not worker._match_chat(msg, None, ["@other"])


def test_compute_next_run_interval_and_cron(tmp_path):
    worker = make_worker(tmp_path)
    now = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)

    trigger = TimerTriggerConfig(type="timer", params={"interval_seconds": 60})
    assert worker._compute_next_run(trigger, now) == now + timedelta(seconds=60)

    trigger = TimerTriggerConfig(type="timer", params={"cron": "*/5 * * * *"})
    next_dt = worker._compute_next_run(trigger, now)
    assert next_dt is not None
    assert next_dt > now


@pytest.mark.asyncio
async def test_timer_schedule_next_override(tmp_path):
    """验证 timer 触发后 schedule_next 能覆盖默认间隔计算。"""
    worker = make_worker(tmp_path)
    register_builtin_handlers()

    now = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
    cfg = AutomationConfig(
        rules=[
            RuleConfig(
                id="r1",
                enabled=True,
                triggers=[
                    TimerTriggerConfig(
                        id="timer1",
                        type="timer",
                        params={"interval_seconds": 60},
                    )
                ],
                handlers=[
                    HandlerConfig(
                        handler="schedule_next",
                        params={"delay_seconds": 300},
                    )
                ],
            )
        ]
    )
    worker.config = cfg
    worker.state.set_trigger_next_run("r1", "timer1", now)

    import tg_signer.automation.engine as engine

    # 固定当前时间，避免定时循环受真实时间影响
    engine.get_now = lambda: now

    # 运行一次 timer_loop 周期后取消，模拟单轮触发
    task = asyncio.create_task(worker.timer_loop())
    await asyncio.sleep(0.01)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    next_run = worker.state.get_trigger_next_run("r1", "timer1")
    assert next_run == now + timedelta(seconds=300)


@pytest.mark.asyncio
async def test_on_edited_message_matches_message_trigger(tmp_path):
    """编辑消息应复用 message trigger 匹配链路。"""
    worker = make_worker(tmp_path)
    worker.config = AutomationConfig(
        rules=[
            RuleConfig(
                id="r1",
                enabled=True,
                triggers=[MessageTriggerConfig(type="message", params={"chat_id": 1})],
                handlers=[],
            )
        ]
    )
    events: list[tuple[str, str, int]] = []

    async def fake_run_rule(rule, event):
        events.append((rule.id, event.type, event.chat_id))

    worker._run_rule = fake_run_rule  # type: ignore[method-assign]
    msg = DummyMessage(text="edited", chat=DummyChat(id=1, username="room"))

    await worker.on_edited_message(None, msg)

    assert events == [("r1", "edited_message", 1)]


@pytest.mark.asyncio
async def test_on_edited_message_updates_cache(tmp_path):
    """编辑消息应覆盖缓存中的同 message_id 内容。"""
    worker = make_worker(tmp_path)
    worker.config = AutomationConfig(rules=[])

    original = DummyMessage(
        id=100, text="before", chat=DummyChat(id=1, username="room")
    )
    edited = DummyMessage(id=100, text="after", chat=DummyChat(id=1, username="room"))

    await worker.on_message(None, original)
    await worker.on_edited_message(None, edited)

    cached = worker.get_cached_messages(1)
    assert len(cached) == 1
    assert cached[0].text == "after"


@pytest.mark.asyncio
async def test_run_removes_handlers_when_stopped(tmp_path, monkeypatch):
    """WebUI 停止并重启 Automation 时不应累积重复消息 handler。"""
    worker = make_worker(tmp_path)
    worker.user = SimpleNamespace(id=1)
    worker.load_config = lambda *_args, **_kwargs: AutomationConfig(rules=[])

    class FakeApp:
        def __init__(self):
            self.added = []
            self.removed = []

        def add_handler(self, handler, group=0):
            self.added.append((handler, group))

        def remove_handler(self, handler, group=0):
            self.removed.append((handler, group))

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def fake_idle():
        return None

    from tg_signer.automation import engine

    worker.app = FakeApp()
    monkeypatch.setattr(engine, "idle", fake_idle)

    await worker.run()

    assert len(worker.app.added) == 2
    assert worker.app.removed == worker.app.added
    assert {group for _handler, group in worker.app.added} == {worker.handler_group}


def test_automation_workers_use_distinct_handler_groups(tmp_path):
    first = make_worker(tmp_path / "first")
    second = make_worker(tmp_path / "second")

    assert first.handler_group != second.handler_group


def test_trigger_rejects_unknown_params_key():
    """强类型触发器应拒绝未定义字段，避免静默吞掉拼写错误。"""
    with pytest.raises(ValidationError):
        RuleConfig.model_validate(
            {
                "id": "invalid_trigger",
                "triggers": [
                    {
                        "type": "message",
                        "params": {"chat_id": 123, "interval_secondz": 1},
                    }
                ],
                "handlers": [{"handler": "send_text", "params": {"text": "ok"}}],
            }
        )


def test_trigger_rejects_legacy_flatten_fields():
    """只接受 type+params 结构，不再兼容平铺字段。"""
    with pytest.raises(ValidationError):
        RuleConfig.model_validate(
            {
                "id": "legacy_flatten",
                "triggers": [{"type": "message", "chat_id": 123, "reply_to_me": True}],
                "handlers": [{"handler": "send_text", "params": {"text": "ok"}}],
            }
        )
