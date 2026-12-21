import { api } from "../api.js";
import { esc, fmtDate, toast, confirmDialog, emptyState, modal } from "../ui.js";

let pollTimer = null;

// 发布失败原因的中文标签：让用户不用读英文错误码就知道下一步做什么
const ERR_CODE_LABEL = {
  no_playwright: "自动化组件未安装",
  verify_failed: "结果校验未通过",
  login_expired: "登录态失效",
  network: "网络异常",
  selector_changed: "页面结构变化",
  platform_reject: "平台拒稿",
  manual: "半自动",
  manual_confirmed: "人工确认",
  interrupted: "任务中断",
};

export async function render(root, ctx) {
  const [approved, records] = await Promise.all([
    api.get("/api/drafts?status=approved,failed,unverified&limit=100"),
    api.get("/api/publish-records?limit=40"),
  ]);
  const pw = !!ctx.store.system.playwright;
  let mode = ctx.store.settings.publish_mode || "auto";
  const selected = new Set();
  let pre = null;
  try {
    const ids = approved.items.map((d) => d.id).join(",");
    pre = await api.get(`/api/publish/preflight?ids=${encodeURIComponent(ids)}&mode=${encodeURIComponent(mode)}`);
  } catch { pre = null; }

  const acts = ctx.setActions(`
    <select id="modeSel" style="width:150px">
      <option value="auto" ${mode === "auto" ? "selected" : ""}>自动发布</option>
      <option value="semi" ${mode === "semi" ? "selected" : ""}>半自动发布</option>
    </select>
    <button class="btn btn-primary" id="pubBtn" disabled>批量发布（0）</button>`);

  function modeNotice() {
    const blocks = pre?.blockers || [];
    const blockHtml = blocks.length
      ? `<div class="mt8">${blocks.slice(0, 6).map((b) => `· ${esc(b.message)}`).join("<br>")}</div>`
      : "";
    if (mode === "semi") {
      return `<div class="notice warn"><div>
        <strong>当前为半自动模式，不会自动提交。</strong>
        系统会导出发布包、把富文本写入剪贴板并打开平台编辑器，需要你粘贴内容后手动点击平台上的发布按钮。
        发布记录会标记为「半自动」，草稿状态保持「已通过」。
        <div class="row mt8" style="gap:8px">
          <button class="btn btn-sm btn-primary" id="toAuto">切换为自动发布</button>
          <a class="btn btn-sm" href="#/settings">查看发布参数</a>
        </div>
        ${blockHtml}
      </div></div>`;
    }
    if (!pw) {
      return `<div class="notice danger"><div>
        <strong>自动发布组件未就绪。</strong>
        当前运行环境未检测到 Playwright，无法在浏览器中自动填表提交。
        请在项目目录双击 <code>install_automation.bat</code> 安装后重启程序；
        安装前可临时切换到半自动模式。
        <div class="row mt8" style="gap:8px">
          <button class="btn btn-sm" id="toSemi">切换为半自动</button>
        </div>
        ${blockHtml}
      </div></div>`;
    }
    if (blocks.length) {
      return `<div class="notice danger"><div>
        <strong>有 ${blocks.length} 项发布阻断</strong>：请先处理下列问题，否则发布会被拒绝。${blockHtml}
      </div></div>`;
    }
    return `<div class="notice success"><div>
      <strong>自动发布就绪。</strong>发布时复用系统 Edge 与该账号已保存的登录态，自动填写内容并提交，
      再按平台返回的成功特征校验结果。首次使用请先在「账号管理」完成扫码登录。
    </div></div>`;
  }

  const extraWarns = (pre?.warnings || []).filter((w) => w.code !== "semi_mode");

  root.innerHTML = `
    <div class="grid" style="gap:16px">
      ${modeNotice()}
      ${extraWarns.length ? `<div class="notice"><div>
        ${extraWarns.slice(0, 4).map((w) => `· ${esc(w.message)}`).join("<br>")}
      </div></div>` : ""}

      <div class="card">
        <div class="card-head">
          <h3>待发布草稿</h3>
          <span class="tiny muted">仅显示已通过审核的稿件${approved.items.filter((d) => !d.account_name).length ? ` · ${approved.items.filter((d) => !d.account_name).length} 篇未绑定账号` : ""}</span>
        </div>
        <div id="listWrap"></div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3>发布记录</h3>
          <span class="tiny muted">最近 40 条</span>
        </div>
        <div class="card-body" style="padding:0">
          ${records.items.length ? `<table class="table">
            <thead><tr>
              <th style="width:140px">时间</th><th>稿件</th><th style="width:110px">平台</th>
              <th style="width:90px">结果</th><th>说明</th><th style="width:80px"></th>
            </tr></thead>
            <tbody>
              ${records.items.map((r) => `
                <tr>
                  <td class="small muted nowrap">${fmtDate(r.finished_at || r.started_at)}</td>
                  <td class="title-cell"><div class="t">${esc(r.draft_title || "")}</div>
                    <div class="m">${esc(r.account_name || "—")}</div></td>
                  <td><span class="platform-chip"><i style="background:${esc(r.platform_color || "#3b5bdb")}"></i>${esc(r.platform_name)}</span></td>
                  <td><span class="badge ${r.status === "success" ? "badge-success" : r.status === "manual" ? "badge-info" : r.status === "failed" ? "badge-danger" : "badge-warn"}">
                    ${r.status === "success" ? (r.verified ? "成功" : "成功·未校验") : r.status === "manual" ? "半自动" : r.status === "failed" ? "失败" : r.status === "unknown" ? "待确认" : "进行中"}</span></td>
                  <td class="small" style="max-width:360px">
                    ${r.error_code && ERR_CODE_LABEL[r.error_code] ? `<span class="badge">${esc(ERR_CODE_LABEL[r.error_code])}</span> ` : ""}
                    ${r.url ? `<a href="${esc(r.url)}" target="_blank">${esc(r.url)}</a>` : ""}
                    ${r.error ? `<span style="color:${r.status === "failed" ? "var(--danger)" : "var(--text-2)"};white-space:pre-wrap">${esc(r.error)}</span>` : ""}
                    ${!r.url && !r.error ? `<span class="muted">—</span>` : ""}
                  </td>
                  <td class="table-actions">
                    ${r.status === "unknown" ? `<button class="btn btn-sm" data-confirm="${r.draft_id}">确认已发布</button>` : ""}
                    ${r.status === "failed" ? `<button class="btn btn-sm" data-retry="${r.draft_id}">重试</button>` : ""}
                  </td>
                </tr>`).join("")}
            </tbody>
          </table>` : emptyState("暂无发布记录", "审核通过后在这里一键发布")}
        </div>
      </div>
    </div>`;

  function renderList() {
    const wrap = root.querySelector("#listWrap");
    if (!approved.items.length) {
      wrap.innerHTML = emptyState("没有待发布的草稿", "在「草稿与审核」中通过审核后，稿件会出现在这里");
      return;
    }
    wrap.innerHTML = `<table class="table">
      <thead><tr>
        <th style="width:36px"><input type="checkbox" id="all"></th>
        <th>标题</th><th style="width:130px">平台</th><th style="width:150px">账号</th>
        <th style="width:100px">状态</th><th style="width:140px">更新时间</th>
      </tr></thead>
      <tbody>
        ${approved.items.map((d) => `
          <tr>
            <td><input type="checkbox" data-sel="${d.id}" ${selected.has(d.id) ? "checked" : ""} ${d.account_name ? "" : "disabled title=\"未绑定账号，无法发布\""}></td>
            <td class="title-cell"><div class="t">${esc(d.title)}</div>
              <div class="m">${d.warning_count ? `⚠ ${d.warning_count} 条格式提示` : "格式检查通过"}</div></td>
            <td><span class="platform-chip"><i style="background:${esc(d.platform_color || "#3b5bdb")}"></i>${esc(d.platform_name)}</span></td>
            <td class="small">${d.account_name ? esc(d.account_name)
              : `<button class="btn btn-sm" data-bind="${d.id}">绑定账号</button>`}</td>
            <td>${d.status === "failed" ? `<span class="badge badge-danger">上次失败</span>`
              : d.status === "unverified" ? `<span class="badge badge-warn">待确认</span>`
              : `<span class="badge badge-info">已通过</span>`}</td>
            <td class="small muted">${fmtDate(d.updated_at)}</td>
          </tr>`).join("")}
      </tbody></table>`;

    wrap.querySelector("#all").onchange = (e) => {
      selected.clear();
      if (e.target.checked) approved.items.filter((d) => d.account_name).forEach((d) => selected.add(d.id));
      renderList();
      sync();
    };
    wrap.querySelectorAll("[data-sel]").forEach((cb) => {
      cb.onchange = () => {
        const id = Number(cb.dataset.sel);
        if (cb.checked) selected.add(id); else selected.delete(id);
        sync();
      };
    });
    wrap.querySelectorAll("[data-bind]").forEach((b) => {
      b.onclick = () => quickBind(Number(b.dataset.bind), ctx);
    });
  }

  /* 发布中心内的快捷绑定：草稿列表里直接补齐账号，不必跳转到详情 */
  function quickBind(id, ctx) {
    const d = approved.items.find((x) => x.id === id);
    if (!d) return;
    const accs = ctx.store.accounts.filter((a) => a.platform_id === d.platform_id);
    if (!accs.length) {
      toast(`「${d.platform_name}」下还没有账号，请先到「账号管理」添加并扫码登录`, "warn", 6000);
      return;
    }
    const m = modal({
      title: `为草稿 #${id} 绑定发布账号`,
      body: `
        <p class="small muted" style="line-height:1.7">草稿所属平台：${esc(d.platform_name)}。只能选择同一平台下的账号。</p>
        <div class="field mt8">
          <label>发布账号</label>
          <select id="qbSel">
            ${accs.map((a) => `<option value="${a.id}">${esc(a.name)}${a.status === "online" ? "（在线）" : "（未登录）"}</option>`).join("")}
          </select>
        </div>`,
      footer: `<button class="btn" id="qbCancel">取消</button><button class="btn btn-primary" id="qbOk">绑定</button>`,
    });
    m.el.querySelector("#qbCancel").onclick = m.close;
    m.el.querySelector("#qbOk").onclick = async (e) => {
      e.target.disabled = true;
      try {
        await api.post(`/api/drafts/${id}/bind`, { account_id: Number(m.el.querySelector("#qbSel").value) });
        toast("已绑定账号", "success");
        m.close();
        ctx.reload();
      } catch (err) {
        toast(err.message, "error", 5000);
        e.target.disabled = false;
      }
    };
  }

  async function switchMode(next) {
    try {
      await api.put("/api/settings", { patch: { publish_mode: next } });
      ctx.store.settings.publish_mode = next;
      toast(next === "auto" ? "已切换为自动发布" : "已切换为半自动发布", "success");
      ctx.reload();
    } catch (e) { toast(e.message, "error"); }
  }

  const toAuto = root.querySelector("#toAuto");
  if (toAuto) toAuto.onclick = () => switchMode("auto");
  const toSemi = root.querySelector("#toSemi");
  if (toSemi) toSemi.onclick = () => switchMode("semi");

  function sync() {
    const b = acts.querySelector("#pubBtn");
    b.disabled = selected.size === 0;
    b.textContent = `批量发布（${selected.size}）`;
  }
  renderList();

  acts.querySelector("#pubBtn").onclick = async () => {
    if (!selected.size) return;
    const chosenMode = acts.querySelector("#modeSel").value;
    const desc = chosenMode === "semi"
      ? "半自动（导出发布包 + 打开编辑器，<b>不会自动提交</b>，需人工粘贴后发布）"
      : "自动（浏览器复用账号登录态填表并提交）";
    const ok = await confirmDialog("开始发布",
      `共 ${selected.size} 篇，发布模式：${desc}。<br><br>` +
      (chosenMode === "semi" ? "每篇会生成一个发布包目录并打开编辑器。" : "发布过程会依次打开浏览器，请勿操作鼠标键盘。"),
      { okText: "开始" });
    if (!ok) return;
    try {
      const job = await api.post("/api/drafts/batch-publish", { ids: [...selected], mode: chosenMode });
      (job.warnings || []).forEach((w) => toast(w.message, "warn", 6000));
      toast(`任务已启动：${job.total} 篇（${job.mode === "semi" ? "半自动" : "自动"}）`, "info");
      watch(job);
    } catch (e) { toast(e.message, "error", 8000); }
  };

  function watch(job) {
    clearInterval(pollTimer);
    const btn = acts.querySelector("#pubBtn");
    pollTimer = setInterval(async () => {
      try {
        const st = await api.get(`/api/jobs/${job.job_id}`);
        const p = st.progress || {};
        btn.textContent = `发布中 ${p.current || 0}/${p.total || job.total}`;
        btn.disabled = true;
        if (st.done) {
          clearInterval(pollTimer);
          toast("发布流程结束", "success");
          ctx.reload();
        }
      } catch { clearInterval(pollTimer); }
    }, 1500);
  }

  root.querySelectorAll("[data-retry]").forEach((b) => {
    b.onclick = async () => {
      try {
        await api.post(`/api/drafts/${b.dataset.retry}/publish`, { mode: acts.querySelector("#modeSel").value });
        toast("已重新发起发布", "info");
        setTimeout(() => ctx.reload(), 2500);
      } catch (e) { toast(e.message, "error"); }
    };
  });

  root.querySelectorAll("[data-confirm]").forEach((b) => {
    b.onclick = async () => {
      const ok = await confirmDialog(
        "确认发布结果",
        "请先在平台后台确认该文章确实已发布。确认后这条记录将标记为成功。"
      );
      if (!ok) return;
      try {
        await api.post(`/api/drafts/${b.dataset.confirm}/confirm-published`, {});
        toast("已标记为发布完成", "success");
        setTimeout(() => ctx.reload(), 1200);
      } catch (e) { toast(e.message, "error"); }
    };
  });

  acts.querySelector("#modeSel").onchange = (e) => switchMode(e.target.value);
}
