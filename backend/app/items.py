# -*- coding: utf-8 -*-
"""v25 道具引擎：糖果（来源=糖果田捕捉必得）与徽章经验加成。

- item_key 命名：candy_{type}_{grade}，type∈lv/atk/def/spd/hp，grade∈S/M/L/XL
  数值：S+1 / M+2 / L+3 / XL+5（等级糖=直接升级走 exp_floor；属性糖=实际属性点）
- 档位=地区绑定（家长可调）：candy_region_map=1:S,2:S,3:M,4:M,5:L,6:L,7:XL,8:XL（甲映射）
- 类型抽取（家长可调）：candy_type_weights=lv:25,atk:19,def:19,spd:19,hp:18
- 徽章经验：badge_exp_bonus_pct=20 → 每日经验基数与封顶 ×(1+0.20×徽章数)
- 使用规则：封印中的怪不可喂糖（激活后方可）；每笔收支记 item_ledger
"""
import random
from . import db

GRADE_VALUE = {"S": 1, "M": 2, "L": 3, "XL": 5}
CANDY_TYPES = {"lv": "等级糖果", "atk": "攻击糖果", "def": "防御糖果",
               "spd": "速度糖果", "hp": "体力糖果"}
CANDY_GRADES = ["S", "M", "L", "XL"]


def parse_map() -> dict:
    """region_id → grade（甲映射，家长端 sys_config 可改）"""
    raw = db.cfg("candy_region_map", "1:S,2:S,3:M,4:M,5:L,6:L,7:XL,8:XL")
    out = {}
    for pair in raw.split(","):
        try:
            k, v = pair.split(":")
            if v.strip() in GRADE_VALUE:
                out[int(k)] = v.strip()
        except ValueError:
            continue
    return out


def roll_candy(region_id: int) -> str:
    """糖果田产出：档位=区映射（区外兜底 M），类型按权重抽取。返回 item_key。"""
    grade = parse_map().get(region_id, "M")
    raw = db.cfg("candy_type_weights", "lv:25,atk:19,def:19,spd:19,hp:18")
    keys, ws = [], []
    for pair in raw.split(","):
        try:
            k, w = pair.split(":")
            if k in CANDY_TYPES:
                keys.append(k)
                ws.append(float(w))
        except ValueError:
            continue
    if not keys:
        keys, ws = ["lv"], [1]
    t = random.choices(keys, weights=ws)[0]
    return f"candy_{t}_{grade}"


def add_item(sid: int, item_key: str, delta: int, reason: str, ref_id: int = 0):
    """道具增减（写即生效）：存量 UPSERT + 流水。delta<0 时扣不够则抛 ValueError。"""
    rows = db.q("SELECT id, qty FROM item_inventory WHERE student_id=%s AND item_key=%s",
                (sid, item_key))
    if rows:
        if delta < 0 and rows[0]["qty"] + delta < 0:
            raise ValueError("糖果数量不足")
        db.x("UPDATE item_inventory SET qty=qty+%s, update_time=NOW() WHERE id=%s",
             (delta, rows[0]["id"]))
    else:
        if delta < 0:
            raise ValueError("糖果数量不足")
        db.x("INSERT INTO item_inventory(student_id,item_key,qty) VALUES(%s,%s,%s)",
             (sid, item_key, delta))
    db.x("INSERT INTO item_ledger(student_id,item_key,delta,reason,ref_id) VALUES(%s,%s,%s,%s,%s)",
         (sid, item_key, delta, reason, ref_id))


def badge_exp_mult(sid: int) -> float:
    """徽章经验倍率：1 + pct/100 × 徽章数（pct=badge_exp_bonus_pct，家长可调）。"""
    import json
    pct = db.cfg("badge_exp_bonus_pct", "20", int)
    if pct <= 0:
        return 1.0
    rows = db.q("SELECT badge_json FROM student_user WHERE id=%s", (sid,))
    try:
        n = len(json.loads(rows[0]["badge_json"] or "[]")) if rows else 0
    except (ValueError, TypeError):
        n = 0
    return 1.0 + pct / 100 * n


def candy_display(sid: int) -> list:
    """道具页展示：存量>0 的糖果按 类型×档位 汇总。"""
    rows = db.q("SELECT item_key, qty FROM item_inventory WHERE student_id=%s AND qty>0 "
                "ORDER BY item_key", (sid,))
    out = []
    for r in rows:
        parts = r["item_key"].split("_")
        if len(parts) != 3:
            continue
        t, g = parts[1], parts[2]
        out.append({"item_key": r["item_key"], "qty": r["qty"], "type": t, "grade": g,
                    "type_cn": CANDY_TYPES.get(t, t), "grade_cn": f"{g}(+{GRADE_VALUE.get(g, '?')})",
                    "value": GRADE_VALUE.get(g, 0)})
    return out
