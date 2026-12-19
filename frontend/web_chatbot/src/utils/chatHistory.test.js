import { describe, expect, it } from "vitest";
import { mapHistoryToMessages } from "./chatHistory";

const question = { q: "Câu hỏi?", options: ["a", "b", "c", "d"], answer: 0, note: "Giải thích" };
const LEGACY = "Q? >> a >> b >> c >> d >> c >> vì sao";

describe("mapHistoryToMessages", () => {
  it("map user/assistant sang user/bot", () => {
    expect(
      mapHistoryToMessages([
        { role: "user", content: "Hỏi", message_type: "text" },
        { role: "assistant", content: "Đáp", message_type: "text" },
      ])
    ).toEqual([
      { role: "user", text: "Hỏi" },
      { role: "bot", text: "Đáp" },
    ]);
  });

  it("gộp tin liên tiếp cùng vai trò (văn bản + ảnh)", () => {
    const out = mapHistoryToMessages([
      { role: "assistant", content: "Bài giảng" },
      { role: "assistant", content: '<img src="x"/>', message_type: "image" },
    ]);
    expect(out).toEqual([{ role: "bot", text: 'Bài giảng<img src="x"/>' }]);
  });

  it("tin quiz mới: đọc JSON, giữ notice và không gộp với tin khác", () => {
    const out = mapHistoryToMessages([
      { role: "user", content: "Yêu cầu Quiz: tạo quiz" },
      { role: "assistant", content: JSON.stringify({ questions: [question], notice: "Chỉ 1/2 câu" }), message_type: "quiz" },
      { role: "assistant", content: "Lời nhắn thêm" },
    ]);
    expect(out).toHaveLength(3);
    expect(out[1]).toEqual({ role: "bot", text: "", quiz: [question], quizNotice: "Chỉ 1/2 câu" });
    expect(out[2]).toEqual({ role: "bot", text: "Lời nhắn thêm" });
  });

  it("tin quiz mới bị hỏng cho thông báo lỗi thay vì ném lỗi", () => {
    const out = mapHistoryToMessages([{ role: "assistant", content: "{hỏng", message_type: "quiz" }]);
    expect(out[0].text).toContain("Không đọc được");
    expect(out[0].quiz).toBeUndefined();
  });

  it("tương thích quiz định dạng cũ", () => {
    const out = mapHistoryToMessages([
      { role: "user", content: "Yêu cầu Quiz: tạo quiz", message_type: "text" },
      { role: "assistant", content: LEGACY, message_type: "text" },
    ]);
    expect(out[1].quiz).toEqual([{ q: "Q?", options: ["a", "b", "c", "d"], answer: 2, note: "vì sao" }]);
    expect(out[1].text).toBe("");
  });

  it("người dùng gõ chuỗi giống quiz cũ không bị nhận nhầm", () => {
    const out = mapHistoryToMessages([{ role: "user", content: LEGACY }]);
    expect(out[0]).toEqual({ role: "user", text: LEGACY });
  });

  it("đầu vào rỗng/thiếu trường", () => {
    expect(mapHistoryToMessages(undefined)).toEqual([]);
    expect(mapHistoryToMessages([])).toEqual([]);
    expect(mapHistoryToMessages([{ role: "assistant" }])).toEqual([{ role: "bot", text: "" }]);
  });
});
