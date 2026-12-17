"use client";

import { Bot, User } from "lucide-react";
import { ChatMessage, TaskProgressEntry } from "@/lib/types";
import ToolCallDisplay, { delegationLabel, hasInvalidListingRevision, listingDelegationAction } from "./ToolCallDisplay";
import TaskProgressPanel from "./TaskProgressPanel";
import AssistantMarkdown from "./AssistantMarkdown";

interface Props {
  message: ChatMessage;
  taskProgress?: TaskProgressEntry[];
  isStreaming?: boolean;
  showToolCalls?: boolean;
}

export default function MessageBubble({
  message,
  taskProgress,
  isStreaming,
  showToolCalls = true,
}: Props) {
  const isUser = message.role === "user";
  const calls = message.toolCalls ?? [];
  const delegations = calls.filter((call) => call.name === "task");
  const delegatedCalls = new Map(delegations.map((call) => [`delegation:${call.id}`, call]));
  const storedProgress = taskProgress ?? message.taskProgress;
  // Existing conversations recorded delegation as tool calls before progress was stored.
  const entries = (storedProgress?.length ? storedProgress : delegations.map<TaskProgressEntry>((call) => ({
    id: `delegation:${call.id}`, kind: "delegation", label: delegationLabel(call.args),
    status: call.status === "done" ? "completed" : call.status === "error" ? "failed" : "interrupted",
    updatedAt: "", history: [],
  }))).map((entry) => {
    const call = delegatedCalls.get(entry.id);
    if (!call) return entry;
    const action = entry.listingAction ?? listingDelegationAction(call.args);
    if (!action) return entry;
    const invalid = (entry.status === "completed" || !(storedProgress?.length))
      && hasInvalidListingRevision(call, action);
    return {
      ...entry, listingAction: action, label: delegationLabel(call.args, action),
      ...(invalid ? { status: "failed" as const, detail: "重修请求被拒绝（INVALID_REVISION）" } : {}),
    };
  });
  const listingActions = new Map(entries.flatMap((entry) => entry.listingAction
    ? [[entry.id, entry.listingAction] as const] : []));

  return (
    <div
      className={`flex gap-3 animate-fade-in ${isUser ? "justify-end" : "justify-start"}`}
    >
      {!isUser && (
        <div className="w-8 h-8 rounded-full bg-blue-100 flex items-center justify-center shrink-0 mt-1">
          <Bot size={16} className="text-blue-600" />
        </div>
      )}

      <div
        className={`${entries.length && !isUser ? "w-full max-w-[min(90%,58rem)]" : "max-w-[75%]"} min-w-0 rounded-2xl px-4 py-3 ${
          isUser
            ? "bg-[#2563EB] text-white rounded-br-md"
            : "bg-white border border-gray-200 text-gray-800 rounded-bl-md shadow-sm"
        }`}
      >
        {!isUser && <TaskProgressPanel entries={entries} toolCalls={calls} />}

        {/* 工具调用展示 */}
        {!isUser && showToolCalls && calls.length > 0 && (
          <div className="mb-2">
            {calls.map((tc) => (
              <ToolCallDisplay key={tc.id} toolCall={tc} listingAction={listingActions.get(`delegation:${tc.id}`)} />
            ))}
          </div>
        )}

        {/* 消息内容 */}
        {isUser ? (
          <p className="text-sm whitespace-pre-wrap">{message.content}</p>
        ) : (
          <AssistantMarkdown content={message.content} streaming={isStreaming} />
        )}

        {/* 来源标识 */}
        {!isUser && message.source && message.source !== "main" && (
          <div className="mt-2 pt-1.5 border-t border-gray-100">
            <span className="text-[10px] text-gray-400">
              来自: {message.source === "analyst" ? "采购分析专家" : "采购订单专家"}
            </span>
          </div>
        )}
      </div>

      {isUser && (
        <div className="w-8 h-8 rounded-full bg-gray-200 flex items-center justify-center shrink-0 mt-1">
          <User size={16} className="text-gray-600" />
        </div>
      )}
    </div>
  );
}
