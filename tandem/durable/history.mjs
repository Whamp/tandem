// Text survives image eviction. A missing or protected current frame suppresses all images.
// A null/undefined/Infinity/"all" limit keeps every image in the conversation (append-only prefix caching).
export function visualContext(messages, limit, hasFrame) {
  const unbounded = limit === null || limit === undefined || limit === Infinity || limit === "all";
  let left = hasFrame ? (unbounded ? Infinity : limit) : 0;
  const copy = structuredClone(messages);
  for (const msg of copy.slice().reverse()) {
    if (!Array.isArray(msg.content)) continue;
    if (msg.role === "assistant") {
      msg.content = msg.content.filter((part) => part.type !== "thinking");
    }
    if (msg.role !== "user") continue;
    msg.content = msg.content
      .reverse()
      .filter((part) => {
        if (part.type !== "image") return true;
        if (!left) return false;
        if (Number.isFinite(left)) left--;
        return true;
      })
      .reverse();
  }
  return copy;
}
