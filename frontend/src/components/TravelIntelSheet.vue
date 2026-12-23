<script setup>
import { computed } from 'vue'

const props = defineProps({
  order: { type: Object, required: true },
  intel: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
})
const emit = defineEmits(['close'])

const asObj = (value) => (value && typeof value === 'object' ? value : {})
const dest = computed(() => asObj(props.intel && props.intel.destination))
const origin = computed(() => asObj(props.intel && props.intel.origin))
const weather = computed(() => asObj(dest.value.weather))
const forecast = computed(() => asObj(weather.value.forecast))
const air = computed(() => asObj(weather.value.air_quality))
const metar = computed(() => asObj(dest.value.metar))
const taf = computed(() => asObj(dest.value.taf))
const transfer = computed(() => asObj(props.intel && props.intel.ground_transfer))
const transferRoute = computed(() => asObj(transfer.value.route))
const holiday = computed(() => asObj(props.intel && props.intel.holiday))
const fx = computed(() => asObj(props.intel && props.intel.fx))
const flightStatus = computed(() => asObj(props.intel && props.intel.flight_status))
const flightStates = computed(() => {
  const list = flightStatus.value.states
  return Array.isArray(list) ? list : []
})
const sources = computed(() => {
  const list = props.intel && props.intel.sources
  return Array.isArray(list) ? list : []
})
const destLocal = computed(() => asObj(dest.value.local_time))
const originLocal = computed(() => asObj(origin.value.local_time))
const destAirport = computed(() => asObj(dest.value.airport))
</script>

<template>
<div v-if="order" class="sheet-mask" @click.self="emit('close')">
  <div class="sheet insight-sheet" role="dialog" aria-modal="true" aria-label="实时出行情报">
    <div class="sheet-head">
      <h2>🛰️ 实时出行情报</h2>
      <button class="x" aria-label="关闭实时出行情报" @click="emit('close')">✕</button>
    </div>
    <p class="ins-sub">{{ order.target }} · 免 Key / 复用已有 Key 公开数据源</p>

    <div v-if="loading && !intel" class="r-empty">正在查询天气、机场气象与地面交通…</div>
    <p v-else-if="error" class="err">{{ error }}</p>
    <template v-else-if="intel">
      <div class="ai-source-chip">来源：{{ sources.join(' · ') || '公开数据源' }}</div>

      <div class="ins-block">
        <div class="ins-block-title">目的地天气与空气</div>
        <div class="ai-kv">
          <span v-if="dest.city">目的地 {{ dest.city }}</span>
          <span v-if="weather.brief">天气 {{ weather.brief }}</span>
          <span v-if="forecast.precipitation_probability != null">降水概率 {{ forecast.precipitation_probability }}%</span>
          <span v-if="forecast.wind_speed_max != null">风速 {{ forecast.wind_speed_max }} km/h</span>
        </div>
        <p v-if="air.pm2_5 != null || air.us_aqi != null" class="form-hint">
          空气质量：PM2.5 {{ air.pm2_5 ?? '—' }} · US AQI {{ air.us_aqi ?? '—' }}（{{ air.level || '未知' }}）
        </p>
        <p v-if="!weather.brief && !air.pm2_5" class="form-hint">暂未获取到目的地天气（可能超出预报范围或数据源暂不可用）</p>
      </div>

      <div v-if="destAirport.name || metar.raw || taf.raw" class="ins-block">
        <div class="ins-block-title">机场与航空气象</div>
        <p v-if="destAirport.name" class="form-hint">
          {{ destAirport.name }}<template v-if="destAirport.iata">（{{ destAirport.iata }}<template v-if="destAirport.icao"> / {{ destAirport.icao }}</template>）</template>
          <template v-if="destLocal.local_time"> · 当地 {{ destLocal.local_time }}</template>
          <template v-if="originLocal.local_time"> · 出发地当地 {{ originLocal.local_time }}</template>
        </p>
        <p v-if="metar.raw" class="intel-raw"><b>METAR</b> {{ metar.raw }}</p>
        <p v-if="taf.raw" class="intel-raw"><b>TAF</b> {{ taf.raw }}</p>
        <p v-if="flightStatus.count != null" class="form-hint">
          附近航班动态：{{ flightStatus.count }} 架<template v-if="flightStates.length"> · 如 {{ flightStates[0].callsign || flightStates[0].icao24 }}</template>
        </p>
      </div>

      <div v-if="transferRoute.distance_km != null" class="ins-block">
        <div class="ins-block-title">机场 ↔ 市区接驳</div>
        <p class="form-hint">
          {{ transfer.city }} 机场到市区约 {{ transferRoute.distance_km }} km
          <template v-if="transferRoute.duration_minutes"> · 驾车约 {{ transferRoute.duration_minutes }} 分钟</template>
          （{{ transferRoute.source_label || '高德地图' }}，实时路况以实际为准）
        </p>
      </div>

      <div v-if="holiday.date" class="ins-block">
        <div class="ins-block-title">节假日提示</div>
        <p class="form-hint">{{ holiday.date }} · {{ holiday.local_name || holiday.name }}（{{ holiday.source_label || 'Nager.Date' }}）</p>
      </div>

      <div v-if="fx.rate != null" class="ins-block">
        <div class="ins-block-title">汇率参考</div>
        <p class="form-hint">
          1 {{ fx.base }} ≈ {{ fx.rate }} {{ fx.quote }}
          <template v-if="fx.converted != null"> · {{ fx.amount }} {{ fx.base }} ≈ {{ fx.converted }} {{ fx.quote }}</template>
          （{{ fx.source_label || fx.source }}）
        </p>
      </div>

      <p class="ins-tip">{{ intel.disclaimer || '外部公开信息仅作行程辅助，请以官方最新发布为准' }}</p>
    </template>
    <p v-else class="r-empty">暂无实时情报</p>
  </div>
</div>
</template>

<style scoped>
.intel-raw {
  margin: 4px 0;
  padding: 7px 9px;
  border-radius: 8px;
  background: var(--primary-soft);
  color: var(--text-2);
  font-size: 12px;
  line-height: 1.5;
  word-break: break-word;
}
</style>
