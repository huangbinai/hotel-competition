import { computed, onUnmounted, ref, watch, type Ref } from 'vue'
import { useBotState } from '@/composables/useBotState'
import type { Destination } from '@/composables/useDispatchControl'

export type DestinationScope = 'all' | 'favorites' | 'recent'
export interface DestinationGroup {
  zone: string
  kind: 'poi' | 'dining' | 'rooms'
  items: Destination[]
}

export function normalizeQuery(text: string) {
  return text.normalize('NFKC').toLowerCase().replace(/[\s·•.、，,_-]+/g, '').replace(/包间/g, '包厢')
}

export function matchesDestination(item: Destination, query: string): boolean {
  const number = /^(?:包厢)?(\d+)(?:号)?(?:包厢)?$/.exec(query)
  if (number) return item.number === Number(number[1]) || (!!item.waypoint && normalizeQuery(item.name) === query)
  const floor = /^(\d+)(?:楼|层|f)$/.exec(query)
  if (floor) return item.floor.toLowerCase() === `${Number(floor[1])}f`
  return [item.name, ...(item.aliases || [])].some(text => normalizeQuery(text).includes(query))
}

export function useDestinationList(groups: Ref<DestinationGroup[]>) {
  const { snapshot, health, stateFresh, showToast } = useBotState()
  const query = ref('')
  const scope = ref<DestinationScope>('all')
  const favorites = ref<string[]>([])
  const normalizedQuery = computed(() => normalizeQuery(query.value))
  const destinations = computed(() => groups.value.flatMap(group => group.items))
  const catalog = computed(() => new Map(destinations.value.map(item => [item.id, item])))
  const storageKey = computed(() => {
    const mock = snapshot.mock ?? health.value?.mock
    return typeof mock === 'boolean' ? `nanhu.dispatch.favorites.v1.${mock ? 'mock' : 'live'}` : ''
  })
  function readFavorites() {
    favorites.value = []
    if (!storageKey.value) return
    try {
      const data: unknown = JSON.parse(localStorage.getItem(storageKey.value) || '[]')
      if (Array.isArray(data)) favorites.value = Array.from(new Set(data.filter(v => typeof v === 'string')))
    } catch (err) {
      console.warn('无法读取本机常用点位', err)
      showToast('无法读取本机收藏，仍可正常查找目的地', 'warn')
    }
  }
  watch(storageKey, readFavorites, { immediate: true })
  function syncFavorites(ev: StorageEvent) {
    if (ev.key === storageKey.value || ev.key === null) readFavorites()
  }
  window.addEventListener('storage', syncFavorites)
  onUnmounted(() => window.removeEventListener('storage', syncFavorites))
  // Point numbers repeat across SLAM maps. Only the hotel catalog has global IDs.
  const favoriteKey = (item: Destination) => item.waypoint ? `map:${item.waypoint.map_id}:${item.id}` : item.id
  const favoriteIds = computed(() => {
    const visible = new Map(destinations.value.map(item => [favoriteKey(item), item.id]))
    return favorites.value.flatMap(key => visible.get(key) || [])
  })
  function toggleFavorite(item: Destination) {
    if (!catalog.value.has(item.id)) return
    const adding = !favoriteIds.value.includes(item.id)
    const key = favoriteKey(item)
    // A different editing map hides entries without deleting their stars.
    favorites.value = adding ? [key, ...favorites.value] : favorites.value.filter(id => id !== key)
    if (!storageKey.value) {
      showToast('运行环境待核实，收藏仅在本页有效', 'warn')
      return
    }
    try {
      localStorage.setItem(storageKey.value, JSON.stringify(favorites.value))
      showToast(adding ? `已将「${item.name}」加入常用点位` : `已从常用点位移除「${item.name}」`, 'info')
    } catch (err) {
      console.warn('无法保存本机常用点位', err)
      showToast('浏览器存储不可用，收藏仅在本页有效', 'warn')
    }
  }
  // A destination is eligible only while it still exists in the live guest catalog.
  const recentAvailable = computed(() => stateFresh.value && Array.isArray(snapshot.recent_dispatches))
  const recentTimes = computed(() => {
    const result = new Map<string, string>()
    if (Array.isArray(snapshot.recent_dispatches)) {
      for (const row of snapshot.recent_dispatches) {
        const point = catalog.value.get(row?.destination_id)?.waypoint
        if (point && point.map_id !== row.map_id) continue
        if (row && typeof row.destination_id === 'string' && catalog.value.has(row.destination_id)
            && typeof row.dispatched_at === 'string' && Number.isFinite(Date.parse(row.dispatched_at))
            && !result.has(row.destination_id)) result.set(row.destination_id, row.dispatched_at)
      }
    }
    return result
  })
  const tabs = computed(() => [
    { key: 'all' as const, label: '全部', count: destinations.value.length },
    { key: 'favorites' as const, label: '常用点位', count: favoriteIds.value.length },
    { key: 'recent' as const, label: '最近派发', count: recentAvailable.value ? recentTimes.value.size : '—' }
  ])
  const selected = computed(() => {
    if (normalizedQuery.value) {
      return destinations.value.filter(item => matchesDestination(item, normalizedQuery.value))
    }
    const ids = scope.value === 'recent' ? [...recentTimes.value.keys()] : favoriteIds.value
    return ids.flatMap(id => catalog.value.get(id) || [])
  })
  const grouped = computed(() => scope.value === 'all' && !normalizedQuery.value)
  function selectScope(key: DestinationScope) {
    query.value = ''
    scope.value = key
  }
  watch(normalizedQuery, value => { if (value) scope.value = 'all' })
  return { query, normalizedQuery, scope, grouped, tabs, selectScope, selected, recentTimes, recentAvailable, favoriteIds, toggleFavorite }
}
