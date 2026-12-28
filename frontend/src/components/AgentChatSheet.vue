<script setup>
import { nextTick, onMounted, onUnmounted, ref } from 'vue'
import { api, streamAgentRun, transcribeVoice } from '../api'
import {
  appendTranscript,
  canRecordAudio,
  createVoiceRecognizer,
  createWavRecorder,
  isSpeechSynthesisSupported,
  normalizeTranscript,
  resolveVoiceSupport,
  speakText,
  stopSpeaking,
  voiceErrorMessage,
  voiceSupportMessage,
} from '../utils/voice'

const emit = defineEmits(['close', 'changed'])

const SESSION_KEY = 'ww_agent_session_v1'
const TOOL_LABELS = {
  list_orders: '查询委托列表',
  get_order: '查看委托详情',
  get_decision_card: '查看决策卡',
  list_pending_cards: '待确认决策卡',
  get_price_forecast: '预测蹲守时机',
  get_wait_insight: '等待体检',
  get_price_trend: '价格走势',
  get_trip_reminder: '出行清单',
  plan_trip: '行程规划',
  get_preferences: '偏好记忆',
  get_share_consensus: '搭子共识',
  mediate_share_consensus: 'AI 搭子协调',
  search_my_history: '本地历史检索',
  probe_fare_total: 'AI 模拟下单核价',
  parse_order_request: '解析委托草稿',
  propose_create_order: '生成创建方案',
  propose_order_update: '生成改单方案',
  propose_activate_order: '生成开始盯守方案',
  propose_cancel_order: '生成取消方案',
  propose_apply_share_consensus: '生成共识改单方案',
  propose_reminder_item: '清单补充建议',
  create_order_draft: '创建委托草稿',
}
const ACTION_LABELS = {
  create_order: '创建委托并开始盯守',
  update_order: '修改委托条件',
  activate_order: '确认并开始盯守',
  cancel_order: '取消委托',
  apply_share_consensus: '按搭子共识改单',
  add_reminder_item: '添加到出行清单',
}
const WORKFLOW_LABELS = {
  concierge: '综合智能体',
  order_intake: '委托受理',
  watch_review: '蹲守复盘',
  trip_prep: '出行准备',
  bot: '飞书对话',
}
const PATCH_LABELS = {
  budget_max: '预算上限',
  quantity: '数量',
  valid_until: '有效期',
  date: '出发日期',
  date_start: '最早出发',
  date_end: '最晚出发',
  back_date: '回程日期',
  time_pref: '起飞时段',
  direct_only: '只要直飞',
  cabin: '舱等',
  airline: '航司',
  flight_no: '航班号',
  route: '航线',
  back_route: '回程航线',
  round_trip: '往返',
  legs: '多程行程',
  quiet_start: '免打扰开始',
  quiet_end: '免打扰结束',
  priority: '优先级',
  fare_tier: '票价档位',
  min_checked_baggage_kg: '行李额',
  refundable: '可退票',
  changeable: '可改签',
  arrive_before: '最晚到达',
  max_duration_hours: '最长时长',
}
const TIME_LABELS = { 早: '早班', 午: '午间', 晚: '晚班', 红眼: '红眼/凌晨' }
const CABIN_LABELS = { economy: '经济舱', business: '商务舱', first: '头等舱' }
const STATUS_LABELS = {
  draft: '草稿',
  watching: '蹲守中',
  triggered: '待确认',
  executing: '执行中',
  awaiting_payment: '待付款',
  executed: '已成交',
  cancelled: '已取消',
  expired: '已过期',
}
const QUICK_PROMPTS = [
  '我的委托',
  '预测一下时机',
  '为什么没蹲到，放宽什么条件好？',
  '看看出行清单',
  '帮我规划行程',
  '我上次福州飞成都的委托是什么',
]

const sessionId = ref('')
const messages = ref([])
const pendingProposals = ref([])
const input = ref('')
const busy = ref(false)
const busyId = ref('')
const busyStage = ref('')
const loading = ref(false)
const error = ref('')
const capabilities = ref(null)
const logEl = ref(null)
const voiceListening = ref(false)
const voiceTranscribing = ref(false)
const voiceSupported = ref(false)
const voiceHint = ref('')
const voiceReplyEnabled = ref(false)
const voiceReplySupported = ref(false)
let voiceRecognizer = null
let voiceRecorder = null
let localAsrAvailable = false

