"use client";

import { ApprovalNotice } from "@/components/ecommerce/PublishButton";
import { useState } from "react";
import { InterruptData, ListingContent, ListingDecision } from "@/lib/types";

export function ListingCopy({ content }: { content: ListingContent }) {
  return (
    <div className="space-y-2 break-words text-sm text-gray-900">
      {content.title && <p className="font-semibold">{content.title}</p>}
      {!!content.bullets?.length && (
        <ol className="list-decimal space-y-1 pl-5">
          {content.bullets.map((bullet, index) => <li key={index}>{bullet}</li>)}
        </ol>
      )}
      {content.description && <p className="whitespace-pre-wrap">{content.description}</p>}
    </div>
  );
}

export default function ListingReview({
  data, busy, onDecision,
}: {
  data: InterruptData;
  busy: boolean;
  onDecision: (decision: ListingDecision, feedback: string) => void;
}) {
  const [feedback, setFeedback] = useState("");
  return (
    <section className="mx-6 mb-3 shrink-0 overflow-y-auto rounded-xl border border-blue-200 bg-blue-50 p-4 max-h-[46vh]">
      <div className="mx-auto max-w-3xl space-y-3">
        <h2 className="font-semibold text-blue-900">审核 Listing · {data.marketplace} · {data.sku}</h2>
        <p className="text-xs text-gray-700">
          {data.validation?.passed ? "自动校验通过，批准后保存为正式版本。" : "自动校验未通过，请填写修改意见或拒绝。"}
        </p>
        {data.message && <p role="alert" className="text-sm text-red-700">{data.message}</p>}
        {!!data.validation?.issues.length && (
          <ul className="list-disc pl-5 text-sm text-red-800">
            {data.validation.issues.map((issue, index) => <li key={index}>{issue}</li>)}
          </ul>
        )}
        {data.content && <div className="rounded-lg bg-white p-3"><ListingCopy content={data.content} /></div>}
        <ApprovalNotice key={data.draft_id} marketplace={data.marketplace} sku={data.sku} />
        <textarea
          aria-label="Listing 修改意见"
          placeholder="填写修改意见"
          className="w-full rounded-lg border border-blue-200 bg-white p-2 text-sm"
          rows={2}
          maxLength={2000}
          value={feedback}
          onChange={(event) => setFeedback(event.target.value)}
          disabled={busy}
        />
        <div className="flex flex-wrap gap-2 text-sm">
          {data.allowed_decisions?.includes("approve") && (
            <button disabled={busy} onClick={() => onDecision("approve", "")}
              className="rounded-lg bg-blue-700 px-3 py-2 text-white disabled:opacity-50">批准并保存</button>
          )}
          <button disabled={busy || !feedback.trim()} onClick={() => onDecision("revise", feedback.trim())}
            className="rounded-lg border border-blue-300 bg-white px-3 py-2 text-blue-900 disabled:opacity-50">提交修改</button>
          <button disabled={busy} onClick={() => onDecision("reject", feedback.trim())}
            className="rounded-lg px-3 py-2 text-red-800 disabled:opacity-50">拒绝</button>
        </div>
      </div>
    </section>
  );
}
