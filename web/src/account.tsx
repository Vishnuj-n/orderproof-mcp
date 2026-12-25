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
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [status, setStatus] = useState('')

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

  return <main className="account-page">
    <section className="panel account-card">
      <h1>{mode === 'in' ? 'Sign in' : 'Create your account'}</h1>
      <p className="muted">Open your cart and saved delivery profile.</p>
      <form className="form" onSubmit={submit}>
        <label>Email <input name="email" type="email" autoComplete="email" required /></label>
        <label>Password <input name="password" type="password" required
          autoComplete={mode === 'in' ? 'current-password' : 'new-password'} /></label>
        {error && <p role="alert" className="error">{error}</p>}
        {status && <p role="status">{status}</p>}
        <button type="submit" className="primary" disabled={busy}>
          {busy ? 'Please wait…' : mode === 'in' ? 'Sign in' : 'Sign up'}
        </button>
      </form>
      <button type="button" className="text-button" disabled={busy} onClick={() => {
        setMode(mode === 'in' ? 'up' : 'in'); setError(''); setStatus('')
      }}>{mode === 'in' ? 'Create an account' : 'Back to sign in'}</button>
    </section>
  </main>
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

  return <form className="form" onSubmit={save}>
    <fieldset disabled={busy || disabled} className="form">
      <label>City <select value={city} onChange={event => setCity(event.target.value as Profile['city'])}>
        {cities.map(city => <option key={city}>{city}</option>)}
      </select></label>
      <label>Delivery address <input name="address" value={address}
        onChange={event => setAddress(event.target.value)} autoComplete="street-address" /></label>
      <p className="hint">Leave the address blank to use the city's demo destination.</p>
      <details>
        <summary>Coordinates for a custom address</summary>
        <div className="form-row" key={`${city}:${address.trim()}`}>
          <label>Latitude <input name="lat" type="number" step="any" min="-90" max="90"
            defaultValue={savedCoordinates?.lat} /></label>
          <label>Longitude <input name="lng" type="number" step="any" min="-180" max="180"
            defaultValue={savedCoordinates?.lng} /></label>
        </div>
      </details>
      <label>Diet <select name="diet" defaultValue={profile?.diet ?? 'veg'}>
        {Object.entries(diets).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      <label>Allergens <input name="allergens" placeholder="e.g. peanut, dairy"
        defaultValue={profile?.allergens.join(', ')} /></label>
      <label>Default budget (₹) <input name="budget" type="number" min="0" max={Number.MAX_SAFE_INTEGER} step="1" required
        defaultValue={profile?.budget ?? 250} /></label>
      <button type="submit" className="primary">{busy ? 'Saving…' : 'Save profile'}</button>
    </fieldset>
    {error && <p role="alert" className="error">{error}</p>}
    {status && <p role="status">{status}</p>}
  </form>
}
