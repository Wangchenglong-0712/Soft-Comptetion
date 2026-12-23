<script setup>
const props = defineProps({
  shareOrder: { type: Object, default: null },
  shareData: { type: Object, default: null },
  shareList: { type: Array, default: () => [] },
  shareLoading: { type: Boolean, default: false },
  shareError: { type: String, default: '' },
  shareJoining: { type: Boolean, default: false },
  shareJoinPrefs: { type: Object, required: true },
  shareMediation: { type: Object, default: null },
  shareMediating: { type: Boolean, default: false },
  joinShareFlow: { type: Function, required: true },
  loadShareByCode: { type: Function, required: true },
  createShareForOrder: { type: Function, required: true },
  applyShareConsensus: { type: Function, required: true },
  mediateShare: { type: Function, required: true },
  leaveShare: { type: Function, required: true },
  saveShareMemberPrefs: { type: Function, required: true },
  voteShareCard: { type: Function, required: true },
  closeShareForOrder: { type: Function, required: true },
})
const joinCode = defineModel('joinCode', { type: String, default: '' })
const joinName = defineModel('joinName', { type: String, default: '' })
const emit = defineEmits(['close'])
</script>

<template>
<!-- P2-3 搭子共享委托弹层 -->
<Transition name="sheet">
  <div v-if="true" class="sheet-mask" @click.self="emit('close')">
    <div class="sheet insight-sheet" role="dialog" aria-modal="true" aria-label="共享委托">
      <div class="sheet-head">
        <h2>👥 搭子共享委托</h2>
        <button class="x" aria-label="关闭" @click="emit('close')">✕</button>
      </div>
      <p v-if="shareError" class="err">{{ shareError }}</p>
      <template v-if="!shareOrder && !shareData">
        <div class="form-block">
          <div class="form-block-title">有邀请码？加入搭子的共享委托</div>
          <div class="form-grid two">
            <div class="field">
              <label>邀请码</label>
              <input v-model.trim="joinCode" maxlength="16" placeholder="8 位邀请码" />
            </div>
            <div class="field">
              <label>你的昵称</label>
              <input v-model.trim="joinName" maxlength="20" placeholder="如 小王" />
            </div>
            <div class="field">
              <label>你的预算（元，可选）</label>
              <input v-model="shareJoinPrefs.budget_max" type="number" min="1" />
            </div>
            <div class="field">
              <label>你的时段偏好</label>
              <select v-model="shareJoinPrefs.time_pref">
                <option value="">不限</option><option value="早">早班</option><option value="午">午间</option><option value="晚">晚班</option><option value="红眼">凌晨/红眼</option>
              </select>
            </div>
            <div class="field">
              <label>偏好航司（可选）</label>
              <input v-model.trim="shareJoinPrefs.airline" maxlength="32" />
            </div>
          </div>
          <label class="check-row">
            <input v-model="shareJoinPrefs.direct_only" type="checkbox" />
            <span>必须直飞</span>
          </label>
          <button class="btn primary block" :disabled="shareJoining" @click="joinShareFlow()">
            {{ shareJoining ? '加入中…' : '加入共享委托' }}
          </button>
        </div>
        <div class="ins-block">
          <div class="ins-block-title">我参与的共享</div>
          <div v-if="!shareList.length" class="r-empty">还没有共享委托。在「正在帮你盯」的委托下点「搭子共享」即可开启。</div>
          <div v-for="s in shareList" :key="s.code" class="share-list-row">
            <div>
              <b>#{{ s.order_id }} {{ s.order_target }}</b>
              <span>{{ s.role === 'owner' ? '我是发起人' : '我是成员' }} · 邀请码 {{ s.code }}</span>
            </div>
            <button class="btn ghost small" @click="loadShareByCode(s.code)">打开</button>
          </div>
        </div>
      </template>
      <template v-else-if="shareOrder && !shareData && !shareLoading">
        <p class="ins-sub">{{ shareOrder.target }}</p>
        <p class="data-tip">开启后生成邀请码，搭子可以加入并填写各自预算/时段/直飞偏好；系统自动汇总最严格共识与冲突提示，只有你确认后才会更新委托条件。</p>
        <button class="btn primary block" @click="createShareForOrder">开启共享并生成邀请码</button>
      </template>
      <div v-else-if="shareLoading && !shareData" class="r-empty">正在加载共享信息…</div>
      <template v-else-if="shareData">
        <div class="share-head">
          <div>
            <b>#{{ shareData.order_id }} {{ shareData.order_target }}</b>
            <span class="share-role">{{ shareData.viewer_role === 'owner' ? '发起人' : shareData.viewer_role === 'member' ? '成员' : '管理员' }}</span>
          </div>
          <div class="share-code">邀请码 <b>{{ shareData.code }}</b><span v-if="shareData.expires_at_local"> · {{ shareData.expires_at_local }} 前有效</span></div>
        </div>
        <p class="ins-sub">把邀请码或链接 {{ shareData.code }} 发给搭子（用户端「搭子」入口输入邀请码即可加入）。</p>
        <div class="ins-block">
          <div class="ins-block-title">成员（{{ (shareData.members || []).length }}）</div>
          <div v-for="m in shareData.members" :key="m.id" class="share-member">
            <b>{{ m.display_name }}</b>
            <span>{{ m.role === 'owner' ? '发起人' : '成员' }}</span>
            <em>
              {{ m.budget_max != null ? `预算¥${m.budget_max}` : '预算不限' }}
              {{ m.time_pref ? ' · ' + ({ 早: '早班', 午: '午间', 晚: '晚班', 红眼: '凌晨/红眼' }[m.time_pref] || m.time_pref) : '' }}
              {{ m.direct_only ? ' · 必须直飞' : '' }}
              {{ m.airline ? ' · ' + m.airline : '' }}
            </em>
          </div>
        </div>
        <div class="ins-block">
          <div class="ins-block-title">多人偏好共识（最严格约束聚合）</div>
          <div class="ai-kv">
            <span>预算 ¥{{ shareData.consensus.budget_max ?? '不限' }}</span>
            <span>时段 {{ shareData.consensus.time_pref || '不限/冲突' }}</span>
            <span>直飞 {{ shareData.consensus.direct_only ? '必须' : '不限' }}</span>
            <span v-if="shareData.consensus.cabin">舱等 {{ ({ economy: '经济舱', business: '商务舱', first: '头等舱' }[shareData.consensus.cabin] || shareData.consensus.cabin) }}</span>
            <span v-if="shareData.consensus.airline">航司 {{ shareData.consensus.airline }}</span>
          </div>
          <p v-if="(shareData.consensus.conflicts || []).length" class="ai-draft-meta warn">冲突：{{ shareData.consensus.conflicts.join('；') }}</p>
          <p class="ins-summary">{{ shareData.consensus.advice }}</p>
          <button v-if="shareData.can_apply" class="btn primary small" @click="applyShareConsensus">按共识更新我的委托</button>
          <p v-if="!shareData.consensus.needs_update" class="form-hint">当前委托条件已符合共识，无需更新。</p>
        </div>
        <div class="ins-block">
          <div class="ins-block-title">✨ AI 搭子协调员</div>
          <p class="form-hint">读取成员偏好、冲突与投票，给出折中建议和各自让步影响；不会自动改单。</p>
          <button class="btn ghost small" :disabled="shareMediating" @click="mediateShare">
            {{ shareMediating ? '协调分析中…' : (shareMediation ? '重新生成协调建议' : '生成 AI 协调建议') }}
          </button>
          <template v-if="shareMediation">
            <p class="ins-summary"><b>{{ shareMediation.headline }}</b></p>
            <p class="ins-summary">{{ shareMediation.summary }}</p>
            <div v-for="(m, idx) in shareMediation.member_impacts || []" :key="idx" class="ai-factor">
              <b>{{ m.display_name }}</b>
              <span>{{ m.impact }}</span>
            </div>
            <div v-for="(s, idx) in shareMediation.suggestions || []" :key="'s' + idx" class="ai-factor">
              <span>建议 {{ idx + 1 }}：{{ s }}</span>
            </div>
            <p class="ins-tip">
              来源：{{ shareMediation.source === 'cloud_llm' ? '云端 AI 叙述（数字事实已校验）' : '本地协调模板' }}
              <template v-if="shareMediation.fallback_reason"> · {{ shareMediation.fallback_reason }}</template>
              · {{ shareMediation.disclaimer }}
            </p>
          </template>
        </div>
        <div v-if="shareData.viewer_role === 'member'" class="ins-block">
          <div class="ins-block-title">我的偏好</div>
          <div class="form-grid two">
            <div class="field">
              <label>预算（元）</label>
              <input v-model="shareJoinPrefs.budget_max" type="number" min="1" />
            </div>
            <div class="field">
              <label>时段</label>
              <select v-model="shareJoinPrefs.time_pref">
                <option value="">不限</option><option value="早">早班</option><option value="午">午间</option><option value="晚">晚班</option><option value="红眼">凌晨/红眼</option>
              </select>
            </div>
            <div class="field">
              <label>航司</label>
              <input v-model.trim="shareJoinPrefs.airline" maxlength="32" />
            </div>
          </div>
          <label class="check-row">
            <input v-model="shareJoinPrefs.direct_only" type="checkbox" />
            <span>必须直飞</span>
          </label>
          <div class="sheet-actions">
            <button class="btn ghost" @click="leaveShare">退出共享</button>
            <button class="btn primary grow" @click="saveShareMemberPrefs">保存我的偏好</button>
          </div>
        </div>
        <div v-if="(shareData.cards || []).length" class="ins-block">
          <div class="ins-block-title">决策卡投票（仅参考，不自动下单）</div>
          <div v-for="c in shareData.cards" :key="c.id" class="share-card">
            <div>
              <b>{{ c.title }}</b>
              <span>¥{{ c.price }} × {{ c.quantity }} · {{ c.status }}</span>
            </div>
            <div class="share-votes">
              同意 {{ c.votes.agree }} · 再等等 {{ c.votes.wait }}
              <template v-if="shareData.viewer_role !== 'admin'">
                <button class="btn ghost small" :class="{ active: c.votes.viewer_vote === 'agree' }" @click="voteShareCard(c.id, 'agree')">同意</button>
                <button class="btn ghost small" :class="{ active: c.votes.viewer_vote === 'wait' }" @click="voteShareCard(c.id, 'wait')">再等等</button>
              </template>
            </div>
          </div>
        </div>
        <div v-if="shareData.viewer_role === 'owner'" class="sheet-actions">
          <button class="btn ghost" @click="closeShareForOrder">关闭共享</button>
          <button class="btn primary grow" @click="loadShareByCode(shareData.code)">刷新共享信息</button>
        </div>
        <p class="ins-tip">{{ shareData.disclaimer }}</p>
      </template>
    </div>
  </div>
</Transition>
</template>
