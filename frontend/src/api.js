// Tiny fetch wrapper. All requests go to /api (proxied to the backend by Vite)
// and include credentials so the session cookie is sent.

async function handle(res) {
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    let apiDetail = null;
    try {
      const body = await res.json();
      apiDetail = body.detail;
      if (typeof apiDetail === "string") {
        detail = apiDetail;
      } else if (apiDetail && typeof apiDetail === "object") {
        detail = apiDetail.message || apiDetail.error || JSON.stringify(apiDetail);
      }
    } catch (_) {
      /* ignore */
    }
    const err = new Error(detail);
    err.status = res.status;
    err.detail = apiDetail;
    throw err;
  }
  return res.json();
}

export const api = {
  status: () => fetch("/api/auth/status", { credentials: "include" }).then(handle),

  login: () =>
    fetch("/api/auth/login", { credentials: "include" }).then(handle),

  logout: () =>
    fetch("/api/auth/logout", { method: "POST", credentials: "include" }).then(handle),

  adAccounts: () =>
    fetch("/api/ad-accounts", { credentials: "include" }).then(handle),

  pages: () => fetch("/api/pages", { credentials: "include" }).then(handle),

  uploads: () => fetch("/api/uploads", { credentials: "include" }).then(handle),

  uploadCampaign: (payload) =>
    fetch("/api/upload-campaign", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }).then(handle),

  // ---- calendar setup ----
  listSetups: () => fetch("/api/accounts/setup", { credentials: "include" }).then(handle),

  getSetup: (adAccountId) =>
    fetch(`/api/accounts/setup/${encodeURIComponent(adAccountId)}`, {
      credentials: "include",
    }).then(handle),

  startSetup: ({ ad_account_id, page_id, year }) =>
    fetch("/api/accounts/setup", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ad_account_id, page_id, year: year || null }),
    }).then(handle),

  previewRoute: ({ ad_account_id, date }) => {
    const q = new URLSearchParams({ ad_account_id, date }).toString();
    return fetch(`/api/upload-campaign/preview?${q}`, {
      credentials: "include",
    }).then(handle);
  },
  
  startBulkUpload: (adAccountId, payload) =>
    fetch(`/api/upload-campaign/bulk?ad_account_id=${encodeURIComponent(adAccountId)}`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }).then(handle),

  getBulkStatus: (batchId) =>
    fetch(`/api/upload-campaign/bulk/${encodeURIComponent(batchId)}`, {
      credentials: "include",
    }).then(handle),
};
