<script setup>
import { ref, onMounted, onUnmounted, watch, nextTick } from 'vue'
import { useDashboardStore } from '../../../stores/dashboard'
import * as echarts from 'echarts'

const dashboardStore = useDashboardStore()
const chartContainer = ref(null)
let chart = null

const chartData = ref({
  timestamps: [],
  successRates: [],
  details: []
})

const MAX_POINTS = 30
const UPDATE_INTERVAL = 10000
let timer = null

function handleResize() {
  chart && chart.resize()
}

function initChart() {
  if (!chartContainer.value) return

  chart = echarts.init(chartContainer.value)

  const isDark = dashboardStore.isDarkMode
  const textColor = isDark ? '#9ca3af' : '#6b7280'
  const titleColor = isDark ? '#e5e7eb' : '#374151'
  const axisLineColor = isDark ? 'rgba(255,255,255,0.12)' : 'rgba(0,0,0,0.1)'
  const splitLineColor = isDark ? 'rgba(255,255,255,0.06)' : 'rgba(0,0,0,0.06)'
  const lineColor = isDark ? '#60a5fa' : '#3b82f6'

  const option = {
    animation: false,
    title: {
      text: 'API 调用成功率',
      left: 'left',
      top: 2,
      textStyle: {
        color: titleColor,
        fontSize: 13,
        fontWeight: 500
      }
    },
    tooltip: {
      trigger: 'axis',
      backgroundColor: isDark ? '#1f2937' : '#ffffff',
      borderColor: axisLineColor,
      borderWidth: 1,
      textStyle: {
        color: titleColor,
        fontSize: 12
      },
      axisPointer: {
        type: 'line',
        lineStyle: {
          color: axisLineColor,
          type: 'dashed'
        }
      },
      formatter: (params) => {
        const item = Array.isArray(params) ? params[0] : params
        if (!item) return ''
        const idx = item.dataIndex
        const detail = chartData.value.details[idx] || { calls: 0, errors: 0 }
        const rateText =
          item.value === null || item.value === undefined || Number.isNaN(Number(item.value))
            ? '暂无数据'
            : `${Number(item.value).toFixed(2)}%`
        return [
          `<div>${item.axisValue}</div>`,
          `<div>成功率：${rateText}</div>`,
          `<div>成功调用：${detail.calls}　错误次数：${detail.errors}</div>`
        ].join('')
      }
    },
    grid: {
      top: 34,
      left: 12,
      right: 16,
      bottom: 8,
      containLabel: true
    },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: chartData.value.timestamps,
      axisTick: { show: false },
      axisLine: {
        lineStyle: { color: axisLineColor }
      },
      axisLabel: {
        color: textColor,
        fontSize: 11,
        margin: 8
      },
      splitLine: { show: false }
    },
    yAxis: {
      type: 'value',
      min: 0,
      max: 100,
      interval: 25,
      axisTick: { show: false },
      axisLine: { show: false },
      axisLabel: {
        color: textColor,
        fontSize: 11,
        formatter: '{value}%'
      },
      splitLine: {
        lineStyle: {
          color: splitLineColor,
          type: 'dashed'
        }
      }
    },
    series: [
      {
        name: '调用成功率',
        type: 'line',
        smooth: false,
        showSymbol: false,
        symbol: 'circle',
        symbolSize: 5,
        connectNulls: false,
        data: chartData.value.successRates,
        lineStyle: {
          color: lineColor,
          width: 1.75
        },
        itemStyle: {
          color: lineColor
        }
      }
    ]
  }

  chart.setOption(option)
}

function updateChartData() {
  const series = dashboardStore.timeSeriesData.successRate || []
  const timestamps = []
  const successRates = []
  const details = []

  if (series.length > 0) {
    series.forEach((point) => {
      timestamps.push(point.time)
      const val =
        point.value === null || point.value === undefined ? null : Number(point.value)
      successRates.push(val)
      details.push({
        calls: point.calls ?? 0,
        errors: point.errors ?? 0
      })
    })
  } else {
    const now = new Date()
    const timeString = now.toLocaleTimeString('zh-CN', {
      hour: '2-digit',
      minute: '2-digit'
    })
    timestamps.push(timeString)
    successRates.push(null)
    details.push({ calls: 0, errors: 0 })
  }

  if (timestamps.length > MAX_POINTS) {
    const toRemove = timestamps.length - MAX_POINTS
    timestamps.splice(0, toRemove)
    successRates.splice(0, toRemove)
    details.splice(0, toRemove)
  }

  chartData.value.timestamps = timestamps
  chartData.value.successRates = successRates
  chartData.value.details = details

  if (chart) {
    chart.setOption({
      xAxis: {
        data: chartData.value.timestamps
      },
      series: [
        {
          data: chartData.value.successRates
        }
      ]
    })
  }
}

watch(
  () => dashboardStore.isDarkMode,
  () => {
    if (chart) {
      chart.dispose()
      chart = null
      nextTick(() => {
        initChart()
        updateChartData()
      })
    }
  },
  { immediate: false }
)

onMounted(() => {
  initChart()
  updateChartData()
  window.addEventListener('resize', handleResize)

  timer = setInterval(() => {
    dashboardStore.fetchDashboardData().then(() => {
      updateChartData()
    })
  }, UPDATE_INTERVAL)
})

onUnmounted(() => {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
  window.removeEventListener('resize', handleResize)
  if (chart) {
    chart.dispose()
    chart = null
  }
})
</script>

<template>
  <div class="api-calls-chart-container">
    <div ref="chartContainer" class="chart-container"></div>
  </div>
</template>

<style scoped>
.api-calls-chart-container {
  margin: 16px 0;
  border-radius: var(--radius-lg);
  background-color: var(--stats-item-bg);
  padding: 14px 16px;
  border: 1px solid var(--card-border);
}

.chart-container {
  width: 100%;
  height: 220px;
}

@media (max-width: 768px) {
  .api-calls-chart-container {
    padding: 12px;
  }

  .chart-container {
    height: 190px;
  }
}
</style>