import { describe, expect, it } from "vitest";
import { isLegacyQuizFormat, normalizeQuiz, parseLegacyQuiz, parseStoredQuiz } from "./quiz";

const good = (over = {}) => ({
  q: "Ngô Quyền đánh bại quân nào?",
  options: ["Quân Tống", "Quân Nguyên", "Quân Nam Hán", "Quân Minh"],
  answer: 2,
  note: "Trận Bạch Đằng năm 938.",
  ...over,
});

describe("normalizeQuiz", () => {
  it("giữ câu hợp lệ", () => {
    expect(normalizeQuiz([good()])).toEqual([good()]);
  });

  it("trả mảng rỗng khi không phải mảng", () => {
    expect(normalizeQuiz(null)).toEqual([]);
    expect(normalizeQuiz("x")).toEqual([]);
    expect(normalizeQuiz({})).toEqual([]);
  });

  it.each([
    ["thiếu câu hỏi", { q: "" }],
    ["3 lựa chọn", { options: ["a", "b", "c"] }],
    ["5 lựa chọn", { options: ["a", "b", "c", "d", "e"] }],
    ["lựa chọn không phải chuỗi", { options: ["a", "b", 3, "d"] }],
    ["đáp án -1 (định dạng cũ lỗi)", { answer: -1 }],
    ["đáp án vượt phạm vi", { answer: 4 }],
    ["đáp án không phải số nguyên", { answer: 1.5 }],
    ["đáp án là chuỗi", { answer: "B" }],
  ])("loại câu sai hình dạng: %s", (_name, over) => {
    expect(normalizeQuiz([good(), good(over)])).toHaveLength(1);
  });

  it("note thiếu thì thành chuỗi rỗng và không làm đổi mảng gốc", () => {
    const input = [good({ note: undefined })];
    expect(normalizeQuiz(input)[0].note).toBe("");
    expect(input[0].note).toBeUndefined();
  });
});

describe("parseStoredQuiz", () => {
  it("đọc JSON đã lưu", () => {
    const content = JSON.stringify({ questions: [good()], notice: "Chỉ tạo được 1/2 câu." });
    expect(parseStoredQuiz(content)).toEqual({ questions: [good()], notice: "Chỉ tạo được 1/2 câu." });
  });

  it("notice không phải chuỗi thì thành null", () => {
    expect(parseStoredQuiz(JSON.stringify({ questions: [good()] })).notice).toBeNull();
  });

  it.each(["không phải json", "{}", JSON.stringify({ questions: [] }), JSON.stringify({ questions: [{ q: "x" }] }), null])(
    "trả null với nội dung hỏng: %s",
    (content) => {
      expect(parseStoredQuiz(content)).toBeNull();
    }
  );
});

const LEGACY =
  "Ngô Quyền đánh bại quân nào? >> Quân Tống >> Quân Nguyên >> Quân Nam Hán >> Quân Minh >> Quân Nam Hán >> Trận Bạch Đằng 938 || " +
  "Trận đánh diễn ra trên sông nào? >> Sông Hồng >> Sông Đà >> Sông Cầu >> Sông Bạch Đằng >> Sông Bạch Đằng >> Trận thủy chiến";

describe("quiz định dạng cũ", () => {
  it("nhận diện đúng", () => {
    expect(isLegacyQuizFormat(LEGACY)).toBe(true);
  });

  it("không nhận nhầm văn bản thường", () => {
    expect(isLegacyQuizFormat("Xin chào em, hôm nay học gì?")).toBe(false);
    expect(isLegacyQuizFormat("a >> b >> c")).toBe(false);
    expect(isLegacyQuizFormat("")).toBe(false);
    expect(isLegacyQuizFormat(undefined)).toBe(false);
  });

  it("từ chối khi đáp án không nằm trong lựa chọn", () => {
    expect(isLegacyQuizFormat("Q >> a >> b >> c >> d >> KHÁC >> giải thích")).toBe(false);
  });

  it("parse ra cùng định dạng mới", () => {
    const qs = parseLegacyQuiz(LEGACY);
    expect(qs).toHaveLength(2);
    expect(qs[0]).toEqual({
      q: "Ngô Quyền đánh bại quân nào?",
      options: ["Quân Tống", "Quân Nguyên", "Quân Nam Hán", "Quân Minh"],
      answer: 2,
      note: "Trận Bạch Đằng 938",
    });
    expect(qs[1].answer).toBe(3);
  });

  it("parseLegacyQuiz trả [] nếu không đúng định dạng", () => {
    expect(parseLegacyQuiz("chuyện phiếm")).toEqual([]);
  });
});
