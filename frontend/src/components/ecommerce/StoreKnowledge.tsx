"use client";

import { useEffect, useState, type FormEvent } from "react";
import { authFetch, BASE_URL } from "@/lib/api";
import { operationsApi as api } from "./operationsApi";

type Document = {doc_id:string;version:number;source_uri:string;valid_from:string;expires_at:string;
  index_state:string;deleted_at:string|null;purged_at:string|null};
type Match = {citation:string;text:string;document:string};
const control="rounded-lg border bg-white px-3 py-2";

export function StoreKnowledge({store,manage,agent}:{store:string;manage:boolean;agent:boolean}) {
  const path="stores/"+encodeURIComponent(store)+"/knowledge";
  const [items,setItems]=useState<Document[]>([]),[page,setPage]=useState(0),[generation,refresh]=useState(0);
  const [error,setError]=useState(""),[busy,setBusy]=useState(false),[matches,setMatches]=useState<Match[]>();
  useEffect(()=>{
    let active=true;
    api<Document[]>(path+"/documents?limit=21&offset="+page*20).then(rows=>{if(active)setItems(rows);})
      .catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[path,page,generation]);
  async function submit(e:FormEvent<HTMLFormElement>,search=false) {
    e.preventDefault();
    const form=e.currentTarget, data=new FormData(form);
    setBusy(true);setError("");
    try{
      if(search){
        const r=await api<{matches:Match[]}>(path+"/search",{query:data.get("query")});
        setMatches(r.matches);
      }else{
        await api(path+"/documents",data);
        form.reset();setPage(0);refresh(x=>x+1);
      }
    }catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  async function remove(doc:Document){
    if(!window.confirm("删除此版本的资料并清理原件和索引？"))return;
    setBusy(true);setError("");
    try{
      const r=await authFetch(BASE_URL+"/v1/"+path+"/documents/"+doc.doc_id+"?version="+doc.version,{method:"DELETE"});
      if(!r.ok)throw new Error("删除失败，请刷新资料状态后重试");
      setMatches(undefined);refresh(x=>x+1);
    }catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  return <section className="space-y-4 rounded-xl border bg-white p-5">
    {error&&<p role="alert" className="text-red-700">{error}</p>}
    {manage&&<form className="grid gap-3" onSubmit={e=>submit(e)}>
      <h3 className="font-semibold">上传店铺许可资料</h3>
      <div className="flex flex-wrap gap-2">
        <input aria-label="资料文件" type="file" name="file" required className={control}/>
        <select aria-label="资料类型" name="doc_type" className={control}><option value="operations_manual">运营手册</option>
          <option value="platform_policy">平台政策</option><option value="competitor_report">竞品报告</option><option value="keyword_sheet">关键词资料</option></select>
        <input className={control} name="source_ref" placeholder="来源或许可编号" aria-label="来源或许可编号" required maxLength={400}/>
        <label>生效日　<input className={control} type="date" name="valid_from" required/></label>
        <label>到期日（当日停用）　<input className={control} type="date" name="expires_at" required/></label></div>
      <label><input type="checkbox" name="permission_scope" value="STORE_RAG_EMBED_RERANK" required/> 资料许可覆盖该店铺检索及向配置的模型服务发送文本以生成向量和重排。</label>
      <button className={control+" justify-self-start"} disabled={busy}>上传资料</button>
    </form>}
    {agent&&<form className="flex gap-2" onSubmit={e=>submit(e,true)}><input name="query" className={control+" flex-1"} required minLength={2}
      aria-label="检索店铺资料" placeholder="检索本店有效资料"/><button className={control} disabled={busy}>检索</button></form>}
    {matches && <div>{matches.length?matches.map(m=><blockquote key={m.citation} className="border-l-2 p-2">{m.text}
      <footer className="text-xs text-slate-500">{m.document} · {m.citation}</footer></blockquote>):"暂无匹配的有效索引"}</div>}
    <div className="flex items-center justify-between"><h3 className="font-semibold">许可与清理记录</h3>
      <button className={control} onClick={()=>refresh(x=>x+1)}>刷新状态</button></div>
    {!items.length&&<p>该店铺暂无资料。</p>}
    {items.slice(0,20).map(d=><div key={d.doc_id} className="flex flex-wrap items-center gap-3 border-t py-2">
      <b>{d.source_uri}</b><span>{d.valid_from} 至 {d.expires_at}</span><span>{d.purged_at?"已清理":d.deleted_at?"等待清理":d.index_state}</span>
      {manage&&!d.deleted_at&&<button className={control} disabled={busy} onClick={()=>remove(d)}>删除资料</button>}</div>)}
    {(page>0||items.length>20)&&<div className="flex gap-2"><button disabled={!page} onClick={()=>setPage(p=>p-1)}>上一页</button>
      <button disabled={items.length<=20} onClick={()=>setPage(p=>p+1)}>下一页</button></div>}
  </section>;
}
