import { api } from "../api.js";
import { esc, fmtDate, statusBadge, STAGE_LABEL, toast } from "../ui.js";

function stagePanel(m) {
  const stage = m.stage || "human";
  let title = STAGE_LABEL[stage];
  let desc = "";
  let progress = 0;
  let progressText = "";

  if (stage === "human") {
    const done = m.total_human_reviews || 0;
    const need = m.stage2_after_reviews || 20;
    progress = Math.min(100, (done / need) * 100);
    desc = "当前所有草稿均需人工逐篇审核。系统会记录每一次修改，作为后续大模型学习样本。";
    progressText = `人工审核样本 ${done} / ${need} 篇，达标后自动进入混合审核`;
  } else if (stage === "hybrid") {
    const samples = m.samples || 0;
    const need = m.min_samples || 10;
    progress = Math.min(100, (samples / need) * 100);
    desc = "大模型先依据历史人工修改偏好预审并给出修改建议，人工确认后发布。";
    progressText = `近 ${m.window_days} 天人工审核 ${samples} / ${need} 篇（修改率 ${m.edit_rate_pct}%，阈值 ${(m.threshold * 100).toFixed(0)}%）`;
  } else {
    progress = 100;
    desc = m.auto_publish_enabled
      ? "大模型审核通过即自动发布；未通过或低分稿件自动转人工复核。"
      : "已进入纯大模型审核：通过后进入待发布队列，自动发布总开关当前关闭。";
    progressText = `近 ${m.window_days} 天修改率 ${m.edit_rate_pct}%（阈值 ${(m.threshold * 100).toFixed(0)}%，样本 ${m.samples} 篇）`;
  }

  return `<div class="card">
    <div class="card-body">
      <div class="row spread wrap">
        <div class="row">
          <span class="badge badge-primary">${esc(title)}</span>
          <strong style="font-size:14px">审核机制当前状态</strong>
        </div>
        <div class="small muted">自动发布：${m.auto_publish_enabled ? "已开启" : "未开启"}</div>
      </div>
      <p class="small mt8" style="color:var(--text-2)">${esc(desc)}</p>
      <div class="progress mt12"><i style="width:${progress.toFixed(1)}%"></i></div>
      <div class="tiny muted mt8">${esc(progressText)}</div>
    </div>
  </div>`;
}

function platformBars(rows) {
  if (!rows || !rows.length) return `<div class="muted small">暂无数据</div>`;
  const max = Math.max(1, ...rows.map((r) => r.total || 0));
  return rows.map((r) => `
    <div class="mb12">
      <div class="row spread" style="margin-bottom:5px">
        <span class="row" style="gap:6px">
          <i style="width:7px;height:7px;border-radius:2px;background:${esc(r.color || "#3b5bdb")};display:inline-block"></i>
          <span class="small">${esc(r.name)}</span>
        </span>
        <span class="tiny muted">${r.total || 0} 稿 · 已发 ${r.published || 0}</span>
      </div>
      <div class="bar"><i style="width:${((r.total || 0) / max) * 100}%;background:${esc(r.color || "#3b5bdb")}"></i></div>
    </div>`).join("");
}

