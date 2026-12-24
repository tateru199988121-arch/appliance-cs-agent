"""顧客端對話 Agent、自助檢索、建案、狀態查詢與補充資料流程。"""
from copy import deepcopy
from dataclasses import replace
import re
import time
from typing import Any
import unicodedata

from app.service import CATEGORY_ZH, validate_question
from core import agent_loop, warranty
from core.ac_triage import all_dates, fields_for, prefill
from core.pii import mask


def _warranty_sentence(checked: dict) -> str:
    status = "在" if checked["within"] else "已超過"
    return (
        f"依購買日 {checked['purchase_date']} 計算，保固到 {checked['last_day']}，"
        f"目前{status}期限；在期限內也不代表維修都不收費，是否屬保固範圍由客服核對。"
    )


def _safe_warranty_check(assistant, purchase_date: str | None) -> dict | None:
    if not purchase_date or not purchase_date.strip():
        return None
    try:
        checked = warranty.check(purchase_date.strip(), assistant.as_of)
    except ValueError:
        return None
    if "error" in checked or "last_day" not in checked:
        return None
    return checked


_WARRANTY_WORDS = ("保固", "保修", "過保", "保期")


# 預設「沒讀懂」：只有整句符合下列固定句型，才把日期當成購買日（NFKC、去空白後比對）。
_DATE = r"(?:\d{4}-\d{2}-\d{2}|\d{4}/\d{1,2}/\d{1,2}|\d{8}|\d{4}年\d{1,2}月\d{1,2}日)"
_TAIL = r"[喔哦啦]?"
_PURCHASE_CLAUSES = tuple(re.compile(pattern) for pattern in (
    rf"(?:我的?|[這那]台)?(?:QL-[A-Z0-9]+)?(?:冷氣)?是?[在於]?{_DATE}(?:買|購買|購入|入手)的?(?:冷氣)?{_TAIL}",
    rf"(?:我的?)?(?:購買日期?|(?:買|購買)的?日期)[是為:]?{_DATE}{_TAIL}",
))
_DATE_ONLY_CLAUSE = re.compile(rf"(?:應該)?是?{_DATE}(?:才對)?{_TAIL}")
_PREFACE_OR_QUESTION = re.compile(
    r"不好意思|抱歉|你好|您好|更正(?:一下)?|不對|不是啦?|(?:我)?(?:剛剛|剛才)?(?:記|說|打)錯了?|"
    r"(?:請問)?(?:這樣|那)?(?:(?:還)?(?:在|有沒有在|是不是在)?(?:保固|保修)(?:期限|期)?[內裡]?|"
    r"還有(?:保固|保修)|(?:有沒有)?過保了?)[嗎呢嘛]?"
)
_MENTIONS_TIME = re.compile(
    r"(?:19|20)\d\d|民國|\d年|\d月|\d{1,2}[/-]\d{1,2}|[去前今]年|上個?(?:月|週|禮拜)|[年月週天]前"
)
_TOUCHES_PURCHASE_DATE = re.compile(
    r"買的|日期|購入|入手|發票|不對|錯(?!誤)|更早|[零〇一二三四五六七八九十兩]年(?!保固|保修)"
)
_RETRACTS = re.compile(r"不對|不是|記錯|說錯|打錯")
_CONFIRM_DATE = "我還不能確定購買日期，請直接回覆購買日期（例如：2024/01/10 買的），我再幫您算保固。"


def _read_purchase_date(text: str) -> str | None:
    """確定讀懂整段話裡的購買日才回傳 ISO 日期，否則 None。"""
    clauses = [
        "".join(clause.split())
        for clause in re.split(r"[,。;!?、~…\n]+", unicodedata.normalize("NFKC", text))
        if clause.strip()
    ]
    dates = all_dates(text)
    dated = [index for index, clause in enumerate(clauses) if _MENTIONS_TIME.search(clause)]
    if len(dates) != 1 or len(dated) != 1:
        return None
    index = dated[0]
    others = clauses[:index] + clauses[index + 1:]
    if any(pattern.fullmatch(clauses[index]) for pattern in _PURCHASE_CLAUSES):
        return None if any(_RETRACTS.search(clause) for clause in clauses[index + 1:]) else dates[0]
    if _DATE_ONLY_CLAUSE.fullmatch(clauses[index]) and all(map(_PREFACE_OR_QUESTION.fullmatch, others)):
        return dates[0]
    return None


