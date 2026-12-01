export type Status = 'queued'|'running'|'awaiting_approval'|'resuming'|'applied'|'application_failed'|'rejected'|'unresolved'|'failed'
export type AgentEvent = {sequence:number;timestamp:string;type:string;message:string;payload:Record<string,unknown>}
export type Investigation = {id:string;repository:string;repository_url?:string|null;repository_path?:string;status:Status;sample?:boolean;created_at:string;updated_at?:string;original_log?:string;outcome?:any;approval_preview?:any;events:AgentEvent[]}
export type Dashboard = {total_investigations:number;successful_remediations:number;failed_validations:number;pending_approvals:number;failure_categories:{category:string;count:number}[];recent_investigations:any[];agent_activity:any[]}
