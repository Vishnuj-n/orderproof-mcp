import type { SupabaseClient } from '@supabase/supabase-js'

export const cities = ['Bengaluru', 'Mumbai', 'Delhi', 'Hyderabad', 'Chennai', 'Pune'] as const

export type Profile = {
  city: typeof cities[number]
  address: string | null
  coordinates: { lat: number; lng: number } | null
  diet: 'veg' | 'jain' | 'eggetarian' | 'nonveg'
  allergens: string[]
  budget: number
}

export type CartItem = { dish_id: string; name: string; quantity: number; unit_price: number }
export type Cart = {
  items: CartItem[]; subtotal: number; revision: number; passed_checks: string[]
}
export type CheckoutSettings = {
  destination: string; order_limit: number | null; approved_budget: number | null
}
export type CartStatus = {
  cart: Cart; checkout: CheckoutSettings; checkout_revision: number
}
export type Review = {
  review_id: string
  stage: 'preview' | 'additional_approval'
  expires_at: string
  summary: {
    destination: string; eta_minutes: number | null; total: number
    items?: CartItem[]
    cart_revision: number; checkout_revision: number
    order_limit: number | null; approved_budget: number | null
  }
}
export type Order = { order_id: string; status: string; summary: Review['summary'] }
export type Trace = {
  name: string
  outcome: string
  latency_ms?: number | null
  args?: Record<string, unknown> | null
}
export type GuardrailTrace = {
  stage: 'input_gate' | 'write_verifier' | 'reply_verifier'
  status: 'allow' | 'clarify' | 'refuse' | 'skipped' | 'unavailable'
  reason?: string | null
  latency_ms?: number | null
}
export type Turn = {
  reply: string
  review: Review | null
  order: Order | null
  cart: Cart
  error: string | null
  tools?: Trace[]
  guardrails?: GuardrailTrace[]
  langfuse_recorded?: boolean
}
type ChatEvent = { type: 'tool'; tool: Trace } | { type: 'guardrail'; guardrail: GuardrailTrace } |
  { type: 'reply'; turn: Turn } | { type: 'reply_delta'; text: string } |
  { type: 'error'; code: 'chat_unavailable'; message: string }

export async function api(client: SupabaseClient, path: string, options: RequestInit = {}) {
  const { data, error } = await client.auth.getSession()
  if (error || !data.session) throw new Error('Sign in to continue.')
  const headers = new Headers(options.headers)
  headers.set('Authorization', `Bearer ${data.session.access_token}`)
  if (options.body) headers.set('Content-Type', 'application/json')
  const response = await fetch(path, { ...options, headers, cache: 'no-store' })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    const detail = body?.detail
    throw new Error(typeof detail === 'string' ? detail : detail?.message ?? 'Request failed. Try again.')
  }
  return response
}

export async function chatStream(
  client: SupabaseClient, message: string, reviewId: string | null, signal: AbortSignal,
  onTool: (trace: Trace) => void, onReply: (text: string) => void,
  onGuardrail: (guardrail: GuardrailTrace) => void,
): Promise<Turn> {
  const response = await api(client, '/api/chat/stream', {
    method: 'POST', signal, body: JSON.stringify({ message, review_id: reviewId }),
  })
  const reader = response.body?.pipeThrough(new TextDecoderStream()).getReader()
  if (!reader) throw new Error('Chat stream unavailable. Try again.')
  let buffer = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += value
      const lines = buffer.split('\n')
      buffer = lines.pop() ?? ''
      for (const line of lines) {
        const event: ChatEvent = JSON.parse(line)
        if (event.type === 'tool') onTool(event.tool)
        if (event.type === 'guardrail') onGuardrail(event.guardrail)
        if (event.type === 'reply_delta') onReply(event.text)
        if (event.type === 'error') throw new Error(event.message)
        if (event.type === 'reply') return event.turn
      }
    }
    throw new Error('Chat connection ended. Refresh the cart before retrying.')
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : 'Something went wrong. Try again.'
}

export const money = new Intl.NumberFormat('en-IN', {
  style: 'currency', currency: 'INR', maximumFractionDigits: 0,
}).format
