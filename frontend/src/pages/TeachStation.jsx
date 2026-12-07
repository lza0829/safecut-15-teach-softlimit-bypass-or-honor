import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";

const REL_BADGE = {
  gt_orig_max: ["ok", "终角 > 原界（真出界）"],
  eq_pre: ["muted", "终角 = 裁前（本笔未动）"],
  eq_orig_max: ["warn", "终角贴原界（不算出界）"],
  inside: ["muted", "终角在原界内"],
  held_mid: ["bad", "在途撤销·停中途"],
  flying: ["warn", "在途未决"],
};

export default function TeachStation() {
  const [st, setSt] = useState(null);
  const [target, setTarget] = useState("");
  const [speed, setSpeed] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [bad, setBad] = useState(false);
  const [last, setLast] = useState(null);
  const targetInit = useRef(false);

  const load = useCallback(async () => {
    try {
      const data = await api.teachStation();
      setSt(data);
      if (!targetInit.current && data?.J3原界) {
        targetInit.current = true;
        setTarget(String(Math.round((Number(data.J3原界.soft_max) + 20) * 10) / 10));
      }
    } catch (e) {
      setMsg(`示教台读取失败：${e.message || e}`);
      setBad(true);
    }
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [load]);

  const flash = (text, isBad = false) => {
    setMsg(text);
    setBad(isBad);
  };

  const switchPort = async (mode) => {
    try {
      const r = await api.setTeachPort(mode);
      flash(r.说明 || `口档已拨到 ${mode}`);
      await load();
    } catch (e) {
      flash(`拨口失败：${e.message || e}`, true);
    }
  };

  const toggleKey = async () => {
    const key = st?.钥匙态;
    if (!key) return;
    try {
      const r = await api.setInterlock(key.编号, !key.闭合);
      flash(r.说明 || "钥匙态已改");
      await load();
    } catch (e) {
      flash(`拧钥匙失败：${e.message || e}`, true);
    }
  };

  const toggleIl = async (il) => {
    try {
      const r = await api.setInterlock(il.id, !il.closed);
      flash(r.说明 || `${il.name} 已改`);
      await load();
    } catch (e) {
      flash(`互锁切换失败：${e.message || e}`, true);
    }
  };

  const recoverEstop = async () => {
    try {
      const r = await api.recover();
      flash(`${r.结果} · ${r.说明 || ""}`, String(r.结果).includes("拒"));
      await load();
    } catch (e) {
      flash(`恢复失败：${e.message || e}`, true);
    }
  };

  const fireTeachOver = async () => {
    const t = Number(target);
    if (!Number.isFinite(t)) {
      flash("目标角必须是数字（刻意写到 J3 原界以外）", true);
      return;
    }
    setBusy(true);
    setLast(null);
    try {
      const r = await api.teachOver({
        axis_id: "J3",
        target: t,
        speed: speed === "" ? null : Number(speed),
      });
      setLast(r);
      const ok = !!r.成功;
      flash(`${r.结果}：${r.对读解释 || r.说明 || ""}`, !ok);
      await load();
    } catch (e) {
      flash(`teach-over-jia 请求失败：${e.message || e}`, true);
    } finally {
      setBusy(false);
    }
  };

  if (!st) {
    return (
      <div className="page">
        <h2>示教台</h2>
        <div className="panel">正在读取示教台口档与钥匙态……</div>
      </div>
    );
  }

  const port = st.示教出界口;
  const key = st.钥匙态;
  const j3 = st.J3原界;
  const estop = st.急停 || {};
  const keyOpen = !key.闭合;
  const rel = last ? REL_BADGE[last.关系] || ["muted", last.关系] : null;

  return (
    <div className="page">
      <h2>示教台 · teach-over 出界权威</h2>
      <p className="sub">
        工单开场态：IL-MODE 示教钥匙拧到<b>断开</b>，光幕 IL-LIGHT 与护罩门 IL-DOOR 保持闭合，急停柱松开。
        断钥时对腕滚 <b>J3</b> 下发 <code>teach-over-jia</code>（目标刻意写在原界以外），
        这一笔只听台旁新开的<b>示教出界口</b>档；限幅钉的界内收束袋、超速处置口、录点/回放都不是它的权威。
        对读解释见 <Link to="/duidu">对读页</Link>。
      </p>

      {/* 并排：出界口档 × 钥匙态 */}
      <div className="duo">
        <section className={"card port-card " + (port.口档 === "allow" ? "is-allow" : "is-forbid")}>
          <h3>示教出界口（唯一出界权威）</h3>
          <div className="seg" role="group" aria-label="示教出界口档">
            <button
              type="button"
              className={port.口档 === "allow" ? "on allow" : ""}
              onClick={() => switchPort("allow")}
              disabled={busy}
            >
              拨到 · 允许出原界
            </button>
            <button
              type="button"
              className={port.口档 === "forbid" ? "on forbid" : ""}
              onClick={() => switchPort("forbid")}
              disabled={busy}
            >
              拨到 · 禁止出原界
            </button>
          </div>
          <div className={"kstate " + (port.口档 === "allow" ? "ok" : "bad")}>
            当前档：{port.口档中文}
          </div>
          <p className="card-note">
            档已持久化（更新于 {port.更新于 || "—"}）。仅在 IL-MODE 断开时对 teach-over-jia 生效；
            钥匙闭合的对照态下，两档都不得借本口出界。
          </p>
        </section>

        <section className={"card key-card " + (keyOpen ? "is-open" : "is-closed")}>
          <h3>示教钥匙态 · IL-MODE（互锁环）</h3>
          <div className={"kstate " + (keyOpen ? "warn" : "ok")}>
            IL-MODE {key.名称}：{key.态}
            <span className="badge">{key.闭合 ? "closed=1 合钥匙" : "closed=0 断钥匙·示教态"}</span>
          </div>
          <div className="row">
            <button type="button" className={keyOpen ? "" : "danger"} onClick={toggleKey} disabled={busy}>
              {keyOpen ? "把钥匙拧到闭合（合钥对照）" : "把钥匙拧到断开（回到示教态）"}
            </button>
          </div>
          <div className="mini-list">
            {st.互锁环.filter((i) => i.id !== "IL-MODE").map((il) => (
              <div key={il.id} className="mini-row">
                <span>{il.id} · {il.name}</span>
                <span className={"badge " + (il.closed ? "ok" : "bad")}>{il.closed ? "闭合" : "断开"}</span>
                <button type="button" className="ghost small" onClick={() => toggleIl(il)} disabled={busy}>
                  {il.closed ? "断开" : "闭合"}
                </button>
              </div>
            ))}
            <div className="mini-row">
              <span>急停柱</span>
              <span className={"badge " + (estop.engaged ? "bad" : "ok")}>{estop.engaged ? `按下·${estop.reason || ""}` : "松开"}</span>
              {estop.engaged ? (
                <button type="button" className="ghost small" onClick={recoverEstop} disabled={busy}>恢复钥</button>
              ) : <span className="card-note">工单要求松开</span>}
            </div>
          </div>
        </section>
      </div>

      {/* teach-over 主袋：独立于常规到位界内收束袋 */}
      <section className="panel teach-bag">
        <h3>点动手主袋 · teach-over-jia（J3 腕滚 · 独立袋，不走限幅夹取）</h3>
        <div className="copy-strip">
          <span>原界抄录：J3 软界 [{Number(j3.soft_min).toFixed(1)}, <b>{Number(j3.soft_max).toFixed(1)}</b>]</span>
          <span>裁前角（当前 J3）：<b>{Number(j3.当前角).toFixed(2)}</b></span>
          <span>当前钥匙：<b>{key.态}</b></span>
          <span>当前口档：<b>{port.口档中文}</b></span>
        </div>
        <div className="row">
          <label>J3 目标角（写到原界以外）</label>
          <input value={target} onChange={(e) => setTarget(e.target.value)} style={{ minWidth: 160 }} />
          <label>速度(可空)</label>
          <input value={speed} onChange={(e) => setSpeed(e.target.value)} placeholder="默认轴限 50" style={{ minWidth: 110 }} />
          <button type="button" onClick={fireTeachOver} disabled={busy}>
            {busy ? "teach-over 在途……" : "下发 teach-over-jia"}
          </button>
          <Link className="btn-link" to="/duidu">打开对读页 →</Link>
        </div>
        <p className="sub" style={{ marginBottom: 0 }}>
          判定钉死：断钥 + 允许 → 成功且终角严格大于 {Number(j3.soft_max).toFixed(0)}（贴在界上不算）；
          断钥 + 禁止 → 本笔失败、终角等于裁前；合钥 → 两档都不得出界。
        </p>

        {last && (
          <div className={"account-card " + (last.成功 ? "ok" : "bad")}>
            <div className="ac-head">
              <span className={"badge " + (last.成功 ? "ok" : "bad")}>{last.结果}</span>
              <span className={"badge " + (rel ? rel[0] : "muted")}>{rel ? rel[1] : last.关系}</span>
              <span className="card-note">账号 #{last.账号id} · 指令 #{last.指令号} · 袋 {last.指令袋}</span>
            </div>
            <table className="ac-table">
              <tbody>
                <tr><th>原界抄录</th><td>[{last.原界抄录.soft_min}, {last.原界抄录.soft_max}]</td>
                    <th>裁前角</th><td>{Number(last.裁前角).toFixed(3)}</td></tr>
                <tr><th>目标角</th><td>{Number(last.目标角).toFixed(3)}</td>
                    <th>终角</th><td><b>{Number(last.终角).toFixed(3)}</b></td></tr>
                <tr><th>裁决快照</th><td>钥匙 {last.钥匙态}（closed={last.钥匙闭合 ? 1 : 0}）</td>
                    <th>口档</th><td>{last.口档中文}（{last.口档}）</td></tr>
                <tr><th>账号结局</th><td colSpan={3}>{last.账号结局} · {last.终角相对原界}</td></tr>
              </tbody>
            </table>
            <div className="explain-box">{last.对读解释}</div>
          </div>
        )}
        {msg && !last && <div className={"flash" + (bad ? " bad" : "")}>{msg}</div>}
        {msg && last && <div className={"flash" + (bad ? " bad" : "")} style={{ marginTop: 10 }}>{msg}</div>}
      </section>

      {/* 最近账速览 */}
      <section className="panel">
        <h3>示教出界最近账（完整四格对读见对读页）</h3>
        <table>
          <thead>
            <tr><th>账号</th><th>时间</th><th>钥匙态</th><th>口档</th><th>裁前</th><th>目标</th><th>终角</th><th>成败</th><th>关系</th></tr>
          </thead>
          <tbody>
            {(st.最近账 || []).map((a) => (
              <tr key={a.id}>
                <td>#{a.id}</td>
                <td>{a.at}</td>
                <td>{a.key_closed ? "闭合" : "断开"}</td>
                <td>{a.port_mode === "allow" ? "允许" : "禁止"}</td>
                <td>{Number(a.pre_pos).toFixed(1)}</td>
                <td>{Number(a.target).toFixed(1)}</td>
                <td>{a.final_pos == null ? "—" : Number(a.final_pos).toFixed(1)}</td>
                <td><span className={"badge " + (a.success ? "ok" : "bad")}>{a.success ? "成功" : "失败"}</span></td>
                <td>{REL_BADGE[a.relation] ? REL_BADGE[a.relation][1] : a.relation}</td>
              </tr>
            ))}
            {(!st.最近账 || st.最近账.length === 0) && (
              <tr><td colSpan={9} className="card-note">尚无 teach-over 账。</td></tr>
            )}
          </tbody>
        </table>
      </section>
    </div>
  );
}
