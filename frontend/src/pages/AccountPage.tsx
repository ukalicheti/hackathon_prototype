import { useMemo, useState } from 'react'
import { api, useApi } from '../api'
import type { Account, Edge, Explanation, GraphData, Page, Status, TrailData, Txn } from '../api'
import { bandStyle, countryName, inr, statusLabel, when, words } from '../format'
import GraphView from '../GraphView'
import { AccountLink, BandBadge, Button, Pager, Panel, State, StatusBadge, field } from '../ui'

const SIZE = 15
const CATEGORIES = ['investment_scam', 'impersonation', 'task_scam', 'phishing', 'unknown_debit', 'wrong_transfer', 'goods_not_received', 'payment_dispute', 'other']

function Factors({ a }: { a: Account }) {
  if (!a.factors.length) return <p className="text-sm text-slate-500">No risk signals.</p>
  return (
    <ul className="grid gap-3">
      {a.factors.map((f) => (
        <li key={f.key}>
          <div className="flex justify-between text-sm">
            <span className="font-medium text-slate-900">{f.label}</span>
            <span className="tabular-nums">{f.points.toFixed(1)} points</span>
          </div>
          <div className="h-1.5 rounded bg-slate-100 my-1" aria-hidden>
            <div className="h-full rounded bg-[#257de0]" style={{ width: `${Math.min(100, f.points)}%` }} />
          </div>
          <p className="text-sm text-slate-600">{f.reason}</p>
        </li>
      ))}
    </ul>
  )
}

function Explain({ a }: { a: Account }) {
  const [result, setResult] = useState<Explanation | null>(null)
  const [state, setState] = useState<'idle' | 'busy' | string>('idle')
  async function run() {
    setState('busy')
    try {
      setResult(await api<Explanation>(`/accounts/${a.account_id}/explain`, 'POST'))
      setState('idle')
    } catch (e) {
      setState((e as Error).message)
    }
  }
  return (
    <Panel
      title="Why this account"
      action={a.score != null && <Button onClick={run} disabled={state === 'busy'}>{state === 'busy' ? 'Writing, up to a few minutes…' : 'Explain with AI'}</Button>}
    >
      <p className="text-sm leading-relaxed">{result?.text ?? a.summary}</p>
      <p className="text-xs text-slate-500 pt-2" role="status">
        {result
          ? result.source === 'rules'
            ? result.note
            : `Written by ${result.model}. Its ids and numbers were checked against the evidence, but the wording can still be wrong.`
          : state !== 'idle' && state !== 'busy'
            ? state
            : 'Built from the scoring rules.'}
      </p>
    </Panel>
  )
}

function CaseForm({ a, onSaved }: { a: Account; onSaved: () => void }) {
  const [status, setStatus] = useState<Status>(a.case?.status ?? 'under_review')
  const [reason, setReason] = useState('')
  const [message, setMessage] = useState('')
  async function save(e: React.FormEvent) {
    e.preventDefault()
    try {
      await api(`/cases/${a.account_id}`, 'PATCH', { status, reason })
      setReason('')
      setMessage('Saved')
      onSaved()
    } catch (err) {
      setMessage((err as Error).message)
    }
  }
  async function download() {
    try {
      const report = await api<unknown>(`/cases/${a.account_id}/export`)
      const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }))
      const link = document.createElement('a')
      link.href = url
      link.download = `case-${a.account_id}.json`
      link.click()
      URL.revokeObjectURL(url)
      setMessage('Exported. This was added to the audit log.')
    } catch (err) {
      setMessage((err as Error).message)
    }
  }
  return (
    <Panel title="Case" action={<StatusBadge status={a.status} />}>
      {a.case && <p className="text-sm text-slate-600 pb-3">{a.case.reason} <span className="text-slate-500">({a.case.updated_by}, {when(a.case.updated_at)})</span></p>}
      <form onSubmit={save} className="grid gap-2 text-sm">
        <label>
          <span className="text-slate-500">Status</span>
          <select className={field} value={status} onChange={(e) => setStatus(e.target.value as Status)}>
            {(['under_review', 'confirmed_suspicious', 'cleared'] as const).map((s) => <option key={s} value={s}>{statusLabel[s]}</option>)}
          </select>
        </label>
        <label>
          <span className="text-slate-500">Reason</span>
          <textarea className={field} rows={2} required minLength={5} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
        </label>
        <div className="flex gap-2">
          <Button primary type="submit">Save case</Button>
          <Button onClick={download} disabled={!a.case} title={a.case ? '' : 'Save a case first'}>Export report</Button>
        </div>
        <p role="status" className="text-slate-600">{message}</p>
      </form>
    </Panel>
  )
}