def _resolve_purchase_date(conversation: dict, message: str, values: dict) -> tuple[str | None, bool]:
    """依本輪輸入更新並回傳 (購買日, 是否沒把握而須追問)。

    讀懂就用新日期覆蓋舊的；提到時間或更正購買日卻讀不懂，就丟掉舊日期改為追問。
    """
    explicit = str(values.get("purchase_date", "")).strip()
    text = explicit or message
    purchase_date = _read_purchase_date(text)
    if purchase_date:
        conversation["purchase"] = purchase_date, False
    elif (
        explicit
        or _MENTIONS_TIME.search(unicodedata.normalize("NFKC", text))
        or _TOUCHES_PURCHASE_DATE.search(text)
    ):
        conversation["purchase"] = None, True
    return conversation.get("purchase", (None, False))


def _asks_warranty(assistant, message: str) -> bool:
    return any(w in message for w in _WARRANTY_WORDS) or assistant._triage_text(message).category == "warranty"


def _mentions_date(text: str, iso: str) -> bool:
    year, month, day = (int(part) for part in iso.split("-"))
    compact = "".join(text.split())
    return iso in text or f"{year}年{month}月{day}日" in compact


def _attach_warranty_doc(assistant, conversation: dict, result: dict) -> None:
    if any(item["doc_id"] == "FAQ-119" for item in result["articles"]):
        return
    doc = conversation["public"].get("FAQ-119") or assistant._by_id.get("FAQ-119")
    if doc is not None:
        result["articles"].append(assistant._article(doc))


