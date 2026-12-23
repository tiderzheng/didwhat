import type { SessionMessage } from "./types";

export function appendEvidence<T extends SessionMessage>(previous: T[], incoming: T[], key: (value: T) => string): T[] {
  const result = [...previous];
  const positions = new Map(result.map((value, index) => [key(value), index]));
  for (const piece of incoming) {
    const identity = key(piece);
    const index = positions.get(identity);
    if ((piece.content_offset || 0) > 0) {
      if (index == null || Array.from(result[index].content).length !== piece.content_offset) throw new Error("证据片段不连续，请重新加载");
      result[index] = { ...piece, content: result[index].content + piece.content, content_offset: 0 };
    } else if (index == null) {
      positions.set(identity, result.length);
      result.push(piece);
    } else {
      result[index] = piece;
    }
  }
  return result;
}
