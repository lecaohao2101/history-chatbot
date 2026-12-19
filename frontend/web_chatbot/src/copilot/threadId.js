// CopilotKit Intelligence only accepts UUID thread ids, while the app's session ids look like
// "session_<timestamp>_<random>" (and old ones are stored that way in Mongo). Each session id
// is mapped to a stable UUID: the same session always lands in the same Intelligence thread.
// The real session id is sent separately (forwardedProps.session_id) for the backend memory.

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function isUuid(value) {
  return typeof value === "string" && UUID_RE.test(value);
}

/** Stable UUID (v4 layout) derived from SHA-256 of the session id; UUIDs pass through unchanged. */
export async function sessionToThreadId(sessionId) {
  if (isUuid(sessionId)) return sessionId.toLowerCase();
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(String(sessionId)));
  const bytes = new Uint8Array(digest).slice(0, 16);
  bytes[6] = (bytes[6] & 0x0f) | 0x40; // version 4
  bytes[8] = (bytes[8] & 0x3f) | 0x80; // RFC 4122 variant
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
