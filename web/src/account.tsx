import { useState } from 'react'
import type { FormEvent } from 'react'
import type { SupabaseClient } from '@supabase/supabase-js'
import { api, cities, errorMessage } from './api'
import type { Profile } from './api'

const diets: Record<Profile['diet'], string> = {
  veg: 'Vegetarian', jain: 'Jain', eggetarian: 'Eggetarian', nonveg: 'Non-vegetarian',
}

export function SignIn({ client }: { client: SupabaseClient }) {
  const [mode, setMode] = useState<'in' | 'up'>('in')
  const [showPassword, setShowPassword] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [status, setStatus] = useState('')

  function switchMode(next: 'in' | 'up') {
    if (busy || next === mode) return
    setMode(next)
    setError('')
    setStatus('')
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const credentials = { email: String(form.get('email')).trim(), password: String(form.get('password')) }
    setBusy(true)
    setError('')
    setStatus('')
    try {
      if (mode === 'up') {
        const { data, error } = await client.auth.signUp({
          ...credentials, options: { emailRedirectTo: window.location.origin },
        })
        if (error) throw error
        if (!data.session) {
          setMode('in')
          setStatus('Check your email for a confirmation link, then sign in.')
        }
      } else {
        const { error } = await client.auth.signInWithPassword(credentials)
        if (error) throw error
      }
    } catch (error) {
      setError(errorMessage(error))
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="account-page">
      <div className="auth-shell">
        <aside className="auth-aside">
          <div>
            <span className="auth-eyebrow">OrderProof MCP</span>
            <h2>Order food with built-in guardrails.</h2>
            <p>
              Chat with Genie to discover dishes, build your cart, and review every order against your saved preferences.
            </p>
          </div>
          <ul className="auth-points">
            <li>Diet and catalog allergen checks on every cart update</li>
            <li>Per-order spending limits and explicit approval</li>
            <li>Live cart sync across web chat and MCP Inspector</li>
          </ul>
        </aside>

        <section className="auth-card" aria-labelledby="auth-heading">
          <div className="auth-tabs" role="tablist" aria-label="Account mode">
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'in'}
              className={`auth-tab${mode === 'in' ? ' active' : ''}`}
              disabled={busy}
              onClick={() => switchMode('in')}
            >
              Sign in
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'up'}
              className={`auth-tab${mode === 'up' ? ' active' : ''}`}
              disabled={busy}
              onClick={() => switchMode('up')}
            >
              Create account
            </button>
          </div>

          <div className="auth-header">
            <h1 id="auth-heading">{mode === 'in' ? 'Welcome back' : 'Create your account'}</h1>
            <p className="muted">
              {mode === 'in'
                ? 'Sign in to open your cart and saved delivery profile.'
                : 'Set up your account to start ordering with Genie.'}
            </p>
          </div>

          <form className="form" onSubmit={submit}>
            <label>
              Email
              <input name="email" type="email" autoComplete="email" placeholder="you@example.com" required />
            </label>
            <label>
              Password
              <div className="password-field">
                <input
                  name="password"
                  type={showPassword ? 'text' : 'password'}
                  required
                  autoComplete={mode === 'in' ? 'current-password' : 'new-password'}
                  placeholder="Enter your password"
                />
                <button
                  type="button"
                  className="password-toggle"
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  onClick={() => setShowPassword(visible => !visible)}
                >
                  {showPassword ? 'Hide' : 'Show'}
                </button>
              </div>
            </label>
            {error && <p role="alert" className="notice-banner error">{error}</p>}
            {status && <p role="status" className="notice-banner">{status}</p>}
            <button type="submit" className="primary" disabled={busy}>
              {busy ? 'Please wait…' : mode === 'in' ? 'Sign in' : 'Create account'}
            </button>
          </form>
        </section>
      </div>
    </main>
  )
}

export function ProfileForm({ client, profile, onSave, disabled = false }: {
  client: SupabaseClient; profile: Profile | null; onSave: (saved: Profile) => void; disabled?: boolean
}) {
  const [city, setCity] = useState<Profile['city']>(profile?.city ?? 'Pune')
  const [address, setAddress] = useState(profile?.address ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [status, setStatus] = useState('')
  const savedCoordinates = profile?.city === city && profile.address === address.trim()
    ? profile.coordinates : null

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const address = String(form.get('address')).trim() || null
    const lat = String(form.get('lat')).trim()
    const lng = String(form.get('lng')).trim()
    if ((lat || lng) && (!address || !lat || !lng)) {
      setError('Enter an address, latitude and longitude together.'); return
    }
    const input: Profile = {
      city, address, diet: form.get('diet') as Profile['diet'],
      allergens: String(form.get('allergens')).split(',').map(value => value.trim()).filter(Boolean),
      budget: Number(form.get('budget')),
      coordinates: lat && lng ? { lat: Number(lat), lng: Number(lng) } : null,
    }
    setBusy(true)
    setError('')
    setStatus('')
    try {
      const response = await api(client, '/api/profile', { method: 'PUT', body: JSON.stringify(input) })
      onSave(await response.json())
      setStatus('Profile saved.')
    } catch (error) {
      setError(errorMessage(error))
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="form" onSubmit={save}>
      <fieldset disabled={busy || disabled} className="form">
        <label>
          City
          <select value={city} onChange={event => setCity(event.target.value as Profile['city'])}>
            {cities.map(city => <option key={city}>{city}</option>)}
          </select>
        </label>
        <label>
          Delivery address
          <input
            name="address"
            value={address}
            placeholder="Optional street or landmark"
            onChange={event => setAddress(event.target.value)}
            autoComplete="street-address"
          />
        </label>
        <p className="hint">Leave the address blank to use the city’s demo destination.</p>
        <details>
          <summary>Coordinates for a custom address</summary>
          <div className="form-row" key={`${city}:${address.trim()}`}>
            <label>
              Latitude
              <input name="lat" type="number" step="any" min="-90" max="90" defaultValue={savedCoordinates?.lat} />
            </label>
            <label>
              Longitude
              <input name="lng" type="number" step="any" min="-180" max="180" defaultValue={savedCoordinates?.lng} />
            </label>
          </div>
        </details>
        <div className="form-row">
          <label>
            Diet
            <select name="diet" defaultValue={profile?.diet ?? 'veg'}>
              {Object.entries(diets).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <label>
            Default budget (₹)
            <input
              name="budget"
              type="number"
              min="0"
              max={Number.MAX_SAFE_INTEGER}
              step="1"
              required
              defaultValue={profile?.budget ?? 250}
            />
          </label>
        </div>
        <label>
          Allergens
          <input name="allergens" placeholder="e.g. peanut, dairy" defaultValue={profile?.allergens.join(', ')} />
        </label>
        <button type="submit" className="primary">{busy ? 'Saving…' : 'Save profile'}</button>
      </fieldset>
      {error && <p role="alert" className="error">{error}</p>}
      {status && <p role="status" className="status-text">{status}</p>}
    </form>
  )
}
