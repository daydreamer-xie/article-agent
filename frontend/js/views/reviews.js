import { api } from "../api.js";
import { esc, fmtDate, toast, confirmDialog, STAGE_LABEL, renderDiff, emptyState } from "../ui.js";

const STAGE_DESC = {
  human: "所有草稿由人工逐篇审核，系统完整记录修改前后差异，作为后续模型学习的样本。",
  hybrid: "大模型先依据历史人工修改偏好预审并给出建议，人工确认或调整后发布。",
  auto: "大模型独立审核，达到评分阈值即自动发布；未通过或低分稿件自动转人工复核。",
};

export async function render(root, ctx) {
  const [m, rec, ev, quality] = await Promise.all([
    api.get("/api/metrics"),
    api.get("/api/reviews/recent?limit=60"),
    api.get("/api/stage-events"),
    api.get("/api/stats/review-quality?limit=1"),
  ]);

  const agg = (quality.aggregate || []);
  const humanAgg = agg.find((a) => a.reviewer_type === "human") || {};
  const llmAgg = agg.find((a) => a.reviewer_type === "llm") || {};
  const stageProgress = m.stage === "human"
    ? Math.min(100, ((m.total_human_reviews || 0) / (m.stage2_after_reviews || 20)) * 100)
    : Math.min(100, ((m.samples || 0) / (m.min_samples || 10)) * 100);

  const acts = ctx.setActions(`<button class="btn" id="backTop">刷新</button>`);
  acts.querySelector("#backTop").onclick = () => ctx.reload();

  root.innerHTML = `
    <div class="grid" style="gap:16px">
      <div class="grid g4">
        <div class="card metric accent">
          <div class="k">当前审核阶段</div>
          <div class="v" style="font-size:17px">${esc(STAGE_LABEL[m.stage] || m.stage)}</div>
          <div class="sub">${m.auto_publish_enabled ? "自动发布已开启" : "自动发布未开启"}</div>
        </div>
        <div class="card metric">
          <div class="k">人工修改率（近 ${m.window_days} 天）</div>
          <div class="v">${m.judge_rate_pct}<small>%</small></div>
          <div class="sub">${m.metrics_mode === "substantive" ? "实质修改" : "任一处改动"} · 阈值 ${(m.threshold * 100).toFixed(0)}% · 样本 ${m.samples} 篇</div>
          <div class="sub">篇级 ${m.edit_rate_pct}% · 字符级 ${m.edit_rate_char_pct}%</div>
        </div>
        <div class="card metric">
          <div class="k">人工审核累计</div>
          <div class="v">${m.total_human_reviews}<small>篇</small></div>
          <div class="sub">其中修改 ${humanAgg.edited || 0} 篇</div>
        </div>
        <div class="card metric">
          <div class="k">大模型审核（窗口内）</div>
          <div class="v">${m.llm_reviews_in_window}<small>次</small></div>
          <div class="sub">建议采纳率随人工修改率变化</div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3>审核机制与自动升级规则</h3>
          <span class="badge badge-primary">${esc(STAGE_LABEL[m.stage] || m.stage)}</span>
        </div>
        <div class="card-body">
          <div class="grid g3" style="gap:12px">
            ${["human", "hybrid", "auto"].map((s) => `
              <div class="card" style="box-shadow:none;${m.stage === s ? "border-color:var(--primary);background:var(--primary-soft)" : ""}">
                <div class="card-body" style="padding:13px">
                  <div class="row spread">
                    <strong class="small">${esc(STAGE_LABEL[s])}</strong>
                    ${m.stage === s ? `<span class="badge badge-primary">进行中</span>` : ""}
                  </div>
                  <div class="tiny muted mt8" style="line-height:1.65">${esc(STAGE_DESC[s])}</div>
                  <button class="btn btn-sm mt8" data-stage="${s}" ${m.stage === s ? "disabled" : ""}>切换到该阶段</button>
                </div>
              </div>`).join("")}
          </div>

          <div class="notice mt12">
            <div>
              <strong>自动升级判定：</strong>
              人工审核满 ${m.stage2_after_reviews} 篇后进入混合审核；
              近 ${m.window_days} 天人工审核样本 ≥ ${m.min_samples} 篇且${m.metrics_mode === "substantive" ? "实质修改率" : "人工修改率"} &lt; ${(m.threshold * 100).toFixed(0)}% 时，自动转为纯大模型审核。
              单篇改动低于 ${(m.min_edit_ratio * 100).toFixed(0)}% 视为措辞微调，不计入实质修改。
              当前进度 <strong>${stageProgress.toFixed(0)}%</strong>。
              ${m.stage === "auto" && !m.auto_publish_enabled ? "（自动发布总开关未开启，可在设置中开启）" : ""}
            </div>
          </div>
          <div class="progress mt12"><i style="width:${stageProgress.toFixed(1)}%"></i></div>
        </div>
      </div>

      <div class="card">
        <div class="card-head"><h3>审核记录</h3><span class="tiny muted">最近 60 条 · 修改痕迹可展开</span></div>
        <div class="card-body" style="padding:0">
          ${rec.items.length ? `<table class="table">
            <thead><tr>
              <th style="width:150px">时间</th><th style="width:80px">审核方</th><th>稿件</th>
              <th style="width:90px">结果</th><th style="width:100px">修改幅度</th><th style="width:70px">评分</th>
            </tr></thead>
            <tbody>
              ${rec.items.map((r) => `
                <tr>
                  <td class="small muted nowrap">${esc(r.created_at)}</td>
                  <td><span class="badge ${r.reviewer_type === "llm" ? "badge-info" : "badge-primary"}">${r.reviewer_type === "llm" ? "大模型" : "人工"}</span></td>
                  <td class="title-cell">
                    <div class="t">${esc(r.draft_title || "（无标题）")}</div>
                    <div class="m">${esc(r.platform_name)}${r.diff_summary ? ` · ${esc(r.diff_summary.slice(0, 70))}` : ""}</div>
                    ${(r.diff || []).length && r.edit_ratio > 0 ? `<details><summary class="tiny" style="cursor:pointer;color:var(--primary)">查看差异</summary><div class="mt8">${renderDiff(r.diff, 30)}</div></details>` : ""}
                  </td>
                  <td><span class="badge ${r.decision === "approve" ? "badge-success" : r.decision === "reject" ? "badge-danger" : "badge-warn"}">
                    ${r.decision === "approve" ? "通过" : r.decision === "reject" ? "驳回" : "修改"}</span></td>
                  <td class="small">${r.reviewer_type === "human" ? `${(r.edit_ratio * 100).toFixed(1)}%` : "—"}</td>
                  <td class="small muted">${r.score ?? "—"}</td>
                </tr>`).join("")}
            </tbody>
          </table>` : emptyState("暂无审核记录")}
        </div>
      </div>

      <div class="grid g2">
        <div class="card">
          <div class="card-head"><h3>阶段变更历史</h3></div>
          <div class="card-body">
            ${ev.items.length ? ev.items.map((e) => `
              <div class="review-item">
                <div class="meta"><span>${esc(STAGE_LABEL[e.from_stage] || e.from_stage || "—")} → ${esc(STAGE_LABEL[e.to_stage] || e.to_stage)}</span><span>${fmtDate(e.created_at)}</span></div>
                <div class="txt">${esc(e.reason)}</div>
              </div>`).join("") : `<div class="muted small">暂无阶段变更。</div>`}
          </div>
        </div>
        <div class="card">
          <div class="card-head"><h3>质量对照</h3></div>
          <div class="card-body">
            <div class="kv"><span class="k">人工审核总次数</span><span class="v">${humanAgg.total || 0}</span></div>
            <div class="kv"><span class="k">人工修改占比</span><span class="v">${humanAgg.total ? ((humanAgg.edited / humanAgg.total) * 100).toFixed(1) : "0.0"}%</span></div>
            <div class="kv"><span class="k">人工平均修改幅度</span><span class="v">${humanAgg.avg_ratio ? (humanAgg.avg_ratio * 100).toFixed(1) : "0.0"}%</span></div>
            <div class="kv"><span class="k">大模型审核总次数</span><span class="v">${llmAgg.total || 0}</span></div>
            <div class="kv"><span class="k">大模型建议修改占比</span><span class="v">${llmAgg.total ? ((llmAgg.edited / llmAgg.total) * 100).toFixed(1) : "0.0"}%</span></div>
            <div class="tiny muted mt12" style="line-height:1.7">
              人工修改率越低，说明大模型改写与平台规则适配越接近人工标准。达到阈值后系统自动切换，无需人工干预。
            </div>
          </div>
        </div>
      </div>
    </div>`;

  root.querySelectorAll("[data-stage]").forEach((b) => {
    b.onclick = async () => {
      const target = b.dataset.stage;
      const ok = await confirmDialog("切换审核阶段",
        `确定切换到「${STAGE_LABEL[target]}」吗？该操作会立即影响后续所有草稿的审核流程。`, { okText: "切换" });
      if (!ok) return;
      try {
        await api.post("/api/stage", { stage: target, reason: "用户在审核记录页手动切换" });
        toast("已切换审核阶段", "success");
        await ctx.refreshGlobals();
        ctx.reload();
      } catch (e) { toast(e.message, "error"); }
    };
  });
}
