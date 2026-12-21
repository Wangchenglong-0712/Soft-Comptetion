<script setup>
import { computed } from 'vue'

const props = defineProps({ trend: { type: Object, default: null } })

const W = 320
const H = 76
const PAD_X = 10
const PAD_Y = 12

const points = computed(() => (props.trend && props.trend.points) || [])

const geometry = computed(() => {
  const pts = points.value
  if (!pts.length) return null
  const prices = pts.map((p) => p.min_price)
  const min = Math.min(...prices)
  const max = Math.max(...prices)
  const span = Math.max(1, max - min)
  const step = pts.length > 1 ? (W - PAD_X * 2) / (pts.length - 1) : 0
  const coords = pts.map((p, i) => {
    const x = pts.length > 1 ? PAD_X + i * step : W / 2
    const y = max === min ? H / 2 : PAD_Y + ((max - p.min_price) / span) * (H - PAD_Y * 2)
    return { ...p, x: Number(x.toFixed(1)), y: Number(y.toFixed(1)) }
  })
  const line = coords.map((c) => `${c.x},${c.y}`).join(' ')
  const last = coords[coords.length - 1]
  const area = `${coords[0].x},${H - 4} ${line} ${last.x},${H - 4}`
  return { coords, line, area, min, max }
})
</script>

<template>
  <div class="trend">
    <div class="trend-head">
      <span class="trend-title">近 {{ (trend && trend.days) || 7 }} 天含税估算价走势</span>
      <span v-if="trend && trend.low != null" class="trend-meta">
        最低 ¥{{ trend.low }} · 最近 ¥{{ trend.latest }}
      </span>
    </div>
    <div v-if="!geometry" class="trend-empty">
      还没有价格记录：真实巡检每轮会记一次同航线最低含税估算价
    </div>
    <template v-else>
      <svg
        class="trend-svg"
        :viewBox="`0 0 ${W} ${H}`"
        preserveAspectRatio="none"
        role="img"
        aria-label="价格走势小折线"
      >
        <polygon :points="geometry.area" fill="rgba(47, 109, 246, 0.10)" />
        <polyline
          :points="geometry.line"
          fill="none"
          stroke="#2f6df6"
          stroke-width="2"
          stroke-linejoin="round"
          stroke-linecap="round"
        />
        <circle
          v-for="(c, i) in geometry.coords"
          :key="i"
          :cx="c.x"
          :cy="c.y"
          r="3"
          fill="#2f6df6"
        />
      </svg>
      <div class="trend-axis">
        <span>{{ geometry.coords[0].checked_at_local }} · ¥{{ geometry.coords[0].min_price }}</span>
        <span>{{ geometry.coords[geometry.coords.length - 1].checked_at_local }} · ¥{{ geometry.coords[geometry.coords.length - 1].min_price }}</span>
      </div>
    </template>
  </div>
</template>

<style scoped>
.trend-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 4px;
}
.trend-title { font-size: 12.5px; font-weight: 600; color: var(--text-2); }
.trend-meta { font-size: 12px; color: var(--text-3); white-space: nowrap; }
.trend-empty { font-size: 12.5px; color: var(--text-3); padding: 10px 0 4px; text-align: center; }
.trend-svg { width: 100%; height: 76px; display: block; }
.trend-axis {
  display: flex;
  justify-content: space-between;
  font-size: 11px;
  color: var(--text-3);
  font-variant-numeric: tabular-nums;
  margin-top: 2px;
}
</style>
