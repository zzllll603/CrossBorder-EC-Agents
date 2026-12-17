"use client";

import { Boxes, ChevronLeft, ChevronRight, Database, KeyRound, MessageSquareText, Pencil, Plus, RefreshCw, Search, Trash2 } from "lucide-react";
import PublishButton from "../PublishButton";
import { FormEvent, useEffect, useState } from "react";
import { authFetch, BASE_URL } from "@/lib/api";
import { MARKETPLACES, type Marketplace } from "@/lib/marketplaces";
import { DeleteDialog, EditorPanel, buttonStyle, controlStyle, primaryStyle } from "./editor";
import { DatasetSummary, Entity, Entry, EntryPage, KEYWORD_KINDS, RecordData, RESOURCES, SEARCH_INTENTS, fulfillmentChannels, historyRows } from "./schema";

const API = `${BASE_URL}/amazon-simulator`;
const LIMIT = 25;
const TABS = [
  { key: "products", Icon: Boxes }, { key: "reviews", Icon: MessageSquareText }, { key: "keywords", Icon: KeyRound },
] as const;
const TABLE_HEADERS: Record<Entity, string[]> = {
  products: ["商品", "报价与履约", "库存 / 排名", "评分", "采样日期"],
  reviews: ["评论", "星级", "购买与变体", "有帮助", "评论日期"],
  keywords: ["关键词", "搜索量", "竞争度", "点击 / 购买", "采样日期"],
};
const NUMBER = new Intl.NumberFormat("zh-CN");
const MODEL_BY_ENTITY: Record<string, string> = { products: "Product", reviews: "Review", keywords: "Keyword" };

function validationMessage(path: string, issues: { loc?: (string | number)[]; msg: string }[]) {
  const model = MODEL_BY_ENTITY[path.split("/")[2]?.split("?")[0]];
  const matching = model ? issues.filter(({ loc }) => loc?.includes(model)) : [];
  return (matching.length ? matching : issues).map(({ loc, msg }) => {
    const label = loc?.filter((segment) => segment !== "body" && segment !== "data" && segment !== model).join(".");
    return `${label ? `${label} ` : ""}${msg.replace(/^Value error, /, "")}`;
  }).join("，");
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await authFetch(`${API}${path}`, init);
  if (response.status === 204) return undefined as T;
  const body = await response.json().catch(() => undefined);
  if (!response.ok) {
    const detail = body?.detail;
    const message = typeof detail === "string" ? detail : Array.isArray(detail)
      ? validationMessage(path, detail)
      : detail?.message || `请求失败（${response.status}）`;
    throw new Error(response.status === 409 ? `${message}。返回列表后可刷新并检查最新记录。` : message);
  }
  return body as T;
}

function json(method: "POST" | "PUT", data: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) };
}

function display(value: unknown): string {
  if (typeof value === "number") return NUMBER.format(value);
  return typeof value === "string" && value ? value : "—";
}

function subtitle(...fields: unknown[]): string {
  return fields.map(display).filter((value) => value !== "—").join(" · ");
}

function lookup(choices: readonly (readonly [string, string])[], value: unknown): string {
  return choices.find(([key]) => key === value)?.[1] ?? display(value);
}

function latest(value: RecordData[string]) {
  return historyRows(value).reduce((result, row) =>
    String(row.captured_at) > String(result.captured_at ?? "") ? row : result, {});
}

function summarizeRow(entity: Entity, row: RecordData, currency: string, marketplace: Marketplace) {
  if (entity === "products") {
    const offer = latest(row.snapshots);
    return {
      name: display(row.title), detail: subtitle(row.asin, row.brand, row.sku),
      values: [
        [typeof offer.price === "number" ? new Intl.NumberFormat("zh-CN", { style: "currency", currency }).format(offer.price) : "—",
          lookup(fulfillmentChannels(marketplace), offer.fulfillment_channel)],
        [typeof offer.stock === "number" ? `${display(offer.stock)} 件` : "—", typeof offer.sales_rank === "number" ? `第 ${display(offer.sales_rank)} 名` : ""],
        [typeof offer.rating === "number" ? `${display(offer.rating)} / 5` : "—", typeof offer.review_count === "number" ? `${display(offer.review_count)} 个评分` : ""],
        [display(offer.captured_at)],
      ],
    };
  }
  if (entity === "reviews") {
    const vine = marketplace === "CN" ? "Vine（模拟）" : "Vine";
    return {
      name: display(row.review_title), detail: subtitle(row.asin, row.reviewer_alias),
      values: [
        [`${display(row.rating)} / 5`],
        [row.verified_purchase ? "已验证购买" : row.vine ? vine : "普通评论", subtitle(row.variant_label, row.verified_purchase && row.vine ? vine : "")],
        [display(row.helpful_votes)], [display(row.captured_at)],
      ],
    };
  }
  const metric = latest(row.metrics);
  return {
    name: display(row.keyword), detail: subtitle(lookup(KEYWORD_KINDS, row.kind), lookup(SEARCH_INTENTS, row.search_intent), row.asin),
    values: [
      [display(metric.search_volume)],
      [typeof metric.competition === "number" ? new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 1 }).format(metric.competition) : "—"],
      [subtitle(metric.clicks, metric.purchases).replace(" · ", " / ") || "—"], [display(metric.captured_at)],
    ],
  };
}

