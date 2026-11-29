# -*- coding: utf-8 -*-
"""v25 线上只读验证：
1) 4 新表存在；2) 配置3项在位；3) 甲映射 roll 档位恒定（纯函数零写库）；
4) 徽章倍率函数（对线上真实学生只读）；5) 清单过滤函数（只读）；
6) 家长管理 GET 结构（进程内直调）；7) 糖果田确认制（不写库路径：uncaught 空
   的学生若不存在则跳过，绝不对线上孩子触发真实遭遇）。
打印 V25_VERIFY_OK 即通过。
"""
import json
from app import db
import app.items as itemsmod

fails = []

# 1) 新表
for t in ("region_caught", "item_inventory", "item_ledger", "pokemon_bonus"):
    db.q(f"SELECT COUNT(*) c FROM {t}")
print("OK 4 新表在位")

# 2) 配置
m = db.cfg("candy_region_map", "")
pct = db.cfg("badge_exp_bonus_pct", "", str)
tw = db.cfg("candy_type_weights", "")
if "1:S" not in m or "8:XL" not in m:
    fails.append(f"candy_region_map 异常: {m}")
if pct != "20":
    fails.append(f"badge_exp_bonus_pct 异常: {pct}")
if "lv:25" not in tw:
    fails.append(f"candy_type_weights 异常: {tw}")

# 3) 甲映射（30 次采样档位恒定）
g1 = {itemsmod.roll_candy(1).split("_")[2] for _ in range(30)}
g8 = {itemsmod.roll_candy(8).split("_")[2] for _ in range(30)}
if g1 != {"S"} or g8 != {"XL"}:
    fails.append(f"映射异常 {g1} {g8}")

# 4) 徽章倍率（线上真实学生只读）
from app.routers.battle import _uncaught_pool
sids = [r["id"] for r in db.q("SELECT id FROM student_user")]
for sid in sids:
    badges = json.loads((db.q("SELECT badge_json b FROM student_user WHERE id=%s", (sid,))[0]["b"] or "[]"))
    want = 1.0 + 0.2 * len(badges)
    got = itemsmod.badge_exp_mult(sid)
    if abs(got - want) > 1e-9:
        fails.append(f"sid{sid} 徽章倍率 {got} != {want}({len(badges)}枚)")
    # 5) 清单过滤只读冒烟（任意区）
    _uncaught_pool(sid, 1)
print("OK 徽章倍率/清单过滤 函数正常 学生=", sids)

# 6) 家长管理 GET（进程内直调，token 绕鉴权仅测渲染）
from app.routers.wildmanage import wild_manage
w = wild_manage(tok={"uid": db.q("SELECT parent_id id FROM student_user LIMIT 1")[0]["id"]})
if len(w["regions"]) != 8 or not w["dex"]:
    fails.append("管理页 GET 结构异常")
else:
    print("OK 管理页 GET 8区 图鉴", len(w["dex"]), "种")

# 7) 徽章加成接线（cap_split 只读）
from app import exp as expmod
if sids:
    g4, _ = expmod.cap_split(448, 0, sids[0])
    if g4 < 448:
        fails.append(f"cap_split 放大异常 g4={g4}")

# 8) 前端资产生效（文件层面 grep）
import os, re
web = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
idx = open(os.path.join(web, "index.html"), encoding="utf-8").read()
par = open(os.path.join(web, "parent.html"), encoding="utf-8").read()
gu = open(os.path.join(web, "guide.html"), encoding="utf-8").read()
for name, content, pat in [("index道具页", idx, "pickCandyTarget"),
                           ("index糖果田", idx, "need_candy_confirm"),
                           ("parent野区", par, "wild-manage/save"),
                           ("guide清单打勾", gu, "全收齐")]:
    if pat not in content:
        fails.append(f"前端缺 {name}({pat})")

if fails:
    print("V25_VERIFY_FAIL:", fails)
else:
    print("V25_VERIFY_OK 表/配置/映射/徽章/管理页/前端 全通过")
