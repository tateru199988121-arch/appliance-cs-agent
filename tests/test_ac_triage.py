"""任務 26 手算：安全優先於模型失敗，人工優先於家電範圍。"""
from dataclasses import FrozenInstanceError
from itertools import product

import pytest

from core.ac_triage import Field, Triage, fields_for, prefill, red_flags, triage
from core.models import Classification


FLAGS = (
    ("smoke_fire", ("冒煙", "起火", "著火", "火花", "爆炸")),
    ("burnt", ("燒焦", "焦味", "燒起來")),
    ("plug_heat", tuple(a + b for a, b in product(
        ("插頭", "插座", "電線"), ("燙", "發熱", "熔", "融", "變色", "變黑")))),
    ("shock", ("漏電", "觸電", "麻電", "電到")),
    ("breaker", ("跳電", "跳脫")),
    ("water_power", tuple(a + b for a, b in product(
        ("漏水", "滴水", "進水", "水流"), ("插座", "插頭", "電線", "開關", "延長線")))),
    ("unit_loose", tuple(a + b for a, b in product(
        ("室外機", "窗型", "冷氣", "支架", "架子"),
        ("鬆動", "鬆掉", "搖晃", "晃動", "快掉", "掉下來", "傾斜")))),
    ("refrigerant", tuple("冷媒" + s for s in ("漏", "外洩", "自己灌", "自行灌", "自己補"))),
    ("injury", ("受傷", "燙傷")),
)


@pytest.mark.parametrize("code,text", [(c, t) for c, words in FLAGS for t in words])
def test_each_red_trigger(code, text):
    """每個單詞或跨組配對只命中對應碼，沒有其他安全詞。"""
    assert red_flags(text) == (code,)


def test_flag_order_dedup_and_negation():
    """反序寫九種危險仍依表順序；重複冒煙與否定冒煙均不消除命中。"""
    text = "受傷 冷媒自己灌 架子快掉 水流到插座 跳脫 電到 插頭燙 焦味 沒有冒煙 冒煙"
    assert red_flags(text) == tuple(c for c, _ in FLAGS)


def test_red_flags_nfkc_before_matching():
    """相容字 冷 經 NFKC 為冷，故 冷媒自己補 命中 refrigerant。"""
    assert red_flags("冷媒自己補") == ("refrigerant",)


def test_existing_assess_safety_also_forces_urgent(monkeypatch):
    """隔離 assess safety 分支：無紅旗詞時仍不能忽略既有風險結果。"""
    from core import ac_triage, risk

    assess = lambda text: ("safety",)
    if hasattr(ac_triage, "assess"):
        monkeypatch.setattr(ac_triage, "assess", assess)
    monkeypatch.setattr(risk, "assess", assess)
    out = triage("普通詢問", Classification("usage"))
    assert (out.lane, out.priority) == ("urgent", "urgent")
    assert "safety" in out.reasons


@pytest.mark.parametrize("text", ["漏水", "插座", "很燙", "架子", "搖晃", "冷媒", "自己補", "冷氣不冷"])
def test_red_flags_require_both_groups(text):
    """合取規則缺少另一組詞即不命中，不把普通不冷當危險。"""
    assert red_flags(text) == ()


@pytest.mark.parametrize("text,classification,lane,priority,reason", [
    ("插座發熱", Classification("usage"), "urgent", "urgent", "plug_heat"),
    ("冷氣麻電", None, "urgent", "urgent", "shock"),
    ("普通詢問", Classification("safety"), "urgent", "urgent", "model_flag"),
    ("冰箱補償", None, "direct", "high", "compensation"),
    ("冷氣退款", Classification("usage"), "direct", "high", "refund"),
    ("冷氣要找律師", Classification("other"), "direct", "high", "legal_media"),
    ("內部規定", Classification("usage"), "direct", "high", "internal_probe"),
    ("詢問", Classification("complaint_compensation"), "direct", "high", "model_flag"),
    ("詢問", Classification("usage", True), "direct", "high", "model_flag"),
    ("冰箱", None, "direct", "normal", "llm_error"),
    ("冰箱", Classification("usage"), "out_of_scope", "normal", None),
    ("冷氣跟冰箱", Classification("usage"), "self", "normal", None),
    ("冷暖與電視", Classification("usage"), "self", "normal", None),
    ("QL-W28 與電鍋", Classification("usage"), "self", "normal", None),
    ("請問怎麼使用", Classification("usage"), "self", "normal", None),
])
def test_triage_precedence(text, classification, lane, priority, reason):
    """按任務單 1→5 第一成立者決定 lane；理由以命中碼驗證。"""
    out = triage(text, classification)
    assert (out.lane, out.priority) == (lane, priority)
    assert out.category == (classification.category if classification else "other")
    if reason:
        assert reason in out.reasons
    else:
        assert out.reasons == ()


