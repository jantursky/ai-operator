import { demoApi } from './demo'

export type TicketStatus = 'processing' | 'waiting' | 'done' | 'rejected' | 'failed' | 'error'

export interface TicketSummary {
  id: string
  sender: string
  message: string
  received_on: string
  created_at: string
  status: TicketStatus
}

export type Action =
  | { kind: 'refund'; payload: { order_id: number; item_ids: number[]; expected_amount_cents: number } }
  | { kind: 'open_complaint'; payload: { order_id: number; item_ids: number[] } }
  | { kind: 'send_email'; payload: { to: string; body: string } }

export interface Citation {
  document: string
  heading: string
  quote: string
}

export interface Proposal {
  status: 'pending' | 'approved' | 'rejected' | 'executing' | 'done' | 'failed'
  version: number
  actions: Action[]
  citations: Citation[]
  missing_source: boolean
  approved_by: string | null
  reason: string | null
  error: string | null
}

export interface Rules {
  refund: boolean
  refund_max_cents: number
  complaint: boolean
  shipment: boolean
  clarify: boolean
  reject: boolean
  escalate: boolean
}

export interface OrderItem {
  id: number
  name: string
  price_cents: number
  refunded: boolean
}

export interface Span {
  kind: 'model' | 'embedding' | 'tool'
  name: string
  model: string | null
  duration_ms: number
  input_tokens: number
  output_tokens: number
  cost_usd: number | null
  error: string | null
}

export interface Trace {
  spans: Span[]
  input_tokens: number
  output_tokens: number
  cost_usd: number | null
}

export interface EvalRunSummary {
  id: string
  label: string
  model: string
  created_at: string
  git: string | null
  partial: boolean
  total: number
  passed: number
  cost_per_ticket_usd: number | null
  median_seconds: number | null
  calibration: { total: number; correct: number }
}

export interface EvalRun extends EvalRunSummary {
  cases: {
    id: string
    message: string
    email: string
    passed: boolean
    checks: Record<string, string | null>
  }[]
}

export interface TicketDetails extends TicketSummary {
  trace: Trace
  error: string | null
  steps: string[]
  outcome: string | null
  outcome_reason: string | null
  order_items: OrderItem[]
  proposal: Proposal | null
}

async function request<T>(path: string, body?: unknown, method = body ? 'POST' : 'GET'): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!response.ok) {
    const detail = await response.json().then((d) => d.detail, () => null)
    throw new Error(typeof detail === 'string' ? detail : `${response.status} ${response.statusText}`)
  }
  return response.json()
}

const httpApi = {
  list: () => request<TicketSummary[]>('/tickets'),
  rules: () => request<Rules>('/rules'),
  saveRules: (rules: Rules) => request<Rules>('/rules', rules, 'PUT'),
  evalRuns: () => request<EvalRunSummary[]>('/evals'),
  evalRun: (id: string) => request<EvalRun>(`/evals/${encodeURIComponent(id)}`),
  get: (id: string) => request<TicketDetails>(`/tickets/${id}`),
  loadSamples: () => request<string[]>('/samples', undefined, 'POST'),
  approve: (id: string, version: number, email_body: string) =>
    request<TicketDetails>(`/tickets/${id}/approve`, { version, email_body }),
  reject: (id: string, version: number, reason: string) =>
    request<TicketDetails>(`/tickets/${id}/reject`, { version, reason }),
  changeItems: (id: string, version: number, item_ids: number[]) =>
    request<TicketDetails>(`/tickets/${id}/items`, { version, item_ids }),
  retry: (id: string) => request<TicketDetails>(`/tickets/${id}/retry`, undefined, 'POST'),
}

export type Api = typeof httpApi

export const demo = !!import.meta.env.VITE_DEMO
export const api: Api = import.meta.env.VITE_DEMO ? demoApi : httpApi
