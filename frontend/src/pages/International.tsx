import { useState } from 'react'
import { useApi } from '../api'
import type { FlowSummary, International as Summary, InternationalFlow, InternationalTxn, Page } from '../api'
import { bandStyle, countryName, inr, inrShort, when } from '../format'
import { AccountLink, Pager, Panel, State, field } from '../ui'

const SIZE = 20
const FLOWS: { key: InternationalFlow; title: string; note: string; partner: string }[] = [
  { key: 'incoming', title: 'Incoming', note: 'From abroad to accounts in India', partner: 'From' },
  { key: 'outgoing', title: 'Outgoing', note: 'From accounts in India to abroad', partner: 'To' },
  { key: 'abroad', title: 'Between foreign accounts', note: 'Neither side is in India', partner: 'To' },
]

function FlowPanel({ title, note, partner, data, max }: { title: string; note: string; partner: string; data: FlowSummary; max: number }) {
  return (
    <Panel title={title}>
      <p className="text-sm text-slate-500 -mt-2">{note}</p>
      <p className="text-2xl font-semibold text-slate-900 pt-2">{inrShort(data.amount)}</p>
      <p className="text-sm text-slate-600 pb-3">
        {data.transactions} payments. {inrShort(data.flagged_amount)} in {data.flagged_transactions} payments involves a high-risk account.
      </p>
      <table className="w-full text-sm">
        <thead className="text-left text-slate-500">
          <tr>
            <th className="font-medium py-1">{partner}</th>
            <th className="font-medium py-1 w-2/5"><span className="sr-only">Share</span></th>
            <th className="font-medium py-1 text-right">Amount</th>
          </tr>
        </thead>
        <tbody>
          {data.countries.map((c) => (
            <tr key={c.country} className="border-t border-slate-100" title={`${countryName(c.country)}: ${inr(c.amount)} in ${c.transactions} payments, ${inr(c.flagged_amount)} with a high-risk account`}>
              <td className="py-1.5 pr-2">{countryName(c.country)}</td>
              <td className="py-1.5">
                <div className="flex gap-0.5 h-3" aria-hidden>
                  {c.flagged_amount > 0 && <div style={{ width: `${(100 * c.flagged_amount) / max}%`, background: bandStyle.high.color }} />}
                  <div className="rounded-r" style={{ width: `${(100 * (c.amount - c.flagged_amount)) / max}%`, background: '#9dc8f7' }} />
                </div>
              </td>
              <td className="py-1.5 pl-2 text-right tabular-nums whitespace-nowrap">{inrShort(c.amount)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  )
}

function Party({ p, country }: { p: InternationalTxn['from']; country: string }) {
  return (
    <span className="whitespace-nowrap">
      <span className="inline-block size-2 rounded-full mr-1.5" title={bandStyle[p.band].label} style={{ background: bandStyle[p.band].color }} />
      <AccountLink id={p.account_id} /> <span className="text-slate-500">{countryName(country)}</span>
    </span>
  )
}

export default function International() {
  const [flow, setFlow] = useState<InternationalFlow>('incoming')
  const [flagged, setFlagged] = useState(true)
  const [offset, setOffset] = useState(0)
  const summary = useApi<Summary>('/international')
  const list = useApi<Page<InternationalTxn>>(`/international/transactions?flow=${flow}&flagged=${flagged}&offset=${offset}&limit=${SIZE}`)
  if (!summary.data) return <State error={summary.error} />
  const s = summary.data
  const max = Math.max(1, ...FLOWS.flatMap((f) => s[f.key].countries.map((c) => c.amount)))
  return (
    <div className="grid gap-4">
      <div className="grid gap-4 lg:grid-cols-3 items-start">
        {FLOWS.map(({ key, ...f }) => <FlowPanel key={key} {...f} data={s[key]} max={max} />)}
      </div>
      <div className="flex flex-wrap gap-4 text-xs text-slate-600">
        <span className="inline-flex items-center gap-1"><span className="size-2.5" style={{ background: bandStyle.high.color }} />Involves a high-risk account</span>
        <span className="inline-flex items-center gap-1"><span className="size-2.5" style={{ background: '#9dc8f7' }} />Other payments</span>
        <span>All bars use the same scale.</span>
      </div>
      <Panel
        title="International payments"
        action={
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <label className="inline-flex items-center gap-1.5">
              <input type="checkbox" checked={flagged} onChange={(e) => { setFlagged(e.target.checked); setOffset(0) }} />
              Only with a high-risk account
            </label>
            <select aria-label="Payment direction" className={`${field} w-auto!`} value={flow} onChange={(e) => { setFlow(e.target.value as InternationalFlow); setOffset(0) }}>
              {FLOWS.map((f) => <option key={f.key} value={f.key}>{f.title}</option>)}
            </select>
          </div>
        }
      >
        {!list.data ? <State error={list.error} /> : list.data.total === 0 ? <State empty="No payments match." /> : (
          <>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-left text-slate-500">
                  <tr>{['Time', 'From', 'To', 'Amount', 'Foreign amount', 'Type', 'Transaction'].map((h) => <th key={h} className="py-2 pr-4 font-medium">{h}</th>)}</tr>
                </thead>
                <tbody>
                  {list.data.items.map((t) => (
                    <tr key={t.txn_id} className="border-t border-slate-100">
                      <td className="py-1.5 pr-4 whitespace-nowrap">{when(t.timestamp)}</td>
                      <td className="py-1.5 pr-4"><Party p={t.from} country={t.from_country} /></td>
                      <td className="py-1.5 pr-4"><Party p={t.to} country={t.to_country} /></td>
                      <td className="py-1.5 pr-4 tabular-nums">{inr(t.amount)}</td>
                      <td className="py-1.5 pr-4 tabular-nums whitespace-nowrap">{t.currency} {t.foreign_amount.toLocaleString('en-IN')}</td>
                      <td className="py-1.5 pr-4">{t.txn_type}</td>
                      <td className="py-1.5 pr-4 font-mono text-xs">{t.txn_id}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pager total={list.data.total} offset={offset} size={SIZE} onChange={setOffset} />
          </>
        )}
      </Panel>
    </div>
  )
}
