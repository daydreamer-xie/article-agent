import { api } from "../api.js";
import { esc, toast, modal, confirmDialog } from "../ui.js";

const SAMPLE_STEPS = [
  { action: "goto", url: "https://example.com/editor", name: "打开编辑器" },
  { action: "wait_selector", selector: "textarea[placeholder*='标题']", timeout: 120000, name: "等待登录/编辑器" },
  { action: "fill", selector: "textarea[placeholder*='标题']", value: "{{title}}" },
  { action: "set_html", selector: ".ql-editor", value: "{{body_html}}" },
  { action: "upload", selector: "input[type=file]", value: "{{images}}", optional: true },
  { action: "sleep", ms: 2000 },
  { action: "click", text: "发布", optional: true },
];

const STEP_HELP = `
<div class="small" style="color:var(--text-2);line-height:1.85">
  <strong>可用动作</strong>：<code>goto</code> 打开网址 ·
  <code>wait_selector</code> 等待元素（用于确认登录） ·
  <code>click</code> 点击（selector 或 text） ·
  <code>fill</code> 填输入框 ·
  <code>set_html</code> 写入富文本（iframe 内需 frame:true） ·
  <code>paste_html</code> 剪贴板粘贴（适合 Draft.js 编辑器） ·
  <code>upload</code> 上传图片 · <code>press</code> 按键 · <code>sleep</code> 等待 · <code>screenshot</code> 截图
  <br><strong>可用变量</strong>：<code>{{title}}</code> <code>{{summary}}</code> <code>{{body_html}}</code>
  <code>{{body_text}}</code> <code>{{tags}}</code> <code>{{images}}</code>（逗号分隔的本地绝对路径）
  <br><strong>选择器写法</strong>：多个候选用 <code>||</code> 分隔，按顺序尝试，例如
  <code>#title || .editor-title textarea</code>
  <br><strong>optional</strong>：设为 true 时该步骤失败不中断流程（适合「发布」按钮等易变元素）。
</div>`;

const RULE_FIELDS = [
  ["title_min", "标题最短字数", "number"],
  ["title_max", "标题最长字数", "number"],
  ["summary_max", "摘要上限（0 表示不需要）", "number"],
  ["body_max_chars", "正文上限字数", "number"],
  ["min_images", "最少配图", "number"],
  ["max_images", "最多配图", "number"],
  ["tags_min", "最少标签数", "number"],
  ["tags_max", "最多标签数", "number"],
];

