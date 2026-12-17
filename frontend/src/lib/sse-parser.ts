import { SSEEvent } from "./types";

export class SSEParser {
  private buffer = "";

  parse(chunk: string): SSEEvent[] {
    this.buffer += chunk;
    const frames = this.buffer.split(/\r?\n\r?\n/);
    this.buffer = frames.pop() || "";

    const events: SSEEvent[] = [];
    for (const frame of frames) {
      const lines = frame.split(/\r?\n/);
      const event = lines.find((line) => line.startsWith("event:"))?.slice(6).trim();
      const data = lines.filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trimStart()).join("\n");
      if (!event || !data) continue;
      try {
        events.push({ ...JSON.parse(data), type: event });
      } catch {
        if (event === "token") events.push({ type: event, content: data, source: "main" });
      }
    }
    return events;
  }

  reset(): void {
    this.buffer = "";
  }
}
