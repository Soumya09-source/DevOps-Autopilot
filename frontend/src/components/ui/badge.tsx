import type {Status} from '../../types'

export function StatusBadge({status}:{status?:Status|string}) {
  const label = status?.replace(/_/g, ' ') || 'Unknown'
  return <span className={`badge ${status||'unknown'} inline-flex items-center gap-1.5 rounded-full border px-2 py-1 text-[9px] font-medium`}><i className="h-1.5 w-1.5 rounded-full"/>{label}</span>
}
