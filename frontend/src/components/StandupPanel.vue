<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  standup: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  replyBusy: { type: Boolean, default: false },
  replyResult: { type: Object, default: null },
  error: { type: String, default: '' },
  busyId: { type: String, default: '' },
})
const emit = defineEmits([
  'generate-brief',
  'reply',
  'confirm-proposal',
  'reject-proposal',
  'accept-strategy',
  'reject-strategy',
  'undo-action',
])

const draft = ref('')
const brief = computed(() => (props.standup && props.standup.brief) || null)
const watchLogs = computed(() => ((props.standup && props.standup.watch_logs) || []).slice(0, 4))
const autoActions = computed(() => ((props.standup && props.standup.auto_actions) || []).slice(0, 3))
const strategyProposals = computed(() => (props.standup && props.standup.strategy_proposals) || [])
const pendingProposals = computed(() => (props.standup && props.standup.pending_proposals) || [])
const quickPrompts = computed(() => (props.standup && props.standup.quick_prompts) || [])
const sessionId = computed(() => (props.standup && props.standup.session_id) || '')
const replyProposals = computed(() => (props.replyResult && props.replyResult.proposals) || [])

const sourceLabel = computed(() => {
  if (!brief.value) return '每天自动汇总你的委托状态、AI 值守判断与建议'
  if (brief.value.source === 'cloud_llm') return '云端 AI 叙述 · 事实数字已校验'
  if (brief.value.mode === 'fallback') return '本地简报（云端降级）'
  return '本地端侧简报'
})
const ordersPreview = computed(() => ((brief.value && brief.value.orders) || []).slice(0, 4))

const actionClass = (action) =>
  `st-log-${action === 'strategy_proposal' ? 'strategy' : action === 'card_advice' ? 'card' : action === 'notify' ? 'notify' : action === 'clarify' ? 'clarify' : 'silent'}`
const modeLabel = (log) => {
  if (!log) return ''
  if (log.mode === 'cloud' || (log.detail && log.detail.mode === 'cloud')) return 'AI 云端决策'
  if (log.mode === 'fallback' || (log.detail && log.detail.mode === 'fallback')) return '云端降级·本地判断'
  return '本地判断'
}

function submitReply(text) {
  const clean = String(text ?? draft.value ?? '').trim()
  if (!clean || props.replyBusy) return
  emit('reply', clean)
  draft.value = ''
}
function sendDraft() {
  submitReply(draft.value)
}
</script>

