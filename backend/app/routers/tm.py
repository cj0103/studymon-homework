# -*- coding: utf-8 -*-
"""v29 TM/HM 招式学习器：周末抽取 + 道具化使用。

规则：
- 周六、周日各可抽取 1 次（共 16 个招式池，威力 90-150）；
- 获得的 TM 为消耗型道具，对宝可梦使用后消耗；
- 同一只宝可梦不能重复学习同一 TM（已学会则拒绝）；
- 招式学习无上限（known_skill_json），但装备招式上限 4 个（learned_skill_json）。
"""
import datetime as dt
import random
from fastapi import APIRouter, Depends, HTTPException
from .. import db
from ..auth import kid_auth

router = APIRouter()

# TM 池：16 个招式（威力 90-150，各系最强或经典招式）
TM_SKILL_NAMES = [
    # 威力 110-150
    "破坏光线",    # 一般 150
    "飞膝踢",      # 格斗 130
    "舍身冲撞",    # 一般 120
    "日光束",      # 草 120
    "水炮",        # 水 110
    "大字爆炎",    # 火 110
    "打雷",        # 电 110
    "暴风雪",      # 冰 110
    # 威力 90-100
    "地震",        # 地面 100
    "飞踢",        # 格斗 100
    "蟹钳锤",      # 水 100
    "十万伏特",    # 电 90
    "喷射火焰",    # 火 90
    "冰冻光束",    # 冰 90
    "精神强念",    # 超能力 90
    "猛撞",        # 一般 90
]


def _is_weekend() -> bool:
    """判断今天是否周六或周日"""
    return dt.date.today().weekday() >= 5


def _draw_key(sid: int) -> str:
    """生成当日抽取记录的唯一键"""
    today = dt.date.today().isoformat()
    return f"tm_draw_{sid}_{today}"


@router.post("/child/tm/draw")
def draw_tm(tok=Depends(kid_auth)):
    """周末抽取 TM（每天限 1 次）"""
    sid = tok["uid"]
    
    if not _is_weekend():
        raise HTTPException(400, "TM 抽取仅限周六、周日")
    
    # 检查今天是否已抽取
    draw_key = _draw_key(sid)
    existing = db.q("SELECT cfg_value FROM sys_config WHERE cfg_key=%s", (draw_key,))
    if existing:
        raise HTTPException(400, "今天已抽取过，明天再来吧")
    
    # 从 TM 池随机抽取 1 个
    skill_name = random.choice(TM_SKILL_NAMES)
    skill = db.q("SELECT id, skill_name, skill_type, power FROM skill_base WHERE skill_name=%s",
                 (skill_name,))[0]
    
    # 记录抽取（用 sys_config 表存标记，cfg_value 存 skill_id）
    db.x("INSERT INTO sys_config(cfg_key, cfg_value) VALUES(%s, %s)", (draw_key, str(skill["id"])))
    
    # 创建 TM 道具
    now = dt.datetime.now().isoformat()
    db.x("""INSERT INTO tm_item(student_id, skill_id, skill_name, skill_type, power, acquired_at)
            VALUES(%s, %s, %s, %s, %s, %s)""",
         (sid, skill["id"], skill["skill_name"], skill["skill_type"], skill["power"], now))
    
    return {"ok": True, "skill_name": skill["skill_name"], "skill_type": skill["skill_type"],
            "power": skill["power"]}


@router.get("/child/tm/list")
def list_tm(tok=Depends(kid_auth)):
    """获取未使用的 TM 列表"""
    sid = tok["uid"]
    rows = db.q("""SELECT id, skill_id, skill_name, skill_type, power, acquired_at
                   FROM tm_item
                   WHERE student_id=%s AND used_at IS NULL
                   ORDER BY acquired_at DESC""", (sid,))
    return {"items": rows}


@router.post("/child/tm/use")
def use_tm(body: dict, tok=Depends(kid_auth)):
    """使用 TM 道具：对宝可梦学习招式"""
    sid = tok["uid"]
    tm_id = body.get("tm_id")
    mon_id = body.get("mon_id")
    
    if not tm_id or not mon_id:
        raise HTTPException(400, "参数不正确")
    
    # 查询 TM 道具
    tm = db.q("SELECT * FROM tm_item WHERE id=%s AND student_id=%s AND used_at IS NULL",
              (tm_id, sid))[0]
    if not tm:
        raise HTTPException(400, "TM 道具不存在或已使用")
    
    # 查询宝可梦
    mon = db.q("SELECT id, pokedex_no, known_skill_json, learned_skill_json FROM trainer_pokemon "
               "WHERE id=%s AND student_id=%s", (mon_id, sid))[0]
    if not mon:
        raise HTTPException(400, "宝可梦不存在")
    
    import json
    known = json.loads(mon["known_skill_json"] or "[]")
    learned = json.loads(mon["learned_skill_json"] or "[]")
    
    # 检查是否已学会
    if tm["skill_id"] in known:
        raise HTTPException(400, "该宝可梦已学会此招式")
    
    # 加入 known_skill_json（无上限）
    known.append(tm["skill_id"])
    
    # 如果 learned_skill_json 未满 4 个，自动加入装备栏
    if len(learned) < 4:
        learned.append(tm["skill_id"])
    
    # 更新宝可梦
    db.x("UPDATE trainer_pokemon SET known_skill_json=%s, learned_skill_json=%s WHERE id=%s",
         (json.dumps(known), json.dumps(learned), mon_id))
    
    # 标记 TM 已使用
    now = dt.datetime.now().isoformat()
    db.x("UPDATE tm_item SET used_at=%s, used_on_mon_id=%s WHERE id=%s",
         (now, mon_id, tm_id))
    
    return {"ok": True, "skill_name": tm["skill_name"], "mon_id": mon_id,
            "known_count": len(known), "learned_count": len(learned)}