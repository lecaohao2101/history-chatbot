import { describe, expect, it, vi } from "vitest";
import { applyStreamEvent, createNdjsonParser, STOPPED_TEXT } from "./chatStream";

const line = (obj) => JSON.stringify(obj) + "\n";
const goodQuestion = {
  q: "Câu hỏi?",
  options: ["a", "b", "c", "d"],
  answer: 1,
  note: "Giải thích",
};

describe("createNdjsonParser", () => {
  it("tách nhiều sự kiện trong một chunk", () => {
    const p = createNdjsonParser();
    const events = p.push(line({ type: "status", message: "a" }) + line({ type: "text", content: "b" }));
    expect(events.map((e) => e.type)).toEqual(["status", "text"]);
  });

  it("ghép dòng bị cắt ngang giữa hai chunk", () => {
    const p = createNdjsonParser();
    const full = line({ type: "text", content: "Xin chào Việt Nam" });
    expect(p.push(full.slice(0, 15))).toEqual([]);
    expect(p.push(full.slice(15))).toEqual([{ type: "text", content: "Xin chào Việt Nam" }]);
  });

  it("chịu được dòng bị cắt từng ký tự", () => {
    const p = createNdjsonParser();
    const full = line({ type: "text", content: "ăn" }) + line({ type: "text", content: "ơ" });
    const out = [];
    for (const ch of full) out.push(...p.push(ch));
    expect(out.map((e) => e.content)).toEqual(["ăn", "ơ"]);
  });

  it("flush trả nốt dòng cuối không có ký tự xuống dòng", () => {
    const p = createNdjsonParser();
    expect(p.push(JSON.stringify({ type: "text", content: "x" }))).toEqual([]);
    expect(p.flush()).toEqual([{ type: "text", content: "x" }]);
    expect(p.flush()).toEqual([]);
  });

  it("bỏ qua dòng rỗng và dòng JSON hỏng mà không ném lỗi", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const p = createNdjsonParser();
    const events = p.push("\n\nkhông phải json\n" + line({ type: "text", content: "ok" }));
    expect(events).toEqual([{ type: "text", content: "ok" }]);
    expect(warn).toHaveBeenCalledTimes(1);
    warn.mockRestore();
  });

  it("xử lý CRLF", () => {
    const p = createNdjsonParser();
    expect(p.push(JSON.stringify({ type: "text", content: "x" }) + "\r\n")).toHaveLength(1);
  });
});

