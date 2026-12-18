"use client";

import { useEffect, useState } from "react";
import { Activity, FileSpreadsheet, RefreshCw, ShieldCheck } from "lucide-react";
import { operationsApi as api } from "./operationsApi";
import { OperationsDetails, detailTabs } from "./OperationsDetails";
import { StoreKnowledge } from "./StoreKnowledge";

type Workspace = {stores:string[]; roles:string[]; version:number; batch:string|null};
type ImportReport = {import_id:string; digest:string; preflight_version:number; state:string; base_rows:number;
  job?:{state:string;error_message:string|null};
  counts:Record<string,number>; errors:{sheet:string;row:number;column:string;message:string}[]; ambiguous_skus:string[]};
type NumberValue = number|null;
type Metrics = {sales:number;units:number;sessions:number;profit:NumberValue;spend:NumberValue;acos:NumberValue;
  margin:NumberValue;conversion:NumberValue;pending:number;ad_sales:NumberValue;tacos:NumberValue; clicks:number};
type Product = Metrics & {sku:string; stock:{available:NumberValue;cover:NumberValue;inbound:NumberValue;eta:string|null;demand:string};
  comparison:Record<string,{previous:number;current:number;change:NumberValue}>; mature:{start:string;end:string;acos:NumberValue}|null};
type Warning = {sku:string;message:string;code:string;id?:string;acknowledged_by?:string;end?:string};
type Dashboard = {start:string;end:string;coverage:string;observed:number;expected:number;totals:Metrics;
  daily:(Metrics & {date:string;complete:boolean})[];products:Product[];alerts:Warning[]};
type Effect = {before:Metrics;after:Metrics;message:string;simulated_as_of:string};
type Step = {seq:number;stage:string;created_at:string;detail:Partial<Effect>&{role?:string;reason?:string;comment?:string}};
type Task = {id:string;state:string;events:Step[]};
type Action = {id:string;decision:string;state:string;proposal_version:number;payload_hash:string;batch:string;
  payload:{sku:string;store:string;platform:string;resource:string;before:string|null;desired:unknown;scenario:string;change_rate?:number};
  expired:boolean;reason:string;events:Step[];verification:unknown};
type Mapping = {seller_sku:string;product_ref:string;platform_item_id:string|null;platform:string;fulfillment:string;listing_state:string;sample_set:string};

const text:Record<string,string> = {PROPOSAL_CREATED:"已关联方案",WAITING_GRAPH:"已批准，等待恢复任务",EFFECT_REPLAY:"已模拟复盘",EXPIRED:"已过期",PENDING:"待审批",APPROVED:"已批准",REJECTED:"已拒绝",QUEUED:"排队中",STALE:"已失效",
  VERIFYING:"已受理，待核对",SUCCEEDED:"回读一致",BLOCKED:"已拦截",UNKNOWN:"结果未知，已冻结",PARTIAL:"字段不一致",
  FAILED:"执行失败",NOT_EXECUTED:"未执行",SUBMITTED:"模拟已提交",DONE:"巡检完成",ANALYZED:"已分析",CANCELLED:"已取消",
  business:"经营分析",advertising:"广告优化",inventory:"库存分析",profit:"利润分析"};
const button = "rounded-lg bg-blue-600 px-3 py-2 font-medium text-white hover:bg-blue-700 disabled:opacity-40";
const field = "rounded-lg border border-slate-200 bg-white px-3 py-2";
const panel = "rounded-xl border border-slate-200 bg-white p-5";
const number = (n:NumberValue) => n==null?"—":n.toLocaleString("zh-CN",{maximumFractionDigits:2});
const eur = (n:NumberValue) => n==null?"—":"€"+n.toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2});
const rate = (n:NumberValue) => n==null?"—":(n*100).toFixed(2)+"%";

type Connection = {id:string;store:string;dataset:string;last_day?:string;marketplace:string;currency:string;provider:string;report_start?:string;report_end?:string};
type SyncStatus = {id:string;state:string;attempts:number;rows_changed:number;reason:string|null};

