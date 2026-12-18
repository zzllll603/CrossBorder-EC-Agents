"use client";

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { authFetch, BASE_URL } from "@/lib/api";
import { Modal, buttonStyle, controlStyle, primaryStyle } from "./maintenance/editor";

type Props = { marketplace: string; sku?: string; draftId?: string };
type Options = {
  price: number; stock: number; currency: string; captured_at: string;
  shops: { id: string; name: string; platform: string; live: boolean; version: string }[];
  drafts: { id: string; title: string; reviewed_at: string }[];
};
type Job = {
  id: string; sku: string; shop_id: string; shop_name: string; live: boolean; updated_at: string; state: string;
  message: string; external_id?: string; submission_id?: string; price: number; currency: string;
  stock: number; draft_id: string | null; automatic: boolean;
};
const states: Record<string, string> = {
  waiting: "等待审核", queued: "排队中", submitting: "提交中", processing: "平台处理中",
  published: "已上架", failed: "未上架", attention: "需人工核对", cancelled: "已取消",
};
const pending = ["waiting", "queued", "submitting", "processing"];
const date = (iso: string) => new Date(iso).toLocaleString("zh-CN", { hour12: false });

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await authFetch(`${BASE_URL}/ecommerce/publications${path}`, init);
  if (response.status === 204) return undefined as T;
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "请求失败，请刷新后重试");
  return data;
}

export function ApprovalNotice({ marketplace, sku }: { marketplace?: string; sku?: string }) {
  const [revision, setRevision] = useState(0);
  const [notice, setNotice] = useState("");
  useEffect(() => {
    if (!marketplace || !sku) return;
    const params = new URLSearchParams({ marketplace, sku });
    const controller = new AbortController();
    const { signal } = controller;
    async function refresh() {
      try {
        const jobs = await request<Job[]>("?" + params, { signal });
        const waiting = jobs.filter(j => j.state === "waiting").map(j =>
          `${j.live ? "真实店铺 " : ""}${j.shop_name}（${j.currency} ${j.price.toFixed(2)}，库存 ${j.stock}）`);
        if (!signal.aborted) setNotice(waiting.length ? "已设置自动上架，批准后将检查并提交至 " + waiting.join("、") : "");
      } catch {
        if (!signal.aborted) setNotice("暂时无法确认是否设置了自动上架，请到商品数据维护核对。");
      }
    }
    void refresh();
    const timer = setInterval(refresh, 15000);
    window.addEventListener("focus", refresh);
    return () => { controller.abort(); clearInterval(timer); window.removeEventListener("focus", refresh); };
  }, [marketplace, sku, revision]);
  if (!sku || !marketplace) return null;
  return <div className="flex flex-wrap items-center gap-1 text-sm">
    {notice && <span role="status" className="rounded-lg bg-amber-50 p-2 text-amber-900">{notice}</span>}
    <PublishButton marketplace={marketplace} sku={sku} onDismiss={() => setRevision(v => v + 1)} />
  </div>;
}

