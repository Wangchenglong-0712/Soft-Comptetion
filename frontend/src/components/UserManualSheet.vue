<script setup>
defineEmits(['close'])
</script>

<template>
  <div class="sheet-mask" @click.self="$emit('close')">
    <div class="sheet manual-sheet" role="dialog" aria-modal="true" aria-label="用户使用手册">
      <div class="sheet-head manual-head">
        <h2>📖 用户使用手册</h2>
        <button class="x" aria-label="关闭使用手册" @click="$emit('close')">✕</button>
      </div>
      <p class="manual-lead">
        「望航」帮你盯着<b>真实飞猪机票价格和余票</b>：可以自己逐项选条件，也可以让 <b>AI 帮填草稿</b>（一句话/截图/系统分享）；最终条件由你确认，<b>AI 只做建议与草稿，不自动下单、不代付</b>。
      </p>

      <div class="manual-list">
        <div class="manual-step">
          <span class="manual-no">1</span>
          <div>
            <b>选条件或用 AI 帮填，开始盯真实机票</b>
            <p>点底部「＋ 选条件，盯真实机票」，可逐项选择行程、出发地/目的地、日期/灵活窗口/往返、预算与张数、时段、直飞、舱等、航司、航班号与有效期；也可以在顶部「AI 帮填」输入一句话或上传截图，由云端大模型或本地端侧模型生成草稿回填表单，底部实时显示条件摘要，核对无误后点「就按这些条件，开始盯」。</p>
            <p>AI 只会补全缺失字段并标注来源（云端/本地/规则兜底/AI 记忆），不会直接提交；该委托只绑定真实飞猪数据源，同一目标同时只保留一张进行中的委托，只走官方渠道。</p>
          </div>
        </div>
        <div class="manual-step">
          <span class="manual-no">2</span>
          <div>
            <b>蹲到票了，怎么确认</b>
            <p>命中后手机上会弹出「决策卡」，带<b>含税估算价</b>（票面价 + 机场建设费 + 燃油附加费，附明细）、理由、同航线比价与确认倒计时；预算也按含税估算价比较。点「同意购买，去飞猪下单 →」后，系统锁定意向价并<b>直接跳转到飞猪官方购买页面</b>（优先打开新标签页；若被浏览器拦截则在当前页直接打开）；点「不要了」或超时未确认，会继续帮你蹲守。</p>
            <p>到飞猪官方页面后请自行完成付款（AI 不代付）。付完回到本页点「我已经付好了」，可顺手回填飞猪真实订单号，它会写入回执与导出的日历；没付就点「没付，继续盯」。</p>
            <p>因为机场建设费与燃油附加费会随航线、日期与政策调整，委托卡片下方新增「AI 模拟下单核价」：智能体读取真实票面价后只读打开官方下单链接，观察页面是否公开合计/税费；若页面要求登录或验证码则不会绕过，而由 AI 结合页面证据与公开规则估算，并明确标注「官方下单页实测 / 数据源结算价 / AI 模拟核价 / 本地规则估算」。只做核价，不提交订单、不代付。</p>
          </div>
        </div>
        <div class="manual-step">
          <span class="manual-no">3</span>
          <div>
            <b>改条件、看走势、取消</b>
            <p>委托卡片下方点「改一下」，会用表单回填当前条件：直接调整预算、日期/日期窗口、张数、起飞时段、只看直飞、航司、舱等、航班号或有效期，保存时只提交你真正改动的项。如需更换航线或目标，请取消后按新条件重新新建。</p>
            <p>「看价格走势」可看近 7 天同航线最低含税估算价变化；「AI 时机预测」用本地统计学习给出 0–100 时机评分、趋势与可解释因子（不构成保证）；「AI 行程规划」结合订单事实、天气、城市距离与可选截图/备注生成行程时间线；「取消」会终止本次蹲守。</p>
          </div>
        </div>
        <div class="manual-step">
          <span class="manual-no">4</span>
          <div>
            <b>一直没蹲到？试试「等待体检」</b>
            <p>机票委托点「等待体检」，系统会基于本地历史报价告诉你主要卡在哪条条件（预算、日期、直飞、时段、航司、余票等），并模拟放宽后的历史命中次数：预算上浮、日期前后 ±1 天或扩窗、接受中转、放宽时段/航司等，也有组合方案。</p>
            <p><b>结果只是基于历史估算，不构成价格保证</b>，也不会自动改单；点「确认采纳」并在弹窗二次确认后，才会按建议修改委托。等待 24 小时无命中或临近起飞时，也会主动推送等待体检提醒。</p>
          </div>
        </div>
        <div class="manual-step">
          <span class="manual-no">5</span>
          <div>
            <b>每一步都有记录，可验证</b>
            <p>委托卡片点「看记录」可展开回执时间线，并显示「审计链完整 ✓」：每条回执都写入链式哈希，按顺序校验，发现异常会指出具体回执。改单、确认、拦截、提醒等全链路都留痕。</p>
          </div>
        </div>
        <div class="manual-step">
          <span class="manual-no">6</span>
          <div>
            <b>出行提醒助手</b>
            <p>已成交的机票单会自动生成乘机必备清单（证件、充电宝、液体、常用药等），并结合目的地天气补充雨具/衣物建议。可勾选「已准备」、添加或删除自定义项；订票成功、出发前一天与当天会推送提醒，已成交单还可「加日历」导出 .ics。</p>
          </div>
        </div>
        <div class="manual-step">
          <span class="manual-no">7</span>
          <div>
            <b>通知与连接</b>
            <p>点页面顶部「开启通知」可授权浏览器系统通知（HTTPS 或 localhost 下更完整）；未授权时，页面打开期间仍会弹站内提醒。顶部显示「在线」表示实时连接正常；断线时会自动重连，并每 15 秒轮询兜底。管理员在 backend/.env 配置飞书/企微群机器人 Webhook 后，即使页面关闭，决策卡与出行提醒也会推送到手机。</p>
          </div>
        </div>
        <div class="manual-step">
          <span class="manual-no">8</span>
          <div>
            <b>AI 记忆与搭子共享</b>
            <p>顶部「AI 记忆」会从你本人的委托里学习长期偏好（至少 2 条证据），全部显式展示、可手工修改、可清空并暂停学习；AI 帮填只在字段缺失时作为默认建议。手机添加到主屏幕后，还可从系统分享把文本或截图「分享到望航」自动生成 AI 草稿。</p>
            <p>「搭子」支持邀请码共享委托：搭子加入并填写各自预算/时段/直飞偏好，系统按最严格约束汇总共识并列出冲突，只有发起人确认后才会更新委托；成员可对决策卡投票（仅参考），不会自动下单。</p>
          </div>
        </div>
        <div class="manual-step manual-feishu">
          <span class="manual-no">9</span>
          <div>
            <b>如何绑定飞书机器人（详细教程）</b>
            <p class="manual-sub"><b>第一步：管理员一次性准备（自己部署时）</b></p>
            <ol class="manual-ol">
              <li>在飞书开放平台创建「企业自建应用」，在「添加应用能力」中启用<b>机器人</b>，按提示创建版本并发布（企业内通常需管理员审核通过）。</li>
              <li>在应用凭证页复制 App ID / App Secret，填入 <code>backend/.env</code> 的 <code>FEISHU_APP_ID</code> / <code>FEISHU_APP_SECRET</code>；如需事件与卡片回调，再填入 <code>FEISHU_VERIFICATION_TOKEN</code> 与 <code>FEISHU_ENCRYPT_KEY</code>（强烈建议配置加密 Key），保存后重启服务。</li>
              <li>在飞书开放平台「事件与回调」中把请求地址设为公网 HTTPS 可访问的 <code>https://你的域名/api/bots/feishu/events</code>，订阅「接收消息 im.message.receive_v1」；如需在飞书里直接点交互卡片按钮，再配置「卡片回调 card.action.trigger」（同一地址）。保存时飞书会发送校验请求，后端会自动应答。</li>
              <li>本机/局域网服务需通过 HTTPS 反向代理或内网穿透工具暴露该地址；<code>ENV=prod</code> 时未配置验证 Token 或加密 Key 的飞书回调会被拒绝（403）。</li>
            </ol>
            <p class="manual-sub"><b>第二步：你在手机端绑定（约 30 秒）</b></p>
            <ol class="manual-ol">
              <li>打开用户端 <code>/u</code>，点顶部「跨端」→「生成飞书绑定码」，屏幕会显示 6 位绑定码（10 分钟内有效，只能使用一次）。</li>
              <li>在飞书里打开刚才的机器人进入单聊（或在群里 @机器人），发送：<code>绑定 绑定码</code>（例如 <code>绑定 ABC123</code>，也支持 <code>bind ABC123</code>，不区分大小写）。</li>
              <li>机器人回复「绑定成功！」即完成；「跨端」里的「已绑定渠道」会显示该飞书账号（脱敏），可随时点「解绑」。</li>
            </ol>
            <p class="manual-sub"><b>第三步：绑定后能做什么</b></p>
            <ul class="manual-ul">
              <li><code>我的委托</code>：查看最近 8 条委托与状态。</li>
              <li><code>帮我蹲 明天福州飞成都 预算800 两张</code>：AI 解析并创建真实委托草稿，回复 <code>确认 单号</code> 开始盯守，或回复 <code>取消 单号</code> 放弃。</li>
              <li><code>确认 单号</code> / <code>取消 单号</code> / <code>帮助</code>：确认、取消与查看命令。</li>
              <li>配置应用凭证后，决策卡、待付款变化与出行提醒会私聊推送到飞书；飞书交互卡片上可直接点「同意购买 / 不要了 / 我已经付好了 / 没付继续盯」。仍需回到飞猪官方页面自行付款，AI 不代付、不自动下单。</li>
            </ul>
            <p class="manual-sub"><b>常见问题</b></p>
            <p>· <b>机器人不回复？</b>确认 <code>backend/.env</code> 已填 <code>FEISHU_APP_ID</code> 与 <code>FEISHU_APP_SECRET</code> 并重启服务；确认应用已发布、已启用机器人能力、事件订阅地址公网可达且订阅了接收消息事件；可在飞书开放平台「事件与回调 → 推送日志」查看具体失败原因。</p>
            <p>· <b>提示绑定码无效或过期？</b>绑定码 10 分钟过期且仅可使用一次，回到「跨端」重新生成即可；若提示「飞书还未绑定望航账号」，请先发送「绑定 你的绑定码」。</p>
            <p>· <b>只配了群机器人 Webhook？</b>那只是单向群消息推送，不能在飞书里对话、绑定或点卡片按钮；需要按上面的应用机器人方式配置。</p>
          </div>
        </div>
        <div class="manual-step">
          <span class="manual-no">10</span>
          <div>
            <b>我的数据与隐私</b>
            <p>你使用的是一个只保存在本机的匿名身份，委托、回执、提醒、偏好记忆、AI 调用记录与共享关系只属于你自己。点顶部「我的数据」可导出 JSON 审计包（含回执审计链、偏好与 AI 调用记录，附 sha256 摘要）；也可在二次确认后彻底删除全部数据，系统只保留一条不含原始身份标识的匿名清理审计。换设备或清缓存前可复制身份恢复码，或生成一次性设备迁移码在另一台设备领取独立设备凭证。</p>
          </div>
        </div>
        <div class="manual-step">
          <span class="manual-no">?</span>
          <div>
            <b>常见问题</b>
            <p>· <b>为什么没收到决策卡？</b> 超出预算、时段不符等条件不满足时不会打扰你；免打扰时段会先暂存，结束后补发；真实数据源异常时会自动熔断，稍后重试且不会用模拟数据冒充。可点「立即查真实价」查看当前结果。</p>
            <p>· <b>为什么没有立刻锁到最低价？</b> 系统只按你设定的条件持续蹲守，命中预算内价格才会提醒；价格和余票随时变化，建议结合「等待体检」决定是否放宽条件。</p>
          </div>
        </div>
      </div>

      <div class="manual-foot">
        <button class="btn primary block" @click="$emit('close')">我知道了</button>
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
.manual-sheet { max-height: 90vh; }
.manual-head { position: sticky; top: 0; z-index: 2; background: var(--card); padding-bottom: 8px; }
.manual-lead {
  font-size: 13px;
  line-height: 1.65;
  color: var(--text-2);
  background: var(--primary-soft);
  border-radius: 12px;
  padding: 10px 12px;
  margin-bottom: 4px;
}
.manual-lead b { color: var(--primary-dark); }
.manual-list { margin-top: 2px; }
.manual-step {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 0;
  border-bottom: 1px dashed var(--line);
}
.manual-step:last-child { border-bottom: none; }
.manual-no {
  flex: none;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: var(--primary);
  color: #fff;
  font-size: 11.5px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  margin-top: 1px;
}
.manual-step b { font-size: 13.5px; color: var(--text); }
.manual-step p { font-size: 12.5px; color: var(--text-2); line-height: 1.65; margin-top: 3px; }
.manual-step p b { font-size: 12.5px; color: var(--text); }
.manual-step p.manual-sub { margin-top: 8px; }
.manual-ol,
.manual-ul {
  margin: 4px 0 0 16px;
  padding: 0;
  display: grid;
  gap: 4px;
}
.manual-ol li,
.manual-ul li {
  font-size: 12.5px;
  color: var(--text-2);
  line-height: 1.65;
}
.manual-step code {
  font-size: 11.5px;
  color: var(--primary-dark);
  background: var(--primary-soft);
  border-radius: 5px;
  padding: 1px 5px;
  word-break: break-all;
}
.manual-foot {
  position: sticky;
  bottom: 0;
  z-index: 2;
  background: var(--card);
  padding-top: 10px;
  margin-top: -2px;
}
.manual-foot .btn { height: 44px; }
</style>