function ReadOnlyReports({store}:{store:string}) {
  const [connections,setConnections]=useState<Connection[]>([]);
  const [job,setJob]=useState<SyncStatus>();
  const [error,setError]=useState("");
  const [sending,setSending]=useState(false);
  useEffect(()=>{
    let active=true;
    api<Connection[]>("integrations").then(list=>{if(active)setConnections(list.filter(c=>c.store===store));})
      .catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[store,job?.state]);
  useEffect(()=>{
    if(!job||["FAILED","DONE"].includes(job.state))return;
    let active=true;
    const handle=setTimeout(()=>api<SyncStatus>("sync/jobs/"+job.id).then(j=>{if(active)setJob(j);})
      .catch(e=>{if(active)setError(e.message);}),3000);
    return ()=>{active=false;clearTimeout(handle);};
  },[job]);
  async function load(c:Connection){
    setSending(true);
    setError("");
    try{
      const r=await api<{id:string}>("sync/jobs",{integration:c.id,key:crypto.randomUUID()});
      setJob(await api<SyncStatus>("sync/jobs/"+r.id));
    }catch(e){setError((e as Error).message);}finally{setSending(false);}
  }
  return <section className={panel+" space-y-3"}>
    <h3 className="font-semibold">授权日报 · 只读</h3>
    <p>同步结果独立存储，不进入模拟看板或模型上下文。仅在确认已获数据使用许可后发起同步。</p>
    {error&&<p className="text-red-700">{error}</p>}
    {!connections.length&&<p>当前店铺未配置只读连接。</p>}
    {connections.map(c=><div key={c.id} className="flex flex-wrap items-center gap-3">
      <span>{c.marketplace} · {c.currency} · {c.dataset==="sales"?"销售":"广告"} · {c.provider} · 已同步至 {c.last_day||"暂无"}
        {c.report_start&&" · 授权报告 "+c.report_start+" 至 "+c.report_end}</span>
      <button className={field} disabled={sending||!!(job&&!["FAILED","DONE"].includes(job.state))} onClick={()=>load(c)}>同步授权日报</button>
    </div>)}
    {job&&<p>{job.state==="DONE"?"同步完成":job.state==="FAILED"?"同步失败":job.state==="RETRY"?"等待重试":"同步中"} · 尝试 {job.attempts} 次 · 更新 {job.rows_changed} 条　{job.reason}</p>}
  </section>;
}

function Timeline({steps}:{steps:Step[]}) {
  return <ol className="mt-2 flex flex-wrap gap-3 text-xs text-slate-500">
    {steps.map(s=><li key={s.seq}>{s.created_at.slice(11,19)} UTC · {text[s.detail.role||s.stage]||s.stage} {s.detail.reason||s.detail.comment}</li>)}
  </ol>;
}

function Trend({data}:{data:Dashboard}) {
  const [metric,setMetric] = useState<"sales"|"profit"|"spend">("sales");
  const values=data.daily.map(d=>d[metric]??0);
  const max=Math.max(1,...values),min=Math.min(0,...values);
  const y=(v:number)=>120-110*(v-min)/(max-min);
  const days=1+(Date.parse(data.end)-Date.parse(data.start))/86400000;
  const x=(day:string)=>8+780*((Date.parse(day)-Date.parse(data.start))/86400000)/Math.max(1,days-1);
  return <section className={panel}>
    <div className="flex items-center justify-between"><h3 className="font-semibold">每日趋势 · EUR</h3>
      <select aria-label="趋势指标" className={field} value={metric} onChange={e=>setMetric(e.target.value as typeof metric)}>
        <option value="sales">销售额</option><option value="profit">贡献利润</option><option value="spend">广告花费</option>
      </select></div>
    <div className="flex items-stretch gap-2 pt-3"><div className="flex flex-col justify-between text-xs text-slate-500"><span>{number(max)}</span><span>{number(min)}</span></div>
      <svg className="h-36 flex-1 min-w-0" viewBox="0 0 800 130" preserveAspectRatio="none" role="img" aria-label="每日指标趋势">
        {[max,max/2,0].map(n=><line key={n} x1="0" x2="800" y1={y(n)} y2={y(n)} stroke="#e2e8f0"/>)}
        {data.daily.map((day,i)=>{
          const prev=data.daily[i-1],val=day[metric];
          if(val==null||!day.complete)return null;
          return <g key={day.date}>
            {prev?.complete && prev[metric]!=null && Date.parse(day.date)-Date.parse(prev.date)===86400000 &&
              <line x1={x(prev.date)} y1={y(prev[metric])} x2={x(day.date)} y2={y(val)} stroke="#2563eb" strokeWidth="2"/>}
            <circle cx={x(day.date)} cy={y(val)} r="3" fill="#2563eb"><title>{day.date+" · "+eur(val)}</title></circle>
          </g>;
        })}
      </svg></div><div className="ml-12 flex justify-between text-xs text-slate-500"><span>{data.start}</span><span>{data.end}</span></div>
  </section>;
}

function Effects({action}:{action:Action}){
  const effect=action.events.find(e=>e.stage==="EFFECT_REPLAY")?.detail;
  if(!effect?.before||!effect.after)return null;
  const {before,after}=effect;
  return <div className="rounded-lg bg-blue-50 p-3 leading-7">
    <strong>模拟复盘 · 虚拟时间推进至 {effect.simulated_as_of}（第 14 天）</strong>
    <p>变更前后各七天　销量 {before.units} → {after.units}　花费 {eur(before.spend)} → {eur(after.spend)}　ACOS {rate(before.acos)} → {rate(after.acos)}　TACOS {rate(before.tacos)} → {rate(after.tacos)}　贡献利润 {eur(before.profit)} → {eur(after.profit)}</p>
    <p>{effect.message}</p>
  </div>;
}

function Results({data}:{data:Dashboard}) {
  const t=data.totals;
  return <>
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {[["销售额",eur(t.sales)],["销售件数",number(t.units)],["广告花费",eur(t.spend)],["贡献利润 · 估算",eur(t.profit)],
        ["访问量",number(t.sessions)],["件数转化率",rate(t.conversion)],["ACOS",rate(t.acos)],["贡献利润率",rate(t.margin)]].map(([label,value])=>
        <div key={label} className={panel}><p className="text-xs text-slate-500">{label}</p><strong className="mt-1 block text-xl tabular-nums">{value}</strong></div>)}
    </div>
    <p className="text-xs text-slate-600">{data.coverage==="COMPLETE"?"完整":"部分覆盖，仅合计已知日报"} · {data.observed}/{data.expected} 条商品日报　{t.pending} 条广告归因未确认或未成熟，整体 ACOS 包含这些记录。缺值显示为 —。</p>
    {data.daily.length>1&&<Trend data={data}/>}
    <section className={panel}><h3 className="mb-3 font-semibold">商品表现与期末库存</h3>
      <div className="overflow-x-auto"><table className="w-full whitespace-nowrap text-right text-sm tabular-nums">
        <thead><tr>{["SKU","销量","销售额","广告花费","ACOS","TACOS","利润","可售","在途","可售天数","预计到仓"].map(k=>
          <th key={k} className="bg-slate-50 p-2 text-right font-medium first:text-left">{k}</th>)}</tr></thead>
        <tbody>{data.products.map(p=><tr key={p.sku} className="border-b border-slate-100">
          <td className="p-2 text-left font-medium">{p.sku}</td><td>{number(p.units)}</td><td>{eur(p.sales)}</td><td>{eur(p.spend)}</td>
          <td>{rate(p.acos)}</td><td>{rate(p.tacos)}</td><td className={(p.profit??0)<0?"text-red-600":""}>{eur(p.profit)}</td>
          <td>{number(p.stock.available)}</td><td>{number(p.stock.inbound)}</td>
          <td className={(p.stock.cover??99)<7?"font-semibold text-red-600":""}>{p.stock.demand==="NO_DEMAND"?"暂无需求":number(p.stock.cover)}</td>
          <td>{p.stock.eta||"—"}</td></tr>)}</tbody>
      </table></div>
      <p className="mt-3 text-xs text-slate-500">库存按结束日快照展示，在途数量不计入可售。贡献利润按未税净收入扣除商品、履约、佣金、广告及其他成本估算。</p>
    </section>
    <section className={panel}><h3 className="font-semibold">风险提示与依据</h3>
      {!data.alerts.length&&<p className="mt-2">当前范围未触发预警。</p>}
      {data.alerts.map(a=>{
        const p=data.products.find(p=>p.sku===a.sku)!;
        const pair=p.comparison[a.code==="SALE-01"?"units":"sessions"];
        return <div key={a.sku+a.code} className="mt-3 border-l-2 border-amber-400 pl-3"><b>{a.sku}</b>　{a.message}
          {(a.code==="SALE-01"||a.code==="TRAFFIC-01")&&pair&&<p>前七天 {pair.previous} → 最近七天 {pair.current}（{rate(pair.change)}）</p>}
          {a.code.startsWith("ADS")&&p.mature&&<p>{p.mature.start} 至 {p.mature.end} · 成熟 ACOS {rate(p.mature.acos)}</p>}
        </div>;
      })}
    </section>
  </>;
}

export default function OperationsCenter() {
  const [ws,setWs]=useState<Workspace>();
  const [store,setStore]=useState("S-DE"),[sample,setSample]=useState("SIM90");
  const [tab,setTab]=useState("经营概览");
  const [start,setStart]=useState(""),[end,setEnd]=useState("");
  const [data,setData]=useState<Dashboard>(),[report,setReport]=useState<ImportReport>();
  const [file,setFile]=useState<File>(),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const [actions,setActions]=useState<Action[]>([]),[records,setRecords]=useState<Warning[]>([]);
  const [mapping,setMapping]=useState<Mapping[]>([]),[task,setTask]=useState<Task>();
  const [rev,refresh]=useState(0),[scenario,setScenario]=useState("normal");
  const [amount,setAmount]=useState("0.68");
  const [comments,setComments]=useState<Record<string,string>>({});
  const allowed=(role:string)=>ws?.roles.includes(role);
  const query=new URLSearchParams({store,sample,...(start?{start}:{}),...(end?{end}:{})}).toString();
  async function act(fn:()=>Promise<void>){
    setBusy(true);setError("");
    try{await fn();refresh(n=>n+1);}catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  useEffect(()=>{
    let active=true;
    api<Workspace>("stores").then(w=>{
      if(!active)return;
      setWs(w);
      if(!w.stores.includes(store))setStore(w.stores[0]||"");
      if(!w.batch)setTab(t=>t==="只读同步"?t:"数据导入");
    }).catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[rev,store]);
  const batch=ws?.batch;
  useEffect(()=>{
    if(report?.job?.state!=="QUEUED") return;
    let active=true;
    const timer=setInterval(()=>{
      api<ImportReport>("imports/"+report.import_id).then(next=>{
        if(!active)return;
        setReport(next);
        if(next.state==="COMMITTED"){refresh(n=>n+1);setTab("经营概览");setTask(undefined);}
      }).catch(e=>{if(active)setError(e.message);});
    },2000);
    return ()=>{active=false;clearInterval(timer);};
  },[report?.import_id,report?.job?.state]);
  useEffect(()=>{
    let active=true;
    setData(undefined);setMapping([]);setRecords([]);setActions([]);
    if(!batch||!store)return;
    const load=async()=>{
      const items=await api<Mapping[]>("products?store="+store);
      if(active)setMapping(items);
      if(tab==="审批演练"){
        const rows=await api<Action[]>("approvals?store="+store);
        if(active)setActions(rows);
      } else if(tab==="经营概览"&&store==="S-DE"){
        const [summary,alerts,ids]=await Promise.all([api<Dashboard>("dashboard/overview?"+query),api<Warning[]>("alerts?"+query),api<string[]>("agent/tasks?"+query)]);
        if(ids.length && !start && !end){
          const last=await api<Task>("agent/tasks/"+ids[0]);
          if(active)setTask(last);
        }
        if(active){setData(summary);setRecords(alerts);}
      }
    };
    load().catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[batch,query,store,tab,rev,start,end]);
  useEffect(()=>{
    if(!actions.some(a=>["WAITING_GRAPH","QUEUED"].includes(a.state))&&task?.state!=="QUEUED")return;
    let active=true;
    const handle=setTimeout(async()=>{
      try{
        const next=task?.state==="QUEUED"?await api<Task>("agent/tasks/"+task.id):task;
        if(active){setTask(next);refresh(n=>n+1);}
      }catch(e){if(active)setError((e as Error).message);}
    },1800);
    return ()=>{active=false;clearTimeout(handle);};
  },[actions,task]);
  const propose=(sku:string,bid=false)=>act(async()=>{
    const key=crypto.randomUUID();
    await api(bid?"actions/bid":"publication-intents",bid?{store,sku,key,desired:amount,
      target:scenario==="timeout"?"TG-TEST-D":scenario==="stale"?"TG-TEST-C":Number(amount)<0.68?"TG-TEST-B":"TG-TEST",
      scenario:["stale","timeout"].includes(scenario)?scenario:"normal"}:
      {store,sku,key,scenario:["refused","mismatch"].includes(scenario)?scenario:"normal"});
  });
  return <main className="min-h-0 flex-1 overflow-y-auto bg-slate-50 p-4 text-sm text-slate-800 lg:p-7">
    <div className="mx-auto max-w-7xl space-y-4">
      <div className="flex flex-wrap items-center gap-3"><h2 className="text-xl font-semibold">经营工作台</h2>
        <span className="rounded-full bg-amber-100 px-3 py-1 text-xs text-amber-900">{tab==="只读同步"?"只读连接 · 与模拟数据隔离":"模拟环境 · 不写入真实店铺"}</span>
        <select className={field+" ml-auto"} value={store} aria-label="店铺" disabled={busy} onChange={e=>{setStore(e.target.value);setTask(undefined);setError("");}}>
          {ws?.stores.map(k=><option key={k}>{k}</option>)}</select>
        <button className={field} aria-label="刷新" onClick={()=>{setError("");refresh(n=>n+1);}}><RefreshCw size={16}/></button></div>
      <nav className="flex flex-wrap gap-2 border-b border-slate-200">
        {["经营概览","商品映射","审批演练","数据导入",...detailTabs.filter(k=>k!=="利润中心"||allowed("finance")),"店铺资料",...(allowed("sync")?["只读同步"]:[])].map((k,i)=>{
          const Icon=[Activity,FileSpreadsheet,ShieldCheck,FileSpreadsheet,RefreshCw][i] || Activity;
          return <button key={k} disabled={!batch && !["数据导入","只读同步"].includes(k)} onClick={()=>{setTab(k);setError("");}}
            className={"flex items-center gap-2 border-b-2 px-3 py-3 disabled:opacity-40 "+(tab===k?"border-blue-600 text-blue-700":"border-transparent")}><Icon size={16}/>{k}</button>;
        })}</nav>
      {error&&<p role="alert" className="rounded-lg bg-red-50 p-3 text-red-700">{error}</p>}
      {tab==="只读同步"&&allowed("sync")&&<ReadOnlyReports store={store} key={store}/>}
      {tab==="店铺资料" && batch && <StoreKnowledge key={store} store={store} manage={!!allowed("manage_knowledge")} agent={!!allowed("agent")}/>}
      {batch && detailTabs.includes(tab) && <OperationsDetails key={[store,tab,batch,rev].join("/")} tab={tab} store={store} batch={batch} skus={mapping.filter(m=>!["库存中心","规则设置","利润中心"].includes(tab)||m.sample_set==="BASE").map(m=>m.seller_sku)} manageRules={!!allowed("manage_rules")}/>}
      {tab==="数据导入"&&<section className={panel+" space-y-4"}>
        <h3 className="font-semibold">经营数据工作簿 · V2</h3>
        <p>预检覆盖全部模拟店铺。提交后切换整批数据，保留历史批次。历史审批与同步日志不会产生新动作。</p>
        {allowed("import")?<><input type="file" accept=".xlsx" className={field} onChange={e=>{setFile(e.target.files?.[0]);setReport(undefined);}}/>
        <button className={button+" ml-2"} disabled={busy} onClick={()=>act(async()=>{
          const form=new FormData();if(file)form.append("file",file);
          setReport(await api<ImportReport>("imports/preflight",form));
        })}>{file?"预检所选文件":"预检内置样本"}</button>
        {report&&<div className="space-y-3">
          <p>基础记录 {report.base_rows} 条 · 跨店同名 SKU　{report.ambiguous_skus.join("、")||"无"}</p>
          <p className="break-all text-xs text-slate-500">SHA-256　{report.digest}</p>
          <details><summary>查看各表行数</summary>{Object.entries(report.counts).map(([k,v])=><p key={k}>{k}　{v}</p>)}</details>
          {report.errors.map((e,i)=><p className="text-red-700" key={i}>{e.sheet} 第 {e.row} 行 {e.column}　{e.message}</p>)}
          {report.job?.error_message&&<p role="alert">{report.job.error_message}</p>}
          {report.state==="COMMITTED"?<p className="text-emerald-700">该批数据已导入</p>:report.job?.state==="QUEUED"?<p>已提交，等待整批入库</p>:<button disabled={busy||report.state!=="READY"} className={button}
            onClick={()=>act(async()=>{
              const next=await api<ImportReport>("imports/"+report.import_id+"/commit",{digest:report.digest,
                preflight_version:report.preflight_version,idempotency_key:report.import_id},true);
              setReport(next);
              if(next.state==="COMMITTED"){setTab("经营概览");setTask(undefined);}
            })}>确认导入全部模拟店铺</button>}
        </div>}</>:<p>请联系有完整店铺导入权限的成员加载样本。</p>}
      </section>}
      {tab==="商品映射"&&<section className={panel}><h3 className="mb-3 font-semibold">当前店铺 · {mapping.length} 个 SKU</h3>
        {mapping.map(m=><div key={m.seller_sku} className="grid grid-cols-2 gap-2 border-t border-slate-100 py-3 lg:grid-cols-5">
          <b>{m.seller_sku}</b><span>{m.product_ref}</span><span>{m.platform}</span><span>{m.platform_item_id||"未分配商品编号"}</span><span>{m.fulfillment} · {m.listing_state}</span></div>)}
      </section>}
      {tab==="经营概览"&&batch&&(store!=="S-DE"?<p>当前店铺暂无经营日报。德国模拟店铺 S-DE 提供完整样本。</p>:<>
        <div className="flex flex-wrap items-center gap-2">
          <select aria-label="样本" className={field} value={sample} onChange={e=>{setSample(e.target.value);setStart("");setEnd("");setTask(undefined);}}>
            <option value="SIM90">90 天经营样本</option><option value="BASE">基础日报</option></select>
          <input type="date" className={field} aria-label="开始日期" value={start} onChange={e=>{setStart(e.target.value);setTask(undefined);setError("");}}/>至
          <input type="date" className={field} aria-label="结束日期" value={end} onChange={e=>{setEnd(e.target.value);setTask(undefined);setError("");}}/>
          <button className={button} disabled={!data||busy||!allowed("inspect")} onClick={()=>act(async()=>{
            const r=await api<{id:string}>("agent/tasks",{store,sample,start:start||null,end:end||null});
            setTask(await api<Task>("agent/tasks/"+r.id));
          })}>运行巡检</button>
          <span className="ml-auto text-xs text-slate-500">{data?.start} 至 {data?.end} · 版本 {ws?.version}</span>
        </div>
        {task&&<section className={panel}>{text[task.state]} · {task.id.slice(0,8)}<Timeline steps={task.events}/>
          {task.state==="DONE" && allowed("propose") && <button className={field+" mt-3"} disabled={busy} onClick={()=>act(async()=>{
            await api("actions/bid",{store,sku:"W-SIL-PK",key:"inspection-bid-"+task.id,target:"TG-TEST",
              desired:"0.68",scenario:"normal",task_id:task.id});setTab("审批演练");
          })}>关联独立竞价演练 · €0.80 → €0.68</button>}
        </section>}
        {data&&<Results data={data}/>}
        {!!records.length&&<section className={panel}><h3 className="font-semibold">巡检记录</h3>{records.map(r=>
          <div key={r.id} className="flex items-center justify-between gap-4 border-b border-slate-100 py-2">
            <span>{r.end}　{r.sku}　{r.message}</span>
            {r.acknowledged_by?"已确认":<button className={field} disabled={busy||!allowed("inspect")} onClick={()=>act(async()=>{await api("alerts/"+r.id+"/acknowledge?store="+store,{});})}>确认</button>}
          </div>)}</section>}
      </>)}
      {tab==="审批演练"&&<>
        <section className={panel+" space-y-3"}>
          <h3 className="font-semibold">独立模拟动作 · {store}</h3>
          <p>演练使用独立的成熟七日窗口，80 次点击，花费 €48，归因销售 €99.95。每家店铺单独审批，演练不修改日报。</p>
          <select aria-label="模拟情形" className={field} value={scenario} onChange={e=>setScenario(e.target.value)}>
            <option value="normal">正常执行</option><option value="stale">竞价 · 现值变化</option><option value="timeout">竞价 · 提交超时</option>
            <option value="mismatch">上架 · 价格不一致</option><option value="refused">上架 · 异步拒绝</option>
          </select>
          {store==="S-DE"&&<div className="flex flex-wrap items-center gap-2">W-SIL-PK　当前 €0.80 → €
            <input aria-label="目标竞价" className={field+" w-28"} type="number" min="0.01" step="0.01" value={amount} onChange={e=>setAmount(e.target.value)}/>
            <button disabled={busy||!allowed("propose")||["mismatch","refused"].includes(scenario)} className={button} onClick={()=>propose("W-SIL-PK",true)}>提交竞价方案</button></div>}
          {["S-DE","T-DE"].includes(store)?<div className="flex flex-wrap gap-2">
            {mapping.filter(m=>["W-FBM-001","W-NUR-WH"].includes(m.seller_sku)).map(m=>
              <button key={m.seller_sku} className={field} disabled={busy||!allowed("propose")||["timeout","stale"].includes(scenario)}
                onClick={()=>propose(m.seller_sku)}>发起上架 · {m.seller_sku}（{m.fulfillment}）</button>)}
          </div>:<p>该店铺仅提供映射样本。</p>}
        </section>
        {actions.map(a=><article key={a.id} className={panel+" space-y-3"}>
          <div className="flex flex-wrap gap-3"><strong>{a.payload.platform} · {a.payload.sku} · {a.payload.resource}</strong>
            <span className="ml-auto font-medium text-blue-700">{text[a.decision]} · {text[a.state]}</span></div>
          <p>{a.payload.before?"竞价 €"+a.payload.before+" → €"+String(a.payload.desired)+" · 变动 "+rate(a.payload.change_rate??null):"上架内容　"+JSON.stringify(a.payload.desired)}</p>
          {a.reason&&<p>{a.reason}</p>}
          {a.decision==="PENDING"&&(a.expired||a.batch!==batch?<p>已失效，请重新提交</p>:<div className="flex flex-wrap gap-2">
            <input className={field+" flex-1"} placeholder="审批意见（选填）" maxLength={500} value={comments[a.id]||""} onChange={e=>setComments({...comments,[a.id]:e.target.value})}/>
            {["APPROVE","REJECT"].map(d=><button className={d==="APPROVE"?button:field} key={d} disabled={busy||!allowed("approve")||store!==a.payload.store}
              onClick={()=>act(async()=>{await api("actions/"+a.id+"/decision",{store,decision:d,proposal_version:a.proposal_version,payload_hash:a.payload_hash,comment:comments[a.id]||""});})}>
              {d==="APPROVE"?"批准模拟执行":"拒绝"}</button>)}
          </div>)}
          {["UNKNOWN","VERIFYING"].includes(a.state)&&<button className={button} disabled={busy||!allowed("approve")} onClick={()=>act(async()=>{await api("actions/"+a.id+"/verify?store="+store,{});})}>核对模拟平台结果</button>}
          {a.state==="SUCCEEDED"&&a.payload.resource==="TG-TEST"&&Number(a.payload.desired)===0.68&&
            !a.events.some(e=>e.stage==="EFFECT_REPLAY")&&<button className={field} disabled={busy||!allowed("inspect")}
              onClick={()=>act(async()=>{await api("actions/"+a.id+"/effects/replay?store="+store,{});})}>使用独立样本模拟第 14 天复盘</button>}
          <Effects action={a}/>
          <Timeline steps={a.events}/>
          <details><summary>查看方案与回读详情</summary><pre className="mt-2 overflow-auto rounded bg-slate-50 p-3 text-xs">{JSON.stringify({方案:a.payload,审批摘要:a.payload_hash,回读:a.verification},null,2)}</pre></details>
        </article>)}
      </>}
    </div>
  </main>;
}
