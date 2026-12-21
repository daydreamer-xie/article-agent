import { api } from "../api.js";
import { esc, fmtDate, statusBadge, modal, confirmDialog, toast, renderDiff, debounce, emptyState } from "../ui.js";

const TABS = [
  ["", "全部"],
  ["pending_review,reviewing,pending_human", "待审核"],
  ["approved", "已通过"],
  ["unverified", "待确认"],
  ["published", "已发布"],
  ["failed", "失败"],
  ["rejected", "已驳回"],
];

let state = { status: "", q: "", items: [], selected: new Set(), jobTimer: null };

export async function render(root, ctx) {
  const params = new URLSearchParams((location.hash.split("?")[1] || ""));
  state.status = params.get("status") || state.status || "";
  state.q = "";
  state.selected = new Set();

  const stage = ctx.store.metrics?.stage || "human";
  const acts = ctx.setActions(`
    <button class="btn" id="refreshBtn">刷新</button>
    ${stage !== "human" ? `<button class="btn" id="autoReviewBtn">待审稿送大模型审核</button>` : ""}
    <button class="btn btn-primary" id="batchBtn" disabled>批量发布（0）</button>`);
  acts.querySelector("#refreshBtn").onclick = () => load();
  acts.querySelector("#batchBtn").onclick = () => batchPublish(ctx);
  const autoBtn = acts.querySelector("#autoReviewBtn");
  if (autoBtn) autoBtn.onclick = async () => {
    autoBtn.disabled = true;
    try {
      const r = await api.post("/api/review/queue-pending", {});
      toast(r.queued ? `已送审 ${r.queued} 篇，稍后刷新查看结果` : "没有待审草稿", r.queued ? "success" : "info");
    } catch (e) {
      toast(e.message, "error");
    } finally {
      autoBtn.disabled = false;
    }
  };

  root.innerHTML = `
    <div class="card">
      <div class="card-head" style="padding-bottom:0;border-bottom:none;flex-wrap:wrap;gap:10px">
        <div class="tabs" id="tabs" style="border-bottom:none">
          ${TABS.map(([v, l]) => `<button data-status="${v}" class="${state.status === v ? "active" : ""}">${l}</button>`).join("")}
        </div>
        <input type="text" id="search" placeholder="搜索标题或正文…" style="width:240px">
      </div>
      <div id="tableWrap"></div>
    </div>`;

  root.querySelectorAll("#tabs button").forEach((b) => {
    b.onclick = () => {
      state.status = b.dataset.status;
      root.querySelectorAll("#tabs button").forEach((x) => x.classList.toggle("active", x === b));
      load();
    };
  });
  root.querySelector("#search").addEventListener("input", debounce((e) => {
    state.q = e.target.value.trim();
    load();
  }, 350));

  async function load() {
    const wrap = root.querySelector("#tableWrap");
    wrap.innerHTML = `<div class="loading">加载中…</div>`;
    try {
      const qs = new URLSearchParams();
      if (state.status) qs.set("status", state.status);
      if (state.q) qs.set("q", state.q);
      qs.set("limit", "100");
      const res = await api.get(`/api/drafts?${qs}`);
      state.items = res.items || [];
      renderTable(res.total);
    } catch (e) {
      wrap.innerHTML = `<div class="notice danger" style="margin:16px">${esc(e.message)}</div>`;
    }
  }

  function renderTable(total) {
    const wrap = root.querySelector("#tableWrap");
    if (!state.items.length) {
      wrap.innerHTML = emptyState("暂无符合条件的草稿", "去「写文章」生成第一批草稿");
      return;
    }
    wrap.innerHTML = `
      <table class="table">
        <thead><tr>
          <th style="width:36px"><input type="checkbox" id="checkAll"></th>
          <th>标题</th><th style="width:120px">平台</th><th style="width:96px">状态</th>
          <th style="width:70px">评分</th><th style="width:120px">更新时间</th>
          <th style="width:210px"></th>
        </tr></thead>
        <tbody>
          ${state.items.map((d) => {
            const selectable = ["approved", "failed", "unverified"].includes(d.status) && !!d.account_name;
            return `
            <tr data-id="${d.id}">
              <td><input type="checkbox" data-sel="${d.id}" ${state.selected.has(d.id) ? "checked" : ""}
                    ${selectable ? "" : `disabled title="${!d.account_name ? "未绑定账号，无法发布" : "未通过审核，无法发布"}"`}></td>
              <td class="title-cell">
                <div class="t">${esc(d.title || "（无标题）")}</div>
                <div class="m">${d.warning_count ? `⚠ ${d.warning_count} 条格式提示` : "格式检查通过"}${d.account_name ? ` · ${esc(d.account_name)}` : " · <span style=\"color:var(--warn)\">未绑定账号</span>"}</div>
              </td>
              <td><span class="platform-chip"><i style="background:${esc(d.platform_color || "#3b5bdb")}"></i>${esc(d.platform_name)}</span></td>
              <td>${statusBadge(d.status, d.status_label)}</td>
              <td class="small muted">${d.score ?? "—"}</td>
              <td class="small muted">${fmtDate(d.updated_at)}</td>
              <td>
                <div class="table-actions">
                  ${!d.account_name ? `<button class="btn btn-sm" data-bind="${d.id}">绑定账号</button>` : ""}
                  <button class="btn btn-sm" data-open="${d.id}">${d.status === "approved" || d.status === "failed" ? "查看/发布" : "审核"}</button>
                  <button class="btn btn-sm btn-danger" data-del="${d.id}">删除</button>
                </div>
              </td>
            </tr>`;
          }).join("")}
        </tbody>
      </table>
      <div class="row spread" style="padding:10px 14px">
        <span class="tiny muted">共 ${total} 篇</span>
        <span class="tiny muted">仅「已通过」且已绑定账号的草稿可批量发布</span>
      </div>`;

    const all = wrap.querySelector("#checkAll");
    all.onchange = () => {
      state.items
        .filter((d) => ["approved", "failed", "unverified"].includes(d.status) && d.account_name)
        .forEach((d) => all.checked ? state.selected.add(d.id) : state.selected.delete(d.id));
      renderTable(total);
      syncBatchBtn();
    };
    wrap.querySelectorAll("[data-sel]").forEach((cb) => {
      cb.onchange = () => {
        const id = Number(cb.dataset.sel);
        if (cb.checked) state.selected.add(id); else state.selected.delete(id);
        syncBatchBtn();
      };
    });
    wrap.querySelectorAll("[data-open]").forEach((b) => {
      b.onclick = () => openDetail(Number(b.dataset.open), ctx, load);
    });
    wrap.querySelectorAll("[data-bind]").forEach((b) => {
      b.onclick = () => quickBind(Number(b.dataset.bind), ctx, load);
    });
    wrap.querySelectorAll("[data-del]").forEach((b) => {
      b.onclick = async () => {
        const ok = await confirmDialog("删除草稿", "删除后不可恢复，确定继续吗？", { danger: true, okText: "删除" });
        if (!ok) return;
        try { await api.del(`/api/drafts/${b.dataset.del}`); toast("已删除", "success"); load(); }
        catch (e) { toast(e.message, "error"); }
      };
    });
  }

  function syncBatchBtn() {
    const btn = acts.querySelector("#batchBtn");
    if (!btn) return;
    btn.disabled = state.selected.size === 0;
    btn.textContent = `批量发布（${state.selected.size}）`;
  }

  async function batchPublish(ctx) {
    if (!state.selected.size) return;
    const ok = await confirmDialog("批量发布",
      `将依次发布 ${state.selected.size} 篇草稿。默认使用设置中的发布模式，发布过程会打开浏览器，请勿操作鼠标键盘。`,
      { okText: "开始发布" });
    if (!ok) return;
    try {
      const job = await api.post("/api/drafts/batch-publish", { ids: [...state.selected] });
      watchJob(job, ctx);
    } catch (e) { toast(e.message, "error", 5000); }
  }

  function watchJob(job, ctx) {
    toast(`发布任务已启动，共 ${job.total} 篇`, "info");
    clearInterval(state.jobTimer);
    state.jobTimer = setInterval(async () => {
      try {
        const st = await api.get(`/api/jobs/${job.job_id}`);
        const p = st.progress || {};
        acts.querySelector("#batchBtn").textContent = `发布中 ${p.current || 0}/${p.total || job.total}`;
        if (st.done) {
          clearInterval(state.jobTimer);
          toast("发布任务完成，请查看结果", "success", 5000);
          state.selected.clear();
          await load();
          syncBatchBtn();
        }
      } catch { clearInterval(state.jobTimer); }
    }, 1500);
  }

  await load();
}

