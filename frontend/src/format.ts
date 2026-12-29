import type { Band, Status } from './api'

export const bandStyle: Record<Band, { color: string; label: string }> = {
  high: { color: '#dc3c3d', label: 'High' },
  medium: { color: '#fbb315', label: 'Medium' },
  low: { color: '#9aa5b1', label: 'Low' },
  not_scored: { color: '#d5dae0', label: 'Not scored' },
}

export const statusLabel: Record<Status, string> = {
  new: 'New',
  under_review: 'Under review',
  confirmed_suspicious: 'Confirmed suspicious',
  cleared: 'Cleared',
}

export const inr = (n: number) => `₹${Math.round(n).toLocaleString('en-IN')}`

export const inrShort = (n: number) =>
  n >= 1e7 ? `₹${(n / 1e7).toFixed(2)} crore` : n >= 1e5 ? `₹${(n / 1e5).toFixed(1)} lakh` : inr(n)

export const when = (s: string) =>
  new Date(s).toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false })

export const words = (s: string) => {
  const t = s.replaceAll('_', ' ')
  return t.charAt(0).toUpperCase() + t.slice(1)
}

const regions = new Intl.DisplayNames(['en'], { type: 'region' })

export const countryName = (code: string) => {
  try {
    return regions.of(code)?.replace('United Arab Emirates', 'UAE').replace(/ \(.*\)/, '') ?? code
  } catch {
    return code
  }
}
