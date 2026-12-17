"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ApprovalNotice } from "./PublishButton";
import { authFetch, BASE_URL } from "@/lib/api";
import { MARKETPLACES, simulatorSourceLabel, type Marketplace } from "@/lib/marketplaces";

const ENDPOINT = `${BASE_URL}/ecommerce/tasks`;
import { OPERATION_LABELS as STEPS, type Operation, type TaskSummary, type TaskDetail } from "@/lib/operations-tasks";

const STATUSES: Record<string, string> = {
  queued: "排队中", running: "执行中", awaiting_review: "待审核", completed: "已完成",
  failed: "失败", cancelled: "已取消", rejected: "已拒绝", revision_requested: "待修改",
  pending: "待执行", blocked: "等待依赖",
};
const EVENT_LABELS: Record<string, string> = {
  queued: "创建任务", run_started: "开始执行", step_started: "开始步骤", step_completed: "步骤完成",
  step_failed: "步骤失败", step_blocked: "等待依赖", retry_requested: "请求重试",
  review_decided: "保存审核结果", run_completed: "执行完成", run_awaiting_review: "等待审核",
  run_failed: "执行失败", cancelled: "取消任务",
};
const PAGE_SIZE = 20;
async function checked(response: Response) {
  if (response.ok) return response;
  const detail = (await response.json().catch(() => null))?.detail;
  if (typeof detail === "string") throw new Error(detail);
  if (Array.isArray(detail)) {
    const labels: Record<string, string> = {
      product_sku: "产品 SKU", asins: "竞品商品编号", seed_keywords: "种子关键词",
      marketplace: "站点", data_source: "数据来源", instructions: "Listing 要求",
    };
    const messages = detail.flatMap((item) => {
      if (typeof item?.msg !== "string") return [];
      const field = labels[item.loc?.[1]];
      return [field ? `${field}：${item.msg}` : item.msg];
    });
    if (messages.length) throw new Error(messages.join("；"));
  }
  throw new Error(`请求失败（${response.status}）`);
}

function words(value: FormDataEntryValue | null) {
  return [...new Set(String(value || "").split(/[,，\n]+/).map((item) => item.trim()).filter(Boolean))];
}

