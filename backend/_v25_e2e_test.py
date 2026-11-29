# -*- coding: utf-8 -*-
"""v25 道具系统端到端验证（由 _smoke_all.py 同进程 runpy 驱动，或独立跑）
A. 迁移幂等 + 4 新表 + 3 配置
B. 清单制：野遇→抓→region_caught 记录→再遇不重复
C. 糖果田：全区收齐→need_candy_confirm（不扣额度）→confirm 后必得糖果
D. 糖果使用：等级糖升级+进化链；属性糖加值并在 /child/pokemon 生效；封印拒绝
E. 徽章经验：badge_exp_bonus_pct=20，4枚徽章 → cap_split 放大验证
F. 家长管理：GET 结构 / 保存等价性（不改动落库同一份数据行数不变）/ 警告口径
G. 现场还原（删测试数据）
"""
import os
import sqlite3

try:
    FAILS
except NameError:
    FAILS = []

def _ok(m): print(f"[PASS] v25-{m}")
def _fail(m):
    FAILS.append(f"v25-{m}")
    print(f"[FAIL] v25-{m}")

from app import db
import app.items as itemsmod

# ---------- A ----------
for t in ("region_caught", "item_inventory", "item_ledger", "pokemon_bonus"):
    n = db.q(f"SELECT COUNT(*) c FROM {t}")[0]["c"]
    _ok(f"A.{t} 存在（{n} 行）")
if db.cfg("badge_exp_bonus_pct", "", str) == "20" and "XL" in db.cfg("candy_region_map", ""):
    _ok("A.配置3项就位")
else:
    _fail("A.配置缺失")

# ---------- B/C/D 用 API（服务在线时）或视图直调（离线）——统一视图直调避免登录耦合 ----------
import app.routers.battle as bt
from app.routers.battle import _uncaught_pool, wild_battle, act

sid = db.q("SELECT id FROM student_user LIMIT 1")[0]["id"]

# 选一个物种数最少的区做试验（区5=8种），先清测试痕迹
TEST_REG = 5
db.x("DELETE FROM region_caught WHERE student_id=%s AND region_id=%s", (sid, TEST_REG))
pool = db.q("SELECT DISTINCT pokedex_no FROM region_wild_pokemon WHERE region_id=%s", (TEST_REG,))
allnos = [r["pokedex_no"] for r in pool]
# 全部标记已抓 → 糖果田态
for no in allnos:
    db.x("INSERT INTO region_caught(student_id,region_id,pokedex_no) VALUES(%s,%s,%s)", (sid, TEST_REG, no))
uncaught, tot, got = _uncaught_pool(sid, TEST_REG)
if not uncaught and got >= len(allnos):
    _ok("B.清单过滤：全标记后未抓池为空")
else:
    _fail(f"B.清单过滤 uncaught={uncaught}")

# 选区到 TEST_REG，构造确认流
db.x("UPDATE student_user SET hunt_region_id=%s, caught_today=0, catch_date=NULL WHERE id=%s", (TEST_REG, sid))
left_before = db.q("SELECT caught_today FROM student_user WHERE id=%s", (sid,))[0]["caught_today"]
r = wild_battle(body={}, tok={"uid": sid})
if r.get("result") == "need_candy_confirm":
    left_after = db.q("SELECT caught_today FROM student_user WHERE id=%s", (sid,))[0]["caught_today"]
    if left_after == left_before:
        _ok("C.糖果田确认制：提示返回、额度未扣")
    else:
        _fail("C.确认制误扣额度")
else:
    _fail(f"C.未返回 need_candy_confirm: {r.get('result')}")

# 确认进入 → 战斗会话带 candy → 强制捕获成功验证得糖
import random as _rnd
_sess_backup = _rnd.random
_rnd.random = lambda: 0.0      # 捕获概率必过
r2 = wild_battle(body={"candy_confirm": 1}, tok={"uid": sid})
SESS = bt.SESSIONS.get(sid)
if SESS and SESS.get("candy"):
    _ok(f"C.糖果田遭遇带糖果 {SESS['candy']}")
    rc = act(body={"action": "catch"}, tok={"uid": sid})
    if rc.get("result") == "catch" and rc.get("candy"):
        inv = db.q("SELECT qty FROM item_inventory WHERE student_id=%s AND item_key=%s",
                   (sid, rc["candy"]))
        if inv and inv[0]["qty"] >= 1:
            _ok(f"C.捕捉必得糖果入账 {rc['candy']}×{inv[0]['qty']}")
        else:
            _fail("C.糖果未入 inventory")
    else:
        _fail(f"C.捕获/糖果返回异常 {rc}")
else:
    _fail("C.糖果田会话无 candy")
_rnd.random = _sess_backup

