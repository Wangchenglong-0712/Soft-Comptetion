<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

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
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
})

const actionable = computed(
  () => props.card.status === 'pending' && remaining.value > 0
)

const total = computed(() => props.card.price * props.card.quantity)
</script>

<template>
  <div class="d-card">
    <div class="d-top">
      <span class="d-pill">蹲到了</span>
      <span v-if="actionable" class="d-count">还剩 {{ countdown }}</span>
    </div>

    <h3 class="d-title">{{ card.title }}</h3>

    <div class="d-price-row">
      <div class="d-price">
        <span class="yen">¥</span>{{ card.price }}<span class="unit">/张 × {{ card.quantity }} 张，共 ¥{{ total }}</span>
      </div>
      <span class="badge blue">官方渠道</span>
    </div>

    <div v-if="card.weather" class="d-line">
      <span class="k">当地天气</span><span>{{ card.weather }}</span>
    </div>

    <div v-if="card.reasons && card.reasons.length" class="d-block">
      <div class="k">为什么提醒你</div>
      <ul>
        <li v-for="r in card.reasons" :key="r">{{ r }}</li>
      </ul>
    </div>

    <div v-if="card.alternatives && card.alternatives.length" class="d-block">
      <div class="k">参考对比</div>
      <ul>
        <li v-for="a in card.alternatives" :key="a">{{ a }}</li>
      </ul>
    </div>

    <div v-if="actionable" class="d-actions">
      <button class="btn ghost" @click="emit('reject', card)">不要了</button>
      <button class="btn green grow" @click="emit('confirm', card)">就要它，帮我订</button>
    </div>
    <div v-else class="d-over">这张已经失效了</div>
  </div>
</template>

<style scoped>
.d-card {
  background: #fff;
  border: 1px solid #cdeeda;
  border-radius: 16px;
  padding: 16px;
  margin-bottom: 12px;
  box-shadow: 0 1px 2px rgba(16, 24, 40, 0.04), 0 6px 22px rgba(20, 160, 107, 0.14);
}
.d-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}
.d-pill {
  background: var(--green-soft);
  color: var(--green);
  font-weight: 700;
  font-size: 13px;
  padding: 3px 10px;
  border-radius: 999px;
}
.d-count {
  font-size: 13px;
  color: var(--amber);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.d-title {
  font-size: 17px;
  line-height: 1.4;
  margin-bottom: 10px;
}
.d-price-row {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 6px;
}
.d-price {
  font-size: 26px;
  font-weight: 700;
}
.d-price .yen {
  font-size: 15px;
  font-weight: 600;
  margin-right: 1px;
}
.d-price .unit {
  font-size: 12px;
  font-weight: 400;
  color: var(--text-3);
  margin-left: 6px;
}
.d-line {
  font-size: 13px;
  color: var(--text-2);
  margin-top: 4px;
}
.d-line .k {
  color: var(--text-3);
  margin-right: 8px;
}
.d-block {
  margin-top: 10px;
  background: var(--bg);
  border-radius: 10px;
  padding: 9px 11px;
}
.d-block .k {
  font-size: 12px;
  color: var(--text-3);
  margin-bottom: 4px;
}
.d-block li {
  font-size: 12.5px;
  color: var(--text-2);
  line-height: 1.55;
  word-break: break-word;
}
.d-actions {
  display: flex;
  gap: 10px;
  margin-top: 14px;
}
.d-actions .btn { padding: 11px 16px; }
.d-actions .grow { flex: 1; }
.d-over {
  margin-top: 12px;
  font-size: 13px;
  color: var(--text-3);
  text-align: center;
}
</style>
