<script setup>
import { computed, ref } from 'vue'
import {
  AIRLINE_OPTIONS,
  CABIN_OPTIONS,
  CITY_OPTIONS,
  FARE_TIER_OPTIONS,
  QUICK_BUDGETS,
  SOURCE_LABEL,
  TIME_OPTIONS,
} from '../utils/options'
import { intentLabel, predictIntent } from '../utils/localIntent'

const props = defineProps({
  form: { type: Object, required: true },
  serviceStatus: { type: Object, default: null },
  liveReady: { type: Boolean, default: false },
  todayIso: { type: String, default: '' },
  submitting: { type: Boolean, default: false },
  createError: { type: String, default: '' },
  createSummary: { type: String, default: '' },
  createPassengerMix: { type: Object, required: true },
  aiDraftBusy: { type: Boolean, default: false },
  aiDraftError: { type: String, default: '' },
  aiDraftResult: { type: Object, default: null },
  aiDraftImageName: { type: String, default: '' },
  voiceSupported: { type: Boolean, default: false },
  voiceListening: { type: Boolean, default: false },
  voiceTranscribing: { type: Boolean, default: false },
  voiceHint: { type: String, default: '' },
  closeSheet: { type: Function, required: true },
  submitOrder: { type: Function, required: true },
  swapRoute: { type: Function, required: true },
  onAiDraftImageChange: { type: Function, required: true },
  clearAiDraftImage: { type: Function, required: true },
  runAiDraft: { type: Function, required: true },
  applyPreferenceDefaultsToForm: { type: Function, required: true },
  addCreateLeg: { type: Function, required: true },
  removeCreateLeg: { type: Function, required: true },
  setQuickBudget: { type: Function, required: true },
  toggleVoiceDraft: { type: Function, required: true },
})
const aiDraftText = defineModel('aiDraftText', { type: String, default: '' })
const createForm = computed(() => props.form)
const voiceButtonTitle = computed(() => {
  if (props.voiceTranscribing) return '正在识别语音…'
  if (props.voiceSupported) return '语音输入：识别后仅回填草稿，请核对确认'
  return props.voiceHint || '当前浏览器不支持语音识别，请使用文字或截图'
})
const showAdvanced = ref(false)
const localIntentPreview = computed(() => {
  const text = String(aiDraftText.value || '').trim()
  if (!text) return null
  const result = predictIntent(text)
  return {
    intent: result.intent,
    label: intentLabel(result.intent),
    confidence: Math.round(Number(result.confidence || 0) * 100),
    model: result.model,
  }
})
</script>