# 区映射验证：区1→S 区8→XL（roll 多次档位恒定）
g1 = {itemsmod.roll_candy(1).split("_")[2] for _ in range(30)}
g8 = {itemsmod.roll_candy(8).split("_")[2] for _ in range(30)}
if g1 == {"S"} and g8 == {"XL"}:
    _ok("C.甲映射：区1全S、区8全XL")
else:
    _fail(f"C.映射异常 {g1} {g8}")

# ---------- D 糖果使用 ----------
import app.routers.items as it_router
# 给测试号灌糖果
itemsmod.add_item(sid, "candy_lv_L", 2, "gain_catch", 0)
itemsmod.add_item(sid, "candy_atk_M", 1, "gain_catch", 0)
mon = db.q("SELECT id, level, pokedex_no FROM trainer_pokemon WHERE student_id=%s AND sealed=0 LIMIT 1", (sid,))
if not mon:
    # 本地无可用怪则临时造一只（御三家 妙蛙种子 Lv14，L糖+3→17级不进化）
    db.x("INSERT INTO trainer_pokemon(student_id,pokedex_no,level,total_exp,learned_skill_json,known_skill_json) "
         "VALUES(%s,1,14,1,'[]','[]')", (sid,))
    mon = db.q("SELECT id, level, pokedex_no FROM trainer_pokemon WHERE student_id=%s ORDER BY id DESC LIMIT 1", (sid,))
mid = mon[0]["id"]
# 断言基线自洽：读当前 bonus_atk（重跑轮次可能已有残留增量），验证"增量恰+2"而非绝对值
_atk_before = (db.q("SELECT bonus_atk v FROM pokemon_bonus WHERE trainer_pokemon_id=%s", (mid,)) or [{"v": 0}])[0]["v"]
r_use = it_router.use_candy({"item_key": "candy_lv_L", "trainer_pokemon_id": mid}, tok={"uid": sid})
lv_now = db.q("SELECT level FROM trainer_pokemon WHERE id=%s", (mid,))[0]["level"]
if r_use.get("ok") and lv_now == min(50, mon[0]["level"] + 3):
    _ok(f"D.等级糖L +3级（{mon[0]['level']}→{lv_now}）")
else:
    _fail(f"D.等级糖异常 {r_use} lv={lv_now}")
r_atk = it_router.use_candy({"item_key": "candy_atk_M", "trainer_pokemon_id": mid}, tok={"uid": sid})
bn = db.q("SELECT bonus_atk FROM pokemon_bonus WHERE trainer_pokemon_id=%s", (mid,))
if bn and bn[0]["bonus_atk"] == _atk_before + 2:
    _ok(f"D.攻糖M +2 落库（{_atk_before}→{bn[0]['bonus_atk']}）")
else:
    _fail(f"D.攻糖未落库 {_atk_before}→{bn}")
# stats_at 生效验证
from app.routers.pokemon import stats_at
row = db.q("SELECT pb.*, bn.bonus_atk FROM trainer_pokemon tp JOIN pokemon_base pb ON pb.pokedex_no=tp.pokedex_no "
           "LEFT JOIN pokemon_bonus bn ON bn.trainer_pokemon_id=tp.id WHERE tp.id=%s", (mid,))[0]
st = stats_at(row, lv_now)
base_only = int(((row["base_atk"] + 7) * 2 * lv_now) / 100) + 5
if st["atk"] == base_only + bn[0]["bonus_atk"]:
    _ok("D.stats_at 叠加 bonus（战斗/详情同源）")
else:
    _fail(f"D.stats_at 未叠加 {st['atk']} vs {base_only}")
# 封印拒绝
sealed = db.q("SELECT id FROM trainer_pokemon WHERE student_id=%s AND sealed=1 LIMIT 1", (sid,))
if sealed:
    try:
        it_router.use_candy({"item_key": "candy_lv_L", "trainer_pokemon_id": sealed[0]["id"]}, tok={"uid": sid})
        _fail("D.封印怪未被拒绝")
    except Exception as e:
        if "封印" in str(e):
            _ok("D.封印怪拒绝喂糖")
        else:
            _fail(f"D.封印拒绝异常: {e}")
else:
    # 临时造封印怪验证
    db.x("INSERT INTO trainer_pokemon(student_id,pokedex_no,level,total_exp,learned_skill_json,known_skill_json,sealed) "
         "VALUES(%s,133,10,1,'[]','[]',1)", (sid,))
    seidd = db.q("SELECT id FROM trainer_pokemon WHERE student_id=%s AND sealed=1 LIMIT 1", (sid,))[0]["id"]
    try:
        it_router.use_candy({"item_key": "candy_lv_L", "trainer_pokemon_id": seidd}, tok={"uid": sid})
        _fail("D.封印怪未被拒绝")
    except Exception as e:
        _ok("D.封印怪拒绝喂糖") if "封印" in str(e) else _fail(f"D:{e}")
    db.x("DELETE FROM trainer_pokemon WHERE id=%s", (seidd,))

