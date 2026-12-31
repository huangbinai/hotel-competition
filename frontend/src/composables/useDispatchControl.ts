import { computed, reactive, ref, shallowRef, watch, type Ref } from 'vue'
import { beginRobotCommand, useBotState } from '@/composables/useBotState'
import { formatPoiName } from '@/data/hotelCatalog'
import { api, formatApiError, mapSelection, type ActionResponse, type DiningVenue, type MapWaypoint, type MapWorkspace } from '@/services/api'

export interface Destination {
  id: string
  name: string
  floor: string
  stop: string
  note: string
  colocatedWith?: string
  dining?: boolean
  number?: number | null
  aliases?: string[]
  waypoint?: MapWaypoint
  blocked?: string
}

export function useDispatchControl(dining: Ref<DiningVenue[]>, workspace: Ref<MapWorkspace | null> = ref(null), mapBlock: Ref<string> = ref('')) {
  const {
    activeTask,
    snapshot,
    estopActive,
    motionPaused,
    motionBlock,
    motionKnown,
    motionRevision,
    canReleaseLock,
    sendingMotion,
    sendingBrake,
    voiceRemaining,
    invalidateMotion,
    refreshNavigation,
    showToast
  } = useBotState()

  const dispatchingId = ref<string | null>(null)
  const cancelling = ref(false)
  const changingGuide = ref<'resume' | 'stop' | null>(null)
  const togglingPause = ref(false)
  const activePoiId = computed(() => activeTask.value?.kind === 'nav'
    ? String(activeTask.value?.poi_id || activeTask.value?.target_poi || '') : '')
  const navPhase = computed(() => activeTask.value?.kind === 'nav' ? activeTask.value?.phase || '' : '')
  const waitingGuest = computed(() => navPhase.value === 'WAITING_GUEST')
  const stopPending = computed(() => ['GUEST_STOPPING', 'STOP_UNCONFIRMED'].includes(navPhase.value))
  const returning = computed(() => activeTask.value?.paused_returning ||
    ['RETURNING_ORIGIN', 'RETURN_PAUSED'].includes(navPhase.value))
  const activeDestinationId = computed(() => {
    const task = activeTask.value
    if (returning.value) return 'welcome_origin'
    if (task?.custom_label && task.waypoint_id) {
      return task.map_id && task.map_id === workspace.value?.map_id ? task.waypoint_id : ''
    }
    return task?.dining_id || activePoiId.value
  })
  const canMove = computed(() => !motionBlock.value && !togglingPause.value)
  const autoReturn = ref(false)
  const showReturn = computed(() => !returning.value && !stopPending.value && activePoiId.value !== 'welcome_origin')
  const canReturn = computed(() => canMove.value && !mapBlock.value && workspace.value?.welcome_origin_available !== false &&
    !!activeTask.value?.owner_id && navPhase.value === 'NAVIGATING' && showReturn.value)
  watch(() => workspace.value?.welcome_origin_available, available => {
    if (available === false) autoReturn.value = false
  })
  const guideControl = computed(() => ['STARTING', 'NAVIGATING', 'RETURNING_ORIGIN', 'RETURN_PAUSED', 'WAITING_GUEST',
    'STOP_UNCONFIRMED', 'GUEST_RESUMING', 'ARRIVED', 'SPEAKING_ARRIVAL', 'DWELLING', 'WAITING_CONVERSATION'].includes(navPhase.value))
  const voiceWaitExpired = computed(() => activeTask.value?.resume_authority === 'expired' ||
    (activeTask.value?.resume_authority === 'voice' && !voiceRemaining.value))
  const canChangeGuide = computed(() => waitingGuest.value
    ? canMove.value && !mapBlock.value && !!activeTask.value?.hold_id && !activeTask.value.ending_route && !voiceWaitExpired.value
    : !sendingBrake.value && !!activeTask.value?.owner_id && guideControl.value)
  // A stopped route stays reserved until the operator confirms a specific replacement.
  const choosingRoute = ref(false)
  const reroute = shallowRef<{
    name: string; stop: string; revision: string; returnAfterArrival?: boolean; submit: () => Promise<void>
  } | null>(null)
  const canChooseRoute = computed(() => waitingGuest.value && !!activeTask.value?.owner_id &&
    canChangeGuide.value && !mapBlock.value)
  const canDispatch = computed(() => canMove.value && !mapBlock.value &&
    (!activeTask.value || (choosingRoute.value && canChooseRoute.value)))
  function leaveReroute() {
    choosingRoute.value = false
    reroute.value = null
  }
  watch([() => activeTask.value?.owner_id, () => activeTask.value?.hold_id, navPhase,
    () => workspace.value?.map_id, () => workspace.value?.map_revision, motionPaused, estopActive,
    () => snapshot.privacy_session_id, () => activeTask.value?.ending_route, voiceWaitExpired], leaveReroute)
  // Preserve the destination while staff read it. A rotated one-use token
  // requires an explicit new review followed by a separate confirmation.
  const rerouteExpired = computed(() => !!reroute.value && reroute.value.revision !== snapshot.motion_revision)
  function reviewReroute() {
    if (!reroute.value || !rerouteExpired.value || !choosingRoute.value || !canDispatch.value) return
    reroute.value = { ...reroute.value, revision: motionRevision.value }
  }
  function chooseRoute() {
    if (canChooseRoute.value) choosingRoute.value = true
  }
  async function confirmReroute() {
    const plan = reroute.value
    if (!plan || !canDispatch.value || !choosingRoute.value || plan.revision !== motionRevision.value) {
      showToast('任务或安全状态已变化，请重新核对路线', 'warn')
      return
    }
    reroute.value = null
    await plan.submit()
    leaveReroute()
  }
  const waitDestination = computed(() => {
    if (returning.value) return formatPoiName('welcome_origin')
    if (activeTask.value?.custom_label) return String(activeTask.value.custom_label)
    const venue = dining.value.find(v => v.key === activeDestinationId.value)
    const name = activeTask.value?.dining_name || venue?.name
    return name ? `${formatPoiName('elevator')}（${name}指引）` : activePoiId.value ? formatPoiName(activePoiId.value) : '目的地待核实'
  })
  const authorityLabel = computed(() => {
    if (!motionKnown.value) return '续带权限待核实'
    const task = activeTask.value
    if (task?.resume_authority === 'staff_takeover') return '已由工作人员接管，仅可通过看板继续'
    if (task?.resume_authority === 'dashboard' || task?.pause_reason === 'dashboard') return '本次由看板暂停，仅可通过看板继续'
    if (voiceWaitExpired.value) return '语音续带已过期，正在核实原地结束状态，不会自动返航'
    if (task?.resume_authority === 'voice') return `原会话语音续带剩余 ${voiceRemaining.value} 秒，超时原地结束，不返航`
    return '续带权限待核实'
  })
  const guideLabel = computed(() => {
    if (waitingGuest.value) return activeTask.value?.paused_returning ? '继续返航' : '继续带路'
    if (navPhase.value === 'STOP_UNCONFIRMED') return '重试停车'
    return returning.value ? '暂停返航' : '暂停带路'
  })
  async function toggleMotionPauseLocal() {
    if (togglingPause.value || (motionPaused.value && (!canReleaseLock.value || estopActive.value))) return
    togglingPause.value = true
    const next = !motionPaused.value
    const current = beginRobotCommand()
    try {
      const res = await api.setMotionPause(next, next ? '大堂带路页手动暂停移动' : '', motionRevision.value)
      if (!current()) return
      if (!res.ok) throw new Error(res.detail || '移动锁状态待核实')
      showToast(next ? '已开启全局暂停，请现场核实停稳' : '已解除全局暂停，不会自动恢复带路', next ? 'warn' : 'info')
    } catch (err) {
      if (current()) showToast(formatApiError(err), 'error')
    } finally {
      invalidateMotion()
      await refreshNavigation()
      togglingPause.value = false
    }
  }

  // Keep stop available during a slow dispatch/resume. The backend also consumes
  // the page revision, including when the reply is lost or another tab races us.
  async function runCommand(brake: boolean, send: (revision: string) => Promise<ActionResponse>,
    describe: (result: ActionResponse) => string) {
    const busy = brake ? sendingBrake : sendingMotion
    if (busy.value || (!brake && !canMove.value)) return
    busy.value = true
    const current = beginRobotCommand()
    const revision = motionRevision.value
    try {
      const res = await send(revision)
      if (!current()) return
      if (res.stop_unconfirmed) showToast('停车未确认，请立即现场核实，必要时使用硬件急停', 'error')
      else if (res.phase === 'GUEST_STOPPING') showToast('正在确认停车，请保持距离，等待停稳回执', 'warn')
      else if (res.return_error) showToast(`${res.stopped ? '原路线已停稳，' : ''}返航未获确认。${res.detail || res.return_error}`, 'warn')
      else if (res.ok) showToast(describe(res), 'info')
      else {
        const notes: Record<string, string> = {
          preflight: '安全预检未通过，未发车，原路线已保留',
          rejected: '底盘未接受请求，原路线已保留',
          taken_over: '回执未确认，已停车并由工作人员接管',
          unconfirmed: '停车未确认，请立即现场核实，必要时使用硬件急停',
          changed: '原任务已变更，请核对当前任务',
          ended: '原路线已结束，需要重新发起带路'
        }
        showToast([notes[res.resume_stage || ''], res.detail || res.error].filter(Boolean).join('。') || '未获确认，请现场核实',
          res.stop_unconfirmed ? 'error' : 'warn')
      }
    } catch (err) {
      if (current()) showToast(`操作未确认，请现场核实。${formatApiError(err)}`, 'error')
    } finally {
      invalidateMotion()
      await refreshNavigation()
      busy.value = false
    }
  }

  async function dispatch(destination: Destination, confirmed = false) {
    if (!canDispatch.value || dispatchingId.value || destination.blocked) return
    if (destination.waypoint) {
      const wp = destination.waypoint
      return dispatchPose(wp.x, wp.y, wp.yaw, wp.name, wp.id)
    }
    if (choosingRoute.value && !confirmed) {
      reroute.value = { name: destination.name, stop: destination.stop, revision: motionRevision.value,
        submit: () => dispatch(destination, true) }
      return
    }
    dispatchingId.value = destination.id
    try {
      const send = destination.dining ? api.gotoDining : api.gotoPoi
      const route = { ...(workspace.value ? mapSelection(workspace.value) : {}),
        hold_id: confirmed ? activeTask.value?.hold_id || undefined : undefined }
      await runCommand(false, revision => send(destination.id, revision, 'zh', route), () => destination.dining
        ? `已派发「${destination.name}」带路，机器人将停在一楼电梯通道口`
        : `已派发「${destination.name}」带路，停靠在 ${destination.stop}`)
    } finally {
      dispatchingId.value = null
    }
  }

  async function dispatchPose(x: number, y: number, yaw: number, label = '', waypointId = '', confirmed = false,
                              returnAfterArrival = autoReturn.value) {
    const ws = workspace.value
    if (!ws || !canDispatch.value || dispatchingId.value) return
    if (ws.welcome_origin_available === false) returnAfterArrival = false
    const display = label.trim() || '地图选点'
    if (choosingRoute.value && !confirmed) {
      const hotelStop = waypointId && ws.waypoints.some(wp => wp.id === waypointId && wp.poi_id)
      reroute.value = { name: display, stop: `(${x.toFixed(2)}, ${y.toFixed(2)})`, revision: motionRevision.value,
        returnAfterArrival: hotelStop ? undefined : returnAfterArrival,
        submit: () => dispatchPose(x, y, yaw, label, waypointId, true, returnAfterArrival) }
      return
    }
    dispatchingId.value = waypointId || `pose:${x.toFixed(2)},${y.toFixed(2)}`
    try {
      await runCommand(
        false,
        revision => api.gotoPose({ ...mapSelection(ws), x, y, yaw, label: display, waypoint_id: waypointId || undefined,
          hold_id: confirmed ? activeTask.value?.hold_id || undefined : undefined,
          auto_return: returnAfterArrival, motion_revision: revision }),
        () => `已派发前往「${display}」`
      )
    } finally {
      dispatchingId.value = null
    }
  }

  async function changeGuide() {
    const task = activeTask.value
    const resume = waitingGuest.value
    const id = resume ? task?.hold_id : task?.owner_id
    if (!id || !canChangeGuide.value) return
    leaveReroute()
    const operation = resume ? 'resume' : 'stop'
    changingGuide.value = operation
    try {
      await runCommand(!resume, revision => resume ? api.resumeNav(id, revision) : api.pauseNav(id, task?.hold_id),
        res => resume ? (task?.paused_returning ? '已继续返航' : '已继续原路线') :
          res.phase === 'ENDED' || task?.ending_route ? '已停稳，原路线已结束' : '已停稳，等待客人')
    } finally {
      if (changingGuide.value === operation) changingGuide.value = null
    }
  }

  async function cancelNav(returnOrigin: boolean) {
    const task = activeTask.value
    const owner = task?.owner_id
    if (!owner || !navPhase.value || task?.ending_route || (returnOrigin ? !canReturn.value : sendingBrake.value)) return
    leaveReroute()
    cancelling.value = true
    try {
      await runCommand(!returnOrigin, revision => api.cancelNav(owner, returnOrigin, revision, task.hold_id),
        res => res.returning_origin ? '已结束带路，正在返回迎宾点' : '已结束带路，未启动返航')
    } finally {
      cancelling.value = false
    }
  }

  return reactive({
    choosingRoute, canChooseRoute, chooseRoute, leaveReroute, reroute, rerouteExpired, reviewReroute, confirmReroute, autoReturn, mapBlock,
    navPhase, waitingGuest, stopPending, returning, activePoiId, activeDestinationId, waitDestination,
    canDispatch, showReturn, canReturn, guideControl, canChangeGuide, guideLabel, authorityLabel, voiceWaitExpired,
    dispatchingId, cancelling, changingGuide, togglingPause, toggleMotionPauseLocal, dispatch, dispatchPose, changeGuide, cancelNav
  })
}

export type DispatchControl = ReturnType<typeof useDispatchControl>
