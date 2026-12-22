"""工具白名單與參數驗證控制的共用 Agent 迴圈。"""
from copy import deepcopy
from dataclasses import dataclass
from time import perf_counter

from core.pii import mask
from core.ports import AgentLLM


@dataclass
class AgentRun:
    stopped: str
    final: dict | None
    steps: list[dict]


class ToolRejected(ValueError):
    """工具把關拒絕動作，訊息為可回饋模型的中文理由。"""


def _masked(value):
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, dict):
        return {_masked(key): _masked(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_masked(item) for item in value]
    return value


def _valid(value, schema: dict) -> bool:
    types = {
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
        "string": lambda v: isinstance(v, str),
        "integer": lambda v: type(v) is int,
        "number": lambda v: type(v) in (int, float),
        "boolean": lambda v: isinstance(v, bool),
        "null": lambda v: v is None,
    }
    kind = schema.get("type")
    if kind is not None and (kind not in types or not types[kind](value)):
        return False
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            return False
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            return False
    if isinstance(value, list) and "items" in schema:
        return all(_valid(item, schema["items"]) for item in value)
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        if any(key not in value for key in schema.get("required", [])):
            return False
        if schema.get("additionalProperties") is False and any(key not in properties for key in value):
            return False
        return all(_valid(item, properties[key]) for key, item in value.items() if key in properties)
    return True


def _result_ids(value) -> list[str]:
    ids = []
    if isinstance(value, dict):
        if isinstance(value.get("doc_id"), str):
            ids.append(value["doc_id"])
        for item in value.values():
            ids.extend(_result_ids(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            ids.extend(_result_ids(item))
    return list(dict.fromkeys(ids))


def run(llm: AgentLLM, role: str, state: dict, tools: list[dict], max_calls: int) -> AgentRun:
    """執行已授權工具；observations 含成功結果或 rejected 理由。"""
    by_name = {tool["name"]: tool for tool in tools}
    descriptions = [{"name": tool["name"], "parameters": tool["parameters"]} for tool in tools]
    state.setdefault("observations", [])
    steps: list[dict] = []
    invalid = 0
    for _ in range(max_calls):
        started = perf_counter()
        try:
            action = llm.next_action(role, deepcopy(state), deepcopy(descriptions))
        except Exception:
            return AgentRun("llm_error", None, steps)
        if not isinstance(action, dict):
            return AgentRun("llm_error", None, steps)
        name, args = action.get("tool"), action.get("args")
        why = action.get("why", "")
        tool = by_name.get(name) if isinstance(name, str) else None
        reason = ""
        result = None
        if tool is None:
            reason = "不允許的工具"
        elif not isinstance(args, dict) or not _valid(args, tool["parameters"]):
            reason = "參數不正確"
        else:
            try:
                result = tool["execute"](deepcopy(args))
            except ToolRejected as error:
                reason = mask(str(error))
            except ValueError:
                reason = "參數不正確"
        steps.append({
            "step": "agent_tool", "label_zh": "AI 選擇工具",
            "detail": {
                "role": role, "tool": _masked(name), "args": _masked(args),
                "why": mask(why) if isinstance(why, str) else "",
                "allowed": not reason, "reason_zh": reason,
                "result_ids": _result_ids(result) if not reason else [],
            },
            "ms": max(0, int((perf_counter() - started) * 1000)),
        })
        if reason:
            state["observations"].append({"tool": _masked(name), "args": _masked(args), "rejected": reason})
            invalid += 1
            if invalid == 2:
                return AgentRun("invalid", None, steps)
            continue
        state["observations"].append({"tool": name, "args": _masked(args), "result": _masked(result)})
        if tool is not None and tool["terminal"]:
            return AgentRun("finish", deepcopy(args), steps)
    return AgentRun("max_calls", None, steps)