<template>
  <section class="standup-panel" aria-label="AI 值守站会" data-testid="ai-standup-panel">
    <div class="st-brief">
      <div class="st-brief-head">
        <div>
          <div class="st-title">✨ AI 值守站会</div>
          <div class="st-sub">{{ brief ? (brief.generated_at_local || '') + ' · ' + sourceLabel : sourceLabel }}</div>
        </div>
        <button class="st-btn" type="button" :disabled="loading" @click="emit('generate-brief')">
          {{ loading ? '生成中…' : (brief ? '刷新简报' : '生成简报') }}
        </button>
      </div>
      <template v-if="brief">
        <div class="st-headline">{{ brief.headline }}</div>
        <p class="st-summary">{{ brief.summary }}</p>
        <ul v-if="ordersPreview.length" class="st-orders">
          <li v-for="item in ordersPreview" :key="item.order_id">
            <b>#{{ item.order_id }} {{ item.target }}</b>
            <span class="st-status">{{ item.status_label }}</span>
            <div class="st-note">{{ item.ai_note || item.suggestion }}</div>
          </li>
        </ul>
        <ul v-if="(brief.suggestions || []).length" class="st-suggestions">
          <li v-for="(s, idx) in brief.suggestions" :key="idx">{{ s }}</li>
        </ul>
      </template>
      <p v-else class="st-empty">还没有今日简报：点「生成简报」或等每日定时汇总，AI 会主动整理给你。</p>
    </div>

    <div v-if="autoActions.length" class="st-block" data-testid="standup-ai-actions">
      <div class="st-block-title">AI 已代办（可撤销，不涉及改单/付款）</div>
      <div v-for="action in autoActions" :key="action.id" class="st-action">
        <div class="st-action-top">
          <b>{{ action.action_label || 'AI 代办' }} · {{ action.title }}</b>
          <span class="st-action-time">{{ action.created_at_local }}</span>
        </div>
        <p>{{ action.summary }}</p>
        <div class="st-proposal-actions">
          <button
            class="st-mini ghost"
            type="button"
            :disabled="busyId === 'action:' + action.id"
            @click="emit('undo-action', action)"
          >{{ busyId === 'action:' + action.id ? '撤销中…' : '撤销' }}</button>
        </div>
      </div>
    </div>

    <div v-if="watchLogs.length" class="st-block">
      <div class="st-block-title">AI 值守动态（最近 {{ watchLogs.length }} 轮）</div>
      <div v-for="log in watchLogs" :key="log.id" class="st-log">
        <div class="st-log-top">
          <span class="st-log-badge" :class="actionClass(log.action)">{{ log.action_label || log.action }}</span>
          <span class="st-log-time">{{ log.created_at_local }} · {{ modeLabel(log) }}</span>
        </div>
        <div class="st-log-summary">{{ log.summary }}</div>
        <div v-if="log.reason" class="st-log-reason">依据：{{ log.reason }}</div>
      </div>
    </div>

    <div v-if="strategyProposals.length" class="st-block">
      <div class="st-block-title">AI 策略调整建议（待你确认）</div>
      <div v-for="p in strategyProposals" :key="p.id" class="st-proposal">
        <b>{{ p.title }}</b>
        <p>{{ p.summary }}</p>
        <div class="st-proposal-actions">
          <button class="st-mini ghost" type="button" @click="emit('reject-strategy', p)">忽略</button>
          <button class="st-mini primary" type="button" @click="emit('accept-strategy', p)">采纳改单</button>
        </div>
      </div>
    </div>

    <div v-if="pendingProposals.length" class="st-block">
      <div class="st-block-title">站会待确认方案</div>
      <div v-for="p in pendingProposals" :key="p.proposal_id" class="st-proposal">
        <b>{{ p.summary }}</b>
        <div class="st-proposal-actions">
          <button
            class="st-mini ghost"
            type="button"
            @click="emit('reject-proposal', { sessionId, proposalId: p.proposal_id })"
          >忽略</button>
          <button
            class="st-mini primary"
            type="button"
            @click="emit('confirm-proposal', { sessionId, proposalId: p.proposal_id })"
          >确认执行</button>
        </div>
      </div>
    </div>

    <div class="st-reply-box">
      <div class="st-block-title">直接跟站会说话（改单只出待确认方案）</div>
      <div v-if="quickPrompts.length" class="st-quick">
        <button
          v-for="prompt in quickPrompts"
          :key="prompt"
          type="button"
          class="st-chip"
          :disabled="replyBusy"
          @click="submitReply(prompt)"
        >{{ prompt }}</button>
      </div>
      <div class="st-reply-row">
        <input
          v-model="draft"
          class="st-reply-input"
          type="text"
          maxlength="300"
          placeholder="例如：把预算改成 900 / 为什么还没蹲到"
          @keyup.enter="sendDraft"
        />
        <button class="st-btn primary" type="button" :disabled="replyBusy || !draft.trim()" @click="sendDraft">
          {{ replyBusy ? '思考中…' : '发送' }}
        </button>
      </div>
      <p v-if="error" class="st-error">{{ error }}</p>
      <div v-if="replyResult" class="st-reply-result">
        <div class="st-reply-label">AI 站会回复 · {{ replyResult.mode === 'cloud' ? '云端' : (replyResult.fallback_reason ? '本地降级' : '本地') }}</div>
        <p>{{ replyResult.reply }}</p>
        <div v-if="replyProposals.length" class="st-reply-proposals">
          <div v-for="p in replyProposals" :key="p.proposal_id" class="st-proposal">
            <b>{{ p.summary }}</b>
            <div class="st-proposal-actions">
              <button
                class="st-mini ghost"
                type="button"
                @click="emit('reject-proposal', { sessionId: replyResult.session_id || sessionId, proposalId: p.proposal_id })"
              >忽略</button>
              <button
                class="st-mini primary"
                type="button"
                @click="emit('confirm-proposal', { sessionId: replyResult.session_id || sessionId, proposalId: p.proposal_id })"
              >确认执行</button>
            </div>
          </div>
        </div>
        <div v-if="replyResult.clarification && replyResult.clarification.needs_input && (replyResult.clarification.questions || []).length" class="st-log-reason">
          还需补充：{{ replyResult.clarification.questions.join('；') }}
        </div>
      </div>
    </div>
    <p class="st-disclaimer">{{ (standup && standup.disclaimer) || 'AI 只给建议，关键操作需本人确认；不代付、不自动下单' }}</p>
  </section>
</template>

