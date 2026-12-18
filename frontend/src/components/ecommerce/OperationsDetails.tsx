"use client";

import { useEffect, useState, type FormEvent } from "react";
import { operationsApi as api } from "./operationsApi";

type RecordRow = Record<string, unknown>;
type Report = { name: string; path: string; columns: Record<string,string> };
const reports: Record<string, Report[]> = {
  "广告中心": [
    {name:"投放表现",path:"ads/performance",columns:{target_id:"投放目标",start:"开始",end:"结束",maturity_status:"归因成熟度",attribution_days:"归因天数",report_scope:"口径",clicks:"点击",spend:"花费 (€)",ad_sales:"归因销售 (€)",acos:"ACOS",roas:"ROAS"}},
    {name:"活动配置 · BASE",path:"ads/campaigns",columns:{campaign_name:"活动",campaign_id:"活动 ID",status:"状态",targeting_type:"投放类型",daily_budget_eur:"日预算 (€)"}},
    {name:"目标日报 · BASE",path:"ads/targets",columns:{target_id:"目标",target_text:"投放词",match_type:"匹配类型",date:"报告日",bid_eur:"观察竞价 (€)",clicks:"点击",spend_eur:"花费 (€)",acos:"ACOS"}},
    {name:"搜索词 · BASE",path:"ads/search-terms",columns:{search_term:"搜索词",target_id:"目标",clicks:"点击",spend_eur:"花费 (€)",ad_sales_eur:"归因销售 (€)",acos:"ACOS",coverage:"覆盖范围"}},
  ],
  "市场分析": [
    {name:"搜索查询",path:"analytics/keywords",columns:{asin:"ASIN",search_query:"查询词",week_start:"周起始",asin_purchases:"商品购买量",total_purchases:"总购买量"}},
    {name:"市场词",path:"analytics/market-keywords",columns:{keyword:"关键词",snapshot_date:"观察日",provider:"来源",competition_index:"竞争指数",index_base:"指数基准"}},
    {name:"排名",path:"analytics/ranks",columns:{asin:"ASIN",keyword:"关键词",snapshot_date:"观察日",organic_rank:"自然排名",sponsored_rank:"广告排名",provider:"来源"}},
    {name:"竞品",path:"analytics/competitors",columns:{own_asin:"自有 ASIN",competitor_asin:"竞品 ASIN",snapshot_date:"观察日",price_eur:"售价 (€)",bsr:"类目排名",provider:"来源"}},
  ],
  "Listing 历史": [{name:"平台观察版本",path:"listing-history",columns:{version:"版本",updated_at:"更新时间 (UTC)",title:"标题",bullet_1:"要点",backend_terms:"搜索词",price:"价格",currency:"币种",content_status:"状态"}}],
  "库存中心": [{name:"采购在途 · BASE",path:"inventory/replenishments",columns:{sku:"SKU",po_id:"采购单",order_qty:"采购量",received_qty:"已收",in_transit_qty:"在途",eta:"预计到仓",status:"状态"}}],
  "利润中心": [{name:"结算交易抽样 · BASE",path:"finance/transactions",columns:{sku:"SKU",posted_date:"入账日",transaction_type:"类型",principal_eur:"本金 (€)",referral_fee_eur:"佣金 (€)",fba_fee_eur:"配送 (€)",tax_withheld_eur:"代扣税 (€)",net_amount_eur:"净额 (€)",coverage:"覆盖范围"}}],
  "规则设置": [
    {name:"导入阈值",path:"rules",columns:{sku:"SKU",rule_id:"规则",rule_version:"原始版本",max_acos:"ACOS 上限",min_profit_margin:"利润率下限",min_stock_days:"库存天数下限",min_clicks:"最低点击数"}},
    {name:"巡检修订",path:"rules/history",columns:{revision:"修订号",valid_from:"生效",valid_until:"截止",max_acos:"ACOS 上限",min_profit_margin:"利润率下限",min_stock_days:"库存天数下限",min_clicks:"最低点击数",actor:"操作人"}},
  ],
  "审计记录": [{name:"店铺事件",path:"audit/events",columns:{seq:"序号",created_at:"时间 (UTC)",stage:"事件",actor:"操作人",object_id:"对象",detail:"详情"}}],
};
export const detailTabs = Object.keys(reports);
const field = "rounded-lg border border-slate-200 bg-white px-3 py-2";
const primary = "rounded-lg bg-blue-600 px-3 py-2 text-white disabled:opacity-40";
const percentages = new Set(["acos","max_acos","min_profit_margin"]);

function display(key:string,value:unknown) {
  if(value == null) return "—";
  if(percentages.has(key)) return (Number(value)*100).toFixed(2)+"%";
  if(typeof value==="object") return <details><summary>查看详情</summary><pre className="max-w-md whitespace-pre-wrap">{JSON.stringify(value,null,2)}</pre></details>;
  return String(value);
}

