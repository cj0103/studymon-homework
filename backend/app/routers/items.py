# -*- coding: utf-8 -*-
"""v25 道具接口（孩子端）：道具总览（徽章+糖果）/ 使用糖果 / 流水。

使用规则：
- 等级糖果：exp_floor 直改通道 +N 级（与 v10 经验包同构），自动触发学招回填与进化；
- 属性糖果：pokemon_bonus 增量列 +N 实际属性点；HP 糖同步抬当前 HP；
- 封印中的怪不可喂糖（连击激活后方可）；
- 每笔扣库存+记 item_ledger，账目可查。
"""
import json
from fastapi import APIRouter, Depends, HTTPException
from .. import db
from ..auth import kid_auth
from .. import items as itemsmod

router = APIRouter()


@router.get("/child/items")
def my_items(tok=Depends(kid_auth)):
    sid = tok["uid"]
    stu = db.q("SELECT badge_json FROM student_user WHERE id=%s", (sid,))[0]
    badges = json.loads(stu["badge_json"] or "[]")
    gyms = db.q("SELECT gym_name, badge_name, sort FROM gym_base ORDER BY sort")
    pct = db.cfg("badge_exp_bonus_pct", "20", int)
    gym_badges = [{"gym_name": g["gym_name"], "badge_name": g["badge_name"],
                   "got": g["badge_name"] in badges} for g in gyms]
    ledger = db.q("SELECT item_key, delta, reason, create_time FROM item_ledger "
                  "WHERE student_id=%s ORDER BY id DESC LIMIT 20", (sid,))
    for r in ledger:
        parts = r["item_key"].split("_")
        r["name_cn"] = (itemsmod.CANDY_TYPES.get(parts[1], "") + parts[2]) if len(parts) == 3 else r["item_key"]
    return {"candies": itemsmod.candy_display(sid),
            "badges": gym_badges, "badge_count": len(badges),
            "badge_pct_each": pct, "badge_pct_total": pct * len(badges),
            "ledger": ledger}


@router.post("/child/items/use")
def use_candy(body: dict, tok=Depends(kid_auth)):
    sid = tok["uid"]
    item_key = (body.get("item_key") or "").strip()
    try:
        tid = int(body.get("trainer_pokemon_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "参数不正确")
    parts = item_key.split("_")
    if len(parts) != 3 or parts[0] != "candy" or parts[1] not in itemsmod.CANDY_TYPES \
            or parts[2] not in itemsmod.GRADE_VALUE:
        raise HTTPException(400, "未知的糖果")
    grade, value = parts[2], itemsmod.GRADE_VALUE[parts[2]]
    ctype = parts[1]

    rows = db.q("SELECT tp.*, pb.name, pb.exp_group FROM trainer_pokemon tp "
                "JOIN pokemon_base pb ON pb.pokedex_no=tp.pokedex_no "
                "WHERE tp.id=%s AND tp.student_id=%s", (tid, sid))
    if not rows:
        raise HTTPException(404, "这只宝可梦不是你的")
    mon = rows[0]
    if mon.get("sealed"):
        raise HTTPException(400, f"{mon['name']} 还在封印中，连续打卡满7天激活后才能吃糖哦")

    result = {"name": mon["name"], "type": ctype, "grade": grade, "value": value}
    if ctype == "lv":
        # 等级糖果：门槛直改（同 v10 经验包通道，不吃追赶加成、不产生 exp_log 噪音）
        from .. import exp as expmod
        new_lv = min(50, mon["level"] + value)
        if new_lv <= mon["level"]:
            raise HTTPException(400, "已经满级（Lv50）啦")
        floor = expmod.exp_floor(mon["exp_group"] or "medium", new_lv)
        db.x("UPDATE trainer_pokemon SET total_exp=MAX(total_exp,%s), level=%s WHERE id=%s",
             (floor, new_lv, tid))
        result.update({"level_before": mon["level"], "level": new_lv})
        # 升级→已学袋回填 + 进化判定（与 exp.apply_exp 同链路）
        if new_lv > mon["level"]:
            from .. import skills as skillmod
            skillmod.ensure_known(tid, mon["pokedex_no"], new_lv,
                                  mon.get("known_skill_json"), mon.get("learned_skill_json"))
            from .. import evolve
            result["evolved_to"] = evolve.maybe_evolve(tid)
    else:
        col = {"hp": "bonus_hp", "atk": "bonus_atk", "def": "bonus_def", "spd": "bonus_spd"}[ctype]
        cur = db.q(f"SELECT {col} v FROM pokemon_bonus WHERE trainer_pokemon_id=%s", (tid,))
        if cur:
            db.x(f"UPDATE pokemon_bonus SET {col}={col}+%s, update_time=NOW() WHERE trainer_pokemon_id=%s",
                 (value, tid))
        else:
            db.x(f"INSERT INTO pokemon_bonus(trainer_pokemon_id,{col}) VALUES(%s,%s)", (tid, value))
        result.update({"stat": col.replace("bonus_", ""), "bonus_before": cur[0]["v"] if cur else 0,
                       "bonus_after": (cur[0]["v"] if cur else 0) + value})

    try:
        itemsmod.add_item(sid, item_key, -1, "use", tid)
    except ValueError:
        raise HTTPException(400, "这颗糖果已经用完了，换一种吧")
    result["ok"] = True
    return result
