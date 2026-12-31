import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import PmsOpsRulesModal from '@/components/PmsOpsRulesModal.vue'
import PurchasePanel from '@/components/PurchasePanel.vue'

describe('Audit fixes regressions', () => {
  it('PmsOpsRulesModal preserves unsaved draft when props.rules refreshes while open', async () => {
    const baseRules = {
      checkout_cutoff_hour: 14,
      exceptions: {
        overdue_checkout: { enabled: true, priority: 'urgent' },
        rush_room: { enabled: true, priority: 'urgent' },
        maintenance_room: { enabled: true, priority: 'normal' }
      },
      auto_tasks: {
        turnover_clean: { enabled: true, priority: 'normal', assignee_type: 'housekeeping' },
        pre_arrival_prep: { enabled: true, priority: 'normal', assignee_type: 'housekeeping' },
        rush_turnover: { enabled: true, priority: 'urgent', assignee_type: 'housekeeping' },
        overdue_followup: { enabled: true, priority: 'urgent', assignee_type: 'front_desk' },
        consumables_replenish: { enabled: true, priority: 'normal', assignee_type: 'purchasing' },
        maintenance_check: { enabled: true, priority: 'normal', assignee_type: 'engineering' }
      }
    }
    const wrapper = mount(PmsOpsRulesModal, {
      props: { open: true, rules: baseRules as any, revision: 'r1' },
      global: { stubs: { teleport: true } }
    })
    const select = wrapper.find('select')
    await select.setValue('16')
    await nextTick()

    // Background refresh sends a new object reference while modal stays open.
    await wrapper.setProps({
      rules: JSON.parse(JSON.stringify({ ...baseRules, checkout_cutoff_hour: 14 })) as any,
      revision: 'r2'
    })
    await nextTick()
    expect((wrapper.find('select').element as HTMLSelectElement).value).toBe('16')
  })

  it('PurchasePanel falls back to catalog labels for disabled consumables in closed orders', async () => {
    const view = {
      source_revision: 'r1',
      today: '2026-12-31',
      forecast: [],
      catalog: [{ item: 'water', label_zh: '矿泉水', unit: '瓶' }],
      purchases: [
        { id: 7, item: 'water', quantity: 100, received: 100, remaining: 0, eta: '2026-12-20', status: 'received', overdue: false }
      ]
    }
    const wrapper = mount(PurchasePanel, {
      props: { view: view as any, disabled: false },
      global: { stubs: { SupplyDialog: { template: '<div><slot /></div>' } } }
    })
    await wrapper.find('button').trigger('click')
    await nextTick()
    expect(wrapper.text()).toContain('矿泉水')
  })
})
