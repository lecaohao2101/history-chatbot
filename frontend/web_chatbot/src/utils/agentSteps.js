// What the backend graph is really doing, for display. The data (which node runs, when it started/ended,
// which tool was called) comes from LangGraph itself via step_start / step_end / tool_* events; only the
// Vietnamese wording below is written here, as presentation.

const STEP_LABELS = {
  router: "Phân tích câu hỏi và lập kế hoạch",
  qa_agent: "Agent hỏi đáp (ReAct)",
  qa_prepare: "Chuẩn bị ngữ cảnh",
  qa_reason: "Suy luận",
  qa_tools: "Gọi công cụ tra cứu",
  qa_finalize: "Hoàn tất câu trả lời",
  quiz_agent: "Agent trắc nghiệm",
  quiz_retrieve: "Tra cứu tư liệu",
  quiz_generate: "Sinh câu hỏi",
  quiz_validate: "Kiểm tra câu hỏi",
  quiz_finalize: "Hoàn tất bộ đề",
  image_agent: "Agent vẽ hình minh họa",
  reviewer_agent: "Agent kiểm tra chéo với SGK",
  chitchat_agent: "Agent trò chuyện",
};

const TOOL_LABELS = {
  retrieve_documents: "Tra cứu sách giáo khoa",
  validate_quiz: "Kiểm tra bộ câu hỏi",
};

/** "qa_agent/qa_tools" → the UI label "Gọi công cụ tra cứu" ("call lookup tool"); unknown names are shown as they are. */
export function stepLabel(name) {
  const leaf = String(name).split("/").pop();
  return STEP_LABELS[name] ?? STEP_LABELS[leaf] ?? leaf;
}

export function stepDepth(name) {
  return String(name).split("/").length - 1;
}

function overlaps(a, b) {
  if (a.startedAt == null || b.startedAt == null) return false;
  const aEnd = a.endedAt ?? Infinity;
  const bEnd = b.endedAt ?? Infinity;
  return a.startedAt < bEnd && b.startedAt < aEnd;
}

/**
 * Rows to show for message.steps: agents in start order, each followed by its own nodes.
 * An agent that ran at the same time as another agent is marked `parallel`.
 * `ms` is the duration (still counting for a running step when `now` is given).
 */
export function buildTimeline(steps = [], now = null) {
  const rows = steps.map((step, index) => ({
    id: index,
    name: step.name,
    label: stepLabel(step.name),
    depth: stepDepth(step.name),
    status: step.status,
    startedAt: step.startedAt ?? null,
    endedAt: step.endedAt ?? null,
    ms:
      step.startedAt == null
        ? (step.ms ?? null)
        : Math.max(0, (step.endedAt ?? (step.status === "running" ? now : null) ?? step.startedAt) - step.startedAt),
    parallel: false,
  }));

  const agents = rows.filter((row) => row.depth === 0);
  for (const row of agents) row.parallel = agents.some((other) => other !== row && overlaps(row, other));

  const ordered = [];
  for (const agent of agents) {
    ordered.push(agent);
    ordered.push(...rows.filter((row) => row.depth > 0 && row.name.startsWith(`${agent.name}/`)));
  }
  // nodes whose agent step never arrived (should not happen) still show up, at the end
  ordered.push(...rows.filter((row) => !ordered.includes(row)));
  return ordered;
}

/** Whole-turn duration in ms from the first step start to the last step end (null when unknown). */
export function totalDuration(steps = []) {
  const starts = steps.map((s) => s.startedAt).filter((t) => t != null);
  const ends = steps.map((s) => s.endedAt).filter((t) => t != null);
  if (starts.length === 0 || ends.length === 0) return null;
  return Math.max(0, Math.max(...ends) - Math.min(...starts));
}

export function formatDuration(ms) {
  if (ms == null) return "";
  return ms < 1000 ? `${Math.round(ms)}ms` : `${(ms / 1000).toFixed(1)}s`;
}

/** One readable line for a tool call: what was asked and what came back (only the sanitized summary exists). */
export function describeToolCall(call) {
  const label = TOOL_LABELS[call.name] ?? call.name;
  const args = call.args ?? {};
  const result = call.result;
  if (call.status === "stopped" || call.status === "error") {
    return args.query ? `${label}: “${args.query}” (đã dừng)` : `${label} (đã dừng)`;
  }
  if (call.status !== "done" || !result) {
    return args.query ? `${label}: “${args.query}”…` : `${label}…`;
  }
  if (result.error) return `${label}: lỗi`;
  if (call.name === "retrieve_documents") {
    const count = result.count ?? result.documents_count;
    const pages = Array.isArray(result.pages) && result.pages.length ? `, trang ${result.pages.join(", ")}` : "";
    return `${label}${args.query ? ` “${args.query}”` : ""} → ${count ?? 0} đoạn${pages}`;
  }
  if (call.name === "validate_quiz") {
    return `${label} → ${result.valid_count ?? 0}/${args.expected_count ?? result.expected_count ?? "?"} câu hợp lệ`;
  }
  return label;
}
