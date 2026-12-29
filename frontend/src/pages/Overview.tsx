import { useState } from 'react'
import { Bar, BarChart, CartesianGrid, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api, useApi } from '../api'
import type { Card, Page, Stats } from '../api'
import { inr, inrShort, when } from '../format'
import { Button, CardTable, Panel, State, field } from '../ui'

const BLUE = '#257de0'
const axis = { fontSize: 12, fill: '#666666' }

function Tile({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="bg-white rounded-lg border border-slate-200 p-4">
      <div className="text-sm text-slate-500">{label}</div>
      <div className="text-2xl font-semibold text-slate-900">{value}</div>
      {note && <div className="text-xs text-slate-500 pt-0.5">{note}</div>}
    </div>
  )
}

function Regenerate({ onDone }: { onDone: () => void }) {
  const [open, setOpen] = useState(false)
  const [form, setForm] = useState({ accounts: 3000, days: 30, seed: 42 })
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')

  async function run(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setMessage('')
    try {
      const r = await api<{ accounts: number; transactions: number }>('/dataset/generate', 'POST', form)
      setMessage(`Done: ${r.accounts} accounts, ${r.transactions} transactions`)
      onDone()
    } catch (err) {
      setMessage((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  if (!open) return <Button onClick={() => setOpen(true)}>New synthetic data…</Button>
  return (
    <form onSubmit={run} className="flex flex-wrap items-end gap-3 text-sm">
      {(
        [
          ['accounts', 500, 5000],
          ['days', 10, 60],
          ['seed', 0, 999999],
        ] as const
      ).map(([k, min, max]) => (
        <label key={k} className="w-24">
          <span className="text-slate-500">{k.charAt(0).toUpperCase() + k.slice(1)}</span>
          <input className={field} type="number" required min={min} max={max} value={form[k]} onChange={(e) => setForm({ ...form, [k]: Number(e.target.value) })} />
        </label>
      ))}
      <Button primary type="submit" disabled={busy}>{busy ? 'Working…' : 'Replace data'}</Button>
      <Button onClick={() => setOpen(false)} disabled={busy}>Close</Button>
      <p className="basis-full text-slate-600" role="status">
        {message || 'This replaces the current dataset. Cases on the old accounts will no longer be shown.'}
      </p>
    </form>
  )
}

export default function Overview() {
  const { data: s, error, reload } = useApi<Stats>('/stats')
  const top = useApi<Page<Card>>('/alerts?limit=8')
  if (!s) return <State error={error} />
  const factors = s.factors.filter((f) => f.accounts > 0).sort((a, b) => b.accounts - a.accounts)
  return (
    <div className="grid gap-4">
      <div className="grid gap-4 grid-cols-2 lg:grid-cols-5">
        <Tile label="High-risk accounts" value={String(s.bands.high)} note={`Score ${s.band_limits.high} or more, of ${s.accounts_scored.toLocaleString('en-IN')} scored`} />
        <Tile label="Medium-risk accounts" value={String(s.bands.medium)} note={`Score ${s.band_limits.medium} to ${s.band_limits.high}`} />
        <Tile label="Paid into high-risk accounts" value={inrShort(s.amount_into_high_risk)} note="From accounts that are not high risk" />
        <Tile label="Received from abroad" value={inrShort(s.international.incoming.amount)} note={`${s.international.incoming.transactions} payments; most are ordinary`} />
        <Tile label="Sent abroad" value={inrShort(s.international.outgoing.amount)} note={`${s.international.outgoing.transactions} payments; most are ordinary`} />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Accounts by risk score">
          <ResponsiveContainer width="100%" height={280}>
            <BarChart data={s.histogram} margin={{ top: 16, right: 8, left: 0, bottom: 4 }}>
              <CartesianGrid vertical={false} stroke="#e7e7e7" />
              <XAxis dataKey="range" tick={axis} tickLine={false} stroke="#c2c2c2" interval={0} />
              <YAxis scale="symlog" domain={[0, 'dataMax']} ticks={[0, 10, 100, 1000]} tick={axis} tickLine={false} axisLine={false} width={44} />
              <Tooltip cursor={{ fill: '#f1f5f9' }} />
              <Bar dataKey="accounts" name="Accounts" fill={BLUE} radius={[4, 4, 0, 0]} maxBarSize={36} isAnimationActive={false}>
                <LabelList dataKey="accounts" position="top" style={{ fontSize: 11, fill: '#666666' }} />
              </Bar>
            </BarChart>
          </ResponsiveContainer>
          <p className="text-xs text-slate-500">Log scale, because most accounts score near 0.</p>
        </Panel>
        <Panel title="Signals on high and medium accounts">
          <ResponsiveContainer width="100%" height={300}>
            <BarChart data={factors} layout="vertical" margin={{ top: 0, right: 32, left: 0, bottom: 0 }}>
              <XAxis type="number" hide />
              <YAxis type="category" dataKey="label" tick={axis} tickLine={false} stroke="#c2c2c2" width={178} interval={0} />
              <Tooltip cursor={{ fill: '#f1f5f9' }} />
              <Bar dataKey="accounts" name="Accounts" fill={BLUE} radius={[0, 4, 4, 0]} maxBarSize={16} isAnimationActive={false}>
                <LabelList dataKey="accounts" position="right" style={{ fontSize: 11, fill: '#666666' }} />
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </Panel>
      </div>
      <Panel title="Highest risk" action={<a className="text-sm text-blue-700 hover:underline" href="#/alerts">All alerts</a>}>
        {top.data ? <CardTable rows={top.data.items} /> : <State error={top.error} />}
      </Panel>
      <Panel title="Dataset">
        <p className="text-sm text-slate-600 pb-3">
          {s.transactions.toLocaleString('en-IN')} synthetic transactions between {s.accounts.toLocaleString('en-IN')} accounts,{' '}
          {when(s.from)} to {when(s.to)}, with {s.complaints} complaints. Paid into high-risk accounts: {inr(s.amount_into_high_risk)}.
          Graph queries run on {s.graph_backend === 'neo4j' ? 'Neo4j' : 'the in-memory graph (Neo4j is not connected)'}.
        </p>
        <Regenerate onDone={() => { reload(); top.reload() }} />
      </Panel>
    </div>
  )
}
