// Smooth "typing" reveal for streamed text. Gemini sends ~80-character chunks every ~0.2s;
// showing them as they arrive looks jerky, so the UI reveals the received text gradually.
// The speed grows with the backlog, so the display never falls far behind the stream.

export const MIN_CHARS_PER_SECOND = 60;
export const CATCH_UP_PER_SECOND = 8; // backlog shrinks by ~1/8 s time constant

/** Next (fractional) number of revealed characters after `elapsedMs`. */
export function nextRevealLength(shown, total, elapsedMs) {
  const backlog = total - shown;
  if (backlog <= 0) return total;
  const speed = Math.max(MIN_CHARS_PER_SECOND, backlog * CATCH_UP_PER_SECOND);
  const step = (speed * Math.max(0, elapsedMs)) / 1000;
  return Math.min(total, shown + step);
}

/** Cut index that never splits a UTF-16 surrogate pair (emoji). */
export function safeCut(text, index) {
  const i = Math.max(0, Math.min(text.length, Math.floor(index)));
  const code = text.charCodeAt(i - 1);
  return code >= 0xd800 && code <= 0xdbff ? i - 1 : i;
}
