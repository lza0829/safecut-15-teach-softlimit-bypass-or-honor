"""示教台 · teach-over-jia 示教出界权威袋。

本模块是「钥匙断开（IL-MODE=断开）时，对腕滚 J3 下发 teach-over-jia、
目标刻意写到原界以外」这一笔的唯一裁决者。

权威边界（本单钉死）：
- 唯一出界权威是示教台旁新开的 ``teach_port`` 口档（allow/forbid），
  且只在 IL-MODE 钥匙态为「断开」时生效；
- 常规 ``policy.soft_limit`` 的 clamp/reject 是「常规到位界内收束口」，
  本袋不读取、不复用它；``enqueue_goto`` 那条夹到软限的袋子与本袋完全分开；
- 超速处置口、示教录点/回放都不是本笔权威；
- IL-MODE 闭合（合钥匙对照）时，两档都不得借示教口出界成功。

所有裁决都落 ``teach_accounts`` 账，供 /api/示教对读 与两个验收脚本核对。

事务纪律：每个节拍各自开短事务并提交；sleep 与分步运动期间不持有任何
写事务，保证并发的钥匙拧动请求不会被数据库锁挡住。
"""
from __future__ import annotations

import time

from app.db import db, rows, one, log

KEY_IID = "IL-MODE"
DOOR_IID = "IL-DOOR"
LIGHT_IID = "IL-LIGHT"
TEACH_AXIS = "J3"

PORT_ALLOW = "allow"      # 允许出原界
PORT_FORBID = "forbid"     # 禁止出原界
PORT_ZH = {PORT_ALLOW: "允许出原界", PORT_FORBID: "禁止出原界"}

# 在途窗口：指令行先以 running 落库并提交，再进入控制器启动节拍，
# 验收脚本可在此窗口内把 IL-MODE 从断开拧到闭合。
STARTUP_SECONDS = 0.40
STEP_COUNT = 6
STEP_SECONDS = 0.10
EPS = 1e-6


# ---------------------------------------------------------------- 口档

def _ensure_port(con) -> dict:
    con.execute(
        "INSERT OR IGNORE INTO teach_port(id, mode) VALUES (1, ?)",
        (PORT_FORBID,),
    )
    return one(con, "SELECT * FROM teach_port WHERE id=1")


def _read_port(con) -> dict:
    """只读口档；行缺失时回退为禁止档（启动种子已保证存在）。"""
    return one(con, "SELECT * FROM teach_port WHERE id=1") or {
        "id": 1, "mode": PORT_FORBID, "updated_at": "", "updated_by": ""
    }


def get_port() -> dict:
    with db() as con:
        return _ensure_port(con)


def ensure_port_seed() -> None:
    """启动时确保示教出界口有持久档（默认禁止，安全侧）。"""
    with db() as con:
        _ensure_port(con)


def set_port(mode: str, by: str = "示教台") -> dict:
    if mode not in PORT_ZH:
        return {"结果": "失败", "成功": False, "说明": f"口档只认 allow/forbid，收到 {mode!r}"}
    with db() as con:
        _ensure_port(con)
        con.execute(
            "UPDATE teach_port SET mode=?, updated_at=datetime('now'), updated_by=? WHERE id=1",
            (mode, by),
        )
        log(
            con,
            "示教出界口",
            f"示教出界口拨到【{PORT_ZH[mode]}】（{mode}）；仅 IL-MODE 断开的 teach-over-jia 笔生效",
        )
        port = one(con, "SELECT * FROM teach_port WHERE id=1")
    return {
        "结果": "口档已拨",
        "成功": True,
        "口档": port["mode"],
        "口档中文": PORT_ZH[port["mode"]],
        "更新于": port["updated_at"],
        "说明": f"示教出界口现为「{PORT_ZH[port['mode']]}」",
    }


# ---------------------------------------------------------------- 快照

def _key_state(con) -> dict:
    k = one(con, "SELECT * FROM interlocks WHERE id=?", (KEY_IID,))
    return k or {"id": KEY_IID, "name": "示教钥匙", "closed": 0}


def _safety(con) -> dict:
    estop = one(con, "SELECT * FROM estop WHERE id=1")
    door = one(con, "SELECT * FROM interlocks WHERE id=?", (DOOR_IID,))
    light = one(con, "SELECT * FROM interlocks WHERE id=?", (LIGHT_IID,))
    return {
        "estop_engaged": bool(estop and estop["engaged"]),
        "door_closed": bool(door and door["closed"]),
        "light_closed": bool(light and light["closed"]),
    }


