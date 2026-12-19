import { normalizeQuiz } from "./quiz";

export const STOPPED_TEXT = "⏹ Em đã dừng câu trả lời.";

/**
 * Buffered NDJSON parser: a JSON line may be split across two network chunks.
 * push(text) returns the events of complete lines; flush() returns whatever remains.
 */
export function createNdjsonParser() {
  let buffer = "";

  const parseLine = (line) => {
    const trimmed = line.trim();
    if (!trimmed) return null;
    try {
      return JSON.parse(trimmed);
    } catch (err) {
      console.warn("Bỏ qua dòng NDJSON không hợp lệ:", trimmed.slice(0, 80), err);
      return null;
    }
  };

  return {
    push(chunk) {
      buffer += chunk;
      const lines = buffer.split("\n");
      buffer = lines.pop();
      return lines.map(parseLine).filter(Boolean);
    },
    flush() {
      const rest = buffer;
      buffer = "";
      const event = parseLine(rest);
      return event ? [event] : [];
    },
  };
}

function parseJsonObject(raw) {
  try {
    const value = JSON.parse(raw);
    return value && typeof value === "object" ? value : null;
  } catch {
    return null; // still streaming (partial JSON) or not JSON
  }
}

function updateToolCall(message, id, update) {
  const calls = message.toolCalls ?? [];
  if (!calls.some((call) => call.id === id)) return message;
  return { ...message, toolCalls: calls.map((call) => (call.id === id ? update(call) : call)) };
}

/** A failed or stopped run leaves no step "running" forever. */
function closeSteps(message, status, ts) {
  const stepsOpen = message.steps?.some((s) => s.status === "running");
  const callsOpen = message.toolCalls?.some((c) => c.status === "running");
  if (!stepsOpen && !callsOpen) return message;
  return {
    ...message,
    ...(stepsOpen && {
      steps: message.steps.map((s) => (s.status === "running" ? { ...s, status, endedAt: ts ?? null } : s)),
    }),
    ...(callsOpen && {
      toolCalls: message.toolCalls.map((c) => (c.status === "running" ? { ...c, status } : c)),
    }),
  };
}

/**
 * Apply one event to a bot message (pure function, returns a new object).
 * Extra message fields: started (real content has arrived), quiz, quizNotice.
 */
export function applyStreamEvent(message, event) {
  switch (event?.type) {
    case "status":
      // The latest status is always kept (statusText: shown in the activity panel while the run goes on);
      // it only becomes the message text until real content arrives.
      return {
        ...message,
        statusText: event.message ?? "",
        text: message.started ? message.text : (event.message ?? ""),
      };

    // Steps (AG-UI STEP_STARTED / STEP_FINISHED): message.steps = [{name, status, startedAt, endedAt, ms}], one per
    // node the backend graph ran (several can run at once). `ts` is stamped on arrival by the layout.
    case "step_start":
      return event.name
        ? {
            ...message,
            steps: [
              ...(message.steps ?? []),
              { name: event.name, status: "running", startedAt: event.ts ?? null, endedAt: null, ms: null },
            ],
          }
        : message;

    case "step_end": {
      const steps = message.steps ?? [];
      const index = steps.findLastIndex((s) => s.name === event.name && s.status === "running");
      if (index === -1) return message;
      return {
        ...message,
        steps: steps.map((s, i) =>
          i === index
            ? { ...s, status: event.ok === false ? "error" : "done", endedAt: event.ts ?? null, ms: event.ms ?? null }
            : s
        ),
      };
    }

    case "meta":
      return event.trace_id ? { ...message, traceId: event.trace_id } : message;

    case "text":
      return {
        ...message,
        started: true,
        text: (message.started ? message.text : "") + (event.content ?? ""),
      };

    case "image":
      return {
        ...message,
        started: true,
        text:
          (message.started ? message.text : "") +
          `<img src="data:${event.mime_type};base64,${event.data}" class="chat-image"/>`,
      };

    case "quiz": {
      const questions = normalizeQuiz(event.questions);
      if (questions.length === 0) {
        return { ...message, started: true, text: "❌ Không đọc được bộ câu hỏi, em thử lại nhé." };
      }
      // A compound request ("explain X, then make a quiz") answers first and adds the quiz after it:
      // keep that answer. A quiz-only turn has no text yet (message.started is false), so it stays empty.
      return {
        ...message,
        started: true,
        text: message.started ? message.text : "",
        quiz: questions,
        quizNotice: event.notice ?? null,
      };
    }

    // Tool calls (AG-UI TOOL_CALL_*): recorded as message.toolCalls = [{id, name, args, result, status}].
    // They never change the text, so the answer renders exactly as before.
    case "tool_call":
      return event.id
        ? {
            ...message,
            toolCalls: [
              ...(message.toolCalls ?? []),
              { id: event.id, name: event.name ?? "", args: {}, argsRaw: "", result: null, status: "running" },
            ],
          }
        : message;

    case "tool_args":
      return updateToolCall(message, event.id, (call) => {
        const argsRaw = call.argsRaw + (event.delta ?? "");
        return { ...call, argsRaw, args: parseJsonObject(argsRaw) ?? call.args };
      });

    case "tool_result":
      return updateToolCall(message, event.id, (call) => ({
        ...call,
        result: parseJsonObject(event.content),
        status: "done",
      }));

    case "error":
      return {
        ...closeSteps(message, "error", event.ts),
        started: true,
        // A failure in a later step (e.g. the quiz) must not wipe an answer that was already streamed.
        text: `${message.started && message.text ? `${message.text}\n\n` : ""}❌ ${event.message || "Có lỗi xảy ra"}`,
      };

    case "stopped":
      // The user pressed Stop: keep what was already shown.
      return message.started
        ? { ...closeSteps(message, "stopped", event.ts), stopped: true }
        : { ...closeSteps(message, "stopped", event.ts), started: true, stopped: true, text: STOPPED_TEXT };

    default:
      return message;
  }
}
