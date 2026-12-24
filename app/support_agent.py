"""客服工作台服務：案件檢視、固定流程／模型選工具 agent_run、處理卡、回覆與追問。"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import time
from types import SimpleNamespace

from app.service import CATEGORY_ZH
from core import agent_loop, permission, pipeline
from core.case_card import validate_card
from core.models import Draft
from core.pii import mask


def agent_cases(assistant) -> list[dict]:
    with assistant._lock:
        rows = [
            {
                "case_id": cid,
                "priority": c["route"].priority,
                "priority_zh": assistant.PRIORITY_ZH[c["route"].priority],
                "category_zh": CATEGORY_ZH[c["route"].category],
                "question": c["question"],
                "status": c["status"],
            }
            for cid, c in assistant._store.all_cases()
        ]
    return sorted(rows, key=lambda r: ("urgent", "high", "normal").index(r["priority"]))


def agent_case(assistant, case_id: str) -> dict:
    with assistant._lock:
        case = deepcopy(assistant._store.get_case(case_id))
        safe_docs, by_id, topics = assistant._safe_docs, assistant._by_id, assistant._topics
    pool = [
        d for d in permission.active(safe_docs, assistant.as_of)
        if d.visibility == "internal" and d.type in ("internal", "ticket")
    ]
    refs = [assistant._article(h.doc, topics) for h in assistant.retriever.search(mask(case["question"]), pool, k=3)]
    try:
        result = pipeline.handle(case["question"], safe_docs, assistant.retriever, assistant.llm, assistant.as_of)
        draft = {
            "text": mask(result.customer_reply),
            "citations": list(result.citations),
            "reasons_zh": [assistant.REASONS.get(r, "需要客服確認") for r in result.reasons],
        }
    except Exception:
        draft = {"text": "", "citations": [], "reasons_zh": ["AI 建議回覆產生失敗，請由客服撰寫。"]}
    return {
        "question": case["question"],
        "fields": [dict(f) for f in case["fields"]],
        "missing": list(case["missing"]),
        "via": case["via"],
        "viewed": [assistant._article(by_id[i], topics) for i in case["viewed"]],
        "reasons_zh": [assistant.REASONS.get(r, "需要客服確認") for r in case["route"].reasons],
        "refs": refs,
        "draft": draft,
        "status": case["status"],
        "reply": case["reply"],
    }


def guard_reply(assistant, draft, public, confidential, *, urgent: bool = False) -> dict:
    reply: dict = {"text": "", "citations": [], "notes": []}
    if urgent:
        reply.update(text=assistant.URGENT_MESSAGE + "客服會盡快與您聯繫確認狀況。", notes=["急件使用固定安全回覆"])
        return reply
    if (
        not isinstance(draft, Draft)
        or not isinstance(draft.text, str)
        or not isinstance(draft.citations, (tuple, list))
        or any(not isinstance(cid, str) for cid in draft.citations)
    ):
        raise ValueError("草稿型別錯誤")
    public_ids = {d.doc_id for d in public}
    if not draft.citations:
        reply["notes"].append("公開資料沒有說明，請由客服撰寫")
    elif any(cid not in public_ids for cid in draft.citations):
        reply["notes"].append("引用不符，請由客服撰寫")
    if assistant._permission_leaked(draft.text, confidential) or assistant._customer_leaked(draft.text, confidential):
        reply["notes"].append("含內部資料，請由客服撰寫")
    if assistant._stale_value(draft.text, confidential, public):
        reply["notes"].append("含舊版數值，請由客服撰寫")
    if not reply["notes"]:
        reply.update(text=mask(draft.text), citations=list(draft.citations))
        if any(word in reply["text"] for word in assistant.FEE_WORDS):
            reply["notes"].append("提到費用、賠償或到府，送出前請確認權限")
    return reply


def agent_run(assistant, case_id: str, policy: str = "model") -> dict:
    if policy not in ("model", "fixed"):
        raise ValueError("不支援的決策方式")
    started = time.perf_counter()
    model_calls = 0

    def call_model(method, *args):
        nonlocal model_calls
        if not assistant._is_offline_llm():
            model_calls += 1
        return method(*args)

    def complete():
        with assistant._lock:
            assistant._store.get_case(case_id)["last_run"] = {
                "policy": policy,
                "elapsed_ms": max(0, round((time.perf_counter() - started) * 1000)),
                "model_calls": model_calls,
            }
        return result

    with assistant._lock:
        case = deepcopy(assistant._store.get_case(case_id))
        confidential = list(assistant.docs)
    result: dict = {
        "reply": {"text": "", "citations": [], "notes": ["AI 未完成，請參考處理卡或自行撰寫"]},
        "suggest_ask": [],
        "stopped": "",
        "steps": [],
        "program_steps": [],
    }
    if case["route"].lane == "urgent":
        result.update(reply=assistant._guard_reply(None, [], confidential, urgent=True), stopped="urgent")
        step = assistant._trace_step("urgent_fixed", "急件固定回覆", {
            "notes": list(result["reply"]["notes"]),
        }, started)
        with assistant._lock:
            assistant._append_trace(case_id, step)
        return complete()
    fields = {f["key"]: mask(f["value"]) for f in case["fields"]}
    state: dict = {
        "messages": [mask(case["question"])],
        "fields": fields,
        "category_zh": CATEGORY_ZH[case["route"].category],
        "observations": [],
        "missing": list(case["missing"]),
        "asked_keys": [],
        "suggested_keys": [],
        "citable_ids": [],
        "has_tickets": any(
            d.visibility == "internal" and d.type == "ticket"
            for d in permission.active(assistant._safe_docs, assistant.as_of)
        ),
    }
    public: dict = {}

    def suggest(args):
        if any(key not in fields for key in args["keys"]):
            raise ValueError("參數不正確")
        keys = set(args["keys"])
        if any(
            item["tool"] == "suggest_ask" and "result" in item and set(item["args"]["keys"]) == keys
            for item in state["observations"]
        ):
            raise agent_loop.ToolRejected("重複建議")
        selected = set(state["suggested_keys"]) | keys
        result["suggest_ask"] = [key for key in fields if key in selected]
        state["suggested_keys"] = list(result["suggest_ask"])
        return {"recorded": [key for key in fields if key in keys]}

    def finish(name, args):
        if not any(item["tool"] == "search_public" and "result" in item for item in state["observations"]):
            raise agent_loop.ToolRejected("尚未查公開文章")
        if not any(item["tool"] == "search_internal" and "result" in item for item in state["observations"]):
            raise agent_loop.ToolRejected("尚未查內部規定")
        invalid_ids = list(dict.fromkeys(cid for cid in args["citations"] if cid not in state["citable_ids"]))
        if invalid_ids:
            raise agent_loop.ToolRejected("回覆只能引用公開文章：請移除 " + "、".join(invalid_ids))
        result["reply"] = assistant._guard_reply(
            Draft(args["reply"], tuple(args["citations"])),
            list(public.values()),
            confidential,
        )
        if assistant._has_english_words(args["reply"]):
            result["reply"]["notes"].append("含英文字詞，請確認")

    tools = assistant._agent_tools("agent", public, finish, suggest)
    for tool in tools:
        if tool["name"] in ("search_public", "check_warranty"):
            def collect_public(args, execute=tool["execute"]):
                found = execute(args)
                state["citable_ids"] = list(public)
                return found

            tool["execute"] = collect_public
    by_name = {tool["name"]: tool for tool in tools}
    query = " ".join([mask(case["question"])] + [v for v in fields.values() if v.strip()])
    searches = ["search_public", "search_internal"]
    if state["has_tickets"]:
        searches.append("search_tickets")

    def program_call(name, args):
        call_started = time.perf_counter()
        found = by_name[name]["execute"](args)
        state["observations"].append({"tool": name, "args": dict(args), "result": found})
        ids = (
            [doc["doc_id"] for doc in found] if isinstance(found, list)
            else [found["doc_id"]] if "doc_id" in found else []
        )
        step = assistant._trace_step("program_tool", "程式固定查詢", {
            "tool": name, "args": args, "result_ids": ids,
        }, call_started)
        with assistant._lock:
            assistant._append_trace(case_id, step)
            result["program_steps"].append(deepcopy(assistant._store.get_case(case_id)["steps"][-1]))
        return found

    for name in searches:
        program_call(name, {"query": query})
    if policy == "fixed":
        checked = None
        if case["route"].category == "warranty" and fields.get("purchase_date", "").strip():
            checked = program_call("check_warranty", {"purchase_date": fields["purchase_date"]})
        if state["missing"]:
            program_call("suggest_ask", {"keys": list(state["missing"])})
        result["stopped"] = "finish"
        if not public:
            result["reply"] = {"text": "", "citations": [], "notes": ["沒有可引用的公開資料，請由客服撰寫"]}
            return complete()
        try:
            draft = call_model(assistant.llm.draft, mask(case["question"]), list(public.values()))
            if (
                not isinstance(draft, Draft)
                or not isinstance(draft.text, str)
                or not isinstance(draft.citations, (tuple, list))
                or any(not isinstance(cid, str) for cid in draft.citations)
            ):
                raise ValueError("草稿型別錯誤")
            text = draft.text
            citations = list(draft.citations)
            if checked and "last_day" in checked:
                status = "在" if checked["within"] else "已超過"
                text = (
                    f"依購買日 {checked['purchase_date']} 計算，保固到 {checked['last_day']}，"
                    f"目前{status}期限；在期限內也不代表維修都不收費，是否屬保固範圍由客服核對。" + text
                )
                citations.append("FAQ-119")
            citations = list(dict.fromkeys(cid for cid in citations if cid in state["citable_ids"]))
            finish("finish", {"reply": text, "citations": citations})
        except Exception:
            result.update(
                reply={"text": "", "citations": [], "notes": ["草稿產生失敗，請由客服撰寫"]},
                stopped="llm_error",
            )
        return complete()
    run_model = SimpleNamespace(next_action=lambda *args: call_model(assistant.llm.next_action, *args))
    run = agent_loop.run(run_model, "agent", state, tools, max_calls=6)
    result["stopped"] = run.stopped
    with assistant._lock:
        for step in run.steps:
            assistant._append_trace(case_id, step)
            result["steps"].append(deepcopy(assistant._store.get_case(case_id)["steps"][-1]))
    return complete()


def agent_card(assistant, case_id: str) -> dict:
    started = time.perf_counter()
    with assistant._lock:
        case = assistant._store.get_case(case_id)
        if "card" in case:
            return deepcopy(case["card"])
        case = deepcopy(case)
        safe_docs = assistant._safe_docs
        confidential = list(assistant.docs)
    question = mask(case["question"])
    fields = {f["key"]: mask(f["value"]) for f in case["fields"]}
    query = " ".join([question] + [v for v in fields.values() if v.strip()])
    active = permission.active(safe_docs, assistant.as_of)
    public = permission.public_only(active)
    internal = [d for d in active if d.visibility == "internal" and d.type == "internal"]
    tickets = [d for d in active if d.visibility == "internal" and d.type == "ticket"]
    public = [h.doc for h in assistant.retriever.search(query, public, k=3)]
    evidence = public + [h.doc for h in assistant.retriever.search(query, internal, k=3)]
    if tickets:
        evidence += [h.doc for h in assistant.retriever.search(query, tickets, k=2)]
    with ThreadPoolExecutor(max_workers=2) as executor:
        card_future = executor.submit(assistant.llm.case_card, question, fields, evidence) if evidence else None
        draft_future = (
            executor.submit(assistant.llm.draft, question, public)
            if public and case["route"].lane != "urgent" else None
        )
        result: dict = {"summary": question[:80], "causes": [], "steps": [], "dropped": 0, "error": ""}
        if evidence and card_future is not None:
            try:
                result.update(validate_card(card_future.result(), question, fields, evidence))
            except Exception:
                result["error"] = "AI 整理失敗，請直接查看資料"
        reply: dict = {"text": "", "citations": [], "notes": []}
        if case["route"].lane == "urgent":
            reply = assistant._guard_reply(None, public, confidential, urgent=True)
        elif not public:
            reply["notes"] = ["沒有可引用的公開資料，請由客服撰寫"]
        elif draft_future is not None:
            try:
                reply = assistant._guard_reply(draft_future.result(), public, confidential)
            except Exception:
                reply["notes"] = ["草稿產生失敗，請由客服撰寫"]
    result["reply"] = reply
    used = set(reply["citations"])
    for row in result["causes"] + result["steps"]:
        used.update(row["citations"])
    kinds = {"faq": "公開文章", "manual": "公開文章", "internal": "內部規定", "ticket": "舊案件（僅供參考）"}
    by_id = {d.doc_id: d for d in evidence}
    result["sources"] = [
        {"doc_id": cid, "title": mask(by_id[cid].title), "body": mask(by_id[cid].body), "kind": kinds[by_id[cid].type]}
        for cid in sorted(used)
    ]
    with assistant._lock:
        current = assistant._store.get_case(case_id)
        if (
            current["version"] == case["version"]
            and not result["error"]
            and not any("產生失敗" in note for note in reply["notes"])
        ):
            current["card"] = deepcopy(result)
            current["last_draft"] = reply["text"]
        assistant._append_trace(case_id, assistant._trace_step("card", "AI 處理卡", {
            "evidence": {
                "public": [d.doc_id for d in evidence if d.type in ("faq", "manual")],
                "internal": [d.doc_id for d in evidence if d.type == "internal"],
                "ticket": [d.doc_id for d in evidence if d.type == "ticket"],
            },
            "card_ok": not result["error"],
            "dropped": result["dropped"],
            "draft_called": draft_future is not None,
            "notes": reply["notes"],
        }, started))
    return result


def agent_reply(assistant, case_id: str, text: str) -> dict:
    with assistant._lock:
        case = assistant._store.get_case(case_id)
        if (
            case["status"] == "closed"
            or not isinstance(text, str)
            or not text.strip()
            or len(text) > 2000
            or assistant._permission_leaked(text, assistant.docs)
            or assistant._customer_leaked(text, assistant.docs)
        ):
            raise ValueError("回覆不可空白、超過 2000 字或包含機密；已結案無法再回覆")
        draft = case.get("last_draft", "")
        if draft.strip():
            case["draft_usage"] = "unchanged" if text.strip() == draft.strip() else "edited"
        case.update(reply=mask(text), status="closed", version=case["version"] + 1)
    return {"ok": True}


def agent_ask(assistant, case_id: str, keys: list[str], note: str = "") -> dict:
    with assistant._lock:
        case = assistant._store.get_case(case_id)
        available = {f["key"] for f in case["fields"]}
        if (
            case["status"] == "closed"
            or not isinstance(keys, list)
            or not keys
            or any(not isinstance(k, str) or k not in available for k in keys)
            or len(set(keys)) != len(keys)
            or not isinstance(note, str)
            or len(note) > 300
            or assistant._permission_leaked(note, assistant.docs)
            or assistant._customer_leaked(note, assistant.docs)
        ):
            raise ValueError("請選擇要補充的資料，備註最多 300 字且不可含內部資料；已結案無法追問")
        asked = [f for f in case["fields"] if f["key"] in keys]
        message = "為了協助您，請補充：" + "、".join(f["label"] for f in asked) + "。"
        if note:
            message += "\n" + mask(note)
        case.update(status="waiting", asked=[f["key"] for f in asked], ask_message=message, version=case["version"] + 1)
        return {"message": message}


def agent_followup(assistant, case_id: str) -> dict:
    with assistant._lock:
        case = assistant._store.get_case(case_id)
        rounds = case.get("rounds", 0)
        return {
            "rounds": rounds,
            "asked": list(case.get("asked", [])),
            "message": case.get("ask_message", ""),
            "supplemented": rounds > 0,
        }


def agent_efficiency(assistant) -> dict:
    with assistant._lock:
        cases = [c for _, c in assistant._store.all_cases()]
        rounds = sum(c.get("rounds", 0) for c in cases)
        return {
            "closed_cases": sum(c["status"] == "closed" for c in cases),
            "ask_rounds": rounds,
            "rounds_per_case": rounds / len(cases) if cases else None,
            "drafts_used_unchanged": sum(c.get("draft_usage") == "unchanged" for c in cases),
            "drafts_edited": sum(c.get("draft_usage") == "edited" for c in cases),
        }


def agent_trace(assistant, case_id: str) -> dict:
    with assistant._lock:
        case = assistant._store.get_case(case_id)
        trace = {"case_id": case_id, "steps": deepcopy(case["steps"])}
        if "last_run" in case:
            trace["last_run"] = dict(case["last_run"])
        return trace
