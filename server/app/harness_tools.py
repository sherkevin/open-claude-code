"""Trusted, run-bound tool execution for the isolated Harness process.

The child proposes operations; only this host executes business handlers. Native
Harness tools and model-supplied identity fields never grant authority.
"""
from __future__ import annotations

import asyncio
import json
import re
import subprocess
import threading
import time

from .db import offload_write, uid
from .aging_currency import DENIED as CURRENCY_DENIED, INVALID_RECEIPT, reported_amount
from .dataset_description import public_dataset_description
from .paged_counts import PagedCounts
from .business_results import count_presentation_receipt, presentation_receipt, count_absence_presentation
from .external_capabilities import CAPABILITY_TOOL_SHORT_NAMES, record_approval_receipt
from .harness_bridge import _arguments as knowledge_arguments
from .harness_memory import HarnessMemoryTools, MEMORY_NAMES
from . import harness_schedule, manual_search, private_detail_export, private_display_option, private_metric_batch
from .mcp_tools import MCPUpstreamToolError, build_mcp_tools, enforce_model_result_budget
from .read_only_tools import require_eligible
from .runtime import result_fact_metadata
from .run_recovery import ARGUMENT_VALIDATION_STAGE, record_dispatch, require_tool_execution
from .security import AppError, public_tool_arguments
from .session_permissions import automatic_decision
from .workspace_tools import APPROVAL_ID, TOOL_CALL_ID, build_workspace_tools

OCR_PURPOSES = frozenset({"text_recognition", "rich_layout_recognition"})
IMAGE_MODES = frozenset({"text_search", "reverse_image"})
RESULT_DELIVERY_TIMEOUT_SECONDS = 1.0


def _declared_write(tool):
    """Only an explicit non-read-only declaration makes a failure ambiguous."""
    try:
        annotations = json.loads(tool.stored_definition).get("annotations") or {}
    except (AttributeError, TypeError, ValueError):
        return False
    return isinstance(annotations, dict) and (
        annotations.get("readOnlyHint") is False or annotations.get("destructiveHint") is True)


def bounded_respond(client, request_id, result):
    """Bound pinned SDK's blocking stdin write without taking its writer lock.

    The reviewed SDK has no write timeout. Killing only its owned process
    closes the pipe and releases blocked writers, including a writer holding
    the SDK lock. The watchdog never calls client.close or touches the DB.
    """
    process = getattr(client, "_proc", None)
    if not isinstance(process, subprocess.Popen):
        raise AppError(503, "HARNESS_RESULT_DELIVERY_UNAVAILABLE", "执行进程已关闭，工具结果未交付")
    state, state_lock = {"done": False, "expired": False}, threading.Lock()
    def expire():
        with state_lock:
            if state["done"]:
                return
            state["expired"] = True
            try:
                process.kill()
            except ProcessLookupError:
                pass
    timer = threading.Timer(RESULT_DELIVERY_TIMEOUT_SECONDS, expire)
    timer.daemon = True
    timer.start()
    try:
        client.respond(request_id, result)
    except Exception:
        if not state["expired"]:
            raise
    finally:
        with state_lock:
            state["done"] = True
        timer.cancel()
    if state["expired"]:
        raise AppError(504, "HARNESS_RESULT_DELIVERY_TIMEOUT", "工具结果交付超时，执行进程已终止；本次未自动重试")


