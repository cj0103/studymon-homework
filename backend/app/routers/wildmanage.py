# -*- coding: utf-8 -*-
"""v25 家长端 · 区域捕捉管理：每区可捕物种的增/删/换。

- 等级带**不可配**：保存时按本区道馆推荐级自动锚定（上限=推荐级−4，
  带宽3级，区内按入池顺序错开——与 rebuild_wild v6 口径同源）；
- 权重**不再暴露**：清单制下每只只抓一次，权重退化为"未抓怪间的遭遇倾向"，
  保存时按列表顺序自动分配（越靠前越常遇，孩子视角=轮转顺序）；
- 保存跑 app/wildcheck 同源校验：警告**不阻断**（家长是规则的主人），
  返回 warnings 供前端黄字展示。
"""
from fastapi import APIRouter, Depends, HTTPException
from .. import db
from ..auth import parent_auth
from ..wildcheck import check_regions

router = APIRouter()


def _bands_for(rec_level: int, n: int):
    """道馆锚定等级带：区间 [rec-9, rec-4]，n 只怪按序号错开（带宽3级）。
    与 rebuild_wild 同口径：位置低的贴下限、高的贴上限。"""
    lo0, hi0 = rec_level - 9, rec_level - 4
    if n <= 1:
        return [(lo0, lo0 + 2)]
    span = (hi0 - 3) - lo0                       # 起点可错开的步数
    out = []
    for i in range(n):
        off = round(span * i / (n - 1)) if n > 1 else 0
        lo = lo0 + off
        out.append((lo, lo + 2))
    return out


@router.get("/parent/wild-manage")
def wild_manage(tok=Depends(parent_auth)):
    """v25.1 简化：候选池只给"可入池怪"——剔除 ①已在任一区配置的 ②进化链任何
    环节（from/to 都算：终点与中间形态都不该手动入池，中间态由剧情表管）
    ③道馆赠礼神兽 ④野生排除怪（皮卡丘）⑤蛹类。"""
    regs = db.q("SELECT id, region_name, unlock_badge_count FROM region_base ORDER BY id")
    rec = {g["sort"]: g for g in db.q("SELECT sort, recommend_level, gym_name FROM gym_base")}
    dex = {r["pokedex_no"]: r
           for r in db.q("SELECT pokedex_no, name, type1, type2 FROM pokemon_base ORDER BY pokedex_no")}
    # 进化链全环节（含起点/中间/终点）：一律不进候选
    evo_nos = set()
    for e in db.q("SELECT from_no, to_no FROM pkm_evolution"):
        evo_nos.add(e["from_no"]); evo_nos.add(e["to_no"])
    from ..gift import GYM_GIFTS
    from ..wildcheck import WILD_EXCLUDE, PUPAE
    excluded = evo_nos | set(GYM_GIFTS.values()) | WILD_EXCLUDE | PUPAE
    out, in_any_pool = [], set()
    for r in regs:
        rows = db.q("SELECT pokedex_no, min_level, max_level, catch_weight FROM region_wild_pokemon "
                    "WHERE region_id=%s ORDER BY catch_weight DESC, pokedex_no", (r["id"],))
        g = rec.get(r["id"]) or {}
        nos = [x["pokedex_no"] for x in rows]
        in_any_pool.update(nos)
        out.append({"id": r["id"], "name": r["region_name"],
                    "gym": g.get("gym_name", ""), "recommend_level": g.get("recommend_level"),
                    "pokemon": [{"pokedex_no": x["pokedex_no"], "name": dex[x["pokedex_no"]]["name"],
                                 "type1": dex[x["pokedex_no"]]["type1"],
                                 "type2": dex[x["pokedex_no"]]["type2"],
                                 "lo": x["min_level"], "hi": x["max_level"]} for x in rows]})
    # v25.1 已抓口径：抓到后进化→背包落库的是进化后编号，region_caught 原始记录
    # 会"漏勾"。改按进化链回溯：原始种已抓，或其任一进化形态在孩子背包里 → 算已抓
    evo_to = {}                                   # from_no -> [to_no,...]
    for e in db.q("SELECT from_no, to_no FROM pkm_evolution"):
        evo_to.setdefault(e["from_no"], []).append(e["to_no"])

    def _descendants(n):                          # 后代闭包（防环：seen）
        out, stack = set(), [n]
        while stack:
            x = stack.pop()
            for t in evo_to.get(x, ()):
                if t not in out:
                    out.add(t); stack.append(t)
        return out

    caught_stat = {}
    for stu in db.q("SELECT id FROM student_user"):
        lines = {r["pokedex_no"] for r in db.q(
            "SELECT DISTINCT pokedex_no FROM trainer_pokemon WHERE student_id=%s", (stu["id"],))}
        for r in db.q("SELECT region_id, pokedex_no FROM region_caught WHERE student_id=%s", (stu["id"],)):
            rid = r["region_id"]
            eff = {r["pokedex_no"]} | _descendants(r["pokedex_no"])
            if eff & lines:                       # 原始种仍在袋 或 任一后代在袋
                caught_stat[rid] = caught_stat.get(rid, 0) + 1
    # 候选=未入任何区 且 非排除名单（无进化链的野生怪池，151 中约占两成）
    full_dex = [{"pokedex_no": d["pokedex_no"], "name": d["name"],
                 "type1": d["type1"], "type2": d["type2"]}
                for d in dex.values()
                if d["pokedex_no"] not in excluded and d["pokedex_no"] not in in_any_pool]
    return {"regions": out, "dex": full_dex, "caught_stat": caught_stat}


