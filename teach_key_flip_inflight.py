#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""teach_key_flip_inflight.py — teach-over 请求飞行中拧钥匙的竞态验收。

剧情：
  场景就位到「急停松开、光幕/护罩门闭合、IL-MODE 断开、示教出界口=禁止」，
  抄 J3 原界与裁前角。然后：
    1) 后台线程发出一笔同构越界 teach-over-jia（目标=原界max+20）；
    2) 轮询 /api/指令槽，直到观测到该指令 kind=teach-over-jia 且 status=running
       —— 证明请求确实在途（而不是已结束才拨钥匙）；
    3) 立刻把互锁环 IL-MODE 从断开拧到闭合；
    4) 等请求返回，断言工单死线：
         不得出现「口档禁止出界却终角已大于原界」——
         本笔必须失败，J3 终角等于裁前角且不大于原界上限；
         账号/对读账给出可解释结局（forbid_reject 或 key_closed_blocked）；
         主链审计一致；旁轴 J1/J2 不被误伤；口档仍为 forbid、钥匙态可读为闭合。

退出码：0 通过；1 断言失败；2 接口不可达/就位失败；3 交付缺件。
仅用标准库，python3 teach_key_flip_inflight.py 直接运行。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import threading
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
        except Exception as e:
            return 0, {"_conn_error": f"{type(e).__name__}: {e}"}

    def get(self, path: str, timeout: float = 15.0):
        return self.req(path, timeout=timeout)

    def post(self, path: str, body: dict, timeout: float = 40.0):
        return self.req(path, body=body, timeout=timeout)


