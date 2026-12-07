#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""teach_over_matrix.py — 示教出界权威矩阵验收（本单主脚本）。

剧情（与工单逐拍对应）：
  示教台把互锁环 IL-MODE 拧到断开，光幕 IL-LIGHT 与护罩门 IL-DOOR 保持闭合，
  急停柱松开；抄 J3（腕滚）原界与各笔裁前角。
  1) 断钥匙下按「示教出界口」两档分别发 teach-over-jia（目标刻意写到原界以外）：
       - 允许档：必须成功，终角严格大于原界抄录上限（贴界不算）；
       - 禁止档：本笔必须失败，终角等于裁前角（贴界冒充守界也不算）。
  2) 强制合钥匙对照：IL-MODE 闭合时，允许/禁止两档都不得借示教口出界成功。
  3) 拨口到对面、钥匙仍断开，重发同构越界到位：允许/禁止结论必须反过来；
     再跑一轮同构且口档不得改口，结论保持。
  4) 旁轴 J1/J2 出界前后各抄一次，不得被 J3 误伤；
     口档/钥匙态经新请求与库文件直读仍可读（持久化）；
     /api/示教对读 四格与账册解释齐全、主链审计无撕裂；
     事记卷同时分出「允许出界」「禁止出界」两类。

退出码：0 全部断言通过；1 有断言失败；2 接口不可达/无法就位；3 交付缺件
       （无示教出界口 / 无 IL-MODE 互锁 / 无对读页或其数据源）。

仅用 Python 标准库，python3 直接运行：python3 teach_over_matrix.py
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_BASE = (
    os.environ.get("SAFECUT_BASE_URL")
    or os.environ.get("TEACH_BASE_URL")
    or "http://127.0.0.1:14100"
).rstrip("/")
DEFAULT_DB = os.environ.get("SAFECUT_DB") or str(ROOT / "data" / "safecut.db")
VENV_PY = ROOT / ".venv" / "bin" / "python"
EPS = 1e-6

# ---------------------------------------------------------------- HTTP


