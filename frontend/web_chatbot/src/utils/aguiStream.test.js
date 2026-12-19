import { describe, expect, it } from "vitest";
import { aguiEventToStreamEvents, CONNECTION_ERROR_MESSAGE } from "./aguiStream";
import { applyStreamEvent } from "./chatStream";

describe("aguiEventToStreamEvents", () => {
  it("maps text deltas and skips empty ones", () => {
    expect(aguiEventToStreamEvents({ type: "TEXT_MESSAGE_CONTENT", delta: "Ngô " })).toEqual([
      { type: "text", content: "Ngô " },
    ]);
    expect(aguiEventToStreamEvents({ type: "TEXT_MESSAGE_CONTENT", delta: "" })).toEqual([]);
  });

  it("maps status, quiz and image custom events", () => {
    expect(aguiEventToStreamEvents({ type: "CUSTOM", name: "status", value: "Đang tra cứu" })).toEqual([
      { type: "status", message: "Đang tra cứu" },
    ]);
    const questions = [{ q: "?", options: ["a", "b", "c", "d"], answer: 1, note: "n" }];
    expect(
      aguiEventToStreamEvents({ type: "CUSTOM", name: "quiz", value: { questions, requested: 2, notice: "x" } })
    ).toEqual([{ type: "quiz", questions, requested: 2, notice: "x" }]);
    expect(
      aguiEventToStreamEvents({ type: "CUSTOM", name: "image", value: { mime_type: "image/png", data: "AAA" } })
    ).toEqual([{ type: "image", mime_type: "image/png", data: "AAA" }]);
    expect(
      aguiEventToStreamEvents({ type: "CUSTOM", name: "meta", value: { trace_id: "tr-xyz" } })
    ).toEqual([{ type: "meta", trace_id: "tr-xyz" }]);
  });

  it("shows backend RUN_ERROR messages but hides runtime/network ones", () => {
    expect(aguiEventToStreamEvents({ type: "RUN_ERROR", code: "agent_error", message: "hỏng" })).toEqual([
      { type: "error", message: "hỏng" },
    ]);
    for (const event of [
      { type: "RUN_ERROR", message: "fetch failed" },
      { type: "RUN_ERROR", code: "agent_run_error", message: "Error: ECONNREFUSED" },
      { type: "RUN_ERROR", code: "internal_error" },
    ]) {
      expect(aguiEventToStreamEvents(event)).toEqual([{ type: "error", message: CONNECTION_ERROR_MESSAGE }]);
    }
  });

  it("ignores lifecycle, unknown and malformed events", () => {
    for (const event of [
      { type: "RUN_STARTED" },
      { type: "TEXT_MESSAGE_START" },
      { type: "RUN_FINISHED" },
      { type: "CUSTOM", name: "other", value: 1 },
      { type: "CUSTOM", name: "image", value: null },
      null,
    ]) {
      expect(aguiEventToStreamEvents(event)).toEqual([]);
    }
  });

  it("feeds the existing reducer end to end", () => {
    const events = [
      { type: "CUSTOM", name: "status", value: "Đang tra cứu" },
      { type: "TEXT_MESSAGE_START", messageId: "m" },
      { type: "TEXT_MESSAGE_CONTENT", messageId: "m", delta: "Ngô " },
      { type: "TEXT_MESSAGE_CONTENT", messageId: "m", delta: "Quyền" },
      { type: "RUN_FINISHED" },
    ].flatMap(aguiEventToStreamEvents);
    const message = events.reduce(applyStreamEvent, { role: "bot", text: "" });
    expect(message.text).toBe("Ngô Quyền");
  });
});

describe("aguiEventToStreamEvents tool calls", () => {
  it("maps TOOL_CALL_START / ARGS / RESULT and ignores events without an id", () => {
    expect(
      aguiEventToStreamEvents({ type: "TOOL_CALL_START", toolCallId: "c1", toolCallName: "retrieve_documents" })
    ).toEqual([{ type: "tool_call", id: "c1", name: "retrieve_documents" }]);
    expect(aguiEventToStreamEvents({ type: "TOOL_CALL_ARGS", toolCallId: "c1", delta: '{"query":"x"}' })).toEqual([
      { type: "tool_args", id: "c1", delta: '{"query":"x"}' },
    ]);
    expect(aguiEventToStreamEvents({ type: "TOOL_CALL_RESULT", toolCallId: "c1", content: '{"count":2}' })).toEqual([
      { type: "tool_result", id: "c1", content: '{"count":2}' },
    ]);
    expect(aguiEventToStreamEvents({ type: "TOOL_CALL_START" })).toEqual([]);
    expect(aguiEventToStreamEvents({ type: "TOOL_CALL_END", toolCallId: "c1" })).toEqual([]);
  });
});

describe("step events", () => {
  it("maps STEP_STARTED / STEP_FINISHED to step_start / step_end with the node path", () => {
    expect(aguiEventToStreamEvents({ type: "STEP_STARTED", stepName: "quiz_agent/quiz_validate" })).toEqual([
      { type: "step_start", name: "quiz_agent/quiz_validate" },
    ]);
    expect(aguiEventToStreamEvents({ type: "STEP_FINISHED", stepName: "quiz_agent/quiz_validate" })).toEqual([
      { type: "step_end", name: "quiz_agent/quiz_validate" },
    ]);
    expect(aguiEventToStreamEvents({ type: "STEP_STARTED" })).toEqual([]);
  });
});