function speakReplyIfEnabled(text) {
  if (!voiceReplyEnabled.value) return
  if (typeof window === 'undefined') return
  speakText(window, text)
}

async function refreshVoiceSupport() {
  if (typeof window === 'undefined') return
  try {
    const res = await api.voiceStatus()
    localAsrAvailable = Boolean(res && res.local_asr && res.local_asr.available)
  } catch {
    localAsrAvailable = false
  }
  const info = resolveVoiceSupport(window, localAsrAvailable)
  voiceSupported.value = info.supported
  voiceHint.value = voiceSupportMessage(info)
}

function startLocalAgentVoice() {
  const recorder = createWavRecorder({
    win: window,
    maxSeconds: 15,
    onStart: () => {
      voiceListening.value = true
    },
    onError: (reason) => {
      voiceListening.value = false
      voiceRecorder = null
      if (reason !== 'aborted') error.value = voiceErrorMessage(reason)
    },
    onComplete: async (wav) => {
      voiceListening.value = false
      voiceTranscribing.value = true
      try {
        const res = await transcribeVoice(wav, 'zh-CN')
        const text = normalizeTranscript(res && res.text)
        if (!text) {
          error.value = voiceErrorMessage('no-speech')
          return
        }
        input.value = appendTranscript(input.value, text, 1000)
        if (!busy.value) await send()
      } catch (e) {
        error.value = e.message || '语音识别失败，请改用文字输入'
      } finally {
        voiceTranscribing.value = false
        voiceRecorder = null
      }
    },
  })
  voiceRecorder = recorder
  voiceListening.value = true
  if (!recorder.start()) {
    voiceListening.value = false
    voiceRecorder = null
  }
}

function toggleAgentVoice() {
  if (busy.value || voiceTranscribing.value) return
  if (voiceRecorder) {
    voiceRecorder.stop()
    return
  }
  if (voiceRecognizer) {
    voiceRecognizer.stop()
    voiceRecognizer = null
    voiceListening.value = false
    return
  }
  if (!voiceSupported.value || typeof window === 'undefined') {
    error.value = voiceHint.value || '当前浏览器不支持语音识别，请使用文字输入'
    return
  }
  if (localAsrAvailable && canRecordAudio(window)) {
    error.value = ''
    startLocalAgentVoice()
    return
  }
  let voiceHadResult = false
  let voiceHadError = false
  const rec = createVoiceRecognizer({
    win: window,
    onResult: (transcript) => {
      voiceHadResult = true
      input.value = appendTranscript(input.value, transcript, 1000)
    },
    onError: (reason) => {
      voiceHadError = true
      voiceListening.value = false
      error.value = voiceErrorMessage(reason)
    },
    onEnd: async () => {
      voiceListening.value = false
      if (voiceRecognizer === rec) voiceRecognizer = null
      if (voiceHadResult && !voiceHadError && input.value.trim() && !busy.value) await send()
    },
  })
  if (!rec.supported) {
    error.value = voiceHint.value || '当前浏览器不支持语音识别，请使用文字输入'
    return
  }
  error.value = ''
  const started = rec.start() === true
  voiceRecognizer = started ? rec : null
  voiceListening.value = started
}