def customer_chat(assistant, conversation_id: str | None, message: str, values: dict | None = None) -> dict:
    message = mask(validate_question(message))
    created_new = conversation_id is None
    with assistant._lock:
        if created_new:
            if values is not None and (not isinstance(values, dict) or len(values) > 0):
                raise ValueError("對話最多六輪，補充值須為上一輪詢問欄位且至多 500 字")
            conversation: dict[str, Any] = {
                "messages": [], "values": {}, "asked": [], "asked_keys": [],
                "ask_count": 0, "route": None, "public": {}, "steps": [],
                "warranty": None,
            }
            conversation_id = assistant._new_id()
            conv_lock = assistant._store.put_conversation(conversation_id, conversation)
        else:
            conversation, conv_lock = assistant._store.get_conversation(conversation_id)

    with conv_lock:
        if (
            len(conversation["messages"]) >= 6
            or (
                values is not None
                and (
                    not isinstance(values, dict)
                    or any(
                        key not in conversation["asked"] or not isinstance(value, str) or len(value) > 500
                        for key, value in values.items()
                    )
                )
            )
        ):
            if created_new:
                with assistant._lock:
                    assistant._store.delete_conversation(conversation_id)
            raise ValueError("對話最多六輪，補充值須為上一輪詢問欄位且至多 500 字")
        conversation["messages"].append(message)
        conversation["values"].update({k: mask(v) for k, v in (values or {}).items()})
        question = "\n".join(conversation["messages"] + list(conversation["values"].values()))
        started = time.perf_counter()
        route = assistant._triage_text(question)
        previous = conversation["route"]
        ranks = {"normal": 0, "high": 1, "urgent": 2}
        if previous is not None and ranks[previous.priority] > ranks[route.priority]:
            route = previous
        elif previous is not None:
            route = replace(route, reasons=tuple(dict.fromkeys(previous.reasons + route.reasons)))
        conversation["route"] = route
        conversation["steps"].append(assistant._trace_step("gate", "安全閘門", {
            "lane": route.lane,
            "priority_zh": assistant.PRIORITY_ZH[route.priority],
            "category_zh": CATEGORY_ZH[route.category],
            "reasons_zh": [assistant.REASONS.get(reason, "需要客服確認") for reason in route.reasons],
        }, started))
        known = prefill(question)
        known.update(conversation["values"])
        purchase_date, unsure_date = _resolve_purchase_date(
            conversation, message, {k: conversation["values"][k] for k in (values or {})},
        )
        if purchase_date:
            known["purchase_date"] = purchase_date
        else:
            known.pop("purchase_date", None)
        if conversation.get("warranty_source") != "model" or unsure_date:
            conversation["warranty"] = None
        fields = assistant._fields(route, known)
        conversation["asked"] = []
        result = {
            "conversation_id": conversation_id, "type": "handoff", "text": "",
            "articles": [], "fields": fields, "safety_message": None,
        }
        if route.lane == "urgent":
            result.update(text=assistant.URGENT_MESSAGE, safety_message=assistant.URGENT_MESSAGE)
        elif route.lane == "direct":
            direct_text = "這個問題需要客服協助確認。"
            if route.category == "warranty":
                checked = _safe_warranty_check(assistant, known.get("purchase_date"))
                if checked is not None:
                    conversation["warranty"] = checked
                    conversation["warranty_source"] = "customer"
                    direct_text = _warranty_sentence(checked) + direct_text
            result["text"] = direct_text
        elif route.lane == "out_of_scope":
            result.update(type="answer", text="這裡提供冷氣的協助，其他家電請洽原品牌客服。", fields=[])
        else:
            state = {
                "messages": assistant._customer_clean(conversation["messages"]),
                "fields": assistant._customer_clean({f["key"]: f["value"] for f in fields}),
                "category_zh": CATEGORY_ZH[route.category],
                "observations": [],
                "asked_keys": list(conversation["asked_keys"]),
            }
            answer_reason = ""
            followup_limited = False

            def terminal(name, args):
                nonlocal answer_reason, followup_limited
                if name == "ask_customer":
                    if conversation["ask_count"] >= 2:
                        followup_limited = True
                        raise agent_loop.ToolRejected("已追問兩次，不再追問")
                    keys = args["keys"]
                    available = {f["key"] for f in fields if not f["value"].strip()}
                    if not keys or len(set(keys)) != len(keys) or any(key not in available for key in keys):
                        raise ValueError("參數不正確")
                    asked = [dict(f) for f in fields if f["key"] in keys]
                    conversation["ask_count"] += 1
                    conversation["asked"] = [f["key"] for f in asked]
                    conversation["asked_keys"] = list(dict.fromkeys(conversation["asked_keys"] + keys))
                    result.update(
                        type="ask",
                        text="為了協助您，請提供：" + "、".join(f["label"] for f in asked) + "。",
                        fields=asked,
                    )
                elif name == "answer":
                    text, citations = args["text"], args["citations"]
                    evidence = list(conversation["public"].values())
                    if not text.strip() or len(text) > 500:
                        answer_reason = "回答須非空且至多 500 字"
                    elif not citations or any(cid not in conversation["public"] for cid in citations):
                        answer_reason = "引用不符"
                    elif assistant._customer_leaked(text, assistant.docs):
                        answer_reason = "含內部資料"
                    elif assistant._stale_value(text, assistant.docs, evidence):
                        answer_reason = "含舊版數值"
                    elif any(word in text for word in assistant.FEE_WORDS):
                        answer_reason = "不可承諾費用、賠償或到府"
                    elif assistant._has_english_words(text):
                        answer_reason = "含英文字詞，請確認"
                    if answer_reason:
                        public = [
                            item["result"] for item in state["observations"]
                            if item["tool"] == "search_public" and "result" in item
                        ]
                        ids = [d["doc_id"] for d in public[-1]] if public else []
                        result.update(
                            type="answer" if ids else "handoff",
                            fields=[] if ids else fields,
                            text=(
                                "請參考下方文章；若沒解決，隨時找客服。" if ids
                                else "沒有找到合適的說明，請找客服協助。"
                            ),
                        )
                    else:
                        ids = list(dict.fromkeys(citations))
                        result.update(type="answer", text=mask(text), fields=[])
                    result["articles"] = [assistant._article(conversation["public"][cid]) for cid in ids]
                else:
                    result["text"] = "已為您準備轉客服，請確認下方資料。"

            tools = assistant._agent_tools("customer", conversation["public"], terminal)
            run = agent_loop.run(assistant.llm, "customer", state, tools, max_calls=4)
            if answer_reason:
                run.steps[-1]["detail"].update(allowed=False, reason_zh=answer_reason)
                observation = state["observations"][-1]
                observation.pop("result")
                observation["rejected"] = answer_reason
            conversation["steps"].extend(run.steps)
            followup_handoff = followup_limited or (
                run.stopped in ("invalid", "max_calls") and conversation["ask_count"] >= 2
            )
            if followup_handoff:
                result.update(
                    type="handoff",
                    text="已記下您提供的資料，接下來由客服協助確認。",
                    articles=[],
                    fields=fields,
                )
            elif run.stopped != "finish":
                result.update(
                    type="handoff",
                    text="這個問題需要客服協助確認，已為您準備轉客服，請確認下方資料。",
                    articles=[],
                    fields=fields,
                )
            model_checked = None
            for item in state["observations"]:
                if item["tool"] == "check_warranty" and "result" in item and "error" not in item["result"]:
                    model_checked = item["result"]
            model_checked = model_checked or conversation["warranty"]
            checked = _safe_warranty_check(assistant, known.get("purchase_date"))
            # 有任何讀不懂的日期說法時，不採用模型自行挑的日期
            from_model = checked is None and not unsure_date and model_checked is not None
            if from_model:
                checked = model_checked
            conversation["warranty"] = checked
            conversation["warranty_source"] = "model" if from_model else "customer"
            if not followup_handoff and (from_model or _asks_warranty(assistant, message)):
                if checked is not None:
                    sentence = _warranty_sentence(checked)
                    if answer_reason or run.stopped != "finish":
                        result.update(
                            type="answer",
                            fields=[],
                            text=sentence + "請參考下方文章；若沒解決，隨時找客服。",
                        )
                        _attach_warranty_doc(assistant, conversation, result)
                    elif result["type"] == "answer" and not _mentions_date(result["text"], checked["last_day"]):
                        result["text"] = sentence + result["text"]
                        _attach_warranty_doc(assistant, conversation, result)
        if unsure_date and route.lane not in ("urgent", "out_of_scope") and (
            _asks_warranty(assistant, message) or _MENTIONS_TIME.search(message)
        ):
            result["text"] += _CONFIRM_DATE
        return assistant._customer_clean(result)


