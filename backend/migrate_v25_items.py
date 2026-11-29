# -*- coding: utf-8 -*-
"""v25 迁移：道具系统（图鉴清单制 + 糖果 + 徽章经验 + 家长管理）

1) 建 4 张新表：region_caught / item_inventory / item_ledger / pokemon_bonus（幂等）
2) sys_config 新增（已存在不覆盖）：
   badge_exp_bonus_pct=20      徽章经验加成：每枚徽章 +20%（基数与日封顶同比例）
   candy_region_map=1:S,2:S,3:M,4:M,5:L,6:L,7:XL,8:XL   糖果田档位=地区绑定（甲映射）
   candy_type_weights=lv:25,atk:19,def:19,spd:19,hp:18  糖果类型抽取权重
3) 旧档回填：背包已有怪（非封印）按其物种所在野生区 → region_caught 标记，
   另按其"入袋时的剧情区"不可考——统一按 物种出现的所有野生区 标记
   （宁可少刷不可重抓：孩子已拥有的怪不该再在任何区遇到同款）
   封印赠礼怪（giftable 神兽链）不在野生池，自然不受影响。
用法：PKM_DB_ENGINE=sqlite python migrate_v25_items.py
"""
import os
from app import db

SQL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sql")


def main():
    # 1) 建表（逐句执行 03_items_v25.sql；按");"分割，不依赖 sqlparse）
    text = open(os.path.join(SQL_DIR, "03_items_v25.sql"), encoding="utf-8").read()
    stmts, buf = [], ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("--") or not s:
            continue
        buf += line + "\n"
        if s.endswith(";"):
            stmts.append(buf.strip())
            buf = ""
    for stmt in stmts:
        try:
            db.x(stmt)
            print("CREATE OK:", stmt.split("\n")[0][:60])
        except Exception as e:
            if "exists" in str(e).lower():
                print("表已存在，跳过")
            else:
                raise

    # 2) 配置（幂等：已有不覆盖）
    for k, v, memo in [
        ("badge_exp_bonus_pct", "20", "v25 徽章经验加成：每枚徽章+20%（基数与封顶同比例，可叠加）"),
        ("candy_region_map", "1:S,2:S,3:M,4:M,5:L,6:L,7:XL,8:XL", "v25 糖果田档位=地区映射（甲方案）"),
        ("candy_type_weights", "lv:25,atk:19,def:19,spd:19,hp:18", "v25 糖果类型抽取权重（等级糖/攻/防/速/HP）"),
    ]:
        if not db.q("SELECT cfg_key FROM sys_config WHERE cfg_key=%s", (k,)):
            db.x("INSERT INTO sys_config(cfg_key,cfg_value,memo) VALUES(%s,%s,%s)", (k, v, memo))
            print("CFG ADD:", k, "=", v)
        else:
            print("CFG 已存在，跳过:", k)

    # 3) 旧档回填 region_caught：已拥有物种在其出现的每个野生区都标记已抓
    students = [r["id"] for r in db.q("SELECT id FROM student_user")]
    total = 0
    for sid in students:
        owned = {r["pokedex_no"] for r in db.q(
            "SELECT DISTINCT pokedex_no FROM trainer_pokemon WHERE student_id=%s", (sid,))}
        for no in owned:
            for w in db.q("SELECT DISTINCT region_id FROM region_wild_pokemon WHERE pokedex_no=%s", (no,)):
                if not db.q("SELECT id FROM region_caught WHERE student_id=%s AND region_id=%s AND pokedex_no=%s",
                            (sid, w["region_id"], no)):
                    db.x("INSERT INTO region_caught(student_id,region_id,pokedex_no) VALUES(%s,%s,%s)",
                         (sid, w["region_id"], no))
                    total += 1
    print(f"旧档回填 region_caught: {total} 条（学生 {len(students)} 名）")
    print("MIGRATE_V25 OK")


if __name__ == "__main__":
    main()
