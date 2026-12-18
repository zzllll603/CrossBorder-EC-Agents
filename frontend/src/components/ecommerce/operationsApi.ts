import { authFetch, BASE_URL } from "@/lib/api";

export async function operationsApi<T>(path:string, body?:unknown, preferAsync=false):Promise<T> {
  const form = body instanceof FormData;
  const res = await authFetch(BASE_URL+"/v1/"+path,body===undefined ? {cache:"no-store"} : {
    method:"POST",headers:form?{}:{"Content-Type":"application/json",...(preferAsync?{Prefer:"respond-async"}:{})},body:form?body:JSON.stringify(body)});
  const data = await res.json();
  if(!res.ok) throw new Error(data.message || (typeof data.detail==="string"?data.detail:"请求失败，请检查输入或服务连接"));
  return data;
}