function dateTime(value: string) {
  return new Date(/Z$|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`).toLocaleString("zh-CN");
}

export default function OperationsTasks() {
  const [items, setItems] = useState<TaskSummary[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [operations, setOperations] = useState<Operation[]>(["competitors", "keywords", "reviews"]);
  const [marketplace, setMarketplace] = useState<Marketplace>("DE");
  const [page, setPage] = useState(0);
  const [hasNext, setHasNext] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const idempotency = useRef<{ key: string; body: string } | null>(null);
  const detailRequest = useRef(0);
  const listRequest = useRef(0);

  const loadList = useCallback(async (signal?: AbortSignal) => {
    const sequence = ++listRequest.current;
    const response = await checked(await authFetch(
      `${ENDPOINT}?limit=${PAGE_SIZE + 1}&offset=${page * PAGE_SIZE}`, { signal },
    ));
    const data = await response.json();
    if (signal?.aborted || sequence !== listRequest.current) return;
    setItems(data.items.slice(0, PAGE_SIZE));
    setHasNext(data.items.length > PAGE_SIZE);
  }, [page]);

  const loadDetail = useCallback(async (id: string, signal?: AbortSignal) => {
    const sequence = ++detailRequest.current;
    const response = await checked(await authFetch(`${ENDPOINT}/${id}`, { signal }));
    const data = await response.json();
    if (!signal?.aborted && sequence === detailRequest.current) setDetail(data);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    async function refresh() {
      try {
        await Promise.all([loadList(controller.signal), selected && loadDetail(selected, controller.signal)]);
      } catch (err) {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : String(err));
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void refresh();
    const timer = setInterval(() => { void refresh(); }, 2500);
    return () => { controller.abort(); clearInterval(timer); };
  }, [selected, loadList, loadDetail]);

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const sku = String(fields.get("sku") || "").trim();
    const body = JSON.stringify({
      marketplace: fields.get("marketplace"),
      data_source: fields.get("source"),
      operations,
      asins: words(fields.get("asins")),
      seed_keywords: words(fields.get("seeds")),
      product_sku: sku || null,
      instructions: String(fields.get("instructions") || "").trim(),
    });
    if (body !== idempotency.current?.body) idempotency.current = { body, key: crypto.randomUUID() };
    setBusy(true);
    setError("");
    try {
      const response = await checked(await authFetch(ENDPOINT, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": idempotency.current.key },
        body,
      }));
      const task = await response.json() as TaskDetail;
      idempotency.current = null;
      ++detailRequest.current;
      ++listRequest.current;
      setPage(0);
      setSelected(task.id);
      setDetail(task);
      setFeedback("");
      await loadList();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function act(action: "cancel" | "retry" | "review", decision?: string) {
    if (!detail) return;
    setBusy(true);
    setError("");
    try {
      const review = action === "review" && detail.draft;
      const response = await checked(await authFetch(`${ENDPOINT}/${detail.id}/${action}`, {
        method: "POST",
        ...(review ? {
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ draft_id: review.id, decision, feedback }),
        } : {}),
      }));
      const task = await response.json() as TaskDetail;
      ++detailRequest.current;
      setDetail(task);
      setFeedback("");
      await loadList();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function downloadReport(runId?: string) {
    if (!detail) return;
    try {
      const suffix = runId ? `?run_id=${encodeURIComponent(runId)}` : "";
      const response = await checked(await authFetch(`${ENDPOINT}/${detail.id}/report${suffix}`));
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `operations-${detail.id}${runId ? `-${runId}` : ""}.json`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <section className="flex-1 overflow-y-auto bg-slate-50 px-5 py-6">
      <div className="mx-auto max-w-6xl space-y-5">
        <header>
          <h1 className="text-xl font-semibold text-slate-900">运营任务</h1>
          <p className="mt-1 text-sm text-slate-600">查看调研、草稿审核和各步骤的执行记录。</p>
        </header>
        <form onSubmit={create} className="space-y-4 rounded-xl border border-slate-200 bg-white p-4">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <label className="grid gap-1 text-sm text-slate-800">站点
              <select name="marketplace" value={marketplace} onChange={(event) => setMarketplace(event.target.value as Marketplace)}
                className="rounded border border-slate-300 p-2">
                {MARKETPLACES.map(({ id, label }) => (
                  <option key={id} value={id}>{id === "CN" ? label : `Amazon ${label}`}</option>
                ))}
              </select>
            </label>
            <label className="grid gap-1 text-sm text-slate-800">数据来源
              <select name="source" className="rounded border border-slate-300 p-2">
                <option value="auto">自动</option><option value="import">已导入</option>
                <option value="simulator">{simulatorSourceLabel(marketplace)}</option>
                <option value="provider">授权服务</option><option value="demo">模拟样本</option>
              </select>
            </label>
            <label className="grid gap-1 text-sm text-slate-800">{marketplace === "CN" ? "竞品商品编号" : "竞品 ASIN"}
              <input key={marketplace} name="asins" placeholder="可用逗号分隔" className="rounded border border-slate-300 p-2" />
            </label>
            <label className="grid gap-1 text-sm text-slate-800">种子关键词
              <input name="seeds" placeholder="可用逗号分隔" className="rounded border border-slate-300 p-2" />
            </label>
          </div>
          <fieldset className="flex flex-wrap gap-3">
            <legend className="mb-2 text-sm font-medium text-slate-800">执行步骤</legend>
            {Object.entries(STEPS).map(([step, label]) => (
              <label key={step} className="flex items-center gap-2 text-sm text-slate-700">
                <input type="checkbox" checked={operations.includes(step as Operation)}
                  onChange={(event) => setOperations((current) => event.target.checked
                    ? [...current, step as Operation] : current.filter((item) => item !== step))} />
                {label}
              </label>
            ))}
          </fieldset>
          {operations.includes("listing") && (
            <div className="grid gap-3 sm:grid-cols-[14rem_1fr]">
              <label className="grid gap-1 text-sm text-slate-800">产品 SKU
                <input name="sku" required maxLength={40} placeholder="例如 WATCH-33" className="rounded border border-slate-300 p-2" />
                <span className="text-xs text-slate-600">复制「商品数据维护」中当前站点商品的「产品 SKU」。</span>
              </label>
              <label className="grid gap-1 text-sm text-slate-800">Listing 要求
                <input name="instructions" maxLength={2000} placeholder="目标用户、表达风格或关键词要求"
                  className="rounded border border-slate-300 p-2" />
              </label>
            </div>
          )}
          <button type="submit" disabled={busy || !operations.length}
            className="rounded bg-indigo-700 px-4 py-2 text-sm text-white disabled:opacity-50">
            提交运营任务
          </button>
        </form>
        {error && <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-800">{error}</p>}
        <div className="grid gap-4 lg:grid-cols-[minmax(14rem,1fr)_2fr]">
          <div className="rounded-xl border border-slate-200 bg-white p-4">
            <h2 className="mb-3 font-medium text-slate-900">任务历史</h2>
            {!items.length && <p className="text-sm text-slate-500">{loading ? "加载中…" : "暂无任务"}</p>}
            <ul className="space-y-2">
              {items.map((item) => (
                <li key={item.id}>
                  <button type="button" onClick={() => {
                    ++detailRequest.current;
                    setSelected(item.id);
                    setDetail(null);
                    setError("");
                    setFeedback("");
                  }} aria-pressed={selected === item.id}
                    className={`w-full rounded-lg border p-3 text-left text-sm ${selected === item.id
                      ? "border-indigo-500 bg-indigo-50" : "border-slate-200 hover:bg-slate-50"}`}>
                    <span className="block font-medium text-slate-900">
                      {item.request.marketplace} {item.request.product_sku} · {STATUSES[item.status] ?? item.status}
                    </span>
                    <span className="block text-slate-600">{item.request.operations.map((step) => STEPS[step]).join("、")}</span>
                    <span className="block text-xs text-slate-500">{dateTime(item.updated_at)}</span>
                  </button>
                </li>
              ))}
            </ul>
            <div className="mt-3 flex gap-3 text-sm text-indigo-700">
              <button disabled={!page} onClick={() => setPage((value) => value - 1)} className="disabled:opacity-40">上一页</button>
              <button disabled={!hasNext} onClick={() => setPage((value) => value + 1)} className="disabled:opacity-40">下一页</button>
            </div>
          </div>
          <div className="rounded-xl border border-slate-200 bg-white p-4">
            <h2 className="mb-3 font-medium text-slate-900">任务详情</h2>
            {detail ? (
              <div className="space-y-4">
                <p className="text-sm text-slate-600">{STATUSES[detail.status] ?? detail.status} · {detail.id.slice(0, 12)}</p>
                <ol className="divide-y divide-slate-100">
                  {(Object.keys(STEPS) as Operation[]).filter((step) => detail.steps[step]).map((step) => {
                    const progress = detail.steps[step]!;
                    return <li key={step} className="flex flex-wrap justify-between gap-x-2 py-2 text-sm text-slate-800">
                      <span>{STEPS[step]}</span>
                      <span>
                        {STATUSES[progress.status] ?? progress.status} · 尝试 {progress.attempts} 次
                        {typeof progress.elapsed_ms === "number" && ` · ${(progress.elapsed_ms / 1000).toFixed(2)} 秒`}
                      </span>
                      {progress.error && <span className="w-full text-red-700">{progress.message || progress.error}</span>}
                    </li>;
                  })}
                </ol>
                <div className="flex flex-wrap gap-3 text-sm text-indigo-700">
                  {detail.report_available && <button type="button" onClick={() => void downloadReport()}>下载研究报告（JSON）</button>}
                  {["queued", "running"].includes(detail.status) &&
                    <button type="button" disabled={busy} onClick={() => void act("cancel")}>取消任务</button>}
                  {["failed", "cancelled", "revision_requested"].includes(detail.status) &&
                    <button type="button" disabled={busy} onClick={() => void act("retry")}>
                      {detail.status === "revision_requested" ? "按审核意见重新生成" : "重试未完成步骤"}
                    </button>}
                </div>
                {detail.draft && (
                  <section className="space-y-2 rounded-lg border border-indigo-200 bg-indigo-50 p-3 text-sm text-slate-900">
                    <h3 className="font-medium">Listing 原稿</h3>
                    {detail.draft.content.title && <p className="font-medium">{detail.draft.content.title}</p>}
                    {detail.draft.content.bullets && <ul className="list-disc pl-5">
                      {detail.draft.content.bullets.map((point, index) => <li key={index}>{point}</li>)}
                    </ul>}
                    {detail.draft.content.description && <p className="whitespace-pre-wrap">{detail.draft.content.description}</p>}
                    <p className={detail.draft.validation.passed ? "text-green-800" : "text-red-800"}>
                      {detail.draft.validation.passed ? "自动校验通过" : "自动校验未通过"}
                    </p>
                    {!!detail.draft.validation.issues?.length && <ul className="list-disc pl-5 text-red-800">
                      {detail.draft.validation.issues.map((issue, index) => <li key={index}>{issue}</li>)}
                    </ul>}
                    {detail.review?.feedback && <p>审核意见：{detail.review.feedback}</p>}
                    {detail.status === "awaiting_review" && (
                      <div className="space-y-2">
                        <ApprovalNotice key={detail.draft.id} marketplace={detail.request.marketplace} sku={detail.request.product_sku} />
                        <label className="grid gap-1">审核意见
                          <textarea value={feedback} onChange={(event) => setFeedback(event.target.value)}
                            maxLength={2000} className="rounded border border-slate-300 bg-white p-2" />
                        </label>
                        <div className="flex flex-wrap gap-3 font-medium text-indigo-800">
                          {detail.draft.validation.passed && <button disabled={busy} onClick={() => void act("review", "approve")}>批准并保存</button>}
                          <button disabled={busy || !feedback.trim()} onClick={() => void act("review", "revise")} className="disabled:opacity-40">退回修改</button>
                          <button disabled={busy} onClick={() => void act("review", "reject")}>拒绝</button>
                        </div>
                      </div>
                    )}
                  </section>
                )}
                <details className="space-y-2">
                  <summary className="cursor-pointer text-sm font-medium text-slate-900">运行记录</summary>
                  {detail.report_runs.map((run) => (
                    <button key={run.run_id} type="button" onClick={() => void downloadReport(run.run_id)}
                      className="block text-sm text-indigo-700">
                      下载 {dateTime(run.created_at)} 的研究报告
                    </button>
                  ))}
                  <ol className="space-y-1 text-sm text-slate-600">
                    {detail.history.slice().reverse().map((event, index) => (
                      <li key={index}>
                        {dateTime(event.timestamp)} · {EVENT_LABELS[event.type] ?? event.type}
                        {event.step && ` · ${STEPS[event.step]}`}
                        {event.run_id && ` · 运行 ${event.run_id.slice(0, 8)}`}
                      </li>
                    ))}
                  </ol>
                </details>
              </div>
            ) : <p className="text-sm text-slate-500">{selected ? "正在读取任务…" : "选择任务查看报告和步骤进度。"}</p>}
          </div>
        </div>
      </div>
    </section>
  );
}