export default function SimulatorWorkspace() {
  const [marketplace, setMarketplace] = useState<Marketplace>("DE");
  const [entity, setEntity] = useState<Entity>("products");
  const [summary, setSummary] = useState<DatasetSummary | null>(null);
  const [loaded, setLoaded] = useState<{ key: string; page?: EntryPage; error?: string } | null>(null);
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [seeding, setSeeding] = useState(false);
  const [summaryError, setSummaryError] = useState("");
  const [notice, setNotice] = useState("");
  const [editor, setEditor] = useState<{ entry?: Entry } | null>(null);
  const [removing, setRemoving] = useState<Entry | null>(null);
  const market = MARKETPLACES.find((site) => site.id === marketplace)!;
  const currency = summary?.marketplace === marketplace ? summary.currency : market.currency;
  const resource = RESOURCES[entity];
  const searchLabel = marketplace === "CN" ? resource.search.replace(" ASIN", "商品编号") : resource.search;
  const rootPath = `/${marketplace}`;
  const listPath = `${rootPath}/${entity}`;
  const params = new URLSearchParams({ limit: String(LIMIT), offset: String(offset), q: query });
  const listUrl = `${listPath}?${params}`;
  const listKey = `${listUrl}#${refresh}`;
  const current = loaded?.key === listKey ? loaded : null;
  const page = current?.page ?? { items: [], total: 0 };
  const listError = current?.error;
  const loading = !current;

  useEffect(() => {
    const controller = new AbortController();
    setSummaryError("");
    void request<DatasetSummary>(rootPath, { signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setSummary(data); })
      .catch((error) => { if (!controller.signal.aborted) setSummaryError(error.message); });
    return () => controller.abort();
  }, [rootPath, refresh]);

  useEffect(() => {
    const controller = new AbortController();
    void request<EntryPage>(listUrl, { signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setLoaded({ key: listKey, page: data }); })
      .catch((error) => { if (!controller.signal.aborted) setLoaded({ key: listKey, error: error.message }); });
    return () => controller.abort();
  }, [listUrl, listKey]);

  function resetSearch() {
    setSearch("");
    setQuery("");
    setOffset(0);
    setNotice("");
  }

  function filter(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setQuery(search.trim());
    setOffset(0);
    setNotice("");
  }

  async function seed() {
    setSeeding(true);
    setSummaryError("");
    setNotice("");
    try {
      const data = await request<DatasetSummary>(`${rootPath}/seed`, { method: "POST" });
      setSummary(data);
      resetSearch();
      setRefresh((count) => count + 1);
      setNotice(`${market.label}样本已载入`);
    } catch (failure) {
      setSummaryError(failure instanceof Error ? failure.message : "载入样本失败");
    } finally {
      setSeeding(false);
    }
  }

  async function save(values: RecordData) {
    const entry = editor?.entry;
    await request<Entry>(entry ? `${listPath}/${encodeURIComponent(entry.id)}` : listPath,
      entry ? json("PUT", { revision: entry.revision, data: values }) : json("POST", values));
    setEditor(null);
    setRefresh((count) => count + 1);
    setNotice(`${resource.singular}已${entry ? "更新" : "新增"}`);
  }

  async function remove() {
    if (!removing) return;
    await request<void>(`${listPath}/${encodeURIComponent(removing.id)}?revision=${removing.revision}`, { method: "DELETE" });
    setRemoving(null);
    if (page.items.length === 1) setOffset((current) => Math.max(0, current - LIMIT));
    setRefresh((count) => count + 1);
    setNotice(`${resource.singular}已删除`);
  }

  const activeSummary = summary?.marketplace === marketplace ? summary : null;

  return (
    <section key={editor ? "edit" : "list"} className="min-h-0 flex-1 overflow-y-auto px-6 py-6 text-slate-900">
      <div className="mx-auto max-w-6xl space-y-5">
        {editor ? <EditorPanel entity={entity} marketplace={marketplace} entry={editor.entry} context={`${market.label} · ${currency}`}
          onClose={() => setEditor(null)} onSave={save} /> : <>
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="flex items-start gap-3">
              <div>
                <h1 className="text-2xl font-semibold text-gray-900">商品数据维护</h1>
                <p className="mt-1.5 text-sm leading-6 text-slate-600">维护知识库和 Listing 共用的商品规格，以及报价、评论和关键词。</p>
              </div>
            </div>
            <div className="flex flex-wrap items-end gap-2">
              <div className="self-end py-1"><PublishButton key={marketplace} marketplace={marketplace} /></div>
              <label className="grid gap-1 text-xs font-medium text-slate-700">市场站点
                <select className={`${controlStyle} min-w-32`} value={marketplace} disabled={seeding} onChange={(event) => {
                  setMarketplace(event.target.value as Marketplace);
                  setSummary(null);
                  resetSearch();
                }}>
                  {MARKETPLACES.map((site) => <option key={site.id} value={site.id}>{site.label} · {site.id}</option>)}
                </select>
              </label>
              {activeSummary && !activeSummary.seeded && <button type="button" disabled={seeding} onClick={() => void seed()} className={buttonStyle}>
                <Database size={16} /> {seeding ? "载入中…" : "载入模拟样本"}
              </button>}
            </div>
          </div>

          <nav className="grid gap-2 sm:grid-cols-3" aria-label="维护数据类型">
            {TABS.map(({ key, Icon }) => (
              <button type="button" key={key} aria-pressed={entity === key} onClick={() => { if (key !== entity) { setEntity(key); resetSearch(); } }}
                className={`flex min-h-11 items-center gap-2.5 rounded-lg border px-3.5 py-2.5 text-left text-sm font-medium transition focus-visible:ring-2 focus-visible:ring-blue-600 ${
                  entity === key ? "border-blue-700 bg-white text-blue-800 shadow-sm" : "border-slate-200 bg-white/70 text-slate-700 hover:bg-white"
                }`}>
                <span className={`grid size-8 shrink-0 place-items-center rounded-lg ${entity === key ? "bg-blue-100 text-blue-800" : "bg-slate-100 text-slate-600"}`}><Icon size={17} /></span>
                <span className="grow">{RESOURCES[key].label}</span>
                <span className="font-mono text-sm tabular-nums">{activeSummary ? NUMBER.format(activeSummary.counts[key]) : "—"}</span>
              </button>
            ))}
          </nav>

          {summaryError && <p role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">{summaryError}</p>}
          {notice && <p role="status" className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-sm text-blue-800">{notice}</p>}

          <section className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm" aria-labelledby="dataset-title">
            <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3.5 sm:px-5">
              <div className="min-w-36">
                <h2 id="dataset-title" className="text-base font-semibold">{resource.label}</h2>
                <p className="mt-1 flex flex-wrap gap-1.5 text-xs text-slate-500">
                  <span>{market.label}</span><span aria-hidden="true">·</span><span>{activeSummary?.locale ?? market.locale}</span><span aria-hidden="true">·</span><span>{currency}</span>
                </p>
              </div>
              <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
                <form onSubmit={filter} className="flex min-w-48 flex-1 items-center gap-1 sm:min-w-60">
                  <input type="search" maxLength={120} value={search} aria-label={searchLabel} placeholder={searchLabel}
                    className={`${controlStyle} w-full`} onChange={(event) => setSearch(event.target.value)} />
                  <button type="submit" aria-label="搜索" className={buttonStyle}><Search size={17} /></button>
                </form>
                {query && <button type="button" onClick={resetSearch} className={buttonStyle}>清除筛选</button>}
                <button type="button" aria-label="刷新列表" title="刷新列表" className={buttonStyle} disabled={loading}
                  onClick={() => setRefresh((count) => count + 1)}><RefreshCw size={16} /></button>
                <button type="button" className={primaryStyle} onClick={() => { setNotice(""); setEditor({}); }}><Plus size={16} /> 新增{resource.singular}</button>
              </div>
            </div>

            {loading ? <p role="status" className="border-t border-slate-200 px-5 py-12 text-center text-sm text-slate-500">正在加载{resource.label}…</p>
              : listError ? <div role="alert" className="space-y-3 border-t border-slate-200 px-5 py-10 text-center"><p className="text-sm text-red-800">{listError}</p><button type="button" className={buttonStyle} onClick={() => setRefresh((count) => count + 1)}>重新加载</button></div>
              : !page.items.length ? <div className="space-y-2 border-t border-slate-200 px-5 py-14 text-center"><p className="text-sm font-medium text-slate-700">{query ? "没有符合搜索条件的记录" : `还没有${resource.singular}记录`}</p>
                <p className="text-sm text-slate-500">{query ? "尝试更换搜索词。" : `可新增${resource.singular}${activeSummary && !activeSummary.seeded ? "，也可载入站点样本" : ""}。`}</p></div>
              : <>
                <div className="overflow-x-auto" role="region" aria-label={`${resource.label}列表`} tabIndex={0}>
                  <table className="w-full min-w-[52rem] table-fixed border-collapse text-left text-sm">
                    <thead className="border-y border-slate-200 bg-slate-50 text-xs font-medium text-slate-600">
                      <tr>{TABLE_HEADERS[entity].map((column, index) => <th scope="col" key={column} className={`px-4 py-2.5 sm:px-5 ${!index ? "w-[32%]" : ""}`}>{column}</th>)}
                        <th scope="col" className="w-[9.5rem] px-4 py-2.5 text-right sm:px-5">操作</th></tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {page.items.map((entry) => {
                        const row = summarizeRow(entity, entry.data, currency, marketplace);
                        return (
                          <tr key={entry.id} className="text-slate-800 hover:bg-slate-50/70">
                            <th scope="row" className="px-4 py-3 text-left font-normal sm:px-5">
                              <span className="line-clamp-2 font-semibold leading-5 text-slate-900" title={row.name}>{row.name}</span>
                              {row.detail && <span className="mt-1 block truncate text-xs text-slate-500" title={row.detail}>{row.detail}</span>}
                            </th>
                            {row.values.map(([value, detail], index) => <td key={index} className="px-4 py-3 align-middle sm:px-5">
                              <span className="block font-medium tabular-nums">{value}</span>{detail && <span className="mt-1 block text-xs text-slate-500">{detail}</span>}
                            </td>)}
                            <td className="px-4 py-3 text-right sm:px-5">
                              <div className="flex justify-end gap-1">
                                {entity === "products" && <PublishButton marketplace={marketplace} sku={String(entry.data.sku)} />}
                                <button type="button" title="编辑" aria-label={`编辑 ${row.name}`} onClick={() => setEditor({ entry })} className="rounded-lg p-1.5 text-blue-700 hover:bg-blue-50 focus-visible:ring-2 focus-visible:ring-blue-600"><Pencil size={16} /></button>
                                <button type="button" title="删除" aria-label={`删除 ${row.name}`} onClick={() => setRemoving(entry)} className="rounded-lg p-1.5 text-slate-500 hover:bg-red-50 hover:text-red-700 focus-visible:ring-2 focus-visible:ring-red-500"><Trash2 size={16} /></button>
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 px-4 py-3 text-sm sm:px-5">
                  <p className="tabular-nums text-slate-600">第 {NUMBER.format(offset + 1)}–{NUMBER.format(offset + page.items.length)} 条，共 {NUMBER.format(page.total)} 条</p>
                  <div className="flex gap-1.5">
                    <button type="button" className={buttonStyle} disabled={offset === 0} onClick={() => setOffset(offset - LIMIT)}><ChevronLeft size={15} /> 上一页</button>
                    <button type="button" className={buttonStyle} disabled={offset + LIMIT >= page.total} onClick={() => setOffset(offset + LIMIT)}>下一页 <ChevronRight size={15} /></button>
                  </div>
                </footer>
              </>}
          </section>
        </>}
      </div>
      {removing && <DeleteDialog entity={entity} title={summarizeRow(entity, removing.data, currency, marketplace).name} onClose={() => setRemoving(null)} onDelete={remove} />}
    </section>
  );
}
