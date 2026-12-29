import cytoscape from 'cytoscape'
import { useEffect, useRef, useState } from 'react'
import type { Card, Edge, TrailNode } from './api'
import { bandStyle, countryName, inr } from './format'

type Props = { center: string; nodes: (Card | TrailNode)[]; edges: Edge[]; layout: 'around' | 'flow' | 'lanes' }

const CROSSING = '#6a4ce2'

/** One horizontal lane per country, India first, with hops running left to right. */
function lanePositions(nodes: (Card | TrailNode)[]) {
  const positions: Record<string, { x: number; y: number }> = {}
  const col = (n: Card | TrailNode) => ('column' in n ? n.column : 0)
  const countries = [...new Set(nodes.map((n) => n.country))].sort((a, b) => Number(b === 'IN') - Number(a === 'IN') || a.localeCompare(b))
  const columns = [...new Set(nodes.map(col))].sort((a, b) => a - b)
  const ROWS = 5 // taller stacks wrap into a second column
  const cells = new Map<string, (Card | TrailNode)[]>()
  for (const n of nodes) cells.set(`${n.country}|${col(n)}`, [...(cells.get(`${n.country}|${col(n)}`) ?? []), n])
  const start = new Map<number, number>()
  let x = 0
  for (const c of columns) {
    start.set(c, x)
    const most = Math.max(...countries.map((k) => cells.get(`${k}|${c}`)?.length ?? 0))
    x += 80 * Math.ceil(most / ROWS) + 40
  }
  let y = 0
  for (const k of countries) {
    let rows = 1
    for (const c of columns) {
      const cell = cells.get(`${k}|${c}`) ?? []
      rows = Math.max(rows, Math.min(ROWS, cell.length))
      cell.forEach((n, i) => {
        positions[n.account_id] = { x: start.get(c)! + Math.floor(i / ROWS) * 80, y: y + (i % ROWS) * 48 }
      })
    }
    y += rows * 48 + 58
  }
  return positions
}

