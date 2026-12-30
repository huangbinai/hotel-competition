import type { FloorCheckStep, FloorPolicy, FloorRecord, FloorScenario } from '@/services/api'

export const policyLabels: Record<FloorPolicy, string> = {
  allow: '可通行', guide: '仅指引', no_stop: '禁止停留', authorized: '可模拟通行', deny: '禁止通行'
}

export const scenarioLabels: Record<FloorScenario | 'manual', string> = {
  guest_floor: '客房层拦截',
  staff_authorized: '员工区通行',
  guest_stop: '客房层临停',
  door_denied: '门禁拒绝',
  unknown_stop: '到站未知',
  door_timeout: '门禁超时',
  unauthorized: '未获许可',
  lift_timeout: '呼梯超时',
  manual: '自定义核验'
}

export const decisions = {
  allowed: { label: '模拟通过', color: 'bg-nanhu-mist text-nanhu-jade' },
  blocked: { label: '已拦截', color: 'bg-nanhu-cinnabar-wash text-nanhu-cinnabar' },
  guide: { label: '仅指引', color: 'bg-amber-50 text-nanhu-gold-dark' },
  handoff: { label: '已中止', color: 'bg-amber-50 text-nanhu-gold-dark' }
}

export const stageLabels: Record<FloorCheckStep['stage'], string> = {
  policy: '楼层策略', access: '通行许可', lift: '呼梯应答', board: '进入轿厢', arrival: '到站核验', door: '门禁应答'
}
export const stepLabels: Record<FloorCheckStep['status'], string> = {
  passed: '通过', blocked: '拦截', timeout: '超时', skipped: '跳过', info: '仅指引'
}

function validSteps(record: FloorRecord) {
  const { steps } = record
  if (record.decision === 'allowed' && (!record.authorized ||
      !(record.scenario === 'manual' && record.policy === 'allow' && record.floor === '1F' ||
        record.scenario === 'staff_authorized' && record.role === 'staff' &&
        record.policy === 'authorized' && record.floor === null))) return false
  // Older records predate device replies. Never invent a trace for them.
  if (steps === undefined) return ['manual', 'guest_floor', 'staff_authorized', 'unauthorized', 'lift_timeout'].includes(record.scenario)
  if (!Array.isArray(steps) || steps[0]?.stage !== 'policy' || !steps.every(s =>
    s && Object.hasOwn(stageLabels, s.stage) && Object.hasOwn(stepLabels, s.status) &&
    typeof s.detail === 'string' && s.detail.trim().length > 0)) return false
  if (record.decision === 'allowed') {
    if (!steps.every(s => s.status === 'passed')) return false
    return steps.map(s => s.stage).join() === (record.policy === 'allow' ? 'policy' : 'policy,access,lift,board,arrival,door')
  }
  const expected = ({ blocked: 'blocked', handoff: 'timeout', guide: 'info' } as const)[record.decision]
  return steps.some(s => s.status === expected)
}

export function validRecord(record: FloorRecord) {
  return record?.simulated === true && record.hardware_commands === 0 && Number.isInteger(record.id)
    && typeof record.ts === 'string' && typeof record.authorized === 'boolean'
    && (record.role === 'staff' || record.role === 'guest') && typeof record.zone === 'string'
    && (record.floor === null || typeof record.floor === 'string') && typeof record.reason === 'string' && !!record.reason
    && Object.hasOwn(scenarioLabels, record.scenario) && Object.hasOwn(decisions, record.decision)
    && Object.hasOwn(policyLabels, record.policy) && validSteps(record)
}
