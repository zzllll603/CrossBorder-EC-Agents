"use client";

import { FormEvent, useState } from "react";
import { authFetch, BASE_URL } from "@/lib/api";
import { MARKETPLACES, simulatorSourceLabel, type Marketplace } from "@/lib/marketplaces";

const labels = { competitors: "竞品", keywords: "关键词", reviews: "评论" } as const;
type Kind = keyof typeof labels;
type Policy = { id: string; version: string; source: string; effective_date: string; reference: string;
  title_max_chars: number; bullet_max_chars: number; description_max_chars: number };
type RecordRow = { asin?: string; title?: string; keyword?: string; content?: string; sentiment?: string;
  rating?: number; captured_at?: string; latest?: { price?: number; rating?: number; captured_at?: string;
    search_volume?: number; competition?: number } };
type MarketResult = { source: string; marketplace: string; currency?: string; provenance?: { reference: string };
  competitors?: RecordRow[]; keywords?: RecordRow[]; reviews?: RecordRow[]; sample_size?: number;
  missing_asins?: string[]; sentiment_counts?: Record<string, number>; topic_counts?: Record<string, number> };

const input = "w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm";
const primary = "rounded-lg bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50";
const panel = "space-y-3 rounded-xl border border-gray-200 bg-white p-4";

const rowExamples: Record<Kind, RecordRow[] | object[]> = {
  competitors: [{ asin: "B0EXAMPLE1", title: "Beispieluhr", brand: "Beispiel", selling_points: ["Schmales Armband"],
    snapshots: [{ captured_at: "2026-12-01", price: 24.9, rating: 4.3, review_count: 120 }] }],
  keywords: [{ keyword: "rechteckige Damenuhr", kind: "long_tail",
    metrics: [{ captured_at: "2026-12-01", search_volume: 900, competition: 0.43 }] }],
  reviews: [{ asin: "B0EXAMPLE1", content: "Das Armband ist angenehm.", rating: 4, captured_at: "2026-12-01" }],
};
const chinaRowExamples: typeof rowExamples = {
  competitors: [{ asin: "CN-DEMO-WATCH-01", title: "女士石英手表", brand: "示例品牌", selling_points: ["硅胶表带"],
    snapshots: [{ captured_at: "2026-12-01", price: 129, rating: 4.3, review_count: 120 }] }],
  keywords: [{ keyword: "矩形女士手表", kind: "long_tail",
    metrics: [{ captured_at: "2026-12-01", search_volume: 900, competition: 0.43 }] }],
  reviews: [{ asin: "CN-DEMO-WATCH-01", content: "表带佩戴舒适。", rating: 4, captured_at: "2026-12-01" }],
};

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await authFetch(`${BASE_URL}/ecommerce${path}`, init);
  const data = await response.json();
  if (!response.ok) {
    const detail = data.detail;
    const message = typeof detail === "string" ? detail : Array.isArray(detail)
      ? detail.map((item) => `${item.loc?.join(".")} ${item.msg}`).join("，")
      : detail?.message || detail?.error || `请求失败（${response.status}）`;
    const rowIssues = detail?.issues?.length
      ? detail.issues.slice(0, 8).map((item: { row?: number; message?: string; fields?: { field: string; message: string }[] }) =>
        item.row ? `第 ${item.row} 行 ${item.message || item.fields?.map((field) => `${field.field} ${field.message}`).join("，")}`
          : JSON.stringify(item)).join("；") : "";
    throw new Error([message, rowIssues].filter(Boolean).join("。"));
  }
  return data as T;
}

