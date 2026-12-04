"""Harness business tools using the existing official Python MCP transport.

Only the trusted host holds routes and credentials. Model-facing definitions
describe their source and original tool names, while dispatch uses bounded
aliases and approval and evidence retain the canonical tool name.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from decimal import Decimal, InvalidOperation

import anyio
import httpx
from jsonschema import Draft202012Validator
from jsonschema.validators import validator_for
from pydantic import ValidationError
from referencing import Registry
from referencing.exceptions import NoSuchResource

from .db import dump
from .security import AppError, redact, validate_mcp_url

MAX_ARGUMENT_BYTES = 512_000
MAX_RESPONSE_BYTES = 1_000_000
# A transport limit is not a model-input budget. This counts UTF-8 bytes,
# never provider tokens, and refuses the whole result instead of truncating it.
MAX_MODEL_RESULT_BYTES = 32_000
MAX_SCHEMA_BYTES = 128_000
MCP_TIMEOUT_SECONDS = 60
# Only upstream codes verified against real evidence may cross the trust
# boundary. Adding a code requires captured, reviewed protocol evidence, not a
# model or remote message claiming it is safe.
# The additional two codes were captured in the exact native MCP result
# JSON on 2026-12-01, bound to hwmcp__query call/result pairs. Never expose
# the remote message body or accept arbitrary codes.
KNOWN_UPSTREAM_TOOL_ERROR_CODES = frozenset({
    "QUERY_EXECUTION_FAILED", "QUERY_NOT_SUPPORTED", "EXECUTION_FAILED",
})
# A correlation ID is echoed only when it is exactly a canonical UUID. This is
# the same bounded shape the connector's local diagnostic already validates.
UPSTREAM_REQUEST_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE | re.ASCII,
)
MAX_UPSTREAM_ERROR_DETAIL_BYTES = 16 * 1024
_ANYIO_STREAM_ERRORS = tuple(
    cls for cls in (
        getattr(anyio, "BrokenResourceError", None),
        getattr(anyio, "ClosedResourceError", None),
        getattr(anyio, "EndOfStream", None),
    ) if isinstance(cls, type)
)
_transport_logging = ContextVar("harness_mcp_transport_logging", default=False)


class TransportLogFilter(logging.Filter):
    def filter(self, record):
        if _transport_logging.get():
            # Upstream logs can embed untrusted protocol bodies, response
            # headers and exception input before result sanitization runs.
            record.msg = "MCP transport diagnostic withheld; see sanitized host tool result"
            record.args = ()
            record.exc_info = record.exc_text = record.stack_info = None
        return True


_transport_log_filter = TransportLogFilter()


@contextmanager
def transport_logs():
    # Filters are installed once per logger; the context flag is inherited by
    # this call's AnyIO children, never by unrelated concurrent requests.
    names = {"client", "mcp.client.streamable_http", "mcp.shared.tool_name_validation", "httpx",
             "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy", "httpcore.socks"}
    names.update(name for name in tuple(logging.Logger.manager.loggerDict)
                 if name.startswith(("mcp.", "httpcore.")))
    for name in names:
        logging.getLogger(name).addFilter(_transport_log_filter)
    token = _transport_logging.set(True)
    try:
        yield
    finally:
        _transport_logging.reset(token)


def external_tool_name(canonical):
    return "external_" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def include_structured_text(body):
    """Expose structured-only MCP results without repeating an existing copy.

    Harness renders content blocks, not structuredContent. Keep all distinct
    blocks and the structured payload for provenance; identical complete JSON
    copies appear once. Append text only if no block contains that whole value.
    This is exact representation de-duplication, not summarization or row merging.
    """
    structured = body.get("structuredContent")
    if not isinstance(structured, dict):
        return body
    def invalid_constant(_):
        raise ValueError("non-finite JSON value")

    def signature(text):
        parsed = json.loads(text, object_pairs_hook=unique_object,
                            parse_int=Decimal, parse_float=Decimal,
                            parse_constant=invalid_constant)

        def typed(value):
            if isinstance(value, dict):
                return ("object", tuple((key, typed(item)) for key, item in sorted(value.items())))
            if isinstance(value, list):
                return ("array", tuple(typed(item) for item in value))
            return (type(value).__name__, value)
        return typed(parsed)

    canonical = signature(encoded(structured))
    content, found = [], False
    for block in body.get("content", []):
        if block.get("type") != "text" or not isinstance(block.get("text"), str):
            content.append(block)
            continue
        try:
            # Decimal comparison avoids rounding text to the same float;
            # typed signatures also keep True distinct from the number 1.
            if signature(block["text"]) == canonical:
                if not found:
                    content.append(block)
                found = True
                continue
        except (ValueError, TypeError, RecursionError, InvalidOperation):
            pass
        content.append(block)
    if not found:
        content.append({"type": "text", "text": dump(structured)})
    return {**body, "content": content}


def enforce_model_result_budget(body):
    """Reject excessive model-visible results without modifying any rows.

    The same complete structured payload stays available for evidence and UI.
    Only explicit tabular containers get row/column limits; arbitrary prose is
    bounded by bytes and is never parsed as a business table.
    """
    from .business_results import MAX_COLUMNS, MAX_ROWS, table_payload
    content = body.get("content", [])
    if not isinstance(content, list) or any(not isinstance(item, dict)
            or item.get("type") != "text" or not isinstance(item.get("text"), str)
            for item in content):
        raise AppError(422, "MCP_RESULT_UNSUPPORTED", "业务工具返回了尚未验收的非文本内容")
    structured = body.get("structuredContent", body.get("structured_content"))
    pair = table_payload(structured)
    if pair is not None:
        payload, rows = pair
        columns = payload.get("columns")
        row_width = max((len(row) for row in rows if isinstance(row, dict)), default=0)
        if len(rows) > MAX_ROWS or row_width > MAX_COLUMNS or isinstance(columns, list) and len(columns) > MAX_COLUMNS:
            raise AppError(422, "MCP_RESULT_TOO_LARGE", "业务结果超过 200 行或 24 列上限，未送入模型；本次未取得可用结果，匹配记录、完整性与原因均未核实。请使用过滤、后台聚合或分页后重试，不能据截取样本计算全量。")
    try:
        size = len("\n".join(item["text"] for item in content).encode("utf-8"))
        structured_size = len(encoded(structured).encode("utf-8")) if structured is not None else 0
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise AppError(422, "MCP_RESULT_INVALID", "业务结果不是可核验的有限 JSON 数据") from None
    if max(size, structured_size) > MAX_MODEL_RESULT_BYTES:
        raise AppError(422, "MCP_RESULT_TOO_LARGE", "业务结果超过 32000 字节入模上限，未送入模型；本次未取得可用结果，匹配记录、完整性与原因均未核实。请缩小字段和时间范围，或在业务系统先聚合后重试。未自动截断或计算全量。")
    return size


def sdk_business_result(response, credential=None):
    """Normalize known SDK MCP output shapes for a pre-model replacement.

    Raw text is not parsed into business rows. The SDK can expose either an
    MCP envelope, content blocks, or plain text; unknown shapes fail closed.
    """
    if isinstance(response, dict):
        if "content" in response or "structuredContent" in response or "structured_content" in response:
            body = {**response, "content": response.get("content", [])}
            if "structuredContent" not in body and isinstance(body.get("structured_content"), dict):
                body["structuredContent"] = body.pop("structured_content")
        else:
            body = {"content": [{"type": "text", "text": encoded(response)}]}
    elif isinstance(response, list):
        body = {"content": response}
    elif isinstance(response, str):
        body = {"content": [{"type": "text", "text": response}]}
    else:
        raise AppError(422, "MCP_RESULT_UNSUPPORTED", "业务工具回包格式未核验，未作为业务结果使用")
    body = include_structured_text(body)
    body = clean_mcp_value(body, credential)
    enforce_model_result_budget(body)
    return body


def contains_credential(value, credential):
    if isinstance(value, str):
        if credential in value:
            return True
        try:
            parsed = json.loads(value)
        except (ValueError, RecursionError):
            return False
        return isinstance(parsed, (dict, list, str)) and parsed != value and contains_credential(parsed, credential)
    if isinstance(value, dict):
        return any(contains_credential(key, credential) or contains_credential(child, credential)
                   for key, child in value.items())
    if isinstance(value, list):
        return any(contains_credential(child, credential) for child in value)
    return False


def clean_mcp_value(value, credential=None):
    """Scrub known transport credentials before evidence or model projection."""
    if isinstance(value, str):
        if credential:
            value = value.replace(f"Bearer {credential}", "[redacted]").replace(credential, "[redacted]")
        try:
            parsed = json.loads(value)
        except (ValueError, RecursionError):
            return value
        return dump(clean_mcp_value(parsed, credential)) if isinstance(parsed, (dict, list, str)) and parsed != value else value
    if isinstance(value, dict):
        return redact({clean_mcp_value(str(key), credential): clean_mcp_value(child, credential) for key, child in value.items()}, truncate=False)
    if isinstance(value, list):
        return [clean_mcp_value(child, credential) for child in value]
    return value


def _bounded_error_object(value):
    """Parse one bounded candidate; never retain unknown remote fields."""
    if isinstance(value, str):
        try:
            if len(value.encode("utf-8")) > MAX_UPSTREAM_ERROR_DETAIL_BYTES:
                return None
        except UnicodeError:
            return None
        try:
            value = json.loads(value, object_pairs_hook=unique_object)
        except (ValueError, RecursionError):
            return None
    if not isinstance(value, dict):
        return None
    try:
        if len(encoded(value).encode("utf-8")) > MAX_UPSTREAM_ERROR_DETAIL_BYTES:
            return None
    except (ValueError, TypeError, RecursionError, UnicodeError):
        return None
    return value


def known_upstream_tool_error(result):
    """Return (code, request_id) only for an allowlisted, validated shape.

    MCP transports report tool failures inside a successful JSON-RPC result
    (``isError=true``). The remote text is business data and must not be
    projected to the model, evidence, or logs. Only a fixed code verified in
    real evidence and a canonical UUID correlation ID may cross this boundary.
    """
    candidates = []
    structured = getattr(result, "structuredContent", None)
    if structured is None:
        structured = getattr(result, "structured_content", None)
    if structured is not None:
        candidates.append(structured)
    content = getattr(result, "content", None)
    if isinstance(content, (list, tuple)):
        for item in content:
            text = item.get("text") if isinstance(item, dict) else getattr(item, "text", None)
            candidates.append(text)
    agreed = None
    for candidate in candidates:
        if isinstance(candidate, str) and not candidate.lstrip().startswith("{"):
            continue
        payload = _bounded_error_object(candidate)
        if payload is None:
            return None, None
        if "code" not in payload and "request_id" not in payload:
            continue
        code = payload.get("code")
        if not isinstance(code, str) or code not in KNOWN_UPSTREAM_TOOL_ERROR_CODES:
            return None, None
        request_id = payload.get("request_id")
        verified = isinstance(request_id, str) and UPSTREAM_REQUEST_ID.fullmatch(request_id)
        current = (code, request_id if verified else None)
        if agreed is not None and current != agreed:
            return None, None
        agreed = current
    return agreed or (None, None)


class MCPUpstreamToolError(AppError):
    """Host-authored failure with only allowlisted, credential-checked facts.

    Its public message is constructed from fixed text, never from a remote
    error body. SDK callbacks must not treat arbitrary AppError text as this
    typed receipt.
    """
    def __init__(self, code, request_id):
        self.upstream_code = code if isinstance(code, str) and code in KNOWN_UPSTREAM_TOOL_ERROR_CODES else None
        self.upstream_request_id = (request_id if self.upstream_code and isinstance(request_id, str)
                                    and UPSTREAM_REQUEST_ID.fullmatch(request_id) else None)
        super().__init__(502, "HARNESS_MCP_TOOL_ERROR", self.public_message())

    def public_receipt(self):
        """Structured equivalent of the already-validated error facts for result cards."""
        if not self.upstream_code:
            return {}
        receipt = {"code": self.upstream_code}
        if self.upstream_request_id:
            receipt["request_id"] = self.upstream_request_id
        return {"upstream_error": receipt}

    def public_message(self):
        code, request_id = self.upstream_code, self.upstream_request_id
        detail = f"错误码 {code}" if code else "isError=true"
        if request_id:
            detail += f"，请求号 {request_id}"
        message = (f"上游业务工具明确报告执行失败（{detail}）；本次未取得可用业务结果，"
                   "外部操作不会自动重试。该状态由上游 MCP 工具返回，不等同于开物登录、"
                   "MCP 网络连接或业务数据库账号的结论。")
        if request_id:
            message += "可按请求号核对上游 MCP 及业务服务日志。"
        return message


def tool_result_failure(result, *credentials):
    """Translate an explicit remote tool failure into a bounded public error."""
    code, request_id = known_upstream_tool_error(result)
    for secret in credentials:
        if not isinstance(secret, str) or not secret:
            continue
        secret = secret.casefold()
        if code and (secret in code.casefold() or code.casefold() in secret):
            code = request_id = None
        if request_id and (secret in request_id.casefold() or request_id.casefold() in secret):
            request_id = None
    return MCPUpstreamToolError(code, request_id)


def _is_mcp_error(exc):
    try:
        from mcp.shared.exceptions import McpError
    except ImportError:
        return False
    return isinstance(exc, McpError)


def _local_timeout(exc):
    # The Python SDK wraps its local deadline in McpError(408) inside an
    # except TimeoutError block. A remote JSON-RPC code alone has no such cause.
    timeout_types = (TimeoutError, httpx.TimeoutException)
    if isinstance(exc, timeout_types):
        return True
    if not _is_mcp_error(exc) or exc.error.code != httpx.codes.REQUEST_TIMEOUT:
        return False
    cause = exc.__cause__
    if cause is None and not exc.__suppress_context__:
        cause = exc.__context__
    return isinstance(cause, timeout_types)



def _http_status(exc):
    # Only a real HTTP response object is evidence of an HTTP status.
    # McpError.error.message can be entirely controlled by a remote JSON-RPC
    # peer, so never infer authentication or transport status from that text.
    if isinstance(exc, httpx.HTTPStatusError) and exc.request.method == "POST":
        status = exc.response.status_code
        if type(status) is int and 100 <= status <= 599:
            return status
    return None


def classify_mcp_failure(exc):
    """Map only determinable transport/protocol evidence to fixed public codes.

    Never copy exception text: it can contain a URL, credential, remote body,
    or business record. HTTP 401/403 describes MCP authentication, not a SQL
    Server login result, so it must not be presented as a database diagnosis.
    """
    status = _http_status(exc)
    if status in (401, 403):
        return AppError(
            502, "HARNESS_MCP_AUTH_REJECTED",
            f"上游 MCP 服务拒绝认证（HTTP {status}）。这只表示 MCP 接入认证或授权未通过，"
            "不能据此判断业务数据库 SQL 登录失败或业务账号状态；本次未取得业务结果，未自动重试。",
        )
    if status is not None:
        if 300 <= status <= 399:
            return AppError(
                502, "HARNESS_MCP_PROTOCOL_ERROR",
                "上游 MCP 返回了不允许的重定向，未继续请求，未取得业务结果；本次未自动重试。",
            )
        return AppError(
            502, "HARNESS_MCP_HTTP_ERROR",
            f"上游 MCP 服务返回 HTTP {status}，未取得业务结果；本次未自动重试。",
        )
    if _local_timeout(exc):
        return AppError(
            504, "HARNESS_MCP_TIMEOUT",
            "业务工具调用超时，未取得可核验结果；上游可能仍在执行，本平台未自动重试，"
            "请核对业务状态后再决定是否重发。",
        )
    if _is_mcp_error(exc):
        return AppError(
            502, "HARNESS_MCP_PROTOCOL_ERROR",
            "MCP 会话报告请求失败，未取得业务结果；现有回执不足以判定底层原因，本次未自动重试。",
        )
    if isinstance(exc, (
            httpx.ProtocolError, httpx.DecodingError, json.JSONDecodeError, ValidationError,
            UnicodeError, RecursionError)):
        return AppError(
            502, "HARNESS_MCP_PROTOCOL_ERROR",
            "上游 MCP 的协议或结果格式未通过校验，未取得可用业务结果；本次未自动重试。",
        )
    if isinstance(exc, (httpx.TransportError, OSError, *_ANYIO_STREAM_ERRORS)):
        return AppError(
            502, "HARNESS_MCP_NETWORK_UNAVAILABLE",
            "无法连接上游 MCP 服务或连接中断，未取得业务结果；本次未自动重试。"
            "请检查连接器、内网中继和网络状态。",
        )
    return AppError(
        502, "HARNESS_MCP_TOOL_FAILED",
        "业务工具未完成，外部操作不会自动重试；请核对业务状态后再决定是否重发",
    )


def offline_resource(uri):
    raise NoSuchResource(ref=uri)


def schema_validator(schema):
    try:
        if type(schema) is not dict or schema.get("type") != "object" or len(encoded(schema).encode()) > MAX_SCHEMA_BYTES:
            raise ValueError()
        pending = [(schema, 0)]
        while pending:
            value, depth = pending.pop()
            if depth > 64:
                raise ValueError()
            if isinstance(value, dict):
                if "$id" in value or any(key in value and (not isinstance(value[key], str) or not value[key].startswith("#"))
                                         for key in ("$ref", "$dynamicRef", "$recursiveRef")):
                    raise ValueError()
                pending.extend((child, depth + 1) for child in value.values())
            elif isinstance(value, list):
                pending.extend((child, depth + 1) for child in value)
        cls = validator_for(schema, default=Draft202012Validator)
        # Unknown dialects must not silently receive another draft's semantics.
        if "$schema" in schema and schema["$schema"].rstrip("#") != cls.META_SCHEMA["$id"].rstrip("#"):
            raise ValueError()
        cls.check_schema(schema)
        return cls(schema, registry=Registry(retrieve=offline_resource))
    except Exception:
        raise AppError(422, "HARNESS_MCP_SCHEMA_UNSUPPORTED", "业务工具参数定义无效或包含不支持的外部引用") from None


class MCPTransportEvidence:
    """One call's locally observed failure; never store remote content.

    The SDK runs transport tasks in a task group and may surface a timeout or
    wrapper exception instead of the original response guard exception.
    Retain a bounded host classification before that information is lost.
    Successful protocol steps reset the receipt; a cleanup DELETE cannot
    replace evidence from the actual request.
    """
    def __init__(self):
        self.failure = None

    def reset(self):
        self.failure = None

    def record(self, failure):
        if self.failure is None:
            self.failure = failure


class BoundedStream(httpx.AsyncByteStream):
    def __init__(self, stream, evidence=None):
        self.stream = stream
        self.evidence = evidence

    async def __aiter__(self):
        size = 0
        async for chunk in self.stream:
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                if self.evidence is not None:
                    self.evidence.record(AppError(502, "HARNESS_MCP_RESPONSE_TOO_LARGE",
                        "上游 MCP 回包超过传输上限，未作为业务结果使用；本次未自动重试。"))
                raise httpx.DecodingError("MCP response exceeded the host limit")
            yield chunk

    async def aclose(self):
        await self.stream.aclose()


async def bound_response(response, evidence=None):
    # The official MCP transport can follow same-origin redirects itself even
    # when httpx.follow_redirects is false. Reject before it can replay a POST.
    # Only the RPC POST carries the request. Background GET and cleanup
    # DELETE still obey the same transport guards but cannot set its evidence.
    receipt = evidence if response.request.method == "POST" else None
    if response.is_redirect:
        error = httpx.HTTPStatusError("MCP redirects are not supported", request=response.request, response=response)
        if receipt is not None:
            receipt.record(classify_mcp_failure(error))
        await response.aclose()
        raise error
    if response.headers.get("Content-Encoding", "identity").lower().strip() != "identity":
        error = httpx.DecodingError("Compressed MCP responses are not supported")
        if receipt is not None:
            receipt.record(classify_mcp_failure(error))
        await response.aclose()
        raise error
    # The SDK's optional GET stream can legitimately return 405; only a
    # rejected POST is an HTTP failure receipt for a request step. Do not
    # change the SDK's handling, follow redirects, or replay an operation.
    if receipt is not None and response.is_error:
        receipt.record(classify_mcp_failure(httpx.HTTPStatusError(
            "MCP request HTTP failure", request=response.request, response=response)))
    response.stream = BoundedStream(response.stream, receipt)


class MCPBusinessTool:
    def __init__(self, runtime, connection, definition, argument_constraint=None):
        self.runtime = runtime
        self.connection_id = connection["id"]
        self.server_tool = definition["name"]
        self.canonical_name = f"mcp__c{self.connection_id}__{self.server_tool}"
        self.name = external_tool_name(self.canonical_name)
        self.stored_definition = encoded(definition)
        self.input_schema = definition["inputSchema"]
        self.constrained = argument_constraint is not None
        self.validator = schema_validator(self.input_schema)
        from .tool_constraint_context import constrained_input_schema
        self.model_input_schema = constrained_input_schema(self.input_schema, argument_constraint)
        self.route = dict(runtime.config["mcp_servers"][f"c{self.connection_id}"])
        self.oauth = connection.get("auth_type") == "oauth"
        self.credential = runtime.service.secrets.decrypt(connection.get("secret"))
        # Schema constants/defaults must not smuggle a transport credential to
        # Node or the model. Descriptions may be safely scrubbed as plain text.
        if self.credential and contains_credential(self.input_schema, self.credential):
            raise AppError(422, "HARNESS_MCP_SCHEMA_UNSUPPORTED", "业务工具定义包含连接凭据，请修正连接后重新测试")
        connection_name = " ".join(self.clean(connection.get("name") or "").split())
        connection_name = re.sub(r"https?://\S+", "[redacted]", connection_name, flags=re.IGNORECASE)[:100] or "业务连接"
        label = f"MCP 服务 {dump(connection_name)} 的工具 {dump(self.clean(self.server_tool))}。"
        description = self.clean(definition.get("description") or "已授权业务工具")
        self.description = f"{label}\n{description}"[:4000]

    def clean(self, value):
        return clean_mcp_value(value, self.credential)

    def definition(self):
        return {"name": self.name, "description": self.description, "input_schema": self.model_input_schema}

    def arguments(self, value):
        try:
            if type(value) is not dict or len(encoded(value).encode()) > MAX_ARGUMENT_BYTES:
                raise ValueError()
            self.validator.validate(value)
        except Exception:
            raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "业务工具参数不符合连接声明的格式") from None
        return value

    def current(self):
        runtime, service = self.runtime, self.runtime.service
        conversation = service.require("conversations", runtime.conversation_id)
        user = service.require("users", conversation["user_id"])
        row = service.require_resource("connections", self.connection_id, user)
        definitions = json.loads(row["tools"])
        matching = [item for item in definitions if item.get("name") == self.server_tool]
        if (not row["enabled"] or row["status"] != "connected" or len(matching) != 1
                or encoded(matching[0]) != self.stored_definition):
            raise AppError(409, "HARNESS_MCP_CONFIG_CHANGED", "业务工具定义或连接状态已变化，请重新测试连接并发送任务")
        validate_mcp_url(self.route["url"], service.settings.mcp_hosts)
        return row

    async def invoke(self, arguments, recheck, *, observe_raw_scalar=None, project_export_page=None):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        self.runtime.service.policy.require_tool(self.canonical_name)
        row = self.current()
        recheck()
        transport_evidence = MCPTransportEvidence()
        tool_failure = None
        # A transport failure after the request leaves cannot prove the remote
        # side skipped its side effect; the same error also covers a committed
        # write whose reply was lost.
        may_have_applied = False

        async def response_hook(response):
            await bound_response(response, transport_evidence)

        try:
            with transport_logs(), anyio.fail_after(MCP_TIMEOUT_SECONDS):
                headers = {**self.route.get("headers", {}), "Accept-Encoding": "identity"}
                credential = self.credential
                if self.oauth:
                    credential = await self.runtime.service.mcp_oauth.access_token(row)
                    headers["Authorization"] = f"Bearer {credential}"
                    self.current()
                    recheck()
                async with httpx.AsyncClient(headers=headers, timeout=httpx.Timeout(MCP_TIMEOUT_SECONDS, connect=10),
                        follow_redirects=False, max_redirects=0, trust_env=False, event_hooks={"response": [response_hook]}) as http:
                    async with streamable_http_client(self.route["url"], http_client=http) as streams:
                        async with ClientSession(streams[0], streams[1]) as session:
                            await session.initialize()
                            matches, cursor, listed = [], None, 0
                            for _ in range(20):
                                transport_evidence.reset()
                                response = await session.list_tools(cursor=cursor)
                                listed += len(response.tools)
                                matches.extend(tool for tool in response.tools if tool.name == self.server_tool)
                                cursor = response.nextCursor
                                if not cursor:
                                    break
                            try:
                                if cursor or len(matches) > 1:
                                    raise AppError(409, "HARNESS_MCP_SCHEMA_CHANGED", "无法唯一核实已批准工具的远端定义，请重新测试连接并发送任务")
                                if not matches:
                                    raise AppError(409, "HARNESS_MCP_SCHEMA_CHANGED", "远端工具目录中未找到已批准的工具，请重新测试连接并发送任务")
                                if encoded(matches[0].inputSchema) != encoded(self.input_schema):
                                    message = "业务工具的远端参数定义已变化，请重新测试连接并发送任务"
                                    if listed <= 1000 and not self.constrained:
                                        try:
                                            recheck()
                                            self.current()
                                            if await self.runtime.service.mcp_availability.remember_schema(
                                                    row, matches[0], credential, self.runtime.current_run):
                                                message = "业务工具的参数定义已更新，本次未执行。请重新发送任务并按提示确认。"
                                        except Exception:
                                            # A cache failure must not hide the original refusal or expose remote data.
                                            pass
                                    raise AppError(409, "HARNESS_MCP_SCHEMA_CHANGED", message)
                                confirmation = getattr(recheck, "definition_digest", None)
                                if confirmation:
                                    from .read_only_tools import require_eligible
                                    if require_eligible(matches[0]) != confirmation:
                                        raise AppError(409, "READ_ONLY_CONFIRMATION_STALE", "远端工具定义已变化，请重新测试连接并确认只读用途")
                                self.current()
                                # Network initialization is an await boundary: an
                                # old approval cannot survive revocation during it.
                                recheck()
                            except AppError as failure:
                                # Only host checks run in this block. Preserve their actual
                                # rejection before the SDK task groups wrap it on exit.
                                transport_evidence.record(failure)
                                raise
                            transport_evidence.reset()
                            # The POST may reach the server even when the
                            # response, timeout or teardown error is all we see.
                            may_have_applied = True
                            try:
                                result = await session.call_tool(self.server_tool, arguments=arguments,
                                    read_timeout_seconds=timedelta(seconds=MCP_TIMEOUT_SECONDS))
                            except Exception as exc:
                                # Capture typed RPC evidence before the SDK task-group
                                # exits and potentially wraps the original exception.
                                transport_evidence.record(classify_mcp_failure(exc))
                                raise
                            if result.isError:
                                # Capture the explicit reply before the SDK or transport can fail on exit.
                                tool_failure = tool_result_failure(result, self.credential, credential)
            if tool_failure is not None:
                raise tool_failure
            try:
                body = result.model_dump(mode="json", exclude_none=True)
                if len(encoded(body).encode()) > MAX_RESPONSE_BYTES:
                    raise AppError(502, "HARNESS_MCP_RESPONSE_TOO_LARGE",
                        "上游 MCP 回包超过传输上限，未作为业务结果使用；本次未自动重试。")
                if any(item.get("type") != "text" for item in body.get("content", [])):
                    raise AppError(422, "HARNESS_MCP_RESULT_UNSUPPORTED", "此业务工具返回了尚未验收的非文本内容")
                if project_export_page is not None:
                    from .export_response import confirmed_export_page
                    recheck()
                    page = confirmed_export_page(body, self.credential, credential)
                    receipt = project_export_page(page)
                    enforce_model_result_budget(receipt)
                    return receipt
                if observe_raw_scalar is not None:
                    observe_raw_scalar(body)
                body = include_structured_text(body)
                # Decide equivalence before clean() normalizes JSON text, so a
                # duplicate-key/precision ambiguity cannot become false equality.
                body = self.clean(clean_mcp_value(body, credential)) if self.oauth else self.clean(body)
                if len(encoded(body).encode()) > MAX_RESPONSE_BYTES:
                    raise AppError(502, "HARNESS_MCP_RESPONSE_TOO_LARGE",
                        "上游 MCP 回包超过传输上限，未作为业务结果使用；本次未自动重试。")
                enforce_model_result_budget(body)
                return body
            except AppError:
                raise
            except (ValueError, TypeError, RecursionError, UnicodeError, InvalidOperation):
                raise AppError(422, "MCP_RESULT_INVALID", "业务工具回包不是可核验的有限 JSON 数据，未作为业务结果使用") from None
        except asyncio.CancelledError:
            raise
        except AppError as exc:
            exc.may_have_applied = may_have_applied
            raise
        except Exception as exc:
            # Never persist arbitrary remote exceptions, headers, URLs or bodies.
            failure = tool_failure or transport_evidence.failure or classify_mcp_failure(exc)
            failure.may_have_applied = may_have_applied
            raise failure from None


def build_mcp_tools(runtime):
    service = runtime.service
    # Trial deployments never mount business MCP servers or even read their
    # connection credentials. Execution is checked again by the bridge and by
    # MCPBusinessTool.invoke for callers that construct the registry directly.
    if getattr(service, "policy", None) is not None and service.policy.is_trial:
        return {}
    from .tool_constraint_context import request_constraint_rules
    # Both execution paths cap the combined added policy, not just each tool.
    request_constraint_rules(runtime)
    tools = {}
    user = service.require("users", service.require("conversations", runtime.conversation_id)["user_id"])
    for binding in runtime.config.get("assistant_snapshot", {}).get("connections", []):
        if not binding["allowed_tools"]:
            continue
        connection = service.require_resource("connections", binding["connection_id"], user)
        if not connection["enabled"] or f"c{connection['id']}" not in runtime.config.get("mcp_servers", {}):
            continue
        if connection["status"] != "connected":
            continue
        definitions = json.loads(connection["tools"])
        if binding.get("argument_constraints"):
            from .tool_constraints import validate_definitions
            validate_definitions(binding, connection, service.secrets.decrypt(connection.get("secret")))
        for name in binding["allowed_tools"]:
            matching = [item for item in definitions if item.get("name") == name]
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name) or len(matching) != 1:
                # A removed grant is unavailable until the operator updates
                # the assistant. Other business and workspace tools can run.
                continue
            tool = MCPBusinessTool(runtime, connection, matching[0], binding.get("argument_constraints", {}).get(name))
            if tool.name in tools:
                raise AppError(409, "HARNESS_MCP_TOOL_UNAVAILABLE", "业务工具定义重复，请重新配置助手")
            tools[tool.name] = tool
    return tools
