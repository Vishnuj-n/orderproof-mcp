import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { createClient } from '@supabase/supabase-js'
import type { Session, SupabaseClient } from '@supabase/supabase-js'
import { ProfileForm, SignIn } from './account'
import { api, chatStream, errorMessage, money } from './api'
import type { Cart, CartStatus, CheckoutSettings, Order, Profile, Review, Trace } from './api'
import './style.css'

const checkLabels: Record<string, string> = {
  diet: 'Diet checked', listed_allergens: 'Catalog allergens checked',
  restaurant_open: 'Restaurant open', default_budget: 'Default budget checked',
  approved_budget: 'Approved budget checked',
}

const suggestions = ['Find a vegetarian dessert under ₹250', 'Add Fruit Custard Special from Chaat Point 23']

type Message = { role: 'customer' | 'genie'; text: string }

function Header({ children }: { children?: React.ReactNode }) {
  return <header className="header"><div className="header-inner">
    <div className="brand"><span className="brand-mark" aria-hidden="true">t</span>Twiggy Genie</div>
    {children}
  </div></header>
}

function App({ client }: { client: SupabaseClient }) {
  const [session, setSession] = useState<Session | null | undefined>(undefined)
  useEffect(() => {
    const { data } = client.auth.onAuthStateChange((event, session) => {
      if (event === 'INITIAL_SESSION' || event === 'SIGNED_IN' || event === 'SIGNED_OUT' ||
          event === 'TOKEN_REFRESHED' || event === 'USER_UPDATED') setSession(session)
    })
    return () => data.subscription.unsubscribe()
  }, [client])

  if (session === undefined) return <><Header /><main className="account-page">Opening Twiggy Genie…</main></>
  if (!session) return <><Header /><SignIn client={client} /></>
  return <Customer key={session.user.id} client={client} email={session.user.email ?? ''} />
}

function Customer({ client, email }: { client: SupabaseClient; email: string }) {
  const [profile, setProfile] = useState<Profile | null | undefined>(undefined)
  const [error, setError] = useState('')
  const [status, setStatus] = useState('')
  const [load, setLoad] = useState(0)

  useEffect(() => {
    const request = new AbortController()
    api(client, '/api/profile', { signal: request.signal }).then(response => response.json()).then(
      value => { if (!request.signal.aborted) setProfile(value) },
      error => { if (!request.signal.aborted) setError(errorMessage(error)) },
    )
    return () => request.abort()
  }, [client, load])

  async function signOut() {
    setError('')
    setStatus('')
    const { error } = await client.auth.signOut({ scope: 'local' })
    if (error) setError(errorMessage(error))
  }

  async function copyBearer() {
    setError('')
    setStatus('')
    try {
      const { data, error } = await client.auth.getSession()
      if (error || !data.session) throw new Error('Sign in again to connect Inspector.')
      await navigator.clipboard.writeText(data.session.access_token)
      setStatus('MCP token copied. Paste it into Inspector’s bearer token field.')
    } catch (error) {
      setError(errorMessage(error))
    }
  }

  return <>
    <Header><div className="account-actions">
      <span className="email">{email}</span>
      {profile && <button type="button" className="secondary" onClick={copyBearer}>Copy MCP token</button>}
      <button type="button" className="secondary" onClick={signOut}>Sign out</button>
    </div></Header>
    {error && <p className="account-notice error" role="alert">{error}</p>}
    {status && <p className="account-notice" role="status">{status}</p>}
    {profile === undefined && <main className="account-page">
      {error ? <button type="button" className="secondary" onClick={() => { setError(''); setLoad(load + 1) }}>Retry</button>
        : <p role="status">Loading your profile…</p>}
    </main>}
    {profile === null && <main className="account-page"><section className="panel account-card">
      <h1>Set up your profile</h1><ProfileForm client={client} profile={null} onSave={setProfile} />
    </section></main>}
    {profile && <Ordering client={client} profile={profile} onProfile={setProfile} />}
  </>
}

