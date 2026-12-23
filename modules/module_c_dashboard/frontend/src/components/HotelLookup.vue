<script setup lang="ts">
import { BookOpen, Search, X } from 'lucide-vue-next'
import { computed, onDeactivated, ref } from 'vue'
import { api } from '@/services/api'
import type { HotelContent } from '@/types/api'

const dialog = ref<HTMLDialogElement>()
const input = ref<HTMLInputElement>()
const content = ref<HotelContent>()
const query = ref('')
const category = ref('全部')
const status = ref<'loading' | 'ready' | 'error'>('loading')
const categories = ['全部', '酒店设施', '营业时间', '常用问答', '周边景点', '推荐路线']
const common = ['早餐', '停车', '12号包厢', '南湖厅', '槜李湖', '梅花洲']
let sequence = 0

function normalize(value: string) {
  return value.normalize('NFKC').toLowerCase().replace(/(\d+)\s*(?:楼|层|f\b)/g, '$1f')
    .replace(/[\s·“”]/g, '').replace(/號/g, '号')
}

function matches(text: string, term: string, title = text) {
  const number = term.match(/^(?:vip(\d+)(?:包厢)?|(\d+)号(?:包厢)?)$/)
  if (number) {
    const id = number[1] ?? number[2]
    return title.includes('包厢') && Array.from(title.matchAll(/(?:vip(\d+)|(\d+)号)/g)).some(m => (m[1] ?? m[2]) === id)
  }
  if (/^\d+f$/.test(term)) return text.match(/\d+f/g)?.includes(term) ?? false
  return text.includes(term)
}

const results = computed(() => {
  const terms = query.value.trim().replace(/vip\s+(\d+)/gi, 'vip$1').split(/\s+/).map(normalize)
  return (content.value?.items ?? []).filter(row => {
    if (category.value !== '全部' && row.kind !== category.value) return false
    const text = `${row.title} ${row.body} ${row.conditions} ${row.floor ? `${row.floor}F` : ''}`
    return terms.every(term => matches(normalize(text), term, normalize(row.title)))
  }).sort((a, b) => {
    const score = (title: string) => terms.filter(term => matches(normalize(title), term)).length
    return score(b.title) - score(a.title)
  })
})

async function open() {
  const request = ++sequence
  status.value = 'loading'
  content.value = undefined
  query.value = ''
  category.value = '全部'
  if (!dialog.value?.open) dialog.value?.showModal()
  input.value?.focus()
  try {
    const data = await api.getHotelContent()
    if (request !== sequence) return
    content.value = data
    status.value = 'ready'
  } catch {
    if (request === sequence) status.value = 'error'
  }
}

function close() {
  sequence++
  dialog.value?.close()
  content.value = undefined
}
onDeactivated(close)
</script>

<template>
  <button type="button" class="inline-flex h-8 items-center gap-1.5 rounded-lg bg-nanhu-jade px-3 font-medium text-white hover:bg-nanhu-jade-mid" @click="open">
    <BookOpen class="h-3.5 w-3.5" />酒店速查
  </button>
  <dialog ref="dialog" aria-labelledby="lookup-title" class="m-auto w-[min(46rem,94vw)] rounded-2xl bg-white text-nanhu-ink shadow-2xl backdrop:bg-nanhu-jade-deep/50" @cancel="close">
    <section class="flex max-h-[85dvh] flex-col">
      <header class="shrink-0 border-b border-nanhu-border px-5 pb-4 pt-5 sm:px-7">
        <div class="flex items-center justify-between">
          <h2 id="lookup-title" class="text-lg font-semibold">酒店速查</h2>
          <button type="button" aria-label="关闭酒店速查" class="rounded-lg p-2 hover:bg-nanhu-mist" @click="close"><X class="h-5 w-5" /></button>
        </div>
        <label class="mt-3 flex items-center gap-2 rounded-xl border border-nanhu-border px-3 focus-within:border-nanhu-jade">
          <Search class="h-4 w-4 text-nanhu-jade" />
          <input ref="input" v-model="query" type="search" aria-label="搜索酒店资料" placeholder="输入楼层、厅名、包厢号、景点或车程" class="min-w-0 flex-1 bg-transparent py-3 text-sm outline-none" />
        </label>
        <div class="mt-3 flex flex-wrap gap-1">
          <button v-for="kind in categories" :key="kind" type="button" :aria-pressed="category === kind"
            class="rounded-lg px-2.5 py-1.5 text-xs font-medium"
            :class="category === kind ? 'bg-nanhu-jade text-white' : 'text-nanhu-ink-muted hover:bg-nanhu-mist'"
            @click="category = kind">{{ kind }}</button>
        </div>
      </header>
      <div class="min-h-0 overflow-y-auto px-5 sm:px-7" :key="category + query">
        <p v-if="status === 'loading'" role="status" class="py-8">正在读取资料…</p>
        <p v-else-if="status === 'error'" role="alert" class="py-8">暂时无法读取酒店资料。<button class="underline" @click="open">重试</button></p>
        <p v-else-if="!content?.version" class="py-8">暂无已发布的酒店资料，请向前台核实。</p>
        <template v-else>
          <div v-if="!query && category === '全部'" class="my-4 flex flex-wrap items-center gap-2 text-xs">
            <span class="text-nanhu-ink-muted">常查</span>
            <button v-for="word in common" :key="word" class="rounded-md bg-nanhu-mist px-2 py-1.5 text-nanhu-jade" @click="query = word">{{ word }}</button>
          </div>
          <p v-if="!results.length" class="py-8">没有匹配资料，请更换关键词或向前台核实。</p>
          <article v-for="row in results" :key="row.source + row.title" class="border-b border-nanhu-border py-4 last:border-0">
            <h3 class="text-sm font-semibold leading-6"><span v-if="row.floor" class="mr-2 rounded bg-nanhu-mist px-2 py-1 text-nanhu-jade">{{ row.floor }}F</span>{{ row.title }}</h3>
            <p class="mt-1.5 text-sm leading-6">{{ row.body }}</p>
            <p v-if="row.conditions" class="mt-1 text-xs leading-5 text-amber-800">{{ row.conditions }}</p>
            <p class="mt-1.5 text-xs text-nanhu-ink-muted">{{ row.kind }} · {{ row.source }}</p>
          </article>
        </template>
      </div>
      <footer v-if="content?.version" class="flex shrink-0 flex-wrap justify-between gap-2 border-t border-nanhu-border bg-nanhu-paper px-5 py-3 text-xs text-nanhu-ink-muted sm:px-7">
        <span role="status">{{ results.length }} 条资料 · 仅供咨询，不授予通行权限</span>
        <span>{{ content.published_at?.slice(0, 10) }} · 版本 {{ content.version.slice(0, 8) }}</span>
      </footer>
    </section>
  </dialog>
</template>
