// Convert AG-UI events (from the CopilotKit runtime) into the chat's internal stream events,
// so the existing `applyStreamEvent` reducer renders both transports the same way.
//
// Backend mapping (backend/app/orchestrator/agui.py):
//   TEXT_MESSAGE_CONTENT → {type: "text"}     CUSTOM "status" → {type: "status"}
//   CUSTOM "quiz"        → {type: "quiz"}     CUSTOM "image"  → {type: "image"}
//   RUN_ERROR            → {type: "error"}
//   TOOL_CALL_START / TOOL_CALL_ARGS / TOOL_CALL_RESULT → {type: "tool_call" | "tool_args" | "tool_result"}
//   STEP_STARTED / STEP_FINISHED → {type: "step_start" | "step_end", name}  (name: "qa_agent" or "qa_agent/qa_tools")
//   (the backend only sends scalar args and a short summary; see backend agent_loop.public_tool_*)

export const CONNECTION_ERROR_MESSAGE = "Lỗi kết nối server";

// RUN_ERROR codes emitted by backend/app/orchestrator/agui.py.
const BACKEND_ERROR_CODES = new Set(["bad_request", "agent_error", "internal_error"]);

export function aguiEventToStreamEvents(event) {
  switch (event?.type) {
    case "TEXT_MESSAGE_CONTENT":
      return event.delta ? [{ type: "text", content: event.delta }] : [];

    case "CUSTOM":
      return customEvent(event.name, event.value);

    case "STEP_STARTED":
      return event.stepName ? [{ type: "step_start", name: event.stepName }] : [];

    case "STEP_FINISHED":
      return event.stepName ? [{ type: "step_end", name: event.stepName }] : [];

    case "TOOL_CALL_START":
      return event.toolCallId ? [{ type: "tool_call", id: event.toolCallId, name: event.toolCallName }] : [];

    case "TOOL_CALL_ARGS":
      return event.toolCallId ? [{ type: "tool_args", id: event.toolCallId, delta: event.delta ?? "" }] : [];

    case "TOOL_CALL_RESULT":
      return event.toolCallId ? [{ type: "tool_result", id: event.toolCallId, content: event.content ?? "" }] : [];

    case "RUN_ERROR":
      // Only messages written by our backend are shown; runtime/network errors
      // (e.g. "fetch failed") get a friendly generic message instead.
      return [
        {
          type: "error",
          message: (BACKEND_ERROR_CODES.has(event.code) && event.message) || CONNECTION_ERROR_MESSAGE,
        },
      ];

    default:
      return [];
  }
}

function customEvent(name, value) {
  switch (name) {
    case "status":
      return [{ type: "status", message: typeof value === "string" ? value : "" }];

    case "meta":
      return value?.trace_id ? [{ type: "meta", trace_id: value.trace_id }] : [];

    case "quiz":
      return [
        {
          type: "quiz",
          questions: value?.questions ?? [],
          requested: value?.requested ?? null,
          notice: value?.notice ?? null,
        },
      ];

    case "image":
      return value?.data ? [{ type: "image", mime_type: value.mime_type, data: value.data }] : [];

    default:
      return [];
  }
}
