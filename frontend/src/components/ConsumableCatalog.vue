<script setup lang="ts">
import { computed, ref } from 'vue'
import { Download, List, Plus, Trash2, Upload } from 'lucide-vue-next'
import SupplyDialog from './SupplyDialog.vue'
import { showToast } from '@/composables/useBotState'
import { api, formatApiError, type CatalogItemRow, type CatalogPreview, type CatalogValues } from '@/services/api'

const props = defineProps<{ items: CatalogItemRow[]; columns: string[]; revision: string; disabled: boolean; hideTriggers?: boolean }>()
const emit = defineEmits<{ changed: [] }>()
type Mode = 'list' | 'add' | 'import' | ''
const mode = ref<Mode>('')
const busy = ref(false)
const error = ref('')
const fileName = ref('')
const content = ref('')
const preview = ref<CatalogPreview | null>(null)
const pending = ref<CatalogItemRow | null>(null)
const pendingAction = ref<'toggle' | 'delete'>('toggle')
const filter = ref('')
const fields: (keyof CatalogValues)[] = ['item', 'label_zh', 'unit', 'stock', 'safety', 'par_level', 'reorder_point', 'stayover', 'checkout_turnover', 'pre_arrival']
const draft = ref<Array<string | number>>([])
const locked = computed(() => busy.value || props.disabled)
const active = computed(() => props.items.filter(item => item.active))
const shown = computed(() => props.items.filter(row => `${row.label_zh} ${row.item}`.toLowerCase().includes(filter.value.trim().toLowerCase())))
const actions = { create: '新增', update: '更新', skip: '无变化' }
const changedCount = computed(() => preview.value?.changes.filter(row => row.action !== 'skip').length ?? 0)
function open(next: Mode) {
  mode.value = next
  preview.value = pending.value = null
  error.value = fileName.value = content.value = filter.value = ''
  draft.value = ['', '', '', 0, 0, 0, 0, 0, 1, 0]
}
defineExpose({ open })
function csv(rows: unknown[][]) {
  return [props.columns, ...rows].map(row =>
    row.map(cell => `"${String(cell ?? '').replaceAll('"', '""')}"`).join(',')).join('\r\n')
}
function download(withItems: boolean) {
  const rows = withItems ? active.value.map(row => fields.map(key => row[key])) : []
  const url = URL.createObjectURL(new Blob(['\uFEFF', csv(rows)], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = withItems ? '客房耗材盘点表.csv' : '客房耗材导入模板.csv'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
async function check(file?: File) {
  if (locked.value) return
  error.value = ''
  preview.value = null
  busy.value = true
  try {
    if (file) {
      fileName.value = file.name
      if (!file.size || file.size > 262144) throw new Error('请选择非空且不超过 256 KB 的 CSV 文件')
      const bytes = await file.arrayBuffer()
      try { content.value = new TextDecoder('utf-8', { fatal: true }).decode(bytes) }
      catch { throw new Error('文件编码不正确，请另存为 CSV UTF-8 格式') }
    } else if (mode.value === 'add') {
      content.value = csv([draft.value])
    }
    preview.value = await api.previewCatalog(content.value, mode.value === 'add', props.revision)
  } catch (err) { error.value = formatApiError(err) }
  finally { busy.value = false }
}
function selectFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (file) void check(file)
}
async function save() {
  if (locked.value || !preview.value || !changedCount.value) return
  busy.value = true
  try {
    const result = await api.applyCatalog(content.value, mode.value === 'add', preview.value.token, props.revision)
    showToast(`已更新 ${result.applied} 项耗材`)
    open('')
    emit('changed')
  } catch (err) {
    error.value = formatApiError(err)
    preview.value = null
  } finally { busy.value = false }
}
async function setActive(row: CatalogItemRow) {
  if (locked.value) return
  busy.value = true
  error.value = ''
  try {
    await api.setCatalogActive(row, !row.active, props.revision)
    showToast(`${row.label_zh}已${row.active ? '停用' : '恢复'}`)
    pending.value = null
    emit('changed')
  } catch (err) { error.value = formatApiError(err) }
  finally { busy.value = false }
}
async function deleteItem(row: CatalogItemRow) {
  if (locked.value) return
  busy.value = true
  error.value = ''
  try {
    await api.deleteCatalogItem(row, props.revision)
    showToast(`${row.label_zh}已永久删除`)
    pending.value = null
    emit('changed')
  } catch (err) { error.value = formatApiError(err) }
  finally { busy.value = false }
}
</script>

<template>
  <section class="flex flex-wrap items-center gap-2 text-xs" aria-label="客房耗材目录">
    <template v-if="!hideTriggers">
      <button class="action" :disabled="busy" data-testid="catalog-list" @click="open('list')"><List />目录与来源</button>
      <button class="action" :disabled="locked" data-testid="catalog-import" @click="open('import')"><Upload />导入 CSV</button>
      <button class="action" :disabled="locked" data-testid="catalog-add" @click="open('add')"><Plus />新增耗材</button>
    </template>
    <SupplyDialog v-if="mode" wide :busy="busy" @close="open('')"
      :title="mode === 'list' ? `管理 / 删除耗材 · ${active.length} 项启用` : mode === 'add' ? '新增客房耗材' : '导入客房耗材'">
      <div class="space-y-3">
      <template v-if="mode === 'list'">
        <p class="leading-5 text-nanhu-ink-muted">内置耗材支持停用（可随时恢复，保留历史账目）；自定义新增耗材支持永久删除。</p>
        <div class="flex flex-wrap gap-2">
          <input v-model="filter" placeholder="查名称或编码" aria-label="搜索耗材" />
          <button class="action" @click="download(true)"><Download />导出当前盘点表</button>
        </div>
        <div class="max-h-80 overflow-auto">
          <table class="w-full whitespace-nowrap text-left">
            <thead class="sticky top-0 bg-nanhu-paper"><tr><th>名称 / 编码</th><th>类型</th><th>现存</th><th>续住 / 翻房 / 预抵</th><th>操作</th></tr></thead>
            <tbody><tr v-for="row in shown" :key="row.item" :class="{ 'text-nanhu-ink-muted': !row.active }">
              <td>{{ row.label_zh }} <span class="font-mono text-[11px] text-nanhu-ink-muted">{{ row.item }}</span></td>
              <td>{{ row.origin === '自定义' ? '自定义' : '内置' }}</td><td>{{ row.stock }} {{ row.unit }}</td>
              <td>{{ row.stayover === null ? '按房型' : `${row.stayover} / ${row.checkout_turnover} / ${row.pre_arrival}` }}</td>
              <td class="flex items-center gap-1.5">
                <button class="action" :disabled="locked" :data-testid="`catalog-toggle-${row.item}`" @click="pending = row; pendingAction = 'toggle'; error = ''">{{ row.active ? '停用' : '恢复' }}</button>
                <button v-if="row.origin === '自定义'" class="action !border-rose-200 !text-nanhu-cinnabar hover:!bg-rose-50" :disabled="locked" :data-testid="`catalog-delete-${row.item}`" @click="pending = row; pendingAction = 'delete'; error = ''"><Trash2 class="h-3.5 w-3.5" />永久删除</button>
              </td>
            </tr></tbody>
          </table>
          <p v-if="!shown.length" class="py-3">没有匹配的耗材</p>
        </div>
        <div v-if="pending" class="flex flex-wrap items-center gap-2 rounded-lg bg-white p-2">
          <span v-if="pendingAction === 'delete'" class="mr-auto text-nanhu-cinnabar">确认永久删除「{{ pending.label_zh }}」？将同时清除该耗材的库存流水与历史记录，不可恢复。</span>
          <span v-else class="mr-auto">{{ pending.label_zh }} · 保留现存 {{ pending.stock }} {{ pending.unit }}，{{ pending.active ? '从后续备房与预测中移除' : '重新参与备房与预测' }}。</span>
          <button class="action" :disabled="busy" @click="pending = null">取消</button>
          <button v-if="pendingAction === 'delete'" class="action !border-nanhu-cinnabar !bg-nanhu-cinnabar !text-white" :disabled="locked" data-testid="catalog-delete-confirm" @click="deleteItem(pending)">确认永久删除</button>
          <button v-else class="action primary" :disabled="locked" data-testid="catalog-toggle-confirm" @click="setActive(pending)">确认{{ pending.active ? '停用' : '恢复' }}</button>
        </div>
      </template>
      <form v-else-if="mode === 'add' && !preview" class="space-y-3.5" @submit.prevent="check()">
        <div class="grid grid-cols-2 gap-x-3 gap-y-3.5 sm:grid-cols-3 lg:grid-cols-5">
          <label v-for="(name, i) in columns" :key="name" class="flex flex-col gap-1.5 text-xs font-medium text-nanhu-ink-muted">
            <span>{{ name }}</span>
            <input v-model="draft[i]" :aria-label="name" :type="i < 3 ? 'text' : 'number'" :min="0" :max="i < 7 ? 1000000 : 1000" step="1"
              :placeholder="['如 cotton_pad', '如 化妆棉', '如 包'][i]" :disabled="busy" required
              class="h-9 w-full rounded-lg border border-nanhu-border bg-white px-2.5 text-xs text-nanhu-ink focus:border-nanhu-jade" />
          </label>
        </div>
        <p class="leading-5 text-nanhu-ink-muted">编码以小写字母开头，可含数字和下划线。三种用量均按每间房一次填写，适用于全部房型。无需配备时填 0。</p>
        <button class="action primary" :disabled="locked">预览新增</button>
      </form>
      <template v-else-if="mode === 'import' && !preview">
        <p class="leading-5">下载空白模板新增品种，或在当前盘点表上修改。按编码匹配，实盘库存会覆盖原数量，未列出的品种保持不变。内置品种最后三列留空，自定义品种填写每房用量。</p>
        <div class="flex flex-wrap items-center gap-2">
          <button class="action" @click="download(false)"><Download />下载标准模板</button>
          <button class="action" @click="download(true)"><Download />导出当前盘点表</button>
          <label class="action cursor-pointer focus-within:ring-2"><Upload />选择 CSV 文件<input class="sr-only" type="file" accept=".csv,text/csv" :disabled="locked" data-testid="catalog-file" @change="selectFile" /></label>
          <span class="text-nanhu-ink-muted">UTF-8 · 最多 500 项 · 256 KB</span>
        </div>
        <p v-if="fileName">{{ fileName }} {{ busy ? '正在校验…' : '' }}</p>
      </template>
      <div v-if="preview" class="space-y-3">
        <p>{{ fileName }} · 将写入 {{ changedCount }} 项，跳过 {{ preview.changes.length - changedCount }} 项。请核对实盘数量和用量，导入不核销在途采购。</p>
        <div class="max-h-72 overflow-auto">
          <table class="w-full whitespace-nowrap text-left">
            <thead class="sticky top-0 bg-nanhu-paper"><tr><th>操作</th><th>耗材</th><th v-for="col in columns.slice(3)" :key="col">{{ col }}</th></tr></thead>
            <tbody><tr v-for="c in preview.changes" :key="c.after.item">
              <td>{{ actions[c.action] }}</td><td>{{ c.after.label_zh }}（{{ c.after.unit }}）<br />{{ c.after.item }}</td>
              <td v-for="key in fields.slice(3)" :key="key">
                <span v-if="c.before && c.before[key] !== c.after[key]" class="text-nanhu-cinnabar">{{ c.before[key] }} → </span>{{ c.after[key] ?? '按房型' }}
              </td>
            </tr></tbody>
          </table>
        </div>
        <div class="flex gap-2">
          <button class="action" :disabled="busy" @click="preview = null; fileName = ''">返回修改</button>
          <button class="action primary" data-testid="catalog-commit" :disabled="locked || !changedCount" @click="save">{{ mode === 'add' ? '确认新增' : '确认导入' }}</button>
        </div>
      </div>
      <p v-if="error" role="alert" class="text-nanhu-cinnabar">{{ error }}</p>
      </div>
    </SupplyDialog>
  </section>
</template>