describe("applyStreamEvent", () => {
  const empty = { role: "bot", text: "" };

  it("status hiện khi chưa có nội dung, bị bỏ qua sau khi đã có text", () => {
    const a = applyStreamEvent(empty, { type: "status", message: "Đang tìm..." });
    expect(a.text).toBe("Đang tìm...");
    const b = applyStreamEvent(a, { type: "text", content: "Câu trả lời" });
    expect(b.text).toBe("Câu trả lời");
    expect(applyStreamEvent(b, { type: "status", message: "muộn" }).text).toBe("Câu trả lời");
  });

  it("text đầu tiên thay thế status, text sau nối tiếp", () => {
    let m = applyStreamEvent(empty, { type: "status", message: "Đang tìm..." });
    m = applyStreamEvent(m, { type: "text", content: "Ngô " });
    m = applyStreamEvent(m, { type: "text", content: "Quyền" });
    expect(m.text).toBe("Ngô Quyền");
  });

  it("image được chèn dạng thẻ img", () => {
    const m = applyStreamEvent(
      applyStreamEvent(empty, { type: "text", content: "Hình:" }),
      { type: "image", mime_type: "image/png", data: "QUJD" }
    );
    expect(m.text).toContain('<img src="data:image/png;base64,QUJD" class="chat-image"/>');
    expect(m.text.startsWith("Hình:")).toBe(true);
  });

  it("quiz gán câu hỏi, xoá text trạng thái và giữ notice", () => {
    const m = applyStreamEvent(
      { role: "bot", text: "📝 đang tạo..." },
      { type: "quiz", questions: [goodQuestion], requested: 2, notice: "Chỉ tạo được 1/2 câu." }
    );
    expect(m.text).toBe("");
    expect(m.quiz).toEqual([goodQuestion]);
    expect(m.quizNotice).toBe("Chỉ tạo được 1/2 câu.");
  });

  it("quiz sai hình dạng cho thông báo lỗi thay vì modal rỗng", () => {
    const m = applyStreamEvent(empty, { type: "quiz", questions: [{ q: "x" }] });
    expect(m.quiz).toBeUndefined();
    expect(m.text).toContain("Không đọc được bộ câu hỏi");
  });

  it("error hiện thông báo", () => {
    expect(applyStreamEvent(empty, { type: "error", message: "Lỗi hệ thống" }).text).toBe("❌ Lỗi hệ thống");
    expect(applyStreamEvent(empty, { type: "error" }).text).toContain("Có lỗi xảy ra");
  });

  it("meta gắn traceId mà không làm thay đổi trạng thái nội dung", () => {
    const m = applyStreamEvent({ role: "bot", text: "Đang tìm...", started: false }, { type: "meta", trace_id: "tr-abc" });
    expect(m.traceId).toBe("tr-abc");
    expect(m.started).toBe(false);
  });

  it("sự kiện lạ hoặc rỗng không làm đổi tin nhắn", () => {
    expect(applyStreamEvent(empty, { type: "???" })).toBe(empty);
    expect(applyStreamEvent(empty, null)).toBe(empty);
    expect(applyStreamEvent(empty, undefined)).toBe(empty);
  });

  it("không đột biến tin nhắn đầu vào", () => {
    const input = Object.freeze({ role: "bot", text: "", started: false });
    expect(() => applyStreamEvent(input, { type: "text", content: "x" })).not.toThrow();
    expect(input.text).toBe("");
  });

  it("reduce nhiều sự kiện liên tiếp", () => {
    const events = [
      { type: "status", message: "s" },
      { type: "text", content: "a" },
      { type: "text", content: "b" },
    ];
    expect(events.reduce(applyStreamEvent, empty).text).toBe("ab");
  });
});

describe("applyStreamEvent stopped", () => {
  it("keeps the partial answer when stopped mid-stream", () => {
    const m = applyStreamEvent({ role: "bot", text: "Ngô Quyền", started: true }, { type: "stopped" });
    expect(m).toEqual({ role: "bot", text: "Ngô Quyền", started: true, stopped: true });
  });

  it("replaces the status line when stopped before any content", () => {
    const m = applyStreamEvent({ role: "bot", text: "💭 Thầy đang suy nghĩ...", started: false }, { type: "stopped" });
    expect(m.text).toBe(STOPPED_TEXT);
    expect(m.started).toBe(true);
  });
});


describe("applyStreamEvent tool calls", () => {
  const base = { text: "🔎 đang tra cứu", started: false };

  it("records a tool call lifecycle without touching the answer text", () => {
    let m = applyStreamEvent(base, { type: "tool_call", id: "c1", name: "retrieve_documents" });
    m = applyStreamEvent(m, { type: "tool_args", id: "c1", delta: '{"query":"Bạch Đằng"}' });
    expect(m.toolCalls[0]).toMatchObject({ name: "retrieve_documents", status: "running", args: { query: "Bạch Đằng" } });
    m = applyStreamEvent(m, { type: "tool_result", id: "c1", content: '{"count":2,"pages":[10,11]}' });
    expect(m.toolCalls[0]).toMatchObject({ status: "done", result: { count: 2, pages: [10, 11] } });
    expect(m.text).toBe(base.text);
    expect(m.started).toBe(false);
  });

  it("keeps partial args and ignores results for unknown calls", () => {
    let m = applyStreamEvent(base, { type: "tool_call", id: "c1", name: "t" });
    m = applyStreamEvent(m, { type: "tool_args", id: "c1", delta: '{"query":' });
    expect(m.toolCalls[0].args).toEqual({});
    expect(applyStreamEvent(m, { type: "tool_result", id: "nope", content: "{}" })).toBe(m);
  });
});