export async function render(root, ctx) {
  const acts = ctx.setActions(`<button class="btn btn-primary" id="addPlat">＋ 新增平台</button>`);
  acts.querySelector("#addPlat").onclick = () => openEditor(null, ctx);

  async function draw() {
    const plats = (await api.get("/api/platforms")).items;
    root.innerHTML = `
      <div class="notice">
        <div>
          平台能力由「格式规则 + 发布步骤」两部分定义，全部可视化配置，新增平台无需改代码。
          内置平台的页面结构可能随官方改版变化，若发布失败可在编辑器中调整选择器后重试。
        </div>
      </div>
      <div class="grid g3 mt16">
        ${plats.map((p) => `
          <div class="card">
            <div class="card-body">
              <div class="row spread">
                <div class="row" style="gap:10px;min-width:0">
                  <span style="width:34px;height:34px;border-radius:9px;background:${esc(p.color)};color:#fff;display:grid;place-items:center;font-weight:600;flex:0 0 34px">${esc(p.icon || p.name[0])}</span>
                  <div style="min-width:0">
                    <div class="strong" style="font-size:14px">${esc(p.name)}</div>
                    <div class="tiny muted">${esc(p.category)} · ${(p.accounts || []).length} 个账号 · ${(p.steps || []).length} 个步骤</div>
                  </div>
                </div>
                ${p.builtin ? `<span class="badge">内置</span>` : `<span class="badge badge-info">自定义</span>`}
              </div>
              <div class="row wrap mt12" style="gap:6px">
                <span class="badge">标题 ${p.rules?.title_max || "不限"} 字内</span>
                <span class="badge">图片 ${p.rules?.min_images || 0}-${p.rules?.max_images || "∞"}</span>
                <span class="badge ${p.enabled ? "badge-success" : ""}">${p.enabled ? "已启用" : "已停用"}</span>
              </div>
              <div class="row wrap mt12" style="gap:6px">
                <button class="btn btn-sm" data-edit="${p.id}">编辑配置</button>
                <button class="btn btn-sm" data-dup="${p.id}">复制</button>
                <button class="btn btn-sm" data-toggle="${p.id}">${p.enabled ? "停用" : "启用"}</button>
                ${p.builtin ? "" : `<button class="btn btn-sm btn-danger" data-del="${p.id}">删除</button>`}
              </div>
            </div>
          </div>`).join("")}
      </div>`;

    root.querySelectorAll("[data-edit]").forEach((b) => {
      b.onclick = () => openEditor(plats.find((x) => x.id === Number(b.dataset.edit)), ctx);
    });
    root.querySelectorAll("[data-dup]").forEach((b) => {
      b.onclick = async () => {
        try {
          const p = await api.post(`/api/platforms/${b.dataset.dup}/duplicate`);
          toast("已复制为自定义平台，可修改后使用", "success");
          await ctx.refreshGlobals();
          openEditor(p, ctx);
        } catch (e) { toast(e.message, "error"); }
      };
    });
    root.querySelectorAll("[data-toggle]").forEach((b) => {
      b.onclick = async () => {
        const p = plats.find((x) => x.id === Number(b.dataset.toggle));
        try {
          await api.put(`/api/platforms/${p.id}`, { enabled: !p.enabled });
          await ctx.refreshGlobals();
          draw();
        } catch (e) { toast(e.message, "error"); }
      };
    });
    root.querySelectorAll("[data-del]").forEach((b) => {
      b.onclick = async () => {
        const ok = await confirmDialog("删除平台", "该平台下的账号与草稿将一并删除，且不可恢复。", { danger: true, okText: "删除" });
        if (!ok) return;
        try { await api.del(`/api/platforms/${b.dataset.del}`); toast("已删除", "success"); await ctx.refreshGlobals(); draw(); }
        catch (e) { toast(e.message, "error"); }
      };
    });
  }

  function openEditor(p, ctx) {
    const isNew = !p;
    p = p || { name: "", category: "图文", icon: "", color: "#3b5bff", login_url: "", editor_url: "",
      steps: SAMPLE_STEPS, rules: {}, notes: "", enabled: true };
    const rules = p.rules || {};

    const m = modal({
      title: isNew ? "新增平台" : `编辑平台 · ${p.name}`,
      size: "lg",
      body: `
        <div class="tabs" id="ptabs">
          <button class="active" data-tab="base">基本信息</button>
          <button data-tab="rules">格式规则</button>
          <button data-tab="steps">发布步骤</button>
        </div>

        <div data-panel="base" class="mt12">
          <div class="grid g2" style="gap:12px">
            <div class="field"><label>平台名称</label><input id="pName" value="${esc(p.name)}" placeholder="例：小红书"></div>
            <div class="field"><label>分类</label><input id="pCat" value="${esc(p.category)}" placeholder="图文 / 视频 / 问答"></div>
            <div class="field"><label>图标文字（1 个字）</label><input id="pIcon" value="${esc(p.icon || "")}" maxlength="2" placeholder="例：书"></div>
            <div class="field"><label>主题色</label><input id="pColor" type="color" value="${esc(p.color || "#3b5bff")}" style="height:38px;padding:3px"></div>
            <div class="field"><label>登录页地址</label><input id="pLogin" value="${esc(p.login_url)}" placeholder="https://..."></div>
            <div class="field"><label>创作/编辑器地址</label><input id="pEditor" value="${esc(p.editor_url)}" placeholder="https://..."></div>
          </div>
          <div class="field mt12"><label>备注 / 注意事项</label>
            <textarea id="pNotes" rows="2" placeholder="例：需先选择分类，封面图建议 16:9">${esc(p.notes || "")}</textarea></div>
        </div>

        <div data-panel="rules" class="mt12 hidden">
          <div class="grid g4" style="gap:10px">
            ${RULE_FIELDS.map(([k, label]) => `
              <div class="field"><label>${label}</label>
                <input type="number" data-rule="${k}" value="${rules[k] ?? ""}" min="0"></div>`).join("")}
          </div>
          <div class="row wrap mt12" style="gap:16px">
            <label class="switch"><input type="checkbox" id="rStrip" ${rules.strip_external_links ? "checked" : ""}><span>自动去除外部链接</span></label>
            <label class="switch"><input type="checkbox" id="rHtml" ${rules.allow_html !== false ? "checked" : ""}><span>支持富文本</span></label>
          </div>
          <div class="field mt12">
            <label>平台写作风格提示（会写入大模型提示词）</label>
            <textarea id="rStyle" rows="3" placeholder="例：短段落、口语化、开头 2 句给结论">${esc(rules.style_hint || "")}</textarea>
          </div>
          <details class="mt12">
            <summary class="small" style="cursor:pointer">登录检测（用于判断扫码是否成功，每行一条）</summary>
            <div class="tiny muted mt8">留空则使用通用规则。检测顺序：命中「未登录特征」即判为未登录；再判断「登录成功特征」。</div>
            <div class="grid g3 mt8" style="gap:10px">
              <div class="field"><label>登录成功后 URL 含</label>
                <textarea id="lcSuccessUrl" rows="3" placeholder="例：token=">${esc(((rules.login_check || {}).success_url_contains || []).join("\n"))}</textarea></div>
              <div class="field"><label>未登录 URL 含</label>
                <textarea id="lcFailUrl" rows="3" placeholder="例：/login">${esc(((rules.login_check || {}).fail_url_contains || []).join("\n"))}</textarea></div>
              <div class="field"><label>未登录页面元素</label>
                <textarea id="lcFailSel" rows="3" placeholder="例：img.qrcode">${esc(((rules.login_check || {}).fail_selectors || []).join("\n"))}</textarea></div>
            </div>
          </details>
          <details class="mt12">
            <summary class="small" style="cursor:pointer">高级：直接编辑规则 JSON</summary>
            <textarea id="rJson" class="code mt8" rows="6">${esc(JSON.stringify(rules, null, 2))}</textarea>
          </details>
        </div>

        <div data-panel="steps" class="mt12 hidden">
          <div class="notice">${STEP_HELP}</div>
          <div class="row mt12" style="gap:8px">
            <button class="btn btn-sm" id="fillSample">插入通用模板</button>
            <button class="btn btn-sm" id="openLogin">打开登录页</button>
            <span class="tiny muted">步骤按顺序执行，失败会截图并停止（optional 除外）</span>
          </div>
          <textarea id="pSteps" class="code mt8" rows="16">${esc(JSON.stringify(p.steps || [], null, 2))}</textarea>
        </div>`,
      footer: `<button class="btn" id="cancel">取消</button><button class="btn btn-primary" id="save">保存</button>`,
    });

    m.el.querySelectorAll("#ptabs button").forEach((b) => {
      b.onclick = () => {
        m.el.querySelectorAll("#ptabs button").forEach((x) => x.classList.toggle("active", x === b));
        m.el.querySelectorAll("[data-panel]").forEach((pn) => {
          pn.classList.toggle("hidden", pn.dataset.panel !== b.dataset.tab);
        });
      };
    });
    m.el.querySelector("#fillSample").onclick = () => {
      m.el.querySelector("#pSteps").value = JSON.stringify(SAMPLE_STEPS, null, 2);
    };
    m.el.querySelector("#openLogin").onclick = () => {
      const url = m.el.querySelector("#pLogin").value.trim();
      if (!url) { toast("请先填写登录页地址", "warn"); return; }
      window.open(url, "_blank");
    };
    m.el.querySelector("#cancel").onclick = m.close;

    m.el.querySelector("#save").onclick = async () => {
      const name = m.el.querySelector("#pName").value.trim();
      if (!name) { toast("请填写平台名称", "warn"); return; }

      let steps;
      try {
        steps = JSON.parse(m.el.querySelector("#pSteps").value || "[]");
        if (!Array.isArray(steps)) throw new Error("步骤必须是数组");
      } catch (e) {
        toast(`发布步骤 JSON 格式错误：${e.message}`, "error", 5000);
        return;
      }

      let newRules = { ...rules };
      const jsonText = m.el.querySelector("#rJson").value.trim();
      if (jsonText) {
        try {
          newRules = { ...newRules, ...JSON.parse(jsonText) };
        } catch (e) {
          toast("规则 JSON 格式错误，请检查", "error");
          return;
        }
      }
      m.el.querySelectorAll("[data-rule]").forEach((inp) => {
        const v = inp.value === "" ? 0 : Number(inp.value);
        newRules[inp.dataset.rule] = v;
      });
      newRules.strip_external_links = m.el.querySelector("#rStrip").checked;
      newRules.allow_html = m.el.querySelector("#rHtml").checked;
      newRules.style_hint = m.el.querySelector("#rStyle").value.trim();

      // 登录检测：专用输入框优先于规则 JSON
      const lines = (sel) => (m.el.querySelector(sel).value || "")
        .split("\n").map((s) => s.trim()).filter(Boolean);
      const lc = {
        success_url_contains: lines("#lcSuccessUrl"),
        success_selectors: (rules.login_check || {}).success_selectors || [],
        fail_url_contains: lines("#lcFailUrl"),
        fail_selectors: lines("#lcFailSel"),
      };
      if (lc.success_url_contains.length || lc.fail_url_contains.length || lc.fail_selectors.length) {
        newRules.login_check = lc;
      } else {
        delete newRules.login_check;
      }

      const payload = {
        name,
        category: m.el.querySelector("#pCat").value.trim() || "图文",
        icon: m.el.querySelector("#pIcon").value.trim(),
        color: m.el.querySelector("#pColor").value,
        login_url: m.el.querySelector("#pLogin").value.trim(),
        editor_url: m.el.querySelector("#pEditor").value.trim(),
        notes: m.el.querySelector("#pNotes").value.trim(),
        rules: newRules,
        steps,
        enabled: true,
      };
      try {
        if (isNew) await api.post("/api/platforms", payload);
        else await api.put(`/api/platforms/${p.id}`, payload);
        toast("平台配置已保存", "success");
        m.close();
        await ctx.refreshGlobals();
        draw();
      } catch (e) { toast(e.message, "error"); }
    };
  }

  await draw();
}
