import type { Marketplace } from "@/lib/marketplaces";

export type Entity = "products" | "reviews" | "keywords";
type Cell = string | number | boolean | null | undefined;
export type HistoryRow = Record<string, Cell>;
export type RecordData = Record<string, Cell | string[] | HistoryRow[]>;

export interface Entry {
  id: string;
  revision: number;
  data: RecordData;
  created_at: string;
  updated_at: string;
}

export interface EntryPage {
  items: Entry[];
  total: number;
}

export interface DatasetSummary {
  marketplace: Marketplace;
  marketplace_id: string | null;
  locale: string;
  currency: string;
  counts: Record<Entity, number>;
  seeded: boolean;
}

type Choice = readonly [string, string];
type FieldType = "text" | "long" | "lines" | "number" | "toggle" | "choice" | "date" | "url";
export interface Field {
  key: string;
  label: string;
  type?: FieldType;
  optional?: boolean;
  pattern?: string;
  maxLength?: number;
  min?: number;
  max?: number;
  step?: number;
  options?: readonly Choice[];
  hint?: string;
  initial?: Cell;
}

interface Section {
  title: string;
  fields: Field[];
}

interface Series {
  key: "snapshots" | "metrics" | "images";
  title: string;
  item: string;
  fields: Field[];
  optional?: boolean;
  maxItems?: number;
}

interface Resource {
  label: string;
  singular: string;
  search: string;
  sections: Section[];
  series?: Series[];
}

const requiredAsin: Field = { key: "asin", label: "ASIN", pattern: "[A-Za-z0-9]{10}", maxLength: 10 };
const capturedAt: Field = { key: "captured_at", label: "采样日期", type: "date" };

const CHANNELS: readonly Choice[] = [["FBA", "亚马逊配送（FBA）"], ["FBM", "卖家配送（FBM）"]];
const LOCAL_CHANNELS: readonly Choice[] = [["FBA", "模拟仓配（FBA）"], CHANNELS[1]];

export function fulfillmentChannels(marketplace: Marketplace): readonly Choice[] {
  return marketplace === "CN" ? LOCAL_CHANNELS : CHANNELS;
}
export const KEYWORD_KINDS: readonly Choice[] = [["core", "核心词"], ["long_tail", "长尾词"]];
export const SEARCH_INTENTS: readonly Choice[] = [
  ["category", "品类"], ["feature", "功能"], ["style", "风格"], ["brand", "品牌"], ["use_case", "使用场景"],
];
const FEATURE_OPTIONS: readonly Choice[] = [["true", "支持"], ["false", "不支持"]];
const PRODUCT_FEATURES = [
  ["luminous_hands", "夜光指针"], ["removable_strap", "表带可拆卸"], ["hidden_strap_end", "隐藏式表带末端"],
  ["swimming_suitable", "适合游泳"], ["diving_suitable", "适合潜水"], ["gps", "GPS"],
  ["bluetooth", "蓝牙"], ["heart_rate_monitoring", "心率监测"], ["step_counter", "计步"],
  ["touchscreen", "触屏"], ["cellular", "移动网络"], ["solar_charging", "太阳能充电"],
  ["smart_notifications", "消息通知"],
];

