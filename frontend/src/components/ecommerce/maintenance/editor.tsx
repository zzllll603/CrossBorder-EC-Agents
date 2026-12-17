"use client";

import { FormEvent, ReactNode, useEffect, useId, useRef, useState } from "react";
import { Plus, Save, Trash2, X } from "lucide-react";
import type { Marketplace } from "@/lib/marketplaces";
import { Entry, Entity, Field, HistoryRow, RecordData, RESOURCES, fieldForMarketplace, historyRows, initialFields, initialRecord } from "./schema";

export const controlStyle = "min-w-0 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-950 outline-none transition focus:border-blue-600 focus:ring-2 focus:ring-blue-600/15 disabled:opacity-50";
export const buttonStyle = "inline-flex items-center justify-center gap-2 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 transition hover:bg-slate-50 focus-visible:ring-2 focus-visible:ring-blue-600 disabled:opacity-50";
export const primaryStyle = "inline-flex items-center justify-center gap-2 rounded-lg bg-blue-700 px-3.5 py-2 text-sm font-semibold text-white transition hover:bg-blue-800 focus-visible:ring-2 focus-visible:ring-blue-600 focus-visible:ring-offset-2 disabled:opacity-50";
const UPPERCASE_FIELDS = new Set(["sku", "country_of_origin"]);
const AMAZON_ITEM_IDS = new Set(["asin", "parent_asin"]);

export function Modal({ title, subtitle, busy, compact, onClose, children }: {
  title: string; subtitle?: string; busy: boolean; compact?: boolean; onClose: () => void; children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => { dialog.current?.showModal(); }, []);

  return (
    <dialog ref={dialog} aria-labelledby={titleId} onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}
      className={`m-auto max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] overflow-hidden rounded-xl border border-slate-200 bg-white p-0 text-slate-950 shadow-2xl backdrop:bg-slate-950/45 ${compact ? "max-w-md" : "max-w-4xl"}`}>
      <header className="flex items-center justify-between gap-4 border-b border-slate-200 px-5 py-4 sm:px-6">
        <div>
          <h2 id={titleId} className="text-lg font-semibold">{title}</h2>
          {subtitle && <p className="mt-0.5 text-sm text-slate-500">{subtitle}</p>}
        </div>
        <button type="button" aria-label="关闭" disabled={busy} onClick={onClose} className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 focus-visible:ring-2 focus-visible:ring-blue-600 disabled:opacity-50"><X size={18} /></button>
      </header>
      {children}
    </dialog>
  );
}

function EditField({ field, value, onChange, readOnly }: {
  field: Field; value: RecordData[string]; onChange: (value: string | boolean) => void; readOnly?: boolean;
}) {
  const text = typeof value === "string" || typeof value === "number" || typeof value === "boolean" ? String(value) : "";
  if (field.type === "toggle") {
    return (
      <label className="inline-flex min-h-10 items-center gap-2 self-end text-sm text-slate-700">
        <input type="checkbox" className="size-4 accent-blue-700" checked={value === true} onChange={(event) => onChange(event.target.checked)} />
        {field.label}
      </label>
    );
  }

  const multiline = field.type === "long" || field.type === "lines";
  return (
    <label className={`grid gap-1.5 self-start ${multiline ? "sm:col-span-2 lg:col-span-3" : ""}`}>
      <span className="text-sm font-medium text-slate-800">
        {field.label} {field.optional && <span className="font-normal text-slate-500">（选填）</span>}
      </span>
      {field.type === "choice" ? (
        <select className={controlStyle} required={!field.optional} value={text} onChange={(event) => onChange(event.target.value)}>
          <option value="">请选择</option>
          {field.options?.map(([id, label]) => <option value={id} key={id}>{label}</option>)}
        </select>
      ) : multiline ? (
        <textarea className={controlStyle} value={Array.isArray(value) ? value.join("\n") : text} required={!field.optional}
          maxLength={field.maxLength ?? (field.type === "long" ? 200 : undefined)} rows={field.key === "title" || field.key === "review_title" ? 2 : 4}
          onChange={(event) => onChange(event.target.value)} />
      ) : (
        <input className={`${controlStyle} ${readOnly ? "bg-slate-100 text-slate-600" : ""}`}
          type={field.type === "number" || field.type === "date" || field.type === "url" ? field.type : "text"} readOnly={readOnly}
          min={field.min} max={field.max} step={field.type === "number" ? field.step ?? "any" : undefined}
          required={!field.optional} pattern={field.pattern} maxLength={field.maxLength ?? (field.type === "url" ? 2083 : field.type ? undefined : 200)} value={text}
          onChange={(event) => onChange(event.target.value)} />
      )}
      {(readOnly || field.hint) && <small className="text-xs leading-4 text-slate-500">{readOnly ? "创建后固定" : field.hint}</small>}
    </label>
  );
}

