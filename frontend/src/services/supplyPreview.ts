import type { ConsumableForecast } from './api'

export function stockSeries(f: ConsumableForecast) {
  if (f.projected_daily_stock?.length === f.daily_demand?.length && f.projected_daily_stock) {
    return f.projected_daily_stock
  }
  let balance = f.stock
  return (f.daily_demand ?? []).map((qty, i) => {
    balance += (f.incoming_daily?.[i] ?? 0) - qty
    return balance
  })
}

export function orderQty(f: ConsumableForecast) {
  return f.recommended_order_qty ?? f.replenish_qty
}

// Keep the earliest gap even if a later delivery restores the closing balance.
export function projectSupply(f: ConsumableForecast, daily: number[], incoming: number[], stock: number,
  safety = f.safety, par = f.par_level ?? 0, reorder = f.reorder_point ?? 0) {
  let balance = stock
  let needed = 0
  let firstGap = -1
  daily.forEach((qty, i) => {
    balance += (incoming[i] ?? 0) - qty
    if (balance < safety && firstGap < 0) firstGap = i
    needed = Math.max(needed, safety - balance)
  })
  const available = stock + incoming.reduce((sum, n) => sum + n, 0)
  const reorderGap = reorder > 0 ? Math.max(0, reorder + 1 - available) : 0
  const recommended = needed || reorderGap ? Math.max(needed, par - available, reorderGap) : 0
  return { stock, demand: daily.reduce((sum, n) => sum + n, 0), needed, recommended, firstGap }
}

export function remainingDemand(f: ConsumableForecast, bias: number, useEwma: boolean, issue: number) {
  if (!f.base_demand?.length) return f.daily_demand?.length ? f.daily_demand : [f.demand_horizon ?? f.demand_3d]
  const pending = f.pending_issue ?? 0
  const settled = Math.min(pending, issue)
  return f.base_demand.map((base, i) => {
    const delta = useEwma ? (f.ewma_suggested?.[i] ?? 0) : 0
    if (i > 0) return Math.max(0, base + bias + delta)
    const issued = (f.issued_today ?? 0) + issue - settled
    const covered = Math.min(issued, (f.manual_base?.[0] ?? 0) + delta)
    return Math.max(0, base - pending + bias + delta - covered) + pending - settled
  })
}