describe("applyStreamEvent compound request (answer, then quiz)", () => {
  const q = { q: "Câu hỏi?", options: ["a", "b", "c", "d"], answer: 0, note: "vì sao" };

  it("keeps the QA answer when the quiz arrives after it", () => {
    let m = applyStreamEvent({ text: "🔎 đang tra cứu", started: false }, { type: "text", content: "Hai cuộc cách mạng." });
    m = applyStreamEvent(m, { type: "quiz", questions: [q], requested: 1, notice: null });
    expect(m.text).toBe("Hai cuộc cách mạng.");
    expect(m.quiz).toHaveLength(1);
  });

  it("a quiz-only turn still drops the status line", () => {
    const m = applyStreamEvent({ text: "✅ đang kiểm tra", started: false }, { type: "quiz", questions: [q], requested: 1 });
    expect(m.text).toBe("");
    expect(m.quiz).toHaveLength(1);
  });
});

describe("status and steps stay visible while the run goes on", () => {
  const started = { role: "bot", text: "Đang trả lời", started: true };

  it("keeps the latest status line even after the answer started, without touching the text", () => {
    const m = applyStreamEvent(started, { type: "status", message: "🎨 Thầy đang vẽ hình..." });
    expect(m.statusText).toBe("🎨 Thầy đang vẽ hình...");
    expect(m.text).toBe("Đang trả lời");
  });

  it("records steps that start together and ends each by name", () => {
    let m = { role: "bot", text: "", started: false };
    for (const name of ["reviewer_agent", "quiz_agent", "image_agent"]) {
      m = applyStreamEvent(m, { type: "step_start", name, ts: 100 });
    }
    expect(m.steps.map((s) => s.status)).toEqual(["running", "running", "running"]);
    m = applyStreamEvent(m, { type: "step_end", name: "quiz_agent", ok: true, ts: 450 });
    expect(m.steps.map((s) => s.status)).toEqual(["running", "done", "running"]);
    expect(m.steps[1]).toMatchObject({ startedAt: 100, endedAt: 450 });
  });

  it("a repeated node name closes the latest running one, and an unknown end is ignored", () => {
    let m = { role: "bot", text: "", started: false };
    m = applyStreamEvent(m, { type: "step_start", name: "qa_agent/qa_reason", ts: 1 });
    m = applyStreamEvent(m, { type: "step_end", name: "qa_agent/qa_reason", ts: 2 });
    m = applyStreamEvent(m, { type: "step_start", name: "qa_agent/qa_reason", ts: 3 });
    expect(m.steps.map((s) => s.status)).toEqual(["done", "running"]);
    const same = applyStreamEvent(m, { type: "step_end", name: "never_started", ts: 4 });
    expect(same).toBe(m);
  });

  it("an error or Stop leaves no step running", () => {
    const running = applyStreamEvent({ role: "bot", text: "", started: false }, { type: "step_start", name: "image_agent", ts: 1 });
    expect(applyStreamEvent(running, { type: "error", message: "x", ts: 9 }).steps[0]).toMatchObject({ status: "error", endedAt: 9 });
    expect(applyStreamEvent(running, { type: "stopped", ts: 9 }).steps[0]).toMatchObject({ status: "stopped", endedAt: 9 });
  });
});

describe("failure after part of the answer was shown", () => {
  it("error keeps the streamed answer and appends the message", () => {
    const m = applyStreamEvent({ role: "bot", text: "Ngô Quyền đại thắng.", started: true }, { type: "error", message: "Lỗi quiz" });
    expect(m.text).toBe("Ngô Quyền đại thắng.\n\n❌ Lỗi quiz");
  });

  it("error before any content still replaces the placeholder", () => {
    const m = applyStreamEvent({ role: "bot", text: "💭 Thầy đang suy nghĩ...", started: false }, { type: "error", message: "Lỗi" });
    expect(m.text).toBe("❌ Lỗi");
  });

  it("stop and error close tool calls that were still running", () => {
    const running = { role: "bot", text: "x", started: true, toolCalls: [{ id: "1", name: "retrieve_documents", status: "running" }, { id: "2", name: "retrieve_documents", status: "done" }] };
    expect(applyStreamEvent(running, { type: "stopped" }).toolCalls.map((c) => c.status)).toEqual(["stopped", "done"]);
    expect(applyStreamEvent(running, { type: "error", message: "e" }).toolCalls.map((c) => c.status)).toEqual(["error", "done"]);
  });
});
