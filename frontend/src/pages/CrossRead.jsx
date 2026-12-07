import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";

const REL_TEXT = {
  gt_orig_max: "终角>原界（真出界）",
  eq_pre: "终角=裁前（未动）",
  eq_orig_max: "贴原界（不算出界）",
  inside: "原界以内",
  held_mid: "在途撤销·停中途",
  flying: "在途未决",
};

export default function CrossRead() {
  const [data, setData] = useState(null);
  const [msg, setMsg] = useState("");
  const [loading, setLoading] = useState(false);

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const d = await api.crossRead();
      setData(d);
      setMsg("");
    } catch (e) {
      setMsg(`对读数据读取失败：${e.message || e}`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(() => load(true), 4000);
    return () => clearInterval(t);
  }, [load]);

  if (!data) {
    return (
      <div className="page">
        <h2>对读页</h2>
        <div className="panel">{msg || "正在对读「钥匙态 × 终角相对原界」……"}</div>
      </div>
    );
  }

  const cur = data.当前态 || {};
  const cells = data.矩阵 || [];
  const accounts = data.账册 || [];
  const consistent = !!data.权威一致;

  return (
    <div className="page">
      <h2>示教出界对读页</h2>
      <p className="sub">
        把<b>钥匙态（IL-MODE 断/合）</b>与<b>示教出界口档（允许/禁止）</b>并排，
        对每一笔 teach-over-jia 的<b>指令成败</b>与<b>终角相对原界抄录</b>逐条解释。
        历史账保留发令当时的钥匙态快照；当前钥匙态见顶部。回到示教台操作 → <Link to="/teach">示教台</Link>。
      </p>

      <div className={"flash " + (consistent ? "" : "bad")}>
        {consistent
          ? "对读一致：同拍只有一种示教出界权威，四格结论与账册全部对得上。"
          : "对读撕裂（整单作废级）：" + (data.撕裂明细 || []).join("；")}
      </div>
      {msg && <div className="flash bad">{msg}</div>}

      {/* 当前态并排 */}
      <section className="panel">
        <h3>当前并排态（实时）</h3>
        <div className="copy-strip">
          <span>示教出界口：<b className={cur.口档 === "allow" ? "ok-text" : "bad-text"}>{cur.口档中文}</b>（{cur.口档}，更新于 {cur.口档更新于 || "—"}）</span>
          <span>钥匙 IL-MODE：<b className={cur.钥匙闭合 ? "ok-text" : "warn-text"}>{cur.钥匙态}</b>（closed={cur.钥匙闭合 ? 1 : 0}）</span>
          <span>急停柱：<b>{cur.急停按下 ? "按下" : "松开"}</b></span>
          <span>J3 当前角：<b>{cur.J3当前角 == null ? "—" : Number(cur.J3当前角).toFixed(2)}</b></span>
          <span>J3 原界：[{cur.J3原界?.soft_min}, {cur.J3原界?.soft_max}]</span>
          <button type="button" className="ghost small" onClick={() => load()} disabled={loading}>
            {loading ? "对读中……" : "重新对读"}
          </button>
        </div>
        <p className="sub" style={{ marginBottom: 0 }}>{data.规则}</p>
      </section>

      {/* 2×2 矩阵 */}
      <section className="panel">
        <h3>钥匙态 × 口档 矩阵（取每格最新一笔账号）</h3>
        <div className="matrix-grid">
          {cells.map((c) => (
            <div key={`${c.钥匙闭合}-${c.口档}`} className={"matrix-cell " + (c.符合 ? "ok" : "no")}>
              <div className="mc-head">
                <span className="mc-key">{c.钥匙态}钥匙</span>
                <span className={"badge " + (c.口档 === "allow" ? "ok" : "bad")}>{c.口档中文}</span>
                <span className={"badge " + (c.符合 ? "ok" : "bad")}>{c.符合 ? "对得上" : "对不上"}</span>
              </div>
              <div className="mc-expect">期望：{c.期望}</div>
              <div className="mc-actual">实际：{c.实际}</div>
              <div className="explain-box">{c.说明}</div>
            </div>
          ))}
        </div>
      </section>

      {/* 账册逐条解释 */}
      <section className="panel">
        <h3>teach-over 账册（含原界抄录 · 裁前角 · 终角关系 · 对读解释）</h3>
        <table className="ledger">
          <thead>
            <tr>
              <th>账号</th><th>时间</th><th>发令钥匙态</th><th>口档</th>
              <th>原界抄录</th><th>裁前角</th><th>目标</th><th>终角</th>
              <th>成败</th><th>终角相对原界</th><th>对读解释</th>
            </tr>
          </thead>
          <tbody>
            {accounts.map((a) => {
              const contradiction =
                (a.port_mode === "forbid" && a.success === 1 && a.final_pos != null && a.final_pos > a.orig_max + 1e-6) ||
                (a.key_closed === 1 && a.success === 1 && a.relation === "gt_orig_max");
              return (
                <tr key={a.id} className={contradiction ? "row-contradiction" : ""}>
                  <td>#{a.id}{a.command_id ? <div className="card-note">令#{a.command_id}</div> : null}</td>
                  <td className="nowrap">{a.at}</td>
                  <td><span className={"badge " + (a.key_closed ? "ok" : "warn")}>{a.key_closed ? "闭合" : "断开"}</span></td>
                  <td><span className={"badge " + (a.port_mode === "allow" ? "ok" : "bad")}>{a.port_mode === "allow" ? "允许" : "禁止"}</span></td>
                  <td className="nowrap">[{Number(a.orig_min).toFixed(0)}, {Number(a.orig_max).toFixed(0)}]</td>
                  <td>{Number(a.pre_pos).toFixed(1)}</td>
                  <td>{Number(a.target).toFixed(1)}</td>
                  <td><b>{a.final_pos == null ? "—" : Number(a.final_pos).toFixed(1)}</b></td>
                  <td><span className={"badge " + (a.success ? "ok" : "bad")}>{a.success ? "成功" : "失败"}</span>
                    <div className="card-note">{a.outcome}</div></td>
                  <td>{REL_TEXT[a.relation] || a.relation}</td>
                  <td className="explain-cell">{a.explanation || <span className="bad-text">（缺解释）</span>}</td>
                </tr>
              );
            })}
            {accounts.length === 0 && (
              <tr><td colSpan={11} className="card-note">还没有 teach-over 账，先到示教台发一笔。</td></tr>
            )}
          </tbody>
        </table>
      </section>
    </div>
  );
}