function Panel({ marketplace, sku, draftId, onClose }: Props & { onClose: () => void }) {
  const [offset, setOffset] = useState(0);
  const pageSize = sku ? 50 : 10;
  const query = "?" + new URLSearchParams(sku ? { marketplace, sku } : { marketplace });
  const page = query + `&limit=${pageSize + 1}&offset=${offset}`;
  const [options, setOptions] = useState<Options>();
  const [jobs, setJobs] = useState<Job[]>();
  const [shopId, setShopId] = useState("");
  const [draft, setDraft] = useState(draftId ?? "");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [historyError, setHistoryError] = useState("");
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    let timer: ReturnType<typeof setTimeout>;
    if (sku) request<Options>("/options" + query, { signal })
      .then(data => { if (!signal.aborted) setOptions(data); })
      .catch(e => { if (!signal.aborted) setError(e.message); });
    async function load() {
      try {
        const rows = await request<Job[]>(page, { signal });
        if (signal.aborted) return;
        setJobs(rows);
        setHistoryError("");
        if (rows.some(j => pending.includes(j.state))) timer = setTimeout(load, 4000);
      } catch {
        if (!signal.aborted) setHistoryError("上架记录读取失败，请刷新后核对");
      }
    }
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [query, page, sku, refresh]);

  const shop = options?.shops.find(s => s.id === shopId) ?? options?.shops[0];
  const blocked = jobs?.some(j => j.shop_id === shop?.id && !["failed", "cancelled"].includes(j.state));
  function reload() {
    setError("");
    setOptions(undefined);
    setJobs(undefined);
    setConfirmed(false);
    setRefresh(v => v + 1);
  }

  async function act(id?: string, operation: "cancel" | "recheck" = "cancel") {
    setBusy(true);
    setError("");
    try {
      if (id) await request(`/${id}/${operation}`, { method: "POST" });
      else if (sku && shop && (!shop.live || (confirmed && draft))) {
        await request("", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ marketplace, sku, shop_id: shop.id, version: shop.version,
            live: shop.live, draft_id: draft || null }),
        });
      }
      reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作结果未知，请先刷新上架记录");
      setConfirmed(false);
    } finally {
      setBusy(false);
    }
  }

  return <Modal title={sku ? "商品上架" : "站点上架记录"} subtitle={sku ? `${marketplace} · ${sku}` : marketplace} busy={busy} onClose={onClose}>
    <div className="max-h-[calc(100dvh-9rem)] space-y-5 overflow-y-auto p-5 text-left text-sm font-normal text-slate-700">
      {options && shop && <fieldset disabled={busy} className="space-y-4">
        <div className="flex flex-wrap gap-x-6 gap-y-2 rounded-lg bg-slate-50 p-3">
          <strong>售价 {options.currency} {options.price.toFixed(2)}</strong>
          <span>可售库存 {options.stock}</span><span>报价日期 {options.captured_at}</span>
        </div>
        <label className="grid gap-1.5">目标店铺
          <select className={controlStyle} value={shop.id} onChange={e => { setShopId(e.target.value); setConfirmed(false); }}>
            {options.shops.map(s => <option key={s.id} value={s.id}>
              {s.live ? `真实 · ${s.platform === "amazon" ? "Amazon" : "TikTok Shop"} · ` : ""}{s.name}
            </option>)}
          </select>
        </label>
        {draftId ? <p>使用当前已批准的 Listing · {draftId.slice(0, 12)}</p> :
          <label className="grid gap-1.5">上架时机与文案
            <select className={controlStyle} value={draft} onChange={e => { setDraft(e.target.value); setConfirmed(false); }}>
              <option value="">{shop.live ? "请选择已批准的文案" : "下次审核通过后自动上架（一次，7 天内有效）"}</option>
              {options.drafts.map(d => <option key={d.id} value={d.id}>立即上架 · {date(d.reviewed_at)} · {d.title}</option>)}
            </select>
          </label>}
        {!draft && !shop.live && <p className="text-xs leading-5 text-slate-600">仅等待本站点、此 SKU 的下一份批准文案。上架需要完整的标题、五点和商品描述。商品或报价变更后需重新确认。</p>}
        {shop.live ? <label className="flex items-start gap-2 rounded-lg bg-amber-50 p-3 text-amber-900">
          <input type="checkbox" checked={confirmed} className="mt-1" onChange={e => setConfirmed(e.target.checked)} />
          我确认以上价格、库存和店铺无误，授权立即提交至真实平台。提交后需到卖家后台管理。
        </label> : <p className="rounded-lg bg-blue-50 p-3 text-blue-800">仅写入本地模拟店铺，不会发送给外部平台。
          {!options.shops.some(s => s.live) && "当前 SKU 尚未绑定真实店铺。"}</p>}
        {blocked ? <p>此店铺已有上架记录，请查看下方进度。</p> :
          <button type="button" className={primaryStyle} disabled={!jobs || !!historyError || (shop.live && (!confirmed || !draft))}
            onClick={() => void act()}>{(draft || shop.live) ? "提交上架" : "启用自动上架"}</button>}
      </fieldset>}
      {error && <p role="alert" className="text-red-700">{error}</p>}
      <div className="flex items-center justify-between border-t border-slate-200 pt-4">
        <h3 className="font-semibold text-slate-900">上架记录</h3>
        <button type="button" className="text-blue-700" disabled={busy} onClick={reload}>刷新</button>
      </div>
      {historyError && <p role="alert" className="text-red-700">{historyError}</p>}
      {!jobs && !historyError && <p>正在加载…</p>}
      {jobs?.length === 0 && <p className="text-slate-500">暂无上架记录</p>}
      {jobs?.slice(0, pageSize).map(j => <article key={j.id} className="space-y-1 rounded-xl border border-slate-200 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <strong>{!sku && `${j.sku} · `}{j.live && "真实 · "}{j.shop_name} · {j.automatic ? "自动" : "立即"}</strong>
          <span className={j.state === "published" ? "text-green-700" : ["failed", "attention"].includes(j.state) ? "text-red-700" : "text-slate-700"}>
            {states[j.state] ?? j.state}
          </span>
        </div>
        <p>{j.message}</p>
        <p className="break-all text-xs leading-5 text-slate-500">{date(j.updated_at)} · {j.currency} {j.price.toFixed(2)} · 库存 {j.stock}
          {j.draft_id && ` · 文案 ${j.draft_id.slice(0, 12)}`}{j.external_id && ` · 商品 ${j.external_id}`}
          {j.submission_id && ` · 提交编号 ${j.submission_id}`}</p>
        {j.live && j.state === "attention" && j.external_id && <button type="button" className={buttonStyle}
          disabled={busy} onClick={() => void act(j.id, "recheck")}>重新查询平台状态</button>}
        {["waiting", "queued"].includes(j.state) && <button type="button" className={buttonStyle}
          disabled={busy} onClick={() => void act(j.id)}>取消上架任务</button>}
      </article>)}
      {jobs && (offset > 0 || jobs.length > pageSize) && <div className="flex justify-end gap-2">
        <button type="button" className={buttonStyle} disabled={busy || !offset} onClick={() => { setOffset(offset - pageSize); reload(); }}>上一页</button>
        <button type="button" className={buttonStyle} disabled={busy || jobs.length <= pageSize} onClick={() => { setOffset(offset + pageSize); reload(); }}>下一页</button>
      </div>}
    </div>
  </Modal>;
}

export default function PublishButton({ onDismiss, ...props }: Props & { onDismiss?: () => void }) {
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" className="shrink-0 rounded-lg px-1.5 py-1 text-sm font-medium text-blue-700 hover:bg-blue-50"
      aria-label={props.sku ? `上架 ${props.sku}` : "站点上架记录"} onClick={() => setOpen(true)}>{onDismiss ? "查看或设置自动上架" : props.sku ? "上架" : "上架记录"}</button>
    {open && createPortal(<Panel {...props} onClose={() => { setOpen(false); onDismiss?.(); }} />, document.body)}
  </>;
}
