// Convert history from GET /chat/history into a list of messages for display.
import { isLegacyQuizFormat, parseLegacyQuiz, parseStoredQuiz } from "./quiz";

const QUIZ_ERROR_TEXT = "❌ Không đọc được bộ câu hỏi đã lưu.";

export function mapHistoryToMessages(history) {
  const result = [];

  for (const item of history || []) {
    const role = item.role === "user" ? "user" : "bot";
    const content = item.content || "";

    // New quiz format: JSON {questions, notice}
    if (item.message_type === "quiz") {
      const stored = parseStoredQuiz(content);
      result.push(
        stored
          ? { role: "bot", text: "", quiz: stored.questions, quizNotice: stored.notice }
          : { role: "bot", text: QUIZ_ERROR_TEXT }
      );
      continue;
    }

    // Legacy quiz format: a string separated by ">>" and "||"
    if (role === "bot" && isLegacyQuizFormat(content)) {
      result.push({ role: "bot", text: "", quiz: parseLegacyQuiz(content), quizNotice: null });
      continue;
    }

    // Merge consecutive messages with the same role (e.g. text + image), except quiz messages.
    const last = result[result.length - 1];
    if (last && last.role === role && !last.quiz) {
      last.text += content;
    } else {
      result.push({ role, text: content });
    }
  }

  return result;
}
