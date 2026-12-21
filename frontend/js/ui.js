export const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

export const fmtDate = (s) => {
  if (!s) return "—";
  return String(s).replace(/^\d{4}-/, "").slice(0, 14);
};

export const STATUS_MAP = {
  pending_review: ["待审核", "badge-warn"],
  reviewing: ["大模型审核中", "badge-primary"],
  pending_human: ["待人工确认", "badge-warn"],
  approved: ["已通过", "badge-info"],
  rejected: ["已驳回", "badge-danger"],
  publishing: ["发布中", "badge-primary"],
  published: ["已发布", "badge-success"],
  unverified: ["待确认发布结果", "badge-warn"],
  failed: ["发布失败", "badge-danger"],
};

export const statusBadge = (status, label) => {
  const [text, cls] = STATUS_MAP[status] || [label || status, ""];
  return `<span class="badge ${cls}">${esc(label || text)}</span>`;
};

export const STAGE_LABEL = { human: "阶段一 · 人工审核", hybrid: "阶段二 · 混合审核", auto: "阶段三 · 大模型审核" };

export function toast(message, type = "info", ms = 3200) {
  const root = document.getElementById("toastRoot");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.innerHTML = `<span>${type === "success" ? "✓" : type === "error" ? "✕" : type === "warn" ? "!" : "i"}</span><span>${esc(message)}</span>`;
  root.appendChild(el);
  setTimeout(() => {
    el.style.transition = "opacity .25s, transform .25s";
    el.style.opacity = "0";
    el.style.transform = "translateX(12px)";
    setTimeout(() => el.remove(), 260);
  }, ms);
}

export function modal({ title = "", body = "", footer = "", size = "", onClose } = {}) {
  const root = document.getElementById("modalRoot");
  const overlay = document.createElement("div");
  overlay.className = "overlay";
  overlay.innerHTML = `
    <div class="modal ${size}">
      <div class="modal-head">
        <h3>${esc(title)}</h3>
        <button class="modal-close" aria-label="关闭">×</button>
      </div>
      <div class="modal-body">${body}</div>
      ${footer ? `<div class="modal-foot">${footer}</div>` : ""}
    </div>`;
  root.appendChild(overlay);
  const close = () => {
    overlay.remove();
    document.removeEventListener("keydown", onKey);
    onClose && onClose();
  };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  overlay.querySelector(".modal-close").onclick = close;
  overlay.addEventListener("mousedown", (e) => { if (e.target === overlay) close(); });
  document.addEventListener("keydown", onKey);
  return { el: overlay, body: overlay.querySelector(".modal-body"), close };
}

export function confirmDialog(title, message, { danger = false, okText = "确定" } = {}) {
  return new Promise((resolve) => {
    const m = modal({
      title,
      body: `<p class="small" style="color:var(--text-2);line-height:1.7">${message}</p>`,
      footer: `<button class="btn" data-x="no">取消</button>
               <button class="btn ${danger ? "btn-danger" : "btn-primary"}" data-x="yes">${esc(okText)}</button>`,
      onClose: () => resolve(false),
    });
    m.el.querySelector('[data-x="no"]').onclick = () => { m.close(); resolve(false); };
    m.el.querySelector('[data-x="yes"]').onclick = () => { m.el.remove(); resolve(true); };
  });
}

export function renderDiff(ops, max = 60) {
  if (!ops || !ops.length) return `<span class="muted small">无文本变化</span>`;
  const parts = [];
  for (const op of ops.slice(0, max)) {
    if (op.t === "=") {
      const t = String(op.text || "");
      parts.push(`<span>${esc(t.length > 120 ? t.slice(0, 120) + "…" : t)}</span>`);
    } else if (op.t === "+") {
      parts.push(`<span class="ins">${esc(op.text)}</span>`);
    } else if (op.t === "-") {
      parts.push(`<span class="del">${esc(op.text)}</span>`);
    }
  }
  return `<div class="diff">${parts.join("")}</div>`;
}

export const debounce = (fn, ms = 300) => {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
};

export const emptyState = (text, sub = "") =>
  `<div class="empty"><div class="big">◌</div><div>${esc(text)}</div>${sub ? `<div class="small mt8">${esc(sub)}</div>` : ""}</div>`;

export const loading = () => `<div class="loading">加载中…</div>`;