class HarnessToolBridge:
    def __init__(self, runtime, parent_bridge=None):
        self.runtime = runtime
        recovery_only = runtime.config.get("recovery_only")
        self.tools = {} if recovery_only else {tool.name: tool for tool in build_workspace_tools(runtime)}
        if parent_bridge is None:
            self.inherited_names = None
            self.business_tools = {} if recovery_only else build_mcp_tools(runtime)
        else:
            self.inherited_names = parent_bridge.runtime.mounted_tools.keys() - {"delegate_tasks"}
            self.business_tools = {name: tool for name, tool in parent_bridge.business_tools.items()
                                   if name in self.inherited_names}
        self.button_lookup = private_display_option.binding(runtime, self.business_tools) if parent_bridge is None else None
        self.detail_export = private_detail_export.binding(runtime, self.business_tools) if parent_bridge is None else None
        self.metric_batch = None
        if (not recovery_only and parent_bridge is None and not runtime.config.get("subagent_child_id")
                and private_metric_batch.selected(runtime.config.get("skill_snapshots", []), (runtime.config.get("user") or {}).get("id"))
                and any(tool.server_tool == "query" for tool in self.business_tools.values())):
            self.metric_batch = private_metric_batch.MetricBatch()
        self.memory = HarnessMemoryTools(self)
        self.schedule_enabled = not recovery_only and parent_bridge is None and not runtime.config.get("subagent_child_id") and runtime.config.get("runtime_type")=="harness"
        self.calls = set()
        self.paged_counts = PagedCounts()
        self.aging_currency = None
        self.confirmed_receivable_datasets = (parent_bridge.confirmed_receivable_datasets
                                              if parent_bridge is not None else None)
        self.response_guards = {}
        self.handoff_call_events = {}

    def definitions(self):
        if self.runtime.config.get("recovery_only"):
            return []
        types = {str: "string", int: "integer", list: "array"}
        policy = self.runtime.service.policy
        workspace = [{"name": tool.name, "description": tool.description,
                 "input_schema": {"type": "object", "properties": {
                     key: {"type": types[value], **({"items": {}} if value is list else {})}
                     for key, value in tool.input_schema.items()},
                     "additionalProperties": False}}
                for tool in self.tools.values()
                if policy.tool_allowed(f"mcp__workspace__{tool.name}")]
        for definition in workspace:
            if definition["name"] == "read_bound_skill":
                definition["input_schema"]["required"] = ["skill_id"]
            if definition["name"] == "manual_search":
                schema = definition["input_schema"]
                schema["required"] = ["query"]
                # The pinned Node schema subset accepts primitive types and required keys.
                # The host validates lengths and the 1–5 result bound in manual_search.arguments.
            if definition["name"] == "delegate_tasks":
                schema = definition["input_schema"]
                schema["required"] = ["tasks"]
                tasks = schema["properties"]["tasks"]
                tasks["items"] = {"type": "string"}
        business = [tool.definition() for tool in self.business_tools.values()
                    if policy.tool_allowed(tool.canonical_name)]
        memory = [item for item in self.memory.definitions()
                  if policy.tool_allowed(f"mcp__workspace__{item['name']}")]
        definitions = workspace + business + memory
        if self.button_lookup is not None:
            definitions.append(self.button_lookup.definition())
        if self.detail_export is not None:
            definitions.append(private_detail_export.DEFINITION)
        if self.metric_batch is not None and policy.tool_allowed(private_metric_batch.CANONICAL):
            query_names = [name for name, tool in self.business_tools.items()
                           if tool.server_tool == "query" and policy.tool_allowed(tool.canonical_name)]
            if query_names:
                definitions.append(private_metric_batch.definition(query_names))
        if self.schedule_enabled:
            definitions.extend(item for item in [harness_schedule.DEFINITION,harness_schedule.EDIT_DEFINITION,*harness_schedule.READ_DEFINITIONS]
                               if policy.tool_allowed(f"mcp__workspace__{item['name']}"))
        if self.inherited_names is not None:
            definitions = [item for item in definitions if item["name"] in self.inherited_names]
        return definitions

    def active(self, run_id):
        runtime, service = self.runtime, self.runtime.service
        conversation = service.require("conversations", runtime.conversation_id)
        run = service.require("runs", run_id)
        if (runtime.interrupted or (runtime.current_run or {}).get("id") != run_id
                or conversation["active_run_id"] != run_id or conversation["archived"]
                or run["status"] != "running"
                or run["conversation_id"] != runtime.conversation_id
                or run["user_id"] != conversation["user_id"]):
            raise AppError(409, "HARNESS_RUN_INACTIVE", "此任务不再允许执行工具")
        require_tool_execution(run)
        if self.inherited_names is not None:
            runtime.recheck()

    def arguments(self, name, arguments):
        if name in self.business_tools:
            return self.business_tools[name].arguments(arguments)
        tool = self.tools[name]
        if (type(arguments) is not dict or set(arguments) - tool.input_schema.keys()
                or len(json.dumps(arguments, ensure_ascii=False)) > 512000
                or any(type(value) is not tool.input_schema[key] for key, value in arguments.items())):
            raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "工具参数无效或超出允许范围")
        if name == "manual_search":
            from .manual_search import arguments as manual_arguments
            return manual_arguments(arguments)
        if name in {"knowledge_search", "knowledge_read"}:
            return knowledge_arguments(name, arguments)
        required = {
            "ask_user": {"question"},
            "review_plan": {"plan"},
            "delegate_tasks": {"tasks"},
            "generate_xlsx": {"filename", "sheets"},
            "generate_image": {"prompt"},
            "web_search": {"query"},
            "web_read": {"url"},
            "read_bound_skill": {"skill_id"},
            "file_read": {"path"},
            "file_write": {"path", "content", "expected_revision"},
            "file_search": {"query"},
            "ocr": {"file_id"},
            # image_search mode selects which of query/file_id is required;
            # validated below instead of a static required set.
            "image_search": set(),
        }[name]
        if not required <= arguments.keys():
            raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "工具缺少必要参数")
        if name == "ocr":
            file_id = arguments.get("file_id")
            if not isinstance(file_id, str) or not file_id or len(file_id) > 128 or not file_id.isascii():
                raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "附件 ID 无效")
            purpose = arguments.get("purpose", "text_recognition")
            if purpose not in OCR_PURPOSES:
                raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "识别用途无效")
        if name == "image_search":
            mode = arguments.get("mode", "text_search")
            if mode not in IMAGE_MODES:
                raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "图片搜索模式无效")
            query = arguments.get("query", "")
            file_id = arguments.get("file_id", "")
            if not isinstance(query, str) or not isinstance(file_id, str):
                raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "图片搜索参数无效")
            if mode == "text_search":
                if not query.strip() or len(query) > 400 or file_id:
                    raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "文字搜图需要 1–400 字符检索词且不能附带图片")
            else:
                if query or not file_id or len(file_id) > 128 or not file_id.isascii():
                    raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "以图搜图需要当前会话附件且不能附带检索词")
            if "limit" in arguments and (type(arguments["limit"]) is not int or not 1 <= arguments["limit"] <= 20):
                raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "返回数量无效")
        if name.startswith("web_"):
            if len(arguments.get("query", "")) > 2000 or len(arguments.get("url", "")) > 8192:
                raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "检索参数过长")
            if "limit" in arguments and not 1 <= arguments["limit"] <= 20:
                raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "检索数量无效")
        if name.startswith("file_"):
            if name in {"file_read", "file_write"}:
                path = arguments.get("path")
                if not isinstance(path, str) or not path or len(path) > 512 or "\x00" in path:
                    raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "文件路径无效")
            if name == "file_write":
                if not isinstance(arguments.get("content"), str) or len(arguments["content"]) > 524288:
                    raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "文件内容无效或超过限制")
                if type(arguments.get("expected_revision")) is not int or arguments["expected_revision"] < 0:
                    raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "文件版本号无效")
            if name == "file_search":
                query = arguments.get("query")
                if not isinstance(query, str) or not query.strip() or len(query) > 200:
                    raise AppError(422, "HARNESS_ARGUMENTS_INVALID", "文件检索词无效")
        return arguments

    def policy_snapshot(self):
        service = self.runtime.service
        conversation = service.require("conversations", self.runtime.conversation_id)
        assistant = conversation["assistant_id"]
        # Include absence/disabled states: introducing a policy during a read
        # must invalidate that result just like changing an existing grant.
        return json.dumps([service.model_approval.policy(assistant), service.high_risk_approval.policy(assistant)], sort_keys=True)

    def unchanged_policy(self, expected):
        if self.policy_snapshot() != expected:
            raise AppError(403, "HARNESS_APPROVAL_CHANGED", "审批策略已变化，请重新发送任务")

    def discard(self, run_id, call_id, tool_name, error, *, error_stage=None):
        self.runtime.service.db.event(run_id, "tool.discarded", {
            "tool_call_id": call_id, "tool_name": tool_name, "success": False,
            "error_code": error.code, **({"error_stage": error_stage} if error_stage else {}),
            **({"subagent_child_id": self.runtime.subagent_child_id}
               if self.inherited_names is not None else {"error_message": error.message})})
        return {"is_error": True, "content": [{"type": "text", "text": error.message}]}

    def respond(self, client, request_id, payload, result, run_id):
        """Last host handoff, on a worker, with no await after authorization.

        Cancellation/config changes cannot interleave with the final bounded
        RPC write. Keep this separate from invoke's event-persistence awaits.
        """
        with self.runtime.service.db.lock:
            call_id = payload.get("callId")
            guard = self.response_guards.pop((run_id, call_id), None)
            error_stage = getattr(guard, "error_stage", None)
            event_id, tool_name = self.handoff_call_events.pop((run_id, call_id), (call_id, payload.get("toolName")))
            try:
                if guard:
                    guard()
                self.active(run_id)
            except AppError as exc:
                result = self.discard(run_id, event_id, tool_name, exc, error_stage=error_stage)
                # Even an error result can prompt the native model's next step.
                # Cancellation owns transport shutdown after its children join.
                if self.runtime.service.db.one(
                        "SELECT 1 FROM runs WHERE id=? AND status IN ('cancelling','cancelled')",
                        (run_id,)):
                    return
            try:
                bounded_respond(client, request_id, result)
            except AppError as exc:
                self.discard(run_id, event_id, tool_name, exc, error_stage=error_stage)
                raise
            currency = self.aging_currency
            if currency is not None and currency.run_id == run_id and guard:
                currency.record(self.business_tools.get(payload["toolName"]), payload["arguments"], result)

    async def reject_business_arguments(self, run_id, call_id, event_id, business):
        runtime, tool_name = self.runtime, business.canonical_name
        service = runtime.service
        require_eligible(json.loads(business.stored_definition))

        def recheck():
            self.active(run_id)
            runtime.check_tool_configuration(tool_name)
            # Inspect the grant without treating the rejected input as an
            # approvable operation. A corrected call checks its exact arguments.
            service.inspect_business_tool_authorization(runtime.conversation_id, tool_name)
            business.current()

        recheck.error_stage = ARGUMENT_VALIDATION_STAGE
        key = (run_id, call_id)
        with service.db.lock:
            recheck()
            self.response_guards[key] = recheck
            self.handoff_call_events[key] = (event_id, tool_name)
        message = "业务工具参数不符合已声明的格式，未提交审批，也未发往业务系统。请检查已声明的参数格式后重试。"
        try:
            await runtime.emit("tool.completed", {
                "tool_call_id": event_id, "tool_name": tool_name, "success": False,
                "error_code": "HARNESS_ARGUMENTS_INVALID", "error_stage": ARGUMENT_VALIDATION_STAGE,
                "error_message": message, "_expected_run_id": run_id, "_expected_tool_call_id": call_id,
            })
        except BaseException:
            with service.db.lock:
                self.response_guards.pop(key, None)
                self.handoff_call_events.pop(key, None)
            raise
        return {"is_error": True, "content": [{"type": "text", "text": message}]}

    async def invoke(self, payload, *, export_page=None):
        runtime, service = self.runtime, self.runtime.service
        run_id = (runtime.current_run or {}).get("id")
        if (type(payload) is not dict or set(payload) != {"schema", "sessionId", "callId", "toolName", "arguments"}
                or payload.get("schema") != "workspace-tool/v1"
                or payload.get("sessionId") != runtime.session_id
                or not run_id):
            raise AppError(403, "HARNESS_REQUEST_DENIED", "工具请求与当前会话不匹配")
        name, call_id = service.policy.require_tool_name(payload["toolName"]), payload["callId"]
        export = self.detail_export if name == private_detail_export.NAME else None
        button_lookup = self.button_lookup if name == private_display_option.ALIAS else None
        if button_lookup is not None:
            button_lookup.check(runtime)
            payload = {**payload, "arguments": private_display_option.fixed_query(payload["arguments"])}
            name = button_lookup.source.name
        candidate = self.business_tools.get(name)
        policy_name = candidate.canonical_name if candidate else f"mcp__workspace__{name}"
        service.policy.require_tool(policy_name)
        if ((self.inherited_names is not None and name not in self.inherited_names)
                or (name not in self.tools and name not in self.business_tools and name not in MEMORY_NAMES
                    and not (self.schedule_enabled and name in harness_schedule.NAMES)
                    and export is None
                    and not (self.metric_batch is not None and name == private_metric_batch.NAME))
                or not isinstance(call_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", call_id)
                or (name not in MEMORY_NAMES and (run_id, call_id) in self.calls)):
            raise AppError(403, "HARNESS_TOOL_DENIED", "工具未注册或调用已处理")
        child_id = runtime.subagent_child_id if self.inherited_names is not None else None
        host_call_id = f"{child_id}:{call_id}" if child_id else call_id
        business = self.business_tools.get(name)
        tool_name = business.canonical_name if business else f"mcp__workspace__{name}"
        write_call = business is not None and _declared_write(business)
        currency = self.aging_currency
        if currency is not None and currency.run_id == run_id and not currency.permits(name, business, payload["arguments"]):
            await runtime.emit("business.currency_guard", {"tool_name": tool_name, "outcome": "blocked_before_dispatch"})
            return {"is_error": True, "content": [{"type": "text", "text": CURRENCY_DENIED}]}
        event_id = uid()
        if child_id:
            self.handoff_call_events[(run_id, call_id)] = (event_id, tool_name)
        if name in MEMORY_NAMES:
            try:
                result = await self.memory.invoke(name, call_id, payload["arguments"], event_id=event_id)
                if child_id:
                    self.response_guards[(run_id, call_id)] = lambda: runtime.check_tool(tool_name, payload["arguments"])
                return result
            except AppError as exc:
                return {"is_error": True, "content": [{"type": "text", "text": exc.message}]}
        self.calls.add((run_id, call_id))
        request_arguments = payload["arguments"]
        if business and self.metric_batch is not None:
            request_arguments = self.metric_batch.planned_count_arguments(run_id, payload["toolName"], request_arguments)
        schedule_proposal = None
        if name in {harness_schedule.NAME,harness_schedule.EDIT_NAME}:
            try:
                self.active(run_id)
                prepare = harness_schedule.prepare if name==harness_schedule.NAME else harness_schedule.prepare_edit
                schedule_proposal = await asyncio.to_thread(prepare, runtime, run_id, payload["arguments"])
                arguments = schedule_proposal[2]
            except AppError as exc:
                return {"is_error":True,"content":[{"type":"text","text":exc.message}]}
        elif export is not None:
            arguments = private_detail_export.plan(request_arguments)
        elif name == private_metric_batch.NAME:
            arguments = private_metric_batch.bounded_arguments(payload["arguments"])
        elif name in harness_schedule.READ_NAMES:
            try:
                arguments=harness_schedule.read_arguments(name,payload["arguments"])
            except AppError as exc:
                return {"is_error":True,"content":[{"type":"text","text":exc.message}]}
        else:
            try:
                arguments = self.arguments(name, request_arguments)
            except AppError as exc:
                if (exc.code != "HARNESS_ARGUMENTS_INVALID" or business is None
                        or business.server_tool not in {"query", "describe"} or self.inherited_names is not None
                        or runtime.subagent_child_id or button_lookup is not None or export_page is not None):
                    raise
                return await self.reject_business_arguments(run_id, call_id, event_id, business)
        batch_metric = (self.metric_batch.register_call(run_id, name, arguments, event_id)
                        if business and self.metric_batch is not None else None)
        started = time.monotonic()
        success = False
        sources = []
        error = None
        model_input_bytes = None
        count_binding = None
        staged_page = None
        aggregate_refused = False
        count_metadata = {}
        result = {"is_error": True, "content": [{"type": "text", "text": "工具调用未完成"}]}
        recheck = None
        try:
            self.active(run_id)
            query_needs_confirmation = (business is not None and business.server_tool == "query"
                                        or name == private_metric_batch.NAME and arguments.get("operation") == "begin")
            if query_needs_confirmation:
                from .conversation_interactions import require_resolved_question, require_confirmed_receivable_dataset
                require_resolved_question(service, run_id)
                require_confirmed_receivable_dataset(self.confirmed_receivable_datasets, arguments,
                                                     batch=name == private_metric_batch.NAME)
            export_revision = export.check(runtime) if export is not None else None
            automatic = runtime.check_tool(tool_name, arguments)
            # Business MCP grants authorize use, not absence of confirmation.
            # The selected session mode and current read-only certificate are
            # the only paths to unattended external business execution.
            if business:
                automatic = False
            policies = self.policy_snapshot()
            if schedule_proposal is not None:
                harness_schedule.check_context(runtime,run_id,tool_name)
            run = service.require("runs", run_id)
            review_required = service.model_approval.requires_review(runtime.conversation_id, tool_name)
            dual = service.high_risk_approval.requires_dual(run, tool_name, arguments)
            session_decision = None if automatic or review_required or dual else automatic_decision(service, run, tool_name)
            if export is not None:
                session_decision = None
            # This is an attempt before approval, not completed business
            # routing or scope enforcement. Report evidence after completion.
            await runtime.emit("run.stage", {"stage": "tool", "tool_name": tool_name})
            await runtime.emit("tool.started", {"tool_call_id": event_id, "tool_name": tool_name,
                               "arguments": public_tool_arguments(tool_name, arguments), "requires_approval": not (automatic or session_decision) or review_required or dual,
                               **({"source_alias": private_display_option.CANONICAL} if button_lookup else {}),
                               **({"restored_plan_fields": ["include_total"]} if request_arguments is not payload["arguments"] else {}),
                               "dispatch_tracked": True})
            review = await service.model_approval.review(run, tool_name, arguments)
            def schedule_approval_guard():
                self.active(run_id)
                self.unchanged_policy(policies)
                harness_schedule.check_context(runtime,run_id,tool_name)
                return service.require("runs",run_id)

            allowed = (await runtime.approve(tool_name, arguments, review=review, review_checked=True,
                         **({"check_active":schedule_approval_guard} if schedule_proposal is not None else {}))
                       if review is not None or dual or not (automatic or session_decision) else True)
            # An approval authorizes this exact operation only. It never makes
            # a revoked account, changed policy, or cancelled run executable.
            self.active(run_id)
            if button_lookup:
                button_lookup.check(runtime)
            runtime.check_tool(tool_name, arguments)
            self.unchanged_policy(policies)
            if not allowed:
                raise AppError(403, "HARNESS_APPROVAL_DENIED", "用户拒绝、审批超时或业务授权已失效")
            # A capability call authorized by approval needs an exact one-time
            # receipt keyed by this host call id and these public arguments.
            # Automatic authorization has no approval row and needs none.
            receipt_id = None
            if name in CAPABILITY_TOOL_SHORT_NAMES and getattr(allowed, "approval_id", None):
                receipt_id = record_approval_receipt(
                    service, run_id=run_id, tool_call_id=host_call_id, tool_name=tool_name,
                    arguments=arguments, receipt=allowed)
            def recheck():
                if export is not None and export.check(runtime) != export_revision:
                    raise AppError(409, "ERP_EXPORT_CHANGED", "导出期间业务连接已变更，本次导出已停止")
                if export_page is not None:
                    export_page[0]()
                if button_lookup:
                    button_lookup.check(runtime)
                runtime.check_tool(tool_name, arguments)
                self.unchanged_policy(policies)
                if business:
                    business.current()
                    if currency is not None and currency.run_id == run_id and not currency.permits(name, business, arguments):
                        raise AppError(409, "CURRENCY_SCOPE_UNVERIFIED", CURRENCY_DENIED)
                self.active(run_id)
                if query_needs_confirmation:
                    require_resolved_question(service, run_id)
                    require_confirmed_receivable_dataset(self.confirmed_receivable_datasets, arguments,
                                                         batch=name == private_metric_batch.NAME)
                if session_decision and automatic_decision(service, run, tool_name) != session_decision:
                    raise AppError(403, "SESSION_APPROVAL_CHANGED", "会话权限或只读核验已变化，请重新执行")

            if session_decision:
                recheck.definition_digest = session_decision.get("definition_digest")
                recheck()
                await runtime.emit("approval.session_decided", {**session_decision, "tool_name": tool_name,
                                   "tool_call_id": event_id, "decision": "allow"})

            self.response_guards[(run_id, call_id)] = recheck
            if child_id:
                await offload_write(lambda: record_dispatch(service, run_id, event_id, tool_name,
                                                            subagent_child_id=child_id, check_active=recheck))
            else:
                await offload_write(record_dispatch, service, run_id, event_id, tool_name)
            recheck()

            if schedule_proposal is not None:
                body, prepared, preview = schedule_proposal
                commit = harness_schedule.commit if name==harness_schedule.NAME else harness_schedule.commit_edit
                created = await offload_write(commit, runtime, run_id, body, prepared, preview, allowed, recheck)
                result = {"content":[{"type":"text","text":json.dumps(created,ensure_ascii=False)}]}
            elif name in harness_schedule.READ_NAMES:
                receipt=await asyncio.to_thread(harness_schedule.read,runtime,run_id,name,arguments,recheck)
                result={"content":[{"type":"text","text":json.dumps(receipt,ensure_ascii=False)}]}
            elif export is not None:
                async def query_page(query, capture):
                    inner_id = "export-" + uid()
                    try:
                        page = await self.invoke({**payload, "callId": inner_id, "toolName": export.source.name,
                                                  "arguments": query}, export_page=(recheck, capture))
                        if page.get("is_error") or page.get("isError"):
                            message = next((v.get("text") for v in page.get("content",[]) if v.get("type")=="text"), None)
                            raise AppError(422, "ERP_EXPORT_PAGE_FAILED", message or "查询这页明细失败")
                        self.response_guards[(run_id, inner_id)]()
                    finally:
                        self.response_guards.pop((run_id, inner_id), None)
                async def publish_file(name, path):
                    def publish():
                        conversation = service.require("conversations", runtime.conversation_id)
                        file = service._publish_artifact(conversation, run_id, name, path.read_bytes(), recheck=recheck)
                        return file["id"] if file else None
                    return await offload_write(publish)
                staging = service.settings.data_dir / "export-staging"
                try:
                    file = await private_detail_export.execute(arguments, staging, recheck, query_page, publish_file,
                                                               max_file_bytes=service.settings.upload_max_bytes)
                except asyncio.TimeoutError:
                    raise AppError(504, "ERP_EXPORT_TIMEOUT", "导出超时，请缩小筛选范围") from None
                result = {"content": [{"type":"text","text":json.dumps(file,ensure_ascii=False)}]}
            elif name == private_metric_batch.NAME:
                result = self.metric_batch.execute(run_id, arguments, self.business_tools)
            elif business:
                if business.server_tool in {"query", "describe"}:
                    current = business.current()
                    if current and isinstance(current.get("revision"), int):
                        count_binding = (run_id, run["user_id"], business.connection_id, current["revision"])
                if export_page is not None:
                    result = await business.invoke(arguments, recheck, project_export_page=export_page[1])
                elif batch_metric is not None:
                    result = await business.invoke(arguments, recheck, observe_raw_scalar=batch_metric.observe_raw_scalar)
                else:
                    result = await business.invoke(arguments, recheck)
                if button_lookup:
                    result = private_display_option.count_result(arguments, result)
            else:
                # The real host callId is unique and auditable; never synthesize
                # run+tool identity for capability execution.  The approval
                # receipt names the exact row that authorized this call.
                token = TOOL_CALL_ID.set(host_call_id)
                approval_token = APPROVAL_ID.set(receipt_id)
                try:
                    result = await self.tools[name].handler(arguments)
                finally:
                    APPROVAL_ID.reset(approval_token)
                    TOOL_CALL_ID.reset(token)
            recheck()
            if (currency is not None and currency.run_id == run_id and business and business.server_tool == "query"
                    and not result.get("is_error") and not result.get("isError") and reported_amount(result) is None):
                raise AppError(422, "CURRENCY_RECEIPT_UNVERIFIED", INVALID_RECEIPT)
            page_result = None
            if count_binding and export_page is None and business.server_tool == "query" and not result.get("is_error") and not result.get("isError"):
                if business.current().get("revision") == count_binding[-1]:
                    page_result = self.paged_counts.observe(count_binding, arguments, result, event_id)
                else:
                    self.paged_counts.cancel(count_binding)
            if not result.get("is_error") and not result.get("isError"):
                if export_page is not None:
                    count_metadata["detail_export_page"] = result["structuredContent"]
                    model_input_bytes = enforce_model_result_budget(result)
                elif page_result is not None:
                    message, count_metadata, staged_page = page_result
                    if count_metadata:
                        count_metadata["paged_count_receipt"].update(
                            connection_id=business.connection_id, connection_revision=count_binding[-1],
                            run_id=run_id)
                    # Only the host count and continuation are sent to the model.
                    # The successful business operation has already passed its own
                    # approval, route checks and raw transport budgets.
                    result = {"content": [{"type": "text", "text": message}]}
                    model_input_bytes = enforce_model_result_budget(result)
                elif business:
                    # Also guard injected/custom adapters, before source registration.
                    enforce_model_result_budget(result)
                    registered = service.evidence.register_mcp(run_id, business.connection_id, result, tool_name=business.server_tool)
                    if registered:
                        result["content"].append({"type": "text", "text": json.dumps([
                            {"title": source["title"], "kind": source["kind"], "citation": f"[[source:{source['id']}]]"}
                            for source in registered], ensure_ascii=False)})
                    # Other tools can finish while the HTTP call is pending.
                    # Attribute only this result's sources, including reused IDs.
                    sources = [source["id"] for source in registered][:30]
                    from .huawi_aggregate_receipt import count_receipt_metadata
                    aggregate = count_receipt_metadata(arguments, result, sources) if business.server_tool == "query" else None
                    from .huawi_matrix_projection import matrix_receipt_metadata, matrix_presentation_receipt
                    matrix = (matrix_receipt_metadata(arguments, result, sources)
                              if business.server_tool == "query" and aggregate is None else None)
                    display_status = (
                        count_presentation_receipt(aggregate["count_receipt"])
                        if aggregate is not None else matrix_presentation_receipt(matrix)
                        if matrix is not None else presentation_receipt(result))
                    if display_status is None and business.server_tool == "query":
                        from .huawi_aggregate_receipt import count_receipt_absence
                        display_status = count_absence_presentation(count_receipt_absence(arguments, result))
                    if display_status:
                        result["content"].append({"type": "text", "text": display_status})
                    # Citation context is real model input too; do not exempt it.
                    model_input_bytes = enforce_model_result_budget(result)
                else:
                    # Bind this exact result, not concurrent inserts or only newly
                    # created rows: repeated reads may reuse a registered source.
                    candidates = service.evidence.source_ids_from_tool_result(result)
                    user = service.require("users", run["user_id"])
                    sources = [source["id"] for source in service.evidence.trusted_sources(
                        run_id, candidates, user, include_pending=name == manual_search.NAME)]
                success = True
        except asyncio.CancelledError:
            raise
        except AppError as exc:
            error = {"error_code": exc.code, "error_message": exc.message}
            if write_call and getattr(exc, "may_have_applied", False):
                error["outcome_uncertain"] = True
            if isinstance(exc, MCPUpstreamToolError):
                error.update(exc.public_receipt())
            if business and business.server_tool == "query":
                self.paged_counts.cancel_connection(run_id, business.connection_id)
                aggregate_refused = (count_binding is not None and isinstance(exc, MCPUpstreamToolError)
                                     and exc.upstream_code == "QUERY_NOT_SUPPORTED")
            result = {"is_error": True, "content": [{"type": "text", "text": exc.message}]}
        finally:
            # Failure to persist completion also fails the RPC; the child must
            # not see a successful unaudited result.
            await runtime.emit("run.stage", {"stage": "evidence", "tool_name": tool_name,
                               "status": "reported" if success and sources else "unknown",
                               "source_count": len(sources)})
            if success:
                try:
                    with service.db.lock:
                        recheck()
                        if ((count_metadata or staged_page is not None) and
                                business.current().get("revision") != count_binding[-1]):
                            raise AppError(409, "MCP_RESULT_STALE", "业务连接版本已变化，分页统计无效")
                except AppError as exc:
                    self.paged_counts.cancel(count_binding)
                    success, sources = False, []
                    error = {"error_code": exc.code, "error_message": exc.message}
                    if write_call:
                        # The remote call already returned; only the host
                        # recheck failed, so the write may have taken effect.
                        error["outcome_uncertain"] = True
                    result = {"is_error": True, "content": [{"type": "text", "text": exc.message}]}
            description = (public_dataset_description(arguments, result)
                           if success and business and business.server_tool == "describe" else None)
            facts = result_fact_metadata(success, result, sources,
                                         arguments if business and business.server_tool == "query" else None)
            if success and batch_metric:
                facts.update(self.metric_batch.scalar_proof(batch_metric, result, facts))
            completion = {"tool_call_id": event_id, "tool_name": tool_name,
                          "_expected_run_id": run_id,
                          **({"_expected_tool_call_id": call_id} if success else {}),
                          "success": success, "duration_ms": round((time.monotonic() - started) * 1000),
                          **(error or {}),
                          **(self.metric_batch.completion_metadata(arguments["operation"], result["structuredContent"])
                             if success and name == private_metric_batch.NAME else {}),
                          **({"model_input_bytes": model_input_bytes} if success and model_input_bytes is not None else {}),
                          **facts,
                          **(count_metadata if success else {}),
                          **({"dataset_description_receipt": description} if description is not None else {})}
            try:
                if (success and name == private_metric_batch.NAME and arguments.get("operation") == "settle"
                        and not isinstance(completion.get("business_result"), dict)):
                    raise AppError(409, "BUSINESS_RECEIPT_UNVERIFIED", "汇总结果缺少核验信息")
                await runtime.emit("tool.completed", completion)
            except AppError as exc:
                if not success or exc.code not in {"BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION", "BUSINESS_RECEIPT_UNVERIFIED"}:
                    raise
                # The event transaction rolled back. Return no unverified values
                # to the native session, and never repeat an external operation.
                success = False
                message = "本次结果未通过核验，请仅使用已核实的单项结果，缺失项标为未取得。不要重复调用。"
                result = {"is_error": True, "content": [{"type": "text", "text": message}]}
                await runtime.emit("tool.completed", {
                    "_expected_run_id": run_id, "tool_call_id": event_id, "tool_name": tool_name,
                    "success": False, "duration_ms": completion["duration_ms"], "source_ids": [], "result_facts": {},
                    "error_code": "BUSINESS_RECEIPT_UNVERIFIED", "error_message": message})
        with service.db.lock:
            try:
                if success:
                    recheck()
                self.active(run_id)
            except AppError as exc:
                self.paged_counts.cancel(count_binding)
                if batch_metric is not None:
                    self.metric_batch.finish_call(batch_metric, False, None)
                return self.discard(run_id, event_id, tool_name, exc)
            if success:
                self.paged_counts.commit(count_binding, staged_page)
                if count_binding and business.server_tool == "describe" and business.current().get("revision") == count_binding[-1]:
                    self.paged_counts.remember(count_binding, arguments, result)
            elif aggregate_refused and business.current().get("revision") == count_binding[-1]:
                notice = self.paged_counts.refused(count_binding, arguments, event_id, business.arguments)
                if notice:
                    result["content"].append({"type": "text", "text": notice})
            elif staged_page is not None:
                self.paged_counts.cancel(count_binding)
            if batch_metric is not None:
                self.metric_batch.finish_call(batch_metric, success, result,
                    approval_denied=(error or {}).get("error_code") == "HARNESS_APPROVAL_DENIED")
            return result
