import { useCallback } from "react";
import { useAgent, useCopilotKit } from "@copilotkit/react-core/v2";
import { aguiEventToStreamEvents, CONNECTION_ERROR_MESSAGE } from "../utils/aguiStream";
import { COPILOT_AGENT_ID } from "./config";
import { sessionToThreadId } from "./threadId";

const NOT_READY_MESSAGE = "Đang kết nối tới máy chủ, em thử lại sau giây lát nhé.";

/**
 * Point the agent at a conversation's thread. The backend keeps the conversation memory
 * itself (keyed by the session id), so a new thread starts with an empty client-side list.
 */
function bindThread(agent, threadId) {
  if (agent.threadId === threadId) return;
  agent.threadId = threadId;
  agent.setMessages([]);
}

/**
 * Chat transport backed by CopilotKit: same contract as `streamChatNdjson`
 * ({ text, sessionId, onEvents }), but runs go through the CopilotKit runtime.
 */
export default function useCopilotTransport() {
  const { agent, isReady } = useAgent({ agentId: COPILOT_AGENT_ID });
  const { copilotkit } = useCopilotKit();

  return useCallback(
    async ({ text, sessionId, onEvents, signal }) => {
      if (!isReady) {
        onEvents([{ type: "error", message: NOT_READY_MESSAGE }]);
        return;
      }

      bindThread(agent, await sessionToThreadId(sessionId));
      agent.addMessage({ id: crypto.randomUUID(), role: "user", content: text });

      let reportedError = false;
      const reportError = (message) => {
        if (reportedError) return;
        reportedError = true;
        onEvents([{ type: "error", message }]);
      };

      const subscription = agent.subscribe({
        onEvent: ({ event }) => {
          if (signal?.aborted) return; // stopped by the user: ignore late events
          const events = aguiEventToStreamEvents(event);
          const errorEvent = events.find((e) => e.type === "error");
          if (errorEvent) {
            reportError(errorEvent.message);
            return;
          }
          if (events.length > 0) onEvents(events);
        },
        onRunFailed: () => {
          if (!signal?.aborted) reportError(CONNECTION_ERROR_MESSAGE);
        },
      });
      const stop = () => copilotkit.stopAgent({ agent });
      signal?.addEventListener("abort", stop, { once: true });

      try {
        // The backend reads session_id for its memory; the thread id is only for CopilotKit.
        await copilotkit.runAgent({ agent, forwardedProps: { session_id: sessionId } });
      } catch (err) {
        if (!signal?.aborted) {
          console.error("CopilotKit run failed:", err);
          reportError(CONNECTION_ERROR_MESSAGE);
        }
      } finally {
        signal?.removeEventListener("abort", stop);
        subscription.unsubscribe();
      }
    },
    [agent, isReady, copilotkit]
  );
}