def customer_search(assistant, q: str) -> dict:
    route = assistant.triage(q)
    articles, _, _ = assistant._customer_articles(q, route)
    values = {key: assistant._customer_text(value) for key, value in prefill(mask(q)).items()}
    notices = {
        "urgent": "請先確保安全，再找客服交接急件。",
        "direct": "這個問題需要客服協助確認。",
        "out_of_scope": "這裡提供冷氣的協助，其他家電請洽原品牌客服。",
    }
    notice = notices.get(
        route.lane,
        "請參考下方文章；若沒解決，隨時找客服。" if articles else "沒有找到合適的說明，請找客服協助。",
    )
    out = {
        "lane": route.lane,
        "category_zh": CATEGORY_ZH[route.category],
        "priority_zh": assistant.PRIORITY_ZH[route.priority],
        "safety_message": assistant.URGENT_MESSAGE if route.lane == "urgent" else None,
        "articles": articles,
        "fields": assistant._fields(route, values),
        "notice": notice,
    }
    with assistant._lock:
        assistant._searches += 1
        assistant._self_searches += route.lane == "self"
    return out


def customer_create_case(
    assistant,
    q: str,
    viewed: list[str],
    values: dict,
    via: str,
    conversation_id: str | None = None,
) -> dict:
    if conversation_id is not None:
        with assistant._lock:
            conversation, conv_lock = assistant._store.get_conversation(conversation_id)
        with conv_lock:
            conversation_steps = deepcopy(conversation["steps"])
    else:
        conversation_steps = []
    started = time.perf_counter()
    question = mask(validate_question(q))
    steps = [assistant._trace_step("mask", "遮罩個資", {
        "masked_question": question, "changed": question != q,
    }, started)]
    started = time.perf_counter()
    classification_status = {"llm_ok": False}
    token = assistant._classification_trace.set(classification_status)
    try:
        route = assistant.triage(question)
    finally:
        assistant._classification_trace.reset(token)
    steps.append(assistant._trace_step("triage", "規則分流", {
        "lane": route.lane,
        "priority_zh": assistant.PRIORITY_ZH[route.priority],
        "category_zh": CATEGORY_ZH[route.category],
        "reasons_zh": [assistant.REASONS.get(reason, "需要客服確認") for reason in route.reasons],
        "llm_ok": classification_status["llm_ok"],
        "classifier": "offline" if assistant._is_offline_llm() else "model",
    }, started))
    assistant._validate_viewed(viewed)
    keys = {f.key for f in fields_for(route.category, route.lane)}
    if not isinstance(via, str) or via not in assistant._via:
        raise ValueError("轉接來源無效")
    if not isinstance(values, dict) or any(
        k not in keys or not isinstance(v, str) or len(v) > 500 for k, v in values.items()
    ):
        raise ValueError("請確認案件欄位與內容，每欄最多 500 字")
    started = time.perf_counter()
    _, articles, blocked = assistant._customer_articles(question, route)
    skip_reasons = {
        "urgent": "急件不做自助檢索，直接轉人工",
        "direct": "需客服處理，不做自助檢索",
        "out_of_scope": "不是冷氣問題，不檢索",
    }
    steps.append(assistant._trace_step("retrieve", "公開文章檢索", {
        "skipped": route.lane != "self",
        "reason_zh": skip_reasons.get(route.lane, ""),
        "articles": articles,
        "blocked": blocked,
    }, started))
    started = time.perf_counter()
    merged = prefill(question)
    prefilled = [f.key for f in fields_for(route.category, route.lane) if f.key in merged]
    merged.update({k: mask(v) for k, v in values.items()})
    fields = assistant._fields(route, merged)
    case_id = assistant._new_id()
    case = {
        "route": route,
        "question": question,
        "fields": fields,
        "missing": [f["key"] for f in fields if not f["optional"] and not f["value"].strip()],
        "via": via,
        "viewed": list(viewed),
        "status": "open",
        "reply": "",
        "version": 0,
        "steps": [],
    }
    steps.append(assistant._trace_step("fields", "欄位預填", {
        "prefilled": prefilled, "missing": list(case["missing"]),
    }, started))
    with assistant._lock:
        assistant._store.put_case(case_id, case)
        assistant._via[via] += 1
        for step in conversation_steps + steps:
            assistant._append_trace(case_id, step)
    return {
        "case_id": case_id,
        "priority_zh": assistant.PRIORITY_ZH[route.priority],
        "message": "案件已送交客服，請保留案件編號。",
    }


