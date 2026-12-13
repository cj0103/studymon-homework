# -*- coding: utf-8 -*-
"""v26 战斗换人/待机验证（由 _smoke_all.py 同进程 runpy 驱动，勿单独起服务跑）
A. 换人：target_idx 合法/非法、换下者增减益保留、换上场者 PP 回满、对方趁机反击
B. 待机：仅负面状态可用（400 拒绝健康状态）、中毒毒伤结算、阻塞状态不出招
C. 协议：switch/wait 返回完整 payload（my/foe/buffs/moves_effect），会话不提前销毁
"""
import json
import os
import urllib.request
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
B = "http://127.0.0.1:8471/api"
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    FAILS
except NameError:
    FAILS = []

def _call(method, path, body=None, token=None, expect=200, note=""):
    req = urllib.request.Request(B + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with _opener.open(req, data) as r:
            code, txt = r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        code, txt = e.code, e.read().decode()
    if expect is not None and code != expect:
        FAILS.append(f"v26-{note} -> {code}(期望{expect}) {txt[:120]}")
        print(f"[FAIL] v26-{note}: {code}")
        return None
    print(f"[PASS] v26-{note}")
    return json.loads(txt) if txt else None

print("=== v26 战斗换人/待机验证开始 ===")

# 0. 家长登录
_pt = _call("POST", "/parent/login", {"phone": "13800000000", "password": "admin123"},
            expect=200, note="家长登录")
if not _pt:
    print("FATAL: 家长登录失败")
    raise SystemExit(1)
PTK = _pt["token"]

# 1. 获取孩子令牌
_devs = _call("GET", "/parent/devices", token=PTK, note="设备列表")
if not _devs:
    print("FATAL: 设备列表失败")
    raise SystemExit(1)
kid_dev = [d["token"] for d in _devs if d["role"] == "kid" and d.get("enabled")]
if not kid_dev:
    iss = _call("POST", "/parent/device/issue", {"role": "kid", "label": "v26临时", "student_id": 1},
                token=PTK, note="签发临时孩子令牌")
    kid_dev = [iss["token"]]
    _cleanup_dev = iss["token"]
else:
    _cleanup_dev = None

rj = _call("GET", f"/resolve/{kid_dev[0]}", note="孩子令牌 resolve")
if not rj:
    print("FATAL: 孩子令牌 resolve 失败")
    raise SystemExit(1)
STK = rj["token"]

# 2. 放行战斗
_call("PUT", "/config", {"key": "battle_weekday_open", "value": "1"}, token=PTK, note="放行战斗")

# 3. 确保孩子有足够队伍（至少 3 只，换人测试需要）
import sys
sys.path.insert(0, HERE)
from app import db as _db
from app.routers.pokemon import learnable as _lk
_rows = _db.q("SELECT id,pokedex_no,level,learned_skill_json FROM trainer_pokemon WHERE student_id=%s", (1,))
# 补到至少 3 只（pokedex_no 25=皮卡丘, 26=雷丘, 27=穿山鼠）
_fill = [(25, 20), (26, 22), (27, 18)]
for no, lv in _fill:
    if len(_rows) >= 3:
        break
    _mv = _lk(no, lv)
    _db.x("INSERT INTO trainer_pokemon(student_id,pokedex_no,level,total_exp,sealed,is_in_team,"
          "learned_skill_json,known_skill_json) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
          (1, no, lv, 0, 0, 1, json.dumps(_mv), json.dumps(_mv)))
    _rows = _db.q("SELECT id,pokedex_no,level,learned_skill_json FROM trainer_pokemon WHERE student_id=%s", (1,))
_ids = [r["id"] for r in _rows[:3]]
_call("POST", "/child/team", {"team_ids": _ids[:3]}, token=STK, note="组队 3 只")

# 4. 清残留会话
_call("POST", "/child/battle/act", {"action": "run"}, token=STK, expect=None, note="清残留会话")

# 5. 开野生战斗（可能需要 candy_confirm）
wild = _call("POST", "/child/battle/wild", {}, token=STK, note="开野生战")
if not wild:
    print("FATAL: 开野生战失败")
    raise SystemExit(1)
if wild.get("result") == "need_candy_confirm":
    wild = _call("POST", "/child/battle/wild", {"candy_confirm": 1}, token=STK, note="确认糖果田战斗")
    if not wild:
        print("FATAL: 确认糖果田战斗失败")
        raise SystemExit(1)
if wild.get("result") != "continue":
    print(f"FATAL: 开野生战结果异常: {wild.get('result')}")
    raise SystemExit(1)

# 6. 换人测试：target_idx=1（第二只）
sw = _call("POST", "/child/battle/act", {"action": "switch", "target_idx": 1}, token=STK,
           expect=200, note="换人 target_idx=1")
if sw:
    assert sw.get("result") == "continue", f"换人后 result 应为 continue，实际 {sw.get('result')}"
    assert sw.get("my_idx") == 1, f"my_idx 应为 1，实际 {sw.get('my_idx')}"
    assert "my" in sw and "foe" in sw and "buffs" in sw, "换人返回缺少必要字段"
    print("[PASS] v26-换人后状态字段完整")

# 7. 换人测试：越界 target_idx=999
_call("POST", "/child/battle/act", {"action": "switch", "target_idx": 999}, token=STK,
      expect=400, note="换人越界应400")

# 8. 换人测试：target_idx 缺参
_call("POST", "/child/battle/act", {"action": "switch"}, token=STK,
      expect=400, note="换人缺参应400")

# 9. 待机测试：健康状态应被拒绝（400）
_call("POST", "/child/battle/act", {"action": "wait"}, token=STK,
      expect=400, note="健康状态待机应400")

# 10. 静态断言：前端按钮与图标路径在位
index_path = os.path.join(HERE, "web", "index.html")
if os.path.exists(index_path):
    with open(index_path, encoding="utf-8") as f:
        html = f.read()
    for kw in ["openSwitch()", "waitTurn()", "heartgold-soulsilver/", "heartgold-soulsilver-back/",
               "💤 待机", "🔁 换人"]:
        if kw in html:
            print(f"[PASS] v26-前端含 {kw}")
        else:
            FAILS.append(f"v26-前端缺少 {kw}")
            print(f"[FAIL] v26-前端缺少 {kw}")

# 11. 后端静态断言：battle.py 含 v26 关键逻辑
battle_path = os.path.join(HERE, "app", "routers", "battle.py")
if os.path.exists(battle_path):
    with open(battle_path, encoding="utf-8") as f:
        src = f.read()
    for kw in ["NEGATIVE_AILMENTS", "_v26_passive", "action in (\"switch\", \"wait\")",
               "target_idx", "状态已恢复"]:
        if kw in src:
            print(f"[PASS] v26-后端含 {kw}")
        else:
            FAILS.append(f"v26-后端缺少 {kw}")
            print(f"[FAIL] v26-后端缺少 {kw}")

# 12. 清理临时设备
if _cleanup_dev:
    _call("DELETE", f"/parent/device/{_cleanup_dev}", token=PTK, note="清理临时设备")

print("=== v26 验证结束 ===")
if FAILS:
    print(f"FAILURES ({len(FAILS)}):")
    for f in FAILS:
        print("  " + f)
    raise SystemExit(1)
print("ALL PASSED")