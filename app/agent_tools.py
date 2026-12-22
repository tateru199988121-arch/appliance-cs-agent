"""兩端 Agent 共用的工具白名單工廠（公開檢索、保固計算、內部檢索、舊案檢索與終止動作）。"""
from dataclasses import replace

from core import permission, warranty
from core.pii import mask


def build_agent_tools(assistant, role: str, public_evidence: dict, terminal, suggest=None) -> list[dict]:
    def tool(name, properties, execute, is_terminal=False):
        return {
            "name": name,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            },
            "execute": execute,
            "terminal": is_terminal,
        }

    query_schema = {"query": {"type": "string", "minLength": 1, "maxLength": 300}}
    keys_schema = {"keys": {"type": "array", "items": {"type": "string"}}}
    citations_schema = {"type": "array", "items": {"type": "string"}}

    def search(args, kind, limit):
        if role == "customer" and assistant._customer_leaked(args["query"], assistant.docs):
            raise ValueError("參數不正確")
        active = permission.active(assistant._safe_docs, assistant.as_of)
        pool = (
            permission.public_only(active)
            if kind == "public"
            else [d for d in active if d.visibility == "internal" and d.type == kind]
        )
        docs = [
            replace(hit.doc, title=mask(hit.doc.title), body=mask(hit.doc.body))
            for hit in assistant.retriever.search(mask(args["query"]), pool, k=limit)
        ]
        if kind == "public":
            docs = [
                d for d in docs
                if not any(assistant._customer_leaked(v, assistant.docs) for v in (d.doc_id, d.title, d.body))
            ]
            public_evidence.update({d.doc_id: d for d in docs})
        return [{"doc_id": d.doc_id, "title": d.title, "body": d.body} for d in docs]

    def check_warranty(args):
        result = warranty.check(args["purchase_date"], assistant.as_of)
        if "doc_id" in result:
            doc = next(
                (
                    d for d in permission.public_only(permission.active(assistant._safe_docs, assistant.as_of))
                    if d.doc_id == result["doc_id"]
                ),
                None,
            )
            if doc is not None:
                public_evidence[doc.doc_id] = replace(doc, title=mask(doc.title), body=mask(doc.body))
        return result

    tools = [
        tool("search_public", query_schema, lambda args: search(args, "public", 3)),
        tool("check_warranty", {"purchase_date": {"type": "string"}}, check_warranty),
    ]
    if role == "customer":
        tools.extend([
            tool("ask_customer", keys_schema, lambda args: terminal("ask_customer", args), True),
            tool("answer", {"text": {"type": "string"}, "citations": citations_schema},
                 lambda args: terminal("answer", args), True),
            tool("handoff", {"reason": {"type": "string"}},
                 lambda args: terminal("handoff", args), True),
        ])
    elif role == "agent":
        tools.extend([
            tool("search_internal", query_schema, lambda args: search(args, "internal", 3)),
            tool("search_tickets", query_schema, lambda args: search(args, "ticket", 2)),
            tool("suggest_ask", keys_schema, suggest),
            tool("finish", {"reply": {"type": "string"}, "citations": citations_schema},
                 lambda args: terminal("finish", args), True),
        ])
    else:
        raise ValueError("不支援的角色")
    return tools