/* ------------------------------------------------------------------ 快捷绑定 */

async function quickBind(id, ctx, reloadList) {
  const d = state.items.find((x) => x.id === id);
  if (!d) return;
  const accs = ctx.store.accounts.filter((a) => a.platform_id === d.platform_id);
  if (!accs.length) {
    const go = await confirmDialog(
      "该平台还没有账号",
      `「${esc(d.platform_name)}」下还没有可用账号。请先添加账号并完成扫码登录。`,
      { okText: "去账号管理" }
    );
    if (go) location.hash = "#/accounts";
    return;
  }
  const m = modal({
    title: `为草稿 #${id} 绑定发布账号`,
    body: `
      <p class="small muted" style="line-height:1.7">草稿所属平台：${esc(d.platform_name)}。只能选择同一平台下的账号。</p>
      <div class="field mt8">
        <label>发布账号</label>
        <select id="qbSel">
          <option value="">不绑定</option>
          ${accs.map((a) => `<option value="${a.id}">${esc(a.name)}${a.status === "online" ? "（在线）" : "（未登录）"}</option>`).join("")}
        </select>
      </div>`,
    footer: `<button class="btn" id="qbCancel">取消</button><button class="btn btn-primary" id="qbOk">保存</button>`,
  });
  m.el.querySelector("#qbCancel").onclick = m.close;
  m.el.querySelector("#qbOk").onclick = async (e) => {
    const val = m.el.querySelector("#qbSel").value;
    e.target.disabled = true;
    try {
      await api.post(`/api/drafts/${id}/bind`, { account_id: val ? Number(val) : null });
      toast(val ? "已绑定账号" : "已解绑账号", "success");
      m.close();
      if (reloadList) reloadList();
    } catch (err) {
      toast(err.message, "error", 5000);
      e.target.disabled = false;
    }
  };
}

