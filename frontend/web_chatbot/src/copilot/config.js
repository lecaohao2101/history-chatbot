// CopilotKit settings. CopilotKit is enabled only when VITE_COPILOT_RUNTIME_URL is set;
// otherwise the chat keeps using the legacy NDJSON endpoint (POST /chat).
import { getAccessToken } from "../utils/auth";

export const COPILOT_RUNTIME_URL = import.meta.env.VITE_COPILOT_RUNTIME_URL || "";
export const COPILOT_ENABLED = Boolean(COPILOT_RUNTIME_URL);

// Must match AGENT_ID in runtime/server.mjs.
export const COPILOT_AGENT_ID = "history_tutor";

const ANONYMOUS_ID_KEY = "copilot_anonymous_id";

/** Random per-browser id, so anonymous visitors get their own threads in the runtime. */
export function getAnonymousId() {
  let id = localStorage.getItem(ANONYMOUS_ID_KEY);
  if (!id) {
    id = crypto.randomUUID();
    localStorage.setItem(ANONYMOUS_ID_KEY, id);
  }
  return id;
}

/** Headers for every runtime request; read on each request so a fresh login token is used. */
export function copilotHeaders() {
  const headers = { "x-anonymous-id": getAnonymousId() };
  const token = getAccessToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  return headers;
}
