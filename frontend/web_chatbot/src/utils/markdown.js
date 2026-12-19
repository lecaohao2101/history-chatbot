// Helpers for rendering bot messages as Markdown.
import remend from "remend";

// Images are stored inside the message text by the app itself (chatStream.js, backend memory)
// as `<img src="data:<mime>;base64,<data>" class="chat-image"/>`. Only that exact form is
// turned into an image; any other HTML is shown as plain text by the Markdown renderer.
const IMAGE_TAG = /<img src="data:(image\/[a-z0-9.+-]+);base64,([A-Za-z0-9+/=]+)" class="chat-image"\s*\/?>/g;

/** Split text into [{type: "markdown", text}, {type: "image", src}] segments. */
export function splitImageSegments(text) {
  const segments = [];
  let last = 0;
  for (const match of (text || "").matchAll(IMAGE_TAG)) {
    if (match.index > last) segments.push({ type: "markdown", text: text.slice(last, match.index) });
    segments.push({ type: "image", src: `data:${match[1]};base64,${match[2]}` });
    last = match.index + match[0].length;
  }
  if (last < (text || "").length) segments.push({ type: "markdown", text: text.slice(last) });
  return segments;
}

// Images are huge (MBs of base64). The smooth reveal and the Markdown parser must never see them: each complete image
// tag becomes one placeholder character, so the reveal treats it as a single character (the image appears at once),
// and a tag that is still arriving is hidden instead of flashing megabytes of base64 on screen.
const IMAGE_PLACEHOLDER = "\uE000";
const IMAGE_TAG_START = '<img src="data:';

/** -> { text, images }: `text` has one placeholder per complete image tag; `images[i]` is its data URL. */
export function extractImages(text, streaming = false) {
  const images = [];
  let out = (text || "").replace(IMAGE_TAG, (_tag, mime, data) => {
    images.push(`data:${mime};base64,${data}`);
    return IMAGE_PLACEHOLDER;
  });
  if (streaming) {
    const open = out.lastIndexOf(IMAGE_TAG_START);
    if (open !== -1) out = out.slice(0, open); // the tag has not been fully received yet
  }
  return { text: out, images };
}

/** Split (already revealed) text containing placeholders back into markdown / image segments. */
export function segmentsWithImages(visible, images) {
  const segments = [];
  let imageIndex = 0;
  (visible || "").split(IMAGE_PLACEHOLDER).forEach((part, i, parts) => {
    if (part) segments.push({ type: "markdown", text: part });
    if (i < parts.length - 1 && images[imageIndex]) segments.push({ type: "image", src: images[imageIndex++] });
  });
  return segments;
}

/**
 * While streaming, close unfinished Markdown (`**bold` → `**bold**`, unclosed code, links…)
 * so half-received syntax never shows up as raw `**` or `[`.
 */
export function prepareMarkdown(text, streaming) {
  return streaming ? remend(text || "", { linkMode: "text-only" }) : text || "";
}

/** Text for the clipboard: the Markdown source without the embedded image tags. */
export function toPlainText(text) {
  return splitImageSegments(text)
    .filter((segment) => segment.type === "markdown")
    .map((segment) => segment.text)
    .join("")
    .trim();
}

