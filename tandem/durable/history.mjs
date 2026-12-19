// Text survives image eviction. A missing or protected current frame suppresses all images.
export function visualContext(messages, limit, hasFrame) {
  let left = hasFrame ? limit : 0;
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
        left--;
        return true;
      })
      .reverse();
  }
  return copy;
}