export default function GraphView({ center, nodes, edges, layout }: Props) {
  const box = useRef<HTMLDivElement>(null)
  const [hover, setHover] = useState('')

  useEffect(() => {
    if (!box.current) return
    const country = new Map(nodes.map((n) => [n.account_id, n.country]))
    const lanes = layout === 'lanes'
    const positions = lanes ? lanePositions(nodes) : {}
    const cy = cytoscape({
      container: box.current,
      minZoom: 0.2,
      maxZoom: 3,
      elements: [
        ...(lanes ? [...new Set(country.values())] : []).map((c) => ({ data: { id: `lane-${c}`, label: countryName(c) }, classes: 'lane' })),
        ...nodes.map((n) => ({
          data: { ...(lanes ? { parent: `lane-${n.country}` } : {}), id: n.account_id, label: n.account_id, color: bandStyle[n.band].color, card: n },
          classes: `${n.account_id === center ? 'center' : ''} ${n.account_type === 'individual' ? '' : 'business'}`,
        })),
        ...edges.map((e) => ({
          data: { id: `${e.source}>${e.target}`, source: e.source, target: e.target, edge: e, width: 1 + Math.min(5, Math.log10(e.amount / 500 + 1) * 2) },
          classes: country.get(e.source) === country.get(e.target) ? '' : 'crossing',
        })),
      ],
      style: [
        {
          selector: 'node',
          style: {
            'background-color': 'data(color)',
            label: 'data(label)',
            'font-size': 9,
            color: '#334155',
            'text-valign': 'bottom',
            'text-margin-y': 3,
            width: 22,
            height: 22,
            'border-width': 1,
            'border-color': '#64748b',
          },
        },
        { selector: 'node.business', style: { shape: 'round-rectangle' } },
        { selector: 'node.center', style: { width: 34, height: 34, 'border-width': 4, 'border-color': '#1d4ed8', 'font-weight': 'bold' } },
        {
          selector: 'edge',
          style: {
            width: 'data(width)',
            'line-color': '#a8b3c0',
            'target-arrow-color': '#a8b3c0',
            'target-arrow-shape': 'triangle',
            'arrow-scale': 0.9,
            'curve-style': 'bezier',
          },
        },
        { selector: 'edge.crossing', style: { 'line-color': CROSSING, 'target-arrow-color': CROSSING, 'line-style': 'dashed' } },
        {
          selector: 'node.lane',
          style: {
            shape: 'round-rectangle',
            'background-color': '#ffffff',
            'border-color': '#cbd5e1',
            'text-valign': 'top',
            'text-halign': 'center',
            'text-margin-y': -4,
            'font-size': 15,
            'text-background-color': '#f8fafc',
            'text-background-opacity': 1,
            'z-index-compare': 'manual',
            'z-index': 1,
            'font-weight': 'bold',
            padding: '14px',
          },
        },
        { selector: '.hover', style: { 'line-color': '#1d4ed8', 'target-arrow-color': '#1d4ed8', 'border-color': '#1d4ed8' } },
      ],
      layout: lanes
        ? { name: 'preset', positions, padding: 15 }
        : layout === 'flow' && nodes.length <= 12
          ? {
              name: 'breadthfirst',
              directed: true,
              padding: 20,
              // left to right, so labels in a column do not overlap; bigger trails use the layout below
              transform: (_, p) => ({ x: p.y * 4, y: p.x * 0.8 }),
            }
          : { name: 'cose', animate: false, randomize: false, padding: 20, nodeRepulsion: () => 9000, idealEdgeLength: () => 70 },
    })
    cy.on('tap', 'node[card]', (e) => {
      window.location.hash = `#/account/${encodeURIComponent(e.target.id())}`
    })
    cy.on('mouseover', 'node[card]', (e) => {
      const c = e.target.data('card') as Card
      e.target.addClass('hover')
      setHover(`${c.account_id} · ${c.vpa} · ${c.score != null ? `score ${c.score}` : c.account_type}${c.country !== 'IN' ? ` · ${countryName(c.country)}` : ''}`)
    })
    cy.on('mouseover', 'edge', (e) => {
      const d = e.target.data('edge') as Edge
      e.target.addClass('hover')
      setHover(`${d.source} → ${d.target}${country.get(d.source) === country.get(d.target) ? '' : ` (${country.get(d.source)} → ${country.get(d.target)})`} · ${inr(d.amount)} in ${d.count} payment${d.count > 1 ? 's' : ''}`)
    })
    cy.on('mouseout', 'node[card], edge', (e) => {
      e.target.removeClass('hover')
      setHover('')
    })
    return () => cy.destroy()
  }, [center, nodes, edges, layout])

  return (
    <div>
      <div ref={box} role="img" aria-label={`Graph of ${nodes.length} accounts and ${edges.length} payment links`} className={`${layout === 'lanes' ? 'h-[32rem]' : 'h-96'} rounded border border-slate-200 bg-slate-50`} />
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 pt-2 text-xs text-slate-600">
        {(['high', 'medium', 'low', 'not_scored'] as const).map((b) => (
          <span key={b} className="inline-flex items-center gap-1">
            <span className={`size-2.5 ${b === 'not_scored' ? 'rounded-sm' : 'rounded-full'}`} style={{ background: bandStyle[b].color }} />
            {b === 'not_scored' ? 'Merchant or business' : bandStyle[b].label}
          </span>
        ))}
        {nodes.some((n) => n.country !== nodes[0].country) && (
          <span className="inline-flex items-center gap-1">
            <span className="w-5 border-t-2 border-dashed" style={{ borderColor: CROSSING }} />
            Crosses a border
          </span>
        )}
        <span className="ml-auto font-medium min-h-4">{hover || 'Click an account to open it'}</span>
      </div>
    </div>
  )
}
