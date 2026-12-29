import { useEffect, useState } from 'react'
import { useApi } from '../api'
import type { AuditRow, Card, CaseRow, Complaint, Page } from '../api'
import { inr, when, words } from '../format'
import { AccountLink, BandBadge, CardTable, Pager, Panel, State, StatusBadge } from '../ui'

function Table({ head, children }: { head: string[]; children: React.ReactNode }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm [&_td]:py-2 [&_td]:pr-4 [&_tbody_tr]:border-t [&_tbody_tr]:border-slate-100">
        <thead className="text-left text-slate-500"><tr>{head.map((h) => <th key={h} className="py-2 pr-4 font-medium">{h}</th>)}</tr></thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  )
}

export function Search({ q }: { q: string }) {
  const { data, error } = useApi<Card[]>(`/accounts?q=${encodeURIComponent(q)}&limit=50`)
  return (
    <Panel title={`Accounts matching “${q}”`}>
      {!data ? <State error={error} /> : data.length ? <CardTable rows={data} /> : <State empty="No account id or VPA contains that text." />}
    </Panel>
  )
}

export function Cases() {
  const { data, error } = useApi<CaseRow[]>('/cases')
  return (
    <Panel title="Cases">
      {!data ? <State error={error} /> : !data.length ? <State empty="No cases yet. Open an account and save a case." /> : (
        <Table head={['Account', 'Risk', 'Status', 'Reason', 'Updated', 'By']}>
          {data.map((c) => (
            <tr key={c.account_id}>
              <td><AccountLink id={c.account_id} /></td>
              <td><BandBadge band={c.band} score={c.score} /></td>
              <td><StatusBadge status={c.status} /></td>
              <td>{c.reason}</td>
              <td className="whitespace-nowrap">{when(c.updated_at)}</td>
              <td>{c.updated_by}</td>
            </tr>
          ))}
        </Table>
      )}
    </Panel>
  )
}

export function Complaints() {
  const [offset, setOffset] = useState(0)
  const { data, error } = useApi<Page<Complaint>>(`/complaints?offset=${offset}&limit=25`)
  return (
    <Panel title="Complaints">
      <p className="text-sm text-slate-600 pb-2">To file one, open an account and choose Report next to a transaction. A complaint is a claim, and some are mistaken.</p>
      {!data ? <State error={error} /> : (
        <>
          <Table head={['Filed', 'Type', 'Reported account', 'Reported by', 'Amount', 'Transaction']}>
            {data.items.map((c) => (
              <tr key={c.complaint_id}>
                <td className="whitespace-nowrap">{when(c.filed_at)}</td>
                <td>{words(c.category)}</td>
                <td><AccountLink id={c.reported_account_id} /></td>
                <td><AccountLink id={c.complainant_id} /></td>
                <td className="tabular-nums">{inr(c.amount)}</td>
                <td className="font-mono text-xs">{c.txn_id}</td>
              </tr>
            ))}
          </Table>
          <Pager total={data.total} offset={offset} size={25} onChange={setOffset} />
        </>
      )}
    </Panel>
  )
}

export function Audit() {
  const { data, error, reload } = useApi<AuditRow[]>('/audit?limit=200')
  useEffect(() => {
    window.addEventListener('auth-changed', reload)
    return () => window.removeEventListener('auth-changed', reload)
  }, [reload])
  return (
    <Panel title="Audit log">
      <p className="text-sm text-slate-600 pb-2">Entries cannot be edited or deleted through the app. Names are typed in by the user, not verified.</p>
      {!data ? <State error={error} /> : !data.length ? <State empty="Nothing recorded yet." /> : (
        <Table head={['Time', 'Who', 'Action', 'Target', 'Details']}>
          {data.map((r) => (
            <tr key={r.id}>
              <td className="whitespace-nowrap">{when(r.at)}</td>
              <td>{r.actor}</td>
              <td className="whitespace-nowrap">{words(r.action)}</td>
              <td>{r.target === 'dataset' ? 'Dataset' : <AccountLink id={r.target} />}</td>
              <td className="text-slate-600">{Object.entries(r.detail).map(([k, v]) => `${words(k)}: ${v}`).join(' · ')}</td>
            </tr>
          ))}
        </Table>
      )}
    </Panel>
  )
}
