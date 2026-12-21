import { api } from "../api.js";
import { esc, fmtDate, toast, modal, confirmDialog, emptyState } from "../ui.js";

export async function render(root, ctx) {
  const acts = ctx.setActions(`<button class="btn btn-primary" id="addAcc">＋ 添加账号</button>`);

  async function draw() {
    const accs = (await api.get("/api/accounts")).items || [];
    const plats = ctx.store.platforms.filter((p) => p.enabled);
    const withAcc = plats.filter((p) => accs.some((a) => a.platform_id === p.id));
    const withoutAcc = plats.filter((p) => !accs.some((a) => a.platform_id === p.id));

    root.innerHTML = `
      <div class="grid" style="gap:16px">
        <div class="notice">
          <div>
            每个账号使用独立的浏览器配置目录，扫码登录一次后长期复用登录态（保存在本机 <code>data/profiles</code>）。
            登录态过期时重新扫码即可，不影响已发布内容。
          </div>
        </div>
        ${withAcc.map((p) => {
          const list = accs.filter((a) => a.platform_id === p.id);
          return `<div class="card">
            <div class="card-head">
              <div class="row" style="gap:9px">
                <span style="width:26px;height:26px;border-radius:7px;background:${esc(p.color)};color:#fff;display:grid;place-items:center;font-size:12px;font-weight:600">${esc(p.icon || p.name[0])}</span>
                <h3>${esc(p.name)}</h3>
                <span class="badge">${list.length} 个账号</span>
              </div>
              <button class="btn btn-sm" data-add="${p.id}">＋ 账号</button>
            </div>
            <div class="card-body">
              <div class="grid g3" style="gap:10px">${list.map((a) => `
                <div class="card" style="box-shadow:none" data-acc="${a.id}">
                  <div class="card-body" style="padding:12px 14px">
                    <div class="row spread">
                      <div class="row" style="gap:7px">
                        <span class="dot ${esc(a.status)}"></span>
                        <strong style="font-size:13px">${esc(a.name)}</strong>
                      </div>
                      <span class="tiny muted acc-status">${a.status === "online" ? "在线" : a.status === "logging_in" ? "登录中…" : "未登录"}</span>
                    </div>
                    <div class="tiny muted mt8">${a.remark ? esc(a.remark) + " · " : ""}上次登录 ${fmtDate(a.last_login_at)}</div>
                    <div class="row mt8" style="gap:6px">
                      <button class="btn btn-sm" data-login="${a.id}" ${ctx.store.system.playwright ? "" : "disabled"}>扫码登录</button>
                      <button class="btn btn-sm" data-mark="${a.id}">标记在线</button>
                      <button class="btn btn-sm btn-danger" data-del="${a.id}">删除</button>
                    </div>
                  </div>
                </div>`).join("")}</div>
            </div>
          </div>`;
        }).join("")}

        ${withoutAcc.length ? `<div class="card">
          <div class="card-head"><h3>未配置账号的平台</h3><span class="tiny muted">${withoutAcc.length} 个</span></div>
          <div class="card-body">
            <div class="row wrap" style="gap:8px">
              ${withoutAcc.map((p) => `
                <button class="btn btn-sm" data-add="${p.id}" style="gap:7px">
                  <span style="width:16px;height:16px;border-radius:4px;background:${esc(p.color)};color:#fff;display:inline-grid;place-items:center;font-size:10px">${esc(p.icon || p.name[0])}</span>
                  ${esc(p.name)} ＋
                </button>`).join("")}
            </div>
            <div class="tiny muted mt12">${ctx.store.system.playwright ? "添加账号后点击「扫码登录」完成授权。" : "安装自动化组件后可扫码登录，当前可先添加账号。"}</div>
          </div>
        </div>` : ""}

        ${!plats.length ? emptyState("暂无启用的平台", "请先在「平台管理」中启用平台") : ""}
      </div>`;

    root.querySelectorAll("[data-add]").forEach((b) => {
      b.onclick = () => addAccount(Number(b.dataset.add));
    });
    root.querySelectorAll("[data-login]").forEach((b) => {
      b.onclick = () => login(Number(b.dataset.login), b);
    });
    root.querySelectorAll("[data-mark]").forEach((b) => {
      b.onclick = async () => {
        try { await api.post(`/api/accounts/${b.dataset.mark}/mark-online`); toast("已标记为在线", "success"); draw(); }
        catch (e) { toast(e.message, "error"); }
      };
    });
    root.querySelectorAll("[data-del]").forEach((b) => {
      b.onclick = async () => {
        const ok = await confirmDialog("删除账号", "将同时清除该账号在本机保存的登录态，确定继续？", { danger: true, okText: "删除" });
        if (!ok) return;
        try { await api.del(`/api/accounts/${b.dataset.del}`); toast("已删除", "success"); await ctx.refreshGlobals(); draw(); }
        catch (e) { toast(e.message, "error"); }
      };
    });
  }

  function setStatus(id, status) {
    const card = root.querySelector(`[data-acc="${id}"]`);
    if (!card) return;
    const dot = card.querySelector(".dot");
    if (dot) dot.className = `dot ${status}`;
    const txt = card.querySelector(".acc-status");
    if (txt) {
      txt.textContent = status === "online" ? "在线" : status === "logging_in" ? "登录中…" : "未登录";
    }
    const btn = card.querySelector("[data-login]");
    if (btn) {
      btn.disabled = status === "logging_in";
      btn.textContent = status === "logging_in" ? "等待扫码…" : "扫码登录";
    }
  }

  async function login(id, btn) {
    btn.disabled = true;
    btn.textContent = "打开浏览器…";
    try {
      const res = await api.post(`/api/accounts/${id}/login`, {});
      if (!res.ok) { toast(res.message, "warn", 6000); btn.disabled = false; btn.textContent = "扫码登录"; return; }
      toast("请在弹出的窗口中扫码登录，识别成功后窗口会自动关闭", "info", 6000);
      setStatus(id, "logging_in");
      let tries = 0;
      let sawLoggingIn = false;
      const timer = setInterval(async () => {
        tries++;
        try {
          const st = await api.get(`/api/accounts/${id}/status`);
          if (st.status === "logging_in") sawLoggingIn = true;
          setStatus(id, st.status);
          if (st.status === "online") {
            clearInterval(timer);
            toast("登录成功，登录态已保存", "success");
            await ctx.refreshGlobals();
            draw();
          } else if (st.status === "offline" && sawLoggingIn) {
            // 窗口被手动关闭或检测超时
            clearInterval(timer);
            toast("未检测到登录成功，可重新扫码或点击「标记在线」手动确认", "warn", 7000);
            draw();
          } else if (tries > 220) {
            clearInterval(timer);
            toast("等待超时，可重新扫码或点击「标记在线」手动确认", "warn", 7000);
            draw();
          }
        } catch { clearInterval(timer); }
      }, 2000);
    } catch (e) {
      toast(e.message, "error");
      btn.disabled = false;
      btn.textContent = "扫码登录";
    }
  }

  function addAccount(platformId) {
    const plats = ctx.store.platforms.filter((p) => p.enabled);
    const m = modal({
      title: "添加账号",
      body: `
        <div class="grid" style="gap:12px">
          <div class="field">
            <label>所属平台</label>
            <select id="aPlat">${plats.map((p) => `<option value="${p.id}" ${p.id === platformId ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select>
          </div>
          <div class="field">
            <label>账号名称（仅本机展示，便于区分）</label>
            <input type="text" id="aName" placeholder="例：品牌主号 / 矩阵号 3">
          </div>
          <div class="field">
            <label>备注（可选）</label>
            <input type="text" id="aRemark" placeholder="例：日更，偏行业深度">
          </div>
        </div>`,
      footer: `<button class="btn" id="c">取消</button><button class="btn btn-primary" id="ok">添加</button>`,
    });
    m.el.querySelector("#c").onclick = m.close;
    m.el.querySelector("#ok").onclick = async () => {
      const name = m.el.querySelector("#aName").value.trim();
      if (!name) { toast("请填写账号名称", "warn"); return; }
      try {
        await api.post("/api/accounts", {
          platform_id: Number(m.el.querySelector("#aPlat").value),
          name,
          remark: m.el.querySelector("#aRemark").value.trim(),
        });
        toast("账号已添加", "success");
        m.close();
        await ctx.refreshGlobals();
        draw();
      } catch (e) { toast(e.message, "error"); }
    };
  }

  acts.querySelector("#addAcc").onclick = () => addAccount(ctx.store.platforms.find((p) => p.enabled)?.id);
  await draw();
}
