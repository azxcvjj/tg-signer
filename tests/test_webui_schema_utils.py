from tg_signer.webui.schema_utils import clean_schema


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
