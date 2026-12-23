<script setup>
import { SOURCE_LABEL } from '../utils/options'

defineProps({
  order: { type: Object, required: true },
  plan: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
  imageName: { type: String, default: '' },
})
const notes = defineModel('notes', { type: String, default: '' })
const emit = defineEmits(['close', 'image-change', 'generate'])
</script>

<template>
<!-- P2-2 多模态 AI 行程规划弹层 -->
<div v-if="order" class="sheet-mask" @click.self="emit('close')">
  <div class="sheet insight-sheet" role="dialog" aria-modal="true" aria-label="AI 行程规划">
    <div class="sheet-head">
      <h2>🧭 AI 行程规划</h2>
      <button class="x" aria-label="关闭" @click="emit('close')">✕</button>
    </div>
    <p class="ins-sub">{{ order.target }}</p>
    <div class="form-block compact">
      <textarea
        v-model="notes"
        class="ai-draft-input"
        rows="2"
        maxlength="500"
        placeholder="补充备注：住哪里、和谁去、想吃什么…（可选）"
      ></textarea>
      <div class="ai-draft-row">
        <label class="ai-file-btn">
          📷 上传截图
          <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" @change="emit('image-change', $event)" />
        </label>
        <span v-if="imageName" class="ai-file-name">{{ imageName }}</span>
        <button class="btn primary small" :disabled="loading" @click="emit('generate')">
          {{ loading ? 'AI 规划中…' : '生成 AI 行程规划' }}
        </button>
      </div>
    </div>
    <p v-if="error" class="err">{{ error }}</p>
    <div v-if="loading && !plan" class="r-empty">正在规划…</div>
    <template v-else-if="plan">
      <div class="ai-source-chip">
        {{ SOURCE_LABEL[plan.plan.source] || plan.plan.source }} · {{ plan.plan.model }}
        <template v-if="plan.image_used"> · 已识别图片</template>
      </div>
      <div class="ins-summary">{{ plan.plan.summary }}</div>
      <div class="ai-kv">
        <span v-if="plan.facts.flight_no">航班 {{ plan.facts.flight_no }}</span>
        <span v-if="plan.facts.depart_time">起飞 {{ plan.facts.depart_time }}</span>
        <span v-if="plan.facts.weather">天气 {{ plan.facts.weather }}</span>
        <span v-if="plan.facts.distance_km">直线距离约 {{ plan.facts.distance_km }} km</span>
      </div>
      <p v-if="plan.facts.map_note" class="form-hint">{{ plan.facts.map_note }}</p>
      <p
        v-if="plan.facts.live_intel && (plan.facts.live_intel.sources || []).length"
        class="form-hint"
      >已接入实时情报：{{ (plan.facts.live_intel.sources || []).join(' · ') }}</p>
      <p v-if="plan.image_note" class="ai-draft-meta warn">{{ plan.image_note }}</p>
      <div class="ins-block">
        <div class="ins-block-title">行程时间线</div>
        <div v-for="(item, idx) in plan.plan.timeline || []" :key="idx" class="trip-item">
          <span class="trip-time">{{ item.time }}</span>
          <div>
            <b>{{ item.title }}</b>
            <p>{{ item.detail }}</p>
          </div>
        </div>
      </div>
      <div v-if="(plan.plan.tips || []).length" class="ins-block">
        <div class="ins-block-title">AI 建议</div>
        <ul class="ai-tips">
          <li v-for="(t, i) in plan.plan.tips" :key="i">{{ t }}</li>
        </ul>
      </div>
      <div v-if="(plan.plan.checklist_additions || []).length" class="ins-block">
        <div class="ins-block-title">建议加入出行清单</div>
        <div class="ai-kv">
          <span v-for="(c, i) in plan.plan.checklist_additions" :key="i">＋ {{ c }}</span>
        </div>
      </div>
      <p class="ins-tip">{{ plan.disclaimer }}</p>
    </template>
    <p v-else class="r-empty">还没有行程规划，填写备注或上传截图后点「生成 AI 行程规划」</p>
  </div>
</div>
</template>
