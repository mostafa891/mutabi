import json
from typing import Any

from starlette.datastructures import FormData


def parse_custom_fields_from_form(form: FormData) -> dict[str, Any]:
    """
    Extract dynamic custom fields from an HTML form submission:
    1. Parse a direct `'custom_fields'` JSON object if present.
    2. Pair `'cf_key'` and `'cf_value'` list fields.
    3. Collect fields prefixed with `'custom_field__*'`.
    """
    custom_fields: dict[str, Any] = {}

    # 1. كائن JSON مباشر
    cf_raw = form.get("custom_fields")
    if cf_raw and isinstance(cf_raw, str) and cf_raw.strip().startswith("{"):
        try:
            parsed = json.loads(cf_raw)
            if isinstance(parsed, dict):
                custom_fields.update(parsed)
        except json.JSONDecodeError:
            pass

    # 2. أزواج المفاتيح والقيم
    keys = form.getlist("cf_key")
    values = form.getlist("cf_value")
    for k, v in zip(keys, values, strict=False):
        clean_k = str(k).strip()
        if clean_k:
            custom_fields[clean_k] = str(v).strip()

    # 3. الحقول البادئة
    for key, value in form.items():
        if key.startswith("custom_field__"):
            field_name = key.split("custom_field__", 1)[1].strip()
            val_str = str(value).strip() if isinstance(value, str) else value
            if field_name and val_str:
                custom_fields[field_name] = val_str

    return custom_fields
