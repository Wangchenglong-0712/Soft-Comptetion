<script setup>
const props = defineProps({
  weekly: { type: Object, default: null },
  actions: { type: Array, default: () => [] },
  logs: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  busyId: { type: String, default: '' },
  error: { type: String, default: '' },
})
const emit = defineEmits([
  'close',
  'refresh',
  'accept-observation',
  'dismiss-observation',
  'undo-action',
  'copy-draft',
])

const actionStatusLabel = (status) => (status === 'undone' ? '已撤销' : '已完成')
const logModeLabel = (log) => {
  if (log.mode === 'cloud') return '云端判断'
  if (log.mode === 'fallback') return '云端降级·本地判断'
  return '本地判断'
}
const percent = (rate) => `${Math.round(Number(rate || 0) * 100)}%`
</script>

<template>
  <div class="sheet-mask" @click.self="emit('close')">
    <div class="sheet" role="dialog" aria-modal="true" aria-label="AI 值守室">
      <div class="sheet-head">
        <h2>✨ AI 值守室</h2>
        <button class="x" aria-label="关闭 AI 值守室" @click="emit('close')">✕</button>
      </div>
      <p class="data-tip">每周复盘、AI 可逆小代办与值守日志都在这里：所有 AI 判断与自主动作都可核对、可撤销；改单/确认卡片/付款始终需要你本人操作。</p>
      <p v-if="error" class="err">{{ error }}</p>
      <div class="hub-toolbar">
        <button class="btn ghost small" type="button" :disabled="loading" @click="emit('refresh')">{{ loading ? '刷新中…' : '刷新全部' }}</button>
      </div>

      <section class="hub-block" data-testid="weekly-review-block">
        <h3>📊 每周等待复盘</h3>
        <div v-if="loading && !weekly" class="r-empty">正在汇总…</div>
        <template v-else-if="weekly">
          <div class="hub-period">{{ weekly.period.start_local }} ~ {{ weekly.period.end_local }} · 近 {{ weekly.period.days }} 天</div>
          <div class="hub-grid">
            <div><span>本周巡检</span><b>{{ weekly.activity.polls }}</b></div>
            <div><span>生成决策卡</span><b>{{ weekly.activity.cards.total }}</b></div>
            <div><span>卡片确认率</span><b>{{ percent(weekly.activity.confirm_rate) }}</b></div>
            <div><span>本周实付</span><b>¥{{ weekly.activity.paid_total }}</b></div>
            <div><span>AI 值守回合</span><b>{{ weekly.ai_watch.rounds }}</b></div>
            <div><span>策略建议已采纳</span><b>{{ weekly.strategy_proposals.accepted }}</b></div>
            <div><span>AI 小代办</span><b>{{ weekly.auto_actions.done }} 件（撤销 {{ weekly.auto_actions.undone }}）</b></div>
            <div><span>累计估算已省</span><b>¥{{ (weekly.all_time && weekly.all_time.saved_total) || 0 }}</b></div>
          </div>
          <ul v-if="(weekly.insights || []).length" class="hub-insights">
            <li v-for="(text, idx) in weekly.insights" :key="idx">{{ text }}</li>
          </ul>
          <div v-if="(weekly.top_blockers || []).length" class="hub-blockers">
            <b>本周未命中主因</b>
            <div v-for="b in weekly.top_blockers" :key="b.outcome" class="hub-blocker">
              <span>{{ b.label }} ×{{ b.count }}</span>
              <em>{{ b.advice }}</em>
            </div>
          </div>
          <div v-if="(weekly.preference_observations || []).length" class="hub-obs">
            <b>AI 从你的改单行为学到的偏好线索</b>
            <div v-for="obs in weekly.preference_observations" :key="obs.id" class="hub-obs-item">
              <div class="hub-obs-top">
                <span class="hub-obs-badge" :class="obs.status">{{ obs.status === 'pending' ? '待确认' : obs.status === 'accepted' ? '已采纳' : '已忽略' }}</span>
                <b>{{ obs.title }}</b>
              </div>
              <p>{{ obs.summary }}</p>
              <div v-if="obs.status === 'pending'" class="hub-obs-actions">
                <button class="btn ghost small" type="button" :disabled="busyId === 'obs:' + obs.id" @click="emit('dismiss-observation', obs)">忽略</button>
                <button class="btn primary small" type="button" :disabled="busyId === 'obs:' + obs.id" @click="emit('accept-observation', obs)">采纳为偏好</button>
              </div>
            </div>
          </div>
          <p class="hub-disclaimer">{{ weekly.disclaimer }}</p>
        </template>
      </section>

      <section class="hub-block" data-testid="ai-actions-block">
        <h3>🤖 AI 可逆小代办</h3>
        <p class="hub-hint">新建委托默认开启「助手代办」：AI 会自动生成值守计划、整理价格提醒要点与备选摘要、写策略草稿/搭子消息草稿、付款后补充清单项；每件都留回执且可一键撤销，改单/确认/付款始终由你本人操作。</p>
        <div v-if="!actions.length" class="r-empty">还没有 AI 小代办记录</div>
        <div v-for="action in actions" :key="action.id" class="hub-action" :class="{ undone: action.status === 'undone' }">
          <div class="hub-action-top">
            <b>{{ action.title }}</b>
            <span class="hub-obs-badge" :class="action.status">{{ actionStatusLabel(action.status) }}</span>
          </div>
          <p>{{ action.summary }}</p>
          <div v-if="action.action_type === 'share_message_draft' && action.payload && action.payload.text" class="hub-draft">
            <div>{{ action.payload.text }}</div>
            <button class="btn ghost small" type="button" @click="emit('copy-draft', action.payload.text)">复制草稿</button>
          </div>
          <div class="hub-action-foot">
            <span class="hub-time">{{ action.created_at_local }}<template v-if="action.undone_at_local"> · 撤销于 {{ action.undone_at_local }}</template></span>
            <button
              v-if="action.status === 'done'"
              class="btn ghost small"
              type="button"
              :disabled="busyId === 'action:' + action.id"
              @click="emit('undo-action', action)"
            >{{ busyId === 'action:' + action.id ? '撤销中…' : '撤销' }}</button>
          </div>
        </div>
      </section>

      <section class="hub-block" data-testid="watch-logs-block">
        <h3>🛰️ AI 值守日志</h3>
        <p class="hub-hint">每轮 AI 值守回合的判断记录：看到了什么、决定打扰还是静默、为什么这样判断（硬性命中仍由规则即时提醒）。</p>
        <div v-if="!logs.length" class="r-empty">还没有值守回合日志</div>
        <div v-for="log in logs" :key="log.id" class="hub-log">
          <div class="hub-log-top">
            <b>#{{ log.order_id || '—' }} · {{ log.action_label || log.action }}</b>
            <span class="hub-time">{{ log.created_at_local }} · {{ logModeLabel(log) }}</span>
          </div>
          <div class="hub-log-summary">{{ log.summary }}</div>
          <div class="hub-log-reason">{{ log.reason }}</div>
          <div class="hub-log-meta">触发：{{ log.trigger }}<template v-if="log.detail && log.detail.source"> · 来源 {{ log.detail.source }}</template></div>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.hub-toolbar { display: flex; justify-content: flex-end; margin: 6px 0 4px; }
