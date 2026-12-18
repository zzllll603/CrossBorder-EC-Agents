"use client";

import { useState } from "react";
import SimulatorWorkspace from "@/components/ecommerce/maintenance/workspace";
import { ChatMessage, InterruptData, ListingDecision } from "@/lib/types";
import ListingReview from "@/components/interrupt/ListingReview";
import OperationsLibrary from "@/components/ecommerce/OperationsLibrary";
import MarketOperations from "@/components/ecommerce/MarketOperations";
import OperationsCenter from "@/components/ecommerce/OperationsCenter";
import OperationsTasks from "@/components/ecommerce/OperationsTasks";
import MessageList from "./MessageList";
import WelcomeScreen from "./WelcomeScreen";
import InputBar from "./InputBar";
import ThinkingIndicator from "./ThinkingIndicator";
import HarnessPhaseBar from "./HarnessPhaseBar";
import ToolCallToggle from "@/components/common/ToolCallToggle";
import InterruptBanner from "@/components/interrupt/InterruptBanner";

interface Props {
  messages: ChatMessage[];
  streaming: boolean;
  thinking: boolean;
  interrupted: boolean;
  interruptData: InterruptData | null;
  pendingQueue: string[];
  phase: string;
  phaseLabel: string;
  onSend: (msg: string) => void;
  onSupplement: (text: string) => void;
  onApprove: () => void;
  onReject: () => void;
  onListingReview: (decision: ListingDecision, feedback: string) => void;
  error: string | null;
  login: string;
  signOut: () => Promise<void>;
}

export default function ChatArea({
  messages,
  streaming,
  thinking,
  interrupted,
  interruptData,
  pendingQueue,
  phase,
  phaseLabel,
  onSend,
  onSupplement,
  onApprove,
  onReject,
  onListingReview,
  error,
  login,
  signOut,
}: Props) {
  const [showToolCalls, setShowToolCalls] = useState(true);
  const [view, setView] = useState<"chat" | "knowledge" | "listings" | "market" | "tasks" | "maintenance" | "operations">("chat");
  const hasMessages = messages.length > 0;

  return (
    <main className="flex min-h-0 min-w-0 flex-1 flex-col bg-gray-50/50">
      {/* 顶部工具栏 */}
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-gray-200 bg-white px-6 py-2">
        <nav aria-label="运营工作区" className="flex flex-wrap gap-1">
          {([["chat", "运营对话"], ["tasks", "运营任务"], ["operations", "经营工作台"], ["knowledge", "产品知识库"],
            ["market", "数据与规则"], ["listings", "已批准 Listing"], ["maintenance", "商品数据维护"]] as const).map(([key, label]) =>
            <button key={key} onClick={() => setView(key)} aria-current={view === key ? "page" : undefined}
              className={`rounded-md px-3 py-2 text-sm ${view === key ? "bg-blue-50 font-medium text-blue-800" : "text-gray-600 hover:bg-gray-50"}`}>
              {label}
            </button>
          )}
        </nav>
        <div className="flex shrink-0 items-center gap-2 text-xs">
          {view === "chat" && hasMessages && <ToolCallToggle show={showToolCalls} onToggle={setShowToolCalls} />}
          <span className="hidden max-w-28 truncate text-gray-600 md:inline">{login}</span>
          <button className="rounded-md px-2 py-2 text-gray-700 hover:bg-gray-50"
            onClick={() => void signOut().catch(() => undefined)}>退出</button>
        </div>
      </div>

      {view === "operations" ? <OperationsCenter /> : view === "market" ? <MarketOperations /> : view === "tasks" ? <OperationsTasks /> :
        view === "maintenance" ? <SimulatorWorkspace /> :
        view !== "chat" ? <OperationsLibrary key={view} mode={view} onManageProducts={() => setView("maintenance")} /> : <>

      {/* Harness 阶段指示器 */}
      <HarnessPhaseBar phase={phase} phaseLabel={phaseLabel} visible={streaming || interrupted} />

      {/* 消息区域 / 欢迎页 */}
      {hasMessages ? (
        <MessageList
          messages={messages}
          streaming={streaming}
          showToolCalls={showToolCalls}
        />
      ) : (
        <WelcomeScreen onPromptClick={onSend} />
      )}

      {/* 深度思考动画 */}
      {thinking && <ThinkingIndicator visible={thinking} />}

      {/* 中断交互区 */}
      {interrupted && interruptData?.interrupt_type === "listing_review" ? (
        <ListingReview key={interruptData.draft_id} data={interruptData} busy={streaming} onDecision={onListingReview} />
      ) : interrupted && interruptData && (
        <InterruptBanner
          data={interruptData}
          onSupplement={onSupplement}
          onApprove={onApprove}
          onReject={onReject}
        />
      )}

      {/* 输入区 */}
      {error && <p role="alert" className="mx-6 text-sm text-red-700">{error}</p>}
      <InputBar onSend={onSend} disabled={interrupted} queued={pendingQueue.length} />
      </>}
    </main>
  );
}