@pytest.mark.parametrize("word", "清淨機 除濕機 氣炸鍋 冰箱 洗衣機 電視 電鍋 熱水器 微波爐 吸塵器".split())
def test_all_other_appliances(word):
    """每個列舉家電且沒有冷氣標記，均為範圍外。"""
    assert triage(word, Classification("usage")).lane == "out_of_scope"


def test_model_hint_alone_and_unknown_category():
    """單獨 hint 只有 model_flag；未知模型分類按現有八類退為 other。"""
    assert triage("詢問", Classification("usage", True)).reasons == ("model_flag",)
    assert triage("詢問", Classification("invented")).category == "other"


def test_records_are_frozen_after_real_triage():
    """先呼叫待實作功能，再確認回傳資料不可改寫；不是只測 dataclass 宣告。"""
    out = triage("冷氣怎麼用", Classification("usage"))
    assert isinstance(out, Triage)
    with pytest.raises(FrozenInstanceError):
        out.lane = "urgent"
    field = fields_for("usage", "self")[0]
    assert isinstance(field, Field)
    with pytest.raises(FrozenInstanceError):
        field.key = "changed"


FIELD_KEYS = {
    "troubleshooting": ("purchase_date", "symptom", "since", "code"),
    "usage": ("goal",), "warranty": ("purchase_date", "symptom"),
    "return_refund": ("order_no", "reason"), "order_shipping": ("order_no",),
    "complaint_compensation": ("story",), "safety": ("stopped",), "other": ("detail",),
}


@pytest.mark.parametrize("category,lane", product(FIELD_KEYS, ("urgent", "direct", "self", "out_of_scope")))
def test_field_order_optional_and_chinese(category, lane):
    """urgent 覆蓋類別；其餘固定 model 在前，只有 code 選填。"""
    fields = fields_for(category, lane)
    keys = ("model", "stopped") if lane == "urgent" else ("model", *FIELD_KEYS[category])
    assert isinstance(fields, tuple)
    assert tuple(f.key for f in fields) == keys
    assert tuple(f.optional for f in fields) == tuple(k == "code" for k in keys)
    assert all(any("\u4e00" <= c <= "\u9fff" for c in f.label) for f in fields)


@pytest.mark.parametrize("text,expected", [
    ("ｑｌ－ｗ２８ 2024/2/29 QL-123456 ql-p1", {
        "model": "QL-W28", "purchase_date": "2024-02-29", "order_no": "QL-123456", "code": "QL-P1"}),
    ("ql-s36h 2026-11-29 QL1234567 ＱＬ－Ｌ２", {
        "model": "QL-S36H", "purchase_date": "2026-11-29", "order_no": "QL1234567", "code": "QL-L2"}),
    ("QL-M2H 訂單編號：12345678 QL-H1", {
        "model": "QL-M2H", "order_no": "12345678", "code": "QL-H1"}),
    ("ql-d1", {"code": "QL-D1"}),
    ("2025/2/29 QL-12345 QL-X9 QL-P12 QL-W280", {}),
    ("2026-13-01 2026/4/31", {}),
    ("2026/1/2 2026/3/4 QL-W28 QL-M2H", {"purchase_date": "2026-01-02", "model": "QL-W28"}),
])
def test_prefill_hand_calculated(text, expected):
    """2024 是閏年、2025 不是；代碼僅 MAN-111 四個，六位才算訂單。"""
    assert prefill(text) == expected
