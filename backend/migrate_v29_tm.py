# -*- coding: utf-8 -*-
"""v29 迁移：创建 tm_item 表（TM/HM 招式学习器）"""
import sqlite3
import os

DBFILE = os.environ.get("PKM_SQLITE_FILE",
    os.path.abspath(os.path.join(os.path.dirname(__file__), "pkm.sqlite3")))

conn = sqlite3.connect(DBFILE)
conn.row_factory = sqlite3.Row

# 创建 tm_item 表
conn.execute("""
CREATE TABLE IF NOT EXISTS tm_item (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    skill_id INTEGER NOT NULL,
    skill_name TEXT NOT NULL,
    skill_type TEXT NOT NULL,
    power INTEGER NOT NULL,
    acquired_at TEXT NOT NULL,
    used_at TEXT,
    used_on_mon_id INTEGER,
    FOREIGN KEY (student_id) REFERENCES student_user(id),
    FOREIGN KEY (skill_id) REFERENCES skill_base(id),
    FOREIGN KEY (used_on_mon_id) REFERENCES trainer_pokemon(id)
)
""")

# 创建索引
conn.execute("CREATE INDEX IF NOT EXISTS idx_tm_item_student ON tm_item(student_id)")
conn.execute("CREATE INDEX IF NOT EXISTS idx_tm_item_used ON tm_item(used_at)")

conn.commit()
conn.close()

print("MIGRATE_V29_TM_OK")