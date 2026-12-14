# -*- coding: utf-8 -*-
"""周末战斗：道馆挑战 / 野生遭遇与捕获。
战斗增益（buff）与异常状态均仅存内存会话，从不落库；战斗不产经验；道馆胜利发徽章。
v3：状态异常子系统（中毒/麻痹/睡眠/烧伤/冰冻/混乱）+ 变化招效果处理器。
v5a：出手顺序遵照原作——先制招(priority)>速度(spd，麻痹减半)>同速随机；
     先手击杀则对手本回合失去行动（我方被先手击杀时走换人/败北结算）。
v5b：PP 体力系统——每招每场限用 max_pp 次（skill_base 按威力归档），会话内扣减；
     我方换人上场时该只 PP 全部回满（原作"换人 PP 独立"的儿童化简化）；
     对方 AI 选招剔除吸血类（防孩子面对无限吸盾，单向体验）。
v25：图鉴清单制——每区每怪首捕成功后永久退出该区野生池（region_caught）；
     全区收齐后进该区=糖果田：遭遇该区已抓怪轮转，捕捉必得糖果（档位=区映射）；
     重复捕捉经验包（v10）停用，价值由糖果承接（规则不叠加，避免双重奖励）。
v26：战斗中换人（action=switch，主动轮换：换下者身上攻/防增减益与异常状态
     自动跟随该只、保留到本场战斗结束，换上场者 PP 回满；对方趁机反击一次）；
     待机（action=wait，仅自身处于负面状态时可用——中毒/麻痹/睡眠/冰冻/混乱，
     本回合不出招、让对方先打）；战斗精灵图换 gen4 黑白像素风（前端实现）。
"""
import datetime as dt
import json
import random
import uuid
from fastapi import APIRouter, Depends, HTTPException
from .. import db
from ..auth import kid_auth
from .. import items as itemsmod
from .pokemon import stats_at, learnable


def _chain_adj():
    """进化图双向邻接 + 传递闭包缓存（v25.1c 已抓口径三层兜底共用）。"""
    evo_to, evo_from = {}, {}
    for e in db.q("SELECT from_no, to_no FROM pkm_evolution"):
        evo_to.setdefault(e["from_no"], []).append(e["to_no"])
        evo_from.setdefault(e["to_no"], []).append(e["from_no"])
    cache = {}

    def closure(n, adj):                          # 进化图已验证无环
        key = (n, id(adj))
        if key not in cache:
            out, stack = set(), [n]
            while stack:
                x = stack.pop()
                for t in adj.get(x, ()):
                    if t not in out:
                        out.add(t); stack.append(t)
            cache[key] = out
        return cache[key]
    return evo_to, evo_from, closure


def _caught_effective(sid, region_id, pool_nos, bag_lines=None):
    """v25.1c 清单制"已捕"集合——糖果田判定与图鉴/管理页显示**唯一口径**。
    两层信号，任一命中即算已捕：
     ① region_caught 清单记录——捕捉事件的**持久证据**，孩子抓到后进化/放生
        都不丢（糖果田判定的主依据，不依赖背包现值）；
     ② 背包现值——池内种自身在袋，或袋中有它的**后代**（抓到后进化：绿毛虫
        记录丢失但巴大蝶在袋），或袋中有它的**祖先**（v25 上线前赠礼入袋等
        人造记录，从未野外复捕因而不回填清单）。
    返回 (已捕编号集合, 池行数)。"""
    pool = db.q("SELECT pokedex_no, min_level, max_level, catch_weight FROM region_wild_pokemon "
                "WHERE region_id=%s", (region_id,))
    if pool_nos is None:
        pool_nos = {p["pokedex_no"] for p in pool}
    if bag_lines is None:
        bag_lines = {r["pokedex_no"] for r in db.q(
            "SELECT DISTINCT pokedex_no FROM trainer_pokemon WHERE student_id=%s", (sid,))}
    caught = {r["pokedex_no"] for r in db.q(
        "SELECT pokedex_no FROM region_caught WHERE student_id=%s AND region_id=%s",
        (sid, region_id))}
    evo_to, evo_from, closure = _chain_adj()
    eff = set(caught)
    for no in pool_nos:
        if no in eff:
            continue
        desc, anc = closure(no, evo_to), closure(no, evo_from)
        # (a) 自身或后代在袋：可靠信号（该种确实捕获过），无记录也认
        if ({no} | desc) & bag_lines:
            eff.add(no)
            continue
        # (b) 祖先不在袋 → "抓 X 后已进化成 no"的转化证据（进化=替换，祖先消失、
        # no 在袋；若 no 不在袋则本轮已跳过）。祖先仍在袋里不构成转化证据
        # （v25.1d：同区腕力/豪力双配，袋里躺着腕力≠豪力已捕）。
        # 记录归属细分（跨区双配防串档）：
        #  · 转化链的首捕记录**包含本区** → 抓后在本区进化，算已捕；
        #  · 记录**全在其他区** → 他区抓的怪（如走路草@1 进化成臭臭花，区3 的
        #    臭臭花条目仍未捕——配置者刻意分置，区3 仍需抓一只）；
        #  · 祖先完全无记录（v25 上线前赠礼/人造入袋）→ 无法定区，保守算已捕。
        for x in anc - bag_lines:
            rec_rids = {r["region_id"] for r in db.q(
                "SELECT region_id FROM region_caught WHERE student_id=%s AND pokedex_no=%s",
                (sid, x))}
            if not rec_rids or region_id in rec_rids:
                eff.add(no)
                break
    return eff, pool


def _uncaught_pool(sid, region_id):
    """v25 清单制：该区未捕物种的野生池行。糖果田判定入口（口径见 _caught_effective）。"""
    eff, pool = _caught_effective(sid, region_id, None)
    return [p for p in pool if p["pokedex_no"] not in eff], len(pool), len(eff)

router = APIRouter()
SESSIONS: dict[str, dict] = {}          # 内存会话，服务重启即失效（符合"增益不持久"规则）

# 变化招式效果中文（buff=增益 atk_up/def_up，debuff=减益 *_down；整场战斗有效）
EFFECT_CN = {"atk_up": "攻击提升了！", "def_up": "防御提升了！",
             "atk_down": "对方的攻击下降了！", "def_down": "对方的防御下降了！"}

