import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import InventoryPanel from '@/components/InventoryPanel.vue'
import SupplyWorkspace from '@/components/SupplyWorkspace.vue'
import ForecastValidation from '@/components/ForecastValidation.vue'
import PmsView from '@/views/PmsView.vue'
import { api, type ConsumableForecast, type ForecastValidation as Report, type PmsOverview } from '@/services/api'
import { stockSeries } from '@/services/supplyPreview'
import { __resetBotStateForTests } from '@/composables/useBotState'

enableAutoUnmount(afterEach)
// PmsView opens the shared dashboard feed. A reconnect from a previous
// mount must not issue background reads during a purchase preview test.
beforeEach(() => vi.stubGlobal('WebSocket', undefined))
afterEach(() => {
  __resetBotStateForTests()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const dates = ['2026-12-29', '2026-12-30', '2026-12-31']
const water: ConsumableForecast = {
  item: 'water', label_zh: '饮用水', unit: '瓶', revision: 12, daily_bias: 0, stock: 20, safety: 20,
  day1_demand: 216, daily_demand: [216, 217, 187], base_demand: [216, 217, 187], demand_3d: 620,
  manual_base: [100, 99, 95], ewma_enabled: true, projected_daily_stock: [-196, -413, 20],
  shortage_date: dates[0], stockout_date: dates[0], status: 'shortage', replenish_qty: 433,
  recommended_order_qty: 433, incoming_daily: [0, 0, 620], incoming_qty: 620, in_transit_qty: 620,
  replenishment_task_id: 34, advance_plan: {
    order_qty: 0, advance_qty: 433, incoming_daily: [216, 217, 187], projected_daily_stock: [20, 20, 20],
    moves: [{ from_date: dates[2], to_date: dates[0], quantity: 216 },
      { from_date: dates[2], to_date: dates[1], quantity: 217 }]
  }
}
const paper: ConsumableForecast = {
  item: 'paper', label_zh: '纸巾', unit: '盒', revision: 0, daily_bias: 0, stock: 40, safety: 4,
  day1_demand: 1, daily_demand: [1, 2, 3], base_demand: [1, 2, 3], demand_3d: 6, manual_base: [1, 1, 1],
  shortage_date: null, status: 'ok', replenish_qty: 0, ewma_enabled: true
}
function overview(): PmsOverview {
  return {
    source_revision: 'rev1', business_date: dates[0], horizon_days: 3, task_horizon_days: 3,
    forecast: [paper, water], validation_supported: true, validation_example: true, inventory_history_supported: true,
    stats: { label: '全店演示', total_rooms: 225 }, inventory_moves: [], tasks: [], rooms: [], bookings: [],
    purchases: [{ id: 9, item: 'water', quantity: 620, received: 0, remaining: 620, eta: dates[2], status: 'open', revision: 1 }],
    plan: dates.map(date => ({ date, turnovers: 1, stayovers: 1 }))
  } as PmsOverview
}
const panel = (initialItem = '') => mount(InventoryPanel, { props: { view: overview(), disabled: false, initialItem } })
const validation = (allowExample = true) => mount(ForecastValidation, {
  props: { row: water, revision: 'rev1', today: dates[0], allowExample }
})
function report(changes: Partial<Report> = {}): Report {
  return {
    item: 'water', source_revision: 'rev1', example: false, days: 30, start: '2026-11-29', end: '2026-12-28',
    matched_days: 0, baseline: { mae: null, wape: null }, calibrated: { mae: null, wape: null },
    all_baseline: { days: 0, mae: null, wape: null }, daily: [], ...changes
  }
}
const findButton = (wrapper: ReturnType<typeof panel> | ReturnType<typeof validation>, label: string) =>
  wrapper.findAll('button').find(b => b.text() === label)!

describe('每日模拟账本', () => {
  const data = (horizon = 3): PmsOverview => ({
    ...overview(), source_revision: 'sim-day1', horizon_days: horizon, validation_example: false,
    simulation: { days: 90, start: '2026-09-30', end: '2026-12-28', occupied: 167 },
    forecast: [{ ...water, stock: 48, replenishment_task_id: undefined }], purchases_supported: false,
    staff_tasks_supported: false, stats: { ...overview().stats, label: '每日模拟', read_only: true }
  })
  const mockHistory = () => vi.spyOn(api, 'getSimulationHistory').mockImplementation(async (item, days, source) => ({
    item, days, simulation: true, source_revision: source, revision: 12,
    daily: [27, 28].map(n => ({ day: `2026-12-${n}`, stock: 48, safety: 20, received: 0,
      turnover: 3, issued: 5, adjustment: 0, occupied: 140 + n, moves: 2 }))
  }))
  it('直达模拟的 90 天库存和验证，切回账本后恢复登记操作', async () => {
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/pms', component: PmsView }] })
    await router.push('/pms?tab=forecast&simulation=1&item=water&analysis=history&days=90')
    vi.spyOn(api, 'getPmsOverview').mockResolvedValue({ ...overview(), simulation_supported: true })
    const sim = vi.spyOn(api, 'getSupplySimulation').mockImplementation(async days => data(days))
    const history = mockHistory()
    const validate = vi.spyOn(api, 'getSimulationValidation').mockImplementation(async (_, days) =>
      report({ days, source_revision: 'sim-day1', simulation: true }))
    const original = vi.spyOn(api, 'getForecastValidation').mockResolvedValue(report())
    const ui = mount(PmsView, { global: { plugins: [router] } })
    await flushPromises()
    expect(history).toHaveBeenCalledWith('water', 90, 'sim-day1')
    expect(ui.get('[role="note"]').text()).toContain('不影响当前账本')
    expect(ui.get('[data-testid="inventory-history"]').text()).toContain('167.5 间')
    expect(ui.find('[data-testid="order-water"]').exists()).toBe(false)
    expect(ui.find('[data-testid="ewma-water"]').exists()).toBe(false)
    await ui.get('[data-testid="view-trend"]').trigger('click')
    expect(ui.get('[data-testid="supply-advice"]').find('button').exists()).toBe(false)
    await ui.get('[data-testid="horizon-5"]').trigger('click')
    await flushPromises()
    expect(sim).toHaveBeenLastCalledWith(5)
    await ui.get('[data-testid="view-validation"]').trigger('click')
    await flushPromises()
    expect(validate).toHaveBeenCalledWith('water', 90, 'sim-day1')
    expect(original).not.toHaveBeenCalled()
    expect(ui.get('[data-testid="validation-empty"]').text()).toContain('翻房扣减单独记录')
    await ui.get('[aria-label="耗材数据来源"] button').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.simulation).toBeUndefined()
    expect(original).toHaveBeenCalledWith('water', 30, false, 'rev1')
    expect(ui.find('[data-testid="order-water"]').exists()).toBe(true)
  })

  it('仅在支持的环境显示入口，页面刷新和旧请求都不能把模拟库存写回当前账本', async () => {
    let resolve!: (value: PmsOverview) => void
    const sim = vi.spyOn(api, 'getSupplySimulation').mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const edit = vi.spyOn(api, 'changeInventory')
    const ui = mount(SupplyWorkspace, { props: { view: overview(), disabled: false, initialItem: 'water' } })
    expect(ui.find('[data-testid="daily-simulation"]').exists()).toBe(false)
    expect(sim).not.toHaveBeenCalled()
    await ui.setProps({ view: { ...overview(), simulation_supported: true } })
    await ui.get('[data-testid="supply-more-menu"]').trigger('click')
    await ui.get('[data-testid="daily-simulation"]').trigger('click')
    expect(ui.text()).toContain('正在准备每日模拟数据')
    await ui.setProps({ view: overview() })
    resolve(data())
    await flushPromises()
    expect(ui.text()).not.toContain('导出 90 天模拟数据')
    expect(edit).not.toHaveBeenCalled()
    expect(ui.find('[data-testid="order-water"]').exists()).toBe(true)
  })

  it('模拟概览出错后可以重试，拒绝用业务账本数据画模拟图', async () => {
    vi.spyOn(api, 'getSupplySimulation').mockResolvedValueOnce(overview()).mockResolvedValue(data())
    const history = mockHistory()
    const ui = mount(SupplyWorkspace, {
      props: { view: { ...overview(), simulation_supported: true }, disabled: false, initialItem: 'water' }
    })
    await ui.get('[data-testid="supply-more-menu"]').trigger('click')
    await ui.get('[data-testid="daily-simulation"]').trigger('click')
    await flushPromises()
    expect(ui.get('[role="alert"]').text()).toContain('模拟日期或周期已变化')
    expect(history).not.toHaveBeenCalled()
    await ui.get('[role="alert"] button').trigger('click')
    await flushPromises()
    expect(history).toHaveBeenCalledWith('water', 30, 'sim-day1')
    expect(ui.get('[data-testid="inventory-history"]').text()).toContain('昨日结存')
  })
})

describe('库存分析与补货决策', () => {
  it('通过路由直达指定耗材的试算周期以及预测验证页', async () => {
    const emptyRouter = createRouter({ history: createMemoryHistory(), routes: [{ path: '/pms', component: PmsView }] })
    await emptyRouter.push('/pms?tab=forecast')
    const load = vi.spyOn(api, 'getPmsOverview').mockResolvedValue({ ...overview(), horizon_days: 7 })
    const validate = vi.spyOn(api, 'getForecastValidation').mockResolvedValue(report())
    const emptyUi = mount(PmsView, { global: { plugins: [emptyRouter] } })
    await flushPromises()
    expect(emptyUi.find('[data-testid="supply-detail-drawer"]').exists()).toBe(false)
    emptyUi.unmount()

    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/pms', component: PmsView }] })
    await router.push('/pms?tab=forecast&item=paper&horizon=7')
    const ui = mount(PmsView, { global: { plugins: [router] } })
    await flushPromises()
    expect(load).toHaveBeenLastCalledWith(7)
    expect(ui.get('[data-testid="pms-tab-forecast"]').attributes('aria-selected')).toBe('true')
    expect(ui.find('[data-testid="supply-detail-drawer"]').exists()).toBe(true)
    expect(ui.get('figure').text()).toContain('单位 · 盒')
    await router.push('/pms?tab=forecast&item=water&analysis=validation')
    await flushPromises()
    expect(validate).toHaveBeenLastCalledWith('water', 30, false, 'rev1')
    expect(ui.find('[data-testid="forecast-validation"]').exists()).toBe(true)
  })
  it('保留负净库存、恢复日及两种方案，同时避免对在途重复下单', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const ui = panel()
    await ui.get('[data-testid="inspect-water"]').trigger('click')
    expect(stockSeries({ ...water, projected_daily_stock: undefined })).toEqual([-196, -413, 20])
    expect(ui.get('[data-testid="supply-advice"]').text()).toContain('无需加购')
    expect(ui.get('[data-testid="advance-plan"]').text()).toContain('12/31 → 12/30 到货 217 瓶')
    expect(ui.get('[role="img"]').attributes('aria-label')).toContain('日末净库存 -413')
    await findButton(ui, '保持原到货日').trigger('click')
    expect(ui.get('[data-testid="supply-advice"]').text()).toContain('3 日建议采购')
    expect(ui.get('figure').text()).toContain('今日补货后')
    await ui.get('[data-testid="simulate-order"]').setValue(false)
    expect(ui.get('figure').text()).not.toContain('今日补货后')
    await ui.get('[data-testid="show-daily"]').trigger('click')
    expect(ui.get('[data-testid="daily-balances"]').text()).toContain('-413')
    await findButton(ui, '协调提前到货').trigger('click')
    await findButton(ui, '核对在途 620 瓶').trigger('click')
    expect(ui.get('dialog').text()).toContain('建议提前 216 瓶')
    await ui.get('dialog').trigger('cancel')
    expect(ui.find('dialog').exists()).toBe(false)
    await ui.get('[data-testid="order-water"]').trigger('click')
    await flushPromises()
    expect((ui.get('[data-testid="purchase-quantity"]').element as HTMLInputElement).value).toBe('')
    expect(ui.get('dialog').text()).toContain('避免重复采购')
    expect(fetch).not.toHaveBeenCalled()
  })

  it('从总览选中物料，切换周期保留选择，并显示工单使用的周期', async () => {
    const ui = panel('paper')
    expect(ui.get('figure').text()).toContain('单位 · 盒')
    await ui.get('[data-testid="horizon-7"]').trigger('click')
    expect(ui.emitted('horizonChange')).toEqual([[7]])
    await ui.setProps({ view: { ...overview(), horizon_days: 7 } })
    expect((ui.get('[data-testid="supply-item"]').element as HTMLSelectElement).value).toBe('paper')
    expect(ui.text()).toContain('工单按 3 天执行')
    await ui.get('[aria-label="分析饮用水"]').trigger('click')
    expect(ui.get('figure').text()).toContain('单位 · 瓶')
    await findButton(ui, '补货单 #34').trigger('click')
    expect(ui.emitted('openTasks')).toEqual([['饮用水', 34]])
    await ui.setProps({ view: { ...overview(), forecast: [paper] } })
    expect(ui.get('figure').text()).toContain('单位 · 盒')
  })

  it('风险筛选可叠加名称和编码搜索，空结果可一键还原', async () => {
    const ui = panel()
    await ui.get('[data-testid="scope-stockout"]').trigger('click')
    expect(ui.find('[data-testid="inventory-paper"]').exists()).toBe(false)
    await ui.get('[data-testid="scope-incoming"]').trigger('click')
    expect(ui.get('[data-testid="inventory-water"]').text()).toContain('可提前 433')
    await ui.get('[type="search"]').setValue('纸巾')
    expect(ui.text()).toContain('没有符合条件的耗材')
    await findButton(ui, '清除筛选').trigger('click')
    await ui.get('[type="search"]').setValue(' PAPER ')
    expect(ui.find('[data-testid="inventory-water"]').exists()).toBe(false)
    expect(ui.get('[data-testid="inventory-paper"]').text()).toContain('充足')
  })

  it('已有采购改期只做预览，确认后才写入原单并携带版本', async () => {
    const update = vi.spyOn(api, 'updatePurchase').mockResolvedValue({ ok: true } as never)
    const ui = panel()
    await ui.get('[data-testid="inspect-water"]').trigger('click')
    await findButton(ui, '核对在途 620 瓶').trigger('click')
    await findButton(ui, '改期').trigger('click')
    await ui.get('[data-testid="purchase-eta"]').setValue(dates[0])
    expect(ui.get('[data-testid="purchase-editor"]').text()).toContain('仍建议采购 0 瓶')
    expect(update).not.toHaveBeenCalled()
    await ui.get('[data-testid="purchase-editor"]').trigger('submit')
    await flushPromises()
    expect(update).toHaveBeenCalledWith(9, { operation: 'reschedule', revision: 1, eta: dates[0] }, 'rev1')
    expect(ui.find('dialog').exists()).toBe(false)
    expect(ui.emitted('changed')).toHaveLength(1)
  })

  it('回顾历史按完整流水分类，未建账日期不显示为零库存', async () => {
    const request = vi.spyOn(api, 'getInventoryHistory').mockImplementation(async (item, days, source) => {
      const blank = { received: 0, issued: 0, turnover: 0, adjustment: 0, moves: 0 }
      return {
        item, revision: 12, source_revision: source, days, daily: [
          { ...blank, day: '2026-12-27', stock: null, safety: null },
          { ...blank, day: '2026-12-28', stock: 18, safety: 20, issued: 2, moves: 1 },
          { ...blank, day: dates[0], stock: 20, safety: 20, received: 7, turnover: 4, adjustment: -1, moves: 3 }
        ]
      }
    })
    const ui = panel()
    await ui.get('[data-testid="inspect-water"]').trigger('click')
    await ui.get('[data-testid="view-history"]').trigger('click')
    await flushPromises()
    expect(request).toHaveBeenCalledWith('water', 14, 'rev1')
    expect(ui.get('[data-testid="inventory-history"]').text()).toContain('低于安全量 1 天')
    await findButton(ui, '每日流水（4 笔）').trigger('click')
    const table = ui.get('[data-testid="inventory-history"] table')
    expect(table.text()).toContain('12-28')
    expect(table.text()).not.toContain('12-27')
    await findButton(ui, '近 30 天').trigger('click')
    await flushPromises()
    expect(request).toHaveBeenLastCalledWith('water', 30, 'rev1')
  })
})