function readStoredSession() {
  try {
    return localStorage.getItem(SESSION_KEY) || ''
  } catch {
    return ''
  }
}
async function startNewSession() {
  if (busy.value) return
  const old = sessionId.value
  if (old) {
    try {
      await api.agentCloseSession(old)
    } catch {
      /* 关闭旧会话失败不影响新对话 */
    }
  }
  storeSession('')
  messages.value = []
  pendingProposals.value = []
  error.value = ''
  input.value = ''
}
function storeSession(id) {
  sessionId.value = id || ''
  try {
    if (id) localStorage.setItem(SESSION_KEY, id)
    else localStorage.removeItem(SESSION_KEY)
  } catch {
    /* ignore */
  }
}
function nowTime() {
  return new Date().toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit' })
}
function toolLabel(name) {
  return TOOL_LABELS[name] || name || '工具'
}
function actionLabel(action) {
  return ACTION_LABELS[action] || action
}
function workflowLabel(id) {
  return WORKFLOW_LABELS[id] || id || ''
}
function modeLabelFor(metaOrCaps) {
  if (!metaOrCaps) return ''
  const mode = metaOrCaps.mode
  if (mode === 'cloud' || mode === 'cloud_llm') return '云端工具调用'
  if (mode === 'fallback') return '云端降级 · 本地规划'
  if (mode === 'local' || mode === 'local_planner') return '本地端侧规划'
  return mode || ''
}
function formatValue(key, value) {
  if (value === null || value === undefined || value === '') return '不限'
  if (key === 'direct_only') return String(value) === 'true' ? '是' : '否'
  if (key === 'time_pref') return TIME_LABELS[value] || value
  if (key === 'cabin') return CABIN_LABELS[value] || value
  if (key === 'budget_max' || key === 'quantity') return String(value)
  if (key === 'valid_until') {
    const text = String(value).replace('T', ' ')
    return text.slice(0, 16)
  }
  if (Array.isArray(value)) return `${value.length} 段行程`
  return String(value)
}
function proposalFields(p) {
  const payload = p.payload || {}
  const preview = p.preview || {}
  if (p.action === 'create_order') {
    const spec = payload.spec || {}
    const cond = spec.conditions || {}
    const dateText =
      cond.date ||
      (cond.date_start && cond.date_end ? `${cond.date_start} ~ ${cond.date_end}` : '') ||
      (Array.isArray(cond.legs) ? `${cond.legs.length} 段多程` : '未指定')
    const fields = [{ label: '目标', value: spec.target || cond.route || '—' }]
    if (cond.route) fields.push({ label: '航线', value: cond.route })
    fields.push({ label: '日期', value: dateText })
    fields.push({ label: '数量', value: `${spec.quantity ?? 1} 张` })
    fields.push({
      label: '预算',
      value: spec.budget_max != null ? `¥${spec.budget_max}` : '不限',
    })
    if (cond.time_pref) fields.push({ label: '时段', value: TIME_LABELS[cond.time_pref] || cond.time_pref })
    if (String(cond.direct_only) === 'true') fields.push({ label: '直飞', value: '只要直飞' })
    if (cond.cabin) fields.push({ label: '舱等', value: CABIN_LABELS[cond.cabin] || cond.cabin })
    if (cond.airline) fields.push({ label: '航司', value: cond.airline })
    if (cond.flight_no) fields.push({ label: '航班号', value: cond.flight_no })
    if (preview.source) fields.push({ label: '草稿来源', value: preview.source })
    return fields
  }
  if (p.action === 'update_order') {
    const changes = preview.changes || {}
    return Object.entries(changes).map(([key, pair]) => {
      const [oldValue, newValue] = Array.isArray(pair) ? pair : [null, pair]
      return {
        label: PATCH_LABELS[key] || key,
        value: `${formatValue(key, oldValue)} → ${formatValue(key, newValue)}`,
      }
    })
  }
  if (p.action === 'activate_order' || p.action === 'cancel_order') {
    const statusLabels = { draft: '草稿', watching: '蹲守中', triggered: '待确认', awaiting_payment: '待付款' }
    return [
      { label: '委托', value: `#${payload.order_id || preview.order_id || ''} ${preview.target || ''}`.trim() },
      { label: '当前状态', value: statusLabels[preview.status] || preview.status || '' },
    ]
  }
  if (p.action === 'apply_share_consensus') {
    const consensus = preview.consensus || {}
    const patch = consensus.patch || {}
    const fields = [
      { label: '委托', value: `#${payload.order_id || preview.order_id || ''} ${preview.target || ''}`.trim() },
    ]
    const changes = Object.entries(patch).map(([key, value]) => {
      const label = PATCH_LABELS[key] || key
      return `${label} → ${formatValue(key, value)}`
    })
    if (changes.length) fields.push({ label: '共识改动', value: changes.join('；') })
    if (consensus.budget_max != null) fields.push({ label: '共识预算', value: `¥${consensus.budget_max}` })
    if (consensus.conflicts && consensus.conflicts.length) {
      fields.push({ label: '需协调', value: consensus.conflicts.join('；') })
    }
    if (preview.advice) fields.push({ label: '建议', value: preview.advice })
    return fields
  }
  if (p.action === 'add_reminder_item') {
    const fields = [{ label: '委托', value: `#${payload.order_id || preview.order_id || ''} ${preview.target || ''}`.trim() }]
    fields.push({ label: '物品', value: payload.title || preview.title || '' })
    if (payload.note || preview.note) fields.push({ label: '理由', value: payload.note || preview.note })
    return fields
  }
  return []
}
function scrollToBottom() {
  nextTick(() => {
    if (logEl.value) logEl.value.scrollTop = logEl.value.scrollHeight
  })
}
function runToMessages(run) {
  const items = []
  if (run.input_text) {
    items.push({ role: 'user', text: run.input_text, at: run.created_at_local || '' })
  }
  items.push({
    role: 'assistant',
    text: run.reply || '',
    meta: {
      mode: run.mode,
      model: run.model,
      workflow: run.workflow,
      latency_ms: run.latency_ms,
      steps: run.steps || [],
      guardrails: run.guardrails,
      fallback_reason: run.fallback_reason,
    },
  })
  return items
}
async function loadSession({ silent = false } = {}) {
  const id = sessionId.value
  if (!id) return
  loading.value = true
  if (!silent) error.value = ''
  try {
    const data = await api.agentGetSession(id)
    const session = data.session || {}
    const collected = []
    for (const run of data.runs || []) collected.push(...runToMessages(run))
    messages.value = collected
    pendingProposals.value = session.pending_proposals || []
    scrollToBottom()
  } catch (e) {
    if (e.status === 404) {
      storeSession('')
      messages.value = []
      pendingProposals.value = []
    } else if (!silent) {
      error.value = e.message || '加载智能体会话失败'
    }
  } finally {
    loading.value = false
  }
}
async function send() {
  const text = input.value.trim()
  if (!text || busy.value) return
  error.value = ''
  input.value = ''
  stopSpeaking(typeof window !== 'undefined' ? window : null)
  messages.value.push({ role: 'user', text, at: nowTime() })
  messages.value.push({
    role: 'assistant',
    text: '',
    streaming: true,
    meta: null,
    clarification: null,
    at: nowTime(),
  })
  const msg = messages.value[messages.value.length - 1]
  busy.value = true
  busyStage.value = '智能体正在规划并调用工具…'
  scrollToBottom()
  try {
    const res = await streamAgentRun(
      {
        text,
        ...(sessionId.value ? { session_id: sessionId.value } : {}),
      },
      (event, data) => {
        if (event === 'status') {
          busyStage.value = data.message || '智能体正在规划并调用工具…'
        } else if (event === 'step') {
          const step = data.step || {}
          busyStage.value = `正在调用：${toolLabel(step.name)}`;
        } else if (event === 'meta') {
          msg.meta = {
            mode: data.mode,
            model: data.model,
            workflow: data.workflow,
            workflow_title: data.workflow_title,
            latency_ms: data.latency_ms,
            steps: data.steps || [],
            guardrails: data.guardrails,
            fallback_reason: data.fallback_reason,
          }
          msg.clarification = data.clarification || null
        } else if (event === 'delta') {
          msg.text += String((data && data.text) || '')
          scrollToBottom()
        } else if (event === 'delta_reset') {
          // 流式临时文本（如工具调用前的思考文本）被最终答复替换：清空后继续接收真实增量
          msg.text = ''
        } else if (event === 'done') {
          msg.text = data.reply || msg.text
          msg.meta = {
            mode: data.mode,
            model: data.model,
            workflow: data.workflow,
            workflow_title: data.workflow_title,
            latency_ms: data.latency_ms,
            steps: data.steps || [],
            guardrails: data.guardrails,
            fallback_reason: data.fallback_reason,
          }
          msg.clarification = data.clarification || null
          msg.streaming = false
        }
      }
    )
    if (!msg.text) msg.text = res.reply
    msg.meta = msg.meta || {
      mode: res.mode,
      model: res.model,
      workflow: res.workflow,
      workflow_title: res.workflow_title,
      latency_ms: res.latency_ms,
      steps: res.steps || [],
      guardrails: res.guardrails,
      fallback_reason: res.fallback_reason,
    }
    storeSession(res.session_id)
    const merged = [...pendingProposals.value]
    for (const proposal of res.proposals || []) {
      if (!merged.some((item) => item.proposal_id === proposal.proposal_id)) merged.push(proposal)
    }
    pendingProposals.value = merged
    if (res.reply) speakReplyIfEnabled(res.reply)
  } catch (e) {
    error.value = e.message || '智能体调用失败，请稍后再试'
    msg.streaming = false
    msg.error = true
    msg.text = `调用失败：${error.value}`
  } finally {
    busy.value = false
    busyStage.value = ''
    scrollToBottom()
  }
}
async function sendPrompt(text) {
  if (busy.value) return
  input.value = text
  await send()
}
async function confirmProposal(p) {
  if (busyId.value || !sessionId.value) return
  busyId.value = p.proposal_id
  error.value = ''
  try {
    const res = await api.agentConfirmProposal(sessionId.value, p.proposal_id)
    pendingProposals.value = pendingProposals.value.filter((item) => item.proposal_id !== p.proposal_id)
    messages.value.push({
      role: 'assistant',
      text: `✅ ${res.summary || '已确认执行'}`,
      notice: true,
      at: nowTime(),
    })
    emit('changed')
  } catch (e) {
    error.value = e.message || '执行方案失败'
    if (e.status === 404 || e.status === 409) {
      await loadSession({ silent: true })
    }
  } finally {
    busyId.value = ''
    scrollToBottom()
  }
}
async function rejectProposal(p) {
  if (busyId.value || !sessionId.value) return
  busyId.value = p.proposal_id
  error.value = ''
  try {
    await api.agentRejectProposal(sessionId.value, p.proposal_id)
    pendingProposals.value = pendingProposals.value.filter((item) => item.proposal_id !== p.proposal_id)
    messages.value.push({ role: 'assistant', text: '已忽略该方案，没有做任何修改。', notice: true, at: nowTime() })
  } catch (e) {
    error.value = e.message || '忽略方案失败'
    if (e.status === 404 || e.status === 409) await loadSession({ silent: true })
  } finally {
    busyId.value = ''
    scrollToBottom()
  }
}