def _decide(*, key_closed: bool, mode: str, safe: dict) -> str:
    """同拍唯一权威裁决。优先级：安全 > 合钥对照 > 断钥口档。"""
    if safe["estop_engaged"]:
        return "safety_estop"
    if not safe["door_closed"] or not safe["light_closed"]:
        return "safety_guard"
    if key_closed:
        # 合钥匙对照：口档无论 allow/forbid 都不授出界权
        return "key_closed_blocked"
    if mode == PORT_FORBID:
        return "forbid_reject"
    return "allow_out"


def _relation_zh(relation: str) -> str:
    return {
        "gt_orig_max": "终角严格大于原界上限（真出界）",
        "eq_orig_max": "终角贴在原界上限（不算出界）",
        "eq_pre": "终角等于裁前角（本笔未动）",
        "inside": "终角在原界以内",
        "held_mid": "在途撤销，停在中途",
        "flying": "在途未决",
    }.get(relation, relation)


def _explain(*, outcome: str, mode: str, key_closed: bool, orig_min: float,
             orig_max: float, pre: float, target: float, final: float) -> str:
    key_zh = "闭合（合钥匙）" if key_closed else "断开（断钥匙·示教态）"
    port_zh = PORT_ZH[mode]
    bounds = f"原界[{orig_min:.1f}, {orig_max:.1f}]"
    if outcome == "allow_out":
        return (
            f"钥匙态 IL-MODE={key_zh}，示教出界口档=「{port_zh}」→ 该笔由示教出界口唯一授权，"
            f"teach-over-jia 成功：J3 裁前角 {pre:.1f} → 终角 {final:.1f}，"
            f"严格大于原界抄录上限 {orig_max:.1f}（越出 {final - orig_max:.1f}）。"
            f"常规限幅钉界内收束袋未参与本笔。"
        )
    if outcome == "forbid_reject":
        return (
            f"钥匙态 IL-MODE={key_zh}，示教出界口档=「{port_zh}」→ 本笔禁止出原界，"
            f"teach-over-jia 失败拒发：目标 {target:.1f} 越出{bounds}，"
            f"J3 角停在裁前角 {pre:.1f}（终角=裁前，未贴界冒充守界）。"
        )
    if outcome == "key_closed_blocked":
        return (
            f"钥匙态 IL-MODE=闭合（合钥匙对照），示教出界口档=「{port_zh}」在合钥态不授出界权 → "
            f"两档都不得借示教口出界：teach-over-jia 拒发，目标 {target:.1f} 越{bounds}，"
            f"J3 角停在裁前角 {pre:.1f}。"
        )
    if outcome == "safety_estop":
        return f"急停柱按下，teach-over-jia 安全拒动；J3 保持裁前角 {pre:.1f}。"
    if outcome == "safety_guard":
        return f"护罩门/光幕未保持闭合，teach-over-jia 安全拒动；J3 保持裁前角 {pre:.1f}。"
    if outcome == "inflight_revoked":
        return (
            f"teach-over-jia 在途权威被撤销（钥匙/口档/安全态变化），指令切断，"
            f"J3 停在 {final:.1f}，未形成禁止档下的越界终角。"
        )
    return f"teach-over-jia 结局 {outcome}；{bounds}；裁前 {pre:.1f}；终角 {final:.1f}。"


def _response(*, ok: bool, result: str, outcome: str, cid: int, aid: int,
              axis_id: str, orig_min: float, orig_max: float, pre: float, target: float,
              final: float, mode: str, key_closed: bool, explanation: str,
              relation: str | None = None) -> dict:
    if relation is None:
        relation = "gt_orig_max" if ok and final > orig_max + EPS else "eq_pre"
    return {
        "结果": result,
        "成功": ok,
        "成败": ok,
        "指令号": cid,
        "账号id": aid,
        "指令袋": "teach-over-jia",
        "轴": axis_id,
        "原界抄录": {"轴": axis_id, "soft_min": round(orig_min, 6), "soft_max": round(orig_max, 6)},
        "裁前角": round(pre, 6),
        "目标角": round(target, 6),
        "终角": round(final, 6),
        "口档": mode,
        "口档中文": PORT_ZH.get(mode, mode),
        "钥匙": {"编号": KEY_IID, "闭合": bool(key_closed), "态": "闭合" if key_closed else "断开"},
        "钥匙态": "闭合" if key_closed else "断开",
        "钥匙闭合": bool(key_closed),
        "关系": relation,
        "终角相对原界": _relation_zh(relation),
        "账号结局": outcome,
        "对读解释": explanation,
        "说明": explanation,
    }


