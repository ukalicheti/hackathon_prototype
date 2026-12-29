import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { api, auth } from './api'
import Alerts from './pages/Alerts'
import { Audit, Cases, Complaints, Search } from './pages/Lists'
import { Button, State, field } from './ui'

const Overview = lazy(() => import('./pages/Overview'))
const International = lazy(() => import('./pages/International'))
const AccountPage = lazy(() => import('./pages/AccountPage'))

const NAV = [['', 'Overview'], ['alerts', 'Alerts'], ['international', 'International'], ['cases', 'Cases'], ['complaints', 'Complaints'], ['audit', 'Audit log']]

function useRoute() {
  const [hash, setHash] = useState(window.location.hash)
  useEffect(() => {
    const update = () => {
      setHash(window.location.hash)
      window.scrollTo(0, 0)
    }
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  const [page = '', arg = ''] = hash.replace(/^#\/?/, '').split('/')
  try {
    return { page, arg: decodeURIComponent(arg) }
  } catch {
    return { page, arg }
  }
}

function KeyDialog() {
  const dialog = useRef<HTMLDialogElement>(null)
  const [key, setKey] = useState(auth.key)
  const [name, setName] = useState(auth.analyst)
  const [error, setError] = useState('')
  const [unlocked, setUnlocked] = useState(Boolean(auth.key))

  useEffect(() => {
    const open = () => {
      setUnlocked(false)
      if (!dialog.current?.open) dialog.current?.showModal()
    }
    window.addEventListener('need-key', open)
    return () => window.removeEventListener('need-key', open)
  }, [])

  async function save(e: React.FormEvent) {
    e.preventDefault()
    auth.save(key.trim(), name.trim())
    try {
      await api('/auth/check')
      setError('')
      setUnlocked(true)
      dialog.current?.close()
    } catch (err) {
      setError((err as Error).message)
    }
  }

  return (
    <>
      <Button onClick={() => dialog.current?.showModal()}>{unlocked ? auth.analyst || 'Signed in' : 'Enter API key'}</Button>
      <dialog ref={dialog} aria-labelledby="key-title" className="m-auto rounded-lg p-5 w-96 max-w-[90vw] backdrop:bg-slate-900/40">
        <form onSubmit={save} className="grid gap-3 text-sm">
          <h2 id="key-title" className="font-semibold text-base">API key</h2>
          <p className="text-slate-600">Needed to file complaints, update cases, use AI and see the audit log. It is the API_KEY value in the server's .env file.</p>
          <label>
            <span className="text-slate-500">Your name, for the audit log</span>
            <input className={field} required maxLength={60} value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <label>
            <span className="text-slate-500">Key</span>
            <input className={field} required type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} />
          </label>
          {error && <p role="alert" className="text-red-700">{error}</p>}
          <div className="flex gap-2">
            <Button primary type="submit">Continue</Button>
            <Button onClick={() => dialog.current?.close()}>Cancel</Button>
          </div>
        </form>
      </dialog>
    </>
  )
}

export default function App() {
  const { page, arg } = useRoute()
  const [q, setQ] = useState('')
  function search(e: React.FormEvent) {
    e.preventDefault()
    const text = q.trim()
    if (/^ACC\d{6}$/i.test(text)) window.location.hash = `#/account/${text.toUpperCase()}`
    else if (text.length >= 2) window.location.hash = `#/search/${encodeURIComponent(text)}`
  }
  return (
    <div className="min-h-screen">
      <header className="bg-white border-b border-slate-200">
        <div className="max-w-7xl mx-auto px-4 py-3 flex flex-wrap items-center gap-x-5 gap-y-2">
          <a href="#/" className="font-semibold text-slate-900">UPI Fraud Networks</a>
          <nav className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
            {NAV.map(([path, label]) => (
              <a key={path} href={`#/${path}`} aria-current={page === path ? 'page' : undefined} className="text-slate-600 hover:text-slate-900 aria-[current]:text-blue-700 aria-[current]:font-medium">{label}</a>
            ))}
          </nav>
          <form onSubmit={search} role="search" className="flex gap-2 ml-auto">
            <input aria-label="Search account id or VPA" className={field} minLength={2} maxLength={60} placeholder="Account id or VPA" value={q} onChange={(e) => setQ(e.target.value)} />
            <Button type="submit">Search</Button>
          </form>
          <KeyDialog />
        </div>
      </header>
      <main className="max-w-7xl mx-auto p-4">
        <Suspense fallback={<State />}>
          {page === '' ? <Overview />
            : page === 'alerts' ? <Alerts />
            : page === 'account' && arg ? <AccountPage key={arg} id={arg} />
            : page === 'search' ? <Search q={arg} />
            : page === 'international' ? <International />
            : page === 'cases' ? <Cases />
            : page === 'complaints' ? <Complaints />
            : page === 'audit' ? <Audit />
            : <State empty="Page not found." />}
        </Suspense>
      </main>
      <footer className="max-w-7xl mx-auto px-4 pb-6 text-xs text-slate-500">Synthetic data. Scores show what to investigate first. They are not proof of fraud.</footer>
    </div>
  )
}
