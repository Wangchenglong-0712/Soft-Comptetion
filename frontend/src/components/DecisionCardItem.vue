<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import StatusBadge from './StatusBadge.vue'

const props = defineProps({ card: { type: Object, required: true } })
const emit = defineEmits(['confirm', 'reject'])

const remaining = ref(props.card.remaining_seconds ?? 0)
let timer = null

onMounted(() => {
  timer = setInterval(() => {
    if (remaining.value > 0) remaining.value -= 1
  }, 1000)
})
onUnmounted(() => clearInterval(timer))

const countdown = computed(() => {
  const s = Math.max(0, remaining.value)
  const mm = String(Math.floor(s / 60)).padStart(2, '0')
  const ss = String(s % 60).padStart(2, '0')
  return `${mm}:${ss}`
})

const actionable = computed(
  () => props.card.status === 'pending' && remaining.value > 0
)
</script>

<template>
  <div class="dcard">
    <div class="dcard-head">
      <span class="dcard-title">{{ card.title }}</span>
      <span v-if="actionable" class="dcard-count">⏳ {{ countdown }}</span>
      <StatusBadge v-else :status="card.status" />
    </div>

    <div class="dcard-meta">
      <span>💰 ¥{{ card.price }} /张 × {{ card.quantity }}</span>
      <span>🏛️ 官方渠道 ✓</span>
      <span v-if="card.weather">🌤️ {{ card.weather }}</span>
    </div>

    <ul class="dcard-reasons">
      <li v-for="r in card.reasons" :key="r">{{ r }}</li>
    </ul>

    <div v-if="card.alternatives && card.alternatives.length" class="dcard-alts">
      <div class="alt-label">📊 替代方案</div>
      <div v-for="a in card.alternatives" :key="a" class="alt-item">{{ a }}</div>
    </div>

    <div v-if="actionable" class="dcard-actions">
      <button class="btn green" @click="emit('confirm', card)">✓ 一键确认</button>
      <button class="btn ghost" @click="emit('reject', card)">✗ 放弃这次</button>
    </div>
  </div>
</template>

<style scoped>
.dcard {
  background: var(--panel-2);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  padding: 14px;
  margin-bottom: 12px;
}
.dcard-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.dcard-title { font-size: 15px; font-weight: 600; }
.dcard-count {
  font-family: Consolas, monospace;
  color: var(--amber);
  font-weight: 700;
  background: rgba(255, 180, 84, 0.12);
  padding: 2px 8px;
  border-radius: 8px;
}
.dcard-meta { display: flex; gap: 16px; color: var(--muted); margin: 10px 0 6px; font-size: 13px; }
.dcard-reasons { margin: 6px 0; padding-left: 18px; color: var(--muted); font-size: 12.5px; }
.dcard-reasons li { margin: 3px 0; }
.dcard-alts { margin-top: 8px; }
.alt-label { font-size: 12px; color: var(--muted); margin-bottom: 4px; }
.alt-item {
  background: rgba(79, 140, 255, 0.08);
  border-radius: 8px;
  padding: 6px 10px;
  font-size: 12.5px;
  margin-bottom: 4px;
}
.dcard-actions { display: flex; gap: 10px; margin-top: 12px; }
.dcard-actions .btn { flex: 1; padding: 10px 0; font-size: 14px; }
</style>
