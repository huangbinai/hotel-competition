<script setup lang="ts">
import { ArrowLeft, LoaderCircle, Sparkles } from 'lucide-vue-next'
import { ref } from 'vue'
import { api, formatApiError, type ProgramRecord } from '@/services/api'

const props = defineProps<{ available: boolean }>()
const emit = defineEmits<{ close: []; generated: [program: ProgramRecord] }>()
const examples = [
  { title: '双语迎宾', text: '为酒店大堂设计四步中英双语迎宾，纯语音和表情，不做动作，最后温馨提醒宾客前台可以寄存行李。' },
  { title: '婚宴合影', text: '为婚宴设计约 45 秒的合影仪式。先祝福新人，提醒两米净空，等待摄影师确认，再用五秒倒计时合影，最后交还司仪。' },
  { title: '年会开场', text: '设计约一分钟的年会开场。感谢团队，提醒观众留出两米，等待灯光和监护就绪，再用一支短舞带动气氛，最后邀请主持人登场。' }
]
const brief = ref('')
const busy = ref(false)
const error = ref('')
async function generate() {
  if (!props.available || busy.value || !brief.value.trim()) return
  busy.value = true
  error.value = ''
  try {
    const result = await api.generateProgram(brief.value.trim())
    if (!result.ok || result.program?.review_state !== 'pending') throw new Error('未收到可供审核的草稿，请刷新节目库核对')
    emit('generated', result.program)
  } catch (err) {
    error.value = formatApiError(err)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="nanhu-card mx-auto max-w-3xl p-4 sm:p-6" aria-label="AI 智能编排">
    <header class="mb-5 flex items-center gap-2">
      <button class="p2-icon" aria-label="返回节目库" @click="emit('close')"><ArrowLeft /></button>
      <h2 class="panel-heading">AI 智能编排</h2>
      <span class="ml-auto rounded-full bg-nanhu-gold-wash px-3 py-1 text-xs font-semibold text-nanhu-gold-dark">仅生成草稿</span>
    </header>
    <form class="space-y-4" @submit.prevent="generate">
      <fieldset class="space-y-3" :disabled="busy || !available">
        <label class="p2-field">描述这场演出
          <textarea v-model="brief" maxlength="600" rows="5" autofocus
            placeholder="写下场合、语种、目标时长、需要的动作和现场确认点。请勿填写姓名、电话或证件号码。"></textarea>
        </label>
        <div class="flex flex-wrap items-center gap-2">
          <button v-for="sample in examples" :key="sample.title" type="button" class="p2-btn" @click="brief = sample.text">{{ sample.title }}</button>
          <span class="ml-auto text-xs tabular-nums text-nanhu-ink-muted">{{ brief.length }} / 600</span>
        </div>
      </fieldset>
      <p v-if="!available" role="alert" class="rounded-xl bg-amber-50 p-3 text-sm text-amber-900">酒店大模型尚未配置。可返回节目库选用模板或手动编排。</p>
      <p v-else class="rounded-xl bg-nanhu-mist p-3 text-xs leading-5 text-nanhu-jade">
        需求将发送给酒店配置的大模型。请使用通用称谓，移除宾客信息。每次生成最多 20 步，保存后可编辑和彩排。人工预览确认前，演出和排期均锁定。
      </p>
      <p v-if="error" role="alert" class="text-sm text-nanhu-cinnabar">{{ error }}</p>
      <div class="flex flex-wrap items-center justify-end gap-3">
        <span v-if="busy" role="status" class="text-xs text-nanhu-ink-muted">正在编排并核对素材，离开后可在节目库查看草稿。</span>
        <button class="p2-btn primary" :disabled="busy || !available || !brief.trim()">
          <LoaderCircle v-if="busy" class="animate-spin" /><Sparkles v-else />{{ busy ? '生成中…' : '生成可编辑草稿' }}
        </button>
      </div>
    </form>
  </section>
</template>
