// Quiz helpers: normalize server data and read the LEGACY quiz format (">>" / "||").

const OPTION_COUNT = 4;

/**
 * Normalize the question list from the server: {q, options[4], answer(0-3), note}.
 * Skip malformed questions instead of breaking the whole modal.
 */
export function normalizeQuiz(questions) {
  if (!Array.isArray(questions)) return [];
  return questions
    .filter(
      (item) =>
        item &&
        typeof item.q === "string" &&
        item.q.trim() !== "" &&
        Array.isArray(item.options) &&
        item.options.length === OPTION_COUNT &&
        item.options.every((o) => typeof o === "string") &&
        Number.isInteger(item.answer) &&
        item.answer >= 0 &&
        item.answer < OPTION_COUNT
    )
    .map((item) => ({
      q: item.q,
      options: [...item.options],
      answer: item.answer,
      note: typeof item.note === "string" ? item.note : "",
    }));
}

/** Parse stored quiz content (JSON {questions, notice}); returns null if corrupt. */
export function parseStoredQuiz(content) {
  try {
    const data = typeof content === "string" ? JSON.parse(content) : content;
    const questions = normalizeQuiz(data?.questions);
    if (questions.length === 0) return null;
    return { questions, notice: typeof data.notice === "string" ? data.notice : null };
  } catch {
    return null;
  }
}

/** Legacy conversations store quizzes as: "question >> A >> B >> C >> D >> answer >> explanation || ...". */
export function isLegacyQuizFormat(input) {
  if (!input || typeof input !== "string" || !input.includes(">>")) return false;
  return input.split("||").every((block) => {
    const parts = block.split(">>").map((p) => p.trim());
    if (parts.length < 6) return false;
    return parts.slice(1, 5).includes(parts[5]);
  });
}

export function parseLegacyQuiz(input) {
  if (!isLegacyQuizFormat(input)) return [];
  return normalizeQuiz(
    input.split("||").map((block) => {
      const parts = block.split(">>").map((p) => p.trim());
      const options = parts.slice(1, 5);
      return {
        q: parts[0],
        options,
        answer: options.findIndex((o) => o === parts[5]),
        note: parts[6] || "",
      };
    })
  );
}
