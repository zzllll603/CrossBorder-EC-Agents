"use client";

import { memo, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { BASE_URL, downloadAuthorized } from "@/lib/api";

interface Props {
  content: string;
  streaming?: boolean;
}

export default memo(function AssistantMarkdown({ content, streaming = false }: Props) {
  const [downloadError, setDownloadError] = useState("");

  if (!content) {
    return streaming ? (
      <div role="status" className="flex items-center gap-1.5 py-1">
        <span className="sr-only">正在生成回复</span>
        <span aria-hidden="true" className="h-2 w-2 rounded-full bg-blue-500 motion-safe:animate-bounce" />
        <span aria-hidden="true" className="h-2 w-2 rounded-full bg-blue-500 motion-safe:animate-bounce [animation-delay:150ms]" />
        <span aria-hidden="true" className="h-2 w-2 rounded-full bg-blue-500 motion-safe:animate-bounce [animation-delay:300ms]" />
      </div>
    ) : null;
  }

  return (
    <div className="markdown-body min-w-0 text-sm">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          table: ({ node: _node, ...props }) => (
            <div className="markdown-table" role="region" aria-label="数据表，可横向滚动" tabIndex={0}>
              <table {...props} />
            </div>
          ),
          th: ({ node: _node, ...props }) => <th {...props} scope="col" />,
          p: ({ node, ...props }) => {
            const start = node?.position?.start.offset;
            // A pipe-delimited header is a paragraph until its delimiter row arrives.
            if (streaming && start !== undefined && /^\|[^\n]*(?:\n[\t |:-]*)?$/.test(content.slice(start).trimEnd())) {
              return null;
            }
            return <p {...props} />;
          },
          a: ({ href, children }) => {
            const base = new URL(BASE_URL);
            const target = href && URL.canParse(href, base) ? new URL(href, base) : null;
            if (target?.origin === base.origin && target.pathname.startsWith(`${base.pathname}/download/`)) {
              const name = target.pathname.split("/").at(-1) || "文件";
              return (
                <button type="button" className="text-blue-700 underline" onClick={() => {
                  setDownloadError("");
                  void downloadAuthorized(target.href, name).catch((error) => setDownloadError(error.message));
                }}>
                  {children}
                </button>
              );
            }
            return <a href={href}>{children}</a>;
          },
        }}
      >
        {content}
      </ReactMarkdown>
      {downloadError && <p role="alert" className="text-xs text-red-700">{downloadError}</p>}
    </div>
  );
});
