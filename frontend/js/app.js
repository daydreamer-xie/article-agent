import { api } from "./api.js";
import { esc, toast, STAGE_LABEL } from "./ui.js";

export const store = {
  platforms: [],
  accounts: [],
  settings: {},
  metrics: {},
  system: {},
  ready: false,
};

const ROUTES = {
  dashboard: { title: "工作台", sub: "内容生产、审核与发布总览", mod: () => import("./views/dashboard.js") },
  compose: { title: "写文章", sub: "输入素材，自动整合语义并适配各平台格式", mod: () => import("./views/compose.js") },
  drafts: { title: "草稿与审核", sub: "逐篇复核、修改留痕、一键发布", mod: () => import("./views/drafts.js") },
  reviews: { title: "审核记录", sub: "人工与大模型审核轨迹、审核阶段演进", mod: () => import("./views/reviews.js") },
  publish: { title: "发布中心", sub: "批量发布、执行状态与失败排查", mod: () => import("./views/publish.js") },
  accounts: { title: "账号管理", sub: "多平台多账号，独立登录态", mod: () => import("./views/accounts.js") },
  platforms: { title: "平台管理", sub: "格式规则与发布步骤可自主扩展", mod: () => import("./views/platforms.js") },
  settings: { title: "设置", sub: "大模型、审核策略与发布参数", mod: () => import("./views/settings.js") },
};

const viewEl = document.getElementById("view");
const titleEl = document.getElementById("pageTitle");
const subEl = document.getElementById("pageSubtitle");
const actionsEl = document.getElementById("topbarActions");
const stageChip = document.getElementById("stageChip");

export function navigate(route) {
  location.hash = `#/${route}`;
}

export function setActions(html = "") {
  actionsEl.innerHTML = html;
  return actionsEl;
}

export async function refreshGlobals() {
  const [plats, accs, settings, metrics, sys] = await Promise.all([
    api.get("/api/platforms"),
    api.get("/api/accounts"),
    api.get("/api/settings"),
    api.get("/api/metrics"),
    api.get("/api/system/info"),
  ]);
  store.platforms = plats.items || [];
  store.accounts = accs.items || [];
  store.settings = settings || {};
  store.metrics = metrics || {};
  store.system = sys || {};
  store.ready = true;
  const stage = store.metrics.stage || "human";
  stageChip.className = `stage-chip ${stage}`;
  stageChip.textContent = `${STAGE_LABEL[stage] || stage} · 修改率 ${store.metrics.edit_rate_pct ?? 0}%`;
}

let currentRoute = "";

async function render() {
  const route = (location.hash.replace(/^#\/?/, "").split("?")[0]) || "dashboard";
  const conf = ROUTES[route] || ROUTES.dashboard;
  currentRoute = route;
  titleEl.textContent = conf.title;
  subEl.textContent = conf.sub;
  actionsEl.innerHTML = "";
  document.querySelectorAll("#nav a").forEach((a) => {
    a.classList.toggle("active", a.dataset.route === route);
  });

  viewEl.innerHTML = `<div class="loading">加载中…</div>`;
  try {
    const mod = await conf.mod();
    viewEl.innerHTML = "";
    await mod.render(viewEl, {
      setActions,
      refreshGlobals,
      navigate,
      route,
      store,
      reload: () => render(),
    });
  } catch (e) {
    console.error(e);
    viewEl.innerHTML = `<div class="card"><div class="card-body">
      <div class="notice danger">页面加载失败：${esc(e.message)}</div>
      <button class="btn mt12" onclick="location.reload()">重新加载</button>
    </div></div>`;
  }
}

window.addEventListener("hashchange", render);
window.addEventListener("error", (e) => {
  if (e.message) console.error("[ui]", e.message);
});

(async function boot() {
  try {
    await refreshGlobals();
  } catch (e) {
    toast("初始化失败：" + e.message, "error", 6000);
  }
  if (!location.hash) {
    location.hash = "#/dashboard";   // 由 hashchange 触发首次渲染
  } else {
    await render();
  }
  // 每 60 秒刷新一次阶段指标，保证侧栏状态与实际一致
  setInterval(() => refreshGlobals().catch(() => {}), 60000);
})();

window.__app = { store, refreshGlobals, navigate, render, currentRoute: () => currentRoute };