function jsonPost(body: unknown): RequestInit {
  return { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

function terms(value: FormDataEntryValue | null) {
  return String(value || "").split(/\r?\n/).map((term) => term.trim()).filter(Boolean);
}

function MarketResults({ result }: { result: MarketResult }) {
  const rows = result.competitors || result.keywords || result.reviews || [];
  const provenance = { demo: "模拟样本", simulator: simulatorSourceLabel(result.marketplace),
    import: "导入数据", provider: "授权服务" }[result.source] || result.source;
  return (
    <section className={panel}>
      <h2 className="font-medium">查询结果 · {result.marketplace} · {provenance}</h2>
      {result.provenance?.reference && <p className="text-sm text-gray-600">来源：{result.provenance.reference}</p>}
      {!!result.missing_asins?.length && <p className="text-sm text-gray-600">未找到：{result.missing_asins.join("、")}</p>}
      {result.sample_size !== undefined && (
        <div className="space-y-1 text-sm text-gray-600">
          <p>{result.sample_size} 条评论 · 展示 {rows.length} 条</p>
          {result.sentiment_counts && <p>情感 · {Object.entries(result.sentiment_counts).map(([key, value]) => `${key} ${value}`).join("，")}</p>}
          {result.topic_counts && <p>主题 · {Object.entries(result.topic_counts).map(([key, value]) => `${key} ${value}`).join("，")}</p>}
        </div>
      )}
      {!rows.length && <p className="text-sm text-gray-600">没有匹配的记录。</p>}
      {!!rows.length && (
        <ul className="divide-y divide-gray-200">
          {rows.map((row, index) => (
            <li key={`${row.asin || row.keyword}-${index}`} className="space-y-1 py-2 text-sm">
              <p className="font-medium">{row.title || row.keyword || row.content}</p>
              <p className="text-gray-500">
                {[row.asin, row.latest?.captured_at || row.captured_at,
                  row.latest?.price != null ? `${result.currency} ${row.latest.price.toFixed(2)}` : null,
                  (row.latest?.rating ?? row.rating) != null ? `评分 ${row.latest?.rating ?? row.rating}` : null,
                  row.latest?.search_volume != null ? `搜索量 ${row.latest.search_volume}` : null,
                  row.latest?.competition != null ? `竞争度 ${row.latest.competition}` : null,
                  row.sentiment].filter(Boolean).join(" · ")}
              </p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default function MarketOperations() {
  const [marketplace, setMarketplace] = useState<Marketplace>("DE");
  const [kind, setKind] = useState<Kind>("competitors");
  const [result, setResult] = useState<MarketResult | null>(null);
  const [policies, setPolicies] = useState<{ active: Policy; versions: Policy[] } | null>(null);
  const [importText, setImportText] = useState("");
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ error: boolean; text: string } | null>(null);

  const run = async (action: () => Promise<string | void>) => {
    setFeedback(null);
    setBusy(true);
    try {
      const text = await action();
      if (text) setFeedback({ error: false, text });
    } catch (error) {
      setFeedback({ error: true, text: error instanceof Error ? error.message : String(error) });
    } finally {
      setBusy(false);
    }
  };

  const query = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setResult(null);
    void run(async () => {
      setResult(await request<MarketResult>(`/market/${kind}/query`, jsonPost({
        marketplace, source: form.get("source"),
        asins: kind === "keywords" ? [] : terms(form.get("terms")),
        seed_keywords: kind === "keywords" ? terms(form.get("terms")) : [],
      })));
    });
  };

  const importDataset = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void run(async () => {
      const data = await request<{ count: number }>(`/market/${kind}/import`, jsonPost({
        marketplace, reference: form.get("reference"), records: JSON.parse(importText),
      }));
      return `已导入 ${data.count} 条${labels[kind]}记录`;
    });
  };

  const getPolicies = async () => {
    setPolicies(await request<{ active: Policy; versions: Policy[] }>(`/listing-policies/${marketplace}`));
  };

  const importPolicy = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void run(async () => {
      await request("/listing-policies", jsonPost({
        marketplace, category: "women_watches", version: form.get("version"), effective_date: form.get("effective_date"),
        reference: form.get("reference"),
        title_max_chars: Number(form.get("title_max_chars")), bullet_max_chars: Number(form.get("bullet_max_chars")),
        description_max_chars: Number(form.get("description_max_chars")),
        required_phrases: terms(form.get("required_phrases")), banned_phrases: terms(form.get("banned_phrases")),
        minimum_quality_score: Number(form.get("minimum_quality_score")),
      }));
      await getPolicies();
      return "规则版本已保存";
    });
  };

  const importProducts = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void run(async () => {
      const data = await request<{ count: number; skus: string[] }>("/products/import", { method: "POST", body: form });
      return `已登记 ${data.count} 个 SKU · ${data.skus.slice(0, 8).join("、")}${data.skus.length > 8 ? "等" : ""}`;
    });
  };

  return (
    <section className="flex-1 overflow-y-auto px-6 py-6">
      <div className="mx-auto max-w-3xl space-y-5">
        <header className="flex flex-wrap items-center justify-between gap-3">
          <h1 className="text-2xl font-semibold text-gray-900">运营数据与规则</h1>
          <label className="flex items-center gap-2 text-sm text-gray-700">站点
            <select value={marketplace} disabled={busy} className={input} onChange={(event) => {
              setMarketplace(event.target.value as Marketplace);
              setResult(null);
              setPolicies(null);
              setImportText("");
            }}>
              {MARKETPLACES.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
            </select>
          </label>
        </header>
        {feedback && <p className={feedback.error ? "text-sm text-red-700" : "text-sm text-green-700"}
          role={feedback.error ? "alert" : "status"}>{feedback.text}</p>}

        <section className={panel}>
          <h2 className="font-medium">市场数据</h2>
          <form onSubmit={query} className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="space-y-1 text-sm">数据类型
                <select value={kind} disabled={busy} className={input} onChange={(event) => {
                  setKind(event.target.value as Kind); setImportText(""); setResult(null);
                }}>
                  {Object.entries(labels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                </select>
              </label>
              <label className="space-y-1 text-sm">来源
                <select name="source" className={input}>
                  <option value="auto">自动选择来源</option><option value="import">我的导入</option>
                  <option value="simulator">{simulatorSourceLabel(marketplace)}</option>
                  <option value="provider">授权服务</option><option value="demo">模拟样本</option>
                </select>
              </label>
            </div>
            <label className="block space-y-1 text-sm">{kind === "keywords" ? "种子关键词" : marketplace === "CN" ? "竞品商品编号" : "竞品 ASIN"}
              <textarea key={`${marketplace}-${kind}`} rows={2} name="terms" className={input} placeholder="可选，每行一项" />
            </label>
            <button type="submit" disabled={busy} className={primary}>查询{labels[kind]}</button>
          </form>
          <details className="space-y-2">
            <summary className="cursor-pointer font-medium text-sm">导入{labels[kind]}数据</summary>
            <form onSubmit={importDataset} className="space-y-3">
              <label className="block space-y-1 text-sm">数据来源
                <input name="reference" maxLength={500} required className={input} placeholder="授权导出的文件名或报告编号" />
              </label>
              <label className="block space-y-1 text-sm">记录 JSON
                <textarea rows={8} value={importText} onChange={(event) => setImportText(event.target.value)}
                  required className={`${input} font-mono`} />
              </label>
              <button type="button" className="mr-3 text-sm text-blue-700" onClick={() => {
                setImportText(JSON.stringify((marketplace === "CN" ? chinaRowExamples : rowExamples)[kind], null, 2));
              }}>填入格式示例</button>
              <button type="submit" disabled={busy} className={primary}>保存导入</button>
            </form>
          </details>
        </section>
        {result && <MarketResults result={result} />}

        <section className={panel}>
          <header className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-medium">Listing 规则</h2>
            <button type="button" disabled={busy} className="text-sm text-blue-700" onClick={() => void run(getPolicies)}>
              查看生效版本
            </button>
          </header>
          {policies && (
            <div className="space-y-1 text-sm text-gray-600">
              <p>{policies.active.version} · {policies.active.effective_date} 生效 · {policies.active.reference}</p>
              <p>字符上限 · 标题 {policies.active.title_max_chars} · 单条卖点 {policies.active.bullet_max_chars} · 描述 {policies.active.description_max_chars}</p>
              {!!policies.versions.length && <p>导入版本 · {policies.versions.map((policy) => policy.version).join("、")}</p>}
            </div>
          )}
          <details>
            <summary className="cursor-pointer text-sm font-medium">导入规则版本</summary>
            <form onSubmit={importPolicy} className="mt-3 space-y-3 text-sm">
              <div className="grid gap-3 sm:grid-cols-2">
                <label>版本号<input name="version" required maxLength={50} className={input} /></label>
                <label>生效日期<input name="effective_date" type="date" required className={input} /></label>
              </div>
              <label className="block">规则来源<input name="reference" maxLength={500} required className={input} /></label>
              <div className="grid gap-3 sm:grid-cols-4">
                {([["title_max_chars", "标题上限", 200, 1000], ["bullet_max_chars", "卖点上限", 200, 1000],
                  ["description_max_chars", "描述上限", 2000, 5000], ["minimum_quality_score", "最低分项评分", 3, 5]] as const)
                  .map(([name, label, value, max]) => <label key={name}>{label}
                    <input type="number" min={1} max={max} name={name} defaultValue={value} className={input} required />
                  </label>)}
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                <label>必填用语<textarea name="required_phrases" rows={2} className={input} placeholder="每行一项" /></label>
                <label>限制用语<textarea name="banned_phrases" rows={2} className={input} placeholder="每行一项" /></label>
              </div>
              <button type="submit" disabled={busy} className={primary}>保存规则版本</button>
            </form>
          </details>
        </section>

        <form onSubmit={importProducts} className={panel}>
          <h2 className="font-medium">批量登记产品事实</h2>
          <p className="text-sm text-gray-600">使用产品目录字段作为 CSV 或 XLSX 表头。相同 SKU 更新现有规格。</p>
          <label className="block text-sm">产品规格表
            <input type="file" name="file" required accept=".csv,.xlsx" className={input} />
          </label>
          <button type="submit" disabled={busy} className={primary}>导入规格</button>
        </form>
      </div>
    </section>
  );
}