describe('预测验证', () => {
  it('账本无样本不显示虚假精度，模拟回测独立标识，支持变更窗口与逐日核对', async () => {
    const request = vi.spyOn(api, 'getForecastValidation').mockImplementation(async (_, days, example) =>
      example ? report({ days, example, matched_days: 1, baseline: { mae: 2, wape: 20 }, calibrated: { mae: 3, wape: 30 },
        daily: [{ day: '2026-12-28', baseline: 8, calibrated: 7, issued: 10, status: 'ready' }] }) : report({ days }))
    const ui = panel()
    await ui.get('[data-testid="inspect-water"]').trigger('click')
    await ui.get('[data-testid="view-validation"]').trigger('click')
    await flushPromises()
    expect(request).toHaveBeenCalledWith('water', 30, false, 'rev1')
    expect(ui.get('[data-testid="validation-empty"]').text()).toContain('暂无可比')
    expect(ui.get('[data-testid="forecast-validation"]').text()).not.toContain('0.00%')
    await ui.get('[data-testid="example-replay"]').trigger('click')
    await findButton(ui, '近 7 天').trigger('click')
    await flushPromises()
    expect(request).toHaveBeenLastCalledWith('water', 7, true, 'rev1')
    expect(ui.text()).toContain('合成数据')
    expect(ui.text()).toContain('误差增加 10 个百分点')
    await findButton(ui, '对账明细').trigger('click')
    expect(ui.get('[data-testid="validation-detail"]').text()).toContain('模拟领用')
    await findButton(ui, '当前账本').trigger('click')
    await flushPromises()
    expect(ui.text()).not.toContain('合成数据')
    expect(ui.find('[data-testid="validation-detail"]').exists()).toBe(false)
  })

  it('只有定额时独立展示冷启动误差，非模拟模式不显示模拟入口', async () => {
    vi.spyOn(api, 'getForecastValidation').mockResolvedValue(report({
      all_baseline: { days: 1, mae: 2, wape: 25 },
      daily: [{ day: '2026-12-28', baseline: 10, calibrated: null, issued: 8, status: 'warming' }]
    }))
    const ui = validation(false)
    await flushPromises()
    expect(ui.text()).toContain('仅原始定额')
    expect(ui.text()).toContain('25.00%')
    expect(ui.get('figure').text()).not.toContain('EWMA 校准')
    expect(ui.text()).not.toContain('模拟回测')
    expect(ui.text()).not.toContain('个百分点')
  })

  it('旧品种的慢响应不可覆盖新选择，来源版本不符时提示重试', async () => {
    let resolve!: (r: Report) => void
    const request = vi.spyOn(api, 'getForecastValidation')
      .mockImplementationOnce(() => new Promise<Report>(done => { resolve = done }))
      .mockResolvedValueOnce(report({ item: 'paper', source_revision: 'stale' }))
      .mockRejectedValueOnce(new Error('服务忙'))
      .mockResolvedValueOnce(report({ item: 'paper' }))
    const ui = validation()
    await ui.setProps({ row: paper })
    await flushPromises()
    expect(ui.get('[role="alert"]').text()).toContain('账本或统计范围已更新')
    resolve(report())
    await flushPromises()
    expect(ui.find('[role="alert"]').exists()).toBe(true)
    await findButton(ui, '重试').trigger('click')
    await flushPromises()
    expect(ui.get('[role="alert"]').text()).toContain('服务忙')
    await findButton(ui, '重试').trigger('click')
    await flushPromises()
    expect(request).toHaveBeenLastCalledWith('paper', 30, false, 'rev1')
    expect(ui.find('[role="alert"]').exists()).toBe(false)
  })
})
