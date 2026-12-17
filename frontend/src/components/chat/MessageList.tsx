"use client";

import { useLayoutEffect, useRef } from "react";
import { ChatMessage } from "@/lib/types";
import { useOperationProgress } from "@/hooks/useOperationProgress";
import MessageBubble from "./MessageBubble";

interface Props {
  messages: ChatMessage[];
  streaming: boolean;
  showToolCalls: boolean;
}

export default function MessageList({ messages, streaming, showToolCalls }: Props) {
  const progressForMessage = useOperationProgress(messages);
  const containerRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const followLatest = useRef(true);
  const lastScrollTop = useRef(0);

  useLayoutEffect(() => {
    const viewport = containerRef.current;
    const content = contentRef.current;
    if (!viewport || !content) return;

    // 工具卡片、流式正文和审核面板都可能改变可滚动范围。
    const scrollToLatest = () => {
      if (!followLatest.current) return;
      viewport.scrollTop = viewport.scrollHeight;
      lastScrollTop.current = viewport.scrollTop;
    };
    const observer = new ResizeObserver(scrollToLatest);
    observer.observe(content);
    observer.observe(viewport);
    scrollToLatest();
    return () => observer.disconnect();
  }, []);

  return (
    <div
      ref={containerRef}
      onScroll={({ currentTarget }) => {
        const { scrollHeight, scrollTop, clientHeight } = currentTarget;
        const scrolledUp = scrollTop < lastScrollTop.current;
        lastScrollTop.current = scrollTop;
        if (scrollHeight - scrollTop - clientHeight < 80) {
          followLatest.current = true;
        } else if (scrolledUp) {
          followLatest.current = false;
        }
      }}
      className="min-h-0 flex-1 overflow-y-auto overscroll-y-contain"
    >
      <div ref={contentRef} className="space-y-4 px-6 py-4">
        {messages.map((msg, idx) => (
          <MessageBubble
            key={msg.id}
            message={msg}
            taskProgress={progressForMessage(msg)}
            isStreaming={streaming && idx === messages.length - 1 && msg.role === "assistant"}
            showToolCalls={showToolCalls}
          />
        ))}
      </div>
    </div>
  );
}