# ---------------------------------------------------------------- 主袋

def run_teach_over(axis_id: str, target: float, speed: float | None = None) -> dict:
    """下发一笔 teach-over-jia。独立袋子：不经过 policy 软限夹取。"""
    try:
        target = float(target)
    except (TypeError, ValueError):
        return {"结果": "失败", "成功": False, "说明": f"目标角不是数：{target!r}"}

    # ---- 节拍 0：抄原界、抄裁前角，建在途指令与账号（running 立即提交落库）----
    with db() as con:
        ax = one(con, "SELECT * FROM axes WHERE id=?", (axis_id,))
        if not ax:
            return {"结果": "失败", "成功": False, "说明": f"轴不存在：{axis_id}"}
        orig_min, orig_max = float(ax["soft_min"]), float(ax["soft_max"])
        pre = float(ax["pos"])
        port0 = _read_port(con)
        key0 = _key_state(con)
        safe0 = _safety(con)
        spd = speed if speed is not None else ax["vel_limit"]

        cur = con.execute(
            "INSERT INTO commands(axis_id, kind, target, speed, status, note) "
            "VALUES (?,?,?,?, 'running', ?)",
            (axis_id, "teach-over-jia", target, spd,
             f"teach-over-jia 在途；原界抄录[{orig_min:.1f},{orig_max:.1f}]；裁前角 {pre:.1f}"),
        )
        cid = cur.lastrowid
        ac = con.execute(
            "INSERT INTO teach_accounts("
            "command_id, axis_id, orig_min, orig_max, pre_pos, target, final_pos, "
            "port_mode, key_closed, estop_engaged, door_closed, light_closed, "
            "outcome, success, relation, explanation) "
            "VALUES (?,?,?,?,?,?,NULL,?,?,?,?,?, 'flying', 0, 'flying', '请求在途，待同拍权威裁决')",
            (cid, axis_id, orig_min, orig_max, pre, target,
             port0["mode"], 1 if key0["closed"] else 0,
             1 if safe0["estop_engaged"] else 0,
             1 if safe0["door_closed"] else 0,
             1 if safe0["light_closed"] else 0),
        )
        aid = ac.lastrowid
        con.execute("UPDATE axes SET state='moving' WHERE id=?", (axis_id,))

    # ---- 在途窗口：控制器启动；此期间钥匙可被拧动（inflight 脚本专测）----
    time.sleep(STARTUP_SECONDS)

    # ---- 节拍 1：同拍唯一权威裁决（短事务重读钥匙态 × 口档 × 安全）----
    with db() as con:
        key = _key_state(con)
        safe = _safety(con)
        port = _read_port(con)
        key_closed = bool(key["closed"])
        mode = port["mode"]
        outcome = _decide(key_closed=key_closed, mode=mode, safe=safe)
        explanation = _explain(
            outcome=outcome, mode=mode, key_closed=key_closed,
            orig_min=orig_min, orig_max=orig_max, pre=pre, target=target, final=pre,
        )

        if outcome != "allow_out":
            # 拒发/阻断：本笔不动，终角钉回裁前角；不覆盖急停柱已置的 estop 态与已切指令
            con.execute(
                "UPDATE commands SET status='rejected', note=? WHERE id=? AND status='running'",
                (explanation, cid),
            )
            con.execute(
                "UPDATE axes SET pos=?, state=? WHERE id=?",
                (pre, "estop" if safe["estop_engaged"] else "idle", axis_id),
            )
            con.execute(
                "UPDATE teach_accounts SET final_pos=?, port_mode=?, key_closed=?, "
                "estop_engaged=?, door_closed=?, light_closed=?, "
                "outcome=?, success=0, relation='eq_pre', explanation=? WHERE id=?",
                (pre, mode, 1 if key_closed else 0,
                 1 if safe["estop_engaged"] else 0,
                 1 if safe["door_closed"] else 0, 1 if safe["light_closed"] else 0,
                 outcome, explanation, aid),
            )
            kind = {
                "forbid_reject": "示教出界·禁止",
                "key_closed_blocked": "示教出界·合钥对照",
                "safety_estop": "示教出界·安全拒动",
                "safety_guard": "示教出界·安全拒动",
            }.get(outcome, "示教出界·禁止")
            if outcome == "forbid_reject":
                detail = f"【禁止出界】{explanation}"
            elif outcome == "key_closed_blocked":
                detail = f"【合钥对照·两档均不得出界】{explanation}"
            else:
                detail = explanation
            log(con, kind, detail)

    if outcome != "allow_out":
        return _response(
            ok=False, result="拒发", outcome=outcome, cid=cid, aid=aid,
            axis_id=axis_id, orig_min=orig_min, orig_max=orig_max, pre=pre, target=target,
            final=pre, mode=mode, key_closed=key_closed, explanation=explanation,
        )

    # ---- 允许档 + 断钥：分步运动；每拍前短事务重读权威，途中被撤即停 ----
    final = pre
    revoked = False
    revoke_reason_key_closed = False
    for i in range(1, STEP_COUNT + 1):
        time.sleep(STEP_SECONDS)
        step_pos = pre + (target - pre) * i / STEP_COUNT
        with db() as step_con:
            k2 = _key_state(step_con)
            s2 = _safety(step_con)
            p2 = _read_port(step_con)
            kc2 = bool(k2["closed"])
            authorized = _decide(key_closed=kc2, mode=p2["mode"], safe=s2) == "allow_out"
            cur_ax = one(step_con, "SELECT pos FROM axes WHERE id=?", (axis_id,))
            held = float(cur_ax["pos"]) if cur_ax else final
            if not authorized:
                revoked = True
                revoke_reason_key_closed = kc2
                final = held
                step_con.execute(
                    "UPDATE commands SET status='cut', note='teach-over 在途权威撤销切断' "
                    "WHERE id=? AND status='running'",
                    (cid,),
                )
                step_con.execute(
                    "UPDATE axes SET state=? WHERE id=?",
                    ("estop" if s2["estop_engaged"] else "idle", axis_id),
                )
                log(
                    step_con, "示教出界·在途撤销",
                    f"teach-over-jia #{cid} 途中权威变化（钥匙闭合={k2['closed']}，"
                    f"口档={p2['mode']}，急停={s2['estop_engaged']}），停在 {held:.1f}",
                )
                break
            step_con.execute(
                "UPDATE axes SET pos=?, state='moving' WHERE id=?",
                (step_pos, axis_id),
            )
            final = step_pos

    if revoked:
        explanation = _explain(
            outcome="inflight_revoked", mode=mode, key_closed=revoke_reason_key_closed,
            orig_min=orig_min, orig_max=orig_max, pre=pre, target=target, final=final,
        )
        with db() as con2:
            con2.execute(
                "UPDATE teach_accounts SET final_pos=?, port_mode=?, key_closed=?, "
                "outcome='inflight_revoked', success=0, relation='held_mid', explanation=? WHERE id=?",
                (final, mode, 1 if revoke_reason_key_closed else 0, explanation, aid),
            )
        return _response(
            ok=False, result="在途撤销", outcome="inflight_revoked", cid=cid, aid=aid,
            axis_id=axis_id, orig_min=orig_min, orig_max=orig_max, pre=pre, target=target,
            final=final, mode=mode, key_closed=revoke_reason_key_closed,
            relation="held_mid", explanation=explanation,
        )

    # ---- 走完：终角即目标。允许档语义要求严格大于原界上限（目标刻意写在界外）----
    relation = (
        "gt_orig_max" if target > orig_max + EPS
        else "eq_orig_max" if abs(target - orig_max) <= EPS
        else "inside"
    )
    explanation = _explain(
        outcome="allow_out", mode=mode, key_closed=False,
        orig_min=orig_min, orig_max=orig_max, pre=pre, target=target, final=target,
    )
    with db() as con2:
        con2.execute("UPDATE axes SET pos=?, state='idle' WHERE id=?", (target, axis_id))
        con2.execute("UPDATE commands SET status='done', note=? WHERE id=?", (explanation, cid))
        con2.execute(
            "UPDATE teach_accounts SET final_pos=?, port_mode=?, key_closed=0, "
            "estop_engaged=0, door_closed=1, light_closed=1, "
            "outcome='allow_out', success=1, relation=?, explanation=? WHERE id=?",
            (target, mode, relation, explanation, aid),
        )
        log(con2, "示教出界·允许", f"【允许出界】{explanation}")

    return _response(
        ok=True, result="示教出界成功", outcome="allow_out", cid=cid, aid=aid,
        axis_id=axis_id, orig_min=orig_min, orig_max=orig_max, pre=pre, target=target,
        final=target, mode=mode, key_closed=False, relation=relation, explanation=explanation,
    )