onMounted(async () => {
  voiceReplySupported.value =
    typeof window !== 'undefined' && isSpeechSynthesisSupported(window)
  refreshVoiceSupport()
  try {
    capabilities.value = await api.agentCapabilities()
  } catch {
    /* 能力目录失败不阻塞聊天 */
  }
  const stored = readStoredSession()
  if (stored) {
    storeSession(stored)
    await loadSession()
  }
})

onUnmounted(() => {
  if (voiceRecorder) {
    try {
      voiceRecorder.cancel()
    } catch {
      /* ignore */
    }
    voiceRecorder = null
  }
  if (voiceRecognizer) {
    try {
      voiceRecognizer.stop()
    } catch {
      /* ignore */
    }
    voiceRecognizer = null
  }
  stopSpeaking(typeof window !== 'undefined' ? window : null)
})
</script>

<template>
  <div class="sheet-mask" @click.self="emit('close')">
    <div class="sheet agent-sheet" role="dialog" aria-modal="true" aria-label="AI 智能体">
      <div class="sheet-head agent-head">
        <div>
          <h2>✨ AI 智能体</h2>
          <p class="agent-sub">
            {{ capabilities ? modeLabelFor(capabilities) : '正在确认运行模式…' }} · 自主规划并调用工具，修改类操作必须由你确认
          </p>
        </div>
        <div class="agent-head-actions">
          <button class="new-chat-btn" :disabled="busy" @click="startNewSession">新对话</button>
          <button class="x" aria-label="关闭 AI 智能体" @click="emit('close')">✕</button>
        </div>
      </div>

      <div class="agent-quick">
        <button
          v-for="q in QUICK_PROMPTS"
          :key="q"
          class="quick-chip"
          :disabled="busy"
          @click="sendPrompt(q)"
        >{{ q }}</button>
      </div>

      <div ref="logEl" class="agent-log" data-testid="agent-log">
        <div v-if="!messages.length && !loading" class="agent-empty">
          <p><b>把目标直接说给我，我来选工具、查数据、给方案。</b></p>
          <p>例如：「帮我蹲 明天福州飞成都 预算800 两张」「预测一下我这张委托的时机」「为什么没蹲到？放宽什么条件好？」</p>
          <p class="agent-empty-tip">待确认方案只有你点「确认执行」后才会创建/改单；我不会付款或自动下单。</p>
        </div>
        <div v-for="(m, idx) in messages" :key="idx" class="agent-msg" :class="m.role">
          <div class="bubble" :class="{ error: m.error, notice: m.notice }">
            <p class="bubble-text">{{ m.text }}</p>
            <div v-if="m.clarification && (m.clarification.questions || []).length" class="bubble-clarify">
              <b>还需要你补充：</b>
              <ul>
                <li v-for="(q, qi) in m.clarification.questions" :key="qi">{{ q }}</li>
              </ul>
            </div>
            <div v-if="m.meta" class="bubble-meta">
              <span class="m-tag" :class="m.meta.mode">{{ modeLabelFor(m.meta) }}</span>
              <span v-if="m.meta.workflow_title || m.meta.workflow">{{ m.meta.workflow_title || workflowLabel(m.meta.workflow) }}</span>
              <span v-if="m.meta.model">{{ m.meta.model }}</span>
              <span v-if="m.meta.latency_ms != null">{{ m.meta.latency_ms }}ms</span>
              <span v-if="m.meta.guardrails && !m.meta.guardrails.passed" class="m-warn">护栏已介入</span>
            </div>
            <div v-if="m.meta && m.meta.fallback_reason" class="bubble-fallback">
              降级原因：{{ m.meta.fallback_reason }}
            </div>
            <details v-if="m.meta && m.meta.steps && m.meta.steps.length" class="bubble-steps">
              <summary>执行轨迹（{{ m.meta.steps.length }} 步）</summary>
              <ol>
                <li v-for="(s, si) in m.meta.steps" :key="si" :class="s.status">
                  <span class="step-type">{{ s.type === 'tool' ? toolLabel(s.name) : '生成答复' }}</span>
                  <span v-if="s.type === 'tool'" class="step-status">{{ s.status === 'ok' ? '✓' : s.status }}</span>
                  <em v-if="s.summary">{{ s.summary }}</em>
                </li>
              </ol>
            </details>
          </div>
        </div>
        <div v-if="loading" class="agent-thinking">正在加载历史会话…</div>
        <div v-else-if="busy" class="agent-thinking">{{ busyStage || '智能体正在规划并调用工具…' }}</div>
      </div>

      <div v-if="pendingProposals.length" class="agent-props">
        <div class="agent-props-title">待你确认（{{ pendingProposals.length }}）</div>
        <div v-for="p in pendingProposals" :key="p.proposal_id" class="agent-prop">
          <div class="prop-top"><b>{{ actionLabel(p.action) }}</b><span>{{ p.summary }}</span></div>
          <dl v-if="proposalFields(p).length" class="prop-fields">
            <template v-for="f in proposalFields(p)" :key="f.label">
              <dt>{{ f.label }}</dt>
              <dd>{{ f.value }}</dd>
            </template>
          </dl>
          <div class="prop-actions">
            <button class="btn ghost small" :disabled="busyId === p.proposal_id" @click="rejectProposal(p)">忽略</button>
            <button class="btn primary small" :disabled="busyId === p.proposal_id" @click="confirmProposal(p)">
              {{ busyId === p.proposal_id ? '处理中…' : '确认执行' }}
            </button>
          </div>
        </div>
      </div>

      <p v-if="error" class="agent-error">{{ error }}</p>

      <div class="agent-input-row">
        <textarea
          v-model="input"
          class="agent-input"
          rows="2"
          maxlength="1000"
          data-testid="agent-input"
          placeholder="说你的目标，例如：帮我蹲 明天福州飞成都 预算800 两张"
          @keydown.enter.exact.prevent="send"
        ></textarea>
        <button class="btn primary send-btn" :disabled="busy || !input.trim()" data-testid="agent-send" @click="send">
          {{ busy ? '…' : '发送' }}
        </button>
      </div>
      <div class="agent-voice-row">
        <button
          type="button"
          class="voice-agent-btn"
          :class="{ active: voiceListening || voiceTranscribing }"
          :disabled="busy || voiceTranscribing || !voiceSupported"
          :title="voiceSupported ? (voiceTranscribing ? '正在识别语音…' : voiceListening ? '点击停止录音并识别' : '语音输入：识别后回填并在结束时发送') : (voiceHint || '当前浏览器不支持语音识别')"
          @click="toggleAgentVoice"
        >{{ voiceTranscribing ? '识别中…' : voiceListening ? '停止语音…' : '🎤 语音对话' }}</button>
        <label class="speak-toggle" :title="voiceReplySupported ? '' : '当前浏览器不支持语音播报，可用文字阅读'">
          <input v-model="voiceReplyEnabled" type="checkbox" :disabled="!voiceReplySupported" />
          <span>🔊 语音播报回复</span>
        </label>
        <span v-if="!voiceSupported" class="voice-unsupported">{{ voiceHint || '当前浏览器不支持语音识别，可用文字' }}</span>
      </div>
      <p class="agent-disclaimer">
        AI 只提供查询结果与待确认方案；不会代付、自动下单或替你确认决策卡。所有修改都需你点「确认执行」。
      </p>
    </div>
  </div>
