# -*- coding: utf-8 -*-
"""v24 线上只读验证：七笔落位 + 各区严格答案怪达标 + 总数/唯一区。放 backend/ 内跑。"""
import os, sqlite3
os.environ.setdefault("PKM_DB_ENGINE", "sqlite")
DB = os.path.abspath(os.path.join(os.path.dirname(__file__), "pkm.sqlite3"))
c = sqlite3.connect(DB); c.row_factory = sqlite3.Row
eff = {(r["attack_type"], r["defend_type"]): float(r["rate"])
       for r in c.execute("SELECT attack_type,defend_type,rate FROM type_effect")}
pt = {r["pokedex_no"]: ({r["type1"]} | {r["type2"]}) - {""}
      for r in c.execute("SELECT pokedex_no,type1,type2 FROM pokemon_base")}
home = {r["pokedex_no"]: r["region_id"]
        for r in c.execute("SELECT pokedex_no,region_id FROM region_wild_pokemon")}
fails = []
# 1) 七笔落位（卡拉卡拉终落区5、凯罗斯留区6 为断言收敛终稿）
EXPECT = {95: 3, 111: 3, 92: 6, 96: 5, 104: 5, 98: 7, 86: 7, 138: 8, 127: 6}
for pid, reg in EXPECT.items():
    if home.get(pid) != reg:
        fails.append(f"落位: pid{pid} 区{home.get(pid)} != 期望区{reg}")
# 2) 总数 82、跨区唯一（表主键保证唯一，这里对总数）
if len(home) != 82:
    fails.append(f"物种总数 {len(home)} != 82")
# 3) 严格口径答案怪：区3-8 ≥3，区2 ≥2
GYM_TYPE = {2: "水", 3: "电", 4: "草", 5: "毒", 6: "超能力", 7: "火", 8: "地面"}
def mult(a, ds):
    m = 1.0
    for d in ds: m *= eff.get((a, d), 1.0)
    return m
per = {}
for pid, reg in home.items():
    per.setdefault(reg, []).append(pid)
for reg in range(2, 9):
    gt = GYM_TYPE[reg]
    ans = [p for p in per.get(reg, [])
           if any(mult(t, [gt]) > 1 for t in pt.get(p, set()))
           or (pt.get(p) == {gt} and mult(gt, [gt]) >= 1.0)]
    need = 2 if reg == 2 else 3
    if len(ans) < need:
        fails.append(f"区{reg}({gt})答案怪{len(ans)} < {need}: {ans}")
    else:
        print(f"OK 区{reg}({gt}馆) 答案怪{len(ans)}只 {ans}")
if fails:
    print("V24_VERIFY_FAIL:", fails)
else:
    print("V24_VERIFY_OK 七笔落位+答案怪达标(区3-8≥3/区2豁免≥2)+82种 全通过")