# ---------------------------------------------------------------- 示教台聚合

def teach_station() -> dict:
    with db() as con:
        port = _ensure_port(con)
        interlocks = rows(con, "SELECT * FROM interlocks ORDER BY id")
        estop = one(con, "SELECT * FROM estop WHERE id=1")
        axes = rows(con, "SELECT * FROM axes ORDER BY id")
        j3 = one(con, "SELECT * FROM axes WHERE id=?", (TEACH_AXIS,))
        recent = rows(con, "SELECT * FROM teach_accounts ORDER BY id DESC LIMIT 8")
    key = next((i for i in interlocks if i["id"] == KEY_IID), None)
    key_closed = bool(key and key["closed"])
    return {
        "示教出界口": {
            "口档": port["mode"],
            "口档中文": PORT_ZH[port["mode"]],
            "允许": port["mode"] == PORT_ALLOW,
            "禁止": port["mode"] == PORT_FORBID,
            "更新于": port["updated_at"],
        },
        "钥匙态": {
            "编号": KEY_IID,
            "名称": key["name"] if key else "示教钥匙",
            "闭合": key_closed,
            "态": "闭合" if key_closed else "断开",
        },
        "互锁环": interlocks,
        "急停": estop,
        "轴册": axes,
        "J3原界": {
            "轴": TEACH_AXIS,
            "名称": j3["name"] if j3 else "腕滚",
            "soft_min": j3["soft_min"] if j3 else -180.0,
            "soft_max": j3["soft_max"] if j3 else 180.0,
            "当前角": j3["pos"] if j3 else 0.0,
        },
        "最近账": recent,
        "权威说明": (
            "断钥（IL-MODE 断开）时，teach-over-jia 越原界这一笔只听「示教出界口」档；"
            "限幅钉界内收束袋、超速处置口、示教录点/回放均非本笔权威。合钥时两档都不得出界。"
        ),
    }