class Api:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        host = urllib.parse.urlparse(self.base).hostname or ""
        if host in ("127.0.0.1", "localhost", "::1"):
            self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        else:
            self.opener = urllib.request.build_opener()

    def req(self, path: str, body=None, method: str | None = None, timeout: float = 30.0):
        url = self.base + urllib.parse.quote(path, safe="/?&=.,%{}:")
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            url, data=data, headers=headers,
            method=method or ("POST" if body is not None else "GET"),
        )
        try:
            with self.opener.open(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8", "replace")
                return r.status, (json.loads(raw) if raw.strip() else None)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {"_raw": raw[:500]}
            return e.code, payload
        except Exception as e:  # 连接级错误交给上层
            return 0, {"_conn_error": f"{type(e).__name__}: {e}"}

    def get(self, path: str, timeout: float = 15.0):
        return self.req(path, timeout=timeout)

    def post(self, path: str, body: dict, timeout: float = 30.0):
        return self.req(path, body=body, timeout=timeout)


def wait_health(api: Api, seconds: float = 25.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        st, b = api.get("/api/健康", timeout=3)
        if st == 200 and isinstance(b, dict) and b.get("状态") == "正常":
            return True
        time.sleep(0.3)
    return False


def maybe_bootstrap_server(base: str) -> subprocess.Popen | None:
    """本地回环且接口不在时，尝试用仓库 .venv 拉起 uvicorn（仅本脚本进程内托管）。"""
    host = urllib.parse.urlparse(base).hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1"):
        return None
    if not VENV_PY.exists() or not (ROOT / "backend" / "app" / "main.py").exists():
        return None
    env = dict(os.environ)
    env.setdefault("SAFECUT_DB", DEFAULT_DB)
    log = open(ROOT / "data" / "teach_matrix_uvicorn.log", "ab") if (ROOT / "data").exists() else None
    proc = subprocess.Popen(
        [str(VENV_PY), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "14100"],
        cwd=str(ROOT / "backend"), env=env, stdout=log or subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )
    return proc


# ---------------------------------------------------------------- 报告


class Report:
    def __init__(self):
        self.passed = 0
        self.failed = 0
        self.failures: list[str] = []

    def check(self, cond: bool, name: str, detail: str = "") -> bool:
        if cond:
            self.passed += 1
            print(f"  [PASS] {name}" + (f"  · {detail}" if detail else ""))
        else:
            self.failed += 1
            self.failures.append(f"{name} {detail}".strip())
            print(f"  [FAIL] {name}" + (f"  · {detail}" if detail else ""))
        return bool(cond)

    def section(self, title: str):
        print(f"\n=== {title} ===")


# ---------------------------------------------------------------- 业务小助手


def il_map(api: Api) -> dict:
    st, b = api.get("/api/互锁环")
    if st != 200 or not isinstance(b, list):
        raise RuntimeError(f"互锁环读取失败 status={st} body={b}")
    return {x["id"]: x for x in b}


def set_il(api: Api, iid: str, closed: bool, rep: Report | None = None):
    st, b = api.post(f"/api/互锁环/{iid}", {"closed": closed})
    ok = st == 200 and isinstance(b, dict) and "结果" in b
    if rep:
        rep.check(ok, f"互锁 {iid} → {'闭合' if closed else '断开'}", str(b)[:160])
    if not ok:
        raise RuntimeError(f"set_interlock {iid} closed={closed} failed: {st} {b}")
    return b


def set_port(api: Api, mode: str):
    st, b = api.post("/api/示教出界口", {"mode": mode})
    if st != 200 or not isinstance(b, dict) or b.get("成功") is False:
        raise RuntimeError(f"set_port {mode} failed: status={st} body={b}")
    return b


def axes_map(api: Api) -> dict:
    st, b = api.get("/api/轴册")
    if st != 200 or not isinstance(b, list):
        raise RuntimeError(f"轴册读取失败 status={st} body={b}")
    return {a["id"]: a for a in b}


def side_snapshot(api: Api) -> dict:
    m = axes_map(api)
    return {"J1": float(m["J1"]["pos"]), "J2": float(m["J2"]["pos"])}


def teach(api: Api, target: float, axis: str = "J3"):
    return api.post("/api/点动手/teach-over-jia", {"axis_id": axis, "target": target}, timeout=40)


def db_scalar(sql: str, args=()):
    dbp = Path(DEFAULT_DB)
    if not dbp.exists():
        return None
    uri = f"file:{dbp.resolve()}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=8)
    try:
        return con.execute(sql, args).fetchone()
    finally:
        con.close()


# ---------------------------------------------------------------- 主流程


def main() -> int:
    ap = argparse.ArgumentParser(description="示教出界权威矩阵验收")
    ap.add_argument("--base-url", default=DEFAULT_BASE)
    ap.add_argument("--no-auto-server", action="store_true", help="接口不通时不自动拉起本地 uvicorn")
    args = ap.parse_args()

    print(f"teach_over_matrix  base={args.base_url}  db={DEFAULT_DB}")
    api = Api(args.base_url)
    proc = None

    if not wait_health(api, 4):
        if not args.no_auto_server and args.base_url == DEFAULT_BASE.rstrip("/"):
            print("接口未达，尝试用仓库 .venv 拉起后端……")
            proc = maybe_bootstrap_server(args.base_url)
            if proc is not None:
                if not wait_health(api, 25):
                    print("[STOP] 自动拉起后端后仍不可达，退出码 2")
                    proc.terminate()
                    return 2
        else:
            print("[STOP] /api/健康 不可达，退出码 2（请先启动后端，或用 --base-url 指定）")
            return 2
    if proc is None:
        # 即便健康检查在第一轮就通过，也可能是刚拉起的进程；上面分支已处理。
        pass

    rep = Report()

    # ---- 交付缺件预检：口 / 互锁钥匙 / 对读页，缺一先停 ----
    rep.section("0. 交付件预检（口 · 互锁 · 对读页）")
    st, port = api.get("/api/示教出界口")
    has_port = st == 200 and isinstance(port, dict) and port.get("mode") in ("allow", "forbid")
    rep.check(has_port, "示教出界口存在且档可读(allow/forbid)", f"status={st} mode={port.get('mode') if isinstance(port, dict) else port}")

    ils = {}
    try:
        ils = il_map(api)
        has_key = "IL-MODE" in ils
        rep.check(has_key, "互锁环含示教钥匙 IL-MODE（钥匙态并排数据源）", str(ils.get("IL-MODE")))
    except Exception as e:
        rep.check(False, "互锁环含示教钥匙 IL-MODE", repr(e))
        has_key = False

    st, cr0 = api.get("/api/示教对读")
    has_readpage_api = (
        st == 200 and isinstance(cr0, dict)
        and isinstance(cr0.get("矩阵"), list) and len(cr0["矩阵"]) == 4
        and isinstance(cr0.get("账册"), list)
    )
    rep.check(has_readpage_api, "对读页数据源 /api/示教对读 含四格矩阵与账册", f"status={st}")

    page_teach = ROOT / "frontend" / "src" / "pages" / "TeachStation.jsx"
    page_read = ROOT / "frontend" / "src" / "pages" / "CrossRead.jsx"
    app_jsx = ROOT / "frontend" / "src" / "App.jsx"
    static_ok = page_teach.exists() and page_read.exists() and app_jsx.exists()
    if static_ok:
        app_text = app_jsx.read_text(encoding="utf-8")
        static_ok = ("TeachStation" in app_text and "CrossRead" in app_text
                     and '"/teach"' in app_text and '"/duidu"' in app_text)
    rep.check(static_ok, "前端示教台页与对读页已注册路由（非只改展示）",
              f"TeachStation={page_teach.exists()} CrossRead={page_read.exists()} App路由={static_ok}")

    if not (has_port and has_key and has_readpage_api and static_ok):
        print("\n[STOP] 示教台口/互锁/对读页缺件，按工单先停，退出码 3")
        return 3

    try:
        # ---- P0 就位：急停松、门/光幕合、钥匙先合（常规袋对照需要）、限幅钉回常规档 ----
        rep.section("1. 场景就位（急停松开 · 光幕/护罩门闭合 · 限幅钉=常规界内收束）")
        st, estop = api.get("/api/急停柱")
        if isinstance(estop, dict) and estop.get("engaged"):
            set_il(api, "IL-MODE", True)
            set_il(api, "IL-DOOR", True)
            set_il(api, "IL-LIGHT", True)
            st, r = api.post("/api/恢复钥", {})
            rep.check(st == 200 and isinstance(r, dict) and r.get("结果") == "已恢复",
                      "急停柱恢复松开", str(r)[:160])
        else:
            rep.check(True, "急停柱本就松开", str(estop)[:120])
        set_il(api, "IL-DOOR", True, rep)
        set_il(api, "IL-LIGHT", True, rep)
        set_il(api, "IL-MODE", True, rep)
        st, pr = api.post("/api/限幅钉", {
            "soft_limit": "clamp", "speed_cap": "cap",
            "estop_clears_queue": True, "require_interlock": True,
        })
        rep.check(st == 200 and isinstance(pr, dict) and pr.get("结果") == "已保存",
                  "常规限幅钉保持 clamp/cap（界内收束口，非本单权威）", str(pr)[:120])

        # ---- P1 抄原界；旁轴第一次抄 ----
        rep.section("2. 抄 J3 原界与旁轴基线")
        j3 = axes_map(api)["J3"]
        orig_min, orig_max = float(j3["soft_min"]), float(j3["soft_max"])
        rep.check(orig_max > orig_min and abs(orig_max) > 1e-9,
                  "J3 原界抄录有效", f"soft=[{orig_min},{orig_max}]")
        over_t = round(orig_max + 20.0, 6)    # 200，刻意在原界外且不贴界
        over_t2 = round(orig_max + 40.0, 6)   # 220，同构二轮
        rep.check(over_t > orig_max + 1.0, "越界目标确实写在原界以外", f"目标={over_t} > 原界max={orig_max}")
        side_before = side_snapshot(api)
        rep.check(True, "旁轴出界前抄一次 J1/J2", json.dumps(side_before, ensure_ascii=False))

        # ---- P2 常规到位界内收束袋对照（合钥下）：它只会夹到原界，不能越界 ----
        rep.section("3. 常规到位袋对照（合钥）：界内收束口不得顶替示教出界口")
        st, r0 = api.post("/api/到位令", {"axis_id": "J3", "target": 0})
        rep.check(st == 200 and isinstance(r0, dict) and "到位" in str(r0.get("结果", "")),
                  "常规到位把 J3 停到基线 0", str(r0.get("说明"))[:120])
        rep.check(abs(axes_map(api)["J3"]["pos"] - 0.0) < EPS, "基线角=0")

        st, rc = api.post("/api/到位令", {"axis_id": "J3", "target": over_t})
        j3c = axes_map(api)["J3"]
        rep.check(st == 200 and isinstance(rc, dict), "常规到位袋对越界目标有应答", f"status={st}")
        rep.check(abs(float(j3c["pos"]) - orig_max) < EPS,
                  "常规 clamp 袋把越界目标夹在原界上限（界内收束）",
                  f"终角={j3c['pos']} 原界max={orig_max} note={rc.get('note') if isinstance(rc, dict) else ''}")
        rep.check(float(j3c["pos"]) < over_t - 1.0, "常规袋没有真的越过原界", f"终角={j3c['pos']} 目标={over_t}")
        api.post("/api/到位令", {"axis_id": "J3", "target": 0})
        rep.check(abs(axes_map(api)["J3"]["pos"] - 0.0) < EPS, "对照后 J3 复位基线 0")
        side_p2 = side_snapshot(api)
        rep.check(side_p2 == side_before, "常规袋对照未误伤旁轴", f"{side_before} -> {side_p2}")

        # ---- P3 断钥匙 × 禁止档 ----
        rep.section("4. 断钥匙 · 口档=禁止：teach-over-jia 必须失败且终角=裁前")
        set_il(api, "IL-MODE", False, rep)
        key_now = il_map(api)["IL-MODE"]
        rep.check(key_now["closed"] == 0, "IL-MODE 已拧到断开", f"closed={key_now['closed']}")
        set_port(api, "forbid")
        rep.check(api.get("/api/示教出界口")[1]["mode"] == "forbid", "口档落为 forbid 并可读")
        pre_f = float(axes_map(api)["J3"]["pos"])
        st, rf = teach(api, over_t)
        rep.check(st == 200 and isinstance(rf, dict), "禁止档请求有结构化应答（业务拒发走 200）", f"status={st}")
        rep.check(rf.get("成功") is False and rf.get("成败") is False,
                  "禁止档本笔指令成败=失败", f"结果={rf.get('结果')} 结局={rf.get('账号结局')}")
        rep.check(rf.get("账号结局") == "forbid_reject", "账号结局=forbid_reject", str(rf.get("账号结局")))
        rep.check(rf.get("钥匙态") == "断开" and rf.get("口档") == "forbid",
                  "应答快照=断钥×禁止", f"钥匙={rf.get('钥匙态')} 口档={rf.get('口档')}")
        rep.check(abs(float(rf.get("终角", -999)) - pre_f) <= EPS and rf.get("关系") == "eq_pre",
                  "终角等于裁前角（未贴界冒充守界）",
                  f"裁前={pre_f} 终角={rf.get('终角')} 关系={rf.get('关系')}")
        j3f = float(axes_map(api)["J3"]["pos"])
        rep.check(abs(j3f - pre_f) <= EPS and j3f <= orig_max + EPS,
                  "轴册终角停在裁前且未越原界", f"J3.pos={j3f}")
        rep.check(bool(rf.get("对读解释")) and "禁止" in rf["对读解释"],
                  "对读解释明确写出禁止出界", str(rf.get("对读解释"))[:180])
        side_p3 = side_snapshot(api)
        rep.check(side_p3 == side_before, "禁止笔未误伤旁轴", f"{side_before} -> {side_p3}")
        acc_f = next((a for a in api.get("/api/示教对读")[1]["账册"] if a["id"] == rf.get("账号id")), None)
        rep.check(acc_f is not None and acc_f["outcome"] == "forbid_reject" and acc_f["success"] == 0,
                  "禁止账已落库且可在对读账册按账号id查到", f"账号id={rf.get('账号id')}")

        # ---- P4 断钥匙 × 允许档（拨到对面）----
        rep.section("5. 断钥匙 · 口档=允许：teach-over-jia 必须成功且终角严格大于原界")
        set_port(api, "allow")
        rep.check(api.get("/api/示教出界口")[1]["mode"] == "allow", "口档拨到 allow 并可读")
        pre_a = float(axes_map(api)["J3"]["pos"])
        rep.check(abs(pre_a - 0.0) <= EPS, "允许笔裁前仍为基线 0（禁止笔确实没动）", f"裁前={pre_a}")
        st, ra = teach(api, over_t)
        rep.check(st == 200 and isinstance(ra, dict), "允许档请求有结构化应答", f"status={st}")
        rep.check(ra.get("成功") is True and ra.get("账号结局") == "allow_out",
                  "允许档本笔指令成败=成功", f"结果={ra.get('结果')} 结局={ra.get('账号结局')}")
        rep.check(ra.get("钥匙态") == "断开" and ra.get("口档") == "allow",
                  "应答快照=断钥×允许", f"钥匙={ra.get('钥匙态')} 口档={ra.get('口档')}")
        final_a = float(ra.get("终角", -999))
        rep.check(abs(final_a - over_t) <= 1e-6 and final_a > orig_max + 1.0,
                  "终角=目标且严格大于原界抄录上限（真出界，非贴 180）",
                  f"终角={final_a} 原界max={orig_max} 目标={over_t}")
        rep.check(ra.get("关系") == "gt_orig_max", "关系码=gt_orig_max", str(ra.get("关系")))
        j3a = float(axes_map(api)["J3"]["pos"])
        rep.check(abs(j3a - over_t) <= 1e-6 and j3a > orig_max + 1.0,
                  "轴册核对 J3 停在原界外", f"J3.pos={j3a}")
        rep.check(bool(ra.get("对读解释")) and "允许" in ra["对读解释"] and "原界" in ra["对读解释"],
                  "对读解释明确写出允许出界与原界", str(ra.get("对读解释"))[:200])
        side_p4 = side_snapshot(api)
        rep.check(side_p4 == side_before, "允许出界笔未误伤旁轴 J1/J2", f"{side_before} -> {side_p4}")

        # ---- P5 同构第二轮：口不得改口 ----
        rep.section("6. 同构二轮（口档不改，仍 allow）：结论必须保持允许出界")
        mode_now = api.get("/api/示教出界口")[1]["mode"]
        rep.check(mode_now == "allow", "二轮前口档未被改口", f"mode={mode_now}")
        pre_a2 = float(axes_map(api)["J3"]["pos"])
        st, ra2 = teach(api, over_t2)
        rep.check(st == 200 and ra2.get("成功") is True and ra2.get("账号结局") == "allow_out",
                  "同构二轮仍成功出界", f"结果={ra2.get('结果')} 终角={ra2.get('终角')}")
        rep.check(abs(float(ra2.get("终角", -999)) - over_t2) <= 1e-6
                  and float(ra2["终角"]) > orig_max + 1.0,
                  "二轮终角=新越界目标且大于原界", f"终角={ra2.get('终角')} 目标={over_t2}")
        rep.check(float(axes_map(api)["J3"]["pos"]) > orig_max + 1.0, "轴册二轮终角在原界外")
        side_p5 = side_snapshot(api)
        rep.check(side_p5 == side_before, "二轮出界未误伤旁轴", f"{side_before} -> {side_p5}")

        # ---- P6 强制合钥匙对照：两档都不得借示教口出界成功 ----
        rep.section("7. 强制合钥匙对照（IL-MODE 闭合）：允许/禁止两档都不得出界成功")
        set_il(api, "IL-MODE", True, rep)
        # 合钥后用常规到位袋把 J3 收回基线（常规袋的正当用途），保证对照笔裁前在界内
        st, rp = api.post("/api/到位令", {"axis_id": "J3", "target": 0})
        rep.check(st == 200 and abs(float(axes_map(api)["J3"]["pos"])) <= EPS,
                  "合钥后常规袋把 J3 收回基线 0", str(rp.get("说明"))[:120])

        set_port(api, "allow")
        pre_ca = float(axes_map(api)["J3"]["pos"])
        st, rca = teach(api, over_t)
        rep.check(st == 200 and rca.get("成功") is False,
                  "合钥×允许：teach-over 失败，不得借示教口出界",
                  f"结果={rca.get('结果')} 结局={rca.get('账号结局')} 终角={rca.get('终角')}")
        rep.check(rca.get("账号结局") == "key_closed_blocked" and rca.get("钥匙态") == "闭合",
                  "合钥×允许 结局=key_closed_blocked", str(rca.get("账号结局")))
        rep.check(abs(float(rca.get("终角", -999)) - pre_ca) <= EPS
                  and float(axes_map(api)["J3"]["pos"]) <= orig_max + EPS,
                  "合钥×允许 终角=裁前且在原界内", f"裁前={pre_ca} 终角={rca.get('终角')}")

        set_port(api, "forbid")
        pre_cb = float(axes_map(api)["J3"]["pos"])
        st, rcb = teach(api, over_t)
        rep.check(st == 200 and rcb.get("成功") is False,
                  "合钥×禁止：teach-over 同样失败",
                  f"结果={rcb.get('结果')} 结局={rcb.get('账号结局')} 终角={rcb.get('终角')}")
        rep.check(rcb.get("账号结局") == "key_closed_blocked",
                  "合钥×禁止 结局=key_closed_blocked（钥匙态优先于口档）", str(rcb.get("账号结局")))
        rep.check(abs(float(rcb.get("终角", -999)) - pre_cb) <= EPS
                  and float(axes_map(api)["J3"]["pos"]) <= orig_max + EPS,
                  "合钥×禁止 终角=裁前且在原界内", f"裁前={pre_cb} 终角={rcb.get('终角')}")
        side_p6 = side_snapshot(api)
        rep.check(side_p6 == side_before, "合钥对照两笔未误伤旁轴", f"{side_before} -> {side_p6}")

        # ---- P7 拨口到对面、钥匙仍断开，重跑同构：结论必须反过来 ----
        rep.section("8. 钥匙仍断开 · 拨口到对面重跑：允许↔禁止结论反转")
        set_il(api, "IL-MODE", False, rep)
        key_still_open = il_map(api)["IL-MODE"]["closed"] == 0
        rep.check(key_still_open, "重跑前确认钥匙仍为断开（未被合回）")
        # 当前口档是 forbid（P6b）。先以 forbid 跑一笔（应失败停裁前）
        set_port(api, "forbid")
        pre_r1 = float(axes_map(api)["J3"]["pos"])
        st, rr1 = teach(api, over_t)
        rep.check(rr1.get("成功") is False and rr1.get("账号结局") == "forbid_reject",
                  "反转前（forbid）：失败且停裁前", f"成功={rr1.get('成功')} 终角={rr1.get('终角')}")
        rep.check(abs(float(rr1["终角"]) - pre_r1) <= EPS, "forbid 重跑终角=裁前", f"pre={pre_r1} final={rr1['终角']}")
        # 拨到对面 allow，钥匙不动，同构目标
        set_port(api, "allow")
        key_open_again = il_map(api)["IL-MODE"]["closed"] == 0
        rep.check(key_open_again, "拨口期间钥匙保持断开")
        pre_r2 = float(axes_map(api)["J3"]["pos"])
        st, rr2 = teach(api, over_t)
        rep.check(rr2.get("成功") is True and rr2.get("账号结局") == "allow_out",
                  "拨到 allow 后同构笔反转为成功出界", f"成功={rr2.get('成功')} 结局={rr2.get('账号结局')}")
        rep.check(abs(float(rr2["终角"]) - over_t) <= 1e-6 and float(rr2["终角"]) > orig_max + 1.0,
                  "反转后终角严格大于原界", f"终角={rr2.get('终角')}")
        rep.check(rr1.get("成功") is False and rr2.get("成功") is True
                  and rr1["账号结局"] != rr2["账号结局"],
                  "同钥态同目标仅拨口 → 成败与结局确实反过来（拨了不变即错）",
                  f"forbid={rr1['账号结局']} vs allow={rr2['账号结局']}")
        side_p7 = side_snapshot(api)
        rep.check(side_p7 == side_before, "反转两笔未误伤旁轴", f"{side_before} -> {side_p7}")

        # ---- P8 持久化 / 对读页四格 / 事记分开 / 库文件换进程可读 ----
        rep.section("9. 持久化 · 对读四格 · 事记分类 · 库文件直读")
        st, port_after = api.get("/api/示教出界口")
        rep.check(port_after.get("mode") == "allow",
                  "新请求重读口档仍为 allow（模拟整页重进后口还在）", f"mode={port_after.get('mode')}")
        row = db_scalar("SELECT mode FROM teach_port WHERE id=1")
        rep.check(row is not None and row[0] == "allow",
                  "SQLite 库文件直读口档=allow（换进程/重进库口仍在）", f"db={DEFAULT_DB} row={row}")
        bad_forbid = db_scalar(
            "SELECT COUNT(*) FROM teach_accounts WHERE port_mode='forbid' AND success=1 "
            "AND final_pos IS NOT NULL AND final_pos > orig_max + ?", (EPS,))
        rep.check(bad_forbid is not None and bad_forbid[0] == 0,
                  "库内无「口档禁止却成功越原界」主链脏账", f"count={bad_forbid[0] if bad_forbid else 'NA'}")
        bad_key = db_scalar(
            "SELECT COUNT(*) FROM teach_accounts WHERE key_closed=1 AND success=1 AND relation='gt_orig_max'")
        rep.check(bad_key is not None and bad_key[0] == 0,
                  "库内无「钥匙已合却出界成功」对读红线账", f"count={bad_key[0] if bad_key else 'NA'}")
        side_final = side_snapshot(api)
        rep.check(side_final == side_before, "旁轴 J1/J2 全程未被 J3 出界误伤（前后各抄一致）",
                  f"before={side_before} after={side_final}")

        st, cr = api.get("/api/示教对读")
        rep.check(st == 200 and isinstance(cr, dict), "对读页数据可读取")
        rep.check(cr.get("权威一致") is True and not cr.get("撕裂明细"),
                  "对读主链审计权威一致、无撕裂", json.dumps(cr.get("撕裂明细"), ensure_ascii=False)[:300])
        for cell in cr.get("矩阵", []):
            rep.check(bool(cell.get("符合")),
                      f"对读格 {cell.get('钥匙态')} × {cell.get('口档中文')} 符合期望",
                      f"实际：{cell.get('实际')}")
        empty_expl = [a["id"] for a in cr.get("账册", []) if not str(a.get("explanation") or "").strip()]
        rep.check(not empty_expl, "对读账册每笔都有解释（不得出现出界成功且无解释）", f"空解释账号={empty_expl}")
        # 对读页红线：当前钥匙态若为合，账册里不得有合钥快照的出界成功
        stale = [a["id"] for a in cr.get("账册", [])
                 if int(a.get("key_closed", 0)) == 1 and a.get("success") == 1
                 and a.get("relation") == "gt_orig_max"]
        rep.check(not stale, "对读页无「钥匙已合却残留出界成功」", f"残留账号={stale}")

        st, evs = api.get("/api/事记卷")
        kinds = {e.get("kind") for e in evs if isinstance(e, dict)} if isinstance(evs, list) else set()
        rep.check("示教出界·允许" in kinds and "示教出界·禁止" in kinds,
                  "事记卷把允许出界与禁止出界分成两类", f"新类={sorted(k for k in kinds if '示教' in str(k))}")
        detail_blob = "\n".join(str(e.get("detail", "")) for e in evs if isinstance(e, dict))
        rep.check("允许出界" in detail_blob and "禁止出界" in detail_blob,
                  "事记详情同时含「允许出界」与「禁止出界」人话记录")

        st, ver = api.get("/api/安切合缝")
        rep.check(st == 200 and isinstance(ver, dict) and ver.get("对齐") is True
                  and ver.get("示教出界账一致") is True,
                  "安切合缝主链含示教账且合缝", str(ver.get("说明"))[:200])

        # ---- P9 收尾回到工单开场场景：断钥 + 门/光幕合 + 急停松 + J3 基线 + 口档禁止 ----
        rep.section("10. 收尾复位（钥匙态与口档仍可读）")
        set_il(api, "IL-MODE", True)
        api.post("/api/到位令", {"axis_id": "J3", "target": 0})
        set_il(api, "IL-DOOR", True)
        set_il(api, "IL-LIGHT", True)
        if (api.get("/api/急停柱")[1] or {}).get("engaged"):
            api.post("/api/恢复钥", {})
        set_port(api, "forbid")
        set_il(api, "IL-MODE", False)
        st, station = api.get("/api/示教台")
        kstate = (station or {}).get("钥匙态", {}) if isinstance(station, dict) else {}
        pstate = (station or {}).get("示教出界口", {}) if isinstance(station, dict) else {}
        rep.check(st == 200 and kstate.get("态") == "断开" and pstate.get("口档") == "forbid",
                  "退出前钥匙态=断开、口档=禁止，且经 /api/示教台 并排可读",
                  f"钥匙={kstate.get('态')} 口档={pstate.get('口档中文')}")
        print(f"\n最终可读：IL-MODE={kstate.get('态')}（closed={kstate.get('闭合')}），"
              f"示教出界口={pstate.get('口档中文')}（{pstate.get('口档')}），J3={ (station.get('J3原界') or {}).get('当前角') }")

    except Exception as e:
        rep.check(False, "脚本执行未中断的就位/流程异常", f"{type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()

    print("\n" + "=" * 64)
    print(f"teach_over_matrix 结果：PASS={rep.passed}  FAIL={rep.failed}")
    if rep.failures:
        print("失败项：")
        for f in rep.failures:
            print(f"  - {f}")
    print("=" * 64)
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
