"use client";

import { useRef, useCallback } from "react";
import { SSEParser } from "@/lib/sse-parser";
import { SSEEvent } from "@/lib/types";

interface UseSSEOptions {
  onEvent: (event: SSEEvent) => void;
  onError?: (error: Error) => void;
  onComplete?: () => void;
}

export function useSSE({ onEvent, onError, onComplete }: UseSSEOptions) {
  const abortRef = useRef<AbortController | null>(null);

  const start = useCallback(
    async (fetchFn: (onChunk: (c: string) => void, signal: AbortSignal) => Promise<void>) => {
      // 取消之前的请求
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      const parser = new SSEParser();
      const isCurrent = () => abortRef.current === controller && !controller.signal.aborted;

      try {
        await fetchFn((chunk) => {
          if (!isCurrent()) return;
          for (const event of parser.parse(chunk)) onEvent(event);
        }, controller.signal);
        if (isCurrent()) onComplete?.();
      } catch (err: unknown) {
        if (isCurrent()) onError?.(err instanceof Error ? err : new Error(String(err)));
      } finally {
        if (abortRef.current === controller) abortRef.current = null;
      }
    },
    [onEvent, onError, onComplete]
  );

  const abort = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
  }, []);

  return { start, abort };
}