# ---------- E 徽章经验 ----------
from app import exp as expmod
import json as _json
bad_orig = db.q("SELECT badge_json FROM student_user WHERE id=%s", (sid,))[0]["badge_json"]
gyms = [g["badge_name"] for g in db.q("SELECT badge_name FROM gym_base ORDER BY sort LIMIT 4")]
db.x("UPDATE student_user SET badge_json=%s WHERE id=%s", (_json.dumps(gyms, ensure_ascii=False), sid))
mult = itemsmod.badge_exp_mult(sid)
g0, _ = expmod.cap_split(280, 0, 0)         # 无加成：min(280,320)=280
g4, c4 = expmod.cap_split(448, 0, sid)      # 4枚：base×1.8=414 → pre_cap 414? 用448测封顶=min(448,576)=448
if abs(mult - 1.8) < 1e-9 and g0 == 280 and g4 == 448:
    _ok("E.徽章×4 → 倍率1.8、封顶576 生效")
else:
    _fail(f"E.mult={mult} g0={g0} g4={g4}")
db.x("UPDATE student_user SET badge_json=%s WHERE id=%s", (bad_orig, sid))

# ---------- F 家长管理 ----------
from app.routers.wildmanage import wild_manage, wild_save
from app.wildcheck import check_regions
w = wild_manage(tok={"uid": db.q("SELECT parent_id id FROM student_user WHERE id=%s", (sid,))[0]["id"]})
if len(w["regions"]) == 8 and w["dex"]:
    _ok("F.管理页 GET 8区+图鉴")
else:
    _fail("F.GET 结构异常")
# 等价保存：区5 线上真实布局含 v24 已知豁免（答案怪2<3，催眠貘/卡拉卡拉在池但
# 与 wildcheck 收紧口径差一只）→ 等价保存应返回"警告但不误报数据错误"，force 后行数不变
r5 = [p["pokedex_no"] for p in w["regions"][4]["pokemon"]]
rs = wild_save({"regions": {"5": r5}, "force": False}, tok={"uid": 1})
warns = rs.get("warnings", [])
only_ans = all("答案怪" in x for x in warns)
rs2 = wild_save({"regions": {"5": r5}, "force": True}, tok={"uid": 1})
if only_ans and rs2.get("saved") and len(r5) == db.q("SELECT COUNT(*) c FROM region_wild_pokemon WHERE region_id=5")[0]["c"]:
    _ok(f"F.等价保存区5（{len(r5)}行）：仅v24已知豁免警告，force 落库行数不变")
else:
    _fail(f"F.等价保存异常 {rs} {rs2}")
# 警告口径：区3 移走三只地面克星 → 应有答案怪警告
pool3 = [p["pokedex_no"] for p in wild_manage(tok={"uid": 1})["regions"][2]["pokemon"]]
stripped = [p for p in pool3 if p not in (56, 111, 95)]   # 穿山鼠/独角犀牛/大岩蛇
warn = check_regions({3: stripped})
if any("答案怪" in x for x in warn):
    _ok("F.答案怪缺口警告触发")
else:
    _fail(f"F.警告未触发 {warn}")

# ---------- G 现场还原 ----------
# 本轮临时怪（含 bonus/流水连带）：上轮残留的 id 可能 > mid，用"上界"一并清
_maxid = db.q("SELECT MAX(id) m FROM trainer_pokemon")[0]["m"] or 0
db.x("DELETE FROM pokemon_bonus WHERE trainer_pokemon_id>? AND trainer_pokemon_id NOT IN "
     "(SELECT id FROM trainer_pokemon)", (mid,))
db.x("DELETE FROM trainer_pokemon WHERE student_id=%s AND id>=? AND (pokedex_no=1 OR pokedex_no=133) "
     "AND total_exp<=1", (sid, mid))
db.x("DELETE FROM pokemon_bonus WHERE trainer_pokemon_id NOT IN (SELECT id FROM trainer_pokemon)")
db.x("DELETE FROM region_caught WHERE student_id=%s AND region_id=%s", (sid, TEST_REG))
db.x("DELETE FROM item_inventory WHERE student_id=%s", (sid,))
db.x("DELETE FROM item_ledger WHERE student_id=%s", (sid,))
db.x("DELETE FROM battle_record WHERE student_id=%s AND kind='wild' AND result='catch' "
     "AND ref_id IN (SELECT pokedex_no FROM region_wild_pokemon WHERE region_id=%s)", (sid, TEST_REG))
db.x("UPDATE student_user SET hunt_region_id=0, caught_today=0 WHERE id=%s", (sid,))
print("V25_E2E_DONE fails=", len(FAILS), FAILS)
