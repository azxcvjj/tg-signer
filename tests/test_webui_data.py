import pytest

from tg_signer.webui.data import (
    delete_config,
    list_task_names,
    load_config,
    save_config,
)


def test_automation_config_roundtrip(tmp_path):
    payload = {
        "rules": [
            {
                "id": "claim",
                "enabled": True,
                "triggers": [
                    {
                        "type": "message",
                        "params": {"chat_id": "@group"},
                    }
                ],
                "filters": {"text_rule": "all"},
                "handlers": [
                    {
                        "handler": "click_inline_button",
                        "params": {"text": "好運連連"},
                    }
                ],
                "vars": {},
            }
        ]
    }

    path = save_config("automation", "claim", payload, workdir=tmp_path)

    assert path == tmp_path / "automations" / "claim" / "config.json"
    assert list_task_names("automation", tmp_path) == ["claim"]
    loaded = load_config("automation", "claim", tmp_path).payload
    assert loaded["rules"][0]["id"] == "claim"
    assert loaded["rules"][0]["triggers"][0]["params"]["chat_id"] == "@group"
    assert loaded["rules"][0]["handlers"][0] == {
        "handler": "click_inline_button",
        "params": {"text": "好運連連"},
    }

    delete_config("automation", "claim", tmp_path)
    assert list_task_names("automation", tmp_path) == []


def test_automation_config_rejects_invalid_trigger_fields(tmp_path):
    payload = {
        "rules": [
            {
                "id": "invalid",
                "triggers": [
                    {
                        "type": "message",
                        "params": {"unknown": True},
                    }
                ],
                "handlers": [],
            }
        ]
    }

    with pytest.raises(ValueError, match="配置校验失败"):
        save_config("automation", "invalid", payload, workdir=tmp_path)
