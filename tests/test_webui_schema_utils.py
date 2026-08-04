import pytest

from tg_signer.webui.schema_utils import clean_schema, parse_json_editor_content


def test_clean_schema_removes_unsupported_keywords_recursively():
    schema = {
        "format": "uri",
        "items": {
            "discriminator": {"propertyName": "type"},
            "oneOf": [{"format": "date-time"}, {"type": "string"}],
        },
    }

    assert clean_schema(schema) == {
        "items": {
            "oneOf": [{}, {"type": "string"}],
        }
    }


def test_parse_json_editor_content_supports_json_mode():
    assert parse_json_editor_content({"json": {"rules": []}}) == {"rules": []}


def test_parse_json_editor_content_supports_text_mode_and_large_chat_id():
    content = {"text": '{"chat_id": -1002530560219}'}

    assert parse_json_editor_content(content) == {"chat_id": -1002530560219}


def test_parse_json_editor_content_reports_invalid_text_position():
    with pytest.raises(ValueError, match="第 1 行，第 13 列"):
        parse_json_editor_content({"text": '{"chat_id": }'})