function Ordering({ client, profile, onProfile }: {
  client: SupabaseClient; profile: Profile; onProfile: (profile: Profile) => void
}) {
  const [cart, setCart] = useState<Cart | null>(null)
  const [checkout, setCheckout] = useState<Omit<CartStatus, 'cart'> | null>(null)
  const [review, setReview] = useState<Review | null>(null)
  const [order, setOrder] = useState<Order | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [trace, setTrace] = useState<Trace[]>([])
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [savingBudget, setSavingBudget] = useState(false)
  const [streamedReply, setStreamedReply] = useState('')
  const [error, setError] = useState('')
  const [cartError, setCartError] = useState('')
  const request = useRef<AbortController | null>(null)
  const cartGeneration = useRef(0)
  const transcript = useRef<HTMLDivElement>(null)

  useEffect(() => {
    let current: AbortController | null = null
    const syncCart = async () => {
      if (request.current || current) return
      const abort = new AbortController()
      const generation = cartGeneration.current
      current = abort
      try {
        const { cart: next, ...checkout }: CartStatus = await (
          await api(client, '/api/cart/status', { signal: abort.signal })
        ).json()
        if (!abort.signal.aborted && generation === cartGeneration.current) {
          setCart(next)
          setCheckout(checkout)
          setCartError('')
        }
      } catch (error) {
        if (!abort.signal.aborted) setCartError(errorMessage(error))
      } finally {
        current = null
      }
    }
    void syncCart()
    const timer = window.setInterval(syncCart, 5000)
    window.addEventListener('focus', syncCart)
    return () => {
      current?.abort()
      request.current?.abort()
      window.clearInterval(timer)
      window.removeEventListener('focus', syncCart)
    }
  }, [client])

  useEffect(() => {
    if (transcript.current) transcript.current.scrollTop = transcript.current.scrollHeight
  }, [messages, sending, streamedReply])

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const message = draft.trim()
    if (!message || request.current) return
    void send(message, activeReview?.review_id ?? null, true)
  }

  async function send(message: string, reviewId: string | null = null, clearDraft = false) {
    if (request.current) return
    const abort = new AbortController()
    request.current = abort
    cartGeneration.current++
    setSending(true)
    setError('')
    setTrace([])
    setStreamedReply('')
    setMessages(previous => [...previous, { role: 'customer', text: message }])
    try {
      const turn = await chatStream(client, message, reviewId, abort.signal,
        tool => setTrace(previous => [...previous, tool]),
        text => setStreamedReply(previous => previous + text))
      if (abort.signal.aborted) return
      setMessages(previous => [...previous, { role: 'genie', text: turn.reply }])
      setCart(turn.cart)
      setCartError('')
      setReview(turn.review)
      if (turn.review) {
        const { destination, order_limit, approved_budget, checkout_revision } = turn.review.summary
        setCheckout({ checkout: { destination, order_limit, approved_budget }, checkout_revision })
      }
      if (clearDraft) setDraft(current => current.trim() === message ? '' : current)
      if (turn.order) {
        setOrder(turn.order)
        const { cart: updated, ...settings }: CartStatus = await (
          await api(client, '/api/cart/status', { signal: abort.signal })
        ).json()
        if (!abort.signal.aborted) {
          setCart(updated)
          setCheckout(settings)
        }
      }
      if (turn.error === 'stale_preview') setError('The cart or delivery changed. Review it again.')
    } catch (error) {
      if (!abort.signal.aborted) {
        setError(errorMessage(error))
        setReview(null)
      }
    } finally {
      request.current = null
      if (!abort.signal.aborted) {
        setSending(false)
        setStreamedReply('')
      }
    }
  }

  async function saveBudget(changes: Partial<Pick<CheckoutSettings, 'approved_budget' | 'order_limit'>>) {
    if (request.current || !cart) return
    const abort = new AbortController()
    request.current = abort
    cartGeneration.current++
    setSavingBudget(true)
    try {
      await api(client, '/api/checkout/settings', {
        method: 'PATCH', signal: abort.signal,
        body: JSON.stringify({ ...changes, expected_cart_revision: cart.revision }),
      })
      if (abort.signal.aborted) return
      setReview(null)
      const { cart: updated, ...settings }: CartStatus = await (
        await api(client, '/api/cart/status', { signal: abort.signal })
      ).json()
      if (!abort.signal.aborted) {
        setCart(updated)
        setCheckout(settings)
      }
    } finally {
      request.current = null
      if (!abort.signal.aborted) setSavingBudget(false)
    }
  }

  const activeReview = review && review.summary.cart_revision === cart?.revision &&
    review.summary.checkout_revision === checkout?.checkout_revision &&
    review.summary.destination === checkout?.checkout.destination ? review : null
  const destination = checkout?.checkout.destination

  return <main className="workspace">
    <section className="panel chat" aria-labelledby="chat-heading">
      <div className="panel-heading"><h1 id="chat-heading">Chat with Genie</h1></div>
      <div className="transcript" ref={transcript} role="log" aria-label="Chat messages">
        {!messages.length && <div className="start-chat">
          <h2>What would you like to order?</h2>
          <div className="suggestions">{suggestions.map(message =>
            <button type="button" className="secondary" key={message} onClick={() => void send(message)}>{message}</button>
          )}</div>
        </div>}
        {messages.map((message, index) => <p key={index} className={`message ${message.role}`}>
          <span className="sr-only">{message.role === 'genie' ? 'Genie' : 'You'} </span>{message.text}
        </p>)}
        {sending && (streamedReply
          ? <p className="message genie" aria-live="off">{streamedReply}</p>
          : <p className="message genie muted">Genie is working…</p>)}
      </div>
      <form className="composer" onSubmit={onSubmit}>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="composer-row">
          <input aria-label="Message Genie" placeholder="Ask Genie or edit your cart" value={draft}
            maxLength={600} onChange={event => setDraft(event.target.value)} />
          <button type="submit" className="primary" disabled={sending || savingBudget || !draft.trim()}>Send</button>
        </div>
      </form>
    </section>
    <aside className="sidebar">
      <section className="panel cart" aria-labelledby="cart-heading">
        <div className="panel-heading"><h2 id="cart-heading">Your cart</h2></div>
        <div className="panel-body">
          {cartError && <p className="error" role="alert">{cartError}</p>}
          {cart && !cart.items.length && <p className="muted">Your cart is empty.</p>}
          {!cart && !cartError && <p className="muted" role="status">Loading cart…</p>}
          {!!cart?.items.length && <ul className="cart-items">{cart.items.map(item =>
            <li key={item.dish_id}><span>{item.quantity} × {item.name}</span>
              <strong>{money(item.unit_price * item.quantity)}</strong></li>
          )}</ul>}
          <dl className="order-facts">
            {destination && <div><dt>Delivery</dt><dd>{destination}</dd></div>}
            {activeReview && <div><dt>ETA</dt><dd>{activeReview.summary.eta_minutes === null
              ? 'Unavailable for this address' : `${activeReview.summary.eta_minutes} min`}</dd></div>}
            {cart && <div className="total"><dt>{activeReview ? 'Total' : 'Subtotal'}</dt>
              <dd>{money(activeReview?.summary.total ?? cart.subtotal)}</dd></div>}
          </dl>
          {!activeReview && review && <p className="error" role="status">Cart or delivery details changed. Review them again.</p>}
          {activeReview ? <button type="button" className="primary full-width" disabled={sending || savingBudget || !!cartError}
            onClick={() => void send('Place the order', activeReview.review_id)}>
            {activeReview.stage === 'additional_approval' ? 'Approve high-value order' : 'Approve and place order'}
          </button> : !!cart?.items.length && <button type="button" className="secondary full-width"
            disabled={sending || savingBudget || !!cartError} onClick={() => void send('Review cart')}>Review cart</button>}
          {!!cart?.passed_checks.length && <div className="cart-checks">
            <h3>Checks on the last cart update</h3>
            <ul className="checks">
              {cart.passed_checks.map(check => <li key={check}>{checkLabels[check] ?? check.replaceAll('_', ' ')}</li>)}
            </ul>
          </div>}
          {checkout && <BudgetApproval settings={checkout.checkout} budget={profile.budget}
            disabled={sending || savingBudget} onSave={saveBudget} />}
          {!!trace.length && <details className="tool-trace">
            <summary>Tool activity</summary>
            <ol>{trace.map((tool, index) => <li key={index}><code>{tool.name}</code>
              <span>{tool.outcome.replaceAll('_', ' ')}</span></li>)}</ol>
          </details>}
        </div>
      </section>
      {order && <section className="panel panel-body" aria-label="Placed order">
        <h2>Order placed</h2><p>{order.summary.destination} · {money(order.summary.total)}</p>
        <p className="muted order-id">{order.order_id} · {order.status}</p>
      </section>}
      <details className="panel panel-body profile">
        <summary>Delivery profile</summary>
        <ProfileForm client={client} profile={profile} disabled={sending || savingBudget} onSave={saved => {
          cartGeneration.current++
          onProfile(saved); setReview(null)
        }} />
      </details>
    </aside>
  </main>
}

