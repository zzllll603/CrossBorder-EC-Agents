"use client";

import { FormEvent, useEffect, useState } from "react";
import PublishButton from "./PublishButton";
import { authFetch, BASE_URL, downloadAuthorized } from "@/lib/api";
import { MARKETPLACES } from "@/lib/marketplaces";
import { ListingContent } from "@/lib/types";
import { ListingCopy } from "@/components/interrupt/ListingReview";

type DocumentInfo = {
  id: string; name: string; marketplace: string; doc_type: string; sku?: string; chunk_count: number;
  version: number; uploaded_at?: string; deleted_at?: string;
  status: string; error_code?: string; locale: string; label?: string;
};
type ApprovedListing = {
  id: string; sku: string; marketplace: string; content: ListingContent; reviewed_at: string;
};

const documentTypes: Record<string, string> = {
  product_manual: "产品说明书", product_spec: "产品规格", platform_policy: "站点规则",
  keyword_sheet: "关键词资料", competitor_report: "竞品报告", customer_review: "消费者评论",
  faq: "常见问题", operations_manual: "运营手册",
};
const statusNames: Record<string, string> = {
  UPLOADED: "排队入库", PROCESSING: "解析中", CHUNKING: "清洗分块", EMBEDDING: "向量化",
  INDEXING: "索引中", COMPLETED: "可检索", FAILED: "入库失败", ARCHIVED: "已归档",
};
const inputStyle = "w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm";
const buttonStyle = "rounded-lg bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50";
const actionStyle = "shrink-0 text-sm text-blue-700 disabled:opacity-50";
const fileTypes = ".pdf,.docx,.xlsx,.csv,.html,.md,.txt,.png,.jpg,.jpeg,.webp";

function url(path: string) {
  return `${BASE_URL}/ecommerce${path}`;
}

async function request(path: string, init?: RequestInit) {
  const response = await authFetch(url(path), init);
  const data = response.status === 204 ? null : await response.json();
  if (!response.ok) {
    const detail = data.detail;
    throw new Error(typeof detail === "string" ? detail : Array.isArray(detail)
      ? detail.map((field) => `${field.loc?.at(-1)} ${field.msg}`).join("，")
      : `请求失败（${response.status}）`);
  }
  return data;
}

