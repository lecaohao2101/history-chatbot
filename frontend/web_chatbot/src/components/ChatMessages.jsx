import { useEffect, useRef, useState } from "react";
import SuggestionsSection from "./SuggestionsSection";
import MarkdownMessage from "./MarkdownMessage";
import AgentActivity from "./AgentActivity";
import { toPlainText } from "../utils/markdown";

// Clipboard API first; falls back to execCommand where it is blocked (e.g. plain http on an IP).
async function copyToClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try {
      return document.execCommand("copy");
    } catch (err) {
      console.error("Copy failed:", err);
      return false;
    } finally {
      area.remove();
    }
  }
}

// Distance from the bottom (px) within which the view keeps following new content.
const FOLLOW_THRESHOLD = 150;

function ChatMessages({
  messages,
  onSuggestionSelect,
  statusLoading,
  onOpenQuiz,
  onFeedback,
  loadingConversationDetail,
}) {
  const bottomRef = useRef(null);
  const [copiedIndex, setCopiedIndex] = useState(null);

  const copyMessage = async (index, text) => {
    if (await copyToClipboard(toPlainText(text))) {
      setCopiedIndex(index);
      setTimeout(() => setCopiedIndex((current) => (current === index ? null : current)), 1500);
    }
  };

  const messageCountRef = useRef(0);
  useEffect(() => {
    const bottom = bottomRef.current;
    const container = bottom?.parentElement;
    const added = messages.length > messageCountRef.current; // the user just sent something / a conversation was opened
    messageCountRef.current = messages.length;
    // Do not drag the reader back down while they scroll up to read during streaming.
    const nearBottom = !container || container.scrollHeight - container.scrollTop - container.clientHeight < FOLLOW_THRESHOLD;
    if (added || nearBottom) bottom?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  // The live answer also grows between message updates (smooth reveal), so keep following
  // its height, unless the user has scrolled up to read something.
  const followContent = (node) => {
    if (!node || typeof ResizeObserver === "undefined") return undefined;
    const container = node.parentElement;
    const observer = new ResizeObserver(() => {
      const distance = container.scrollHeight - container.scrollTop - container.clientHeight;
      if (distance < FOLLOW_THRESHOLD) container.scrollTop = container.scrollHeight;
    });
    observer.observe(node);
    return () => observer.disconnect();
  };

  // Show a loading state while the conversation detail is loading
  if (loadingConversationDetail) {
    return (
      <div className="flex-1 overflow-y-auto flex items-center justify-center px-10 py-8">
        <div className="flex flex-col items-center gap-3">
          <div className="flex gap-1">
            <div
              className="w-2 h-2 bg-indigo-400 rounded-full animate-bounce"
              style={{ animationDelay: "0ms" }}
            />
            <div
              className="w-2 h-2 bg-indigo-400 rounded-full animate-bounce"
              style={{ animationDelay: "150ms" }}
            />
            <div
              className="w-2 h-2 bg-indigo-400 rounded-full animate-bounce"
              style={{ animationDelay: "300ms" }}
            />
          </div>
          <p className="text-sm text-gray-500">Đang tải cuộc trò chuyện...</p>
        </div>
      </div>
    );
  }

  // Only show suggestions when there are no messages and nothing is loading
  if (!messages || messages.length === 0) {
    return <SuggestionsSection onSelectSuggestion={onSuggestionSelect} />;
  }

  return (
    <>
      <div className="flex-1 overflow-y-auto px-10 py-8 pr-4">
        <div ref={followContent} className="space-y-8">
        {messages.map((m, i) => {
          const isUser = m.role === "user";
          const isBot = m.role === "bot" || m.role === "assistant";

          if (isUser) {
            return (
              <div key={i} className="flex gap-4 justify-end">
                <div className="bg-white rounded-2xl p-6 max-w-3xl shadow-sm">
                  <div className="flex items-center gap-2 mb-2">
                    <div className="w-6 h-6 rounded-full bg-gray-300 flex items-center justify-center text-xs text-gray-600">
                      U
                    </div>
                    <span className="text-sm text-gray-500">You</span>
                    <button className="ml-auto text-gray-400 hover:text-gray-600 text-xs">
                      ✎
                    </button>
                  </div>
                  <p className="text-sm text-gray-700 whitespace-pre-wrap">
                    {m.text.replace("Yêu cầu Quiz:", "")}
                  </p>
                </div>
              </div>
            );
          }

          if (isBot) {
            return (
              <div
                key={i}
                className={statusLoading ? "flex gap-4 items-end" : "flex gap-4"}
              >
                <div className="w-9 h-9 rounded-full bg-indigo-500 flex items-center flex justify-center text-white font-bold flex-shrink-0">
                  {statusLoading && i == messages.length - 1 ? (
                    <span className="loading-spinner">⏳️</span>
                  ) : (
                    "AI"
                  )}
                </div>
                <div className="bg-white rounded-2xl p-6 max-w-3xl shadow-sm flex-1">
                  <AgentActivity
                    message={m}
                    running={Boolean(statusLoading) && i === messages.length - 1}
                    showStatus={m.started !== false}
                  />
                  {m.quiz ? (
                    <>
                      {m.text && <MarkdownMessage text={m.text} streaming={false} />}
                      <p className="font-semibold mb-2 mt-4">
                        Làm bài test với nội dung: [
                        {(messages[i - 1]?.text ?? "").replace("Yêu cầu Quiz:", "")}]
                      </p>
                      {m.quizNotice && (
                        <p className="text-sm text-amber-700 mb-2">{m.quizNotice}</p>
                      )}
                      <button
                        onClick={() => onOpenQuiz(m.quiz)}
                        className="mt-4 px-4 py-2 bg-indigo-500 text-white rounded-lg hover:bg-indigo-600 transition"
                      >
                        Bắt Đầu Làm Bài ({m.quiz.length} câu)
                      </button>
                    </>
                  ) : m.started === false ? (
                    // Waiting for the first real content: show the latest status line.
                    <p className="chat-status text-sm text-gray-500">{m.text || "💭 Thầy đang suy nghĩ..."}</p>
                  ) : (
                    <>
                      <MarkdownMessage
                        text={m.text}
                        streaming={m.started === true && !m.stopped && i === messages.length - 1}
                      />
                      <div className="mt-4 flex items-center gap-4 text-xs text-gray-400">
                        <button
                          type="button"
                          onClick={() => onFeedback?.(i, m.traceId, 1)}
                          className={`transition ${m.feedback === 1 ? "text-emerald-600 font-semibold" : "hover:text-gray-600"}`}
                          title="Câu trả lời hữu ích"
                          aria-label="Thích câu trả lời"
                        >
                          👍
                        </button>
                        <button
                          type="button"
                          onClick={() => onFeedback?.(i, m.traceId, 0)}
                          className={`transition ${m.feedback === 0 ? "text-rose-600 font-semibold" : "hover:text-gray-600"}`}
                          title="Câu trả lời chưa chính xác"
                          aria-label="Không thích câu trả lời"
                        >
                          👎
                        </button>
                        <button
                          className="hover:text-gray-600 transition"
                          onClick={() => copyMessage(i, m.text)}
                          title="Sao chép câu trả lời"
                          aria-label="Sao chép câu trả lời"
                        >
                          {copiedIndex === i ? "✅ Đã sao chép" : "📋"}
                        </button>
                        <button className="hover:text-gray-600 transition">
                          🔗
                        </button>
                      </div>
                    </>
                  )}
                </div>
              </div>
            );
          }

          return null;
        })}
        </div>
        <div ref={bottomRef} />
      </div>
    </>
  );
}

export default ChatMessages;
