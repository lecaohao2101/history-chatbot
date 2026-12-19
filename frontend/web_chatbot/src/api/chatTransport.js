// Legacy chat transport: POST /chat, NDJSON response (one JSON event per line).
// Used when CopilotKit is disabled (no VITE_COPILOT_RUNTIME_URL).
import { getAccessToken } from "../utils/auth";
import { createNdjsonParser } from "../utils/chatStream";

/**
 * Stream one chat turn and pass parsed events to `onEvents(events[])`.
 * Throws on HTTP/network errors; the caller shows the error message.
 */
export async function streamChatNdjson({ text, sessionId, onEvents, signal }) {
  const apiURL = import.meta.env.VITE_API_URL;
  const headers = { "Content-Type": "application/json" };
  const body = { message: text };

  const token = getAccessToken();
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
    // Only logged-in users send their session id (pre-existing behavior of /chat).
    if (sessionId) body.session_id = sessionId;
  }

  const res = await fetch(`${apiURL}/chat`, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok || !res.body) throw new Error("Server error");

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  const parser = createNdjsonParser();

  while (true) {
    const { done, value } = await reader.read();
    if (done) {
      onEvents(parser.push(decoder.decode()));
      onEvents(parser.flush());
      break;
    }
    onEvents(parser.push(decoder.decode(value, { stream: true })));
  }
}
