export const OPERATION_LABELS = {
  competitors: "竞品分析",
  keywords: "关键词调研",
  reviews: "评论分析",
  listing: "生成并校验 Listing",
};

export type Operation = keyof typeof OPERATION_LABELS;

export type TaskSummary = {
  id: string;
  status: string;
  updated_at: string;
  request: {
    marketplace: string;
    operations: Operation[];
    product_sku?: string;
  };
};

export type TaskDetail = TaskSummary & {
  report_available: boolean;
  report_runs: { run_id: string; status: string; created_at: string }[];
  steps: Partial<Record<Operation, {
    status: string;
    attempts: number;
    elapsed_ms?: number;
    error?: string;
    message?: string;
  }>>;
  history: {
    type: string;
    run_id?: string;
    step?: Operation;
    timestamp: string;
    status?: string;
    elapsed_ms?: number;
    error_code?: string;
  }[];
  draft?: {
    id: string;
    status: string;
    content: { title?: string; bullets?: string[]; description?: string };
    validation: { passed: boolean; issues?: string[] };
  };
  review?: { status: string; feedback: string };
};