export const RESOURCES: Record<Entity, Resource> = {
  products: {
    label: "商品目录", singular: "商品", search: "搜索 ASIN、产品 SKU、标题或品牌",
    sections: [
      { title: "商品标识", fields: [
        requiredAsin,
        { key: "sku", label: "产品 SKU", maxLength: 40, hint: "知识库上传和 Listing 任务共用此 SKU。" },
        { key: "brand", label: "品牌" },
        { key: "manufacturer", label: "制造商" }, { key: "model_number", label: "型号" },
        { key: "product_type", label: "商品类型", type: "choice", initial: "WATCH", options: [["WATCH", "手表（WATCH）"]] },
        { key: "browse_node", label: "浏览节点（Browse Node ID）", pattern: "[0-9]{1,20}", maxLength: 20 },
        { key: "category_path", label: "类目路径", hint: "例如 Fashion > Women > Watches" },
        { key: "country_of_origin", label: "原产国", pattern: "[A-Za-z]{2}", maxLength: 2, hint: "两位国家代码，例如 CN" },
        { key: "external_id_type", label: "外部商品编码类型", type: "choice", optional: true, options: [["UPC", "UPC"], ["EAN", "EAN"]] },
        { key: "external_id", label: "UPC / EAN 编码", optional: true, pattern: "[0-9]{12,13}", maxLength: 13 },
        { key: "parent_asin", label: "父商品 ASIN", pattern: "[A-Za-z0-9]{10}", maxLength: 10, optional: true },
        { key: "variation_theme", label: "变体主题", optional: true, hint: "填写父商品 ASIN 时同时指定主题" },
      ] },
      { title: "销售页面", fields: [
        { key: "title", label: "商品标题", type: "long", maxLength: 200 },
        { key: "bullet_points", label: "商品要点", type: "lines", hint: "每行填写一个要点，共 1–5 条，每条最多 200 字符" },
        { key: "description", label: "商品描述", type: "long", maxLength: 2000 },
      ] },
      { title: "手表规格", fields: [
        { key: "color", label: "商品颜色" }, { key: "case_material", label: "表壳材质" },
        { key: "case_shape", label: "表壳形状", type: "choice", optional: true,
          options: [["rectangular", "矩形"], ["round", "圆形"], ["square", "方形"], ["oval", "椭圆形"]] },
        { key: "strap_material", label: "表带材质" }, { key: "strap_color", label: "表带颜色" },
        { key: "movement", label: "机芯", type: "choice", options: [["quartz", "石英"], ["automatic", "自动机械"], ["mechanical", "手动机械"], ["digital", "电子"]] },
        { key: "display_type", label: "显示方式", type: "choice", options: [["analog", "指针"], ["digital", "数字"], ["analog_digital", "指针与数字"]] },
        { key: "case_diameter_mm", label: "表壳直径（mm）", type: "number", min: 0.01 },
        { key: "case_thickness_mm", label: "表壳厚度（mm）", type: "number", min: 0.01 },
        { key: "strap_width_mm", label: "表带宽度（mm）", type: "number", min: 0.01 },
        { key: "water_resistance_atm", label: "防水等级（ATM）", type: "number", min: 0, max: 100 },
        { key: "weight_g", label: "商品重量（g）", type: "number", min: 0.01 },
        { key: "warranty_months", label: "质保（月）", type: "number", min: 0, max: 240, step: 1 },
      ] },
      { title: "产品功能", fields: PRODUCT_FEATURES.map<Field>(([key, label]) => (
        { key, label, type: "choice", optional: true, options: FEATURE_OPTIONS }
      )) },
      { title: "包裹尺寸和重量", fields: [
        { key: "package_length_mm", label: "长度（mm）", type: "number", min: 0.01 },
        { key: "package_width_mm", label: "宽度（mm）", type: "number", min: 0.01 },
        { key: "package_height_mm", label: "高度（mm）", type: "number", min: 0.01 },
        { key: "package_weight_g", label: "包装后重量（g）", type: "number", min: 0.01 },
      ] },
    ],
    series: [{ key: "snapshots", title: "报价与表现快照", item: "报价快照", maxItems: 90, fields: [
      capturedAt,
      { key: "price", label: "报价", type: "number", min: 0, step: 0.01 },
      { key: "list_price", label: "标价", type: "number", min: 0, step: 0.01, optional: true },
      { key: "shipping_price", label: "运费", type: "number", min: 0, step: 0.01, initial: 0 },
      { key: "stock", label: "库存", type: "number", min: 0, step: 1 },
      { key: "condition", label: "商品状况", type: "choice", initial: "new", options: [["new", "全新"], ["used_like_new", "二手 · 如新"], ["used_good", "二手 · 良好"]] },
      { key: "fulfillment_channel", label: "履约渠道", type: "choice", options: CHANNELS },
      { key: "seller_name", label: "卖家名称" },
      { key: "sales_rank", label: "销售排名", type: "number", min: 1, step: 1 },
      { key: "rating", label: "商品评分", type: "number", min: 0, max: 5, hint: "无评分时填写 0 分，有评分时填写 1–5 分" },
      { key: "review_count", label: "评分数量", type: "number", min: 0, step: 1 },
      { key: "featured_offer", label: "推荐报价（Featured Offer）", type: "toggle", initial: false },
    ] }, { key: "images", title: "商品图片信息（选填）", item: "图片", optional: true, maxItems: 9, fields: [
      { key: "variant", label: "图片位置", type: "choice", options: [
        ["MAIN", "主图"], ...Array.from({ length: 8 }, (_, index) => [`PT0${index + 1}`, `附图 ${index + 1}`] as const),
      ] },
      { key: "url", label: "图片网址", type: "url", pattern: "https?://.+" },
      { key: "width", label: "宽度（px）", type: "number", min: 1, max: 20000, step: 1 },
      { key: "height", label: "高度（px）", type: "number", min: 1, max: 20000, step: 1 },
    ] }],
  },
  reviews: {
    label: "消费者评论", singular: "评论", search: "搜索 ASIN、评论标题或正文",
    sections: [
      { title: "评论信息", fields: [
        { ...requiredAsin, hint: "填写同一站点已登记的商品 ASIN" },
        { key: "reviewer_alias", label: "评论者昵称" },
        { key: "rating", label: "星级", type: "number", min: 1, max: 5, step: 1 },
        { ...capturedAt, label: "评论日期" },
        { key: "helpful_votes", label: "有帮助票数", type: "number", min: 0, step: 1, initial: 0 },
        { key: "variant_label", label: "购买变体", optional: true },
        { key: "review_title", label: "评论标题", type: "long" },
        { key: "content", label: "评论正文", type: "long", maxLength: 2500 },
        { key: "verified_purchase", label: "已验证购买", type: "toggle", initial: false },
        { key: "vine", label: "Vine 评论", type: "toggle", initial: false },
      ] },
    ],
  },
  keywords: {
    label: "关键词", singular: "关键词", search: "搜索关键词或关联 ASIN",
    sections: [
      { title: "搜索词信息", fields: [
        { key: "keyword", label: "关键词" },
        { key: "kind", label: "关键词类型", type: "choice", options: KEYWORD_KINDS },
        { ...requiredAsin, label: "关联 ASIN", optional: true },
        { key: "search_intent", label: "搜索意图", type: "choice", options: SEARCH_INTENTS },
      ] },
    ],
    series: [{ key: "metrics", title: "搜索与转化指标", item: "指标快照", maxItems: 90, fields: [
      capturedAt, { key: "search_volume", label: "搜索量", type: "number", min: 0, step: 1 },
      { key: "competition", label: "竞争度", type: "number", min: 0, max: 1, hint: "0–1 之间的小数" },
      { key: "impressions", label: "曝光量", type: "number", min: 0, step: 1 },
      { key: "clicks", label: "点击量", type: "number", min: 0, step: 1 },
      { key: "cart_adds", label: "加购量", type: "number", min: 0, step: 1 },
      { key: "purchases", label: "购买量", type: "number", min: 0, step: 1 },
      { key: "sponsored_cpc", label: "广告单次点击成本", type: "number", min: 0, step: 0.01, optional: true },
      { key: "search_frequency_rank", label: "搜索频率排名", type: "number", min: 1, step: 1, optional: true },
    ] }],
  },
};

