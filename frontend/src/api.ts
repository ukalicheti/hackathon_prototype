import { useCallback, useEffect, useState } from 'react'

export type Band = 'high' | 'medium' | 'low' | 'not_scored'
export type InternationalFlow = 'incoming' | 'outgoing' | 'abroad'
export type Flow = InternationalFlow | 'domestic'
export type Status = 'new' | 'under_review' | 'confirmed_suspicious' | 'cleared'

export type Card = {
  account_id: string
  vpa: string
  account_type: string
  bank: string
  city: string
  country: string
  score: number | null
  band: Band
  top_factor: string | null
  status: Status
}

export type Factor = { key: string; label: string; points: number; strength: number; reason: string; txn_ids: string[] }

export type Complaint = {
  complaint_id: string
  filed_at: string
  complainant_id: string
  reported_account_id: string
  txn_id: string
  amount: number
  category: string
  description: string
  source: 'dataset' | 'dashboard'
}

export type CaseRecord = { status: Status; reason: string; updated_at: string; updated_by: string }
export type CaseRow = Card & CaseRecord

export type Account = Card & {
  created_at: string
  kyc_level: string
  device_id: string
  merchant_category: string
  factors: Factor[]
  summary: string
  total_in: number
  count_in: number
  total_out: number
  count_out: number
  same_device: Card[]
  complaints: Complaint[]
  case: CaseRecord | null
}

export type Txn = {
  txn_id: string
  timestamp: string
  direction: 'in' | 'out'
  counterparty: string
  counterparty_vpa: string
  counterparty_band: Band
  amount: number
  txn_type: string
  status: string
  country: string
  sender_country: string
  flow: Flow
  currency: string
  foreign_amount: number
  is_evidence: boolean
}

export type Edge = { source: string; target: string; amount: number; count: number; first_ts: number; last_ts: number }
export type GraphData = { center: string; backend: string; truncated: boolean; nodes: Card[]; edges: Edge[] }

export type TrailStep = {
  txn_id: string
  sender_id: string
  receiver_id: string
  amount: number
  ts: number
  timestamp: string
  country: string
  sender_country: string
  currency: string
  foreign_amount: number
  hop: number
}
export type TrailNode = Card & { column: number }
export type TrailData = {
  hops: number
  backend: string
  countries: string[]
  border_crossings: number
  steps: TrailStep[]
  nodes: TrailNode[]
}

export type CountryRow = { country: string; transactions: number; amount: number; flagged_amount: number }
export type FlowSummary = {
  transactions: number
  amount: number
  flagged_transactions: number
  flagged_amount: number
  countries: CountryRow[]
}
export type International = Record<InternationalFlow, FlowSummary>
type Side = { account_id: string; vpa: string; band: Band }
export type InternationalTxn = {
  txn_id: string
  timestamp: string
  from: Side
  to: Side
  from_country: string
  to_country: string
  amount: number
  currency: string
  foreign_amount: number
  txn_type: string
  flagged: boolean
}

export type Stats = {
  accounts: number
  accounts_scored: number
  transactions: number
  from: string
  to: string
  bands: { high: number; medium: number; low: number }
  band_limits: { high: number; medium: number }
  histogram: { range: string; accounts: number }[]
  factors: { label: string; accounts: number }[]
  amount_into_high_risk: number
  international: Record<InternationalFlow, { transactions: number; amount: number }>
  complaints: number
  cases: Record<string, number>
  graph_backend: string
}

export type Page<T> = { total: number; items: T[] }
export type Explanation = { text: string; source: string; model: string; note: string }
export type AuditRow = { id: number; at: string; actor: string; action: string; target: string; detail: Record<string, unknown> }

// The key lives in sessionStorage: it is gone when the tab closes.
export const auth = {
  get key() {
    return sessionStorage.getItem('apiKey') ?? ''
  },
  get analyst() {
    return sessionStorage.getItem('analyst') ?? ''
  },
  save(key: string, analyst: string) {
    sessionStorage.setItem('apiKey', key)
    sessionStorage.setItem('analyst', analyst)
    window.dispatchEvent(new Event('auth-changed'))
  },
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

type FieldError = { loc?: unknown[]; msg?: string }

function readError(body: { detail?: string | FieldError[] } | null, status: number): string {
  if (typeof body?.detail === 'string') return body.detail
  if (Array.isArray(body?.detail)) return body.detail.map((d) => `${d.loc?.at(-1)}: ${d.msg}`).join('; ')
  return status >= 500 ? 'The API is not responding. Is the backend running?' : `Request failed (${status})`
}

export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const headers: Record<string, string> = {}
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (auth.key) {
    headers['X-API-Key'] = auth.key
    // header values must be plain ASCII
    headers['X-Analyst'] = (auth.analyst || 'analyst').replace(/[^\x20-\x7e]/g, '?')
  }
  const res = await fetch(`/api${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) })
  if (!res.ok) {
    if (res.status === 401) window.dispatchEvent(new Event('need-key'))
    throw new ApiError(res.status, readError(await res.json().catch(() => null), res.status))
  }
  return res.json()
}

/** GET with loading and error state. A null path skips the request. */
export function useApi<T>(path: string | null) {
  const [state, setState] = useState<{ path: string | null; data: T | null; error: string | null }>({
    path: null,
    data: null,
    error: null,
  })
  const [version, setVersion] = useState(0)
  useEffect(() => {
    if (path === null) return
    let live = true
    api<T>(path).then(
      (data) => live && setState({ path, data, error: null }),
      (e: Error) => live && setState({ path, data: null, error: e.message }),
    )
    return () => {
      live = false
    }
  }, [path, version])
  const reload = useCallback(() => setVersion((v) => v + 1), [])
  const current = state.path === path
  return { data: current ? state.data : null, error: current ? state.error : null, reload }
}
