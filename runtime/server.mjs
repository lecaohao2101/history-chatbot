// CopilotKit runtime for the History tutor.
//
//   Browser (CopilotKit) ──► this runtime (/api/copilotkit) ──► FastAPI AG-UI endpoint (AGENT_URL)
//                                   │
//                                   └──► CopilotKit Intelligence (threads + analytics), only when
//                                        CPK_INTELLIGENCE_API_KEY is set; otherwise runs stay in memory.
//
// The runtime never calls an LLM itself: all model calls happen in the FastAPI backend (Gemini).
// The browser's Authorization header is forwarded to the backend, which does its own JWT check.
import { createServer } from "node:http";
import { HttpAgent } from "@ag-ui/client";
import { CopilotKitIntelligence, CopilotRuntime, InMemoryAgentRunner } from "@copilotkit/runtime/v2";
import { createCopilotNodeListener } from "@copilotkit/runtime/v2/node";
import { jwtVerify } from "jose";

const env = process.env;

export const AGENT_ID = "history_tutor";
const BASE_PATH = "/api/copilotkit";
const PORT = Number(env.PORT || 8200);
// 127.0.0.1, not localhost: on Windows "localhost" tries IPv6 (::1) first and uvicorn listens on
// IPv4 only, which costs ~2s per request before falling back.
const AGENT_URL = env.AGENT_URL || "http://127.0.0.1:8000/agui";
const JWT_SECRET = env.JWT_SECRET_KEY ? new TextEncoder().encode(env.JWT_SECRET_KEY) : null;
const CORS_ORIGINS = (env.CORS_ALLOW_ORIGINS || "")
  .split(",")
  .map((origin) => origin.trim())
  .filter(Boolean);
const ANONYMOUS_ID = /^[A-Za-z0-9_-]{8,64}$/;

/**
 * Resolve the user that owns the request's threads.
 * Only opaque ids are sent to Intelligence (no email or real name) to minimize personal data.
 */
export async function identifyUser(request) {
  const header = request.headers.get("authorization") || "";
  const token = header.startsWith("Bearer ") ? header.slice("Bearer ".length).trim() : "";
  if (token && JWT_SECRET) {
    try {
      const { payload } = await jwtVerify(token, JWT_SECRET, { algorithms: ["HS256"] });
      if (typeof payload.sub === "string" && payload.sub) {
        return { id: `user:${payload.sub}`, name: "Học sinh" };
      }
    } catch {
      // Invalid or expired token: fall through to anonymous.
    }
  }
  // Anonymous visitors get a random per-browser id from the frontend (x-anonymous-id).
  const anonymousId = request.headers.get("x-anonymous-id") || "";
  return ANONYMOUS_ID.test(anonymousId)
    ? { id: `anon:${anonymousId}`, name: "Khách" }
    : { id: "anon:shared", name: "Khách" };
}

function buildIntelligence() {
  return new CopilotKitIntelligence({
    apiKey: env.CPK_INTELLIGENCE_API_KEY,
    ...(env.INTELLIGENCE_API_URL ? { apiUrl: env.INTELLIGENCE_API_URL } : {}),
    ...(env.INTELLIGENCE_GATEWAY_WS_URL ? { wsUrl: env.INTELLIGENCE_GATEWAY_WS_URL } : {}),
  });
}

export function buildRuntime() {
  const agents = { [AGENT_ID]: new HttpAgent({ url: AGENT_URL }) };
  if (env.CPK_INTELLIGENCE_API_KEY) {
    return new CopilotRuntime({ agents, intelligence: buildIntelligence(), identifyUser });
  }
  return new CopilotRuntime({ agents, runner: new InMemoryAgentRunner(), identifyUser });
}

function main() {
  if (!JWT_SECRET) {
    console.warn("[runtime] JWT_SECRET_KEY is not set: every request is treated as anonymous.");
  }
  const listener = createCopilotNodeListener({
    runtime: buildRuntime(),
    basePath: BASE_PATH,
    cors: CORS_ORIGINS.length > 0 ? { origin: CORS_ORIGINS } : true,
  });

  const server = createServer((req, res) => {
    if (req.url === "/health") {
      res.writeHead(200, { "Content-Type": "text/plain" }).end("ok");
      return;
    }
    listener(req, res);
  }).listen(PORT, () => {
    const mode = env.CPK_INTELLIGENCE_API_KEY ? "Intelligence" : "in-memory (no CPK_INTELLIGENCE_API_KEY)";
    console.log(`[runtime] listening on :${PORT}${BASE_PATH} → ${AGENT_URL} [${mode}]`);
  });

  // `docker stop` sends SIGTERM: stop taking new connections and let running streams finish (up to 8s) instead of being
  // killed after 10s with a half-written answer.
  for (const signal of ["SIGTERM", "SIGINT"]) {
    process.once(signal, () => {
      console.log(`[runtime] ${signal} received, draining…`);
      server.close(() => process.exit(0));
      setTimeout(() => process.exit(0), 8000).unref();
    });
  }
}

if (process.argv[1]?.endsWith("server.mjs")) {
  main();
}
