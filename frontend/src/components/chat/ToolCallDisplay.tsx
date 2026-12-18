"use client";

import { useState } from "react";
import { ChevronDown, ChevronRight, Wrench, CheckCircle, Loader2, XCircle } from "lucide-react";
import type { TaskProgressEntry, ToolCallInfo } from "@/lib/types";
import { parseToolJson } from "@/lib/tool-calls";

type ListingAction = TaskProgressEntry["listingAction"];

interface Props {
  toolCall: ToolCallInfo;
  listingAction?: ListingAction;
}

const subagentNames: Record<string, string> = {
  competitor: "竞品分析",
  keyword: "关键词调研",
  "business": "经营分析", "advertising": "广告优化", "inventory": "库存分析", "profit": "利润分析",
  "review-analyst": "评论分析",
};

const previousDraftAssignment = /\bprevious_draft_id\b[`"']?\s*[:：=]\s*[`"']?[a-f0-9]{64}\b/i;

function listingActionFromArgs(args: Record<string, unknown> | undefined): ListingAction {
  if (args?.subagent_type !== "listing") return undefined;
  return typeof args.description === "string" && previousDraftAssignment.test(args.description)
    ? "revision"
    : "initial";
}

export function listingDelegationAction(args: string): ListingAction {
  return listingActionFromArgs(parseToolJson(args));
}

export function delegationLabel(args: string, listingAction?: ListingAction) {
  const task = parseToolJson(args);
  const action = listingAction ?? listingActionFromArgs(task);
  if (action) return action === "revision" ? "委派 Listing 重修" : "委派 Listing 首稿";
  const subagent = task?.subagent_type;
  if (typeof subagent === "string") {
    return `委派给 ${subagentNames[subagent] ?? subagent}`;
  }
  return "委派子智能体";
}

export function hasInvalidListingRevision(toolCall: ToolCallInfo, listingAction?: ListingAction) {
  if (!toolCall.result || toolCall.status === "running") return false;
  if (toolCall.name === "draft_listing") {
    return parseToolJson(toolCall.result)?.error === "INVALID_REVISION";
  }
  return toolCall.name === "task"
    && (listingAction ?? listingDelegationAction(toolCall.args)) === "revision"
    && /\bINVALID_REVISION\b/.test(toolCall.result);
}

export default function ToolCallDisplay({ toolCall, listingAction }: Props) {
  const [expanded, setExpanded] = useState(false);
  const failed = toolCall.status === "error" || hasInvalidListingRevision(toolCall, listingAction);

  const statusIcon =
    toolCall.status === "running" ? (
      <Loader2 aria-label="执行中" size={13} className="text-blue-500 motion-safe:animate-spin" />
    ) : failed ? (
      <XCircle aria-label="失败" size={13} className="text-red-600" />
    ) : (
      <CheckCircle aria-label="已完成" size={13} className="text-green-600" />
    );

  return (
    <div className="my-1.5 border border-gray-200 rounded-lg overflow-hidden text-xs">
      <button
        onClick={() => setExpanded(!expanded)}
        className="w-full flex items-center gap-2 px-3 py-2 bg-gray-50 hover:bg-gray-100 transition-colors"
      >
        {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        <Wrench size={13} className="text-gray-500" />
        <span className="font-medium text-gray-700">
          {toolCall.name === "task" ? delegationLabel(toolCall.args, listingAction) : toolCall.name}
        </span>
        <span className="ml-auto">{statusIcon}</span>
      </button>
      {expanded && (
        <div className="px-3 py-2 space-y-2 border-t border-gray-100">
          {toolCall.args && (
            <div>
              <span className="text-gray-400 font-medium">参数:</span>
              <pre className="mt-1 p-2 bg-gray-900 text-gray-100 rounded text-[11px] overflow-x-auto whitespace-pre-wrap">
                {formatJSON(toolCall.args)}
              </pre>
            </div>
          )}
          {toolCall.result && (
            <div>
              <span className="text-gray-400 font-medium">结果:</span>
              <pre className="mt-1 p-2 bg-gray-900 text-gray-100 rounded text-[11px] overflow-x-auto whitespace-pre-wrap max-h-40 overflow-y-auto">
                {formatJSON(toolCall.result)}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function formatJSON(str: string): string {
  try {
    return JSON.stringify(JSON.parse(str), null, 2);
  } catch {
    return str;
  }
}