export async function render(root, ctx) {
  ctx.setActions(`<button class="btn btn-primary" id="goCompose">＋ 写文章</button>`);
  document.getElementById("goCompose").onclick = () => ctx.navigate("compose");

  const d = await api.get("/api/dashboard");
  const c = d.counts;
  const m = d.metrics;

  root.innerHTML = `
    <div class="grid" style="gap:16px">
      ${stagePanel(m)}

      <div class="grid g4">
        <div class="card metric accent">
          <div class="k">待审核 / 待确认</div>
          <div class="v">${c.pending}<small>篇</small></div>
          <div class="sub">今日共新增 ${c.today_created} 篇草稿</div>
        </div>
        <div class="card metric">
          <div class="k">已通过待发布</div>
          <div class="v">${c.approved}<small>篇</small></div>
          <div class="sub">可直接批量发布</div>
        </div>
        <div class="card metric">
          <div class="k">累计已发布</div>
          <div class="v">${c.published}<small>篇</small></div>
          <div class="sub">今日发布 ${c.today_published} 篇</div>
        </div>
        <div class="card metric">
          <div class="k">账号在线</div>
          <div class="v">${c.accounts_online}<small>/ ${c.accounts_total}</small></div>
          <div class="sub">${c.failed ? `发布失败 ${c.failed} 篇，需处理` : "登录态正常"}</div>
        </div>
      </div>

      <div class="grid g2">
        <div class="card">
          <div class="card-head"><h3>平台产出分布</h3><span class="tiny muted">全部草稿</span></div>
          <div class="card-body">${platformBars(d.by_platform)}</div>
        </div>
        <div class="card">
          <div class="card-head">
            <h3>最近草稿</h3>
            <a class="small" href="#/drafts">查看全部</a>
          </div>
          <div class="card-body">
            ${d.recent_drafts.length ? `<div class="list-plain">${d.recent_drafts.map((x) => `
              <div class="list-row">
                <div style="min-width:0">
                  <div class="t">${esc(x.title || "（无标题）")}</div>
                  <div class="m">${esc(x.platform_name)} · ${fmtDate(x.created_at)}${x.score ? ` · 评分 ${x.score}` : ""}</div>
                </div>
                ${statusBadge(x.status, x.status_label)}
              </div>`).join("")}</div>` : `<div class="muted small">还没有草稿，先写一篇吧。</div>`}
          </div>
        </div>
      </div>

      <div class="grid g2">
        <div class="card">
          <div class="card-head"><h3>审核动态</h3><a class="small" href="#/reviews">审核记录</a></div>
          <div class="card-body">
            ${d.recent_reviews.length ? `<div class="list-plain">${d.recent_reviews.map((r) => `
              <div class="list-row">
                <div style="min-width:0">
                  <div class="t">${esc(r.draft_title || "（无标题）")}</div>
                  <div class="m">${esc(r.platform_name)} · ${r.reviewer_type === "llm" ? "大模型" : "人工"} · ${fmtDate(r.created_at)}</div>
                </div>
                <span class="badge ${r.decision === "approve" ? "badge-success" : r.decision === "reject" ? "badge-danger" : "badge-warn"}">
                  ${r.decision === "approve" ? "通过" : r.decision === "reject" ? "驳回" : "修改"}
                </span>
              </div>`).join("")}</div>` : `<div class="muted small">暂无审核记录。</div>`}
          </div>
        </div>

        <div class="card">
          <div class="card-head"><h3>阶段演进</h3><span class="tiny muted">自动判定</span></div>
          <div class="card-body">
            ${d.stage_events.length ? `<div class="list-plain">${d.stage_events.map((e) => `
              <div class="list-row" style="align-items:flex-start">
                <div>
                  <div class="t">${esc(STAGE_LABEL[e.to_stage] || e.to_stage)}</div>
                  <div class="m" style="white-space:normal;line-height:1.5">${esc(e.reason)}</div>
                </div>
                <span class="tiny muted nowrap">${fmtDate(e.created_at)}</span>
              </div>`).join("")}</div>` : `
              <div class="muted small" style="line-height:1.8">
                尚无阶段变更记录。系统会在人工审核样本达标后自动升级，无需手动操作。
              </div>`}
          </div>
        </div>
      </div>
    </div>`;

  if (!ctx.store.system.playwright) {
    root.querySelector(".grid").insertAdjacentHTML("beforeend", `
      <div class="notice warn">
        <div>
          <strong>未检测到自动化发布组件。</strong>
          当前可使用「半自动发布」（导出发布包 + 复制正文 + 打开编辑器）。
          如需全自动发布，请运行项目目录下的 <code>install_automation.bat</code> 安装 Playwright。
        </div>
      </div>`);
  }
}
