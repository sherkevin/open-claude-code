"""Validate an original MCP detail page before it is given to the host's workbook writer."""
from decimal import Decimal
import json
import math
import re

from .security import AppError, SENSITIVE


def invalid():
    return AppError(422, "MCP_EXPORT_PAGE_INVALID", "ERP 导出分页回执不完整、互相冲突或含受保护内容，本次未生成文件")


def strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise invalid()
        result[key] = value
    return result


def finite_constant(_):
    raise invalid()


def same_json(left, right):
    if type(left) is dict and type(right) is dict:
        return left.keys() == right.keys() and all(same_json(v, right[k]) for k, v in left.items())
    if type(left) is list and type(right) is list:
        return len(left) == len(right) and all(same_json(x, y) for x, y in zip(left, right))
    if type(left) in (int, float, Decimal) and type(right) in (int, float, Decimal):
        return Decimal(str(left)) == Decimal(str(right))
    return type(left) is type(right) and left == right


def protected_name(name):
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
    return (name == "__oc_capability_ticket" or SENSITIVE.search(snake)
            or re.search(r"private[_-]?key|密码|口令|密钥|令牌|访问凭据", name, re.I))


def check_private(value, credentials):
    if isinstance(value, dict):
        for key, item in value.items():
            if protected_name(key):
                raise invalid()
            check_private(key, credentials)
            check_private(item, credentials)
    elif isinstance(value, list):
        for item in value:
            check_private(item, credentials)
    elif isinstance(value, str):
        if any(token in value for token in credentials):
            raise invalid()
        # Inspect embedded JSON for protected fields or escaped credentials. Never
        # replace a string cell with the parsed value or reserialize its spelling.
        text = value.lstrip()
        if text.startswith(("{", "[", '"')):
            try:
                nested = json.loads(value, object_pairs_hook=strict_object)
            except (TypeError, ValueError):
                return
            check_private(nested, credentials)


def check_provenance(value):
    if not isinstance(value, dict):
        return
    if (any(value.get(k, False) is not False for k in
            ("synthetic", "isSynthetic", "is_synthetic", "truncated", "isTruncated", "is_truncated"))
            or value.get("complete", True) is False
            or value.get("isError") or value.get("is_error")):
        raise invalid()
    for key in ("meta", "_meta", "metadata", "provenance"):
        if key in value:
            check_provenance(value[key])


def business_numbers(value):
    if isinstance(value, dict):
        return {k: business_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [business_numbers(v) for v in value]
    if isinstance(value, Decimal):
        number = float(value)
        if not math.isfinite(number):
            raise invalid()
        return number if Decimal(str(number)) == value else str(value)
    return value


def confirmed_export_page(body, *connection_credentials):
    """Accept one complete JSON object, optionally mirrored by equivalent text blocks."""
    try:
        credentials = tuple(x for x in connection_credentials if isinstance(x, str) and x)
        check_provenance(body)
        check_private(body, credentials)
        original = body.get("structuredContent")
        if original is not None and type(original) is not dict:
            raise invalid()
        for block in body.get("content", []):
            check_provenance(block)
            if block.get("type") != "text" or type(block.get("text")) is not str:
                raise invalid()
            decoded = json.loads(block["text"], object_pairs_hook=strict_object,
                                 parse_constant=finite_constant, parse_float=Decimal)
            if type(decoded) is not dict or original is not None and not same_json(original, decoded):
                raise invalid()
            if original is None:
                original = decoded
        if original is None:
            raise invalid()
        check_provenance(original)
        check_private(original, credentials)
        for col in original.get("columns", []):
            if not isinstance(col, dict):
                raise invalid()
            for key in ("name", "label"):
                if isinstance(col.get(key), str) and protected_name(col[key]):
                    raise invalid()
        return {"structuredContent": business_numbers(original), "content": []}
    except (ValueError, TypeError, ArithmeticError, RecursionError, UnicodeError):
        raise invalid() from None
