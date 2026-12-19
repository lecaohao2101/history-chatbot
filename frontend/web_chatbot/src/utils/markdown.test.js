import { describe, expect, it } from "vitest";
import { extractImages, prepareMarkdown, segmentsWithImages, splitImageSegments, toPlainText } from "./markdown";
import { nextRevealLength, safeCut, MIN_CHARS_PER_SECOND } from "./smoothReveal";

describe("splitImageSegments", () => {
  it("keeps plain markdown as one segment", () => {
    expect(splitImageSegments("### Ý nghĩa\n* **a**")).toEqual([{ type: "markdown", text: "### Ý nghĩa\n* **a**" }]);
  });

  it("extracts app-generated data images", () => {
    const text = 'Bài giảng<img src="data:image/png;base64,QUJD" class="chat-image"/>Hết';
    expect(splitImageSegments(text)).toEqual([
      { type: "markdown", text: "Bài giảng" },
      { type: "image", src: "data:image/png;base64,QUJD" },
      { type: "markdown", text: "Hết" },
    ]);
  });

  it("does not turn other HTML into images", () => {
    for (const text of ['<img src=x onerror=alert(1)>', '<img src="https://evil.example/a.png" class="chat-image"/>']) {
      expect(splitImageSegments(text)).toEqual([{ type: "markdown", text }]);
    }
  });

  it("handles empty text", () => {
    expect(splitImageSegments("")).toEqual([]);
  });
});

describe("prepareMarkdown", () => {
  it("closes unfinished bold while streaming", () => {
    expect(prepareMarkdown("Ngày **10 - 5", true)).toBe("Ngày **10 - 5**");
  });

  it("leaves finished text untouched", () => {
    expect(prepareMarkdown("Ngày **10 - 5", false)).toBe("Ngày **10 - 5");
  });
});

describe("nextRevealLength", () => {
  it("never passes the received text", () => {
    expect(nextRevealLength(0, 10, 10_000)).toBe(10);
    expect(nextRevealLength(10, 10, 16)).toBe(10);
  });

  it("reveals at least the minimum speed", () => {
    expect(nextRevealLength(0, 1000, 1000)).toBeGreaterThanOrEqual(MIN_CHARS_PER_SECOND);
  });

  it("speeds up when far behind", () => {
    const small = nextRevealLength(0, 20, 16) - 0;
    const big = nextRevealLength(0, 2000, 16) - 0;
    expect(big).toBeGreaterThan(small * 10);
  });

  it("spreads an ~80-char chunk over the gap to the next one, then fully catches up", () => {
    let shown = 0;
    const at = {};
    for (let t = 16; t <= 600; t += 16) {
      shown = nextRevealLength(shown, 80, 16);
      at[t] = shown;
    }
    expect(at[48]).toBeLessThan(60); // not dumped at once
    expect(80 - at[208]).toBeLessThan(20); // mostly shown before the next chunk (~200ms)
    expect(at[592]).toBe(80); // never left behind
  });
});

describe("safeCut", () => {
  it("does not split an emoji", () => {
    const text = "a🔍b";
    expect(safeCut(text, 2)).toBe(1);
    expect(safeCut(text, 3)).toBe(3);
  });
});

describe("toPlainText", () => {
  it("drops embedded images and keeps the Markdown", () => {
    expect(toPlainText('### A\n**b**<img src="data:image/png;base64,QUJD" class="chat-image"/>')).toBe("### A\n**b**");
  });
});


describe("images are atomic while streaming", () => {
  const tag = (data) => `<img src="data:image/png;base64,${data}" class="chat-image"/>`;

  it("replaces each complete tag by one placeholder and keeps the data URLs aside", () => {
    const { text, images } = extractImages(`Mở đầu\n${tag("QUJD")}\nKết`);
    expect(images).toEqual(["data:image/png;base64,QUJD"]);
    expect(text).not.toContain("base64");
    expect(text.length).toBeLessThan(20);
  });

  it("hides a tag that is still arriving, but only while streaming", () => {
    const partial = `Câu trả lời\n<img src="data:image/png;base64,QUJDRE`;
    expect(extractImages(partial, true).text).toBe("Câu trả lời\n");
    expect(extractImages(partial, false).text).toContain("base64"); // finished messages are shown as they are
  });

  it("round-trips through the segments in order", () => {
    const { text, images } = extractImages(`A${tag("QUJD")}B${tag("RUZH")}C`);
    expect(segmentsWithImages(text, images)).toEqual([
      { type: "markdown", text: "A" },
      { type: "image", src: "data:image/png;base64,QUJD" },
      { type: "markdown", text: "B" },
      { type: "image", src: "data:image/png;base64,RUZH" },
      { type: "markdown", text: "C" },
    ]);
  });

  it("a partially revealed text never shows base64 (the reveal sees a single placeholder character)", () => {
    const { text, images } = extractImages(`Xin chào ${tag("A".repeat(3_000_000))} hết`);
    expect(text.length).toBeLessThan(30);
    for (let cut = 0; cut <= text.length; cut++) {
      expect(segmentsWithImages(text.slice(0, cut), images).every((s) => s.type === "image" || !s.text.includes("base64"))).toBe(true);
    }
  });
});
