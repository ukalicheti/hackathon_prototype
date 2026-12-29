import type { ReactNode } from 'react'
import type { Band, Card, Status } from './api'
import { bandStyle, statusLabel } from './format'

export function Panel({ title, action, children }: { title?: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="bg-white rounded-lg border border-slate-200 p-4 min-w-0">
      {(title || action) && (
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <h2 className="font-semibold text-slate-900">{title}</h2>
          {action}
        </div>
      )}
      {children}
    </section>
  )
}

export function BandBadge({ band, score }: { band: Band; score?: number | null }) {
  const s = bandStyle[band]
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap text-sm text-slate-800">
      <span aria-hidden className="size-2.5 rounded-full shrink-0" style={{ background: s.color }} />
      {score != null && <span className="font-semibold tabular-nums">{score.toFixed(0)}</span>}
      {s.label}
    </span>
  )
}

export function StatusBadge({ status }: { status: Status }) {
  return (
    <span className="rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-700 whitespace-nowrap">{statusLabel[status]}</span>
  )
}

export function AccountLink({ id }: { id: string }) {
  return (
    <a className="font-mono text-sm text-blue-700 hover:underline" href={`#/account/${encodeURIComponent(id)}`}>
      {id}
    </a>
  )
}

export function State({ error, empty }: { error?: string | null; empty?: string }) {
  if (error) return <p role="alert" className="text-sm text-red-700 py-4">{error}</p>
  return <p className="text-sm text-slate-500 py-4">{empty ?? 'Loading…'}</p>
}

export function Button({
  children,
  primary,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { primary?: boolean }) {
  const look = primary
    ? 'bg-blue-700 text-white border-blue-700 hover:bg-blue-800'
    : 'bg-white text-slate-700 border-slate-300 hover:bg-slate-50'
  return (
    <button
      type="button"
      {...props}
      className={`rounded-md border px-3 py-1.5 text-sm font-medium disabled:opacity-50 disabled:cursor-not-allowed ${look}`}
    >
      {children}
    </button>
  )
}

export const field = 'rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-sm w-full'

export function Pager({ total, offset, size, onChange }: { total: number; offset: number; size: number; onChange: (o: number) => void }) {
  if (total <= size) return null
  return (
    <div className="flex items-center justify-end gap-2 pt-3 text-sm text-slate-600">
      {offset + 1}–{Math.min(offset + size, total)} of {total}
      <Button disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - size))}>Previous</Button>
      <Button disabled={offset + size >= total} onClick={() => onChange(offset + size)}>Next</Button>
    </div>
  )
}

export function CardTable({ rows }: { rows: Card[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="text-left text-slate-500">
          <tr>
            {['Risk', 'Account', 'VPA', 'Bank', 'City', 'Main signal', 'Case'].map((h) => (
              <th key={h} className="py-2 pr-4 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.account_id} className="border-t border-slate-100 hover:bg-slate-50">
              <td className="py-2 pr-4"><BandBadge band={r.band} score={r.score} /></td>
              <td className="py-2 pr-4"><AccountLink id={r.account_id} /></td>
              <td className="py-2 pr-4 whitespace-nowrap">{r.vpa}</td>
              <td className="py-2 pr-4">{r.bank}</td>
              <td className="py-2 pr-4">{r.city}</td>
              <td className="py-2 pr-4">{r.top_factor ?? '–'}</td>
              <td className="py-2 pr-4"><StatusBadge status={r.status} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
