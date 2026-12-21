import { api } from "../api.js";
import { esc, toast, modal, confirmDialog } from "../ui.js";

export async function render(root, ctx) {
  const s = await api.get("/api/settings");
  const info = await api.get("/api/system/info");
  let pre = null;
  try { pre = await api.get(`/api/publish/preflight?mode=${encodeURIComponent(s.publish_mode || "auto")}`); }
  catch { pre = null; }

  const acts = ctx.setActions(`<button class="btn" id="backupBtn">备份数据</button>`);
  acts.querySelector("#backupBtn").onclick = async () => {
    try {
      const r = await api.post("/api/system/backup", {});
      toast(`备份完成：${r.file}`, "success", 6000);
    } catch (e) { toast(e.message, "error"); }
  };

  root.innerHTML = `
    <div class="grid" style="gap:16px;max-width:1100px">
      <div class="card">
        <div class="card-head">
          <h3>大模型配置</h3>
          <span class="badge ${s.llm_configured ? "badge-success" : "badge-warn"}">${s.llm_configured ? "已启用" : "未启用"}</span>
        </div>
        <div class="card-body grid" style="gap:12px">
          <div class="notice">
            兼容 OpenAI 协议的服务均可使用：DeepSeek（api.deepseek.com/v1）、通义千问（dashscope.aliyuncs.com/compatible-mode/v1）、
            智谱（open.bigmodel.cn/api/paas/v4）、Moonshot（api.moonshot.cn/v1）等。密钥使用本机密钥加密后存储。
          </div>
          <div class="grid g2" style="gap:12px">
            <div class="field"><label>接口地址（Base URL）</label>
              <input id="llmBase" value="${esc(s.llm_base_url || "")}" placeholder="https://api.deepseek.com/v1"></div>
            <div class="field"><label>模型名称</label>
              <input id="llmModel" value="${esc(s.llm_model || "")}" placeholder="deepseek-chat"></div>
          </div>
          <div class="field">
            <label>API Key ${s.llm_key_set ? `<span class="muted">（已保存：${esc(s.llm_key_masked)}，留空则不修改）</span>` : ""}</label>
            <input id="llmKey" type="password" placeholder="${s.llm_key_set ? "••••••••（保持不变）" : "sk-..."}">
          </div>
          <div class="grid g3" style="gap:12px">
            <div class="field"><label>温度（0-1，越低越稳定）</label>
              <input id="llmTemp" type="number" step="0.1" min="0" max="1" value="${s.llm_temperature}"></div>
            <div class="field"><label>超时（秒）</label>
              <input id="llmTimeout" type="number" min="10" max="600" value="${s.llm_timeout}"></div>
            <div class="field"><label>启用大模型</label>
              <label class="switch" style="margin-top:8px">
                <input type="checkbox" id="llmEnabled" ${s.llm_enabled ? "checked" : ""}><span>启用</span>
              </label>
            </div>
          </div>
          <div class="row" style="justify-content:flex-end;gap:8px">
            <button class="btn" id="testLlm">测试连接</button>
            <button class="btn btn-primary" id="saveLlm">保存模型配置</button>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3>审核策略</h3>
          <span class="badge badge-primary">当前：${{ human: "人工审核", hybrid: "混合审核", auto: "大模型审核" }[s.review_stage]}</span>
        </div>
        <div class="card-body grid" style="gap:12px">
          <div class="grid g2" style="gap:12px">
            <div class="field">
              <label>进入混合审核所需人工审核篇数</label>
              <input id="stage2After" type="number" min="1" value="${s.stage2_after_reviews}">
              <span class="hint">累计人工审核达到该数量后，自动开启「大模型预审 + 人工确认」。</span>
            </div>
            <div class="field">
              <label>自动发布评分阈值（0-100）</label>
              <input id="scoreTh" type="number" min="0" max="100" value="${s.auto_llm_score_threshold}">
              <span class="hint">纯大模型审核阶段，评分不低于该值才自动发布。</span>
            </div>
            <div class="field">
              <label>人工修改率阈值（%）</label>
              <input id="rateTh" type="number" step="0.5" min="0" max="100" value="${(s.auto_edit_rate_threshold * 100).toFixed(1)}">
              <span class="hint">窗口内人工修改率低于该值时，触发升级为纯大模型审核。</span>
            </div>
            <div class="field">
              <label>统计窗口（天）</label>
              <input id="windowDays" type="number" min="1" max="365" value="${s.auto_window_days}">
              <span class="hint">按最近 N 天的人工审核记录计算修改率。</span>
            </div>
            <div class="field">
              <label>窗口内最少样本数</label>
              <input id="minSamples" type="number" min="1" value="${s.auto_min_samples}">
              <span class="hint">样本不足时不升级，避免小样本误判。</span>
            </div>
            <div class="field">
              <label>自动发布总开关</label>
              <label class="switch" style="margin-top:8px">
                <input type="checkbox" id="autoPub" ${s.auto_publish_enabled ? "checked" : ""}>
                <span>大模型审核通过后直接发布</span>
              </label>
              <span class="hint">关闭时，大模型审核通过的稿件进入待发布队列，需人工点击发布。</span>
            </div>
          </div>
          <div class="field">
            <label>追加审核要求（可选，会写入审核提示词）</label>
            <textarea id="reviewExtra" rows="3" placeholder="例：涉及医疗、金融的内容一律转人工；不得出现具体投资建议。">${esc(s.review_prompt_extra || "")}</textarea>
          </div>
          <div class="row" style="justify-content:flex-end">
            <button class="btn btn-primary" id="saveReview">保存审核策略</button>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head"><h3>发布参数</h3></div>
        <div class="card-body grid" style="gap:12px">
          <div class="grid g3" style="gap:12px">
            <div class="field"><label>默认发布模式</label>
              <select id="pubMode">
                <option value="auto" ${s.publish_mode === "auto" ? "selected" : ""}>自动发布（浏览器自动填表并提交）</option>
                <option value="semi" ${s.publish_mode === "semi" ? "selected" : ""}>半自动（导出 + 打开编辑器，不提交）</option>
              </select>
              <span class="hint">半自动模式<strong>不会自动提交</strong>，只准备发布包并打开平台编辑器，需人工粘贴后手动发布。</span>
            </div>
            <div class="field"><label>浏览器通道</label>
              ${info.browser_mode === "cdp" ? `<input id="channel" value="CDP：${esc(info.cdp_url)}" disabled>
                <span class="hint">由环境变量 WENLAN_CDP_URL 指定，界面不可修改；登录态由 Windows 主机浏览器维护。</span>` : `
              <select id="channel">
                <option value="msedge" ${s.browser_channel === "msedge" ? "selected" : ""}>系统 Edge（推荐，免下载）</option>
                <option value="chrome" ${s.browser_channel === "chrome" ? "selected" : ""}>系统 Chrome</option>
                <option value="" ${!s.browser_channel ? "selected" : ""}>Playwright 内置 Chromium</option>
              </select>`}</div>
            <div class="field"><label>发布间隔（秒）</label>
              <input id="interval" type="number" min="0" max="120" value="${s.publish_interval_sec}"></div>
          </div>
          <label class="switch"><input type="checkbox" id="headless" ${s.publish_headless ? "checked" : ""}>
            <span>无头模式运行（不显示浏览器窗口，登录态异常时不建议开启）</span></label>
          ${pre ? `<div class="notice ${pre.blockers.length ? "danger" : pre.mode === "semi" ? "warn" : "success"}" style="margin-top:4px">
            <div>
              <strong>当前能力：${pre.mode === "semi" ? "半自动（不自动提交）" : pre.blockers.length ? "自动发布不可用" : "自动发布可用"}</strong>
              ${pre.blockers.length ? `<div class="mt8">${pre.blockers.map((b) => `· ${esc(b.message)}`).join("<br>")}</div>` : ""}
              ${(pre.warnings || []).length ? `<div class="mt8 tiny">${pre.warnings.map((w) => `· ${esc(w.message)}`).join("<br>")}</div>` : ""}
            </div>
          </div>` : ""}
          <div class="row" style="justify-content:flex-end">
            <button class="btn btn-primary" id="savePub">保存发布参数</button>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head"><h3>运行环境</h3></div>
        <div class="card-body">
          <div class="grid g2" style="gap:12px">
            <div>
              <div class="kv"><span class="k">程序版本</span><span class="v">${esc(info.app)} v${esc(info.version)}</span></div>
              <div class="kv"><span class="k">自动化组件</span><span class="v">${info.playwright ? "已安装" : "未安装"}</span></div>
              <div class="kv"><span class="k">浏览器模式</span><span class="v">${info.browser_mode === "cdp" ? `CDP 远程（${esc(info.cdp_url)}）` : "本地浏览器"}</span></div>
              <div class="kv"><span class="k">数据库大小</span><span class="v">${(info.db_size / 1024).toFixed(0)} KB</span></div>
              <div class="kv"><span class="k">草稿 / 已发布</span><span class="v">${info.counts.drafts} / ${info.counts.published}</span></div>
            </div>
            <div>
              <div class="kv"><span class="k">平台 / 账号</span><span class="v">${info.counts.platforms} / ${info.counts.accounts}</span></div>
              <div class="kv"><span class="k">数据目录</span><span class="v" style="font-size:11px;word-break:break-all">${esc(info.data_dir)}</span></div>
            </div>
          </div>
          <div class="row wrap mt12" style="gap:8px">
            <button class="btn btn-sm" id="openData">打开数据目录</button>
            <button class="btn btn-sm" id="openLogs">查看发布日志</button>
            <button class="btn btn-sm" id="openExports">打开发布包目录</button>
          </div>
          ${!info.playwright ? `<div class="notice warn mt12">
            未安装 Playwright，自动发布不可用。在项目目录双击 <code>install_automation.bat</code> 安装后重启程序即可。
          </div>` : ""}
        </div>
      </div>
    </div>`;

  async function save(patch, msg = "已保存") {
    try {
      await api.put("/api/settings", { patch });
      toast(msg, "success");
      await ctx.refreshGlobals();
      return true;
    } catch (e) { toast(e.message, "error"); return false; }
  }

  root.querySelector("#saveLlm").onclick = async () => {
    const patch = {
      llm_base_url: root.querySelector("#llmBase").value.trim(),
      llm_model: root.querySelector("#llmModel").value.trim(),
      llm_temperature: root.querySelector("#llmTemp").value,
      llm_timeout: root.querySelector("#llmTimeout").value,
      llm_enabled: root.querySelector("#llmEnabled").checked,
    };
    const key = root.querySelector("#llmKey").value.trim();
    if (key) patch.llm_api_key = key;
    if (await save(patch, "模型配置已保存")) ctx.reload();
  };

  root.querySelector("#testLlm").onclick = async (e) => {
    e.target.disabled = true;
    e.target.textContent = "测试中…";
    try {
      const r = await api.post("/api/settings/test-llm", {});
      if (r.ok) toast(`连接成功（${r.model}）`, "success", 4000);
      else toast(r.message, "error", 6000);
    } catch (err) { toast(err.message, "error"); }
    e.target.disabled = false;
    e.target.textContent = "测试连接";
  };

  root.querySelector("#saveReview").onclick = () => save({
    stage2_after_reviews: root.querySelector("#stage2After").value,
    auto_llm_score_threshold: root.querySelector("#scoreTh").value,
    auto_edit_rate_threshold: root.querySelector("#rateTh").value,
    auto_window_days: root.querySelector("#windowDays").value,
    auto_min_samples: root.querySelector("#minSamples").value,
    auto_publish_enabled: root.querySelector("#autoPub").checked,
    review_prompt_extra: root.querySelector("#reviewExtra").value.trim(),
  }, "审核策略已保存");

  root.querySelector("#savePub").onclick = async () => {
    const ok = await save({
      publish_mode: root.querySelector("#pubMode").value,
      ...(info.browser_mode === "cdp" ? {} : { browser_channel: root.querySelector("#channel").value }),
      publish_interval_sec: root.querySelector("#interval").value,
      publish_headless: root.querySelector("#headless").checked,
    }, "发布参数已保存");
    if (ok) ctx.reload();
  };

  root.querySelector("#openData").onclick = async () => {
    const r = await api.post("/api/system/open-folder", { target: "data" });
    if (!r.ok) toast(r.message || "无法打开目录", "warn");
  };
  root.querySelector("#openExports").onclick = async () => {
    const r = await api.post("/api/system/open-folder", { target: "exports" });
    if (!r.ok) toast(r.message || "无法打开目录", "warn");
  };
  root.querySelector("#openLogs").onclick = async () => {
    const r = await api.get("/api/logs?kind=publish&lines=300");
    modal({
      title: `发布日志 · ${r.file || "无"}`,
      size: "lg",
      body: `<div class="code-block" style="max-height:60vh">${esc(r.content)}</div>`,
      footer: `<button class="btn" onclick="this.closest('.overlay').remove()">关闭</button>`,
    });
  };
}
