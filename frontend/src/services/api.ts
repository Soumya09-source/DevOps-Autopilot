import type {Dashboard, Investigation} from '../types'
const base = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'
async function request<T>(path:string, init?:RequestInit):Promise<T>{const r=await fetch(base+path,init);if(!r.ok){let msg=`Request failed (${r.status})`;try{msg=(await r.json()).detail||msg}catch{}throw new Error(msg)}return r.json()}
export const api={health:()=>request<{status:string;agent_ready:boolean;langgraph_ready:boolean}>('/api/health'),dashboard:()=>request<Dashboard>('/api/dashboard'),history:(query='')=>request<{items:any[];total:number}>(`/api/history${query}`),samples:()=>request<{id:string;filename:string}[]>('/api/investigations/samples'),get:(id:string)=>request<Investigation>(`/api/investigations/${id}`),
create:(form:FormData)=>request<{id:string;status:string;sample:boolean}>('/api/investigations',{method:'POST',body:form,headers:{'Idempotency-Key':crypto.randomUUID()}}),
decide:(id:string,decision:'approve'|'reject')=>request(`/api/investigations/${id}/${decision}`,{method:'POST',headers:{'Idempotency-Key':crypto.randomUUID()}}),
diff:(id:string)=>request<{diff:string;files:string[];changes:{path:string;original:string;replacement:string}[]}>(`/api/investigations/${id}/diff`),validation:(id:string)=>request<any>(`/api/investigations/${id}/validation`)}
export const wsBase=import.meta.env.VITE_WS_BASE_URL || 'ws://localhost:8000'
