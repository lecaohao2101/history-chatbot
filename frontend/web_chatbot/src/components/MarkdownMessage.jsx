import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import useSmoothText from "../hooks/useSmoothText";
import { useMemo } from "react";
import { extractImages, prepareMarkdown, segmentsWithImages } from "../utils/markdown";

// Raw HTML in model output is never rendered (react-markdown escapes it), and Markdown images
// are dropped so the model cannot make the browser load arbitrary URLs.
const DISALLOWED = ["img"];

function MarkdownLink({ children, href }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}

const COMPONENTS = { a: MarkdownLink };

/** Bot message body: Markdown (headings, lists, bold, tables…) plus app-generated images. */
export default function MarkdownMessage({ text, streaming }) {
  // Scanning a multi-MB image string on every animation frame froze the page: do it once per received text.
  const { text: revealable, images } = useMemo(() => extractImages(text, streaming), [text, streaming]);
  const visible = useSmoothText(revealable, streaming);

  return (
    <div className="chat-markdown text-sm text-gray-700">
      {segmentsWithImages(visible, images).map((segment, index) =>
        segment.type === "image" ? (
          <img key={index} src={segment.src} className="chat-image" alt="Ảnh minh hoạ" />
        ) : (
          <ReactMarkdown
            key={index}
            remarkPlugins={[remarkGfm]}
            disallowedElements={DISALLOWED}
            unwrapDisallowed
            components={COMPONENTS}
          >
            {prepareMarkdown(segment.text, streaming)}
          </ReactMarkdown>
        )
      )}
    </div>
  );
}