<style scoped>
.standup-panel {
  background: linear-gradient(135deg, #eef4ff, #f7f2ff);
  border: 1px solid #dbe6ff;
  border-radius: 16px;
  padding: 13px 14px;
  margin-bottom: 12px;
}
.st-brief-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; }
.st-title { font-size: 14px; font-weight: 700; color: #1e3a8a; }
.st-sub { font-size: 11.5px; color: var(--text-3); margin-top: 2px; }
.st-btn {
  flex: none; font-size: 12px; color: #2457c5; background: #fff;
  border: 1px solid #c7d8ff; border-radius: 999px; padding: 5px 11px;
}
.st-btn.primary { background: #2457c5; border-color: #2457c5; color: #fff; }
.st-btn:disabled { opacity: 0.6; }
.st-headline { font-size: 13.5px; font-weight: 600; margin-top: 9px; }
.st-summary { font-size: 12.5px; color: var(--text-2); line-height: 1.55; margin-top: 4px; }
.st-orders { list-style: none; margin: 8px 0 0; padding: 0; }
.st-orders li { font-size: 12.5px; padding: 6px 0; border-top: 1px solid rgba(36, 87, 197, 0.12); }
.st-status { font-size: 11px; color: var(--text-3); margin-left: 6px; }
.st-note { font-size: 12px; color: var(--text-2); line-height: 1.45; margin-top: 2px; }
.st-suggestions { margin: 8px 0 0; padding-left: 18px; font-size: 12px; color: var(--text-2); line-height: 1.5; }
.st-empty { font-size: 12.5px; color: var(--text-3); margin-top: 8px; }
.st-block { margin-top: 10px; padding-top: 9px; border-top: 1px dashed rgba(36, 87, 197, 0.2); }
.st-block-title { font-size: 12px; font-weight: 700; color: #1e3a8a; margin-bottom: 6px; }
.st-log { background: #fff; border-radius: 10px; padding: 8px 10px; margin-bottom: 6px; }
.st-log-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; }
.st-log-badge { font-size: 11px; font-weight: 700; padding: 1px 7px; border-radius: 999px; background: #eef2ff; color: #3730a3; }
.st-log-badge.st-log-strategy { background: #fff7ed; color: #c2410c; }
.st-log-badge.st-log-card { background: #ecfdf5; color: #047857; }
.st-log-badge.st-log-notify { background: #eff6ff; color: #1d4ed8; }
.st-log-badge.st-log-clarify { background: #fdf2f8; color: #be185d; }
.st-action { background: #fff; border-radius: 10px; padding: 8px 10px; margin-bottom: 6px; }
.st-action-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 6px; font-size: 12px; }
.st-action p { font-size: 11.5px; color: var(--text-2); line-height: 1.5; margin: 3px 0 0; }
.st-action-time { font-size: 10.5px; color: var(--text-3); flex: none; }
.st-log-time { font-size: 10.5px; color: var(--text-3); }
.st-log-summary { font-size: 12px; color: var(--text); line-height: 1.5; margin-top: 3px; }
.st-log-reason { font-size: 11px; color: var(--text-3); line-height: 1.45; margin-top: 2px; }
.st-proposal { background: #fff; border-radius: 10px; padding: 8px 10px; margin-bottom: 6px; font-size: 12px; }
.st-proposal b { display: block; font-size: 12.5px; }
.st-proposal p { font-size: 11.5px; color: var(--text-2); line-height: 1.5; margin: 3px 0 0; }
.st-proposal-actions { display: flex; gap: 8px; justify-content: flex-end; margin-top: 6px; }
.st-mini { font-size: 11.5px; border-radius: 999px; padding: 4px 10px; border: 1px solid #c7d8ff; background: #fff; color: #2457c5; }
.st-mini.primary { background: #2457c5; border-color: #2457c5; color: #fff; }
.st-mini.ghost { color: var(--text-3); border-color: var(--line); }
.st-reply-box { margin-top: 10px; padding-top: 9px; border-top: 1px dashed rgba(36, 87, 197, 0.2); }
.st-quick { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 7px; }
.st-chip { font-size: 11.5px; border: 1px solid #c7d8ff; background: #fff; color: #2457c5; border-radius: 999px; padding: 4px 9px; }
.st-reply-row { display: flex; gap: 7px; }
.st-reply-input { flex: 1; min-width: 0; border: 1px solid #c7d8ff; border-radius: 10px; padding: 8px 10px; font-size: 12.5px; background: #fff; }
.st-error { color: var(--red); font-size: 12px; margin-top: 5px; }
.st-reply-result { margin-top: 8px; background: #fff; border-radius: 10px; padding: 8px 10px; font-size: 12px; }
.st-reply-label { font-size: 11px; color: var(--text-3); margin-bottom: 3px; }
.st-reply-result p { line-height: 1.55; white-space: pre-wrap; }
.st-reply-proposals { margin-top: 6px; }
.st-disclaimer { font-size: 10.5px; color: var(--text-3); margin-top: 7px; line-height: 1.4; }
</style>
