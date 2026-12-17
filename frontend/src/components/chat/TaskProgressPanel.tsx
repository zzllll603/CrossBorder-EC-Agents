import {
  CheckCircle2, ChevronRight, Circle, Clock3, ListChecks, Loader2, XCircle,
} from "lucide-react";
import { simulatorSourceLabel } from "@/lib/marketplaces";
import { parseToolJson } from "@/lib/tool-calls";
import type { TaskProgressEntry, ToolCallInfo } from "@/lib/types";

const statusLabels = {
  pending: "待执行",
  in_progress: "执行中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  blocked: "已阻塞",
  awaiting_review: "待审核",
  revision_requested: "待修改",
  rejected: "已拒绝",
  approved: "已批准",
  interrupted: "已暂停",
} satisfies Record<TaskProgressEntry["status"], string>;

const completedStatuses = new Set<TaskProgressEntry["status"]>(["completed", "approved"]);
const failedStatuses = new Set<TaskProgressEntry["status"]>(["failed", "rejected"]);
const waitingStatuses = new Set<TaskProgressEntry["status"]>([
  "blocked", "awaiting_review", "revision_requested", "interrupted",
]);
const historyEventLabels = new Map([
  ["规划中", "进入规划阶段"],
  ["执行中", "进入执行阶段"],
  ["审查中", "进入审查阶段"],
  ["正在审查", "开始结果审查"],
  ["生成 Listing", "开始生成 Listing"],
  ["校验 Listing", "开始校验 Listing"],
]);
const marketSourceLabels = new Map([
  ["auto", "自动选择来源"],
  ["demo", "内置样本"],
  ["import", "导入数据"],
  ["provider", "授权服务"],
]);

const timeFormat = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

function Status({ status, eventLabel }: { status: TaskProgressEntry["status"]; eventLabel?: string }) {
  let Icon = Circle;
  let color = "text-slate-600";
  const running = status === "in_progress" && eventLabel === undefined;
  if (completedStatuses.has(status)) {
    Icon = CheckCircle2;
    color = "text-emerald-700";
  } else if (failedStatuses.has(status)) {
    Icon = XCircle;
    color = "text-red-700";
  } else if (running) {
    Icon = Loader2;
    color = "text-blue-700";
  } else if (waitingStatuses.has(status)) {
    Icon = Clock3;
    color = "text-amber-800";
  }
  return (
    <span className={`inline-flex min-w-0 items-center gap-1 text-xs font-medium ${color}`}>
      <Icon aria-hidden="true" size={14} className={running ? "shrink-0 motion-safe:animate-spin" : "shrink-0"} />
      {eventLabel ?? statusLabels[status]}
    </span>
  );
}

function ProgressTime({ value }: { value: string }) {
  const time = new Date(value);
  if (!Number.isFinite(time.getTime())) return null;
  return (
    <time dateTime={time.toISOString()} title={time.toLocaleString("zh-CN")} className="tabular-nums">
      {timeFormat.format(time)}
    </time>
  );
}

function timing(attempt?: number, elapsedMs?: number) {
  const parts = [];
  if (attempt !== undefined && attempt > 0) parts.push(`第 ${attempt} 次尝试`);
  if (elapsedMs !== undefined && elapsedMs >= 0) {
    parts.push(elapsedMs < 1000 ? `${Math.round(elapsedMs)} 毫秒` : `${(elapsedMs / 1000).toFixed(1)} 秒`);
  }
  return parts.join(" · ");
}

function toolContext(call: ToolCallInfo, result?: Record<string, unknown>) {
  const args = parseToolJson(call.args);
  const marketplace = result?.marketplace ?? args?.marketplace;
  const source = result?.source ?? args?.source;
  const scope = typeof marketplace === "string" ? marketplace : "";
  const origin = source === "simulator" ? simulatorSourceLabel(scope)
    : typeof source === "string" ? marketSourceLabels.get(source) : undefined;
  const products = Array.isArray(args?.asins) ? args.asins.filter((id) => typeof id === "string").join("、") : args?.sku;
  const query = args?.query;
  return [scope, origin, products, query].filter((value) => typeof value === "string" && value).join(" · ");
}