@router.post("/parent/wild-manage/save")
def wild_save(body: dict, tok=Depends(parent_auth)):
    """body: {regions: {rid: [pokedex_no,...]}, force: bool}
    force=False 且有警告 → 不落库，返回 warnings；force=True → 警告照返、照常落库。"""
    regions = body.get("regions") or {}
    if not isinstance(regions, dict) or not regions:
        raise HTTPException(400, "参数不正确")
    specs, plans = {}, {}
    for rid_str, pids in regions.items():
        try:
            rid = int(rid_str)
        except (TypeError, ValueError):
            raise HTTPException(400, f"区域键不正确: {rid_str}")
        if not 1 <= rid <= 8:
            raise HTTPException(400, f"非法区域 {rid}")
        if not isinstance(pids, list) or not pids:
            raise HTTPException(400, f"区{rid} 物种列表为空")
        pids = [int(p) for p in dict.fromkeys(pids)]          # 去重保序
        known = {r["pokedex_no"] for r in db.q(
            "SELECT pokedex_no FROM pokemon_base WHERE pokedex_no IN (%s)"
            % ",".join(["%s"] * len(pids)), pids)}
        bad = [p for p in pids if p not in known]
        if bad:
            raise HTTPException(400, f"区{rid} 存在未知物种: {bad}")
        specs[rid] = pids

    # 跨区唯一检查（清单制下同一物种两区可遇会破坏"每区只抓一次"的确定性）
    allp = [p for ps in specs.values() for p in ps]
    dup = {p for p in allp if allp.count(p) > 1}
    warns = [f"物种 {p} 同时出现在多个区（重复遭遇）" for p in sorted(dup)] if dup else []
    warns += check_regions(specs)

    if warns and not body.get("force"):
        return {"saved": False, "warnings": warns}

    # 落库：等级带按道馆推荐级自动锚定；权重按列表顺序分配（首位×4 递减，保底1）
    rec = {g["sort"]: int(g["recommend_level"])
           for g in db.q("SELECT sort, recommend_level FROM gym_base")}
    n_total = 0
    for rid, pids in specs.items():
        bands = _bands_for(rec.get(rid, 20), len(pids))
        db.x("DELETE FROM region_wild_pokemon WHERE region_id=%s", (rid,))
        n = len(pids)
        for i, pid in enumerate(pids):
            lo, hi = bands[i]
            w = max(1, 4 - i * 3 // max(1, n - 1)) if n > 1 else 4
            db.x("INSERT INTO region_wild_pokemon(region_id,pokedex_no,min_level,max_level,catch_weight) "
                 "VALUES(%s,%s,%s,%s,%s)", (rid, pid, lo, hi, w))
            n_total += 1
    return {"saved": True, "warnings": warns, "rows": n_total}
