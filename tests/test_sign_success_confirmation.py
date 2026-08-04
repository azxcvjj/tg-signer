from types import SimpleNamespace

import pytest

from tg_signer.config import SendTextAction, SignChatV3


@pytest.mark.asyncio
async def test_success_confirmation_ignores_preloaded_history(signer_factory):
    signer = signer_factory()
    chat = SignChatV3(chat_id=123, actions=[])
    route_key = signer.get_runtime_route_key(chat)
    signer.context.chat_messages[route_key][1] = SimpleNamespace(id=1, text="签到成功")

    assert await signer.wait_for_success_keyword(chat, ["签到成功"], 0) is None


@pytest.mark.asyncio
async def test_new_and_edited_messages_can_confirm_success(signer_factory):
    signer = signer_factory()
    chat = SignChatV3(chat_id=123, actions=[])
    route_key = signer.get_runtime_route_key(chat)
    signer.context.sign_chats[route_key].append(chat)
    message = SimpleNamespace(
        id=1,
        chat=SimpleNamespace(id=123),
        message_thread_id=None,
        text="处理中",
    )

    await signer._on_message(None, message)
    message.text = "签到成功，奖励 10 积分"
    await signer._on_message(None, message)

    assert await signer.wait_for_success_keyword(chat, ["签到成功"], 0) == "签到成功"


@pytest.mark.asyncio
async def test_sign_a_chat_matches_live_message_created_during_action(signer_factory):
    signer = signer_factory()
    chat = SignChatV3(
        chat_id=123,
        actions=[SendTextAction(text="/sign")],
        action_interval=0,
    )
    route_key = signer.get_runtime_route_key(chat)

    async def fake_wait_for(_chat, _action):
        signer.context.live_messages[route_key][1] = SimpleNamespace(
            id=1, text="今日签到成功"
        )
        return True

    signer.wait_for = fake_wait_for

    result = await signer.sign_a_chat(
        chat, success_keywords=["签到成功"], confirmation_timeout=0
    )

    assert result.success
    assert result.matched_keyword == "签到成功"


@pytest.mark.asyncio
async def test_sign_a_chat_marks_action_failure(signer_factory):
    signer = signer_factory()
    chat = SignChatV3(chat_id=123, actions=[SendTextAction(text="/sign")])

    async def fake_wait_for(_chat, _action):
        return False

    signer.wait_for = fake_wait_for
    result = await signer.sign_a_chat(
        chat, success_keywords=["签到成功"], confirmation_timeout=0
    )

    assert not result.success
    assert "动作超时或执行失败" in result.error_message


@pytest.mark.asyncio
async def test_sign_a_chat_accepts_success_keyword_after_later_action_failure(
    signer_factory,
):
    signer = signer_factory()
    chat = SignChatV3(
        chat_id=123,
        actions=[SendTextAction(text="/sign"), SendTextAction(text="next")],
        action_interval=0,
    )
    route_key = signer.get_runtime_route_key(chat)

    async def fake_wait_for(_chat, action):
        if action.text == "next":
            signer.context.live_messages[route_key][1] = SimpleNamespace(
                id=1, text="你今天已签到或签到机会已用完"
            )
            return False
        return True

    signer.wait_for = fake_wait_for

    result = await signer.sign_a_chat(
        chat, success_keywords=["已签到"], confirmation_timeout=0
    )

    assert result.success
    assert result.matched_keyword == "已签到"