# 异常状态（简化版，面向小学生）：
#   poison 中毒   每次出手前扣 1/8 最大HP（不递增，剧毒暂不区分）
#   para   麻痹   25% 概率不能行动
#   sleep  睡眠   随机 1~3 回合不能行动，醒来后下回合可行动
#   burn   烧伤   攻击招式伤害减半
#   freeze 冰冻   每回合 25% 概率解冻，否则不能行动
#   confuse 混乱  35% 概率打自己（简化：自伤，不占对手回合）
# 一场战斗内有效，战斗结束随会话销毁；换人异常保留（与原作一致）。
AILMENT_CN = {"poison": "中毒", "para": "麻痹", "sleep": "睡眠",
              "burn": "烧伤", "freeze": "冰冻", "confuse": "混乱"}
# v26 待机（wait）判定：仅自身处于负面状态时允许不出招——
#   中毒（毒伤持续）、麻痹/睡眠/冰冻（可能不能行动，出招可能白白浪费）、混乱（防自伤）。
#   烧伤只是威力减半、仍值得出手，不算负面状态，不能待机。
NEGATIVE_AILMENTS = {"poison", "para", "sleep", "freeze", "confuse"}
# 属性免疫表（Gen1 简化）：地/岩/钢免疫中毒（毒系自身可被其他属性毒，此处与原作一致仅排除地岩钢）
IMMUNE = {"poison": {"地面", "岩石", "钢"}, "para": set(), "sleep": set(),
          "burn": {"火"}, "freeze": {"冰"}, "confuse": set()}
BATTLE_CAP = 50                          # 单次行动伤害上限（防高倍增益/馆主越级一击杀娃）

# v6：_team_top_level / dynamic_level 动态跟随已下线——野生等级完全由
# region_wild_pokemon 的静态等级带决定（rebuild_wild 按"本区道馆推荐级−4"
# 锚定，区内错开）。

def _rate(atk_type, def_types):
    rows = db.q("SELECT rate FROM type_effect WHERE attack_type=%s AND defend_type IN (%s)"
                % ("%s", ",".join(["%s"] * len(def_types))), [atk_type] + list(def_types))
    r = 1.0
    for row in rows:
        r *= float(row["rate"])
    return r

def _dmg(atk_stat, def_stat, power, type_rate, buff=1.0, burn=False, def_buff=1.0):
    # 项目公式: base = ((22*power*atk/def)/50)+2，
    # 烧伤(×0.5)与属性倍率均在取整前介入——×0.5 恰好精确减半（取整后再 //2 会丢精度）
    # v23 修：def_buff=受方防御增减益（变硬↑防=分母×buff、瞪眼↓防=分母÷buff 即伤害×）
    atk_eff = atk_stat * buff * (0.5 if burn else 1.0)   # Gen1 烧伤：攻击输出减半
    raw = ((22 * power * atk_eff) / (def_stat * def_buff * 50)) + 2
    return max(1, int(raw * type_rate))

# ---------------- 异常状态辅助 ----------------

def _status(unit):
    """取该单位当前异常状态（None=健康）。unit 即 sess["my"]/sess["foe"] 里的 dict。"""
    return unit.get("status")