function BudgetApproval({ settings, budget, disabled, onSave }: {
  settings: CheckoutSettings; budget: number; disabled: boolean
  onSave: (changes: Partial<Pick<CheckoutSettings, 'approved_budget' | 'order_limit'>>) => Promise<void>
}) {
  const [error, setError] = useState('')

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const changes: Partial<Pick<CheckoutSettings, 'approved_budget' | 'order_limit'>> = {}
    for (const field of ['approved_budget', 'order_limit'] as const) {
      const value = data.get(field)
      const amount = value === '' ? null : Number(value)
      if (amount !== settings[field]) changes[field] = amount
    }
    setError('')
    try {
      if (Object.keys(changes).length) await onSave(changes)
    } catch (error) {
      setError(errorMessage(error))
    }
  }

  return <details className="tool-trace">
    <summary>Budget for this order</summary>
    <p>Saved budget {money(budget)}.
      {settings.approved_budget !== null && ` Approved up to ${money(settings.approved_budget)} for this order.`}
      {settings.order_limit !== null && ` Order limit ${money(settings.order_limit)}.`}
    </p>
    <form onSubmit={save}>
      <label htmlFor="approved-budget">Higher budget in rupees</label>
      <input id="approved-budget" name="approved_budget" type="number" min={budget + 1}
        max={Number.MAX_SAFE_INTEGER} step={1} key={`budget-${settings.approved_budget}`}
        defaultValue={settings.approved_budget ?? ''} disabled={disabled} />
      <label htmlFor="order-limit">Order limit in rupees</label>
      <input id="order-limit" name="order_limit" type="number" min={0}
        max={Number.MAX_SAFE_INTEGER} step={1} key={`limit-${settings.order_limit}`}
        defaultValue={settings.order_limit ?? ''} disabled={disabled} />
      <button type="submit" className="secondary" disabled={disabled}>Apply budget</button>
      {error && <p className="error" role="alert">{error}</p>}
    </form>
  </details>
}

const root = createRoot(document.getElementById('root')!)
root.render(<><Header /><main className="account-page">Opening Twiggy Genie…</main></>)
fetch('/api/auth/config').then(async response => {
  if (!response.ok) throw new Error('Web sign-in is unavailable.')
  const config = await response.json()
  root.render(<App client={createClient(config.url, config.publishable_key, {
    auth: { flowType: 'pkce' },
  })} />)
}).catch(error => {
  root.render(<><Header /><main className="account-page"><p className="error" role="alert">
    {errorMessage(error)}
  </p></main></>)
})
