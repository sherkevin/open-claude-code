"""Read a bounded field contract from an authorized connector's exact describe response."""
import re

_DATASET = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}\Z")
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_UNSAFE_NAMES = {"__proto__", "constructor", "prototype"}
_FIELD_TYPES = frozenset({
    "string", "text", "integer", "int", "long", "bigint", "number", "decimal", "float",
    "double", "boolean", "bool", "date", "datetime", "time",
})
_FILTERS = frozenset({
    "eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "is_null", "not_null",
    "contains", "between", "starts_with", "ends_with",
})
_AGGREGATES = frozenset({"count", "count_distinct", "sum", "avg", "min", "max"})
_MAX_DISPLAY_FIELDS = 64


def exact_dataset_description(arguments, result):
    """Find the unique dataset item for a single exact describe request."""
    if not isinstance(arguments, dict) or set(arguments) != {"code"} or not isinstance(arguments["code"], str):
        return None
    payload = result.get("structuredContent") if isinstance(result, dict) else None
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return None
    selected = [
        item for item in items
        if isinstance(item, dict) and item.get("code") == arguments["code"] and item.get("kind") == "dataset"
    ]
    if len(selected) == 1 and isinstance(selected[0].get("fields"), list):
        return selected[0]
    return None


def _operations(value, supported):
    if not isinstance(value, list) or len(value) > len(supported):
        return None
    if not all(isinstance(item, str) and item in supported for item in value):
        return None
    return list(dict.fromkeys(value))


def _field_definition(field):
    if not isinstance(field, dict):
        return None
    name = field.get("name")
    if not isinstance(name, str) or not _FIELD.fullmatch(name) or name in _UNSAFE_NAMES:
        return None
    definition = {"name": name}
    field_type = field.get("type")
    if isinstance(field_type, str) and field_type in _FIELD_TYPES:
        definition["type"] = field_type
    for flag in ("select", "sort", "group"):
        if type(field.get(flag)) is bool:
            definition[flag] = field[flag]
    for key, supported in (("filter", _FILTERS), ("aggregate", _AGGREGATES)):
        operations = _operations(field.get(key), supported)
        if operations is not None:
            definition[key] = operations
    return definition


def public_dataset_description(arguments, result):
    """Keep declared metadata only. Field values and arbitrary text do not leave this path."""
    item = exact_dataset_description(arguments, result)
    if item is None or not _DATASET.fullmatch(arguments["code"]) or type(item.get("query_available")) is not bool:
        return None
    fields = []
    seen = set()
    for field in item["fields"]:
        definition = _field_definition(field)
        if definition is None:
            continue
        name = definition["name"]
        if name in seen:
            return None
        seen.add(name)
        if len(fields) < _MAX_DISPLAY_FIELDS:
            fields.append(definition)
    if not fields:
        return None
    return {
        "schema_version": 1,
        "dataset": arguments["code"],
        "query_available": item["query_available"],
        "field_count": len(item["fields"]),
        "fields": fields,
    }
