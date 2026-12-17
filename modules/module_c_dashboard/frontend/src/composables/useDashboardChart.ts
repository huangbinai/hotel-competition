import { init, use, type EChartsCoreOption } from 'echarts/core'
import { BarChart, PieChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { onBeforeUnmount, ref, watch } from 'vue'

use([BarChart, PieChart, GridComponent, TooltipComponent, CanvasRenderer])

// The chart element only exists while there is data. Recreate it on each empty → populated transition.
export function useDashboardChart(options: () => EChartsCoreOption) {
  const element = ref<HTMLDivElement | null>(null)
  let chart: ReturnType<typeof init> | undefined
  const observer = new ResizeObserver(() => chart?.resize())

  function dispose() {
    observer.disconnect()
    chart?.dispose()
    chart = undefined
  }

  watch(element, (el) => {
    dispose()
    if (!el) return
    chart = init(el)
    chart.setOption(options())
    observer.observe(el)
  }, { flush: 'post' })
  watch(options, (value) => chart?.setOption(value), { flush: 'post' })
  onBeforeUnmount(dispose)
  return element
}