</template>

<style scoped>
.sheet-mask {
  position: fixed;
  inset: 0;
  background: rgba(16, 24, 40, 0.42);
  z-index: 45;
  display: flex;
  align-items: flex-end;
  justify-content: center;
}
.sheet {
  width: 100%;
  max-width: 480px;
  background: var(--card);
  border-radius: 20px 20px 0 0;
  padding: 16px 16px calc(14px + env(safe-area-inset-bottom, 0px));
  max-height: 92vh;
  overflow: auto;
}
.sheet-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; margin-bottom: 8px; }
.sheet-head h2 { font-size: 17px; }
.agent-sub { font-size: 11.5px; color: var(--text-3); margin-top: 3px; line-height: 1.45; }
.x { color: var(--text-3); font-size: 16px; padding: 4px 6px; }
.agent-head-actions { display: flex; align-items: center; gap: 6px; flex: none; }
.new-chat-btn {
  font-size: 11.5px;
  color: var(--text-2);
  background: var(--bg);
  border-radius: 999px;
  padding: 4px 9px;
  line-height: 1.5;
}
.new-chat-btn:hover:not(:disabled) { color: var(--primary); }
.agent-sheet { display: flex; flex-direction: column; gap: 8px; }

.agent-quick { display: flex; flex-wrap: wrap; gap: 6px; }
.quick-chip {
  font-size: 11.5px;
  color: var(--primary-dark);
  background: var(--primary-soft);
  border-radius: 999px;
  padding: 4px 9px;
  line-height: 1.5;
}
.quick-chip:hover:not(:disabled) { background: #dbe7ff; }

.agent-log {
  flex: 1;
  min-height: 180px;
  max-height: 46vh;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 8px;
  background: var(--bg);
  border-radius: 14px;
}
.agent-empty { font-size: 12.5px; color: var(--text-2); line-height: 1.65; padding: 6px 4px; }
.agent-empty p + p { margin-top: 5px; }
.agent-empty-tip { color: var(--amber); background: var(--amber-soft); border-radius: 9px; padding: 6px 8px; }
.agent-msg { display: flex; }
.agent-msg.user { justify-content: flex-end; }
.bubble {
  max-width: 88%;
  background: #fff;
  border-radius: 13px;
  padding: 9px 11px;
  box-shadow: 0 1px 2px rgba(16, 24, 40, 0.05);
  font-size: 13px;
  line-height: 1.6;
  color: var(--text);
}
.agent-msg.user .bubble { background: var(--primary); color: #fff; border-bottom-right-radius: 4px; }
.agent-msg.assistant .bubble { border-bottom-left-radius: 4px; }
.bubble.error { background: var(--red-soft); color: var(--red); }
.bubble.notice { background: var(--green-soft); color: #0f7a53; }
.bubble-text { white-space: pre-wrap; word-break: break-word; }
.bubble-meta { display: flex; flex-wrap: wrap; gap: 4px 7px; margin-top: 6px; font-size: 10.5px; color: var(--text-3); align-items: center; }
.m-tag { font-size: 10px; font-weight: 600; padding: 1px 6px; border-radius: 999px; background: #e7ebf0; color: var(--text-2); }
.m-tag.cloud { background: var(--primary-soft); color: var(--primary-dark); }
.m-tag.local { background: var(--green-soft); color: var(--green); }
.m-tag.fallback { background: var(--amber-soft); color: var(--amber); }
.m-warn { color: var(--amber); font-weight: 600; }
.bubble-fallback { font-size: 11px; color: var(--amber); margin-top: 4px; }
.bubble-steps { margin-top: 6px; font-size: 11.5px; color: var(--text-2); }
.bubble-steps summary { cursor: pointer; color: var(--text-3); }
.bubble-steps ol { margin: 5px 0 0; padding-left: 16px; display: flex; flex-direction: column; gap: 3px; }
.bubble-steps li em { font-style: normal; color: var(--text-3); display: block; margin-top: 1px; word-break: break-word; }
.step-type { font-weight: 600; color: var(--text-2); }
.step-status { margin-left: 4px; color: var(--green); }
.agent-thinking { font-size: 12px; color: var(--text-3); padding: 4px; }
.agent-voice-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-top: 6px; }
.voice-agent-btn {
  font-size: 12px;
  color: var(--primary-dark);
  background: #eef4ff;
  border: 1px solid #d6e4ff;
  border-radius: 999px;
  padding: 4px 10px;
}
.voice-agent-btn:disabled { opacity: 0.55; }
.voice-agent-btn.active { background: var(--red-soft); color: var(--red); border-color: #f5c2c7; }
.speak-toggle { display: inline-flex; align-items: center; gap: 4px; font-size: 12px; color: var(--text-2); }
.voice-unsupported { font-size: 11px; color: var(--text-3); }
.bubble-clarify { margin-top: 5px; font-size: 12px; color: #92400e; background: #fff7e6; border-radius: 8px; padding: 6px 8px; line-height: 1.5; }
.bubble-clarify ul { margin: 3px 0 0; padding-left: 17px; }

.agent-props { border: 1px solid #dbe7ff; background: #f5f9ff; border-radius: 13px; padding: 9px 10px; display: flex; flex-direction: column; gap: 8px; max-height: 30vh; overflow-y: auto; }
.agent-props-title { font-size: 12px; font-weight: 700; color: var(--primary-dark); }
.agent-prop { background: #fff; border-radius: 10px; padding: 8px 9px; border: 1px solid #e3ecfb; }
.prop-top { display: flex; flex-direction: column; gap: 2px; font-size: 12.5px; line-height: 1.5; }
.prop-top b { color: var(--primary-dark); font-size: 12px; }
.prop-top span { color: var(--text); }
.prop-fields { display: grid; grid-template-columns: auto 1fr; gap: 3px 10px; margin: 7px 0 0; font-size: 12px; }
.prop-fields dt { color: var(--text-3); }
.prop-fields dd { margin: 0; color: var(--text); word-break: break-word; }
.prop-actions { display: flex; gap: 8px; justify-content: flex-end; margin-top: 8px; }
.agent-error { color: var(--red); font-size: 12.5px; line-height: 1.5; }

.agent-input-row { display: flex; gap: 8px; align-items: stretch; }
.agent-input {
  flex: 1;
  min-width: 0;
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 9px 11px;
  font-size: 13.5px;
  line-height: 1.5;
  resize: none;
  outline: none;
}
.agent-input:focus { border-color: var(--primary); background: #fff; }
.send-btn { flex: none; padding: 0 16px; }
.agent-disclaimer { font-size: 10.5px; color: var(--text-3); line-height: 1.5; text-align: center; }
</style>