<template>
<!-- 新建委托弹层：结构化条件选择 + 可选 AI 帮填草稿 -->
<div class="sheet-mask" @click.self="closeSheet">
  <div class="sheet form-sheet" role="dialog" aria-modal="true" aria-label="新建蹲守条件">
    <div class="sheet-head form-head">
      <h2>新建蹲守 · 自己选条件</h2>
      <button class="x" aria-label="关闭新建弹层" @click="closeSheet">✕</button>
    </div>
    <p class="form-lead">只盯<b>真实飞猪机票价格</b>：可以自己逐项选条件，也可以让 AI 先帮你填好草稿；<b>最终条件必须由你确认后才会提交</b>，绝不会用模拟订单代替真实结果。</p>
    <div class="live-status" :class="{ off: serviceStatus && !liveReady }">
      <template v-if="!serviceStatus">正在确认真实价格源状态…</template>
      <template v-else-if="liveReady">
        ✓ 真实飞猪价格源已启用 · 每 {{ Math.round((serviceStatus.interval_seconds || 1800) / 60) }} 分钟自动巡检
        <template v-if="serviceStatus.source_state === 'open'">（数据源熔断中，稍后自动重试）</template>
        <template v-else-if="serviceStatus.source_state === 'half_open'">（数据源试探恢复中）</template>
      </template>
      <template v-else>
        ⚠ 真实价格源未就绪<template v-if="serviceStatus.real_flight_source_detail">（{{ serviceStatus.real_flight_source_detail }}）</template>：请联系管理员确认已配置 FlyAI CLI 或第二真实源并重启服务；未就绪时不会产生真实提醒，也不会生成模拟委托。
      </template>
    </div>

    <div class="ai-draft-box">
      <div class="ai-draft-head">
        <b>✨ AI 帮填</b>
        <span class="ai-mode">{{ serviceStatus && serviceStatus.ai_cloud_available ? ('云端大模型' + (serviceStatus.ai_vision_available ? ' + 多模态 ' + (serviceStatus.ai_vision_model || 'deepseek-flash') : '') + (serviceStatus.weather_available ? ' + 高德天气' : '') + '已启用 · 失败自动降级本地端侧模型') : ('云端未配置 · 使用本地端侧模型（离线可用）' + (serviceStatus && serviceStatus.weather_available ? ' · 高德天气已启用' : '')) }}</span>
      </div>
      <textarea
        v-model="aiDraftText"
        class="ai-draft-input"
        rows="2"
        maxlength="500"
        placeholder="一句话，例如：明天福州飞成都，预算 800 两张，晚班直飞"
      ></textarea>
      <p v-if="localIntentPreview" class="ai-draft-meta" data-testid="local-intent-preview">
        端侧模型离线预判：{{ localIntentPreview.label }}（置信度 {{ localIntentPreview.confidence }}%，{{ localIntentPreview.model }}）· 仅作提示，不会自动提交
      </p>
      <div class="ai-draft-row">
        <label class="ai-file-btn">
          📷 截图/图片
          <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" @change="onAiDraftImageChange" />
        </label>
        <span v-if="aiDraftImageName" class="ai-file-name">{{ aiDraftImageName }} <button type="button" @click="clearAiDraftImage">移除</button></span>
        <button type="button" class="btn primary small" :disabled="aiDraftBusy" @click="runAiDraft">{{ aiDraftBusy ? 'AI 思考中…' : 'AI 帮填表单' }}</button>
        <button
          type="button"
          class="btn ghost small"
          data-testid="voice-draft-btn"
          :disabled="!voiceSupported || voiceTranscribing"
          :title="voiceButtonTitle"
          @click="toggleVoiceDraft"
        >{{ voiceTranscribing ? '识别中…' : voiceListening ? '停止录音…' : '🎤 语音输入' }}</button>
        <button type="button" class="btn ghost small" @click="applyPreferenceDefaultsToForm">按 AI 记忆预填</button>
      </div>
      <p v-if="aiDraftError" class="err">{{ aiDraftError }}</p>
      <div v-if="aiDraftResult" class="ai-draft-result">
        <div><b>{{ SOURCE_LABEL[aiDraftResult.source] || aiDraftResult.source }}</b> · {{ aiDraftResult.reply }}</div>
        <div v-if="(aiDraftResult.preference_applied || []).length" class="ai-draft-meta">
          AI 记忆补全：{{ aiDraftResult.preference_applied.map((p) => p.label).join('、') }}
        </div>
        <div v-if="(aiDraftResult.follow_up_questions || []).length" class="ai-draft-meta warn">
          待确认：{{ aiDraftResult.follow_up_questions.join('；') }}
        </div>
        <div v-if="aiDraftResult.image_note" class="ai-draft-meta warn">{{ aiDraftResult.image_note }}</div>
        <div class="ai-draft-disclaimer">{{ aiDraftResult.disclaimer }}</div>
      </div>
    </div>

    <div class="form-block">
        <div class="form-block-title">行程</div>
        <div class="seg">
          <button type="button" :class="{ active: createForm.tripType === 'oneway' }" @click="createForm.tripType = 'oneway'">单程</button>
          <button type="button" :class="{ active: createForm.tripType === 'roundtrip' }" @click="createForm.tripType = 'roundtrip'">往返</button>
          <button type="button" :class="{ active: createForm.tripType === 'multicity' }" @click="createForm.tripType = 'multicity'">多程/缺口程</button>
        </div>
        <div v-if="createForm.tripType !== 'multicity'" class="route-grid">
          <div class="field">
            <label for="f-origin">出发地</label>
            <input id="f-origin" v-model.trim="createForm.origin" list="city-options" type="text" maxlength="20" placeholder="选择或输入城市" />
          </div>
          <button type="button" class="swap-btn" title="交换出发地和目的地" aria-label="交换出发地和目的地" @click="swapRoute">⇄</button>
          <div class="field">
            <label for="f-dest">目的地</label>
            <input id="f-dest" v-model.trim="createForm.destination" list="city-options" type="text" maxlength="20" placeholder="选择或输入城市" />
          </div>
        </div>
        <div v-else class="form-block" style="padding:0;box-shadow:none">
          <div v-for="(leg, idx) in createForm.legs" :key="idx" class="leg-row" style="border:1px solid #e5e7eb;border-radius:10px;padding:8px;margin-bottom:8px">
            <div class="form-block-title">第{{ idx + 1 }}程
              <button v-if="createForm.legs.length > 2" type="button" class="link-btn danger" @click="removeCreateLeg(idx)">移除</button>
            </div>
            <div class="form-grid two">
              <div class="field">
                <label :for="`f-leg-origin-${idx}`">出发地</label>
                <input :id="`f-leg-origin-${idx}`" v-model.trim="leg.origin" list="city-options" type="text" maxlength="20" placeholder="城市" />
              </div>
              <div class="field">
                <label :for="`f-leg-dest-${idx}`">目的地</label>
                <input :id="`f-leg-dest-${idx}`" v-model.trim="leg.destination" list="city-options" type="text" maxlength="20" placeholder="城市" />
              </div>
              <div class="field">
                <label :for="`f-leg-date-${idx}`">日期</label>
                <input :id="`f-leg-date-${idx}`" v-model="leg.date" type="date" :min="todayIso" />
              </div>
              <div class="field">
                <label :for="`f-leg-budget-${idx}`">本程单张预算（可选）</label>
                <input :id="`f-leg-budget-${idx}`" v-model="leg.budget" type="number" inputmode="numeric" min="1" step="1" placeholder="留空=用默认预算" />
              </div>
              <div class="field">
                <label :for="`f-leg-qty-${idx}`">本程张数（可选）</label>
                <input :id="`f-leg-qty-${idx}`" v-model="leg.quantity" type="number" inputmode="numeric" min="1" max="99" step="1" placeholder="留空=用默认数量" />
              </div>
            </div>
          </div>
          <button v-if="createForm.legs.length < 4" type="button" class="btn ghost small" @click="addCreateLeg">＋ 添加一程（最多 4 程）</button>
          <p class="form-hint">缺口程示例：第1程 福州→成都，第2程 西安→福州（不走回头路）。每程可单独设置预算/张数。</p>
        </div>
      </div>

      <div v-if="createForm.tripType !== 'multicity'" class="form-block">
        <div class="form-block-title">日期</div>
        <template v-if="createForm.tripType === 'roundtrip'">
          <label class="check-row">
            <input v-model="createForm.roundtripWindow" type="checkbox" />
            <span>去程/回程都支持灵活日期窗口（各自最长 14 天，哪天便宜哪天走）</span>
          </label>
          <template v-if="createForm.roundtripWindow">
            <div class="form-grid two">
              <div class="field">
                <label for="f-start">去程最早日期</label>
                <input id="f-start" v-model="createForm.dateStart" type="date" :min="todayIso" />
              </div>
              <div class="field">
                <label for="f-end">去程最晚日期</label>
                <input id="f-end" v-model="createForm.dateEnd" type="date" :min="createForm.dateStart || todayIso" />
              </div>
              <div class="field">
                <label for="f-back-start">回程最早日期</label>
                <input id="f-back-start" v-model="createForm.backDateStart" type="date" :min="createForm.dateStart || todayIso" />
              </div>
              <div class="field">
                <label for="f-back-end">回程最晚日期</label>
                <input id="f-back-end" v-model="createForm.backDateEnd" type="date" :min="createForm.backDateStart || todayIso" />
              </div>
            </div>
          </template>
          <div v-else class="form-grid two">
            <div class="field">
              <label for="f-date">去程日期</label>
              <input id="f-date" v-model="createForm.date" type="date" :min="todayIso" />
            </div>
            <div class="field">
              <label for="f-back">回程日期</label>
              <input id="f-back" v-model="createForm.backDate" type="date" :min="createForm.date || todayIso" />
            </div>
          </div>
        </template>
        <template v-else>
          <div class="seg">
            <button type="button" :class="{ active: createForm.dateMode === 'single' }" @click="createForm.dateMode = 'single'">指定日期</button>
            <button type="button" :class="{ active: createForm.dateMode === 'window' }" @click="createForm.dateMode = 'window'">灵活日期 · 哪天便宜哪天走</button>
          </div>
          <div v-if="createForm.dateMode === 'single'" class="field">
            <label for="f-date">出发日期</label>
            <input id="f-date" v-model="createForm.date" type="date" :min="todayIso" />
          </div>
          <div v-else class="form-grid two">
            <div class="field">
              <label for="f-start">最早出发</label>
              <input id="f-start" v-model="createForm.dateStart" type="date" :min="todayIso" />
            </div>
            <div class="field">
              <label for="f-end">最晚出发</label>
              <input id="f-end" v-model="createForm.dateEnd" type="date" :min="createForm.dateStart || todayIso" />
            </div>
          </div>
          <p v-if="createForm.dateMode === 'window'" class="form-hint">窗口最长 14 天，系统会逐日查询并挑最便宜的一天。</p>
        </template>
      </div>

      <div class="form-block">
        <div class="form-block-title">乘客构成与预算</div>
        <div class="form-grid three" style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px">
          <div class="field">
            <label for="f-adults">成人（≥1）</label>
            <input id="f-adults" v-model.number="createForm.adults" type="number" inputmode="numeric" min="1" max="99" step="1" />
          </div>
          <div class="field">
            <label for="f-children">儿童（2–12 岁）</label>
            <input id="f-children" v-model.number="createForm.children" type="number" inputmode="numeric" min="0" max="99" step="1" />
          </div>
          <div class="field">
            <label for="f-infants">婴儿（<2 岁不占座）</label>
            <input id="f-infants" v-model.number="createForm.infants" type="number" inputmode="numeric" min="0" max="99" step="1" />
          </div>
        </div>
        <p v-if="createPassengerMix.active" class="form-hint">
          共 {{ createPassengerMix.adults }} 成人 + {{ createPassengerMix.children }} 儿童 + {{ createPassengerMix.infants }} 婴儿（占座 {{ createPassengerMix.seats }} 人）；预算按<b>整单估算总价</b>比较：成人全价 + 儿童 50% + 婴儿 10%，儿童免机建、婴儿免机建燃油（实际以官方页面为准）。
        </p>
        <div class="form-grid two">
          <div class="field">
            <label for="f-budget">{{ createPassengerMix.active ? '整单总预算上限（元）' : '每张预算上限（元）' }}</label>
            <input id="f-budget" v-model="createForm.budget" type="number" inputmode="numeric" min="1" step="1" :placeholder="createPassengerMix.active ? '留空 = 整单不限预算' : '留空 = 不限预算'" />
            <div class="quick-chips">
              <button
                v-for="b in QUICK_BUDGETS"
                :key="b"
                type="button"
                class="chip-mini"
                :class="{ active: String(createForm.budget) === String(b) }"
                @click="setQuickBudget(b)"
              >¥{{ b }}</button>
            </div>
            <p class="form-hint">预算按<b>含税估算价</b>比较：票面价 + 机场建设费 + 燃油附加费（以飞猪官方页面为准）。</p>
          </div>
          <div class="field">
            <label for="f-qty">需要几张{{ createPassengerMix.active ? '（由乘客构成自动计算）' : '' }}</label>
            <input id="f-qty" v-model.number="createForm.quantity" type="number" inputmode="numeric" min="1" max="99" step="1" :disabled="createPassengerMix.active" :value="createPassengerMix.active ? createPassengerMix.seats : createForm.quantity" />
          </div>
        </div>
      </div>

      <button
        type="button"
        class="btn ghost block advanced-toggle"
        data-testid="toggle-advanced-filters"
        :aria-expanded="showAdvanced"
        @click="showAdvanced = !showAdvanced"
      >{{ showAdvanced ? '收起高级筛选' : '更多筛选（偏好 / 有效期 / 通知，可选）' }}</button>

      <div v-if="showAdvanced" class="form-block">
        <div class="form-block-title">偏好（可选，不选 = 不限）</div>
        <div class="form-grid two">
          <div class="field">
            <label for="f-time">起飞时段</label>
            <select id="f-time" v-model="createForm.timePref">
              <option v-for="o in TIME_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
            </select>
          </div>
          <div class="field">
            <label for="f-cabin">舱等</label>
            <select id="f-cabin" v-model="createForm.cabin">
              <option v-for="o in CABIN_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
            </select>
          </div>
          <div class="field">
            <label for="f-airline">航司</label>
            <select id="f-airline" v-model="createForm.airline">
              <option value="">不限航司</option>
              <option v-for="a in AIRLINE_OPTIONS" :key="a" :value="a">{{ a }}</option>
            </select>
          </div>
          <div class="field">
            <label for="f-flightno">指定航班号（可选）</label>
            <input id="f-flightno" v-model.trim="createForm.flightNo" type="text" maxlength="80" placeholder="如 MU5108，多个用逗号" />
          </div>
          <div class="field">
            <label for="f-faretier">票价档位（可选）</label>
            <select id="f-faretier" v-model="createForm.fareTier">
              <option v-for="o in FARE_TIER_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
            </select>
          </div>
          <div class="field">
            <label for="f-arrive">最晚到达时间（可选）</label>
            <input id="f-arrive" v-model="createForm.arriveBefore" type="time" />
          </div>
          <div class="field">
            <label for="f-duration">最长总时长（小时，可选）</label>
            <input id="f-duration" v-model="createForm.maxDurationHours" type="number" inputmode="numeric" min="1" max="48" step="1" placeholder="留空 = 不限" />
          </div>
          <div class="field">
            <label for="f-baggage">免费托运行李额至少（kg，可选）</label>
            <input id="f-baggage" v-model="createForm.minBaggageKg" type="number" inputmode="numeric" min="0" max="50" step="1" placeholder="如 20；0 = 需可带手提" />
          </div>
        </div>
        <div class="check-row" style="gap:16px;flex-wrap:wrap">
          <label class="check-row" style="margin:0"><input v-model="createForm.refundable" type="checkbox" /><span>要求可退票</span></label>
          <label class="check-row" style="margin:0"><input v-model="createForm.changeable" type="checkbox" /><span>要求可改签</span></label>
        </div>
        <p class="form-hint">支持成人/儿童/婴儿、港澳台与国际航线（国际/地区航线按跨境税费估算并附带护照/签证/时区提示，实际以官方页面为准）；行李额/退改签按数据源返回字段过滤，源未返回时设置该条件可能不命中。</p>
        <label class="check-row">
          <input v-model="createForm.directOnly" type="checkbox" />
          <span>只看直飞（不接受中转）</span>
        </label>
      </div>

    <div v-if="showAdvanced" class="form-block compact">
      <div class="form-block-title">有效至</div>
      <div class="field">
        <label for="f-valid">有效至（到期自动结束）</label>
        <input id="f-valid" v-model="createForm.validUntil" type="date" :min="todayIso" />
      </div>
    </div>

    <div v-if="showAdvanced" class="form-block compact">
      <div class="form-block-title">通知设置（可选，留空沿用全局）</div>
      <div class="form-grid two">
        <div class="field">
          <label for="f-quiet-start">免打扰开始（0–23 点）</label>
          <input id="f-quiet-start" v-model="createForm.quietStart" type="number" inputmode="numeric" min="0" max="23" step="1" placeholder="如 23" />
        </div>
        <div class="field">
          <label for="f-quiet-end">免打扰结束（0–23 点）</label>
          <input id="f-quiet-end" v-model="createForm.quietEnd" type="number" inputmode="numeric" min="0" max="23" step="1" placeholder="如 7" />
        </div>
      </div>
      <label class="check-row">
        <input v-model="createForm.notifyExternal" type="checkbox" />
        <span>允许站外提醒（飞书私聊 / 群通知；关闭后仅站内与页面提醒）</span>
      </label>
      <label class="check-row">
        <input v-model="createForm.priorityHigh" type="checkbox" />
        <span>高优先级巡检（更短轮询间隔，适合限时/稀缺票；临近出发会自动加快）</span>
      </label>
    </div>

    <div class="form-block compact">
      <div class="form-block-title">AI 分级授权</div>
      <div class="seg">
        <button type="button" :class="{ active: createForm.aiAutonomy !== 'advise' }" @click="createForm.aiAutonomy = 'assist'">助手代办可逆小事</button>
        <button type="button" :class="{ active: createForm.aiAutonomy === 'advise' }" @click="createForm.aiAutonomy = 'advise'">只提醒与建议</button>
      </div>
      <p class="form-hint">默认「助手代办」：AI 会自动生成值守计划、整理价格提醒要点与备选摘要、写策略草稿、写搭子消息草稿、付款后按天气补充出行清单项，均可一键撤销；改单、确认决策卡、付款始终必须由你本人操作。</p>
    </div>

    <div class="form-summary">
      <span>将按以下条件盯守</span>
      <b>{{ createSummary }}</b>
    </div>
    <p v-if="createError" class="err">{{ createError }}</p>
    <div class="sheet-actions">
      <button class="btn ghost" :disabled="submitting" @click="closeSheet">取消</button>
      <button class="btn primary grow" :disabled="submitting" @click="submitOrder">
        {{ submitting ? '正在开始…' : '就按这些条件，开始盯' }}
      </button>
    </div>
    <datalist id="city-options">
      <option v-for="c in CITY_OPTIONS" :key="c" :value="c" />
    </datalist>
  </div>
</div>
</template>
