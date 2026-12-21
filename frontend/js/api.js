const JSON_HEADERS = { "Content-Type": "application/json" };

async function request(path, { method = "GET", body, isForm = false } = {}) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    if (isForm) {
      opts.body = body;
    } else {
      opts.headers = JSON_HEADERS;
      opts.body = JSON.stringify(body);
    }
  }
  const res = await fetch(path, opts);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
  if (!res.ok) {
    const msg = (data && (data.detail || data.message)) || `请求失败（${res.status}）`;
    const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

export const api = {
  get: (p) => request(p),
  post: (p, b) => request(p, { method: "POST", body: b ?? {} }),
  put: (p, b) => request(p, { method: "PUT", body: b ?? {} }),
  del: (p) => request(p, { method: "DELETE" }),
  upload: async (files) => {
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    return request("/api/upload", { method: "POST", body: fd, isForm: true });
  },
};
