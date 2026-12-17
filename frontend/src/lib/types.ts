// ===== SSE 事件类型 =====
export interface SSETokenEvent {
  type: "token";
  content: string;
  source: "main" | "analyst" | "order";
}

export interface SSEToolStartEvent {
  type: "tool_start";
  name: string;
  id: string;
}

export interface SSEToolArgsEvent {
  type: "tool_args";
  id?: string;
  args: string;
}

export interface SSEToolResultEvent {
  type: "tool_result";
  id?: string;
  name: string;
  content: string;
  status?: "done" | "error";
}

export interface SSEToolEndEvent {
  type: "tool_end";
  id: string;
  status?: "done" | "error";
}

export interface SSEInterruptEvent extends InterruptData {
  type: "interrupt";
}

export interface SSEDoneEvent {
  type: "done";
  thread_id: string;
  interrupted: boolean;
}

export interface SSEThinkingEvent {
  type: "thinking";
  status: "start" | "end";
}

export interface SSETodoUpdateEvent {
  type: "todo_update";
  phase?: string;
  todos?: { id: string; content: string; status: string }[];
  status_change?: string;
  // legacy fields
  tool?: string;
  args?: string;
  result?: string;
}

export interface SSEPhaseEvent {
  type: "phase";
  phase: "thinking" | "planning" | "executing" | "reviewing" | "done";
  label: string;
}

export type TaskProgressStatus = "pending" | "in_progress" | "completed" | "failed" | "cancelled"
  | "blocked" | "awaiting_review" | "revision_requested" | "rejected" | "approved" | "interrupted";

export interface TaskProgressUpdate {
  status: TaskProgressStatus;
  at: string;
  detail?: string;
  attempt?: number;
  elapsedMs?: number;
}

export interface TaskProgressEntry {
  id: string;
  kind: "phase" | "plan" | "delegation" | "task" | "step" | "listing";
  label: string;
  status: TaskProgressStatus;
  updatedAt: string;
  detail?: string;
  taskId?: string;
  step?: string;
  subagentType?: string;
  listingAction?: "initial" | "revision";
  attempt?: number;
  elapsedMs?: number;
  history: TaskProgressUpdate[];
}

export interface SSEAssistantStartEvent {
  type: "assistant_start";
  messageId: string;
  content: string;
  toolCalls: ToolCallInfo[];
  taskProgress: TaskProgressEntry[];
  timestamp: string;
}

export interface SSETaskProgressEvent {
  type: "task_progress";
  messageId: string;
  entry: TaskProgressEntry;
}

export type SSEEvent =
  | SSEAssistantStartEvent
  | SSETaskProgressEvent
  | SSETokenEvent
  | SSEToolStartEvent
  | SSEToolArgsEvent
  | SSEToolResultEvent
  | SSEToolEndEvent
  | SSEInterruptEvent
  | SSEDoneEvent
  | SSEThinkingEvent
  | SSETodoUpdateEvent
  | SSEPhaseEvent
  | { type: "error"; message: string };

export type ListingContent = { title?: string; bullets?: string[]; description?: string };
export type ListingDecision = "approve" | "revise" | "reject";

// ===== 中断数据 =====
export interface InterruptData {
  interrupt_type: string;
  draft_id?: string;
  sku?: string;
  marketplace?: string;
  content?: ListingContent;
  validation?: { passed: boolean; issues: string[]; attempts: number };
  allowed_decisions?: ListingDecision[];
  // order_info_supplement
  extracted_data?: Record<string, unknown>;
  missing_fields?: string[];
  message?: string;
  // hitl_approval
  order_data?: Record<string, unknown>;
  tool_name?: string;
  tool_args?: Record<string, unknown>;
}

// ===== 消息类型 =====
export interface ToolCallInfo {
  id: string;
  name: string;
  args: string;
  result?: string;
  status: "running" | "done" | "error";
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  source?: string;
  toolCalls?: ToolCallInfo[];
  taskProgress?: TaskProgressEntry[];
  timestamp: number;
}

// ===== 会话历史 =====
export interface Conversation {
  thread_id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

// ===== 请求/响应 =====
export interface ChatRequest {
  message: string;
  thread_id: string;
  username: string;
}

export interface ResumeRequest {
  thread_id: string;
  resume_data: Record<string, unknown>;
}

// ===== 功能卡片 =====
export interface CapabilityCard {
  icon: string;
  title: string;
  description: string;
  prompt: string;
}