type Props = {tab:string;store:string;batch:string;skus:string[];manageRules:boolean};
export function OperationsDetails({tab,store,batch,skus,manageRules}:Props) {
  const [index,setIndex]=useState(0), [selected,setSelected]=useState("");
  const [sample,setSample]=useState("SIM90"), [start,setStart]=useState(""), [end,setEnd]=useState("");
  const [generation,refresh]=useState(0);
  const report=reports[tab][index];
  const sku=skus.includes(selected)?selected:skus[0]||"";
  const history=report.path==="listing-history" || report.path==="rules/history";
  const performance=report.path==="ads/performance";
  const route=report.path==="listing-history"?"products/"+encodeURIComponent(sku)+"/listing-history":report.path;
  const query=new URLSearchParams({store,...(history?{sku}:{}),...(performance?{sample,...(start?{start}:{}),...(end?{end}:{})}:{})});
  return <section className="space-y-4 rounded-xl border bg-white p-5">
    <nav aria-label={tab} className="flex flex-wrap gap-2">
      {reports[tab].map((r,i)=><button key={r.path} className={i===index?primary:field} onClick={()=>setIndex(i)}>{r.name}</button>)}
    </nav>
    {(history || tab==="库存中心") && <label>商品　<select className={field} value={sku} onChange={e=>setSelected(e.target.value)}>
      {skus.map(s=><option key={s}>{s}</option>)}</select></label>}
    {performance && <div className="flex flex-wrap gap-3">
      <select aria-label="广告样本" className={field} value={sample} onChange={e=>setSample(e.target.value)}><option>SIM90</option><option>BASE</option></select>
      <label>从　<input type="date" className={field} value={start} onChange={e=>setStart(e.target.value)}/></label>
      <label>至　<input type="date" className={field} value={end} onChange={e=>setEnd(e.target.value)}/></label></div>}
    {(store==="S-DE" || history || tab==="审计记录") ? (!history || sku) &&
      <ReportTable key={[route,query,generation].join("/")} path={route+"?"+query} report={report} audit={tab==="审计记录"}/>
      : <p>该店铺暂无此报表。</p>}
    {tab==="库存中心" && store==="S-DE" && sku && <PlanForm key={sku} store={store} sku={sku}/>}
    {tab==="利润中心" && store==="S-DE" && <ProfitBreakdown store={store} skus={skus}/>}
    {report.path==="rules/history" && manageRules && sku && store==="S-DE" &&
      <RuleForm key={sku} store={store} sku={sku} batch={batch} saved={()=>refresh(v=>v+1)}/>}
  </section>;
}