function Connections({ id }: { id: string }) {
  const [view, setView] = useState<'around' | 'forward' | 'backward' | 'both'>('around')
  const [depth, setDepth] = useState(1)
  const graph = useApi<GraphData>(view === 'around' ? `/accounts/${id}/graph?depth=${depth}&limit=${depth === 1 ? 60 : 120}` : null)
  const trail = useApi<TrailData>(view !== 'around' ? `/accounts/${id}/trail?direction=${view}` : null)
  const trailEdges = useMemo(() => {
    const edges = new Map<string, Edge>()
    for (const s of trail.data?.steps ?? []) {
      const k = `${s.sender_id}>${s.receiver_id}`
      const e = edges.get(k) ?? { source: s.sender_id, target: s.receiver_id, amount: 0, count: 0, first_ts: s.ts, last_ts: s.ts }
      e.amount += s.amount
      e.count += 1
      e.last_ts = s.ts
      edges.set(k, e)
    }
    return [...edges.values()]
  }, [trail.data])
  const active = view === 'around' ? graph : trail
  return (
    <Panel
      title="Network"
      action={
        <div className="flex flex-wrap gap-2 text-sm">
          <select aria-label="View" className={`${field} w-auto!`} value={view} onChange={(e) => setView(e.target.value as typeof view)}>
            <option value="around">All connections</option>
            <option value="both">Complete money trail</option>
            <option value="forward">Money trail: where it went</option>
            <option value="backward">Money trail: where it came from</option>
          </select>
          {view === 'around' && (
            <select aria-label="Depth" className={`${field} w-auto!`} value={depth} onChange={(e) => setDepth(Number(e.target.value))}>
              <option value={1}>1 step</option>
              <option value={2}>2 steps</option>
            </select>
          )}
        </div>
      }
    >
      {active.error || !active.data ? <State error={active.error} /> : view === 'around' ? (
        <>
          <GraphView center={id} nodes={graph.data!.nodes} edges={graph.data!.edges} layout="around" />
          {graph.data!.truncated && <p className="text-xs text-slate-500 pt-1">Only the largest flows are shown.</p>}
        </>
      ) : trail.data!.steps.length === 0 ? (
        <State empty="No onward payments of ₹1,000 or more were found in this direction." />
      ) : (
        <>
          <GraphView center={id} nodes={trail.data!.nodes} edges={trailEdges} layout={trail.data!.countries.length > 1 ? 'lanes' : 'flow'} />
          <p className="text-xs text-slate-500 py-2">
            {trail.data!.border_crossings > 0 && `${trail.data!.border_crossings} payment(s) cross a border, through ${trail.data!.countries.map(countryName).join(', ')}. `}
            {view === 'both' && 'Negative hops are before this account. '}
            Each payment is within 24 hours of the one before it, and at least 10% of its size.
          </p>
          <div className="overflow-auto max-h-72">
            <table className="w-full text-sm">
              <thead className="text-left text-slate-500 sticky top-0 bg-white">
                <tr>{['Time', 'Hop', 'From', 'To', 'Amount', 'Transaction'].map((h) => <th key={h} className="py-1 pr-4 font-medium">{h}</th>)}</tr>
              </thead>
              <tbody>
                {trail.data!.steps.map((s) => (
                  <tr key={s.txn_id} className="border-t border-slate-100">
                    <td className="py-1.5 pr-4 whitespace-nowrap">{when(s.timestamp)}</td>
                    <td className="py-1.5 pr-4 tabular-nums">{s.hop}</td>
                    <td className="py-1.5 pr-4 whitespace-nowrap"><AccountLink id={s.sender_id} />{s.sender_country !== 'IN' && ` (${s.sender_country})`}</td>
                    <td className="py-1.5 pr-4 whitespace-nowrap"><AccountLink id={s.receiver_id} />{s.country !== 'IN' && ` (${s.country})`}</td>
                    <td className="py-1.5 pr-4 tabular-nums whitespace-nowrap">{inr(s.amount)}{s.currency !== 'INR' && <span className="text-slate-500"> ({s.currency} {s.foreign_amount.toLocaleString('en-IN')})</span>}</td>
                    <td className="py-1.5 pr-4 font-mono text-xs">{s.txn_id}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </Panel>
  )
}

function ComplaintForm({ txn, onClose, onFiled }: { txn: Txn; onClose: () => void; onFiled: (message: string) => void }) {
  const [category, setCategory] = useState(CATEGORIES[0])
  const [description, setDescription] = useState('')
  const [error, setError] = useState('')
  async function submit(e: React.FormEvent) {
    e.preventDefault()
    try {
      const r = await api<{ complaint_id: string; reported_account_id: string; score_before: number | null; score_after: number | null; accounts_rescored: number }>(
        '/complaints', 'POST', { txn_id: txn.txn_id, category, description })
      onFiled(
        r.score_after == null
          ? `Complaint ${r.complaint_id} filed. ${r.reported_account_id} is a merchant or business, so it has no score.`
          : `Complaint ${r.complaint_id} filed. ${r.reported_account_id} went from ${r.score_before} to ${r.score_after}; ${r.accounts_rescored} account(s) rescored.`,
      )
    } catch (err) {
      setError((err as Error).message)
    }
  }
  return (
    <form onSubmit={submit} className="grid gap-2 text-sm rounded-md border border-slate-300 bg-slate-50 p-3 my-2">
      <p className="font-medium">
        Complaint about {txn.txn_id}: {inr(txn.amount)} {txn.direction === 'in' ? 'received from' : 'sent to'} {txn.counterparty}
      </p>
      <p className="text-slate-600">The account that received the money is the one reported.</p>
      <label>
        <span className="text-slate-500">Type</span>
        <select className={field} value={category} onChange={(e) => setCategory(e.target.value)}>
          {CATEGORIES.map((c) => <option key={c} value={c}>{words(c)}</option>)}
        </select>
      </label>
      <label>
        <span className="text-slate-500">Details (optional)</span>
        <textarea className={field} rows={2} maxLength={500} value={description} onChange={(e) => setDescription(e.target.value)} />
      </label>
      <div className="flex gap-2">
        <Button primary type="submit">File complaint</Button>
        <Button onClick={onClose}>Cancel</Button>
      </div>
      {error && <p role="alert" className="text-red-700">{error}</p>}
    </form>
  )
}

function Transactions({ id, onChanged }: { id: string; onChanged: () => void }) {
  const [evidence, setEvidence] = useState(false)
  const [direction, setDirection] = useState('')
  const [offset, setOffset] = useState(0)
  const [report, setReport] = useState<Txn | null>(null)
  const [message, setMessage] = useState('')
  const { data, error } = useApi<Page<Txn>>(
    `/accounts/${id}/transactions?offset=${offset}&limit=${SIZE}&evidence_only=${evidence}${direction && `&direction=${direction}`}`)
  return (
    <Panel
      title="Transactions"
      action={
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <label className="inline-flex items-center gap-1.5">
            <input type="checkbox" checked={evidence} onChange={(e) => { setEvidence(e.target.checked); setOffset(0) }} />
            Only evidence
          </label>
          <select aria-label="Direction" className={`${field} w-auto!`} value={direction} onChange={(e) => { setDirection(e.target.value); setOffset(0) }}>
            <option value="">In and out</option>
            <option value="in">Money in</option>
            <option value="out">Money out</option>
          </select>
        </div>
      }
    >
      <p role="status" className="text-sm text-slate-700">{message}</p>
      {report && (
        <ComplaintForm
          key={report.txn_id}
          txn={report}
          onClose={() => setReport(null)}
          onFiled={(m) => { setMessage(m); setReport(null); onChanged() }}
        />
      )}
      {!data ? <State error={error} /> : data.total === 0 ? <State empty="No transactions match." /> : (
        <>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-slate-500">
                <tr>{['Time', 'Direction', 'Other account', 'Amount', 'Type', 'Transaction', ''].map((h, i) => <th key={i} className="py-2 pr-4 font-medium">{h}</th>)}</tr>
              </thead>
              <tbody>
                {data.items.map((t) => (
                  <tr key={t.txn_id} className="border-t border-slate-100">
                    <td className="py-1.5 pr-4 whitespace-nowrap">{when(t.timestamp)}</td>
                    <td className="py-1.5 pr-4">{t.direction === 'in' ? '← In' : '→ Out'}</td>
                    <td className="py-1.5 pr-4 whitespace-nowrap">
                      <span className="inline-block size-2 rounded-full mr-1.5" title={bandStyle[t.counterparty_band].label} style={{ background: bandStyle[t.counterparty_band].color }} />
                      <AccountLink id={t.counterparty} />
                    </td>
                    <td className="py-1.5 pr-4 tabular-nums whitespace-nowrap">
                      {inr(t.amount)}
                      {t.flow !== 'domestic' && <span className="text-slate-500"> ({t.currency} {t.foreign_amount.toLocaleString('en-IN')}, {t.sender_country} → {t.country})</span>}
                    </td>
                    <td className="py-1.5 pr-4">{t.txn_type}{t.status === 'FAILED' && ' · failed'}</td>
                    <td className="py-1.5 pr-4 font-mono text-xs whitespace-nowrap">{t.txn_id}{t.is_evidence && <span className="ml-1.5 font-sans rounded bg-blue-50 text-blue-800 px-1.5 py-0.5">Evidence</span>}</td>
                    <td className="py-1.5 text-right">
                      {t.status === 'SUCCESS' && <button type="button" className="text-blue-700 hover:underline whitespace-nowrap" aria-label={`Report ${t.txn_id}`} onClick={() => { setReport(t); setMessage('') }}>Report</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pager total={data.total} offset={offset} size={SIZE} onChange={setOffset} />
        </>
      )}
    </Panel>
  )
}

export default function AccountPage({ id }: { id: string }) {
  const { data: a, error, reload } = useApi<Account>(`/accounts/${encodeURIComponent(id)}`)
  if (!a) return <Panel><State error={error} /></Panel>
  const facts: [string, string][] = [
    ['VPA', a.vpa],
    ['Type', a.merchant_category ? `${words(a.account_type)}, ${words(a.merchant_category)}` : words(a.account_type)],
    ['Bank', a.bank],
    a.country === 'IN' ? ['City', a.city] : ['Country', countryName(a.country)],
    ['Opened', a.created_at],
    ['KYC', a.kyc_level === 'MIN' ? 'Minimum' : 'Full'],
    ['Received', `${inr(a.total_in)} in ${a.count_in}`],
    ['Sent', `${inr(a.total_out)} in ${a.count_out}`],
  ]
  return (
    <div className="grid gap-4">
      <Panel>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 pb-3">
          <h1 className="text-xl font-semibold font-mono text-slate-900">{a.account_id}</h1>
          <BandBadge band={a.band} score={a.score} />
          <StatusBadge status={a.status} />
        </div>
        <dl className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-sm">
          {facts.map(([k, v]) => <div key={k}><dt className="text-slate-500">{k}</dt><dd className="text-slate-900 break-words">{v}</dd></div>)}
        </dl>
      </Panel>
      <div className="grid gap-4 lg:grid-cols-3 items-start">
        <div className="lg:col-span-2 grid gap-4 min-w-0">
          <Explain key={a.account_id + a.score} a={a} />
          <Connections key={a.account_id} id={a.account_id} />
          <Transactions key={`t${a.account_id}`} id={a.account_id} onChanged={reload} />
        </div>
        <div className="grid gap-4 min-w-0">
          {a.score != null && <Panel title="Score breakdown"><Factors a={a} /></Panel>}
          {a.score != null && <CaseForm key={a.account_id} a={a} onSaved={reload} />}
          {a.same_device.length > 0 && (
            <Panel title={`Same device (${a.device_id})`}>
              <ul className="grid gap-1.5">{a.same_device.map((c) => <li key={c.account_id} className="flex justify-between"><AccountLink id={c.account_id} /><BandBadge band={c.band} score={c.score} /></li>)}</ul>
            </Panel>
          )}
          {a.complaints.length > 0 && (
            <Panel title={`Complaints (${a.complaints.length})`}>
              <ul className="grid gap-2 text-sm">
                {a.complaints.map((c) => <li key={c.complaint_id}>{words(c.category)}, {inr(c.amount)} from <AccountLink id={c.complainant_id} /><div className="text-slate-500">{when(c.filed_at)} · {c.complaint_id}{c.description && ` · ${c.description}`}</div></li>)}
              </ul>
            </Panel>
          )}
        </div>
      </div>
    </div>
  )
}