function serialize(fields: Field[], data: RecordData, marketplace: Marketplace): RecordData {
  const result: RecordData = {};
  for (const field of fields) {
    const value = data[field.key];
    if (field.type === "toggle") result[field.key] = value === true;
    else if (field.type === "lines") {
      const items = Array.isArray(value) ? value.map(String) : String(value ?? "").split(/\r?\n/);
      result[field.key] = items.map((line) => line.trim()).filter(Boolean);
    } else if (field.type === "number") {
      if (value !== "" && value != null) result[field.key] = Number(value);
    } else {
      const text = String(value ?? "").trim();
      const uppercase = UPPERCASE_FIELDS.has(field.key) || (marketplace !== "CN" && AMAZON_ITEM_IDS.has(field.key));
      if (text || !field.optional) result[field.key] = uppercase ? text.toUpperCase() : text;
    }
  }
  return result;
}

export function EditorPanel({ entity, marketplace, entry, context, onClose, onSave }: {
  entity: Entity; marketplace: Marketplace; entry?: Entry; context: string;
  onClose: () => void; onSave: (values: RecordData) => Promise<void>;
}) {
  const resource = RESOURCES[entity];
  const [draft, setDraft] = useState<RecordData>(() => entry?.data ?? initialRecord(entity));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  function changeHistory(key: string, update: (rows: HistoryRow[]) => HistoryRow[]) {
    setDraft((current) => ({ ...current, [key]: update(historyRows(current[key])) }));
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const flattened = resource.sections.flatMap((section) => section.fields);
    const data = serialize(flattened, draft, marketplace);
    for (const series of resource.series ?? []) {
      data[series.key] = historyRows(draft[series.key]).map((row) => serialize(series.fields, row, marketplace) as HistoryRow);
    }
    setBusy(true);
    setError("");
    try {
      await onSave(data);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "保存失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto max-w-4xl space-y-5">
      <button type="button" disabled={busy} onClick={onClose} className="text-sm text-blue-700">← 返回商品数据维护</button>
      <h1 className="text-2xl font-semibold text-gray-900">{entry ? "编辑" : "新增"}{resource.singular}</h1>
      <p className="text-sm text-slate-600">{context}</p>
      <form onSubmit={submit} className="space-y-5">
        <div className="space-y-5">
          {resource.sections.map((section) => (
            <fieldset key={section.title} disabled={busy} className="min-w-0 rounded-xl border border-gray-200 bg-white p-5">
              <legend className="float-left mb-4 w-full text-base font-semibold text-gray-900">{section.title}</legend>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {section.fields.map((field) => <EditField key={field.key} field={fieldForMarketplace(field, marketplace)} value={draft[field.key]}
                  readOnly={!!entry && entity !== "keywords" && field.key === "asin"}
                  onChange={(value) => setDraft((current) => ({ ...current, [field.key]: value }))} />)}
              </div>
            </fieldset>
          ))}
          {resource.series?.map((series) => {
            const history = historyRows(draft[series.key]);
            return <fieldset key={series.key} disabled={busy} className="min-w-0 rounded-xl border border-gray-200 bg-white p-5">
              <legend className="float-left mb-4 w-full text-base font-semibold text-gray-900">{series.title}</legend>
              <div className="space-y-3">
                {history.map((row, index) => (
                  <div key={index} className="rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-3 sm:px-4">
                    <div className="mb-3 flex items-center justify-between gap-3">
                      <h3 className="text-sm font-medium text-slate-700">{String(row.captured_at || row.variant || `新${series.item}`)}</h3>
                      <button type="button" aria-label={`移除${series.item} ${index + 1}`} disabled={!series.optional && history.length <= 1}
                        onClick={() => changeHistory(series.key, (rows) => rows.filter((_, i) => i !== index))}
                        className="rounded-lg p-1.5 text-red-700 hover:bg-red-50 focus-visible:ring-2 focus-visible:ring-red-500 disabled:opacity-30"><Trash2 size={15} /></button>
                    </div>
                    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                      {series.fields.map((field) => <EditField key={field.key} field={fieldForMarketplace(field, marketplace)} value={row[field.key]}
                        onChange={(value) => changeHistory(series.key, (rows) => rows.map((item, i) => i === index ? { ...item, [field.key]: value } : item))} />)}
                    </div>
                  </div>
                ))}
                <button type="button" className={buttonStyle} disabled={series.maxItems != null && history.length >= series.maxItems}
                  onClick={() => changeHistory(series.key, (rows) => [...rows, initialFields(series.fields)])}>
                  <Plus size={16} /> 添加{series.item}
                </button>
              </div>
            </fieldset>;
          })}
        </div>
        <footer className="sticky bottom-0 space-y-2 rounded-xl border border-slate-200 bg-white px-5 py-3 sm:px-6">
          {error && <p role="alert" className="max-h-24 overflow-y-auto rounded-lg border border-red-200 bg-red-50 p-2.5 text-sm text-red-800">{error}</p>}
          <div className="flex justify-end gap-2">
            <button type="button" disabled={busy} onClick={onClose} className={buttonStyle}>取消</button>
            <button type="submit" disabled={busy} className={primaryStyle}><Save size={16} />{busy ? "保存中…" : "保存"}</button>
          </div>
        </footer>
      </form>
    </div>
  );
}

export function DeleteDialog({ entity, title, onClose, onDelete }: {
  entity: Entity; title: string; onClose: () => void; onDelete: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function remove() {
    setBusy(true);
    setError("");
    try { await onDelete(); } catch (failure) {
      setError(failure instanceof Error ? failure.message : "删除失败");
    } finally { setBusy(false); }
  }

  return (
    <Modal title={`删除${RESOURCES[entity].singular}`} onClose={onClose} busy={busy} compact>
      <div className="space-y-2 px-5 py-4 sm:px-6">
        <p className="break-words text-sm text-slate-800">删除「{title}」后将无法恢复。</p>
        {entity === "products" && <p className="text-sm text-slate-500">如有与此商品关联的评论，请先删除这些评论。</p>}
        {error && <p role="alert" className="rounded-lg bg-red-50 p-2.5 text-sm text-red-800">{error}</p>}
      </div>
      <footer className="flex justify-end gap-2 border-t border-slate-200 px-5 py-3 sm:px-6">
        <button type="button" autoFocus disabled={busy} onClick={onClose} className={buttonStyle}>取消</button>
        <button type="button" disabled={busy} onClick={() => void remove()}
          className="inline-flex items-center gap-2 rounded-lg bg-red-700 px-3 py-2 text-sm font-semibold text-white hover:bg-red-800 focus-visible:ring-2 focus-visible:ring-red-500 disabled:opacity-50"><Trash2 size={16} />{busy ? "删除中…" : "确认删除"}</button>
      </footer>
    </Modal>
  );
}