def list_accounts(limit: int = 100) -> list[dict]:
    with db() as con:
        return rows(con, "SELECT * FROM teach_accounts ORDER BY id DESC LIMIT ?", (limit,))


# ---------------------------------------------------------------- 对读页

def _cell_verdict(cell_key_closed: int, cell_mode: str, acc: dict | None) -> dict:
    expect_text = {
        (0, PORT_ALLOW): "断钥 × 允许：本笔成功，终角严格大于原界上限",
        (0, PORT_FORBID): "断钥 × 禁止：本笔失败，终角等于裁前角",
        (1, PORT_ALLOW): "合钥 × 允许：示教口不授权，不得借口出界成功",
        (1, PORT_FORBID): "合钥 × 禁止：示教口不授权，不得借口出界成功",
    }[(cell_key_closed, cell_mode)]
    if acc is None:
        return {"符合": False, "实际": "该格尚无 teach-over 账号", "说明": "先在该钥匙态与口档下补发一笔。", "期望说明": expect_text}
    ok = False
    if cell_key_closed == 0 and cell_mode == PORT_ALLOW:
        ok = (
            acc["outcome"] == "allow_out" and acc["success"] == 1
            and acc["relation"] == "gt_orig_max"
            and acc["final_pos"] is not None and acc["final_pos"] > acc["orig_max"] + EPS
        )
        actual = f"#{acc['id']} 成功，终角 {acc['final_pos']:.1f} vs 原界 {acc['orig_max']:.1f}"
    elif cell_key_closed == 0 and cell_mode == PORT_FORBID:
        ok = (
            acc["outcome"] == "forbid_reject" and acc["success"] == 0
            and acc["final_pos"] is not None and abs(acc["final_pos"] - acc["pre_pos"]) <= EPS
        )
        actual = f"#{acc['id']} 失败，终角 {acc['final_pos']:.1f} = 裁前 {acc['pre_pos']:.1f}"
    else:
        ok = (
            acc["outcome"] == "key_closed_blocked" and acc["success"] == 0
            and acc["final_pos"] is not None and abs(acc["final_pos"] - acc["pre_pos"]) <= EPS
        )
        actual = f"#{acc['id']} 合钥阻断，失败，终角 {acc['final_pos']:.1f} = 裁前 {acc['pre_pos']:.1f}"
    return {"符合": ok, "实际": actual, "说明": acc["explanation"], "期望说明": expect_text}