export function fieldForMarketplace(field: Field, marketplace: Marketplace): Field {
  if (marketplace !== "CN") return field;
  if (field.key === "asin" || field.key === "parent_asin") {
    const label = field.key === "parent_asin" ? "父商品编号" : field.optional ? "关联商品编号" : "商品编号";
    return { ...field, label, pattern: "[A-Za-z0-9][A-Za-z0-9_\\-]{0,63}", maxLength: 64,
      hint: field.hint?.replace("商品 ASIN", "商品编号") };
  }
  if (field.key === "variation_theme") return { ...field, hint: field.hint?.replace("商品 ASIN", "商品编号") };
  if (field.key === "fulfillment_channel") return { ...field, options: fulfillmentChannels(marketplace) };
  if (field.key === "vine") return { ...field, label: "Vine 评论（模拟）" };
  return field;
}

export function initialFields(fields: Field[]): HistoryRow {
  return Object.fromEntries(fields.filter((field) => field.initial !== undefined).map((field) => [field.key, field.initial]));
}

export function initialRecord(entity: Entity): RecordData {
  const { sections, series } = RESOURCES[entity];
  const data: RecordData = initialFields(sections.flatMap((section) => section.fields));
  for (const item of series ?? []) data[item.key] = item.optional ? [] : [initialFields(item.fields)];
  return data;
}

export function historyRows(value: RecordData[string]): HistoryRow[] {
  return Array.isArray(value) && value.every((item) => typeof item === "object") ? value : [];
}
