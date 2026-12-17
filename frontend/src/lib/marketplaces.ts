export const MARKETPLACES = [
  { id: "DE", label: "德国站", locale: "de-DE", currency: "EUR" },
  { id: "UK", label: "英国站", locale: "en-GB", currency: "GBP" },
  { id: "US", label: "美国站", locale: "en-US", currency: "USD" },
  { id: "FR", label: "法国站", locale: "fr-FR", currency: "EUR" },
  { id: "IT", label: "意大利站", locale: "it-IT", currency: "EUR" },
  { id: "ES", label: "西班牙站", locale: "es-ES", currency: "EUR" },
  { id: "CN", label: "中国站（本地运营）", locale: "zh-CN", currency: "CNY" },
] as const;

export type Marketplace = typeof MARKETPLACES[number]["id"];

export function simulatorSourceLabel(marketplace: string) {
  return marketplace === "CN" ? "中国站商品维护数据" : "商品维护数据";
}
