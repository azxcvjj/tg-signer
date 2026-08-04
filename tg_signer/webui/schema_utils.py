import json
from typing import Any, Dict


def parse_json_editor_content(content: Any) -> Any:
    """Return JSON data from NiceGUI JSONEditor text/tree/table content."""
    if not isinstance(content, dict):
        raise ValueError("无法读取 JSON 编辑器内容")
    if "json" in content:
        return content["json"]
    if isinstance(content.get("text"), str):
        try:
            return json.loads(content["text"])
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"JSON 格式错误：第 {exc.lineno} 行，第 {exc.colno} 列"
            ) from exc
    raise ValueError("JSON 编辑器内容缺少 json 或 text 字段")


def clean_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """
    Clean JSON schema to be compatible with nicegui's json_editor.
    Removes keywords unsupported by NiceGUI's strict JSON schema validator.
    """
    if not isinstance(schema, dict):
        return schema

    # Create a copy to avoid modifying the original if needed,
    # though here we are passing a fresh schema so modification in place is also fine.
    # But safe side:
    new_schema = schema.copy()

    for unsupported_key in ("format", "discriminator"):
        new_schema.pop(unsupported_key, None)

    for key, value in new_schema.items():
        if isinstance(value, dict):
            new_schema[key] = clean_schema(value)
        elif isinstance(value, list):
            new_schema[key] = [
                clean_schema(item) if isinstance(item, dict) else item for item in value
            ]

    return new_schema
