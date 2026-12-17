"use client";

import { useState, useCallback, useRef, useEffect } from "react";
import { v4 as uuidv4 } from "uuid";
import { ChatMessage, ToolCallInfo, SSEEvent, InterruptData, TaskProgressEntry } from "@/lib/types";
import { streamChat, resumeChat } from "@/lib/api";
import { useSSE } from "./useSSE";

const USERNAME = "运营人员";

export type HarnessPhase = "idle" | "thinking" | "planning" | "executing" | "reviewing" | "done";

export function useChat() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [streaming, setStreaming] = useState(false);
  const [thinking, setThinking] = useState(false);
  const [interrupted, setInterrupted] = useState(false);
  const [interruptData, setInterruptData] = useState<InterruptData | null>(null);
  const [threadId, setThreadId] = useState<string>(uuidv4());
  const [error, setError] = useState<string | null>(null);
  const [phase, setPhase] = useState<HarnessPhase>("idle");
  const [phaseLabel, setPhaseLabel] = useState("");
  const [pendingQueue, setPendingQueue] = useState<string[]>([]);

  const assistantMsgRef = useRef<string>("");
  const assistantIdRef = useRef<string>(uuidv4());
  const assistantTimestampRef = useRef(Date.now());
  const taskProgressRef = useRef<TaskProgressEntry[]>([]);
  const toolCallsRef = useRef<ToolCallInfo[]>([]);
  const currentToolIdRef = useRef<string>("");
  const pendingQueueRef = useRef<string[]>([]);

  const resetAssistantState = useCallback(() => {
    assistantIdRef.current = uuidv4();
    assistantTimestampRef.current = Date.now();
    assistantMsgRef.current = "";
    taskProgressRef.current = [];
    toolCallsRef.current = [];
    currentToolIdRef.current = "";
  }, []);

  const updateAssistantMessage = useCallback(() => {
    const updated: ChatMessage = {
      id: assistantIdRef.current,
      role: "assistant",
      content: assistantMsgRef.current,
      toolCalls: toolCallsRef.current,
      taskProgress: taskProgressRef.current,
      timestamp: assistantTimestampRef.current,
    };
    setMessages((prev) => {
      if (!prev.some((message) => message.id === updated.id)) return [...prev, updated];
      return prev.map((message) => message.id === updated.id ? updated : message);
    });
  }, []);

  const handleEvent = useCallback(
    (event: SSEEvent) => {
      switch (event.type) {
        case "assistant_start":
          assistantIdRef.current = event.messageId;
          assistantTimestampRef.current = Date.parse(event.timestamp) || Date.now();
          assistantMsgRef.current = event.content;
          toolCallsRef.current = event.toolCalls;
          taskProgressRef.current = event.taskProgress;
          if (event.content || event.toolCalls.length || event.taskProgress.length) updateAssistantMessage();
          break;

        case "task_progress": {
          if (event.messageId !== assistantIdRef.current) break;
          const previous = taskProgressRef.current;
          taskProgressRef.current = previous.some((entry) => entry.id === event.entry.id)
            ? previous.map((entry) => entry.id === event.entry.id ? event.entry : entry)
            : [...previous, event.entry];
          updateAssistantMessage();
          break;
        }

        case "token":
          assistantMsgRef.current += event.content;
          updateAssistantMessage();
          break;

        case "tool_start": {
          const tc: ToolCallInfo = {
            id: event.id,
            name: event.name,
            args: "",
            status: "running",
          };
          toolCallsRef.current = [...toolCallsRef.current, tc];
          currentToolIdRef.current = event.id;
          updateAssistantMessage();
          break;
        }

        case "tool_args": {
          toolCallsRef.current = toolCallsRef.current.map((tc) =>
            tc.id === (event.id || currentToolIdRef.current)
              ? { ...tc, args: tc.args + event.args }
              : tc
          );
          updateAssistantMessage();
          break;
        }

        case "tool_result": {
          toolCallsRef.current = toolCallsRef.current.map((tc) =>
            (event.id ? tc.id === event.id : tc.name === event.name && tc.status === "running")
              ? { ...tc, result: event.content, status: event.status ?? "done" }
              : tc
          );
          updateAssistantMessage();
          break;
        }

        case "tool_end": {
          toolCallsRef.current = toolCallsRef.current.map((tc) =>
            tc.id === event.id ? { ...tc, status: event.status ?? "done" } : tc
          );
          updateAssistantMessage();
          break;
        }

        case "interrupt":
          setInterrupted(true);
          setInterruptData(event);
          break;

        case "thinking":
          if (event.status === "start") {
            setThinking(true);
            setPhase("thinking");
            setPhaseLabel("💭 深度思考中");
          } else {
            setThinking(false);
          }
          break;

        case "phase":
          setPhase(event.phase as HarnessPhase);
          setPhaseLabel(event.label);
          break;

        case "error":
          setError(event.message);
          break;
        case "done":
          setStreaming(false);
          setThinking(false);
          if (event.interrupted) {
            setInterrupted(true);
            setPhase("reviewing");
            setPhaseLabel("等待人工审核");
            break;
          }
          setInterrupted(false);
          setInterruptData(null);
          setPhase("done");
          setPhaseLabel("✅ 完成");
          break;
      }
    },
    [updateAssistantMessage]
  );

  const { start, abort } = useSSE({
    onEvent: handleEvent,
    onError: (err) => {
      setError(err.message);
      setStreaming(false);
    },
    onComplete: () => {
      setStreaming(false);
    },
  });

  // 实际的发送逻辑（非排队）
  const doSend = useCallback(
    (content: string) => {
      setError(null);
      setInterrupted(false);
      setInterruptData(null);
      setThinking(false);
      setPhase("idle");
      setPhaseLabel("");
      resetAssistantState();

      const userMsg: ChatMessage = {
        id: uuidv4(),
        role: "user",
        content: content.trim(),
        timestamp: Date.now(),
      };
      setMessages((prev) => [...prev, userMsg]);
      setStreaming(true);

      start((onChunk, signal) =>
        streamChat(
          {
            message: content.trim(),
            thread_id: threadId,
            username: USERNAME,
          },
          onChunk,
          signal
        )
      );
    },
    [threadId, start, resetAssistantState]
  );

  const sendMessage = useCallback(
    (content: string) => {
      if (!content.trim() || interrupted) return;

      if (streaming) {
        // 正在回答：加入排队队列，回答完后自动发送
        const q = [...pendingQueueRef.current, content.trim()];
        pendingQueueRef.current = q;
        setPendingQueue(q);
        return;
      }

      doSend(content.trim());
    },
    [streaming, interrupted, doSend]
  );

  useEffect(() => {
    if (streaming || interrupted || error || !pendingQueueRef.current.length) return;
    const next = pendingQueueRef.current.shift();
    setPendingQueue([...pendingQueueRef.current]);
    if (next) doSend(next);
  }, [streaming, interrupted, error, doSend]);

  const resumeWith = useCallback(
    (resumeData: Record<string, unknown>) => {
      if (streaming) return;
      setError(null);
      setStreaming(true);
      resetAssistantState();

      start((onChunk, signal) =>
        resumeChat(
          { thread_id: threadId, resume_data: resumeData },
          onChunk,
          signal
        )
      );
    },
    [threadId, start, resetAssistantState, streaming]
  );

  const newChat = useCallback(() => {
    abort();
    setMessages([]);
    setStreaming(false);
    setThinking(false);
    setInterrupted(false);
    setInterruptData(null);
    setError(null);
    setPhase("idle");
    setPhaseLabel("");
    setThreadId(uuidv4());
    setPendingQueue([]);
    pendingQueueRef.current = [];
    resetAssistantState();
  }, [abort, resetAssistantState]);

  const loadThread = useCallback(
    (id: string, msgs: ChatMessage[], pending: InterruptData | null = null) => {
      abort();
      setThreadId(id);
      setMessages(msgs);
      setStreaming(false);
      setInterrupted(Boolean(pending));
      setInterruptData(pending);
      setThinking(false);
      setPhase(pending ? "reviewing" : "idle");
      setPhaseLabel(pending ? "等待人工审核" : "");
      setPendingQueue([]);
      pendingQueueRef.current = [];
      setError(null);
      resetAssistantState();
    },
    [abort, resetAssistantState]
  );

  return {
    messages,
    streaming,
    thinking,
    interrupted,
    interruptData,
    threadId,
    error,
    pendingQueue,
    phase,
    phaseLabel,
    sendMessage,
    resumeWith,
    newChat,
    loadThread,
    abort,
  };
}