function ProfitBreakdown({store,skus}:{store:string;skus:string[]}) {
  const [sku,setSku]=useState(""),[sample,setSample]=useState("SIM90"),[error,setError]=useState("");
  const [totals,setTotals]=useState<Record<string,number|null>>();
  useEffect(()=>{
    let active=true;
    setError("");setTotals(undefined);
    api<{totals:Record<string,number|null>}>("finance/profit?"+new URLSearchParams({store,sample,...(sku?{sku}:{})}))
      .then(r=>{if(active)setTotals(r.totals);}).catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[store,sku,sample]);
  const steps=[["未税净收入","net"],["货品成本","cogs"],["佣金","commission"],["配送费","fba"],["其他费用","other"],["广告花费","spend"],["贡献利润","profit"]];
  let level=Number(totals?.net||0);
  const bars=steps.map(([label,k],i)=>{
    const value=totals?.[k];
    const from=i===0||k==="profit"?0:level;
    const to=i===0||k==="profit"?Number(value||0):from-Number(value||0);
    level=to;
    return {label,value,from,to};
  });
  const min=Math.min(0,...bars.map(b=>Math.min(b.from,b.to)));
  const range=Math.max(0,...bars.map(b=>Math.max(b.from,b.to)))-min||1;
  return <div className="space-y-3 border-t pt-3"><h3 className="font-semibold">贡献利润拆解 · 模拟估算</h3>
    <div className="flex gap-2"><select className={field} value={sample} aria-label="利润样本" onChange={e=>setSample(e.target.value)}><option>SIM90</option><option>BASE</option></select>
      <select className={field} value={sku} aria-label="利润商品" onChange={e=>setSku(e.target.value)}><option value="">全店</option>{skus.map(s=><option key={s}>{s}</option>)}</select></div>
    {error && <p role="alert">{error}</p>}
    {totals && (bars.some(b=>b.value==null)?<p>该范围缺少完整成本或收入记录。</p>:bars.map((b,i)=>
      <div key={b.label} className="grid grid-cols-[6rem_1fr_7rem] items-center gap-2"><span>{b.label}</span>
        <div className="relative h-3 bg-slate-50"><div className={"absolute h-3 "+(i===0||i===6?"bg-blue-600":"bg-amber-500")}
          style={{left:(Math.min(b.from,b.to)-min)/range*100+"%",width:Math.abs(b.to-b.from)/range*100+"%"}}/></div>
        <span className="text-right tabular-nums">{Number(b.value).toLocaleString("de-DE",{style:"currency",currency:"EUR"})}</span></div>))}
  </div>;
}

function ReportTable({path,report,audit}:{path:string;report:Report;audit:boolean}) {
  const [pages,setPages]=useState<number[]>([0]), [rows,setRows]=useState<RecordRow[]>();
  const [error,setError]=useState("");
  const cursor=pages[pages.length-1];
  useEffect(()=>{
    let active=true;
    setRows(undefined);setError("");
    api<RecordRow[]>(path+"&limit=21"+(audit?(cursor?"&before="+cursor:""):"&offset="+cursor))
      .then(r=>{if(active)setRows(r);}).catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[path,cursor,audit]);
  if(error)return <p role="alert">{error}</p>;
  if(!rows)return <p>正在读取…</p>;
  return <><div className="overflow-x-auto"><table className="w-full text-left">
    <thead><tr>{Object.values(report.columns).map(c=><th className="whitespace-nowrap p-2" key={c}>{c}</th>)}</tr></thead>
    <tbody>{rows.slice(0,20).map((r,i)=><tr className="border-t" key={i}>{Object.keys(report.columns).map(k=>
      <td className="min-w-20 p-2" key={k}>{display(k,r[k])}</td>)}</tr>)}</tbody></table></div>
    {!rows.length && <p>暂无记录。</p>}
    {(pages.length>1 || rows.length>20) && <div className="flex gap-2">
      <button className={field} disabled={pages.length===1} onClick={()=>setPages(p=>p.slice(0,-1))}>上一页</button>
      <button className={field} disabled={rows.length<=20} onClick={()=>setPages(p=>[...p,audit?Number(rows[19].seq):cursor+20])}>下一页</button></div>}</>;
}

function numeric(label:string,name:string,min:number,value?:number,step=1) {
  return <label key={name} className="grid gap-1">{label}
    <input className={field} type="number" name={name} min={min} step={step} defaultValue={value} required/></label>;
}

function PlanForm({store,sku}:{store:string;sku:string}) {
  const [message,setMessage]=useState(""),[busy,setBusy]=useState(false);
  async function submit(e:FormEvent<HTMLFormElement>){
    e.preventDefault();
    const values=Object.fromEntries(new FormData(e.currentTarget));
    setBusy(true);setMessage("");
    try{
      const r=await api<{status:string;as_of:string;conservative:number;optimistic:number;eligible_inbound:number}>("inventory/plan",{store,sku,...values});
      setMessage(r.status==="ESTIMATE"?r.as_of+" · 保守建议 "+r.conservative+" 件，按期到仓建议 "+r.optimistic+" 件（可计入在途 "+r.eligible_inbound+" 件）。":r.status==="STOCKOUT_IN_DEMAND_WINDOW"?"需求窗口含断货日，需人工估算需求。":"历史不足，暂无法估算。");
    }catch(e){setMessage((e as Error).message);}finally{setBusy(false);}
  }
  return <form onSubmit={submit} onChange={()=>setMessage("")} className="space-y-3 border-t pt-4">
    <h3 className="font-semibold">模拟补货测算 · SIM90</h3><div className="grid gap-2 sm:grid-cols-4">
      {numeric("采购周期（天）","procurement_days",0)}{numeric("头程周期（天）","transit_days",0)}
      {numeric("入仓缓冲（天）","receiving_days",0)}{numeric("复核周期（天）","review_days",1)}
      {numeric("安全库存（件）","safety_stock",0)}{numeric("最小采购量","minimum_order",1,1)}{numeric("每箱件数","case_size",1,1)}
    </div><button className={primary} disabled={busy}>计算建议数量</button><output className="block">{message}</output></form>;
}

function RuleForm({store,sku,batch,saved}:{store:string;sku:string;batch:string;saved:()=>void}) {
  const [message,setMessage]=useState(""),[busy,setBusy]=useState(false);
  async function submit(e:FormEvent<HTMLFormElement>){
    e.preventDefault();
    const values=Object.fromEntries(new FormData(e.currentTarget));
    setMessage("");setBusy(true);
    try{
      const r=await api<{revision:number}>("rules",{store,sku,batch,...values});
      setMessage("已保存修订 "+r.revision);saved();
    }catch(e){setMessage((e as Error).message);}finally{setBusy(false);}
  }
  return <form className="space-y-3 border-t pt-4" onSubmit={submit}><h3 className="font-semibold">修订模拟巡检阈值</h3>
    <div className="grid gap-2 sm:grid-cols-4">{numeric("当前修订号（初版为 0）","expected_revision",0,0)}
      {numeric("ACOS 上限（小数）","max_acos",0.000001,undefined,0.000001)}{numeric("利润率下限（小数）","min_profit_margin",-1,undefined,0.000001)}
      {numeric("库存天数下限","min_stock_days",1)}{numeric("最低点击数","min_clicks",1)}
      <label>生效日<input type="date" name="valid_from" className={field} required/></label>
      <label>截止日<input type="date" name="valid_until" className={field} required/></label>
    </div><button className={primary} disabled={busy}>保存新修订</button><output className="block">{message}</output></form>;
}
