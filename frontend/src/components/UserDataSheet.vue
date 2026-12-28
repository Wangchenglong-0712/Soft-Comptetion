<script setup>
import { computed } from 'vue'
import {
  formatRecapItem,
  formatRecapPercent,
  formatSavedAmount,
  formatWaitHours,
  waitRecapStatusLabel,
} from '../utils/waitRecap.js'
const deleteArmed = defineModel('deleteArmed', { type: Boolean, default: false })
const recoveryCodeInput = defineModel('recoveryCodeInput', { type: String, default: '' })
const transferClaimInput = defineModel('transferClaimInput', { type: String, default: '' })
const windowSecureContext = computed(
  () => typeof window !== 'undefined' && window.isSecureContext === true
)
const androidShell = computed(() => {
  try {
    return typeof window !== 'undefined' && !!window.WingWatchAndroid
  } catch {
    return false
  }
})

defineProps({
  dataBusy: { type: String, default: '' },
  recoveryCopied: { type: Boolean, default: false },
  recoveryBusy: { type: Boolean, default: false },
  transferCode: { type: Object, default: null },
  transferCodeBusy: { type: Boolean, default: false },
  transferClaimBusy: { type: Boolean, default: false },
  aiPolicy: { type: Object, default: null },
  aiPolicyBusy: { type: Boolean, default: false },
  aiInvocations: { type: Array, default: () => [] },
  aiStats: { type: Object, default: null },
  aiLedgerBusy: { type: Boolean, default: false },
  pushStatus: { type: Object, default: null },
  pushBusy: { type: Boolean, default: false },
  notifyStatus: { type: Object, default: null },
  notifyTestBusy: { type: Boolean, default: false },
  notifyTestResults: { type: Object, default: null },
  calendarStatus: { type: Object, default: null },
  calendarUrl: { type: String, default: '' },
  calendarBusy: { type: Boolean, default: false },
  waitRecap: { type: Object, default: null },
  waitRecapBusy: { type: Boolean, default: false },
})
const emit = defineEmits([
  'close',
  'export',
  'copy-recovery',
  'restore-recovery',
  'rotate-recovery',
  'generate-transfer',
  'claim-transfer',
  'toggle-ai-policy',
  'refresh-ai-ledger',
  'enable-push',
  'disable-push',
  'test-notifications',
  'create-calendar',
  'copy-calendar',
  'revoke-calendar',
  'refresh-wait-recap',
  'delete',
])
</script>