export default function OperationsLibrary({ mode, onManageProducts }: { mode: "knowledge" | "listings"; onManageProducts: () => void }) {
  const [documents, setDocuments] = useState<DocumentInfo[]>([]);
  const [listings, setListings] = useState<ApprovedListing[]>([]);
  const [docType, setDocType] = useState("product_manual");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [editing, setEditing] = useState("");
  const [history, setHistory] = useState<{ id: string; versions: DocumentInfo[] } | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    setNotice("");
    setLoaded(false);
    setEditing("");
    setHistory(null);
    request(mode === "knowledge" ? `/knowledge?archived=${showArchived}` : "/listings", { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) {
          if (mode === "knowledge") {
            setDocuments(data.documents);
          } else setListings(data.listings);
          setLoaded(true);
        }
      })
      .catch((err) => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [mode, showArchived, refresh]);

  const pending = documents.some((document) => !["COMPLETED", "FAILED", "ARCHIVED"].includes(document.status));
  useEffect(() => {
    if (mode !== "knowledge" || !pending || showArchived) return;
    const controller = new AbortController();
    const timer = setInterval(() => {
      request("/knowledge", { signal: controller.signal })
        .then((data) => { if (!controller.signal.aborted) setDocuments(data.documents); })
        .catch(() => undefined);
    }, 3500);
    return () => { clearInterval(timer); controller.abort(); };
  }, [mode, pending, showArchived]);

  const run = async (action: () => Promise<void>) => {
    setError("");
    setNotice("");
    setBusy(true);
    try {
      await action();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const upload = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    if (!String(data.get("sku") || "").trim()) data.delete("sku");
    if (!String(data.get("locale") || "")) data.delete("locale");
    if (!String(data.get("version") || "").trim()) data.delete("version");
    void run(async () => {
      const document = await request("/knowledge", { method: "POST", body: data });
      setDocuments((current) => [document, ...current.filter((item) => item.id !== document.id)]);
      setLoaded(true);
      setNotice(`已提交 ${document.name}，请在列表查看入库进度`);
      form.reset();
      setDocType("product_manual");
    });
  };

  const replaceDocument = (event: FormEvent<HTMLFormElement>, document: DocumentInfo) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    data.set("version", String(document.version));
    void run(async () => {
      const updated = await request(`/knowledge/${document.id}`, { method: "PUT", body: data });
      setDocuments((current) => current.map((item) => item.id === document.id ? updated : item));
      setEditing("");
      setHistory(null);
      setNotice(`已更新 ${updated.name} · 版本 ${updated.version}`);
    });
  };

  const retryDocument = (documentId: string) => {
    void run(async () => {
      const response = await authFetch(`${BASE_URL}/v1/knowledge/documents/${documentId}/retry`, { method: "POST" });
      if (!response.ok) throw new Error("无法重新启动该入库任务");
      const refreshed = await request("/knowledge");
      setDocuments(refreshed.documents);
      setNotice("已重新加入入库队列");
    });
  };

  const download = (document: DocumentInfo) => {
    void run(async () => {
      await downloadAuthorized(url(`/knowledge/${document.id}/download?version=${document.version}`), document.name);
    });
  };

  return (
    <section className="flex-1 overflow-y-auto px-6 py-6">
      <div className="mx-auto max-w-3xl space-y-5">
        <h1 className="text-2xl font-semibold text-gray-900">{mode === "knowledge" ? "产品知识库" : "已批准的 Listing"}</h1>
        {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
        {notice && <p role="status" className="text-sm text-green-700">{notice}</p>}
        {mode === "knowledge" ? (
          <>
            {!showArchived && <form onSubmit={upload} className="space-y-3 rounded-xl border border-gray-200 bg-white p-4">
              <div className="grid gap-3 sm:grid-cols-3">
                <label className="space-y-1 text-sm">目标站点
                  <select name="marketplace" className={inputStyle}>
                    {MARKETPLACES.map(({ id, label }) => (
                      <option key={id} value={id}>{id === "CN" ? label : `Amazon ${label}`}</option>
                    ))}
                  </select>
                </label>
                <label className="space-y-1 text-sm">资料类型
                  <select name="doc_type" value={docType} onChange={(event) => setDocType(event.target.value)} className={inputStyle}>
                    {Object.entries(documentTypes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                  </select>
                </label>
                {!["platform_policy", "operations_manual"].includes(docType) && (
                  <label className="space-y-1 text-sm">产品 SKU
                    <input name="sku" required={["product_manual", "product_spec", "faq"].includes(docType)} maxLength={40}
                      className={inputStyle} placeholder="例如 WATCH-33" />
                    <span className="block text-xs text-gray-600">填写当前站点的商品 SKU。</span>
                  </label>
                )}
                <label className="space-y-1 text-sm">资料语言
                  <select name="locale" className={inputStyle}>
                    <option value="">按站点默认</option>
                    {MARKETPLACES.map(({ locale }) =>
                      <option key={locale} value={locale}>{locale}</option>)}
                  </select>
                </label>
                <label className="space-y-1 text-sm">业务版本
                  <input name="version" maxLength={80} className={inputStyle} placeholder="例如 2026-12" />
                </label>
              </div>
              <label className="block space-y-1 text-sm">资料文件
                <input name="file" type="file" required className={inputStyle}
                  accept={fileTypes} />
              </label>
              <label className="block space-y-1 text-sm">随附文字
                <textarea name="note" maxLength={10000} className={inputStyle} rows={2}
                  placeholder="上传图片或扫描件时填写可检索的产品说明" />
              </label>
              <div className="flex flex-wrap items-center gap-3">
                <button type="submit" disabled={busy} className={buttonStyle}>{busy ? "处理中" : "上传并索引"}</button>
                <button type="button" onClick={onManageProducts} className={actionStyle}>管理商品和规格</button>
              </div>
            </form>}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={showArchived} disabled={busy}
                  onChange={(event) => setShowArchived(event.target.checked)} />
                查看归档资料
              </label>
              <button type="button" disabled={busy} className={actionStyle} onClick={() => setRefresh((value) => value + 1)}>
                刷新入库状态
              </button>
            </div>
            <ul className="divide-y divide-gray-200 rounded-xl border border-gray-200 bg-white">
              {documents.map((document) => (
                <li key={document.id} className="space-y-3 px-4 py-3">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="min-w-0">
                      <p className="break-words text-sm font-medium">{document.name}</p>
                      <p className="text-xs text-gray-500">
                        {[document.marketplace, document.locale, documentTypes[document.doc_type], document.sku, `版本 ${document.version}`,
                          document.label, `${document.chunk_count} 个片段`, statusNames[document.status], document.error_code
                        ].filter(Boolean).join(" · ")}
                      </p>
                    </div>
                    <div className="flex flex-wrap gap-3">
                      <button type="button" disabled={busy} className={actionStyle} onClick={() => download(document)}>下载原件</button>
                      <button type="button" disabled={busy} className={actionStyle} onClick={() => {
                        if (history?.id === document.id) setHistory(null);
                        else void run(async () => {
                          const data = await request(`/knowledge/${document.id}/versions`);
                          setHistory({ id: document.id, versions: data.versions });
                        });
                      }}>版本历史</button>
                      {!showArchived && <>
                        <button type="button" disabled={busy} className={actionStyle}
                          onClick={() => setEditing(editing === document.id ? "" : document.id)}>上传新版本</button>
                        {document.status === "FAILED" && <button type="button" disabled={busy} className={actionStyle}
                          onClick={() => retryDocument(document.id)}>重试入库</button>}
                        <button type="button" disabled={busy} className={actionStyle} onClick={() => void run(async () => {
                          await request(`/knowledge/${document.id}?version=${document.version}`, { method: "DELETE" });
                          setDocuments((current) => current.filter((item) => item.id !== document.id));
                          setNotice(`已归档 ${document.name}`);
                        })}>归档</button>
                      </>}
                    </div>
                  </div>
                  {editing === document.id && <form className="space-y-2 rounded-lg bg-gray-50 p-3"
                    onSubmit={(event) => replaceDocument(event, document)}>
                    <label className="block text-sm">替换文件
                      <input type="file" name="file" required accept={fileTypes} className={inputStyle} />
                    </label>
                    <label className="block text-sm">随附文字
                      <textarea name="note" maxLength={10000} rows={2} className={inputStyle} />
                    </label>
                    <button type="submit" disabled={busy} className={buttonStyle}>保存新版本</button>
                  </form>}
                  {history?.id === document.id && <ul className="space-y-2 rounded-lg bg-gray-50 p-3">
                    {history.versions.map((version) => (
                      <li key={version.version} className="flex flex-wrap items-center justify-between gap-3 text-sm">
                        <span>版本 {version.version} · {version.name}</span>
                        <button type="button" disabled={busy} className={actionStyle} onClick={() => download(version)}>
                          下载该版本
                        </button>
                      </li>
                    ))}
                  </ul>}
                </li>
              ))}
              {loaded && !documents.length && <li className="p-4 text-sm text-gray-500">
                {showArchived ? "没有归档资料。" : "还没有上传资料。"}
              </li>}
              {!loaded && !error && <li className="p-4 text-sm text-gray-500">正在加载资料…</li>}
            </ul>
          </>
        ) : (
          <div className="space-y-3">
            {listings.map((listing) => (
              <details key={listing.id} className="space-y-3 rounded-xl border border-gray-200 bg-white p-4">
                <summary className="cursor-pointer text-sm font-medium">
                  {listing.marketplace} · {listing.sku} · {new Date(listing.reviewed_at).toLocaleString("zh-CN")}
                </summary>
                <ListingCopy content={listing.content} />
                <PublishButton marketplace={listing.marketplace} sku={listing.sku} draftId={listing.id} />
              </details>
            ))}
            {loaded && !listings.length && <p className="text-sm text-gray-500">还没有批准的 Listing。</p>}
            {!loaded && !error && <p className="text-sm text-gray-500">正在加载…</p>}
          </div>
        )}
      </div>
    </section>
  );
}