def _can_act(unit, msgs, foe_side=False):
    """行动前结算：睡眠/麻痹/冰冻/混乱判定。返回 True=可以继续出手。
    中毒毒伤在 _poison_tick 中单独结算（出手前扣血）。"""
    who = f"对方的 {unit['name']}" if foe_side else unit["name"]
    st = _status(unit)
    if not st:
        return True
    a = st["ailment"]
    if a == "sleep":
        st["turns"] -= 1
        if st["turns"] > 0:
            msgs.append(f"{who} 正在呼呼大睡……")
        else:
            unit["status"] = None
            msgs.append(f"{who} 醒过来了！")
            return True
        return False
    if a == "freeze":
        if random.random() < 0.25:
            unit["status"] = None
            msgs.append(f"{who} 冰融化了！")
            return True
        msgs.append(f"{who} 被冻住了，无法动弹！")
        return False
    if a == "para":
        if random.random() < 0.25:
            msgs.append(f"{who} 麻痹了，身体无法动弹！")
            return False
        return True
    if a == "confuse":
        if st.get("turns", 0) > 0:
            st["turns"] -= 1
            if random.random() < 0.35:
                self_dmg = max(1, unit["stats"]["hp"] // 10)
                unit["hp"] = max(1, unit["hp"] - self_dmg)   # 混乱自伤不会打死自己
                msgs.append(f"{who} 混乱了，打到自己！")
                return False
            if st["turns"] == 0:
                unit["status"] = None
                msgs.append(f"{who} 恢复了理智！")
        return True
    return True

def _poison_tick(unit, msgs, foe_side=False):
    """中毒：每次尝试出手前扣 1/8 最大HP。"""
    st = _status(unit)
    if st and st["ailment"] == "poison":
        d = max(1, unit["stats"]["hp"] // 8)
        unit["hp"] = max(0, unit["hp"] - d)
        who = f"对方的 {unit['name']}" if foe_side else unit["name"]
        msgs.append(f"{who} 因中毒受到 {d} 伤害！")

def _try_inflict(target, ailment, msgs, target_foe_side=False):
    """尝试对 target 施加异常状态（已有异常/免疫则忽略）。"""
    if not ailment or ailment not in AILMENT_CN:
        return
    if _status(target):
        return
    if ailment in IMMUNE and set(target["types"]) & IMMUNE[ailment]:
        return
    who = f"对方的 {target['name']}" if target_foe_side else target["name"]
    if ailment == "sleep":
        target["status"] = {"ailment": ailment, "turns": random.randint(1, 3)}
    elif ailment == "confuse":
        target["status"] = {"ailment": ailment, "turns": random.randint(2, 5)}
    else:
        target["status"] = {"ailment": ailment, "turns": 99}
    msgs.append(f"{who} {AILMENT_CN[ailment]}了！")

def _apply_status_effect(caster, target, mv, msgs, target_foe_side):
    """变化招式效果处理器。返回 'hit'/'miss' 仅用于播报缺省。"""
    et = mv["effect_type"] or ""
    acc = mv["accuracy"] or 100
    if random.randint(1, 100) > acc:
        msgs.append(f"{caster['name']} 的 {mv['skill_name']} 没有命中")
        return "miss"
    caster_name = caster["name"]
    if et.startswith("status_"):
        _try_inflict(target, mv["ailment"] or et[7:], msgs, target_foe_side=target_foe_side)
    elif et in ("atk_up", "def_up", "atk_down", "def_down"):
        # v23： buffs 拆双通道 {"atk":…, "def":…}（缺省 1.0，乘算钳位 [0.25, 4.0]）
        key = caster["ref"] if et.endswith("_up") else target["ref"]
        stat = "atk" if et.startswith("atk") else "def"
        sess = _CUR_SESS[0]
        b = sess["buffs"].setdefault(key, {})
        mult = max(float(mv["effect_value"] or 1.5), 1.0) if et.endswith("_up") \
            else min(float(mv["effect_value"] or 0.7), 1.0)
        cur = b.get(stat, 1.0)
        b[stat] = min(max(cur * mult, 0.25), 4.0)
        msgs.append(f"{caster_name} 使用 {mv['skill_name']}，{EFFECT_CN[et]}")
    elif et == "heal":
        frac = min(max(float(mv["effect_value"] or 0.5), 0.05), 1.0)
        miss = caster["stats"]["hp"] - caster["hp"]
        gain = min(int(round(caster["stats"]["hp"] * frac)), miss)
        if gain <= 0:
            msgs.append(f"{caster_name} 使用 {mv['skill_name']}，但没有可恢复的体力")
        else:
            caster["hp"] += gain
            msgs.append(f"{caster_name} 使用 {mv['skill_name']}，恢复了 {gain} 点体力！")
    elif et == "drain":
        # 吸血：以威力折算伤害，按 effect_value 比例回血
        r = _rate(mv["skill_type"], target["types"])
        burn_c = bool(_status(caster) and _status(caster)["ailment"] == "burn")
        cb = _CUR_SESS[0]["buffs"].get(caster["ref"], {})
        tb = _CUR_SESS[0]["buffs"].get(target["ref"], {})
        dmg = _dmg(caster["stats"]["atk"], target["stats"]["def"], mv["power"] or 20, r,
                   cb.get("atk", 1.0), burn=burn_c, def_buff=tb.get("def", 1.0))
        dmg = min(dmg, target["hp"], BATTLE_CAP)
        target["hp"] -= dmg
        frac = min(max(float(mv["effect_value"] or 0.5), 0.05), 1.0)
        gain = min(max(1, int(round(dmg * frac))), caster["stats"]["hp"] - caster["hp"])
        caster["hp"] += gain
        msgs.append(f"{caster_name} 使用 {mv['skill_name']}，造成 {dmg} 伤害并吸取了 {gain} 点体力！")
    elif et == "ohko":
        if target["hp"] > 1:
            target["hp"] = 1
            who = f"对方的 {target['name']}" if target_foe_side else target["name"]
            msgs.append(f"{caster_name} 使用 {mv['skill_name']}！{who} 只剩 1 点体力了！")
        else:
            msgs.append(f"{caster_name} 使用 {mv['skill_name']}，但对方已经没有更多体力可扣了")
    else:
        msgs.append(f"{caster_name} 使用 {mv['skill_name']}")
    return "hit"

_CUR_SESS = [None]  # 当前会话引用（供 _apply_status_effect 访问 buffs；单请求内使用）

# ---------------- 会话构建 ----------------

def _team_payload(sid):
    # v25：LEFT JOIN pokemon_bonus 注入属性糖果增量（无行则 NULL→stats_at 按0处理）
    rows = db.q("SELECT tp.id, tp.pokedex_no, tp.level, tp.learned_skill_json, "
                "pb.name, pb.type1, pb.type2, pb.base_hp, pb.base_atk, pb.base_def, pb.base_speed, "
                "pb2.bonus_hp, pb2.bonus_atk, pb2.bonus_def, pb2.bonus_spd "
                "FROM trainer_pokemon tp JOIN pokemon_base pb ON pb.pokedex_no=tp.pokedex_no "
                "LEFT JOIN pokemon_bonus pb2 ON pb2.trainer_pokemon_id=tp.id "
                "WHERE tp.student_id=%s AND tp.is_in_team=1 AND tp.sealed=0 ORDER BY tp.slot", (sid,))
    out = []
    for r in rows:
        st = stats_at(r, r["level"])
        moves = json.loads(r["learned_skill_json"] or "[]") or learnable(r["pokedex_no"], r["level"])
        out.append({"ref": f"p{r['id']}", "pokedex_no": r["pokedex_no"], "name": r["name"],
                    "level": r["level"], "types": [t for t in (r["type1"], r["type2"]) if t],
                    "stats": st, "hp": st["hp"], "moves": _move_details(moves), "status": None})
    _init_pp(out)
    return out

def _move_details(ids):
    if not ids:
        return []
    ph = ",".join(["%s"] * len(ids))
    rows = db.q(f"SELECT id,skill_name,skill_type,power,accuracy,effect_type,effect_value,"
                f"ailment,ailment_chance,priority,max_pp "
                f"FROM skill_base WHERE id IN ({ph})", ids)
    order = {mid: i for i, mid in enumerate(ids)}
    return sorted(rows, key=lambda r: order[r["id"]])

# ---------------- v5：PP 初始化与出手定序 ----------------

def _init_pp(units):
    """会话创建时为每只单位生成 PP 表 {skill_id: 剩余次数}（max_pp 缺省兜底 8）。"""
    for u in units:
        u["pp"] = {m["id"]: int(m.get("max_pp") or 8) for m in u["moves"]}

def _moves_effect(moves, foe_types):
    """v15 只读预估：每招对当前对手的属性倍率（前端渲染 ▲/▼/⊘ 角标）。
    多属性招（如 岩石+地面）取最高倍率——角标语义为"最佳发挥时"的效果预期。"""
    best = []
    for m in moves:
        if not m.get("power"):
            continue
        rs = [_rate(m["skill_type"], foe_types)]
        sec = m.get("skill_type2")
        if sec and sec != m["skill_type"]:
            rs.append(_rate(sec, foe_types))
        best.append({"id": m["id"], "rate": max(rs)})
    return best

# ---------------- v15：响应组装（buffs 表 / 效果预估 / 倒下标记，纯展示字段） ----------------

def _pack_units(units, all_buffs):
    out = []
    for u in units:
        b = all_buffs.get(u["ref"], {})
        d = {**u, "buff": b.get("atk", 1.0), "def_buff": b.get("def", 1.0),
             "buffs_atk": b.get("atk", 1.0), "buffs_def": b.get("def", 1.0),
             "fainted": u["hp"] <= 0}
        out.append(d)
    return out

def _battle_payload(sess, result="continue", **extra):
    out = {"result": result,
           "my": _pack_units(sess["my"], sess["buffs"]),
           "foe": _pack_units(sess["foe"], sess["buffs"]),
           "my_idx": sess.get("my_idx", 0), "foe_idx": sess.get("foe_idx", 0),
           "buffs": sess["buffs"]}
    fi = sess.get("foe_idx", 0)
    if sess["foe"] and fi < len(sess["foe"]):
        out["moves_effect"] = _moves_effect(sess["foe"][fi]["moves"], sess["foe"][fi]["types"])
    out.update(extra)
    return out

def _speed_eff(unit):
    """定序用速度：麻痹减半（原作 Gen1 口径）。"""
    st = _status(unit)
    spd = unit["stats"]["spd"]
    return spd * 0.5 if (st and st["ailment"] == "para") else spd

def _first_order(my, foe, my_mv, foe_mv):
    """返回 True=我方先手。先制招 > 速度值 > 同速随机。"""
    p_my, p_foe = int(my_mv.get("priority") or 0), int(foe_mv.get("priority") or 0)
    if p_my != p_foe:
        return p_my > p_foe
    s_my, s_foe = _speed_eff(my), _speed_eff(foe)
    if s_my != s_foe:
        return s_my > s_foe
    return random.random() < 0.5

def _gym_team(gym_id):
    row = db.q("SELECT pokemon_json FROM gym_trainer_team WHERE gym_id=%s", (gym_id,))
    if not row:
        raise HTTPException(404, "道馆阵容缺失")
    team = json.loads(row[0]["pokemon_json"])
    out = []
    for i, t in enumerate(team):
        pb = db.q("SELECT * FROM pokemon_base WHERE pokedex_no=%s", (t["pokedex_no"],))[0]
        st = stats_at(pb, t["level"])
        moves = t.get("moves") or learnable(t["pokedex_no"], t["level"])
        out.append({"ref": f"g{i}", "pokedex_no": pb["pokedex_no"], "name": pb["name"],
                    "level": t["level"], "types": [x for x in (pb["type1"], pb["type2"]) if x],
                    "stats": st, "hp": st["hp"], "moves": _move_details(moves), "status": None})
    _init_pp(out)
    return out

def _battle_open():
    """周末默认开放；学习日由家长开关 battle_weekday_open 决定（测试期可开）"""
    return dt.date.today().weekday() >= 5 or db.cfg("battle_weekday_open", "1") == "1"

def _norm_date(v):
    """catch_date 归一化为 date：sqlite 存 TEXT 返回 str，MySQL DATE 返回 date/datetime"""
    if hasattr(v, "date"):
        v = v.date()
    if isinstance(v, dt.datetime):
        v = v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, str) and len(v) >= 10:
        try:
            return dt.date.fromisoformat(v[:10])
        except ValueError:
            return None
    return None

def _catch_state(stu):
    """v11 当日捕获额度（懒重置，无定时器，读时判定）：
    返回 (今日已捕数, 今日剩余, 当日上限)。catch_date≠今天 → 视作新的一天已捕 0。
    旧 week_catch_times（周池）自 v11 停用；孩子只会比旧规则多得额度，不会变少。"""
    today = dt.date.today()
    # 权威直读（不信任调用方传入的 stu 快照——跨请求可能陈旧）
    row = db.q("SELECT caught_today, catch_date FROM student_user WHERE id=%s", (stu["id"],))[0]
    cd = _norm_date(row["catch_date"])
    caught = row["caught_today"] or 0
    if cd != today:
        caught = 0
    # 上限以 sys_config 实时值为准；负数额度钳到 0 防配置异常出现负剩余额度
    limit = max(0, db.cfg("daily_catch_limit", "3", int))
    return caught, max(0, limit - caught), limit

def _consume_catch(sid):
    """v11 记一次当日捕获：catch_date≠今天先归零再 +1（与 _catch_state 同口径）。
    写后必须 SELECT 回读断言——MySQL 连接即开即关、无 commit 的 UPDATE 会静默回滚，
    抛错走 500 好过默默丢次数（sqlite 本地为 autocommit，无此问题）。"""
    today = dt.date.today()
    stu = db.q("SELECT catch_date, caught_today FROM student_user WHERE id=%s", (sid,))[0]
    cd = _norm_date(stu["catch_date"])
    base = (stu["caught_today"] or 0) if cd == today else 0
    db.x("UPDATE student_user SET caught_today=%s, catch_date=%s WHERE id=%s", (base + 1, today, sid))
    chk = db.q("SELECT caught_today FROM student_user WHERE id=%s", (sid,))[0]["caught_today"]
    if chk != base + 1:
        raise HTTPException(500, "捕获次数记录失败，请重试")

@router.get("/child/battle/availability")
def availability(tok=Depends(kid_auth)):
    stu = db.q("SELECT * FROM student_user WHERE id=%s", (tok["uid"],))[0]
    today = dt.date.today()
    weekend = today.weekday() >= 5
    open_now = _battle_open()
    badges = json.loads(stu["badge_json"] or "[]")
    gyms = db.q("SELECT * FROM gym_base ORDER BY sort")
    nxt = next((g for g in gyms if g["badge_name"] not in badges), None)
    # v9 捕捉选区列表：等级带 + 解锁判定（徽章数 ≥ region_base.unlock_badge_count）
    regs = db.q("SELECT id, region_name, unlock_badge_count FROM region_base ORDER BY id")
    bands = {r["region_id"]: r for r in db.q(
        "SELECT region_id, MIN(min_level) lo, MAX(max_level) hi "
        "FROM region_wild_pokemon GROUP BY region_id")}
    # v25.1c 已抓数/总数：直接走 _uncaught_pool（糖果田判定同一函数）——
    # 显示数字与糖果田触发**结构性一致**，进化/赠礼入袋等场景不再漂移
    regions = []
    for r in regs:
        _, ptotal, pcaught = _uncaught_pool(stu["id"], r["id"])
        regions.append({"id": r["id"], "name": r["region_name"],
                        "lo": bands[r["id"]]["lo"] if r["id"] in bands else None,
                        "hi": bands[r["id"]]["hi"] if r["id"] in bands else None,
                        "unlocked": len(badges) >= r["unlock_badge_count"],
                        "caught_n": pcaught, "total_n": ptotal,
                        "all_done": ptotal > 0 and pcaught >= ptotal})
    caught, left, limit = _catch_state(stu)
    return {"weekend": weekend, "badges": badges,
            "next_gym": nxt, "can_battle": open_now,
            "catch_left": left, "catch_limit": limit,   # v11：语义=今日剩余（原周池停用）
            "region": stu["current_region_id"],
            "hunt_region": stu.get("hunt_region_id") or 0, "regions": regions}

@router.post("/child/battle/gym")
def gym_battle(tok=Depends(kid_auth)):
    if not _battle_open():
        raise HTTPException(400, "道馆战只在周末开放")
    sid = tok["uid"]
    stu = db.q("SELECT * FROM student_user WHERE id=%s", (sid,))[0]
    badges = json.loads(stu["badge_json"] or "[]")
    gym = db.q("SELECT * FROM gym_base ORDER BY sort LIMIT 1 OFFSET %s", (len(badges),))
    if not gym:
        raise HTTPException(400, "八馆已全部通关！")
    team = _team_payload(sid)
    if not team:
        raise HTTPException(400, "先设置出战队伍")
    sess = {"kind": "gym", "sid": sid, "gym": gym[0],
            "my": team, "foe": _gym_team(gym[0]["id"]),
            "buffs": {}}
    SESSIONS[sid] = sess
    return _battle_payload(sess, session_id=sid, gym=sess["gym"], kind_gym=True)

def _wild_pool(region_id):
    return db.q("SELECT pokedex_no, min_level, max_level, catch_weight FROM region_wild_pokemon "
                "WHERE region_id=%s", (region_id,))

@router.post("/child/battle/hunt-region")
def set_hunt_region(body: dict, tok=Depends(kid_auth)):
    """v9 选择捕捉区域：0=跟随剧情进度；>0=已解锁区（徽章数≥unlock_badge_count 服务端硬校验）"""
    sid = tok["uid"]
    try:
        rid = int(body.get("region_id", 0))
    except (TypeError, ValueError):
        raise HTTPException(400, "参数不正确")
    if rid == 0:
        db.x("UPDATE student_user SET hunt_region_id=0 WHERE id=%s", (sid,))
        return {"ok": True, "hunt_region": 0}
    reg = db.q("SELECT region_name, unlock_badge_count FROM region_base WHERE id=%s", (rid,))
    if not reg or not 1 <= rid <= 8:
        raise HTTPException(400, "没有这个区域")
    stu = db.q("SELECT badge_json FROM student_user WHERE id=%s", (sid,))[0]
    badges = json.loads(stu["badge_json"] or "[]")
    if len(badges) < reg[0]["unlock_badge_count"]:
        raise HTTPException(400, f"「{reg[0]['region_name']}」还没解锁呢——先集齐 {reg[0]['unlock_badge_count']} 枚徽章吧")
    db.x("UPDATE student_user SET hunt_region_id=%s WHERE id=%s", (rid, sid))
    return {"ok": True, "hunt_region": rid}

@router.post("/child/battle/wild")
def wild_battle(body: dict | None = None, tok=Depends(kid_auth)):
    if not _battle_open():
        raise HTTPException(400, "野外捕获只在周末开放")

    def body_confirm():
        return bool((body or {}).get("candy_confirm"))
    sid = tok["uid"]
    stu = db.q("SELECT * FROM student_user WHERE id=%s", (sid,))[0]
    # v11：当日额度（懒重置）；周六/周日各 daily_catch_limit(3) 次，学习日由家长开关决定
    caught, left, limit = _catch_state(stu)
    if left <= 0:
        raise HTTPException(400, f"今天的 {limit} 次捕获用完啦，明天再来")
    # v9：hunt_region_id>0 用选定区（选区时已校验解锁），0=跟随剧情进度区
    hunt = (stu.get("hunt_region_id") or 0) or stu["current_region_id"]
    uncaught, pool_total, caught_n = _uncaught_pool(sid, hunt)
    if pool_total == 0:
        raise HTTPException(400, "本区域野生池为空")
    # v25 糖果田：全区收齐后仍可遇怪（该区已抓怪轮转），捕捉必得糖果。
    # 前端约定：先不带 confirm 调用本接口 → 返回 need_candy_confirm 提示且**不扣额度**；
    # 孩子确认"继续（获得糖果）"后带 candy_confirm=1 重发，才真正遭遇+扣额度。
    if not uncaught:
        if not body_confirm():
            return {"result": "need_candy_confirm", "region": hunt,
                    "msg": "本区宝可梦已全部收齐！继续捕捉将获得糖果",
                    "catch_left": left, "catch_limit": limit}
        candy = itemsmod.roll_candy(hunt)
        # v25 糖果田：全区收齐后仍可遇怪（该区已抓怪轮转），捕捉必得糖果
        # 从已捕集合中轮转选择（_caught_effective 返回的 eff 集合）
        eff, _ = _caught_effective(sid, hunt, None)
        if not eff:
            raise HTTPException(400, "糖果田异常：没有可轮转的已捕宝可梦")
        no = random.choice(sorted(eff))
        # 从 region_wild_pokemon 中取该怪的等级带信息
        pick = db.q("SELECT * FROM region_wild_pokemon WHERE region_id=%s AND pokedex_no=%s",
                    (hunt, no))[0]
    else:
        # v11/v17 原逻辑（权重+未收录加权）仅在未收齐时生效；清单制下权重=未抓怪间的出现倾向
        from .. import dexline
        owned = dexline.lit_set(sid)
        weights = [p["catch_weight"] * (1 if p["pokedex_no"] in owned else
                                        db.cfg("new_pokemon_weight_mult", "5", int)) for p in uncaught]
        pick = random.choices(uncaught, weights=weights)[0]
        candy = None
        no = pick["pokedex_no"]
    # v6：不再动态跟随队伍等级，直接在本怪静态带 [min,max] 内均匀随机
    lv = random.randint(pick["min_level"], min(pick["max_level"], 50))
    pb = db.q("SELECT * FROM pokemon_base WHERE pokedex_no=%s", (no,))[0]
    st = stats_at(pb, lv)
    moves = _move_details(learnable(no, lv))
    # v5a：异常降权基础上再剔除吸血类（对方 AI 不贪吸血，防"永不动盾"体验）
    def _ailment_heavy(m):
        if (m["effect_type"] or "") == "drain":
            return True   # 吸血招权重 0：AI 永不选
        if m["power"] > 0:
            return bool(m.get("ailment"))
        return (m["effect_type"] or "").startswith("status_")
    weights = [0.5 if _ailment_heavy(m) else 1.0 for m in moves]
    foe = [{"ref": "w0", "pokedex_no": no, "name": pb["name"], "level": lv,
            "types": [x for x in (pb["type1"], pb["type2"]) if x], "stats": st, "hp": st["hp"],
            "moves": moves, "move_weights": weights, "status": None}]
    _init_pp(foe)
    sess = {"kind": "wild", "sid": sid, "wild": pick, "wild_level": lv, "wild_region": hunt,
            "my": _team_payload(sid), "foe": foe, "buffs": {}, "candy": candy}
    if not sess["my"]:
        raise HTTPException(400, "先设置出战队伍")
    SESSIONS[sid] = sess
    _consume_catch(sid)   # v11：遭遇即扣一次当日额度（开战斗即消耗，防反复刷新遭遇）
    return _battle_payload(sess, session_id=sid, kindWild=True,
                           **({"candyField": True} if candy else {}))

def _foe_move_pick(foe):
    """野怪按权重选招（异常招×0.5、吸血招×0），道馆怪均匀（兜底也剔除吸血）。"""
    moves = [m for m in foe["moves"] if (m["effect_type"] or "") != "drain"] or foe["moves"]
    weights = foe.get("move_weights")
    if weights and len(weights) == len(foe["moves"]):
        wmap = {m["id"]: w for m, w in zip(foe["moves"], weights)}
        ws = [wmap.get(m["id"], 1.0) for m in moves]
        return random.choices(moves, weights=ws)[0]
    return random.choice(moves)

def _attack_step(attacker, defender, mv, sess, defender_foe_side, msgs):
    """执行一次攻击/变化招行动（不含命中前的异常阻塞）。"""
    if mv["power"] > 0:
        acc = mv["accuracy"] or 100
        if random.randint(1, 100) > acc:
            msgs.append(f"{attacker['name']} 的 {mv['skill_name']} 没有命中")
            return
        r = _rate(mv["skill_type"], defender["types"])
        buff = sess["buffs"].get(attacker["ref"], {}).get("atk", 1.0)     # v23 攻通道
        def_buff = sess["buffs"].get(defender["ref"], {}).get("def", 1.0)  # v23 守方防通道
        st = _status(attacker)
        burn_a = bool(st and st["ailment"] == "burn")
        dmg = _dmg(attacker["stats"]["atk"], defender["stats"]["def"], mv["power"], r, buff,
                   burn=burn_a, def_buff=def_buff)
        dmg = min(dmg, defender["hp"], BATTLE_CAP)
        defender["hp"] -= dmg
        eff = ("（效果拔群！）" if r >= 2 else "（效果不太好……）" if 0 < r < 1
               else "（没有效果！）" if r == 0 else "")
        msgs.append(f"{attacker['name']} 使用 {mv['skill_name']}，造成 {dmg} 伤害{eff}")
        # 攻击附带异常（effect_type=None）按概率；变化招式型异常招（status_*，chance=100）直接施加
        if defender["hp"] > 0 and mv.get("ailment"):
            chance = int(mv.get("ailment_chance") or 0)
            if (mv.get("effect_type") or "").startswith("status_") or random.randint(1, 100) <= chance:
                ail = mv["ailment"]
                if ail == "tri":
                    ail = random.choice(["para", "sleep", "freeze"])
                _try_inflict(defender, ail, msgs, target_foe_side=defender_foe_side)
    else:
        _apply_status_effect(attacker, defender, mv, msgs, defender_foe_side)

@router.post("/child/battle/act")
def act(body: dict, tok=Depends(kid_auth)):
    sid = tok["uid"]
    sess = SESSIONS.get(sid)
    if not sess:
        raise HTTPException(400, "战斗会话不存在（可能已结束或服务重启）")
    _CUR_SESS[0] = sess
    action = body.get("action", "attack")     # 缺省 attack（前端历史协议允许省略）
    if action == "run":
        SESSIONS.pop(sid, None)
        return {"result": "flee"}
    if action == "catch":
        if sess["kind"] != "wild":
            raise HTTPException(400, "只有野生战斗可捕获")
        lv = sess["wild_level"]
        first = min(m["level"] for m in sess["my"])   # 出战最低等级参战（防高等级碾压捕低级）
        # 捕获概率：等级劣势越大越难，基础0.9→0.25；异常状态加捕（麻痹/睡眠/冰冻/中毒 ×1.5）
        p = max(0.25, min(0.9, 0.9 - max(0, lv - first) * 0.05))
        if _status(sess["foe"][0]):
            p = min(0.95, p * 1.5)
        if random.random() < p:
            no = sess["foe"][0]["pokedex_no"]
            out_extra = {}
            candy = sess.get("candy")
            if candy:
                # v25 糖果田：捕捉必得糖果（清单制下不再有"重复捕捉"，v10 经验包通道退役）
                itemsmod.add_item(sid, candy, 1, "gain_catch", no)
                out_extra = {"candy": candy,
                             "candy_cn": (itemsmod.CANDY_TYPES.get(candy.split("_")[1], "")
                                          + candy.split("_")[2])}
            else:
                # v25 清单制首捕：先记 region_caught（永久退出该区野生池），再入袋
                # v25.1c 防御：会话建立时该种已被"有效口径"判捕（如糖果田轮转后旧会话
                # 残留）→ 按糖果田补发处理，不再走首捕（防漏发糖）
                reg = sess.get("wild_region") or 0
                eff_now, _rows = _caught_effective(sid, reg, {no})
                if sess.get("candy") is None and no in eff_now:
                    candy = itemsmod.roll_candy(reg)
                    itemsmod.add_item(sid, candy, 1, "gain_catch", no)
                    out_extra = {"candy": candy,
                                 "candy_cn": (itemsmod.CANDY_TYPES.get(candy.split("_")[1], "")
                                              + candy.split("_")[2])}
                else:
                    if not db.q("SELECT id FROM region_caught WHERE student_id=%s AND region_id=%s "
                                "AND pokedex_no=%s", (sid, reg, no)):
                        db.x("INSERT INTO region_caught(student_id,region_id,pokedex_no) VALUES(%s,%s,%s)",
                             (sid, reg, no))
                # 防御性兜底：清单口径（region_caught）与背包（dexline）短暂不一致时不误建重复怪
                from .. import dexline
                tid = dexline.catch_target(sid, no)
                if tid and db.q("SELECT id FROM trainer_pokemon WHERE id=%s AND sealed=1", (tid,)):
                    pass                                   # 封印同链：不入袋不加经验
                elif not tid:
                    skills = learnable(no, lv)
                    from .. import exp as expmod
                    grp = db.q("SELECT exp_group FROM pokemon_base WHERE pokedex_no=%s", (no,))[0]["exp_group"] or "medium"
                    db.x("INSERT INTO trainer_pokemon(student_id,pokedex_no,level,total_exp,learned_skill_json,known_skill_json,is_in_team) "
                         "VALUES(%s,%s,%s,%s,%s,%s,0)",
                         (sid, no, lv, expmod.exp_floor(grp, lv), json.dumps(skills), json.dumps(skills)))
            # v11：额度已在遭遇（开战斗）时扣过，捕获成功不再重复扣
            db.x("INSERT INTO battle_record(student_id,kind,ref_id,result) VALUES(%s,'wild',%s,'catch')", (sid, no))
            SESSIONS.pop(sid, None)
            return {"result": "catch", "pokedex_no": no, **out_extra}
        return _battle_payload(sess, msg="精灵球弹开了！", messages=["精灵球弹开了！"])
    # v26：换人/待机（对方趁隙反击一次；换下者增减益随会话保留、换上场者 PP 回满）
    if action in ("switch", "wait"):
        return _v26_passive(sess, sid, action, body)
    # attack —— v5a 三段式回合：双方选招 → 定序 → 按序执行（被击杀者失去行动）
    my = sess["my"][sess.get("my_idx", 0)]
    foe = sess["foe"][sess.get("foe_idx", 0)]
    mv = next((m for m in my["moves"] if m["id"] == body["skill_id"]), None)
    if not mv:
        raise HTTPException(400, "无效招式")
    # v5b：PP 校验（旧会话无 pp 表则惰性补一份，防御服务热更新导致的结构错位）
    if "pp" not in my:
        _init_pp(sess["my"])
    if my["pp"].get(mv["id"], 99) <= 0:
        raise HTTPException(400, f"{mv['skill_name']} 的PP用完了，换一招吧")
    my["pp"][mv["id"]] -= 1                        # 出手即耗 1（命中与否）
    fm = _foe_move_pick(foe)                       # 对方回合开始即锁招（定序需要其先制/速度）
    msgs = []
    result, badge, gift = "continue", None, None
    my_first = _first_order(my, foe, mv, fm)

    def _my_faint():
        """我方倒下：还有备用怪则换人，否则败北（v23：毒死/被打死同口径）。"""
        nonlocal result
        if sess.get("my_idx", 0) + 1 < len(sess["my"]):
            sess["my_idx"] = sess.get("my_idx", 0) + 1
            nxt = sess["my"][sess["my_idx"]]
            # v5b：新上场 PP 全回满（原作换人 PP 独立；异常/敌方增益按会话延续）
            nxt["pp"] = {m["id"]: int(m.get("max_pp") or 8) for m in nxt["moves"]}
            msgs.append(f"上吧，{nxt['name']}！")
        else:
            result = "lose"

    def _foe_down():
        """对方倒下统一入口（v23：攻击致死与毒发致死同权）。返回 True=战斗结束。"""
        nonlocal result, badge, gift
        msgs.append(f"对方的 {foe['name']} 倒下了！")
        result, badge, gift = _on_foe_down(sess)
        if gift:
            msgs.append(f"🎁 道馆礼物到手：{gift['name']} 加入了你的队伍（封印中）！")
        return result != "continue"

    def _my_step():
        """我方行动步：毒结算→倒下判定→异常阻塞→攻击→击杀判定。返回 True=可继续敌方步。"""
        nonlocal result
        _poison_tick(my, msgs)
        if my["hp"] <= 0:
            # v23 修：毒发致死与攻击致死同权——不再进入出手，直接倒下/换人/败北
            msgs.append(f"你的 {my['name']} 因中毒倒下！")
            _my_faint()
            return False
        if _can_act(my, msgs):
            _attack_step(my, foe, mv, sess, True, msgs)
        if foe["hp"] <= 0:
            _foe_down()
            return False
        return result == "continue" and foe["hp"] > 0 and my["hp"] > 0

    def _foe_step():
        """对方行动步：毒结算→倒下判定→异常阻塞→攻击→我方倒下换人/败北。"""
        nonlocal result
        _poison_tick(foe, msgs, foe_side=True)
        if foe["hp"] <= 0:
            # v23 修：对方毒发致死同样判负（毒死对面也是战术！）
            _foe_down()
            return
        if my["hp"] > 0 and _can_act(foe, msgs, foe_side=True):
            _attack_step(foe, my, fm, sess, False, msgs)
        if my["hp"] <= 0:
            msgs.append(f"你的 {my['name']} 倒下了！")
            _my_faint()

    if my_first:
        if _my_step():
            _foe_step()
    else:
        msgs.append(f"对方的 {foe['name']} 速度更快，抢得先手！")
        _foe_step()
        if result == "continue" and my["hp"] > 0 and foe["hp"] > 0:
            _my_step()
    if result in ("win", "lose", "catch"):
        # v15 统一走 _battle_payload（含 buffs/moves_effect）；会话销毁后 buffs 表随 sess 引用仍可打包
        out = _battle_payload(sess, result=result, messages=msgs, badge=badge, gift=gift)
        if result == "catch":
            out["pokedex_no"] = sess["foe"][0]["pokedex_no"]
        SESSIONS.pop(sid, None)
        return out
    return _battle_payload(sess, result=result, messages=msgs, badge=badge, gift=gift)

def _v26_passive(sess, sid, action, body):
    """v26 非攻击行动：换人（switch）/ 待机（wait）——我方不出招，对方趁机反击一次。

    换人：换下者的攻/防增减益（sess["buffs"] 按 ref 索引）与异常状态（unit["status"]）
      都"长"在该只身上，随会话保留到本场战斗结束——换回来后原样恢复；
      换上场者 PP 回满（v5b 同口径）；倒下后被动换人同规则（_my_faint 内）。
    待机：仅自身处于负面状态（NEGATIVE_AILMENTS）时可用——中毒毒伤/麻痹冰冻可能
      不能行动/睡眠/混乱自伤，本回合不出招是合理选择；无异常则拒绝（400）。
    对方反击：按原出手定序（_first_order）判定先后——若我方本回合可能出手
      （先手或非阻塞异常），对方先打；我方确定被阻塞（睡眠/冰冻/麻痹判定）时
      对方后打（对方仍可能中毒毒发/被先手判定抢跑，全部按现有结算链走）。
    待机消耗 PP 吗？不——待机不是招式，不扣任何 PP。
    """
    my = sess["my"][sess.get("my_idx", 0)]
    foe = sess["foe"][sess.get("foe_idx", 0)]
    msgs = []
    result, badge, gift = "continue", None, None

    def _my_faint():
        nonlocal result
        if sess.get("my_idx", 0) + 1 < len(sess["my"]):
            sess["my_idx"] = sess.get("my_idx", 0) + 1
            nxt = sess["my"][sess["my_idx"]]
            nxt["pp"] = {m["id"]: int(m.get("max_pp") or 8) for m in nxt["moves"]}
            msgs.append(f"上吧，{nxt['name']}！")
        else:
            result = "lose"

    def _foe_down():
        nonlocal result, badge, gift
        msgs.append(f"对方的 {foe['name']} 倒下了！")
        result, badge, gift = _on_foe_down(sess)
        if gift:
            msgs.append(f"🎁 道馆礼物到手：{gift['name']} 加入了你的队伍（封印中）！")
        return result != "continue"

    if action == "switch":
        try:
            idx = int(body.get("target_idx"))
        except (TypeError, ValueError):
            raise HTTPException(400, "换人参数不正确")
        if not 0 <= idx < len(sess["my"]):
            raise HTTPException(400, "队伍里没有这只宝可梦")
        if idx == sess.get("my_idx", 0):
            raise HTTPException(400, "它正在场上战斗呢")
        if sess["my"][idx]["hp"] <= 0:
            raise HTTPException(400, f"{sess['my'][idx]['name']} 已经倒下了，换不了")
        # 换下者不扣 PP（本回合没出手）；增减益/异常留在它身上（buffs 按 ref、status 按 unit）
        sess["my_idx"] = idx
        new = sess["my"][idx]
        if "pp" not in new:
            _init_pp(sess["my"])
        new["pp"] = {m["id"]: int(m.get("max_pp") or 8) for m in new["moves"]}
        msgs.append(f"回来吧，{my['name']}！（攻防状态已记录）")
        msgs.append(f"上吧，{new['name']}！")
    else:  # wait
        st = _status(my)
        if not (st and st["ailment"] in NEGATIVE_AILMENTS):
            raise HTTPException(400, "现在状态良好，不需要待机——只有中毒/麻痹/睡眠/冰冻/混乱时可以休息一回合")
        msgs.append(f"{my['name']} 待机休息，这回合不出招。")

    # 对方行动步：毒结算→倒下判定→异常阻塞→攻击→我方倒下换人/败北
    def _foe_step():
        nonlocal result
        _poison_tick(foe, msgs, foe_side=True)
        if foe["hp"] <= 0:
            _foe_down()
            return
        if my["hp"] > 0 and _can_act(foe, msgs, foe_side=True):
            fm = _foe_move_pick(foe)
            _attack_step(foe, my, fm, sess, False, msgs)
        if my["hp"] <= 0:
            msgs.append(f"你的 {my['name']} 倒下了！")
            _my_faint()

    if action == "wait" and _status(my) and _status(my)["ailment"] in NEGATIVE_AILMENTS:
        # 我方处于负面状态（中毒毒伤/睡眠/冰冻/麻痹/混乱）：先结算我方回合
        # （毒伤、倒下判定、阻塞播报），再走对方行动——与攻击回合同序，孩子视角一致
        _poison_tick(my, msgs)
        if my["hp"] <= 0:
            msgs.append(f"你的 {my['name']} 因中毒倒下！")
            _my_faint()
        elif result == "continue":
            woke = _can_act(my, msgs)   # 阻塞播报/解冻醒来（醒来也不补出招：待机即不出招）
            if woke:
                msgs.append(f"{my['name']} 状态已恢复，可以出招了！")
            if result == "continue" and my["hp"] > 0:
                _foe_step()             # 醒或阻塞都照常走对方行动（对方可能中毒毒发）
    else:
        _foe_step()

    if result in ("win", "lose", "catch"):
        out = _battle_payload(sess, result=result, messages=msgs, badge=badge, gift=gift)
        SESSIONS.pop(sid, None)
        return out
    return _battle_payload(sess, result=result, messages=msgs, badge=badge, gift=gift)

def _on_foe_down(sess):
    """返回 (result, badge, gift)：过馆发徽章+推进区域+发放封印赠礼"""
    sess["foe_idx"] = sess.get("foe_idx", 0) + 1
    if sess["foe_idx"] < len(sess["foe"]):
        return "continue", None, None
    badge = None
    gift = None
    if sess["kind"] == "gym":
        gym = sess["gym"]
        sid = sess["sid"]
        stu = db.q("SELECT badge_json FROM student_user WHERE id=%s", (sid,))[0]
        badges = json.loads(stu["badge_json"] or "[]")
        first_clear = gym["badge_name"] not in badges
        if first_clear:
            badges.append(gym["badge_name"])
            # 8 区 1:1 对应道馆：打完第 n 馆 → 推进到区 n+1（封顶 8=常磐~冠军之路）
            db.x("UPDATE student_user SET badge_json=%s, current_region_id=LEAST(8, %s) WHERE id=%s",
                 (json.dumps(badges, ensure_ascii=False), len(badges) + 1, sid))
            # 道馆赠礼：每过第 i 馆送一只封印传说伙伴（入库 Lv10，连击7天激活）
            from .. import gift as giftmod
            gift = giftmod.grant_gym_gift(sid, gym["sort"], gym["id"])
        db.x("INSERT INTO battle_record(student_id,kind,ref_id,result) VALUES(%s,'gym',%s,'win')",
             (sid, gym["id"]))
        badge = gym["badge_name"]
    else:
        db.x("INSERT INTO battle_record(student_id,kind,ref_id,result) VALUES(%s,'wild',%s,'win')",
             (sess["sid"], sess["foe"][0]["pokedex_no"]))
    return "win", badge, gift
