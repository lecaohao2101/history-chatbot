import { describe, expect, it } from "vitest";
import { buildTimeline, describeToolCall, formatDuration, stepLabel, totalDuration } from "./agentSteps";

const step = (name, startedAt, endedAt, status = "done") => ({ name, status, startedAt, endedAt, ms: null });

describe("stepLabel", () => {
  it("labels agents and the nodes inside them, and shows unknown names as they are", () => {
    expect(stepLabel("reviewer_agent")).toMatch(/kiểm tra chéo/i);
    expect(stepLabel("qa_agent/qa_tools")).toBe(stepLabel("qa_tools"));
    expect(stepLabel("something_new")).toBe("something_new");
  });
});

describe("buildTimeline", () => {
  it("puts each agent's own nodes right under it, even when agents interleave", () => {
    const rows = buildTimeline([
      step("quiz_agent", 0, 100),
      step("image_agent", 0, 50),
      step("quiz_agent/quiz_retrieve", 10, 40),
      step("quiz_agent/quiz_generate", 40, 90),
    ]);
    expect(rows.map((r) => [r.name, r.depth])).toEqual([
      ["quiz_agent", 0],
      ["quiz_agent/quiz_retrieve", 1],
      ["quiz_agent/quiz_generate", 1],
      ["image_agent", 0],
    ]);
  });

  it("marks agents that ran at the same time as parallel and sequential ones as not", () => {
    const rows = buildTimeline([
      step("router", 0, 10),
      step("qa_agent", 10, 100),
      step("reviewer_agent", 110, 300),
      step("quiz_agent", 110, 250),
      step("image_agent", 111, 200),
    ]);
    const parallel = Object.fromEntries(rows.map((r) => [r.name, r.parallel]));
    expect(parallel).toMatchObject({ router: false, qa_agent: false, reviewer_agent: true, quiz_agent: true, image_agent: true });
  });

  it("a step that is still running counts up to `now`", () => {
    const [row] = buildTimeline([step("image_agent", 1000, null, "running")], 4500);
    expect(row).toMatchObject({ status: "running", ms: 3500 });
  });

  it("copes with missing timestamps", () => {
    const rows = buildTimeline([{ name: "qa_agent", status: "done", startedAt: null, endedAt: null, ms: 42 }]);
    expect(rows[0]).toMatchObject({ ms: 42, parallel: false });
  });
});

describe("totalDuration / formatDuration", () => {
  it("spans from the first start to the last end", () => {
    expect(totalDuration([step("a", 100, 400), step("b", 150, 900)])).toBe(800);
    expect(totalDuration([step("a", 100, null, "running")])).toBeNull();
    expect(formatDuration(420)).toBe("420ms");
    expect(formatDuration(8200)).toBe("8.2s");
    expect(formatDuration(null)).toBe("");
  });
});

describe("describeToolCall", () => {
  it("shows what was searched and what came back", () => {
    const call = {
      name: "retrieve_documents",
      status: "done",
      args: { query: "Bạch Đằng" },
      result: { count: 3, documents_count: 3, pages: [10, 11] },
    };
    expect(describeToolCall(call)).toBe("Tra cứu sách giáo khoa “Bạch Đằng” → 3 đoạn, trang 10, 11");
    expect(describeToolCall({ ...call, status: "running", result: null })).toBe("Tra cứu sách giáo khoa: “Bạch Đằng”…");
  });

  it("summarizes the quiz check and tool errors", () => {
    expect(
      describeToolCall({ name: "validate_quiz", status: "done", args: { expected_count: 5 }, result: { valid_count: 4 } })
    ).toBe("Kiểm tra bộ câu hỏi → 4/5 câu hợp lệ");
    expect(describeToolCall({ name: "retrieve_documents", status: "done", args: {}, result: { error: "x" } })).toMatch(/lỗi/);
  });
});

describe("describeToolCall for an interrupted call", () => {
  it("does not look like it is still running", () => {
    const text = describeToolCall({ name: "retrieve_documents", args: { query: "Bạch Đằng" }, status: "stopped" });
    expect(text).toContain("đã dừng");
    expect(text).not.toContain("…");
  });
});
