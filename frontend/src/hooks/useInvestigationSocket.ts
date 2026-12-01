import {useEffect} from 'react'
import type {AgentEvent} from '../types'
import {wsBase} from '../services/api'
export function useInvestigationSocket(id:string|undefined,onEvent:(event:AgentEvent)=>void){useEffect(()=>{if(!id)return;let socket:WebSocket|undefined;let timer:number;let stopped=false;let after=0;const connect=()=>{if(stopped)return;socket=new WebSocket(`${wsBase}/ws/investigations/${id}?after=${after}`);socket.onmessage=e=>{const item=JSON.parse(e.data) as AgentEvent;if(item.sequence){after=Math.max(after,item.sequence);onEvent(item)}};socket.onclose=()=>{if(!stopped)timer=window.setTimeout(connect,1800)};socket.onerror=()=>socket?.close()};connect();return()=>{stopped=true;clearTimeout(timer);socket?.close()}},[id,onEvent])}
