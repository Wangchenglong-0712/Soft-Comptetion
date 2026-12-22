<script setup>
import { computed } from 'vue'
const deleteArmed = defineModel('deleteArmed', { type: Boolean, default: false })
const recoveryCodeInput = defineModel('recoveryCodeInput', { type: String, default: '' })
const transferClaimInput = defineModel('transferClaimInput', { type: String, default: '' })
const windowSecureContext = computed(
  () => typeof window !== 'undefined' && window.isSecureContext === true
)

defineProps({
  dataBusy: { type: String, default: '' },
  recoveryCopied: { type: Boolean, default: false },
  recoveryBusy: { type: Boolean, default: false },
  transferCode: { type: Object, default: null },
  transferCodeBusy: { type: Boolean, default: false },
  transferClaimBusy: { type: Boolean, default: false },
  aiPolicy: { type: Object, default: null },
  aiPolicyBusy: { type: Boolean, default: false },
  pushStatus: { type: Object, default: null },
  pushBusy: { type: Boolean, default: false },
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
  'enable-push',
  'disable-push',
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
      <div class="data-block">
        <b>导出 JSON 审计包</b>
        <p>含全部委托、回执、决策卡、提醒与回执审计链，并附 sha256 摘要，可离线校验完整性。</p>
        <button class="btn ghost block" :disabled="!!dataBusy" @click="emit('export')">
          {{ dataBusy === 'export' ? '正在打包…' : '导出我的数据' }}
        </button>
      </div>
      <div class="data-block">
        <b>身份恢复码（换设备 / 清缓存前备份）</b>
        <p>匿名身份保存在本机浏览器；复制恢复码可在其他设备恢复同一身份和全部委托数据。恢复码等同于登录凭证，请勿泄露。</p>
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
      </div>
      <div class="data-block" data-testid="push-notify-block">
        <b>系统通知（Web Push，手机页面关闭也能收提醒）</b>
        <p>
          在 HTTPS 安全上下文下订阅浏览器系统通知：决策卡、待付款变化与出行提醒可直达手机通知栏，
          不依赖飞书。当前已订阅 {{ (pushStatus && pushStatus.subscriptions && pushStatus.subscriptions.length) || 0 }} 台设备。
        </p>
        <p v-if="pushStatus && !pushStatus.enabled" class="push-tip">服务端未启用 Web Push（WEB_PUSH_ENABLED=false）。</p>
        <p v-else-if="!windowSecureContext" class="push-tip">
          当前不是 HTTPS 安全上下文：请使用 .\启动演示.ps1 -Https 或受信任反向代理后再开启。
        </p>
        <div class="sheet-actions">
          <button
            class="btn ghost grow"
            data-testid="enable-push-btn"
            :disabled="pushBusy || !pushStatus || !pushStatus.enabled"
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
.push-tip { color: var(--text-2); font-size: 12px; line-height: 1.5; }
.data-block.danger-zone { background: var(--red-soft); }
.data-block.danger-zone b { color: var(--red); }
.data-confirm { font-size: 13px; color: var(--red); font-weight: 600; line-height: 1.5; }
.btn.danger-outline { background: #fff; color: var(--red); border: 1px solid #f3b5b5; }
.btn.danger-outline:hover:not(:disabled) { background: var(--red-soft); }
</style>