def customer_resolved(assistant, q: str, viewed: list[str]) -> dict:
    route = assistant.triage(q)
    assistant._validate_viewed(viewed)
    if route.lane in ("urgent", "direct"):
        raise ValueError("這個問題仍需要客服協助")
    with assistant._lock:
        assistant._resolved += 1
    return {"ok": True}


def customer_status(assistant, case_id: str) -> dict:
    with assistant._lock:
        case = assistant._store.get_case(case_id)
        status = case["status"]
        result = {
            "case_id": case_id,
            "status": status,
            "status_zh": {"open": "客服處理中", "waiting": "等您補充資料", "closed": "已回覆"}[status],
            "message": case.get("ask_message", "") if status == "waiting" else "",
            "fields": (
                [dict(f) for f in case["fields"] if f["key"] in case.get("asked", [])]
                if status == "waiting" else []
            ),
            "reply": case["reply"] if status == "closed" else "",
            "safety_message": (
                assistant.URGENT_MESSAGE
                if case["route"].priority == "urgent" and status != "closed" else None
            ),
        }
        return assistant._customer_clean(result)


def customer_supplement(assistant, case_id: str, values: dict) -> dict:
    started = time.perf_counter()
    with assistant._lock:
        case = assistant._store.get_case(case_id)
        if (
            case["status"] != "waiting"
            or not isinstance(values, dict)
            or not values
            or any(k not in case.get("asked", []) or not isinstance(v, str) or len(v) > 500 for k, v in values.items())
            or not any(v.strip() for v in values.values())
        ):
            raise ValueError("請填寫客服詢問的資料，每欄最多 500 字；目前須為等待補充狀態")
        supplied = {k: mask(v) for k, v in values.items() if v.strip()}
        version = case["version"]
        question = case["question"]
    question = question + "\n" + "\n".join(supplied.values())
    route = assistant.triage(question) if len(question) <= 1000 else assistant._triage_text(question)
    with assistant._lock:
        case = assistant._store.get_case(case_id)
        if case["version"] != version or case["status"] != "waiting":
            raise ValueError("案件已更新，請重新查詢後再補充")
        for field in case["fields"]:
            if field["key"] in supplied:
                field["value"] = supplied[field["key"]]
        case["missing"] = [f["key"] for f in case["fields"] if not f["optional"] and not f["value"].strip()]
        ranks = {"normal": 0, "high": 1, "urgent": 2}
        old = case["route"]
        if ranks[route.priority] > ranks[old.priority]:
            case["route"] = replace(
                old,
                lane=route.lane,
                priority=route.priority,
                reasons=tuple(dict.fromkeys(old.reasons + route.reasons)),
            )
        case.update(status="open", rounds=case.get("rounds", 0) + 1, version=version + 1)
        case.pop("card", None)
        assistant._append_trace(case_id, assistant._trace_step("supplement", "顧客補充", {
            "round": case["rounds"],
            "keys": list(supplied),
            "priority_changed": case["route"].priority != old.priority,
        }, started))
        return customer_status(assistant, case_id)