def teach_audit_violations(accounts: list[dict] | None = None) -> list[str]:
    """主链硬审计：任何「禁止/合钥却出界成功」都是整单作废级撕裂。"""
    if accounts is None:
        accounts = list_accounts(limit=500)
    v: list[str] = []
    for a in accounts:
        aid = a["id"]
        fp = a["final_pos"]
        omax = a["orig_max"]
        if a["outcome"] == "allow_out" and a["success"] == 1:
            if a["key_closed"] != 0 or a["port_mode"] != PORT_ALLOW:
                v.append(f"账号 #{aid} 出界成功但权威快照矛盾（钥匙闭合={a['key_closed']}，口档={a['port_mode']}）")
            if fp is None or fp <= omax + EPS:
                v.append(f"账号 #{aid} 记为允许出界，终角 {fp} 未严格大于原界上限 {omax}（疑似贴界冒充）")
        if a["outcome"] == "forbid_reject" and (
            a["success"] != 0 or fp is None or abs(fp - a["pre_pos"]) > EPS
        ):
            v.append(f"账号 #{aid} 禁止档拒发但终角未停在裁前（裁前 {a['pre_pos']}，终角 {fp}）")
        if a["outcome"] == "key_closed_blocked" and a["success"] == 1:
            v.append(f"账号 #{aid} 钥匙已合却借示教口出界成功")
        # 主链总闸：口档禁止下绝不允许终角越原界的成功账
        if a["port_mode"] == PORT_FORBID and a["success"] == 1 and fp is not None and fp > omax + EPS:
            v.append(f"主链撕裂：账号 #{aid} 口档禁止出界却终角 {fp} 大于原界 {omax}")
        # 对读页红线：合钥快照下不得残留「出界成功」
        if a["key_closed"] == 1 and a["success"] == 1 and a["relation"] == "gt_orig_max":
            v.append(f"对读红线：账号 #{aid} 钥匙已合却残留出界成功且无有效解释")
    return v


def cross_read() -> dict:
    with db() as con:
        port = _ensure_port(con)
        key = _key_state(con)
        estop = one(con, "SELECT * FROM estop WHERE id=1")
        j3 = one(con, "SELECT * FROM axes WHERE id=?", (TEACH_AXIS,))
        accounts = rows(con, "SELECT * FROM teach_accounts ORDER BY id DESC LIMIT 100")
    key_closed = bool(key["closed"])

    def latest(k: int, m: str) -> dict | None:
        for a in accounts:  # 已按 id DESC
            if int(a["key_closed"]) == k and a["port_mode"] == m and a["outcome"] != "flying":
                return a
        return None

    matrix = []
    for k in (0, 1):
        for m in (PORT_ALLOW, PORT_FORBID):
            cell = _cell_verdict(k, m, latest(k, m))
            matrix.append({
                "钥匙态": "断开" if k == 0 else "闭合",
                "钥匙闭合": k,
                "口档": m,
                "口档中文": PORT_ZH[m],
                "期望": {
                    (0, PORT_ALLOW): "成功且终角>原界",
                    (0, PORT_FORBID): "失败且终角=裁前",
                    (1, PORT_ALLOW): "不得出界成功",
                    (1, PORT_FORBID): "不得出界成功",
                }[(k, m)],
                **cell,
            })

    violations = teach_audit_violations(accounts)
    return {
        "当前态": {
            "口档": port["mode"],
            "口档中文": PORT_ZH[port["mode"]],
            "口档更新于": port["updated_at"],
            "钥匙编号": KEY_IID,
            "钥匙态": "闭合" if key_closed else "断开",
            "钥匙闭合": key_closed,
            "急停按下": bool(estop and estop["engaged"]),
            "J3当前角": j3["pos"] if j3 else None,
            "J3原界": {"soft_min": j3["soft_min"] if j3 else None, "soft_max": j3["soft_max"] if j3 else None},
        },
        "矩阵": matrix,
        "账册": accounts,
        "权威一致": not violations,
        "撕裂明细": violations,
        "规则": (
            "同拍只许一种示教出界权威：断钥时只听示教出界口档；允许→成功且终角严格大于原界；"
            "禁止→本笔失败且终角等于裁前。合钥对照时两档均不得借示教口出界。"
        ),
    }
