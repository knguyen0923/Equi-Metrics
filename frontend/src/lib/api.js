// Thin fetch wrapper around the FastAPI backend. Every other file talks to
// the API through the `api` object at the bottom instead of calling fetch
// directly, so auth headers, error handling, and the base URL only live here.

// Falls back to localhost so `npm run dev` works without a .env file;
// production deployments set VITE_API_URL (see frontend/.env.example).
const API_URL = import.meta.env.VITE_API_URL || "http://localhost:8000";
const TOKEN_KEY = "equi_metrics_token";

export function getToken() {
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token) {
  localStorage.setItem(TOKEN_KEY, token);
}

export function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
}

// Errors thrown by request() carry the HTTP status (undefined when the
// server was never reached), so callers can tell "not logged in" from "the
// server is waking up".
function apiError(message, status) {
  const err = new Error(message);
  err.status = status;
  return err;
}

// FastAPI's own errors have a string `detail`; its 422 validation errors
// have a list of {loc, msg}; slowapi's 429s use `error`.
function errorMessage(data, fallback) {
  if (typeof data?.detail === "string") return data.detail;
  if (Array.isArray(data?.detail) && data.detail.length) {
    return data.detail.map((d) => (d.msg || "").replace(/^Value error, /, "")).filter(Boolean).join(" ") || fallback;
  }
  return data?.error || fallback;
}

// auth: true attaches the JWT (if one exists) as an Authorization header,
// and treats a 401 response as "session expired" — clearing the stored
// token and bouncing to /login instead of leaving the app in a broken state.
// redirectOn401: false skips the bounce (used by the session check on page
// load, which should just show the page logged out).
async function request(path, { method = "GET", body, auth = false, redirectOn401 = true } = {}) {
  // Only requests with a body declare JSON: a GET with a Content-Type
  // header triggers an extra CORS preflight on every call.
  const headers = body ? { "Content-Type": "application/json" } : {};
  if (auth) {
    const token = getToken();
    if (token) headers.Authorization = `Bearer ${token}`;
  }

  let response;
  try {
    response = await fetch(`${API_URL}${path}`, {
      method,
      headers,
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    // fetch itself throws (rather than resolving with a response) when the
    // request never reaches a server at all — backend down, no network,
    // CORS rejection. Without this, the raw browser error ("Failed to
    // fetch") surfaces directly in the UI instead of something a user can
    // actually act on.
    throw apiError("Couldn't reach the server. Check your connection and try again.", undefined);
  }

  if (response.status === 401 && auth && redirectOn401) {
    clearToken();
    window.location.assign("/login?expired=1");
    throw apiError("Session expired", 401);
  }

  if (!response.ok) {
    // Fall back to a generic message if the body isn't JSON (e.g. a 502
    // from the host).
    let detail = "Something went wrong. Please try again.";
    try {
      detail = errorMessage(await response.json(), detail);
    } catch {
      // response had no JSON body
    }
    throw apiError(detail, response.status);
  }

  // 204 No Content responses (reset-password, change-password) have no
  // body to parse.
  if (response.status === 204) return null;
  return response.json();
}

// One method per backend endpoint. Callers (pages/components) import `api`
// and never touch `request`/fetch directly.
export const api = {
  signup: (email, password) => request("/auth/signup", { method: "POST", body: { email, password } }),
  login: (email, password) => request("/auth/login", { method: "POST", body: { email, password } }),
  me: () => request("/auth/me", { auth: true, redirectOn401: false }),
  forgotPassword: (email) => request("/auth/forgot-password", { method: "POST", body: { email } }),
  resetPassword: (token, newPassword) =>
    request("/auth/reset-password", { method: "POST", body: { token, new_password: newPassword } }),
  changePassword: (currentPassword, newPassword) =>
    request("/auth/change-password", {
      method: "POST",
      auth: true,
      body: { current_password: currentPassword, new_password: newPassword },
    }),
  getHistory: ({ skip = 0, limit = 20 } = {}) =>
    request(`/simulations/history?skip=${skip}&limit=${limit}`, { auth: true }),
  getHistoryDetail: (id) => request(`/simulations/history/${id}`, { auth: true }),
  getStats: () => request("/simulations/stats"),
  // Custom race builder: real horses + the race-context categories the
  // model actually recognizes (see backend/app/ml/registry.py's predict_custom).
  getRaceContextOptions: () => request("/simulations/race-context-options"),
  // limit=200 (not the old 20): results are sorted alphabetically, so a
  // low cap meant the dropdown only ever showed the earliest few matches
  // by name — never scrolling any further into the alphabet no matter how
  // many horses actually matched the search term.
  searchHorses: (search = "") => request(`/simulations/horses?search=${encodeURIComponent(search)}&limit=200`),
  // Backs the "Random Horse"/"Random Strong Horse" quick-fill buttons —
  // raceClass is omitted entirely (not sent as an empty param) for the
  // random-only case, since the backend treats a present-but-blank
  // race_class differently from an absent one.
  populateHorses: ({ raceClass, limit = 20 } = {}) => {
    const params = new URLSearchParams({ random: "true", limit: String(limit) });
    if (raceClass) params.set("race_class", raceClass);
    return request(`/simulations/horses?${params.toString()}`);
  },
  // auth: true here attaches a token if one exists, but the backend allows
  // this call without one too — it just won't be saved to history (the
  // response's `saved` says which).
  runCustomSimulation: (payload) => request("/simulations/custom-run", { method: "POST", auth: true, body: payload }),
  // Race preview (paid tier; off unless the backend sets LLM_ENABLED).
  previewAvailable: () => request("/simulations/preview/available"),
  generatePreview: (payload) => request("/simulations/preview", { method: "POST", auth: true, body: payload }),
  // Both return a Stripe-hosted URL to redirect the browser to — see
  // backend/app/routers/billing.py. No price_id needed while there's only
  // one paid tier; the backend falls back to its configured default.
  createCheckoutSession: () => request("/billing/checkout-session", { method: "POST", auth: true, body: {} }),
  createPortalSession: () => request("/billing/portal-session", { method: "POST", auth: true }),
};