.hub-block { margin-top: 12px; border-top: 1px solid var(--line); padding-top: 10px; }
.hub-block h3 { font-size: 13.5px; margin-bottom: 6px; }
.hub-period { font-size: 11.5px; color: var(--text-3); margin-bottom: 6px; }
.hub-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
.hub-grid > div { background: #f8fafc; border-radius: 10px; padding: 7px 9px; display: flex; flex-direction: column; gap: 2px; }
.hub-grid span { font-size: 11px; color: var(--text-3); }
.hub-grid b { font-size: 13px; }
.hub-insights { margin: 8px 0 0; padding-left: 18px; font-size: 12px; color: var(--text-2); line-height: 1.55; }
.hub-blockers { margin-top: 8px; font-size: 12px; }
.hub-blocker { background: #fff7ed; border-radius: 9px; padding: 7px 9px; margin-top: 5px; display: flex; flex-direction: column; gap: 2px; }
.hub-blocker span { font-weight: 600; color: #9a3412; }
.hub-blocker em { font-style: normal; color: var(--text-2); font-size: 11.5px; line-height: 1.45; }
.hub-obs { margin-top: 10px; font-size: 12px; }
.hub-obs-item { background: #eef4ff; border-radius: 10px; padding: 8px 9px; margin-top: 6px; }
.hub-obs-top { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.hub-obs-badge { font-size: 10.5px; border-radius: 999px; padding: 1px 7px; background: #e0e7ff; color: #3730a3; }
.hub-obs-badge.accepted, .hub-obs-badge.done { background: #ecfdf5; color: #047857; }
.hub-obs-badge.dismissed, .hub-obs-badge.undone { background: #f1f5f9; color: #64748b; }
.hub-obs-item p, .hub-action p { font-size: 11.5px; color: var(--text-2); line-height: 1.5; margin-top: 4px; }
.hub-obs-actions { display: flex; gap: 8px; justify-content: flex-end; margin-top: 6px; }
.hub-disclaimer, .hub-hint { font-size: 11px; color: var(--text-3); line-height: 1.45; margin-top: 5px; }
.hub-action { background: #f8fafc; border-radius: 10px; padding: 8px 9px; margin-top: 7px; }
.hub-action.undone { opacity: 0.72; }
.hub-action-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 6px; font-size: 12.5px; }
.hub-draft { margin-top: 6px; background: #fff; border: 1px solid var(--line); border-radius: 8px; padding: 7px 8px; font-size: 12px; line-height: 1.5; }
.hub-draft .btn { margin-top: 6px; }
.hub-action-foot { display: flex; justify-content: space-between; align-items: center; margin-top: 6px; }
.hub-time { font-size: 11px; color: var(--text-3); }
.hub-log { background: #f8fafc; border-radius: 10px; padding: 8px 9px; margin-top: 7px; }
.hub-log-top { display: flex; justify-content: space-between; gap: 6px; align-items: center; font-size: 12px; }
.hub-log-summary { font-size: 12px; color: var(--text); line-height: 1.5; margin-top: 3px; }
.hub-log-reason { font-size: 11.5px; color: var(--text-2); line-height: 1.5; margin-top: 2px; }
.hub-log-meta { font-size: 10.5px; color: var(--text-3); margin-top: 2px; }
</style>
