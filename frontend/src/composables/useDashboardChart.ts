import { init, use, type EChartsCoreOption } from 'echarts/core'
import { BarChart, LineChart, PieChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { onBeforeUnmount, ref, watch } from 'vue'

use([BarChart, LineChart, PieChart, GridComponent, TooltipComponent, CanvasRenderer])

function supportsCanvas(): boolean {
  if (typeof document === 'undefined') return false
  if (typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent)) return false
  try {
    const canvas = document.createElement('canvas')
    return Boolean(canvas && typeof canvas.getContext === 'function' && canvas.getContext('2d'))
  } catch {
    return false
  }
}

export function useDashboardChart(options: () => EChartsCoreOption) {
  const element = ref<HTMLDivElement | null>(null)
  let chart: ReturnType<typeof init> | undefined
  const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => chart?.resize()) : null

  function dispose() {
    observer?.disconnect()
    chart?.dispose()
    chart = undefined
  }

  watch(
    element,
    (el) => {
      dispose()
      if (!el || !supportsCanvas()) return
      try {
        chart = init(el)
        chart.setOption(options())
        observer?.observe(el)
      } catch (error) {
        console.error('图表初始化失败', error)
        dispose()
      }
    },
    { flush: 'post' }
  )

  watch(
    options,
    (value) => {
      if (chart) chart.setOption(value, { notMerge: true })
    },
    { flush: 'post' }
  )

  onBeforeUnmount(dispose)
  return element
}
