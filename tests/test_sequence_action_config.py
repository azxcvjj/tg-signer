import pytest
from pydantic import ValidationError

from tg_signer.config import (
    ClickKeyboardBySequenceAction,
    SignConfigV3,
    SupportAction,
)


def test_click_keyboard_by_sequence_action_defaults():
    action = ClickKeyboardBySequenceAction()

    assert action.action == SupportAction.CLICK_KEYBOARD_BY_SEQUENCE
    assert action.action.value == 6
    assert action.action.desc == "按提示顺序点击键盘"
    assert action.click_interval == 0.3


def test_click_keyboard_by_sequence_action_rejects_negative_interval():
    with pytest.raises(ValidationError):
        ClickKeyboardBySequenceAction(click_interval=-0.1)


def test_sign_config_loads_click_keyboard_by_sequence_action():
    loaded = SignConfigV3.load(
        {
            "_version": 3,
            "sign_at": "0 6 * * *",
            "chats": [
                {
                    "chat_id": "@example_bot",
                    "actions": [
                        {"action": 1, "text": "/sign"},
                        {"action": 6, "click_interval": 0.5},
                    ],
                }
            ],
        }
    )

    assert loaded is not None
    config, migrated = loaded
    assert migrated is False
    sequence_action = config.chats[0].actions[1]
    assert isinstance(sequence_action, ClickKeyboardBySequenceAction)
    assert sequence_action.click_interval == 0.5
    assert config.requires_ai is False