function historyLabel(entry: TaskProgressEntry, index: number, call?: ToolCallInfo, result?: Record<string, unknown>) {
  const { status, detail } = entry.history[index];
  if (status === "in_progress") {
    if (entry.kind === "delegation") {
      const previous = entry.history[index - 1];
      return detail && previous?.status === "in_progress" && !previous.detail ? "收到委派参数" : "发起委派";
    }
    if (entry.kind === "phase" || entry.kind === "listing") {
      return detail ? historyEventLabels.get(detail) ?? detail : `开始${entry.label}`;
    }
    return entry.kind === "plan" ? "开始执行计划步骤" : `开始${entry.label}`;
  }
  if (status === "completed") {
    if (entry.kind === "delegation") return call?.result === "" ? "子智能体返回空结果" : "收到子智能体返回";
    if (entry.id === "phase") return "本轮执行结束";
    if (entry.kind === "phase" || entry.kind === "listing") return detail || `${entry.label}已完成`;
    if (entry.kind === "plan") return "计划步骤已完成";
    if (result?.status === "no_indexed_evidence") return "未检索到知识库资料";
    if (call?.name === "search_reviews") {
      if (typeof result?.sample_size !== "number") return "收到评论查询结果";
      return result.sample_size === 0 ? "未查到商品评论" : `查到 ${result.sample_size} 条评论`;
    }
    return call ? `收到${entry.label}结果` : `${entry.label}已完成`;
  }
  if (status === "failed") {
    if (result?.error === "NO_IMPORTED_MARKET_DATA") return "没有可用的导入数据";
    return entry.kind === "delegation" ? "委派失败" : `${entry.label}失败`;
  }
  return statusLabels[status];
}

export default function TaskProgressPanel({ entries, toolCalls }: { entries: TaskProgressEntry[]; toolCalls: ToolCallInfo[] }) {
  if (!entries.length) return null;
  const completed = entries.filter(({ status }) => completedStatuses.has(status)).length;
  const failed = entries.filter(({ status }) => status === "failed").length;
  const callsByEntry = new Map(toolCalls.map((call) => [`${call.name === "task" ? "delegation" : "tool"}:${call.id}`, call]));
  return (
    <section aria-label="任务进度" className="mb-3 min-w-0 rounded-xl border border-slate-200 bg-slate-50/70">
      <header className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-slate-200 px-3 py-2">
        <p className="flex items-center gap-2 text-sm font-semibold text-slate-800">
          <ListChecks aria-hidden="true" size={16} className="text-blue-700" />
          任务进度
        </p>
        <span className="text-xs text-slate-600" aria-live="polite">
          已完成 {completed}/{entries.length}
          {failed > 0 && <span className="text-red-700"> · 失败 {failed}</span>}
        </span>
      </header>
      <ul className="divide-y divide-slate-200">
        {entries.map((entry) => {
          const duration = timing(entry.attempt, entry.elapsedMs);
          const call = callsByEntry.get(entry.id);
          const result = call && entry.kind === "step" ? parseToolJson(call.result) : undefined;
          const context = call && entry.kind === "step" ? toolContext(call, result) : undefined;
          return (
            <li key={entry.id} className="px-3 py-2">
              <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
                <p className="min-w-0 break-words text-sm font-medium text-slate-800">{entry.label}</p>
                <Status status={entry.status} />
              </div>
              <div className="mt-0.5 flex flex-wrap gap-x-2 gap-y-0.5 text-xs text-slate-600">
                <ProgressTime value={entry.updatedAt} />
                {duration && <span>{duration}</span>}
                {entry.kind === "task" && entry.taskId && <span className="break-all">任务 ID {entry.taskId}</span>}
              </div>
              {context && <p className="mt-1 break-words text-xs text-slate-600">{context}</p>}
              {entry.detail && (
                <p className="mt-1 whitespace-pre-wrap break-words text-xs leading-relaxed text-slate-700">
                  {entry.detail}
                </p>
              )}
              {entry.history.length > 1 && (
                <details className="group mt-1.5">
                  <summary className="flex w-fit cursor-pointer list-none items-center gap-1 rounded py-0.5 text-xs font-medium text-blue-700 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-600 [&::-webkit-details-marker]:hidden">
                    <ChevronRight aria-hidden="true" size={13} className="group-open:rotate-90" />
                    历史更新（{entry.history.length}）
                  </summary>
                  <ol className="ml-1.5 mt-1 space-y-2 border-l border-slate-300 pb-1 pl-3">
                    {entry.history.map((update, index) => {
                      const updateDuration = timing(update.attempt, update.elapsedMs);
                      const latest = index === entry.history.length - 1;
                      const eventLabel = historyLabel(entry, index, latest ? call : undefined, latest ? result : undefined);
                      const detail = update.detail;
                      const showDetail = detail && detail !== entry.detail && detail !== eventLabel
                        && !((entry.kind === "phase" || entry.kind === "listing") && historyEventLabels.has(detail));
                      return (
                        <li key={`${update.at}-${index}`} className="text-xs text-slate-600">
                          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                            <ProgressTime value={update.at} />
                            <Status status={update.status} eventLabel={eventLabel} />
                            {updateDuration && <span>{updateDuration}</span>}
                          </div>
                          {showDetail && (
                            <p className="mt-0.5 whitespace-pre-wrap break-words">{detail}</p>
                          )}
                        </li>
                      );
                    })}
                  </ol>
                </details>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