<template>
  <div class="sheet-mask" @click.self="emit('close')">
    <div class="sheet" role="dialog" aria-modal="true" aria-label="我的数据">
      <div class="sheet-head">
        <h2>我的数据</h2>
        <button class="x" aria-label="关闭" @click="emit('close')">✕</button>
      </div>
      <p class="data-tip">你的委托、回执、决策卡与提醒只属于这个匿名身份。你可以随时带走，也可以彻底删除。</p>
      <div class="data-block" data-testid="wait-recap-block">
        <b>等待成绩单</b>
        <p>
          汇总你已发生的等待：守候时长、真实巡检轮次、决策卡确认率与估算节省金额（本地数据汇总，
          无历史快照或未付款的委托不参与节省统计）。
        </p>
        <button
          class="btn ghost block"
          data-testid="wait-recap-refresh-btn"
          :disabled="waitRecapBusy"
          @click="emit('refresh-wait-recap')"
        >{{ waitRecapBusy ? '汇总中…' : '刷新等待成绩单' }}</button>
        <template v-if="waitRecap && waitRecap.summary">
          <div class="recap-grid" data-testid="wait-recap-summary">
            <div><span>委托总数</span><b>{{ waitRecap.summary.orders_total }}</b></div>
            <div><span>累计守候</span><b>{{ formatWaitHours(waitRecap.summary.wait_hours_total) }}</b></div>
            <div><span>巡检轮次</span><b>{{ waitRecap.summary.polls_total }}</b></div>
            <div><span>已付款</span><b>{{ waitRecap.summary.paid_orders }}</b></div>
            <div><span>决策卡确认率</span><b>{{ formatRecapPercent(waitRecap.summary.confirm_rate) }}</b></div>
            <div><span>估算已省</span><b>{{ formatSavedAmount(waitRecap.summary.saved_total || 0) }}</b></div>
          </div>
          <p v-if="waitRecap.summary.overpaid_total > 0" class="push-tip">
            另有多付 ¥{{ waitRecap.summary.overpaid_total }}（相对首次观察价），净节省 ¥{{ waitRecap.summary.net_saved_total }}。
          </p>
          <div v-if="!waitRecap.orders || !waitRecap.orders.length" class="push-tip">
            还没有委托记录，创建并开始一次盯守后这里会出现你的等待成绩单。
          </div>
          <div
            v-for="item in (waitRecap.orders || []).slice(0, 10)"
            :key="item.order_id"
            class="recap-row"
            data-testid="wait-recap-row"
          >
            <div class="recap-top">
              <b>#{{ item.order_id }} {{ item.target }}</b>
              <span class="recap-status">{{ waitRecapStatusLabel(item.status) }}</span>
            </div>
            <div class="push-tip">{{ formatRecapItem(item) }}</div>
          </div>
          <p class="push-tip">{{ waitRecap.disclaimer }}</p>
        </template>
      </div>
      <div class="data-block">
        <b>导出 JSON 审计包</b>
        <p>含全部委托、回执、决策卡、提醒与回执审计链，并附 sha256 摘要，可离线校验完整性。</p>
        <button class="btn ghost block" :disabled="!!dataBusy" @click="emit('export')">
          {{ dataBusy === 'export' ? '正在打包…' : '导出我的数据' }}
        </button>
      </div>
      <div class="data-block">
        <b>身份恢复码（换设备 / 清缓存前备份）</b>
        <p>匿名身份保存在当前浏览器本地；复制恢复码可在其他设备恢复同一身份和全部委托数据。恢复码等同于登录凭证，请勿泄露。</p>
        <button class="btn ghost block" :disabled="!!dataBusy" @click="emit('copy-recovery')">
          {{ recoveryCopied ? '已复制 ✓' : '复制身份恢复码' }}
        </button>
        <button
          class="btn ghost block"
          data-testid="rotate-recovery-btn"
          :disabled="!!dataBusy || recoveryBusy"
          style="margin-top: 6px"
          @click="emit('rotate-recovery')"
        >{{ recoveryBusy ? '正在重新生成…' : '重新生成恢复码（旧码立即失效）' }}</button>
        <div class="recovery-row">
          <input
            v-model.trim="recoveryCodeInput"
            class="recovery-input"
            type="text"
            placeholder="粘贴 WW1:... 恢复码"
          />
          <button
            class="btn ghost small"
            :disabled="recoveryBusy || !recoveryCodeInput"
            @click="emit('restore-recovery')"
          >{{ recoveryBusy ? '验证中…' : '恢复身份' }}</button>
        </div>
      </div>
      <div class="data-block">
        <b>设备迁移码（一次性，10 分钟有效）</b>
        <p>在另一台设备打开用户端「我的数据」输入迁移码，即可领取独立设备凭证访问同一身份和全部委托；旧设备不受影响。</p>
        <button
          class="btn ghost block"
          data-testid="transfer-generate-btn"
          :disabled="transferCodeBusy"
          @click="emit('generate-transfer')"
        >{{ transferCodeBusy ? '生成中…' : '生成设备迁移码' }}</button>
        <div v-if="transferCode" class="transfer-code-box" data-testid="transfer-code">
          <b>{{ transferCode.code }}</b>
          <span>{{ Math.round(transferCode.expires_in_seconds / 60) }} 分钟内有效 · 仅可使用一次</span>
        </div>
        <div class="recovery-row">
          <input
            v-model.trim="transferClaimInput"
            class="recovery-input"
            data-testid="transfer-claim-input"
            type="text"
            placeholder="输入 6 位迁移码"
          />
          <button
            class="btn ghost small"
            data-testid="transfer-claim-btn"
            :disabled="transferClaimBusy || !transferClaimInput"
            @click="emit('claim-transfer')"
          >{{ transferClaimBusy ? '领取中…' : '领取身份' }}</button>
        </div>
      </div>
      <div class="data-block">
        <b>AI 数据边界：仅本地 AI</b>
        <p>
          关闭云端 AI 后，AI 帮填、行程规划、智能体与核价不会把文本、截图或工具摘要发送到云端大模型，
          改用本地端侧模型 / 规划器 / 公开规则估算（能力会相应下降，仍可正常使用）。
        </p>
        <label class="ai-policy-toggle" data-testid="ai-policy-toggle">
          <input
            type="checkbox"
            :checked="aiPolicy ? !aiPolicy.cloud_ai_enabled : false"
            :disabled="!aiPolicy || aiPolicyBusy"
            @change="emit('toggle-ai-policy')"
          />
          <span>{{
            !aiPolicy
              ? '读取 AI 数据边界设置中…'
              : aiPolicy.cloud_ai_enabled
                ? '当前：允许云端 AI（默认）'
                : '当前：仅本地 AI（不上传云端模型）'
          }}</span>
        </label>
        <details class="ai-ledger" data-testid="ai-ledger">
          <summary>
            AI 行为账本（{{ aiStats ? aiStats.total : aiInvocations.length }} 次调用：云端 {{ (aiStats && aiStats.by_mode && aiStats.by_mode.cloud) || 0 }} / 本地 {{ (aiStats && aiStats.by_mode && aiStats.by_mode.local) || 0 }}）
          </summary>
          <p class="push-tip">每次 AI 参与都会记录用途、模式（云端/本地/降级）与是否采纳；不保存完整原始输入或密钥。</p>
          <button
            class="btn ghost small"
            data-testid="ai-ledger-refresh"
            :disabled="aiLedgerBusy"
            @click="emit('refresh-ai-ledger')"
          >{{ aiLedgerBusy ? '刷新中…' : '刷新账本' }}</button>
          <div v-if="!aiInvocations.length" class="push-tip">暂无 AI 调用记录</div>
          <div v-for="item in aiInvocations.slice(0, 20)" :key="item.id" class="ai-ledger-row">
            <div class="ai-ledger-top">
              <b>{{ item.purpose }}</b>
              <span class="ai-ledger-mode">{{ item.mode === 'cloud' ? '云端' : item.mode === 'local' ? '本地' : item.mode }}</span>
              <span>{{ item.created_at_local }}</span>
            </div>
            <div class="push-tip">{{ item.output_summary || item.input_summary || '—' }}</div>
          </div>
        </details>
      </div>
      <div class="data-block" data-testid="push-notify-block">
        <b>系统通知（Web Push，手机页面关闭也能收提醒）</b>
        <p>
          在 HTTPS 安全上下文下订阅浏览器系统通知：决策卡、待付款变化与出行提醒可直达手机通知栏，
          不依赖飞书。当前已订阅 {{ (pushStatus && pushStatus.subscriptions && pushStatus.subscriptions.length) || 0 }} 台设备。
        </p>
        <p v-if="androidShell" class="push-tip" data-testid="android-native-notify-tip">
          当前为 Android App：原生客户端请使用页面顶部「开启通知」启用原生系统通知（前台约 15 秒轮询；后台由系统周期同步约 15 分钟一次，受系统省电策略影响可能延后，通知支持直接「同意购买 / 暂不」），不依赖浏览器 Web Push。
        </p>
        <p v-else-if="pushStatus && !pushStatus.enabled" class="push-tip">服务端未启用 Web Push（WEB_PUSH_ENABLED=false）。</p>
        <p v-else-if="!windowSecureContext" class="push-tip">
          当前不是 HTTPS 安全上下文：服务器部署请通过 HTTPS 域名访问后再开启（本地演示可用 .\启动服务.ps1 -Https 或受信任反向代理）。
        </p>
        <div class="sheet-actions">
          <button
            class="btn ghost grow"
            data-testid="enable-push-btn"
            :disabled="pushBusy || !pushStatus || !pushStatus.enabled || androidShell"
            @click="emit('enable-push')"
          >{{ pushBusy ? '处理中…' : '开启本机系统通知' }}</button>
          <button
            v-if="pushStatus && pushStatus.subscriptions && pushStatus.subscriptions.length"
            class="btn ghost"
            data-testid="disable-push-btn"
            :disabled="pushBusy"
            @click="emit('disable-push')"
          >关闭本机通知</button>
        </div>
      </div>
      <div class="data-block" data-testid="notify-selfcheck-block">
        <b>通知通道自检</b>
        <p>
          逐通道发送一条真实测试消息，确认手机页面关闭时也能收到决策卡提醒。
          已配置通道：
          <template v-if="notifyStatus && notifyStatus.channels && notifyStatus.channels.length">
            <span
              v-for="ch in notifyStatus.channels"
              :key="ch.channel"
              class="channel-chip"
              :class="{ on: ch.channel !== 'ws' }"
            >{{ ch.label }}</span>
          </template>
          <template v-else>读取中…</template>
        </p>
        <p v-if="notifyStatus && notifyStatus.fallback" class="notify-fallback" :class="{ warn: notifyStatus.fallback.degraded }" data-testid="notify-fallback">
          {{ notifyStatus.fallback.advice }}
        </p>
        <div
          v-if="notifyStatus && notifyStatus.channels && notifyStatus.channels.length"
          class="channel-latest-list"
          data-testid="notify-latest-events"
        >
          <div
            v-for="ch in notifyStatus.channels.filter((item) => item.channel !== 'ws')"
            :key="'last-' + ch.channel"
            class="channel-latest-row"
          >
            <span class="channel-name">{{ ch.label }}</span>
            <span v-if="ch.last_event" class="channel-last" :class="{ ok: ch.last_event.ok }">
              {{ ch.last_event.ok ? '最近成功' : '最近失败' }} · {{ ch.last_event.created_at_local || '刚刚' }}
            </span>
            <span v-else class="channel-last">暂无投递记录</span>
            <span v-if="ch.last_event && !ch.last_event.ok" class="channel-error">{{ ch.last_event.error }}</span>
          </div>
        </div>
        <p v-if="notifyStatus && !notifyStatus.external_count" class="push-tip">
          尚未配置外部通知通道（页面关闭后无法送达）：可在后端 .env 配置企业微信/钉钉群机器人、Bark、Webhook 或开启 Web Push。
        </p>
        <button
          class="btn ghost block"
          data-testid="notify-selfcheck-btn"
          :disabled="notifyTestBusy"
          @click="emit('test-notifications')"
        >{{ notifyTestBusy ? '正在逐通道发送…' : '发送测试通知（逐通道返回结果）' }}</button>
        <div
          v-if="notifyTestResults && notifyTestResults.results && notifyTestResults.results.length"
          class="channel-results"
          data-testid="notify-selfcheck-results"
        >
          <div v-for="item in notifyTestResults.results" :key="item.channel" class="channel-result">
            <span class="channel-state" :class="{ ok: item.ok }">{{ item.ok ? '✓' : '✕' }}</span>
            <span class="channel-name">{{ item.label }}</span>
            <span v-if="!item.ok" class="channel-error">{{ item.error }}</span>
          </div>
        </div>
        <p v-else-if="notifyTestResults && notifyTestResults.hint" class="push-tip">{{ notifyTestResults.hint }}</p>
      </div>
      <div class="data-block" data-testid="calendar-subscribe-block">
        <b>系统日历订阅（只读 webcal）</b>
        <p>
          把盯守中的委托与已出票行程加入手机/电脑系统日历：状态变化后日历会自动刷新。
          链接仅可读取行程事件、不包含账号口令；重新生成或撤销后旧链接立即失效。
        </p>
        <p v-if="calendarStatus && calendarStatus.active" class="push-tip">
          当前已启用（仅显示订阅信息，不展示令牌）；下次重新生成时会返回新链接。
        </p>
        <div v-if="calendarUrl" class="calendar-link-row" data-testid="calendar-link">
          <input
            class="recovery-input"
            type="text"
            readonly
            :value="calendarUrl"
            aria-label="日历订阅链接"
          />
          <button class="btn ghost small" @click="emit('copy-calendar')">复制链接</button>
        </div>
        <div class="sheet-actions">
          <button
            class="btn ghost grow"
            data-testid="calendar-create-btn"
            :disabled="calendarBusy"
            @click="emit('create-calendar')"
          >{{
            calendarBusy
              ? '处理中…'
              : calendarStatus && calendarStatus.active
                ? '重新生成订阅链接'
                : '生成日历订阅链接'
          }}</button>
          <button
            v-if="calendarStatus && calendarStatus.active"
            class="btn ghost"
            data-testid="calendar-revoke-btn"
            :disabled="calendarBusy"
            @click="emit('revoke-calendar')"
          >撤销订阅</button>
        </div>
      </div>
      <div class="data-block danger-zone">
        <b>删除我的全部数据</b>
        <p>将清理你的委托、提醒、回执与匿名身份，不可恢复；只保留一条不含原始身份标识的匿名清理审计。</p>
        <button v-if="!deleteArmed" class="btn danger-outline block" :disabled="!!dataBusy" @click="deleteArmed = true">
          删除我的全部数据
        </button>
        <div v-else class="data-confirm">
          <span>真的要删除吗？此操作不可恢复。</span>
          <div class="sheet-actions">
            <button class="btn ghost" :disabled="!!dataBusy" @click="deleteArmed = false">再想想</button>
            <button class="btn danger grow" :disabled="!!dataBusy" @click="emit('delete')">
              {{ dataBusy === 'delete' ? '正在删除…' : '确认删除' }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.sheet-mask {
  position: fixed;
  inset: 0;
  background: rgba(16, 24, 40, 0.42);
  z-index: 40;
  display: flex;
  align-items: flex-end;
  justify-content: center;
}
.sheet {
  width: 100%;
  max-width: 480px;
  background: var(--card);
  border-radius: 20px 20px 0 0;
  padding: 18px 18px calc(18px + env(safe-area-inset-bottom, 0px));
  max-height: 88vh;
  overflow: auto;
}
.sheet-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; }
.sheet-head h2 { font-size: 17px; }
.x { color: var(--text-3); font-size: 16px; padding: 4px 6px; }
.sheet-actions { display: flex; gap: 10px; margin-top: 12px; }
.sheet-actions .btn { padding: 12px 16px; }
.data-tip { font-size: 13px; color: var(--text-2); line-height: 1.6; margin-bottom: 12px; }
.data-block {
  background: var(--bg);
  border-radius: 12px;
  padding: 12px;
  margin-bottom: 10px;
}
.data-block b { font-size: 14px; }
.data-block p { font-size: 12.5px; color: var(--text-3); line-height: 1.55; margin: 5px 0 10px; }
.recovery-row { display: flex; gap: 6px; margin-top: 8px; }
.recovery-input {
  flex: 1;
  min-width: 0;
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: 9px;
  padding: 7px 9px;
  font-size: 12px;
  outline: none;
}
.recovery-input:focus { border-color: var(--primary); background: #fff; }
.transfer-code-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: 9px;
  background: var(--primary-soft);
  color: var(--primary-dark);
  font-size: 12px;
}
.transfer-code-box b { font-size: 18px; letter-spacing: 2px; }
.ai-policy-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--text-2);
  cursor: pointer;
}
.ai-policy-toggle input { width: 16px; height: 16px; accent-color: var(--primary); }
.ai-ledger { margin-top: 10px; }
.ai-ledger summary { cursor: pointer; font-size: 12.5px; color: var(--text-2); padding: 4px 0; }
.ai-ledger-row { border-top: 1px solid var(--line); padding: 6px 0; }
.ai-ledger-top { display: flex; gap: 6px; align-items: center; font-size: 11.5px; color: var(--text-3); flex-wrap: wrap; }
.ai-ledger-top b { color: var(--text-2); }
.ai-ledger-mode { background: var(--primary-soft); color: var(--primary-dark); border-radius: 999px; padding: 0 6px; }
.push-tip { color: var(--text-2); font-size: 12px; line-height: 1.5; }
.recap-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
  margin-top: 10px;
}
.recap-grid > div {
  background: var(--card);
  border-radius: 9px;
  padding: 6px 8px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.recap-grid span { color: var(--text-3); font-size: 11px; }
.recap-grid b { color: var(--text); font-size: 13px; }
.recap-row { border-top: 1px solid var(--line); padding: 7px 0; }
.recap-top { display: flex; gap: 6px; align-items: center; justify-content: space-between; font-size: 12px; }
.recap-top b { color: var(--text-2); font-weight: 600; overflow-wrap: anywhere; }
.recap-status { background: var(--primary-soft); color: var(--primary-dark); border-radius: 999px; padding: 1px 7px; font-size: 11px; white-space: nowrap; }
.channel-chip {
  display: inline-block;
  margin: 2px 4px 2px 0;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  background: var(--line);
  color: var(--text-3);
}
.channel-chip.on { background: var(--primary-soft); color: var(--primary-dark); }
.channel-results { margin-top: 8px; display: flex; flex-direction: column; gap: 5px; }
.channel-result { display: flex; flex-wrap: wrap; gap: 6px; align-items: baseline; font-size: 12px; }
.channel-state { color: var(--red); font-weight: 700; }
.channel-state.ok { color: var(--green, #15803d); }
.channel-name { color: var(--text-2); font-weight: 600; }
.channel-error { color: var(--red); font-size: 11.5px; word-break: break-word; }
.notify-fallback {
  margin: 0 0 8px;
  padding: 7px 9px;
  border-radius: 9px;
  background: var(--primary-soft);
  color: var(--primary-dark);
  font-size: 12px;
  line-height: 1.5;
}
.notify-fallback.warn { background: var(--red-soft); color: var(--red); }
.channel-latest-list { margin-bottom: 8px; display: flex; flex-direction: column; gap: 4px; }
.channel-latest-row { display: flex; flex-wrap: wrap; gap: 6px; align-items: baseline; font-size: 11.5px; }
.channel-last { color: var(--text-3); }
.channel-last.ok { color: var(--green, #15803d); }
.calendar-link-row { display: flex; gap: 6px; margin-top: 8px; }
.data-block.danger-zone { background: var(--red-soft); }
.data-block.danger-zone b { color: var(--red); }
.data-confirm { font-size: 13px; color: var(--red); font-weight: 600; line-height: 1.5; }
.btn.danger-outline { background: #fff; color: var(--red); border: 1px solid #f3b5b5; }
.btn.danger-outline:hover:not(:disabled) { background: var(--red-soft); }
</style>
