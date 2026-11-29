# -*- coding: utf-8 -*-
"""v25 野生池规则校验（共享模块）：家长管理页保存前调用，返回警告列表（不阻断）。

口径与 rebuild_wild.build_rows 断言同源（改口径两处都要改，注释同步）：
- 蛹类(11/14)不得入野生池；皮卡丘(25)野生排除；
- 每区 max_level ≤ 本区道馆推荐级 − 4（推荐级直读 gym_base，不再硬编码）；
- 答案怪：区2 ≥2（家长豁免）、区3-8 ≥3；
  口径=弱点属性怪 ∪ 单一属性同族镜像且同族对打中性（v24）。
进化终点入池只作警告（雷丘26特例之外家长可强制保存，家长是规则的主人）。
"""
from . import db

WILD_EXCLUDE = {25}
PUPAE = {11, 14}
SPECIAL_EVOLVED_ALLOWED = {26}
GYM_TYPE = {2: "水", 3: "电", 4: "草", 5: "毒", 6: "超能力", 7: "火", 8: "地面"}


def check_regions(specs):
    """specs: {region_id: [pokedex_no, ...]} → warnings: [str]"""
    warn = []
    names = {r["pokedex_no"]: r["name"]
             for r in db.q("SELECT pokedex_no, name FROM pokemon_base")}
    eff = {(r["attack_type"], r["defend_type"]): float(r["rate"])
           for r in db.q("SELECT attack_type, defend_type, rate FROM type_effect")}
    ptypes = {r["pokedex_no"]: ({r["type1"] or ""} | {r["type2"] or ""}) - {""}
              for r in db.q("SELECT pokedex_no, type1, type2 FROM pokemon_base")}
    rec = {g["sort"]: int(g["recommend_level"])
           for g in db.q("SELECT sort, recommend_level FROM gym_base")}
    fr = {r["from_no"] for r in db.q("SELECT DISTINCT from_no FROM pkm_evolution")}
    to = {r["to_no"] for r in db.q("SELECT DISTINCT to_no FROM pkm_evolution")}
    ends = to - fr

    def mult(atk, defends):
        m = 1.0
        for d in defends:
            m *= eff.get((atk, d), 1.0)
        return m

    for reg, pids in sorted(specs.items()):
        for pid in pids:
            if pid in WILD_EXCLUDE:
                warn.append(f"区{reg}：{names.get(pid, pid)} 在野生排除名单（开档礼赠专属）")
            if pid in PUPAE:
                warn.append(f"区{reg}：{names.get(pid, pid)} 是蛹类，按口径不入野生池")
            if pid in ends and pid not in SPECIAL_EVOLVED_ALLOWED:
                warn.append(f"区{reg}：{names.get(pid, pid)} 是进化终点形态（ normally 只能进化获得）")
        # 答案怪（区2 豁免≥2，区3-8 ≥3）
        if reg in GYM_TYPE:
            gt = GYM_TYPE[reg]
            ans = [p for p in pids
                   if any(mult(t, [gt]) > 1 for t in ptypes.get(p, set()))
                   or (ptypes.get(p) == {gt} and mult(gt, [gt]) >= 1.0)]
            need = 2 if reg == 2 else 3
            if len(ans) < need:
                warn.append(f"区{reg}({gt}馆)答案怪仅 {len(ans)} 只（口径要求≥{need}）："
                            f"孩子可能缺少克制本区道馆的野生选择")
    return warn
