"use client";

import { useEffect, useState } from "react";
import { authFetch, BASE_URL } from "@/lib/api";
import { OPERATION_LABELS, type Operation, type TaskDetail } from "@/lib/operations-tasks";
import type { ChatMessage, TaskProgressEntry, TaskProgressStatus, TaskProgressUpdate } from "@/lib/types";

const LIVE = new Set<TaskProgressStatus>(["pending", "in_progress", "awaiting_review", "revision_requested"]);
const TASK_STATUS: Partial<Record<string, TaskProgressStatus>> = {
  queued: "pending", pending: "pending", running: "in_progress", completed: "completed",
  failed: "failed", blocked: "blocked", cancelled: "cancelled", awaiting_review: "awaiting_review",
  revision_requested: "revision_requested", rejected: "rejected", approved: "approved", stale: "failed",
};
const HISTORY_STATUS: Partial<Record<string, TaskProgressStatus>> = {
  queued: "pending", retry_requested: "pending", run_started: "in_progress",
  step_started: "in_progress", step_completed: "completed", step_failed: "failed",
  step_blocked: "blocked", run_completed: "completed", run_failed: "failed",
  run_awaiting_review: "awaiting_review", cancelled: "cancelled",
};

function utcTime(value: string) {
  return /(?:Z|[+-]\d{2}:?\d{2})$/.test(value) ? value : `${value}Z`;
}

function progressFromSnapshot(task: TaskDetail, step: Operation | undefined, prior?: TaskProgressEntry): TaskProgressEntry {
  const result = step ? task.steps[step] : undefined;
  const status = TASK_STATUS[result?.status ?? (task.review?.status || task.status)] ?? prior?.status ?? "pending";
  const elapsedMs = status === "completed" || status === "failed" || status === "blocked"
    ? result?.elapsed_ms
    : undefined;
  const detail = result?.message || result?.error || (step ? undefined : task.review?.feedback) || undefined;
  const history: TaskProgressUpdate[] = [];
  for (const event of task.history) {
    if (event.step !== step) continue;
    const eventStatus = event.type === "review_decided" && event.status
      ? TASK_STATUS[event.status]
      : HISTORY_STATUS[event.type];
    if (eventStatus) history.push({
      status: eventStatus, at: utcTime(event.timestamp), detail: event.error_code, elapsedMs: event.elapsed_ms,
    });
  }
  if (history.length === 0 && prior) history.push(...prior.history);
  if (history.at(-1)?.status !== status) {
    history.push({ status, detail, at: utcTime(task.updated_at), attempt: result?.attempts, elapsedMs });
  }
  return {
    id: step ? `operations:${task.id}:${step}` : `operations:${task.id}`,
    kind: step ? "step" : "task",
    label: prior?.label ?? (step ? OPERATION_LABELS[step] : "运营任务"),
    status, detail, history, taskId: task.id, step,
    updatedAt: history.at(-1)?.at ?? utcTime(task.updated_at),
    attempt: result?.attempts,
    elapsedMs,
  };
}

export function useOperationProgress(messages: ChatMessage[]) {
  const [snapshots, setSnapshots] = useState<Record<string, TaskDetail>>({});
  const lastMessageForTask = new Map<string, { messageId: string; status: TaskProgressStatus }>();
  for (const message of messages) {
    for (const entry of message.taskProgress ?? []) {
      if (entry.kind === "task" && entry.taskId) {
        lastMessageForTask.set(entry.taskId, { messageId: message.id, status: entry.status });
      }
    }
  }
  const tracked = [...lastMessageForTask]
    .filter(([, entry]) => LIVE.has(entry.status))
    .map(([id]) => id)
    .sort()
    .join(",");

  useEffect(() => {
    if (!tracked) return;
    const controller = new AbortController();
    let remaining = tracked.split(",");
    let timer: ReturnType<typeof setTimeout>;

    async function refresh() {
      if (!document.hidden) {
        const loaded = await Promise.all(remaining.map(async (id) => {
          try {
            const res = await authFetch(`${BASE_URL}/ecommerce/tasks/${encodeURIComponent(id)}`, {
              signal: controller.signal,
            });
            if (res.ok) return { id, task: await res.json() as TaskDetail };
            return { id, stop: res.status === 401 || res.status === 404 };
          } catch {
            return { id };
          }
        }));
        if (controller.signal.aborted) return;
        setSnapshots((previous) => {
          const next = { ...previous };
          let changed = false;
          for (const { id, task } of loaded) {
            if (task && previous[id]?.updated_at !== task.updated_at) {
              next[id] = task;
              changed = true;
            }
          }
          return changed ? next : previous;
        });
        remaining = loaded.filter(({ task, stop }) => !stop && (
          !task || LIVE.has(TASK_STATUS[task.status] ?? "pending")
        )).map(({ id }) => id);
      }
      if (remaining.length && !controller.signal.aborted) timer = setTimeout(refresh, 3000);
    }

    void refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [tracked]);

  return (message: ChatMessage) => {
    const entries = message.taskProgress;
    if (!entries?.length) return entries;
    const updated = new Map(entries.map((entry) => [entry.id, entry]));
    for (const entry of entries) {
      if (entry.kind !== "task" || !entry.taskId || lastMessageForTask.get(entry.taskId)?.messageId !== message.id) continue;
      const snapshot = snapshots[entry.taskId];
      if (!snapshot || Date.parse(utcTime(snapshot.updated_at)) < Date.parse(utcTime(entry.updatedAt))) continue;
      updated.set(entry.id, progressFromSnapshot(snapshot, undefined, entry));
      for (const step of Object.keys(OPERATION_LABELS) as Operation[]) {
        if (!snapshot.steps[step]) continue;
        const id = `operations:${snapshot.id}:${step}`;
        const current = progressFromSnapshot(snapshot, step, updated.get(id));
        updated.set(id, current);
        const listing = step === "listing" ? updated.get(`listing:${snapshot.id}`) : undefined;
        if (listing?.status === "in_progress" && !LIVE.has(current.status)) {
          updated.set(listing.id, {
            ...listing, status: current.status, updatedAt: current.updatedAt,
            detail: current.detail ?? (current.status === "completed" ? "草稿已生成" : undefined),
            history: [...listing.history, { status: current.status, at: current.updatedAt, detail: current.detail }],
          });
        }
      }
    }
    return [...updated.values()];
  };
}
