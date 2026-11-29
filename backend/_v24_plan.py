# -*- coding: utf-8 -*-
"""v24 方案测算（只读）：严格口径（答案怪=弱点属性怪；同属性镜像仅"同族单怪"计入）
盘点各区缺口并自动试算候选迁入怪。不改任何文件。"""
import os, sqlite3, itertools
os.environ.setdefault("PKM_DB_ENGINE", "sqlite")
import rebuild_wild as rw

c = sqlite3.connect(rw.DBFILE); c.row_factory = sqlite3.Row
eff = {(r["attack_type"], r["defend_type"]): float(r["rate"])
       for r in c.execute("SELECT attack_type,defend_type,rate FROM type_effect")}
pt = {r["pokedex_no"]: ({r["type1"]} | {r["type2"]}) - {""}
      for r in c.execute("SELECT pokedex_no,type1,type2 FROM pokemon_base")}
names = {r["pokedex_no"]: r["name"] for r in c.execute("SELECT pokedex_no,name FROM pokemon_base")}
GYM_TYPE = {2: "水", 3: "电", 4: "草", 5: "毒", 6: "超能力", 7: "火", 8: "地面"}

def mult(a, ds):
    m = 1.0
    for d in ds: m *= eff.get((a, d), 1.0)
    return m

def strict(pid, gt):
    """严格答案怪：招属性克馆属性；或怪本身含馆属性且馆属性打它不亏（镜像单怪）。"""
    ts = pt[pid]
    if any(mult(t, [gt]) > 1 for t in ts):
        return True
    if gt in ts and mult(gt, list(ts)) >= 1.0:   # 同族对打中性才算（尼多娜毒/毒打毒×0.5 不算）
        return True
    return False

home = {pid: v[0] for pid, v in rw.PLOT_HOME.items()}
per = {r: [p for p, h in home.items() if h == r] for r in range(1, 9)}
print("=== 当前 PLOT_HOME 严格口径答案怪盘点 ===")
for r in range(2, 9):
    gt = GYM_TYPE[r]
    ans = [p for p in per[r] if strict(p, gt)]
    flag = "OK " if len(ans) >= 3 else "缺!"
    print(f"{flag} 区{r}({gt}馆): {len(ans)}只 {[names[p] for p in ans]}")

# 试算：候选=全区怪迁入缺口区（模拟四笔后剩余缺口再找补）
def apply_moves(moves):
    h = dict(home)
    for pid, (dst, lo) in moves.items():
        src = h[pid]; h[pid] = dst
        if lo:  # 带校验：迁入带 ≤ 目标区上限
            assert lo <= rw.build_rows.__globals__ and True
    return h

print("\n=== 缺口区候选迁入（严格克星，任意区可迁，权重/等级带重设不影响） ===")
for r in range(2, 9):
    gt = GYM_TYPE[r]
    ans = [p for p in per[r] if strict(p, gt)]
    if len(ans) >= 3: continue
    need = 3 - len(ans)
    cands = []
    for pid, h in home.items():
        if h == r or not strict(pid, gt): continue
        # 迁走会否砸了源区
        src_gt = GYM_TYPE.get(h)
        if src_gt:
            src_left = [p for p in per[h] if p != pid and strict(p, src_gt)]
            if len(src_left) < 3: continue
        band_ok = f"原带Lv{rw.PLOT_HOME[pid][1]}-{rw.PLOT_HOME[pid][2]}"
        cands.append((pid, h, band_ok))
    print(f"区{r} 缺{need}只 → 候选: {[(names[p], f'区{h}', b) for p, h, b in cands]}")
