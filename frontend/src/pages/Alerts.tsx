import { useDeferredValue, useState } from 'react'
import { useApi } from '../api'
import type { Card, Page } from '../api'
import { statusLabel } from '../format'
import { CardTable, Pager, Panel, State, field } from '../ui'

const SIZE = 25
const FACTORS: [string, string][] = [
  ['pass_through', 'Quick pass-through'],
  ['repeat_relay', 'Repeated relay for new people'],
  ['money_trail', 'Money trail'],
  ['cycle', 'Circular flow'],
  ['fan_in_out', 'Fan-in / fan-out'],
  ['shared_devices', 'Shared device'],
  ['cross_border', 'Quick transfer abroad'],
  ['cross_border_in', 'Money from abroad moved on'],
  ['complaints', 'Complaints'],
  ['proximity', 'Received from risky accounts'],
  ['burst', 'Burst of activity'],
  ['unusual_amount', 'Unusual amount'],
  ['ml_anomaly', 'ML anomaly'],
]

export default function Alerts() {
  const [filter, setFilter] = useState({ q: '', band: '', factor: '', status: '' })
  const [offset, setOffset] = useState(0)
  const q = useDeferredValue(filter.q)
  const params = new URLSearchParams({ offset: String(offset), limit: String(SIZE) })
  for (const [k, v] of Object.entries({ ...filter, q })) if (v) params.set(k, v)
  const { data, error } = useApi<Page<Card>>(`/alerts?${params}`)
  const set = (k: keyof typeof filter) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => {
    setFilter({ ...filter, [k]: e.target.value })
    setOffset(0)
  }
  return (
    <Panel title="Alerts">
      <div className="grid gap-3 sm:grid-cols-4 pb-3 text-sm">
        <label>
          <span className="text-slate-500">Account or VPA</span>
          <input className={field} maxLength={60} value={filter.q} onChange={set('q')} placeholder="ACC000123" />
        </label>
        <label>
          <span className="text-slate-500">Risk</span>
          <select className={field} value={filter.band} onChange={set('band')}>
            <option value="">High and medium</option>
            <option value="high">High</option>
            <option value="medium">Medium</option>
            <option value="low">Low</option>
          </select>
        </label>
        <label>
          <span className="text-slate-500">Signal</span>
          <select className={field} value={filter.factor} onChange={set('factor')}>
            <option value="">Any</option>
            {FACTORS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
        </label>
        <label>
          <span className="text-slate-500">Case</span>
          <select className={field} value={filter.status} onChange={set('status')}>
            <option value="">Any</option>
            {Object.entries(statusLabel).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
        </label>
      </div>
      {!data ? <State error={error} /> : data.total === 0 ? <State empty="No accounts match these filters." /> : (
        <>
          <CardTable rows={data.items} />
          <Pager total={data.total} offset={offset} size={SIZE} onChange={setOffset} />
        </>
      )}
    </Panel>
  )
}
