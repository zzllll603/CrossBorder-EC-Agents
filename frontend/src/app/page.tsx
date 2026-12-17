"use client";

import { useCallback, useEffect, useRef } from "react";
import Sidebar from "@/components/sidebar/Sidebar";
import ChatArea from "@/components/chat/ChatArea";
import { useChat } from "@/hooks/useChat";
import { useHistory } from "@/hooks/useHistory";
import { getChatState, getMessages } from "@/lib/api";
import { ChatMessage, ListingDecision } from "@/lib/types";
import AccountGate from "@/components/ecommerce/AccountGate";

export default function Home() {
  return <AccountGate>{(login, signOut) => <Workspace login={login} signOut={signOut} />}</AccountGate>;
}

function Workspace({ login, signOut }: { login: string; signOut: () => Promise<void> }) {
  const chat = useChat();
  const history = useHistory();
  const wasStreaming = useRef(false);
  const threadSelection = useRef(0);

  // 聊天结束后自动刷新历史列表
  useEffect(() => {
    if (wasStreaming.current && !chat.streaming) {
      // 延迟 500ms 等待后端保存完成
      const timer = setTimeout(() => history.refresh(), 500);
      return () => clearTimeout(timer);
    }
    wasStreaming.current = chat.streaming;
  }, [chat.streaming, history]);

  const handleSelectThread = useCallback(
    async (threadId: string) => {
      const selection = ++threadSelection.current;
      try {
        const [data, state] = await Promise.all([
          getMessages(threadId),
          getChatState(threadId).catch(() => null),
        ]);
        if (selection !== threadSelection.current) return;
        const msgs: ChatMessage[] = (data.messages || data || []).map(
          (m: Record<string, unknown>, idx: number) => ({
            id: (m.id as string) || `msg-${idx}`,
            role: (m.role as "user" | "assistant") || "assistant",
            content: (m.content as string) || "",
            source: m.source as string | undefined,
            toolCalls: m.toolCalls as ChatMessage["toolCalls"],
            taskProgress: m.taskProgress as ChatMessage["taskProgress"],
            timestamp: (typeof m.timestamp === "string" ? Date.parse(m.timestamp) : m.timestamp as number) || Date.now(),
          })
        );
        chat.loadThread(threadId, msgs, state?.interrupt_data);
      } catch {
        // 加载失败静默处理
      }
    },
    [chat]
  );

  const handleNewChat = useCallback(() => {
    threadSelection.current++;
    chat.newChat();
  }, [chat]);

  const handleDeleteThread = useCallback(
    (threadId: string) => {
      history.remove(threadId);
      if (threadId === chat.threadId) {
        handleNewChat();
      }
    },
    [history, chat.threadId, handleNewChat]
  );

  const handleSupplement = useCallback(
    (text: string) => {
      chat.resumeWith({ supplement: text });
    },
    [chat]
  );

  const handleApprove = useCallback(() => {
    chat.resumeWith({ decisions: [{ type: "approve" }] });
  }, [chat]);

  const handleReject = useCallback(() => {
    chat.resumeWith({ decisions: [{ type: "reject" }] });
  }, [chat]);

  const handleListingReview = (decision: ListingDecision, feedback: string) => {
    chat.resumeWith({ draft_id: chat.interruptData?.draft_id, decision, feedback });
  };

  return (
    <div className="flex h-dvh shrink-0 overflow-clip">
      <Sidebar
        conversations={history.conversations}
        activeThreadId={chat.threadId}
        searchQuery={history.searchQuery}
        onSearchChange={history.setSearchQuery}
        onNewChat={handleNewChat}
        onSelectThread={handleSelectThread}
        onDeleteThread={handleDeleteThread}
      />
      <ChatArea
        key={chat.threadId}
        messages={chat.messages}
        streaming={chat.streaming}
        thinking={chat.thinking}
        interrupted={chat.interrupted}
        interruptData={chat.interruptData}
        pendingQueue={chat.pendingQueue}
        phase={chat.phase}
        phaseLabel={chat.phaseLabel}
        onSend={chat.sendMessage}
        onSupplement={handleSupplement}
        onApprove={handleApprove}
        onReject={handleReject}
        onListingReview={handleListingReview}
        error={chat.error}
        login={login}
        signOut={signOut}
      />
    </div>
  );
}