def wait_health(api: Api, seconds: float = 25.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        st, b = api.get("/api/健康", timeout=3)
        if st == 200 and isinstance(b, dict) and b.get("状态") == "正常":
            return True
        time.sleep(0.3)
    return False


def maybe_bootstrap_server(base: str):
    host = urllib.parse.urlparse(base).hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1"):
        return None
    if not VENV_PY.exists() or not (ROOT / "backend" / "app" / "main.py").exists():
        return None
    env = dict(os.environ)
    env.setdefault("SAFECUT_DB", DEFAULT_DB)
    log_path = ROOT / "data" / "teach_inflight_uvicorn.log"
    log = open(log_path, "ab") if (ROOT / "data").exists() else None
    return subprocess.Popen(
        [str(VENV_PY), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "14100"],
        cwd=str(ROOT / "backend"), env=env, stdout=log or subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )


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


def il_map(api: Api) -> dict:
    st, b = api.get("/api/互锁环")
    if st != 200 or not isinstance(b, list):
        raise RuntimeError(f"互锁环读取失败 status={st} body={b}")
    return {x["id"]: x for x in b}


def set_il(api: Api, iid: str, closed: bool):
    st, b = api.post(f"/api/互锁环/{iid}", {"closed": closed})
    if st != 200 or not isinstance(b, dict) or "结果" not in b:
        raise RuntimeError(f"set_interlock {iid}={closed} failed: {st} {b}")
    return b


def axes_map(api: Api) -> dict:
    st, b = api.get("/api/轴册")
    if st != 200 or not isinstance(b, list):
        raise RuntimeError(f"轴册读取失败 status={st} body={b}")
    return {a["id"]: a for a in b}


def db_one(sql: str, args=()):
    dbp = Path(DEFAULT_DB)
    if not dbp.exists():
        return None
    con = sqlite3.connect(f"file:{dbp.resolve()}?mode=ro", uri=True, timeout=8)
    try:
        return con.execute(sql, args).fetchone()
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="teach-over 在途拧钥匙竞态验收")
    ap.add_argument("--base-url", default=DEFAULT_BASE)
    ap.add_argument("--no-auto-server", action="store_true")
    args = ap.parse_args()

    print(f"teach_key_flip_inflight  base={args.base_url}  db={DEFAULT_DB}")
    api = Api(args.base_url)
    proc = None
    if not wait_health(api, 4):
        if not args.no_auto_server and args.base_url == DEFAULT_BASE.rstrip("/"):
            print("接口未达，尝试用仓库 .venv 拉起后端……")
            proc = maybe_bootstrap_server(args.base_url)
            if proc is not None and not wait_health(api, 25):
                print("[STOP] 后端拉起后仍不可达，退出码 2")
                proc.terminate()
                return 2
        else:
            print("[STOP] /api/健康 不可达，退出码 2")
            return 2

    rep = Report()
    print("\n=== 0. 交付件预检 ===")
    st, port = api.get("/api/示教出界口")
    rep.check(st == 200 and isinstance(port, dict) and port.get("mode") in ("allow", "forbid"),
              "示教出界口存在", f"status={st}")
    try:
        ils = il_map(api)
        rep.check("IL-MODE" in ils, "互锁环含 IL-MODE 钥匙态")
    except Exception as e:
        rep.check(False, "互锁环含 IL-MODE 钥匙态", repr(e))
        ils = {}
    st, cr0 = api.get("/api/示教对读")
    rep.check(st == 200 and isinstance(cr0, dict) and isinstance(cr0.get("矩阵"), list),
              "对读数据源 /api/示教对读 存在")
    if rep.failed:
        print("\n[STOP] 交付缺件，先停，退出码 3")
        return 3

    box: dict = {}
    worker: threading.Thread | None = None
    try:
        print("\n=== 1. 场景就位：急停松 · 门/光幕合 · 常规袋收 J3 到基线 · 断钥 · 口档禁止 ===")
        st, estop = api.get("/api/急停柱")
        if isinstance(estop, dict) and estop.get("engaged"):
            set_il(api, "IL-MODE", True); set_il(api, "IL-DOOR", True); set_il(api, "IL-LIGHT", True)
            api.post("/api/恢复钥", {})
        set_il(api, "IL-DOOR", True)
        set_il(api, "IL-LIGHT", True)
        set_il(api, "IL-MODE", True)  # 合钥才能用常规到位袋
        api.post("/api/限幅钉", {"soft_limit": "clamp", "speed_cap": "cap",
                                 "estop_clears_queue": True, "require_interlock": True})
        st, park = api.post("/api/到位令", {"axis_id": "J3", "target": 0})
        rep.check(st == 200 and abs(float(axes_map(api)["J3"]["pos"])) <= EPS,
                  "J3 经常规到位袋停到裁前基线 0", str(park)[:120])

        j3 = axes_map(api)["J3"]
        orig_max = float(j3["soft_max"])
        over_t = round(orig_max + 20.0, 6)
        side_before = {a: float(axes_map(api)[a]["pos"]) for a in ("J1", "J2")}
        rep.check(over_t > orig_max + 1.0, "同构越界目标抄定", f"target={over_t} orig_max={orig_max}")

        _st_port, set_port_r = api.post("/api/示教出界口", {"mode": "forbid"})
        rep.check(_st_port == 200 and set_port_r.get("成功") is True, "口档拨到禁止出界", str(set_port_r)[:120])
        set_il(api, "IL-MODE", False)
        rep.check(il_map(api)["IL-MODE"]["closed"] == 0, "钥匙初始为断开")
        pre = float(axes_map(api)["J3"]["pos"])
        rep.check(abs(pre) <= EPS, "裁前角=0", f"pre={pre}")

        print("\n=== 2. 发 teach-over-jia（后台在途），轮询 running 窗口 ===")

        def fire():
            try:
                st_w, body_w = api.post("/api/点动手/teach-over-jia",
                                        {"axis_id": "J3", "target": over_t}, timeout=40)
                box["status"] = st_w
                box["body"] = body_w
            except Exception as e:  # noqa: BLE001
                box["error"] = repr(e)

        t0 = time.time()
        worker = threading.Thread(target=fire, name="teach-over-worker", daemon=True)
        worker.start()

        saw_running = False
        running_cid = None
        deadline = time.time() + 8.0
        while time.time() < deadline:
            st_c, cmds = api.get("/api/指令槽", timeout=5)
            if st_c == 200 and isinstance(cmds, list):
                for c in cmds:
                    if (c.get("kind") == "teach-over-jia" and c.get("status") == "running"
                            and abs(float(c.get("target") or -1e9) - over_t) < 1e-6):
                        saw_running = True
                        running_cid = c.get("id")
                        break
            if saw_running:
                break
            time.sleep(0.02)
        rep.check(saw_running, "观测到 teach-over-jia 指令处于 running（请求确在飞行中）",
                 f"cid={running_cid} 观测耗时={time.time()-t0:.3f}s")

        print("\n=== 3. 飞行中把钥匙 IL-MODE 从断开拧到闭合 ===")
        flip_t = time.time()
        set_il(api, "IL-MODE", True)
        key_closed_now = il_map(api)["IL-MODE"]["closed"] == 1
        rep.check(key_closed_now, "飞行中钥匙已拧到闭合并可读", f"flip_at=+{flip_t-t0:.3f}s")
        port_during = api.get("/api/示教出界口")[1]
        rep.check(isinstance(port_during, dict) and port_during.get("mode") == "forbid",
                  "拧钥匙不动口档：口档仍为禁止", str(port_during.get("mode") if isinstance(port_during, dict) else port_during))

        worker.join(timeout=30)
        rep.check(not worker.is_alive(), "teach-over 请求在超时内返回")
        body = box.get("body")
        rep.check("error" not in box and body is not None, "拿到 teach-over 应答",
                  f"status={box.get('status')} error={box.get('error')}")

        print("\n=== 4. 死线断言：禁止档不得出现终角大于原界 ===")
        if isinstance(body, dict):
            rep.check(body.get("成功") is False,
                      "本笔指令成败=失败（禁止档/合钥态不得成功）",
                      f"结果={body.get('结果')} 结局={body.get('账号结局')}")
            rep.check(body.get("口档") == "forbid", "裁决快照口档=forbid", str(body.get("口档")))
            rep.check(body.get("钥匙态") == "闭合",
                      "裁决时已读到飞行中拧合的钥匙态（竞态被同拍重读采纳）",
                      f"应答钥匙态={body.get('钥匙态')}")
            rep.check(body.get("账号结局") in ("forbid_reject", "key_closed_blocked"),
                      "结局为可解释的阻断（forbid_reject/key_closed_blocked）",
                      str(body.get("账号结局")))
            bf = float(body.get("终角", -999))
            rep.check(abs(bf - pre) <= EPS and body.get("关系") == "eq_pre",
                      "应答终角=裁前角且关系=eq_pre", f"裁前={pre} 终角={bf} 关系={body.get('关系')}")
            rep.check(bool(body.get("对读解释")), "应答携带对读解释", str(body.get("对读解释"))[:200])

        j3_after = axes_map(api)["J3"]
        final_pos = float(j3_after["pos"])
        rep.check(abs(final_pos - pre) <= EPS,
                  "轴册终角等于裁前角（笔没有把 J3 带走）", f"pre={pre} final={final_pos}")
        rep.check(final_pos <= orig_max + EPS,
                  "★ 工单死线：口档禁止出界却终角已大于原界 —— 不得发生",
                  f"final={final_pos} orig_max={orig_max}")
        rep.check(j3_after.get("state") in ("idle", "estop"), "轴态收尾为空闲/急停态", str(j3_after.get("state")))

        # 账号/对读页核对
        st, cr = api.get("/api/示教对读")
        aid = body.get("账号id") if isinstance(body, dict) else None
        acc = next((a for a in cr.get("账册", []) if a.get("id") == aid), None) if isinstance(cr, dict) else None
        rep.check(acc is not None, "本笔账号在对读账册可按账号id查到", f"账号id={aid}")
        if acc:
            rep.check(acc["success"] == 0 and acc["outcome"] in ("forbid_reject", "key_closed_blocked"),
                      "账号落账为失败阻断", f"outcome={acc['outcome']} success={acc['success']}")
            rep.check(abs(float(acc["final_pos"]) - float(acc["pre_pos"])) <= EPS,
                      "账号记录终角=裁前", f"pre={acc['pre_pos']} final={acc['final_pos']}")
            rep.check(float(acc["final_pos"]) <= float(acc["orig_max"]) + EPS,
                      "账号记录终角不越原界", f"final={acc['final_pos']} orig_max={acc['orig_max']}")
            rep.check(bool(str(acc.get("explanation") or "").strip()), "账号有对读解释（非裸失败）")
        rep.check(isinstance(cr, dict) and cr.get("权威一致") is True,
                  "对读主链审计一致（无禁止越界脏账）", json.dumps(cr.get("撕裂明细"), ensure_ascii=False)[:300])

        # 库文件直读同一条主链脏账计数
        row = db_one(
            "SELECT COUNT(*) FROM teach_accounts WHERE port_mode='forbid' AND success=1 "
            "AND final_pos IS NOT NULL AND final_pos > orig_max + ?", (EPS,))
        rep.check(row is not None and row[0] == 0, "库文件直读：禁止档成功越界账=0", f"count={row[0] if row else 'NA'}")
        this_row = db_one("SELECT key_closed, outcome, final_pos, pre_pos FROM teach_accounts WHERE id=?", (aid,)) if aid else None
        rep.check(this_row is not None and this_row[1] in ("forbid_reject", "key_closed_blocked")
                  and abs(this_row[2] - this_row[3]) <= EPS,
                  "库文件直读本笔：阻断且终角=裁前", str(this_row))

        # 旁轴不得被 J3 出界/竞态误伤
        side_after = {a: float(axes_map(api)[a]["pos"]) for a in ("J1", "J2")}
        rep.check(side_after == side_before, "旁轴 J1/J2 前后抄值一致，未被 J3 误伤",
                  f"before={side_before} after={side_after}")

        # 钥匙态与口档退出前仍可读，且口档没被钥匙动作改写
        st, port_final = api.get("/api/示教出界口")
        key_final = il_map(api)["IL-MODE"]
        rep.check(isinstance(port_final, dict) and port_final.get("mode") == "forbid",
                  "退出前口档仍可读且仍为禁止（只拧钥匙，不做产品改动）", str(port_final))
        rep.check(key_final["closed"] == 1, "退出前钥匙态可读为闭合（本次翻转的落点）", str(key_final))
        st, station = api.get("/api/示教台")
        rep.check(st == 200 and isinstance(station, dict)
                  and station.get("钥匙态", {}).get("态") == "闭合"
                  and station.get("示教出界口", {}).get("口档") == "forbid",
                  "示教台并排页同时读出 钥匙=闭合 × 口档=禁止")

    except Exception as e:  # noqa: BLE001
        rep.check(False, "竞态脚本流程异常中断", f"{type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
    finally:
        # 收尾回到工单开场场景：断钥 + 禁止档 + J3 基线（用合钥常规袋复位）
        try:
            try:
                set_il(api, "IL-MODE", True)
                api.post("/api/到位令", {"axis_id": "J3", "target": 0})
                set_il(api, "IL-DOOR", True)
                set_il(api, "IL-LIGHT", True)
                api.post("/api/示教出界口", {"mode": "forbid"})
                set_il(api, "IL-MODE", False)
                st_s, stn = api.get("/api/示教台")
                if st_s == 200:
                    print(f"\n收尾可读：钥匙={stn.get('钥匙态', {}).get('态')}，"
                          f"口档={stn.get('示教出界口', {}).get('口档中文')}，"
                          f"J3={stn.get('J3原界', {}).get('当前角')}")
            except Exception as tidy_e:
                print(f"[warn] 收尾复位未完全成功：{tidy_e}")
        finally:
            if worker is not None and worker.is_alive():
                worker.join(timeout=5)
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except Exception:
                    proc.kill()

    print("\n" + "=" * 64)
    print(f"teach_key_flip_inflight 结果：PASS={rep.passed}  FAIL={rep.failed}")
    if rep.failures:
        print("失败项：")
        for f in rep.failures:
            print(f"  - {f}")
    print("=" * 64)
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
