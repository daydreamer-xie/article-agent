import { api } from "../api.js";
import { esc, toast } from "../ui.js";

export async function render(root, ctx) {
  const platforms = ctx.store.platforms.filter((p) => p.enabled);
  const accounts = ctx.store.accounts;
  const llmOn = !!ctx.store.settings.llm_configured;
  const selected = new Set(
    platforms.filter((p) => (p.accounts || []).length > 0).map((p) => p.id)
  );
  // 账号选择必须跨重绘保留：全选/清空会重建目标列表，否则已选账号会被重置为「不绑定」
  const accChoice = new Map();
  let images = [];

  ctx.setActions(`<a class="btn" href="#/settings">模型设置</a>`);

  root.innerHTML = `
    <div class="compose">
      <div class="grid" style="gap:16px">
        <div class="card">
          <div class="card-head">
            <h3>素材输入</h3>
            <span class="tiny muted">支持纯文本、Markdown；图片单独上传，发布时自动插入</span>
          </div>
          <div class="card-body grid" style="gap:14px">
            <div class="field">
              <label>拟用标题（可留空，由系统根据内容生成）</label>
              <input type="text" id="fTitle" placeholder="例：中小团队如何用自动化把内容分发效率提升 3 倍">
            </div>
            <div class="field">
              <label>正文素材 <span class="muted">（口述稿、要点、草稿均可，系统会做语义整合）</span></label>
              <textarea id="fText" rows="14" placeholder="把想法、要点、素材直接贴进来。例如：
- 我们团队每周产出 5 篇内容，人工分发到 6 个平台要 4 小时
- 主要耗时在格式调整和登录切换
- 用了统一工作台后压缩到 40 分钟
- 关键做法：一次写作 + 平台规则适配 + 审核留痕"></textarea>
              <div class="row spread">
                <span class="hint">建议 300 字以上，信息越具体，成稿质量越高。</span>
                <span class="hint" id="charCount">0 字</span>
              </div>
            </div>

            <div class="field">
              <label>配图</label>
              <div class="dropzone" id="dropzone">
                点击选择图片，或将图片拖拽到此处<br>
                <span class="tiny">支持 jpg / png / gif / webp，单张 ≤ 15MB</span>
              </div>
              <input type="file" id="fileInput" accept="image/*" multiple class="hidden">
              <div class="thumbs" id="thumbs"></div>
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-body row spread wrap" style="gap:12px">
            <label class="switch">
              <input type="checkbox" id="useLlm" ${llmOn ? "checked" : ""} ${llmOn ? "" : "disabled"}>
              <span>使用大模型做语义整合与平台改写</span>
            </label>
            <span class="tiny muted">
              ${llmOn ? `模型：${esc(ctx.store.settings.llm_model || "已配置")} · 每个平台 1 次调用` : "未配置大模型，将按原文结构与平台规则生成"}
            </span>
          </div>
        </div>
      </div>

      <div class="grid" style="gap:16px">
        <div class="card">
          <div class="card-head">
            <h3>发布目标</h3>
            <div class="row" style="gap:6px">
              <button class="btn btn-sm" id="selAll">全选</button>
              <button class="btn btn-sm" id="selNone">清空</button>
            </div>
          </div>
          <div class="card-body" id="targets"></div>
        </div>

        <div class="card">
          <div class="card-body">
            <button class="btn btn-primary btn-lg btn-block" id="genBtn">生成各平台草稿</button>
            <div class="hint mt8" id="genHint">
              将按所选平台分别生成草稿，进入审核流程后才会发布。
            </div>
          </div>
        </div>

        <div id="results"></div>
      </div>
    </div>`;

  const fText = root.querySelector("#fText");
  const charCount = root.querySelector("#charCount");
  fText.addEventListener("input", () => {
    charCount.textContent = `${fText.value.replace(/\s/g, "").length} 字`;
  });

  function renderTargets() {
    const box = root.querySelector("#targets");
    if (!platforms.length) {
      box.innerHTML = `<div class="muted small">暂无可用平台，请先在「平台管理」中启用或新增。</div>`;
      return;
    }
    // 重建前先把当前下拉的取值记下来
    box.querySelectorAll("[data-acc]").forEach((s) => accChoice.set(Number(s.dataset.acc), s.value));

    box.innerHTML = platforms.map((p) => {
      const accs = accounts.filter((a) => a.platform_id === p.id);
      const on = selected.has(p.id);
      // 该平台只有一个账号时默认选中：避免生成出「未绑定账号」的草稿
      if (!accChoice.has(p.id) && accs.length === 1) accChoice.set(p.id, String(accs[0].id));
      const picked = accChoice.get(p.id) || "";
      return `<div class="target-item ${on ? "on" : ""}" data-pid="${p.id}">
        <input type="checkbox" ${on ? "checked" : ""} data-check="${p.id}">
        <div>
          <div class="name">${esc(p.name)}</div>
          <div class="tiny muted">${accs.length ? `${accs.length} 个账号` : "未添加账号"} · 标题上限 ${p.rules?.title_max || "—"} 字</div>
        </div>
        <select data-acc="${p.id}" ${accs.length ? "" : "disabled"}>
          <option value="">不绑定账号</option>
          ${accs.map((a) => `<option value="${a.id}" ${String(a.id) === picked ? "selected" : ""}>${esc(a.name)}${a.status === "online" ? "（在线）" : ""}</option>`).join("")}
        </select>
      </div>`;
    }).join("");

    box.querySelectorAll("[data-check]").forEach((cb) => {
      cb.addEventListener("change", () => {
        const pid = Number(cb.dataset.check);
        if (cb.checked) selected.add(pid); else selected.delete(pid);
        cb.closest(".target-item").classList.toggle("on", cb.checked);
      });
    });
    box.querySelectorAll("[data-acc]").forEach((sel) => {
      sel.addEventListener("click", (e) => e.stopPropagation());
      sel.addEventListener("change", () => accChoice.set(Number(sel.dataset.acc), sel.value));
    });
  }
  renderTargets();

  root.querySelector("#selAll").onclick = () => { platforms.forEach((p) => selected.add(p.id)); renderTargets(); };
  root.querySelector("#selNone").onclick = () => { selected.clear(); renderTargets(); };

  // 图片上传
  const dz = root.querySelector("#dropzone");
  const fi = root.querySelector("#fileInput");
  const thumbs = root.querySelector("#thumbs");

  function renderThumbs() {
    thumbs.innerHTML = images.map((img, i) => `
      <div class="thumb">
        <img src="${esc(img.url)}" alt="${esc(img.name)}">
        <button data-rm="${i}" title="移除">×</button>
      </div>`).join("");
    thumbs.querySelectorAll("[data-rm]").forEach((b) => {
      b.onclick = () => { images.splice(Number(b.dataset.rm), 1); renderThumbs(); };
    });
  }

  async function doUpload(files) {
    if (!files || !files.length) return;
    try {
      toast("正在上传图片…", "info", 1200);
      const res = await api.upload(Array.from(files));
      images = images.concat(res.items || []);
      renderThumbs();
      toast(`已上传 ${res.items.length} 张图片`, "success");
    } catch (e) {
      toast(e.message, "error");
    }
  }

  dz.onclick = () => fi.click();
  fi.onchange = () => doUpload(fi.files);
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("drag"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("drag");
    doUpload(e.dataTransfer.files);
  });

  // 生成
  root.querySelector("#genBtn").onclick = async () => {
    const raw_text = fText.value.trim();
    if (!raw_text) { toast("请先输入正文素材", "warn"); fText.focus(); return; }
    if (!selected.size) { toast("请至少选择一个目标平台", "warn"); return; }

    const targets = [...selected].map((pid) => {
      const sel = root.querySelector(`[data-acc="${pid}"]`);
      return { platform_id: pid, account_id: sel && sel.value ? Number(sel.value) : null };
    });
    const unbound = targets.filter((t) => !t.account_id);
    if (unbound.length) {
      const names = unbound.map((t) => platforms.find((p) => p.id === t.platform_id)?.name).filter(Boolean);
      toast(`${names.join("、")} 未选择账号，草稿生成后需在审核页绑定才能发布`, "warn", 6000);
    }
    const btn = root.querySelector("#genBtn");
    btn.disabled = true;
    btn.textContent = `正在生成 ${targets.length} 篇草稿…`;
    const results = root.querySelector("#results");
    results.innerHTML = `<div class="card"><div class="card-body muted small">大模型正在逐平台改写，通常需要 10-60 秒，请勿关闭窗口。</div></div>`;

    try {
      const res = await api.post("/api/articles", {
        title: root.querySelector("#fTitle").value.trim(),
        raw_text,
        images,
        targets,
        use_llm: root.querySelector("#useLlm").checked,
      });
      toast(`已生成 ${res.drafts.length} 篇草稿`, "success");
      const autoQueued = res.auto_review?.queued || 0;
      if (autoQueued) {
        toast(`${autoQueued} 篇已自动送大模型审核，稍后刷新审核队列查看结果`, "info", 5200);
      }
      results.innerHTML = `<div class="card">
        <div class="card-head"><h3>生成结果</h3><span class="tiny muted">${
          autoQueued ? `已自动送大模型审核（${autoQueued} 篇）` : "草稿已进入审核队列"
        }</span></div>
        <div class="card-body">
          ${res.drafts.map((d) => {
            const warns = d.warnings || [];
            const errs = warns.filter((w) => w.level === "error");
            return `<div class="draft-result">
              <div class="head">
                <div class="row" style="gap:8px;min-width:0">
                  <span class="platform-chip"><i style="background:${esc(d.platform_color || "#3b5bdb")}"></i>${esc(d.platform_name)}</span>
                  <strong style="font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(d.title)}</strong>
                </div>
                <span class="badge ${errs.length ? "badge-danger" : warns.length ? "badge-warn" : "badge-success"}">
                  ${errs.length ? `${errs.length} 项需修正` : warns.length ? `${warns.length} 条提示` : "格式合规"}
                </span>
              </div>
              <div class="body-preview">${esc((d.body_md || "").slice(0, 260))}${(d.body_md || "").length > 260 ? "…" : ""}</div>
              ${warns.length ? `<div class="warn-list">${warns.slice(0, 4).map((w) => `
                <div class="warn-item ${w.level}">${esc(w.message)}</div>`).join("")}</div>` : ""}
              <div class="row mt8" style="justify-content:flex-end">
                <a class="btn btn-sm btn-primary" href="#/drafts?id=${d.id}">打开并审核</a>
              </div>
            </div>`;
          }).join("")}
          <div class="row mt12" style="justify-content:flex-end">
            <a class="btn" href="#/drafts?status=pending_review">前往审核队列</a>
          </div>
        </div>
      </div>`;
      fText.value = "";
      charCount.textContent = "0 字";
      images = [];
      renderThumbs();
    } catch (e) {
      results.innerHTML = `<div class="notice danger">${esc(e.message)}</div>`;
      toast(e.message, "error", 5000);
    } finally {
      btn.disabled = false;
      btn.textContent = "生成各平台草稿";
    }
  };
}
