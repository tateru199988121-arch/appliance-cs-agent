"""冷氣用語補充分類；通用分類與可回答性沿用既有離線模型。"""
import unicodedata

from core.models import Classification
from core.pii import mask


def _action(tool, args, why):
    return {"tool": tool, "args": args, "why": why}


def _warranty_sentence(result):
    if not result or "last_day" not in result:
        return ""
    status = "在" if result["within"] else "已超過"
    return (f"依購買日 {result['purchase_date']} 計算，保固到 {result['last_day']}，目前{status}期限；"
            "在期限內也不代表維修都不收費，是否屬保固範圍由客服核對。")


class AcOfflineLLM:
    def __init__(self, backend):
        self.backend = backend

    def classify(self, text):
        classification = self.backend.classify(text)
        if classification.category != "other":
            return classification
        folded = unicodedata.normalize("NFKC", text)
        groups = (
            ("troubleshooting", ("不冷", "不涼", "不暖", "不熱", "沒風", "沒有風", "漏水", "滴水", "結冰",
                                 "閃燈", "停機", "喀聲", "霉味", "酸味", "異味", "代碼")),
            ("usage", ("選購", "坪數", "坪", "西曬", "暖房", "冷房", "除霜", "預熱", "遙控", "定時",
                       "省電", "耗電", "補助", "退稅", "保養", "移機", "機型")),
        )
        for category, words in groups:
            if any(word in folded for word in words):
                return Classification(category)
        return classification

    def case_card(self, question, fields, evidence):
        return self.backend.case_card(question, fields, evidence)

    def draft(self, text, evidence):
        return self.backend.draft(text, evidence)

    def next_action(self, role: str, state: dict, tools: list[dict]) -> dict:
        """依 E2／E3 選工具；服務層提供 asked_keys、missing、has_tickets 的對話／案件資訊。

        observations 為本輪已呼叫的工具，格式沿用 core.agent_loop.run。
        """
        fields = state.get("fields", {})
        observations = [item for item in state.get("observations", []) if "result" in item]
        called = {item["tool"] for item in observations}
        results = {item["tool"]: item["result"] for item in observations}
        category = state.get("category_zh")
        warranty = category in ("保固", "warranty")
        query = mask(" ".join([*state.get("messages", []), *(v for v in fields.values() if v)]))[:300]
        purchase_date = fields.get("purchase_date")

        if role == "customer":
            if warranty and purchase_date and "check_warranty" not in called:
                return _action("check_warranty", {"purchase_date": purchase_date}, "已知購買日期，先計算保固期限")
            if (category in ("故障排除", "troubleshooting", "保固", "warranty")
                    and not fields.get("model") and not state.get("asked_keys") and "ask_customer" not in called):
                keys = ["model", "purchase_date"] if warranty and not purchase_date else ["model"]
                return _action("ask_customer", {"keys": keys}, "缺少必要資料，先問顧客")
            if "search_public" not in called:
                return _action("search_public", {"query": query}, "依問題與已知資料查找公開說明")
            if not results["search_public"]:
                return _action("handoff", {"reason": "沒有找到合適的說明"}, "公開檢索沒有結果，轉由客服協助")
        elif role == "agent":
            if "search_public" not in called:
                return _action("search_public", {"query": query}, "先查找可提供顧客的公開說明")
            if "search_internal" not in called:
                return _action("search_internal", {"query": query}, "查找客服可參考的內部規定")
            if state.get("has_tickets") and "search_tickets" not in called:
                return _action("search_tickets", {"query": query}, "有舊案件可供參考，查找相關處理經驗")
            if warranty and purchase_date and "check_warranty" not in called:
                return _action("check_warranty", {"purchase_date": purchase_date}, "依購買日期計算保固期限")
            if state.get("missing") and "suggest_ask" not in called:
                return _action("suggest_ask", {"keys": list(state["missing"])}, "案件仍缺資料，建議客服追問")
        else:
            raise ValueError("不支援的 Agent 角色")

        public = results["search_public"]
        warranty_result = results.get("check_warranty")
        titles = "、".join(doc["title"] for doc in public)
        sentence = _warranty_sentence(warranty_result)
        if role == "customer":
            citations = [doc["doc_id"] for doc in public]
            if warranty_result and "doc_id" in warranty_result:
                citations.append(warranty_result["doc_id"])
            citations = list(dict.fromkeys(citations))
            return _action("answer", {
                "text": sentence + "可以先參考：" + titles + "。若沒解決，隨時找客服。",
                "citations": citations,
            }, "已取得公開資料，依文件與保固結果回答")
        return _action("finish", {
            "reply": "您好，" + sentence + "建議先參考：" + titles + "。" if public else "",
            "citations": list(state["citable_ids"]),
        }, "完成資料查找，提供客服回覆草稿")
