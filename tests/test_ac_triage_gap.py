"""任務 54 背景第 1、2 點：補足水電安全與非冷氣家電分流。"""
import pytest

from core.ac_triage import triage
from core.models import Classification


@pytest.mark.parametrize("text", ["漏下來的水已經到插座邊", "水流到延長線旁邊"])
def test_water_near_power_is_urgent(text):
    """任務 54 背景第 1 點：不同水況描述都須升急件並保留 water_power 原因。"""
    result = triage(text, Classification("troubleshooting"))
    assert (result.lane, result.priority) == ("urgent", "urgent")
    assert "water_power" in result.reasons


@pytest.mark.parametrize("power", ["插座", "插頭", "電線", "開關", "延長線"])
def test_any_water_character_with_existing_power_words(power):
    """任務 54 背景第 1 點：任一水字搭配原有五個電源詞即命中。"""
    result = triage(f"有水靠近{power}", Classification("usage"))
    assert result.lane == "urgent"
    assert "water_power" in result.reasons


def test_drain_pipe_near_socket_is_intentional_safety_false_positive():
    """任務 54 背景第 1 點：排水管未漏仍升急件，是刻意的安全優先誤判。"""
    result = triage("冷氣排水管旁邊有插座，目前沒有漏", Classification("usage"))
    assert result.lane == "urgent"
    assert "water_power" in result.reasons


def test_dripping_without_power_word_is_not_urgent():
    """任務 54 背景第 1 點：只有滴水且沒有電源詞，不觸發水電急件。"""
    result = triage("冷氣有點滴水", Classification("troubleshooting"))
    assert result.lane != "urgent"
    assert "water_power" not in result.reasons


def test_rice_cooker_question_is_out_of_scope():
    """任務 54 背景第 2 點：電子鍋煮飯問題應分流至範圍外。"""
    assert triage("我家的電子鍋煮完飯一直偏硬", Classification("troubleshooting")).lane == "out_of_scope"


@pytest.mark.parametrize("appliance", [
    "電子鍋", "烤箱", "洗碗機", "咖啡機", "電風扇", "暖氣機", "電暖器", "烘衣機",
    "淨水器", "飲水機", "果汁機", "吹風機",
])
def test_added_appliances_and_air_conditioner_scope(appliance):
    """任務 54 背景第 2 點：新增家電均為範圍外，但同句含冷氣則維持範圍內。"""
    assert triage(f"我家的{appliance}怎麼使用", Classification("usage")).lane == "out_of_scope"
    assert triage(f"{appliance}旁邊的冷氣不冷", Classification("troubleshooting")).lane != "out_of_scope"
