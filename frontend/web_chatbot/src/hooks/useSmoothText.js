import { useEffect, useRef, useState } from "react";
import { nextRevealLength, safeCut } from "../utils/smoothReveal";

/**
 * Gradually reveal `text` while `animate` is true (the live, streaming message).
 * With `animate` false (history, finished messages) the full text is returned at once.
 */
export default function useSmoothText(text, animate) {
  const [shown, setShown] = useState(0);
  const positionRef = useRef(0);

  useEffect(() => {
    if (!animate) return undefined;
    if (positionRef.current > text.length) positionRef.current = 0; // text was replaced

    let frame = 0;
    let last = performance.now();
    const tick = (now) => {
      const next = nextRevealLength(positionRef.current, text.length, now - last);
      last = now;
      positionRef.current = next;
      setShown(next);
      if (next < text.length) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [text, animate]);

  if (!animate) return text;
  return text.slice(0, safeCut(text, Math.min(shown, text.length)));
}
