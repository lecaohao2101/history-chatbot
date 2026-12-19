import { useEffect, useState } from "react";
import { buildTimeline, describeToolCall, formatDuration, totalDuration } from "../utils/agentSteps";

const ICONS = { running: "⏳", done: "✅", error: "⚠️", stopped: "⏹" };

// Re-render twice a second while a run is going, so a running step shows its time counting.
function useNow(active) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return undefined;
    const timer = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(timer);
  }, [active]);
  return now;
}

/**
 * What the system is doing for this answer: the graph nodes that ran (agents and their inner steps, several at once
 * when they run in parallel) and the tools they called. Open while the run goes on, folded away once it is done.
 * Everything shown comes from backend events (step_start / step_end / tool_*), none of it is invented here.
 */
export default function AgentActivity({ message, running, showStatus = true }) {
  const now = useNow(running);
  const steps = message.steps ?? [];
  const toolCalls = message.toolCalls ?? [];
  const rows = buildTimeline(steps, running ? now : null);
  const hasDetail = rows.length > 0 || toolCalls.length > 0;

  if (!hasDetail && !(running && showStatus && message.statusText)) return null;

  const total = formatDuration(totalDuration(steps));
  const agentCount = rows.filter((row) => row.depth === 0 && row.name !== "router").length;

  return (
    <div className="mb-3 rounded-xl border border-gray-100 bg-gray-50 px-4 py-3 text-xs text-gray-600">
      {running && showStatus && message.statusText && (
        <p className="chat-status mb-1 text-sm text-gray-600">{message.statusText}</p>
      )}
      {hasDetail && (
        <details open={running}>
          <summary className="cursor-pointer select-none font-medium text-gray-500">
            {running
              ? "Thầy đang làm việc…"
              : `Thầy đã làm việc: ${agentCount} agent${total ? `, ${total}` : ""}`}
          </summary>
          <ul className="mt-2 space-y-1">
            {rows.map((row) => (
              <li key={row.id} className="flex items-center gap-2" style={{ paddingLeft: `${row.depth * 16}px` }}>
                <span className={row.status === "running" ? "loading-spinner" : ""}>{ICONS[row.status] ?? "•"}</span>
                <span className={row.depth === 0 ? "font-medium text-gray-700" : ""}>{row.label}</span>
                {row.parallel && (
                  <span className="rounded bg-indigo-50 px-1.5 py-0.5 text-[10px] text-indigo-600" title="Chạy cùng lúc với agent khác">
                    ⚡ song song
                  </span>
                )}
                <span className="ml-auto text-gray-400">{formatDuration(row.ms)}</span>
              </li>
            ))}
          </ul>
          {toolCalls.length > 0 && (
            <ul className="mt-2 space-y-1 border-t border-gray-200 pt-2">
              {toolCalls.map((call) => (
                <li key={call.id} className="flex items-center gap-2">
                  <span>🔧</span>
                  <span>{describeToolCall(call)}</span>
                </li>
              ))}
            </ul>
          )}
        </details>
      )}
    </div>
  );
}