/* ------------------------------------------------------------------ 详情 */

async function openDetail(id, ctx, reloadList) {
  const m = modal({ title: "草稿审核", body: `<div class="loading">加载中…</div>`, size: "xl" });
  const timer = { t: null };

  async function fetchAndRender() {
    try {
      const d = await api.get(`/api/drafts/${id}`);
      renderDetail(m, d, ctx, fetchAndRender, reloadList);
    } catch (e) {
      m.body.innerHTML = `<div class="notice danger">${esc(e.message)}</div>`;
    }
  }
  await fetchAndRender();
  return m;
}

function renderDetail(m, d, ctx, refresh, reloadList) {
  const rules = d.platform?.rules || {};
  const meta = d.meta || {};
  const sug = meta.llm_review || null;
  const bound = !!d.account?.id;
  const canPublish = d.status === "approved" || d.status === "failed" || d.status === "unverified";
  const stage = d.settings?.stage || "human";
  const pubMode = d.settings?.publish_mode || "auto";
  const platAccounts = ctx.store.accounts.filter((a) => a.platform_id === d.platform_id);

  m.el.querySelector(".modal-head h3").innerHTML =
    `${esc(d.platform?.name || "")} · 草稿 #${d.id} ${statusBadge(d.status, d.status_label)}`;

  m.body.innerHTML = `
    <div class="detail-grid">
      <div class="detail-main">
        <input type="text" id="dTitle" class="detail-title" value="${esc(d.title)}" placeholder="标题">
        <div class="row" style="gap:8px;margin:6px 0 8px">
          ${rules.summary_max ? `<input type="text" id="dSummary" value="${esc(d.summary || "")}" placeholder="摘要（≤ ${rules.summary_max} 字）" style="flex:2">` : ""}
          <input type="text" id="dTags" value="${esc((d.tags || []).join("、"))}" placeholder="标签，用顿号或逗号分隔" style="flex:1">
        </div>
        <textarea id="dBody" class="body-editor" placeholder="正文（Markdown）">${esc(d.body_md)}</textarea>
        <div class="row spread mt8">
          <span class="tiny muted" id="dCount">${(d.body_md || "").replace(/\s/g, "").length} 字</span>
          <span class="tiny muted">Markdown：## 小标题、**加粗**、- 列表</span>
        </div>

        ${(d.warnings || []).length ? `<div class="warn-list" style="margin-top:10px">
          ${d.warnings.map((w) => `<div class="warn-item ${w.level}">${esc(w.message)}</div>`).join("")}
        </div>` : ""}

        <div class="field mt12">
          <label>审核备注（驳回原因或修改说明，会作为大模型学习样本）</label>
          <textarea id="dNotes" rows="2" placeholder="例：标题过于营销化，已改为信息型表达；第二段数据需补充来源"></textarea>
        </div>
      </div>

      <div class="detail-side">
        <div class="side-section">
          <h4>发布信息</h4>
          <div class="kv"><span class="k">平台</span><span class="v">${esc(d.platform?.name || "—")}</span></div>
          <div class="kv"><span class="k">审核阶段</span><span class="v">${esc(stage === "human" ? "人工" : stage === "hybrid" ? "混合" : "大模型")}</span></div>
          <div class="kv"><span class="k">格式检查</span><span class="v">${(d.warnings || []).length} 条提示</span></div>
          <div class="kv"><span class="k">生成方式</span><span class="v">${meta.used_llm ? "大模型改写" : "原文 + 规则"}</span></div>
          <div class="kv"><span class="k">创建时间</span><span class="v">${esc(d.created_at)}</span></div>
        </div>

        <div class="side-section">
          <h4>发布账号</h4>
          ${platAccounts.length ? `
            <div class="row" style="gap:6px;align-items:center">
              <select id="accSel" style="flex:1">
                <option value="">未绑定</option>
                ${platAccounts.map((a) => `<option value="${a.id}" ${d.account_id === a.id ? "selected" : ""}>${esc(a.name)}${a.status === "online" ? "（在线）" : ""}</option>`).join("")}
              </select>
              <button class="btn btn-sm btn-primary" id="bindBtn">保存</button>
            </div>
            <div class="tiny muted mt8">
              ${bound ? `当前：${esc(d.account.name)}${d.account.status === "online" ? " · 在线" : " · 未登录"}` : "未绑定账号，无法发布"}
            </div>
          ` : `
            <div class="notice warn">
              「${esc(d.platform?.name || "该平台")}」还没有可用账号。
              <a class="btn btn-sm mt8" href="#/accounts">去添加账号</a>
            </div>`}
        </div>

        <div class="side-section">
          <h4>发布模式</h4>
          <div class="kv"><span class="k">当前模式</span><span class="v">
            <span class="badge ${pubMode === "semi" ? "badge-warn" : "badge-success"}">${pubMode === "semi" ? "半自动" : "自动"}</span>
          </span></div>
          ${pubMode === "semi" ? `<div class="tiny muted mt8" style="line-height:1.6">
            半自动模式只导出发布包、把正文写入剪贴板并打开编辑器，<strong>不会自动提交</strong>，需要人工粘贴后手动点发布。
          </div>` : `<div class="tiny muted mt8" style="line-height:1.6">
            自动模式会复用该账号已保存的登录态，在浏览器中填写并提交，按平台返回的成功特征校验结果。
          </div>`}
          <a class="btn btn-sm mt8" href="#/settings">调整发布参数</a>
        </div>

        ${(d.images || []).length ? `<div class="side-section">
          <h4>配图（${d.images.length} 张，发布时自动插入）</h4>
          <div class="thumbs">${d.images.map((img) => `
            <div class="thumb" title="${esc(img.name || "")}"><img src="${esc(img.url)}" alt=""></div>`).join("")}</div>
        </div>` : ""}

        <div class="side-section">
          <h4>平台规则</h4>
          <div class="kv"><span class="k">标题长度</span><span class="v">${rules.title_min || 0} - ${rules.title_max || "不限"} 字</span></div>
          <div class="kv"><span class="k">正文上限</span><span class="v">${rules.body_max_chars || "不限"} 字</span></div>
          <div class="kv"><span class="k">图片数量</span><span class="v">${rules.min_images || 0} - ${rules.max_images || "不限"} 张</span></div>
          <div class="kv"><span class="k">外链</span><span class="v">${rules.strip_external_links ? "不支持" : "支持"}</span></div>
          ${rules.style_hint ? `<div class="tiny muted mt8" style="line-height:1.6">${esc(rules.style_hint)}</div>` : ""}
        </div>

        <div class="side-section">
          <h4>大模型预审</h4>
          ${sug ? `
            <div class="row spread mb8">
              <span class="badge ${sug.decision === "approve" ? "badge-success" : "badge-warn"}">
                ${sug.decision === "approve" ? "建议通过" : "建议修改"}
              </span>
              <span class="tiny muted">评分 ${sug.score ?? "—"} · ${fmtDate(sug.reviewed_at)}</span>
            </div>
            <div class="small" style="color:var(--text-2);line-height:1.6">${esc(sug.reason || "")}</div>
            ${(sug.issues || []).length ? `<div class="warn-list mt8">${sug.issues.map((i) => `
              <div class="warn-item ${i.level === "error" ? "error" : i.level === "info" ? "info" : ""}">
                ${esc(i.field ? `[${i.field}] ` : "")}${esc(i.message)}
              </div>`).join("")}</div>` : ""}
            ${sug.revised ? `
              <details class="mt8"><summary class="small" style="cursor:pointer">查看建议稿</summary>
                <div class="small mt8" style="color:var(--text-2)">
                  <div class="strong mb8">${esc(sug.revised.title)}</div>
                  <div style="max-height:180px;overflow:auto;white-space:pre-wrap">${esc((sug.revised.body_md || "").slice(0, 1200))}</div>
                </div>
              </details>
              <button class="btn btn-sm btn-primary mt8" id="acceptSug">采纳建议并记录</button>` : ""}
          ` : `<div class="small muted">尚未执行大模型预审。</div>`}
          <button class="btn btn-sm mt8" id="llmBtn">${sug ? "重新预审" : "执行大模型预审"}</button>
        </div>

        <div class="side-section">
          <h4>审核历史（${(d.reviews || []).length}）</h4>
          ${(d.reviews || []).length ? (d.reviews || []).map((r) => `
            <div class="review-item">
              <div class="meta">
                <span>${r.reviewer_type === "llm" ? "大模型" : "人工"} · ${r.decision === "approve" ? "通过" : r.decision === "reject" ? "驳回" : "修改"}</span>
                <span>${fmtDate(r.created_at)}</span>
              </div>
              <div class="tiny muted">修改幅度 ${(r.edit_ratio * 100).toFixed(1)}%${r.score ? ` · 评分 ${r.score}` : ""}</div>
              ${r.notes ? `<div class="txt mt8">${esc(r.notes)}</div>` : ""}
              ${r.reviewer_type === "human" && (r.diff || []).length ? `
                <details class="mt8"><summary class="tiny" style="cursor:pointer;color:var(--primary)">查看修改痕迹</summary>
                  <div class="mt8">${renderDiff(r.diff, 40)}</div>
                </details>` : ""}
            </div>`).join("") : `<div class="small muted">暂无记录</div>`}
        </div>

        ${(d.publishes || []).length ? `<div class="side-section">
          <h4>发布记录</h4>
          ${d.publishes.map((p) => `
            <div class="review-item">
              <div class="meta"><span>${p.status === "success" ? "成功" : p.status === "manual" ? "半自动" : p.status === "failed" ? "失败" : p.status}</span><span>${fmtDate(p.finished_at || p.started_at)}</span></div>
              ${p.url ? `<div class="tiny"><a href="${esc(p.url)}" target="_blank">${esc(p.url)}</a></div>` : ""}
              ${p.error ? `<div class="tiny" style="color:var(--danger);white-space:pre-wrap">${esc(p.error)}</div>` : ""}
            </div>`).join("")}
        </div>` : ""}
      </div>
    </div>`;

  m.el.querySelector(".modal-body").style.padding = "16px 20px";
  m.el.querySelector(".detail-grid").style.height = "calc(100vh - 232px)";

  const bodyEl = m.body.querySelector("#dBody");
  const countEl = m.body.querySelector("#dCount");
  bodyEl.addEventListener("input", () => {
    countEl.textContent = `${bodyEl.value.replace(/\s/g, "").length} 字`;
  });

  const payload = () => ({
    title: m.body.querySelector("#dTitle").value,
    summary: m.body.querySelector("#dSummary")?.value ?? d.summary,
    tags: (m.body.querySelector("#dTags").value || "").split(/[、,，]/).map((s) => s.trim()).filter(Boolean),
    body_md: bodyEl.value,
    notes: m.body.querySelector("#dNotes").value || "",
  });

  const footer = document.createElement("div");
  footer.className = "modal-foot";
  m.el.querySelectorAll(".modal-foot").forEach((el) => el.remove());
  footer.innerHTML = `
    <button class="btn" id="saveBtn">保存草稿</button>
    <button class="btn btn-danger" id="rejectBtn">驳回</button>
    <button class="btn btn-success" id="approveBtn">通过审核</button>
    ${d.status === "unverified" ? `<button class="btn btn-success" id="confirmBtn">平台已发布，标记完成</button>` : ""}
    <span class="tiny muted" style="margin-left:auto;margin-right:8px">
      ${!canPublish ? "需先通过审核才能发布"
        : !bound ? "未绑定发布账号，无法发布"
        : pubMode === "semi" ? "半自动：导出并打开编辑器，需人工提交" : "自动：浏览器填表并提交"}
    </span>
    <button class="btn btn-primary" id="publishBtn" ${canPublish && bound ? "" : "disabled"}>
      ${d.status === "published" || d.status === "unverified" ? "重新发布" : pubMode === "semi" ? "半自动发布" : "一键自动发布"}
    </button>`;
  m.el.querySelector(".modal").appendChild(footer);

  async function act(fn, okMsg) {
    try {
      const res = await fn();
      if (okMsg) toast(okMsg, "success");
      if (reloadList) reloadList();
      await refresh();
      return res;
    } catch (e) {
      toast(e.message, "error", 5000);
      return null;
    }
  }

  footer.querySelector("#saveBtn").onclick = async (e) => {
    e.target.disabled = true;
    await act(async () => {
      const p = payload();
      await api.put(`/api/drafts/${d.id}`, { title: p.title, summary: p.summary, tags: p.tags, body_md: p.body_md });
    }, "已保存");
    e.target.disabled = false;
  };

  footer.querySelector("#approveBtn").onclick = async (e) => {
    e.target.disabled = true;
    const p = payload();
    const res = await act(() => api.post(`/api/drafts/${d.id}/review`, {
      decision: "approve", title: p.title, summary: p.summary, tags: p.tags, body_md: p.body_md, notes: p.notes,
    }), "已通过审核，可发布");
    if (res?.result?.stage_event) {
      const ev = res.result.stage_event;
      toast(`审核阶段自动升级：${ev.from} → ${ev.to}`, "success", 6000);
      ctx.refreshGlobals().catch(() => {});
    }
    e.target.disabled = false;
  };

  footer.querySelector("#rejectBtn").onclick = async (e) => {
    const notes = m.body.querySelector("#dNotes").value.trim();
    if (!notes) { toast("请在「审核备注」中填写驳回原因", "warn"); m.body.querySelector("#dNotes").focus(); return; }
    const ok = await confirmDialog("驳回草稿", "驳回后该草稿不会进入发布队列，确定继续？", { danger: true, okText: "驳回" });
    if (!ok) return;
    e.target.disabled = true;
    const p = payload();
    await act(() => api.post(`/api/drafts/${d.id}/review`, {
      decision: "reject", title: p.title, summary: p.summary, tags: p.tags, body_md: p.body_md, notes,
    }), "已驳回");
    e.target.disabled = false;
  };

  const confirmBtn = footer.querySelector("#confirmBtn");
  if (confirmBtn) confirmBtn.onclick = async (e) => {
    e.target.disabled = true;
    const ok = await confirmDialog(
      "确认发布结果",
      "请先在平台后台确认该文章确实已发布。确认后草稿将标记为「已发布」。"
    );
    if (!ok) { e.target.disabled = false; return; }
    await act(() => api.post(`/api/drafts/${d.id}/confirm-published`, {}), "已标记为发布完成");
    e.target.disabled = false;
  };

  footer.querySelector("#publishBtn").onclick = async (e) => {
    if (d.status === "published") {
      const ok = await confirmDialog(
        "重复发布确认",
        "该草稿已标记为已发布，再次发布会在此平台生成一篇新文章。确定继续？",
        { danger: true, okText: "继续发布" }
      );
      if (!ok) return;
    } else if (pubMode === "semi") {
      const ok = await confirmDialog(
        "半自动发布确认",
        "当前是半自动模式：系统会导出发布包、把正文写入剪贴板并打开平台编辑器，<b>不会自动提交</b>，" +
        "需要你粘贴内容后手动点击平台上的发布按钮。<br><br>如需全自动发布，请先到「设置 → 发布参数」切换为自动模式。",
        { okText: "继续（半自动）" }
      );
      if (!ok) return;
    }
    e.target.disabled = true;
    e.target.textContent = "正在发布…";
    try {
      const job = await api.post(`/api/drafts/${d.id}/publish`, { force: d.status === "published" });
      (job.warnings || []).forEach((w) => toast(w.message, "warn", 6000));
      toast(pubMode === "semi" ? "已生成发布包，请按提示人工提交" : "发布任务已启动，浏览器将自动操作", "info", 4000);
      const timer = setInterval(async () => {
        try {
          const st = await api.get(`/api/jobs/${job.job_id}`);
          if (st.done) {
            clearInterval(timer);
            toast("发布流程结束，请核对发布记录与平台实际结果", "info", 5000);
            if (reloadList) reloadList();
            await refresh();
          }
        } catch { clearInterval(timer); }
      }, 1500);
    } catch (err) {
      toast(err.message, "error", 8000);
      e.target.disabled = false;
      e.target.textContent = "重试";
    }
  };

  const llmBtn = m.body.querySelector("#llmBtn");
  if (llmBtn) llmBtn.onclick = async (e) => {
    e.target.disabled = true;
    e.target.textContent = "审核中…";
    await act(() => api.post(`/api/drafts/${d.id}/llm-review`, {}), "大模型预审完成");
    e.target.disabled = false;
  };

  const acceptBtn = m.body.querySelector("#acceptSug");
  if (acceptBtn) acceptBtn.onclick = () => act(() => api.post(`/api/drafts/${d.id}/accept-suggestion`, {}), "已采纳并记录");

  const bindBtn = m.body.querySelector("#bindBtn");
  if (bindBtn) bindBtn.onclick = async () => {
    const sel = m.body.querySelector("#accSel");
    const val = sel.value;
    const target = val ? Number(val) : null;
    if (target === (d.account_id || null)) { toast("账号未变化", "info"); return; }
    bindBtn.disabled = true;
    try {
      await api.post(`/api/drafts/${d.id}/bind`, { account_id: target });
      toast(target ? "已更新发布账号" : "已解绑账号", "success");
      if (reloadList) reloadList();
      await refresh();
    } catch (e) {
      toast(e.message, "error", 5000);
      sel.value = d.account_id ? String(d.account_id) : "";
    } finally {
      bindBtn.disabled = false;
    }
  };
}
