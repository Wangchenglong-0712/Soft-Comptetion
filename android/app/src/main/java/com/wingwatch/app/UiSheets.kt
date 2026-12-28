package com.wingwatch.app

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.wingwatch.app.ui.WwBackgroundSoft
import com.wingwatch.app.ui.WwBorder
import com.wingwatch.app.ui.WwDanger
import com.wingwatch.app.ui.WwDangerSoft
import com.wingwatch.app.ui.WwPrimary
import com.wingwatch.app.ui.WwPrimaryDark
import com.wingwatch.app.ui.WwPrimarySoft
import com.wingwatch.app.ui.WwSuccess
import com.wingwatch.app.ui.WwSuccessSoft
import com.wingwatch.app.ui.WwTextMuted
import com.wingwatch.app.ui.WwTextPrimary
import com.wingwatch.app.ui.WwTextSecondary
import com.wingwatch.app.ui.WwWarning
import com.wingwatch.app.ui.WwWarningSoft
import org.json.JSONObject

@Composable
internal fun MainActivity.AppOverlays() {
    if (manualOpen) ManualSheet()
    if (aiHubOpen) AiHubSheet()
    strategyOrder?.let { StrategySheet(it) }
    if (createOpen) CreateOrderSheet()
    editOrder?.let { EditOrderSheet(it) }
    reminderOrder?.let { RemindersSheet(it) }
    if (dataSheetOpen) DataSheet()
    if (prefsOpen) PrefsSheet()
    if (bindOpen) BindingsSheet()
    if (agentOpen) AgentSheet()
    if (shareOpen) ShareSheet()
    tripOrder?.let { TripPlanSheet(it) }
    intelOrder?.let { IntelSheet(it) }
    forecastOrder?.let { ForecastSheet(it) }
    diagOrder?.let { DiagnosticsSheet(it) }
    insightOrder?.let { InsightSheet(it) }
    fareProbeOrder?.let { FareProbeSheet(it) }
    altOrder?.let { AlternativesSheet(it) }
    // 系统确认/提示对话框放在最后渲染，确保在弹层之上可见（如删除、改共识、清空记忆等二次确认）。
    messageDialog?.let { dialog ->
        AlertDialog(
            onDismissRequest = { messageDialog = null },
            title = { Text(dialog.title, fontWeight = FontWeight.Bold) },
            text = { Text(dialog.message, fontSize = 13.sp, lineHeight = 19.sp) },
            confirmButton = { TextButton(onClick = { messageDialog = null }) { Text("知道了") } }
        )
    }
    confirmDialog?.let { dialog ->
        AlertDialog(
            onDismissRequest = { confirmDialog = null },
            title = { Text(dialog.title, fontWeight = FontWeight.Bold) },
            text = { Text(dialog.message, fontSize = 13.5.sp, lineHeight = 20.sp) },
            confirmButton = {
                TextButton(onClick = {
                    confirmDialog = null
                    dialog.action()
                }) { Text(dialog.positive, color = WwDanger) }
            },
            dismissButton = { TextButton(onClick = { confirmDialog = null }) { Text("取消") } }
        )
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun MainActivity.RemindersSheet(order: OrderItem) {
    val reminder = remindersByOrder[order.id]
    WwSheet(title = "🧳 出行提醒助手", onClose = { reminderOrder = null }, maxHeightFraction = 0.92f) {
        Text(order.target, fontSize = 13.sp, color = WwTextSecondary, fontWeight = FontWeight.SemiBold)
        val tripDates = reminder?.optJSONArray("trip_dates")
        if (tripDates != null && tripDates.length() > 0) {
            val parts = ArrayList<String>()
            for (i in 0 until tripDates.length()) {
                val t = tripDates.optJSONObject(i) ?: continue
                val label = t.optStringOrEmpty("label")
                parts.add((if (label.isNotEmpty()) "$label " else "") + formatDate(t.optString("date", "")))
            }
            if (parts.isNotEmpty()) Text(" · ${parts.joinToString(" / ")}", fontSize = 12.5.sp, color = WwTextMuted)
        }
        val weather = reminder?.optStringOrEmpty("weather") ?: ""
        if (weather.isNotEmpty()) {
            Spacer(Modifier.height(6.dp))
            Surface(color = WwPrimarySoft, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth()) {
                Text("目的地天气：$weather", fontSize = 12.5.sp, color = WwPrimaryDark, modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp))
            }
        }
        Spacer(Modifier.height(8.dp))
        if (reminder == null) {
            Text(
                if (reminderLoading) "正在准备出行清单…" else "暂时拿不到提醒清单，请稍后再试",
                fontSize = 13.sp,
                color = WwTextMuted,
                modifier = Modifier.fillMaxWidth().padding(vertical = 18.dp),
                textAlign = TextAlign.Center
            )
        } else {
            val total = reminder.optInt("total", 0)
            val done = reminder.optInt("done", 0)
            val percent = if (total > 0) Math.round(done * 100.0 / total).toInt() else 0
            Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(horizontal = 12.dp, vertical = 10.dp)) {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                        Text("已准备 $done / $total 项", fontSize = 12.5.sp, color = WwTextSecondary)
                        Text("$percent%", fontSize = 12.5.sp, color = WwTextSecondary)
                    }
                    Spacer(Modifier.height(6.dp))
                    Box(Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(50)).background(Color(0xFFE2E8F0))) {
                        Box(
                            Modifier
                                .fillMaxWidth((percent / 100f).coerceIn(0f, 1f))
                                .height(6.dp)
                                .clip(RoundedCornerShape(50))
                                .background(WwSuccess)
                        )
                    }
                }
            }
            val schedule = reminder.optJSONArray("schedule")
            if (schedule != null && schedule.length() > 0) {
                Spacer(Modifier.height(8.dp))
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                    for (i in 0 until schedule.length()) {
                        val s = schedule.optJSONObject(i) ?: continue
                        val sent = s.optString("status", "") == "sent"
                        Surface(
                            color = if (sent) WwSuccessSoft else WwBackgroundSoft,
                            shape = RoundedCornerShape(50)
                        ) {
                            val sentAt = s.optStringOrEmpty("sent_at_local")
                            Text(
                                (if (sent) "✓ " else "⏰ ") + s.optString("label", "") + if (sent && sentAt.isNotEmpty()) " · $sentAt" else "",
                                fontSize = 11.5.sp,
                                color = if (sent) WwSuccess else WwTextMuted,
                                modifier = Modifier.padding(horizontal = 9.dp, vertical = 3.dp)
                            )
                        }
                    }
                }
            }
            val items = reminder.optJSONArray("items") ?: org.json.JSONArray()
            val categories = listOf("document", "electronics", "luggage", "health", "weather", "other")
            for (cat in categories) {
                val matches = ArrayList<JSONObject>()
                var label = ""
                for (i in 0 until items.length()) {
                    val item = items.optJSONObject(i) ?: continue
                    val c = item.optString("category", "other").ifEmpty { "other" }
                    if (c == cat) {
                        matches.add(item)
                        if (label.isEmpty()) label = item.optStringOrEmpty("category_label").ifEmpty { "其他" }
                    }
                }
                if (matches.isNotEmpty()) {
                    Spacer(Modifier.height(8.dp))
                    Text(label, fontSize = 12.sp, fontWeight = FontWeight.Bold, color = WwTextMuted, modifier = Modifier.padding(horizontal = 2.dp))
                    matches.forEach { item -> ReminderItemRow(order, item) }
                }
            }
            Spacer(Modifier.height(10.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                OutlinedTextField(
                    value = newReminderTitle,
                    onValueChange = { if (it.length <= 40) newReminderTitle = it },
                    modifier = Modifier.weight(1f),
                    singleLine = true,
                    placeholder = { Text("再加一项，比如：泳衣 / 转换插头", fontSize = 13.sp, color = WwTextMuted) },
                    shape = RoundedCornerShape(10.dp),
                    textStyle = androidx.compose.ui.text.TextStyle(fontSize = 13.sp)
                )
                Spacer(Modifier.width(8.dp))
                WwButton(
                    "添加",
                    onClick = { addReminderItem() },
                    enabled = !addingReminder && newReminderTitle.trim().isNotEmpty(),
                    small = true
                )
            }
        }
    }
}

@Composable
private fun MainActivity.ReminderItemRow(order: OrderItem, item: JSONObject) {
    val done = item.optBoolean("done", false)
    val busy = reminderBusyItemId == item.optLong("id")
    Column {
        Row(
            modifier = Modifier.fillMaxWidth().padding(vertical = 7.dp),
            verticalAlignment = Alignment.Top
        ) {
            Box(
                modifier = Modifier
                    .padding(top = 2.dp)
                    .size(22.dp)
                    .clip(RoundedCornerShape(7.dp))
                    .background(if (done) WwSuccess else Color.White)
                    .border(1.5.dp, if (done) WwSuccess else Color(0xFFCBD5E1), RoundedCornerShape(7.dp))
                    .clickable(enabled = !busy) { toggleReminderItem(item) },
                contentAlignment = Alignment.Center
            ) {
                if (done) Text("✓", color = Color.White, fontSize = 13.sp, fontWeight = FontWeight.Bold)
            }
            Spacer(Modifier.width(10.dp))
            Column(
                Modifier.weight(1f).clickable(enabled = !busy) { toggleReminderItem(item) }
            ) {
                Text(
                    item.optString("title", ""),
                    fontSize = 14.sp,
                    fontWeight = if (done) FontWeight.Normal else FontWeight.SemiBold,
                    color = if (done) WwTextMuted else WwTextPrimary,
                    lineHeight = 19.sp
                )
                val note = item.optStringOrEmpty("note")
                if (note.isNotEmpty()) {
                    Text(note, fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp, modifier = Modifier.padding(top = 2.dp))
                }
            }
            if (item.optString("source", "") == "user") {
                Text(
                    "✕",
                    fontSize = 12.sp,
                    color = WwTextMuted,
                    modifier = Modifier
                        .clip(CircleShape)
                        .clickable(enabled = !busy) { deleteReminderItem(item) }
                        .padding(6.dp)
                )
            }
        }
        Box(Modifier.fillMaxWidth().height(1.dp).background(WwBorder))
    }
}

@Composable
private fun MainActivity.DataSheet() {
    val policy = aiPolicy
    val notify = notifyStatus
    val calendar = calendarStatus
    WwSheet(title = "我的数据", onClose = { closeDataSheet() }, maxHeightFraction = 0.93f) {
        Text(
            "你的委托、回执、决策卡与提醒只属于这个匿名身份。你可以随时带走，也可以彻底删除。",
            fontSize = 12.5.sp,
            color = WwTextSecondary,
            lineHeight = 19.sp,
            modifier = Modifier.padding(bottom = 8.dp)
        )

        WwBlock(title = "服务器连接（服务器部署 / 局域网演示）") {
            Text("当前服务器：${serverUrl.ifEmpty { "未连接" }}", fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp)
            Text("用户 ID：${api.userId.ifEmpty { "未注册" }}", fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp)
            Spacer(Modifier.height(4.dp))
            OutlinedTextField(
                value = serverInput,
                onValueChange = { serverInput = it },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                placeholder = { Text("服务器地址，如 https://wingwatch.example.com", fontSize = 12.sp, color = WwTextMuted) },
                shape = RoundedCornerShape(10.dp),
                textStyle = androidx.compose.ui.text.TextStyle(fontSize = 12.5.sp)
            )
            Spacer(Modifier.height(6.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                WwButton(
                    if (serverBusy) "正在连接…" else "保存并连接",
                    onClick = { connectToServer(serverInput) },
                    modifier = Modifier.weight(1f),
                    kind = WwButtonKind.GHOST,
                    small = true,
                    enabled = !serverBusy && serverInput.isNotBlank()
                )
                WwButton(
                    "重新自动识别",
                    onClick = { clearServerAddressAndRediscover() },
                    modifier = Modifier.weight(1f),
                    kind = WwButtonKind.GHOST,
                    small = true,
                    enabled = !serverBusy
                )
            }
            Spacer(Modifier.height(4.dp))
            Text("正式部署请填写服务器 HTTPS 域名；本机 / 模拟器 / 局域网自动扫描仅用于本地演示（模拟服务器运行）。匿名身份凭证保存在本机。", fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp)
        }
        Spacer(Modifier.height(8.dp))

        WwBlock(title = "导出 JSON 审计包") {
            Text("含全部委托、回执、决策卡、提醒与回执审计链，并附 sha256 摘要，可离线校验完整性。", fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp)
            Spacer(Modifier.height(8.dp))
            WwButton(
                if (dataBusy == "export") "正在打包…" else "导出我的数据",
                onClick = { exportMyData() },
                modifier = Modifier.fillMaxWidth(),
                kind = WwButtonKind.GHOST,
                enabled = dataBusy.isEmpty()
            )
        }
        Spacer(Modifier.height(8.dp))

        WwBlock(title = "身份恢复码（换设备 / 清缓存前备份）") {
            Text("恢复码可在其他设备恢复同一身份和全部委托数据；恢复码等同于登录凭证，请勿泄露。", fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp)
            Spacer(Modifier.height(8.dp))
            WwButton(
                "复制身份恢复码",
                onClick = { copyRecoveryCode() },
                modifier = Modifier.fillMaxWidth(),
                kind = WwButtonKind.GHOST,
                enabled = dataBusy.isEmpty()
            )
            Spacer(Modifier.height(6.dp))
            WwButton(
                if (recoveryBusy) "正在重新生成…" else "重新生成恢复码（旧码立即失效）",
                onClick = { rotateRecoveryCode() },
                modifier = Modifier.fillMaxWidth(),
                kind = WwButtonKind.GHOST,
                enabled = dataBusy.isEmpty() && !recoveryBusy
            )
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                OutlinedTextField(
                    value = recoveryCodeInput,
                    onValueChange = { recoveryCodeInput = it },
                    modifier = Modifier.weight(1f),
                    singleLine = true,
                    placeholder = { Text("粘贴 WW1:... 恢复码", fontSize = 12.sp, color = WwTextMuted) },
                    shape = RoundedCornerShape(10.dp),
                    textStyle = androidx.compose.ui.text.TextStyle(fontSize = 12.sp)
                )
                Spacer(Modifier.width(6.dp))
                WwButton(
                    if (recoveryBusy) "验证中…" else "恢复身份",
                    onClick = { restoreIdentity() },
                    kind = WwButtonKind.GHOST,
                    small = true,
                    enabled = !recoveryBusy && recoveryCodeInput.isNotBlank()
                )
            }
        }
        Spacer(Modifier.height(8.dp))

        WwBlock(title = "设备迁移码（一次性，10 分钟有效）") {
            Text("在另一台设备打开「我的数据」输入迁移码，即可领取独立设备凭证访问同一身份和全部委托；旧设备不受影响。", fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp)
            Spacer(Modifier.height(8.dp))
            WwButton(
                if (transferCodeBusy) "生成中…" else "生成设备迁移码",
                onClick = { generateTransferCode() },
                modifier = Modifier.fillMaxWidth(),
                kind = WwButtonKind.GHOST,
                enabled = !transferCodeBusy
            )
            val tc = transferCode
            if (tc != null) {
                Spacer(Modifier.height(7.dp))
                Surface(color = WwPrimarySoft, shape = RoundedCornerShape(9.dp), modifier = Modifier.fillMaxWidth()) {
                    Row(Modifier.padding(horizontal = 10.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(tc.optString("code", ""), fontSize = 18.sp, fontWeight = FontWeight.Bold, color = WwPrimaryDark)
                        Spacer(Modifier.weight(1f))
                        Text(
                            "${Math.round(tc.optInt("expires_in_seconds", 600) / 60.0)} 分钟内有效 · 仅可使用一次",
                            fontSize = 11.5.sp,
                            color = WwPrimaryDark
                        )
                    }
                }
            }
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                OutlinedTextField(
                    value = transferClaimInput,
                    onValueChange = { transferClaimInput = it },
                    modifier = Modifier.weight(1f),
                    singleLine = true,
                    placeholder = { Text("输入 6 位迁移码", fontSize = 12.sp, color = WwTextMuted) },
                    shape = RoundedCornerShape(10.dp),
                    textStyle = androidx.compose.ui.text.TextStyle(fontSize = 12.sp)
                )
                Spacer(Modifier.width(6.dp))
                WwButton(
                    if (transferClaimBusy) "领取中…" else "领取身份",
                    onClick = { claimTransferIdentity() },
                    kind = WwButtonKind.GHOST,
                    small = true,
                    enabled = !transferClaimBusy && transferClaimInput.isNotBlank()
                )
            }
        }
        Spacer(Modifier.height(8.dp))

        WwBlock(title = "AI 数据边界：仅本地 AI") {
            Text("关闭云端 AI 后，AI 帮填、行程规划、智能体与核价不会把文本、截图或工具摘要发送到云端大模型，改用本地端侧模型 / 规划器 / 公开规则估算（能力会相应下降，仍可正常使用）。", fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp)
            Spacer(Modifier.height(5.dp))
            val cloudEnabled = policy?.optBoolean("cloud_ai_enabled", true) ?: true
            WwCheckRow(
                checked = policy != null && !cloudEnabled,
                onCheckedChange = {
                    if (policy != null && !aiPolicyBusy) toggleAiPolicy()
                },
                text = when {
                    policy == null -> "读取 AI 数据边界设置中…"
                    cloudEnabled -> "当前：允许云端 AI（默认）"
                    else -> "当前：仅本地 AI（不上传云端模型）"
                }
            )
        }
        Spacer(Modifier.height(8.dp))

        WwBlock(title = "系统通知与通道自检") {
            Text("当前原生通知权限：${notificationPermissionLabel(notifyPerm)}。开启后，前台约每 15 秒轮询；后台由系统周期同步（约 15 分钟一次，受系统 Doze 省电策略影响可能延后），收到决策卡/待付款提醒会弹出系统通知，决策卡通知可直接点「同意购买 / 暂不」；App 被强制停止后需重新打开或依赖后端外部通知通道（飞书/企业微信/钉钉/Bark/Webhook）。", fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp)
            Spacer(Modifier.height(8.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                when {
                    notifyPerm == "granted" -> WwButton(
                        "发送本机测试通知",
                        onClick = { showSystemNotification("望航 · 测试通知", "原生系统通知已开启") },
                        modifier = Modifier.weight(1f),
                        kind = WwButtonKind.GHOST,
                        small = true
                    )
                    notifyPerm == "default" -> WwButton(
                        "开启系统通知",
                        onClick = { requestNotificationPermission() },
                        modifier = Modifier.weight(1f),
                        small = true
                    )
                    else -> WwButton(
                        "打开系统通知设置",
                        onClick = { openNotificationSettings() },
                        modifier = Modifier.weight(1f),
                        kind = WwButtonKind.GHOST,
                        small = true
                    )
                }
                if (notifyPerm != "denied") {
                    WwButton("通知设置", onClick = { openNotificationSettings() }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, small = true)
                }
            }
            Spacer(Modifier.height(9.dp))
            Text(
                buildString {
                    append("后端通知通道：")
                    val channels = notify?.optJSONArray("channels")
                    if (channels != null && channels.length() > 0) {
                        val labels = ArrayList<String>()
                        for (i in 0 until channels.length()) {
                            val ch = channels.optJSONObject(i) ?: continue
                            labels.add(ch.optString("label", ch.optString("channel", "")))
                        }
                        append(labels.joinToString(" · "))
                    } else append("读取中…")
                },
                fontSize = 12.sp,
                color = WwTextSecondary,
                lineHeight = 17.sp
            )
            val fallback = notify?.optJSONObject("fallback")
            if (fallback != null) {
                val degraded = fallback.optBoolean("degraded", false)
                Spacer(Modifier.height(4.dp))
                Surface(color = if (degraded) WwDangerSoft else WwPrimarySoft, shape = RoundedCornerShape(9.dp), modifier = Modifier.fillMaxWidth()) {
                    Text(
                        fallback.optString("advice", ""),
                        fontSize = 12.sp,
                        color = if (degraded) WwDanger else WwPrimaryDark,
                        lineHeight = 17.sp,
                        modifier = Modifier.padding(horizontal = 9.dp, vertical = 7.dp)
                    )
                }
            }
            val channels = notify?.optJSONArray("channels")
            if (channels != null) {
                for (i in 0 until channels.length()) {
                    val ch = channels.optJSONObject(i) ?: continue
                    if (ch.optString("channel", "") == "ws") continue
                    val last = ch.optJSONObject("last_event")
                    Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(ch.optString("label", ""), fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextSecondary)
                        Spacer(Modifier.width(6.dp))
                        if (last != null) {
                            val ok = last.optBoolean("ok", false)
                            Text(
                                (if (ok) "最近成功" else "最近失败") + " · " + last.optString("created_at_local", "刚刚"),
                                fontSize = 11.5.sp,
                                color = if (ok) WwSuccess else WwDanger
                            )
                            if (!ok && last.optStringOrEmpty("error").isNotEmpty()) {
                                Spacer(Modifier.width(4.dp))
                                Text(last.optString("error"), fontSize = 11.sp, color = WwDanger)
                            }
                        } else {
                            Text("暂无投递记录", fontSize = 11.5.sp, color = WwTextMuted)
                        }
                    }
                }
            }
            if (notify != null && notify.optInt("external_count", 0) == 0) {
                Text("尚未配置外部通知通道（页面关闭后无法送达）：可在后端 .env 配置企业微信/钉钉群机器人、Bark、Webhook 或开启 Web Push。", fontSize = 11.5.sp, color = WwTextMuted, lineHeight = 16.sp, modifier = Modifier.padding(top = 4.dp))
            }
            Spacer(Modifier.height(8.dp))
            WwButton(
                if (notifyTestBusy) "正在逐通道发送…" else "发送测试通知（逐通道返回结果）",
                onClick = { testBackendNotifications() },
                modifier = Modifier.fillMaxWidth(),
                kind = WwButtonKind.GHOST,
                enabled = !notifyTestBusy
            )
            val test = notifyTestResults
            val results = test?.optJSONArray("results")
            if (results != null && results.length() > 0) {
                Spacer(Modifier.height(6.dp))
                for (i in 0 until results.length()) {
                    val item = results.optJSONObject(i) ?: continue
                    val ok = item.optBoolean("ok", false)
                    Row(Modifier.padding(top = 3.dp), verticalAlignment = Alignment.Top) {
                        Text(if (ok) "✓" else "✕", color = if (ok) WwSuccess else WwDanger, fontWeight = FontWeight.Bold, fontSize = 12.sp)
                        Spacer(Modifier.width(6.dp))
                        Text(item.optString("label", item.optString("channel", "")), fontSize = 12.sp, color = WwTextSecondary, fontWeight = FontWeight.SemiBold)
                        if (!ok) {
                            Spacer(Modifier.width(6.dp))
                            Text(item.optStringOrEmpty("error"), fontSize = 11.5.sp, color = WwDanger, modifier = Modifier.weight(1f))
                        }
                    }
                }
            } else if (test != null && test.optStringOrEmpty("hint").isNotEmpty()) {
                Text(test.optString("hint"), fontSize = 11.5.sp, color = WwTextMuted, modifier = Modifier.padding(top = 4.dp))
            }
        }
        Spacer(Modifier.height(8.dp))

        WwBlock(title = "系统日历订阅（只读 webcal）") {
            Text("把盯守中的委托与已出票行程加入手机/电脑系统日历：状态变化后日历会自动刷新。链接仅可读取行程事件、不包含账号口令；重新生成或撤销后旧链接立即失效。", fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp)
            if (calendar?.optBoolean("active", false) == true) {
                Spacer(Modifier.height(4.dp))
                Text("当前已启用（仅显示订阅信息，不展示令牌）；下次重新生成时会返回新链接。", fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp)
            }
            if (calendarUrl.isNotEmpty()) {
                Spacer(Modifier.height(6.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(9.dp), modifier = Modifier.weight(1f)) {
                        Text(calendarUrl, fontSize = 11.5.sp, color = WwTextSecondary, modifier = Modifier.padding(horizontal = 9.dp, vertical = 7.dp))
                    }
                    Spacer(Modifier.width(6.dp))
                    WwButton("复制链接", onClick = { copyToClipboard(calendarUrl, "日历订阅链接") }, kind = WwButtonKind.GHOST, small = true)
                }
            }
            Spacer(Modifier.height(8.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                WwButton(
                    when {
                        calendarBusy -> "处理中…"
                        calendar?.optBoolean("active", false) == true -> "重新生成订阅链接"
                        else -> "生成日历订阅链接"
                    },
                    onClick = { createCalendarSubscription() },
                    modifier = Modifier.weight(1f),
                    kind = WwButtonKind.GHOST,
                    enabled = !calendarBusy
                )
                if (calendar?.optBoolean("active", false) == true) {
                    WwButton(
                        "撤销订阅",
                        onClick = { revokeCalendarSubscription() },
                        kind = WwButtonKind.GHOST,
                        enabled = !calendarBusy
                    )
                }
            }
        }
        Spacer(Modifier.height(8.dp))

        Surface(color = WwDangerSoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(12.dp)) {
                Text("删除我的全部数据", fontSize = 13.5.sp, fontWeight = FontWeight.Bold, color = WwDanger)
                Spacer(Modifier.height(4.dp))
                Text("将清理你的委托、提醒、回执与匿名身份，不可恢复；只保留一条不含原始身份标识的匿名清理审计。", fontSize = 12.sp, color = WwDanger.copy(alpha = 0.85f), lineHeight = 17.sp)
                Spacer(Modifier.height(8.dp))
                if (!deleteArmed) {
                    WwButton(
                        "删除我的全部数据",
                        onClick = { deleteArmed = true },
                        modifier = Modifier.fillMaxWidth(),
                        kind = WwButtonKind.DANGER_OUTLINE,
                        enabled = dataBusy.isEmpty()
                    )
                } else {
                    Text("真的要删除吗？此操作不可恢复。", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = WwDanger)
                    Spacer(Modifier.height(7.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        WwButton("再想想", onClick = { deleteArmed = false }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, enabled = dataBusy.isEmpty())
                        WwButton(
                            if (dataBusy == "delete") "正在删除…" else "确认删除",
                            onClick = { deleteMyData() },
                            modifier = Modifier.weight(1f),
                            kind = WwButtonKind.DANGER,
                            enabled = dataBusy.isEmpty()
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun MainActivity.PrefsSheet() {
    val profile = prefsProfile
    val f = prefForm
    WwSheet(title = "🧠 AI 记忆 · 长期偏好", onClose = { prefsOpen = false }, maxHeightFraction = 0.92f) {
        Text(
            "从你的委托里学习长期偏好（至少 2 条证据），全部显式可见、可改、可清空；只在字段缺失时作为默认建议，不覆盖你明确选择。",
            fontSize = 12.5.sp,
            color = WwTextSecondary,
            lineHeight = 18.sp,
            modifier = Modifier.padding(bottom = 8.dp)
        )
        if (prefsLoading && profile == null) {
            Text("正在读取偏好记忆…", fontSize = 13.sp, color = WwTextMuted, modifier = Modifier.fillMaxWidth().padding(vertical = 14.dp), textAlign = TextAlign.Center)
        } else if (prefsError.isNotEmpty() && profile == null) {
            WwErrorText(prefsError)
        } else {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text("自动学习：${if (profile?.optBoolean("learning_enabled", true) == true) "开启" else "已暂停（手工设置或清空后）"}", fontSize = 12.5.sp, color = WwTextSecondary)
                val list = profile?.optJSONArray("list")
                if (list != null && list.length() > 0) Text("共 ${list.length()} 项", fontSize = 12.5.sp, color = WwTextMuted)
            }
            Spacer(Modifier.height(6.dp))
            val list = profile?.optJSONArray("list")
            val keyLabels = mapOf(
                "time_pref" to "起飞时段", "direct_only" to "直飞", "cabin" to "舱等",
                "airline" to "偏好航司", "quantity" to "常用张数", "budget_max" to "常见预算", "route" to "常蹲航线"
            )
            if (list != null && list.length() > 0) {
                Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(horizontal = 10.dp, vertical = 4.dp)) {
                        for (i in 0 until list.length()) {
                            val e = list.optJSONObject(i) ?: continue
                            Row(Modifier.fillMaxWidth().padding(vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                                Text(keyLabels[e.optString("key", "")] ?: e.optString("key", ""), fontSize = 12.sp, color = WwTextMuted, modifier = Modifier.width(76.dp))
                                Text(e.optString("label", ""), fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary, modifier = Modifier.weight(1f))
                                val src = e.optString("source", "")
                                Text(
                                    if (src == "manual") "手工" else "学习 ${e.optInt("evidence")}/${e.optInt("total")} · 置信 ${Math.round(e.optDouble("confidence", 0.0) * 100)}%",
                                    fontSize = 11.sp,
                                    color = if (src == "manual") WwPrimaryDark else WwTextMuted
                                )
                            }
                        }
                    }
                }
            } else {
                Text("还没有学习到偏好：多创建几条相似委托后会自动总结", fontSize = 12.5.sp, color = WwTextMuted, modifier = Modifier.fillMaxWidth().padding(vertical = 12.dp), textAlign = TextAlign.Center)
            }
            Spacer(Modifier.height(8.dp))
            Surface(color = Color(0xFFFAFBFC), shape = RoundedCornerShape(12.dp), border = BorderStroke(1.dp, WwBorder), modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(11.dp)) {
                    Text("手工设置（保存后优先于自动学习）", fontSize = 13.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                    Spacer(Modifier.height(8.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        WwSelect("起飞时段", TIME_OPTIONS, f.timePref, { prefForm = prefForm.copy(timePref = it) }, Modifier.weight(1f))
                        WwSelect("舱等", CABIN_OPTIONS, f.cabin, { prefForm = prefForm.copy(cabin = it) }, Modifier.weight(1f))
                    }
                    Spacer(Modifier.height(6.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        WwField("偏好航司", f.airline, { prefForm = prefForm.copy(airline = it.take(32)) }, modifier = Modifier.weight(1f), placeholder = "如 川航")
                        WwField("常蹲航线", f.route, { prefForm = prefForm.copy(route = it.take(64)) }, modifier = Modifier.weight(1f), placeholder = "如 福州-成都")
                    }
                    Spacer(Modifier.height(6.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        WwField("常见预算（元）", f.budgetMax, { prefForm = prefForm.copy(budgetMax = it.filter { ch -> ch.isDigit() }.take(8)) }, modifier = Modifier.weight(1f), keyboardType = KeyboardType.Number)
                        WwField("常用张数", f.quantity, { prefForm = prefForm.copy(quantity = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), keyboardType = KeyboardType.Number)
                    }
                    WwCheckRow(f.directOnly, { prefForm = prefForm.copy(directOnly = it) }, "只看直飞")
                }
            }
            WwErrorText(prefsError)
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.fillMaxWidth().padding(top = 10.dp)) {
                WwButton("清空记忆", onClick = { clearPrefs() }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, small = true)
                WwButton("重新学习", onClick = { refreshPrefs() }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, small = true)
                WwButton(
                    if (prefsSaving) "保存中…" else "保存偏好",
                    onClick = { savePrefs() },
                    modifier = Modifier.weight(1.4f),
                    small = true,
                    enabled = !prefsSaving
                )
            }
        }
    }
}

@Composable
private fun MainActivity.BindingsSheet() {
    WwSheet(title = "🔗 跨端连接", onClose = { bindOpen = false }, maxHeightFraction = 0.88f) {
        Text(
            "把望航连接到手机系统分享和飞书机器人：在手机浏览器安装 PWA 后可把文本/截图「分享到望航」自动生成 AI 草稿；在飞书绑定后可用对话查委托、建草稿、确认。",
            fontSize = 12.5.sp,
            color = WwTextSecondary,
            lineHeight = 18.sp,
            modifier = Modifier.padding(bottom = 8.dp)
        )
        WwBlock(title = "📱 手机分享到望航") {
            Text("安装为 PWA 后，在浏览器或聊天 App 点分享 → 选择「望航」；页面会打开并自动用 AI 解析分享的文字或截图（只生成草稿，不直接提交）。原生 App 可在「AI 帮填」中上传截图或输入文字。", fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp)
        }
        Spacer(Modifier.height(8.dp))
        WwBlock(title = "🤖 飞书应用机器人") {
            Text("在望航用户端生成一次性绑定码，然后在飞书机器人对话里发送「绑定 绑定码」。", fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp)
            Spacer(Modifier.height(8.dp))
            WwButton("生成飞书绑定码", onClick = { generateBindCode() }, modifier = Modifier.fillMaxWidth(), kind = WwButtonKind.GHOST)
            val code = bindCode
            if (code != null) {
                Spacer(Modifier.height(8.dp))
                Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(10.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                        Text(code.optString("code", ""), fontSize = 22.sp, fontWeight = FontWeight.Bold, color = WwPrimaryDark)
                        val instr = code.optString("instructions", "")
                        if (instr.isNotEmpty()) Text(instr, fontSize = 12.sp, color = WwTextSecondary, textAlign = TextAlign.Center, lineHeight = 17.sp)
                        Text("可用命令：我的委托 / 帮我蹲 明天福州飞成都 预算800 两张 / 确认 单号 / 取消 单号 / 帮助", fontSize = 11.5.sp, color = WwTextMuted, textAlign = TextAlign.Center, lineHeight = 16.sp)
                    }
                }
            }
        }
        Spacer(Modifier.height(8.dp))
        WwBlock(title = "已绑定渠道") {
            if (bindLoading) {
                Text("加载中…", fontSize = 12.5.sp, color = WwTextMuted, modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp), textAlign = TextAlign.Center)
            } else if (bindings.isEmpty()) {
                Text("还没有绑定任何渠道", fontSize = 12.5.sp, color = WwTextMuted, modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp), textAlign = TextAlign.Center)
            } else {
                bindings.forEach { b ->
                    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text("${b.optString("channel")} · ${b.optString("external_id_masked")}", fontSize = 12.5.sp, color = WwTextSecondary, modifier = Modifier.weight(1f))
                        WwButton("解绑", onClick = { unbindChannel(b.optLong("id")) }, kind = WwButtonKind.DANGER_OUTLINE, small = true)
                    }
                }
            }
        }
        WwErrorText(bindError)
    }
}

@Composable
private fun MainActivity.ShareSheet() {
    WwSheet(title = "👥 搭子共享委托", onClose = { shareOpen = false }, maxHeightFraction = 0.93f) {
        WwErrorText(shareError)
        val order = shareOrder
        val data = shareData
        if (order == null && data == null) {
            WwBlock(title = "有邀请码？加入搭子的共享委托") {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    WwField("邀请码", shareJoinCode, { shareJoinCode = it.take(16) }, modifier = Modifier.weight(1f), placeholder = "8 位邀请码")
                    WwField("你的昵称", shareJoinName, { shareJoinName = it.take(20) }, modifier = Modifier.weight(1f), placeholder = "如 小王")
                }
                Spacer(Modifier.height(6.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    WwField("你的预算（元，可选）", shareJoinPrefs.budget, { shareJoinPrefs = shareJoinPrefs.copy(budget = it.filter { ch -> ch.isDigit() }.take(8)) }, modifier = Modifier.weight(1f), keyboardType = KeyboardType.Number)
                    WwSelect("你的时段偏好", listOf("" to "不限", "早" to "早班", "午" to "午间", "晚" to "晚班", "红眼" to "凌晨/红眼"), shareJoinPrefs.timePref, { shareJoinPrefs = shareJoinPrefs.copy(timePref = it) }, Modifier.weight(1f))
                }
                Spacer(Modifier.height(6.dp))
                WwField("偏好航司（可选）", shareJoinPrefs.airline, { shareJoinPrefs = shareJoinPrefs.copy(airline = it.take(32)) }, modifier = Modifier.fillMaxWidth())
                WwCheckRow(shareJoinPrefs.directOnly, { shareJoinPrefs = shareJoinPrefs.copy(directOnly = it) }, "必须直飞")
                Spacer(Modifier.height(8.dp))
                WwButton(
                    if (shareJoining) "加入中…" else "加入共享委托",
                    onClick = { joinShareFlow() },
                    modifier = Modifier.fillMaxWidth(),
                    enabled = !shareJoining
                )
            }
            Spacer(Modifier.height(8.dp))
            WwBlock(title = "我参与的共享") {
                if (shareLoading && shareList.isEmpty()) {
                    Text("正在加载…", fontSize = 12.5.sp, color = WwTextMuted, modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp), textAlign = TextAlign.Center)
                } else if (shareList.isEmpty()) {
                    Text("还没有共享委托。在「正在帮你盯」的委托下点「搭子共享」即可开启。", fontSize = 12.5.sp, color = WwTextMuted, lineHeight = 17.sp)
                } else {
                    shareList.forEach { s ->
                        Row(Modifier.fillMaxWidth().padding(vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text("#${s.optInt("order_id")} ${s.optString("order_target")}", fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                                Text(
                                    (if (s.optString("role") == "owner") "我是发起人" else "我是成员") + " · 邀请码 ${s.optString("code")}",
                                    fontSize = 11.5.sp,
                                    color = WwTextMuted
                                )
                            }
                            WwButton("打开", onClick = { loadShareByCode(s.optString("code", "")) }, kind = WwButtonKind.GHOST, small = true)
                        }
                    }
                }
            }
        } else if (order != null && data == null) {
            if (shareLoading) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp, color = WwPrimary)
                    Spacer(Modifier.width(8.dp))
                    Text("正在加载共享信息…", fontSize = 13.sp, color = WwTextSecondary)
                }
            } else {
                Text(order.target, fontSize = 13.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                Spacer(Modifier.height(4.dp))
                Text("开启后生成邀请码，搭子可以加入并填写各自预算/时段/直飞偏好；系统自动汇总最严格共识与冲突提示，只有你确认后才会更新委托条件。", fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp)
                Spacer(Modifier.height(10.dp))
                WwButton("开启共享并生成邀请码", onClick = { createShareForOrder() }, modifier = Modifier.fillMaxWidth())
            }
        } else if (data != null) {
            val role = data.optString("viewer_role", "")
            val code = data.optString("code", "")
            Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(11.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text("#${data.optInt("order_id")} ${data.optString("order_target")}", fontSize = 13.5.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                        Spacer(Modifier.width(6.dp))
                        WwPill(when (role) { "owner" -> "发起人"; "member" -> "成员"; else -> "管理员" })
                    }
                    Spacer(Modifier.height(4.dp))
                    val expires = data.optStringOrEmpty("expires_at_local")
                    Text("邀请码 $code" + if (expires.isNotEmpty()) " · $expires 前有效" else "", fontSize = 12.5.sp, color = WwTextSecondary)
                }
            }
            Spacer(Modifier.height(6.dp))
            Text("把邀请码 $code 发给搭子（顶部「搭子」入口输入邀请码即可加入）。", fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp)
            Spacer(Modifier.height(8.dp))

            val members = data.optJSONArray("members")
            WwBlock(title = "成员（${members?.length() ?: 0}）") {
                if (members != null) {
                    for (i in 0 until members.length()) {
                        val m = members.optJSONObject(i) ?: continue
                        Row(Modifier.fillMaxWidth().padding(vertical = 3.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text(m.optString("display_name", ""), fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                            Spacer(Modifier.width(5.dp))
                            WwBadge(if (m.optString("role") == "owner") "发起人" else "成员", "blue")
                            Spacer(Modifier.width(6.dp))
                            val timePref = m.optStringOrEmpty("time_pref")
                            val parts = ArrayList<String>()
                            parts.add(m.optIntOrNull("budget_max")?.let { "预算¥$it" } ?: "预算不限")
                            if (timePref.isNotEmpty()) parts.add(TIME_LABELS[timePref] ?: timePref)
                            if (m.optBoolean("direct_only", false)) parts.add("必须直飞")
                            val airline = m.optStringOrEmpty("airline")
                            if (airline.isNotEmpty()) parts.add(airline)
                            Text(parts.joinToString(" · "), fontSize = 11.5.sp, color = WwTextMuted, modifier = Modifier.weight(1f))
                        }
                    }
                }
            }
            Spacer(Modifier.height(8.dp))

            val consensus = data.optJSONObject("consensus")
            if (consensus != null) {
                WwBlock(title = "多人偏好共识（最严格约束聚合）") {
                    val parts = ArrayList<String>()
                    parts.add("预算 ¥${consensus.optIntOrNull("budget_max") ?: "不限"}")
                    parts.add("时段 ${consensus.optStringOrEmpty("time_pref").ifEmpty { "不限/冲突" }}")
                    parts.add("直飞 ${if (consensus.optBoolean("direct_only", false)) "必须" else "不限"}")
                    val cabin = consensus.optStringOrEmpty("cabin")
                    if (cabin.isNotEmpty()) parts.add("舱等 ${CABIN_LABELS[cabin] ?: cabin}")
                    val airline = consensus.optStringOrEmpty("airline")
                    if (airline.isNotEmpty()) parts.add("航司 $airline")
                    Text(parts.joinToString(" · "), fontSize = 12.sp, color = WwTextSecondary, lineHeight = 18.sp)
                    val conflicts = consensus.stringList("conflicts")
                    if (conflicts.isNotEmpty()) {
                        Text("冲突：${conflicts.joinToString("；")}", fontSize = 12.sp, color = WwWarning, lineHeight = 17.sp, modifier = Modifier.padding(top = 4.dp))
                    }
                    val advice = consensus.optStringOrEmpty("advice")
                    if (advice.isNotEmpty()) {
                        Text(advice, fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp, modifier = Modifier.padding(top = 4.dp))
                    }
                    if (data.optBoolean("can_apply", false)) {
                        Spacer(Modifier.height(6.dp))
                        WwButton("按共识更新我的委托", onClick = { applyShareConsensus() }, small = true)
                    }
                    if (!consensus.optBoolean("needs_update", true)) {
                        Text("当前委托条件已符合共识，无需更新。", fontSize = 11.5.sp, color = WwTextMuted, modifier = Modifier.padding(top = 4.dp))
                    }
                }
                Spacer(Modifier.height(8.dp))
            }

            WwBlock(title = "✨ AI 搭子协调员") {
                Text("读取成员偏好、冲突与投票，给出折中建议和各自让步影响；不会自动改单。", fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp)
                Spacer(Modifier.height(6.dp))
                WwButton(
                    when {
                        shareMediating -> "协调分析中…"
                        shareMediation != null -> "重新生成协调建议"
                        else -> "生成 AI 协调建议"
                    },
                    onClick = { mediateShare() },
                    kind = WwButtonKind.GHOST,
                    small = true,
                    enabled = !shareMediating
                )
                val mediation = shareMediation
                if (mediation != null) {
                    Spacer(Modifier.height(7.dp))
                    val headline = mediation.optStringOrEmpty("headline")
                    if (headline.isNotEmpty()) Text(headline, fontSize = 13.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                    val summary = mediation.optStringOrEmpty("summary")
                    if (summary.isNotEmpty()) Text(summary, fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp)
                    val impacts = mediation.optJSONArray("member_impacts")
                    if (impacts != null) {
                        for (i in 0 until impacts.length()) {
                            val m = impacts.optJSONObject(i) ?: continue
                            Row(Modifier.padding(top = 3.dp)) {
                                Text(m.optString("display_name", ""), fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                                Spacer(Modifier.width(6.dp))
                                Text(m.optString("impact", ""), fontSize = 12.sp, color = WwTextSecondary, modifier = Modifier.weight(1f))
                            }
                        }
                    }
                    val suggestions = mediation.stringList("suggestions")
                    suggestions.forEachIndexed { idx, s ->
                        Text("建议 ${idx + 1}：$s", fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp, modifier = Modifier.padding(top = 3.dp))
                    }
                    val source = mediation.optStringOrEmpty("source")
                    val fallback = mediation.optStringOrEmpty("fallback_reason")
                    val disclaimer = mediation.optStringOrEmpty("disclaimer")
                    Text(
                        "来源：${if (source == "cloud_llm") "云端 AI 叙述（数字事实已校验）" else "本地协调模板"}" +
                            (if (fallback.isNotEmpty()) " · $fallback" else "") +
                            (if (disclaimer.isNotEmpty()) " · $disclaimer" else ""),
                        fontSize = 11.5.sp,
                        color = WwTextMuted,
                        lineHeight = 16.sp,
                        modifier = Modifier.padding(top = 5.dp)
                    )
                }
            }
            Spacer(Modifier.height(8.dp))

            if (role == "member") {
                WwBlock(title = "我的偏好") {
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        WwField("预算（元）", shareJoinPrefs.budget, { shareJoinPrefs = shareJoinPrefs.copy(budget = it.filter { ch -> ch.isDigit() }.take(8)) }, modifier = Modifier.weight(1f), keyboardType = KeyboardType.Number)
                        WwSelect("时段", listOf("" to "不限", "早" to "早班", "午" to "午间", "晚" to "晚班", "红眼" to "凌晨/红眼"), shareJoinPrefs.timePref, { shareJoinPrefs = shareJoinPrefs.copy(timePref = it) }, Modifier.weight(1f))
                    }
                    Spacer(Modifier.height(6.dp))
                    WwField("航司", shareJoinPrefs.airline, { shareJoinPrefs = shareJoinPrefs.copy(airline = it.take(32)) }, modifier = Modifier.fillMaxWidth())
                    WwCheckRow(shareJoinPrefs.directOnly, { shareJoinPrefs = shareJoinPrefs.copy(directOnly = it) }, "必须直飞")
                    Spacer(Modifier.height(8.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        WwButton("退出共享", onClick = { leaveShare() }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, small = true)
                        WwButton(
                            if (shareSavingPrefs) "保存中…" else "保存我的偏好",
                            onClick = { saveShareMemberPrefs() },
                            modifier = Modifier.weight(1.4f),
                            small = true,
                            enabled = !shareSavingPrefs
                        )
                    }
                }
                Spacer(Modifier.height(8.dp))
            }

            val cardsArr = data.optJSONArray("cards")
            if (cardsArr != null && cardsArr.length() > 0) {
                WwBlock(title = "决策卡投票（仅参考，不自动下单）") {
                    for (i in 0 until cardsArr.length()) {
                        val c = cardsArr.optJSONObject(i) ?: continue
                        val cardId = c.optLong("id")
                        val votes = c.optJSONObject("votes") ?: JSONObject()
                        Column(Modifier.fillMaxWidth().padding(vertical = 5.dp)) {
                            Text(c.optString("title", ""), fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                            Text("¥${c.optInt("price")} × ${c.optInt("quantity")} · ${c.optString("status")}", fontSize = 11.5.sp, color = WwTextMuted)
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text("同意 ${votes.optInt("agree")} · 再等等 ${votes.optInt("wait")}", fontSize = 11.5.sp, color = WwTextSecondary, modifier = Modifier.weight(1f))
                                if (role != "admin") {
                                    val viewerVote = votes.optStringOrEmpty("viewer_vote")
                                    WwButton(
                                        "同意",
                                        onClick = { voteShareCard(cardId, "agree") },
                                        kind = if (viewerVote == "agree") WwButtonKind.PRIMARY else WwButtonKind.GHOST,
                                        small = true
                                    )
                                    Spacer(Modifier.width(5.dp))
                                    WwButton(
                                        "再等等",
                                        onClick = { voteShareCard(cardId, "wait") },
                                        kind = if (viewerVote == "wait") WwButtonKind.PRIMARY else WwButtonKind.GHOST,
                                        small = true
                                    )
                                }
                            }
                        }
                    }
                }
                Spacer(Modifier.height(8.dp))
            }

            if (role == "owner" || role == "admin") {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    WwButton("关闭共享", onClick = { closeShareForOrder() }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, small = true)
                    WwButton("刷新共享信息", onClick = { loadShareByCode(code) }, modifier = Modifier.weight(1.4f), small = true)
                }
            } else {
                WwButton("刷新共享信息", onClick = { loadShareByCode(code) }, modifier = Modifier.fillMaxWidth(), kind = WwButtonKind.GHOST, small = true)
            }
            val disclaimer = data.optStringOrEmpty("disclaimer")
            if (disclaimer.isNotEmpty()) {
                Text(disclaimer, fontSize = 11.5.sp, color = WwTextMuted, lineHeight = 16.sp, modifier = Modifier.padding(top = 8.dp))
            }
        }
    }
}

private fun modeLabelFor(data: JSONObject?): String {
    if (data == null) return ""
    val mode = data.optString("mode", "")
    return when (mode) {
        "cloud", "cloud_llm" -> "云端工具调用"
        "fallback" -> "云端降级 · 本地规划"
        "local", "local_planner" -> "本地端侧规划"
        else -> mode
    }
}

private fun actionLabel(action: String): String = when (action) {
    "create_order" -> "创建委托并开始盯守"
    "update_order" -> "修改委托条件"
    "activate_order" -> "确认并开始盯守"
    "cancel_order" -> "取消委托"
    "apply_share_consensus" -> "按搭子共识改单"
    "add_reminder_item" -> "添加到出行清单"
    else -> action.ifEmpty { "待确认方案" }
}

@Composable
private fun MainActivity.AgentSheet() {
    val agentScroll = rememberScrollState()
    LaunchedEffect(agentMessages, agentBusy, agentPendingProposals) {
        kotlinx.coroutines.delay(40)
        agentScroll.animateScrollTo(agentScroll.maxValue)
    }
    WwSheet(title = "✨ AI 智能体", onClose = { agentOpen = false }, maxHeightFraction = 0.94f, scrollState = agentScroll) {
        val caps = agentCapabilities
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                buildString {
                    if (caps != null) append(modeLabelFor(caps)) else append("正在确认运行模式…")
                    append(" · 自主规划并调用工具，修改类操作必须由你确认")
                },
                fontSize = 11.5.sp,
                color = WwTextMuted,
                lineHeight = 16.sp,
                modifier = Modifier.weight(1f)
            )
            WwButton("新对话", onClick = { newAgentConversation() }, kind = WwButtonKind.GHOST, small = true, enabled = !agentBusy)
        }
        Spacer(Modifier.height(6.dp))
        Row(
            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(6.dp)
        ) {
            listOf(
                "我的委托", "预测一下时机", "为什么没蹲到，放宽什么条件好？",
                "看看出行清单", "帮我规划行程", "我上次福州飞成都的委托是什么"
            ).forEach { q ->
                Surface(
                    color = WwBackgroundSoft,
                    shape = RoundedCornerShape(50),
                    modifier = Modifier.clip(RoundedCornerShape(50)).clickable(enabled = !agentBusy) { sendAgentQuickPrompt(q) }
                ) {
                    Text(q, fontSize = 11.5.sp, color = WwTextSecondary, modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp), maxLines = 1)
                }
            }
        }
        Spacer(Modifier.height(8.dp))

        if (agentMessages.isEmpty() && !agentLoadingHistory) {
            Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(12.dp)) {
                    Text("把目标直接说给我，我来选工具、查数据、给方案。", fontSize = 13.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                    Text("例如：「帮我蹲 明天福州飞成都 预算800 两张」「预测一下我这张委托的时机」「为什么没蹲到？放宽什么条件好？」", fontSize = 12.sp, color = WwTextSecondary, lineHeight = 18.sp)
                    Text("待确认方案只有你点「确认执行」后才会创建/改单；我不会付款或自动下单。", fontSize = 11.5.sp, color = WwTextMuted, lineHeight = 16.sp)
                }
            }
        }
        if (agentLoadingHistory) {
            Text("正在加载历史会话…", fontSize = 12.5.sp, color = WwTextMuted, modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp), textAlign = TextAlign.Center)
        }
        agentMessages.forEach { msg ->
            val isUser = msg.role == "user"
            Row(
                Modifier.fillMaxWidth().padding(vertical = 4.dp),
                horizontalArrangement = if (isUser) Arrangement.End else Arrangement.Start
            ) {
                Surface(
                    color = when {
                        isUser -> WwPrimary
                        msg.notice -> WwSuccessSoft
                        msg.error -> WwDangerSoft
                        else -> Color.White
                    },
                    contentColor = if (isUser) Color.White else WwTextPrimary,
                    shape = RoundedCornerShape(14.dp),
                    border = if (isUser) null else BorderStroke(1.dp, WwBorder),
                    modifier = Modifier.widthIn(max = 320.dp)
                ) {
                    Column(Modifier.padding(10.dp)) {
                        if (msg.content.isNotEmpty()) {
                            Text(msg.content, fontSize = 13.sp, lineHeight = 19.sp)
                        }
                        if (msg.clarification.isNotEmpty()) {
                            Spacer(Modifier.height(5.dp))
                            Text("还需要你补充：", fontSize = 12.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                            msg.clarification.forEach { q -> Text("· $q", fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp) }
                        }
                        if (msg.metaMode.isNotEmpty() || msg.metaModel.isNotEmpty() || msg.metaLatencyMs != null) {
                            Spacer(Modifier.height(5.dp))
                            val metaParts = ArrayList<String>()
                            if (msg.metaMode.isNotEmpty()) metaParts.add(
                                when (msg.metaMode) {
                                    "cloud", "cloud_llm" -> "云端工具调用"
                                    "fallback" -> "云端降级 · 本地规划"
                                    "local", "local_planner" -> "本地端侧规划"
                                    else -> msg.metaMode
                                }
                            )
                            if (msg.metaWorkflow.isNotEmpty()) metaParts.add(msg.metaWorkflow)
                            if (msg.metaModel.isNotEmpty()) metaParts.add(msg.metaModel)
                            if (msg.metaLatencyMs != null) metaParts.add("${msg.metaLatencyMs}ms")
                            if (!msg.guardrailsPassed) metaParts.add("护栏已介入")
                            Text(metaParts.joinToString(" · "), fontSize = 11.sp, color = WwTextMuted)
                        }
                        if (msg.fallbackReason.isNotEmpty()) {
                            Text("降级原因：${msg.fallbackReason}", fontSize = 11.sp, color = WwWarning, lineHeight = 15.sp)
                        }
                        if (msg.steps.isNotEmpty()) {
                            Spacer(Modifier.height(4.dp))
                            Text("执行轨迹（${msg.steps.size} 步）", fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextMuted)
                            msg.steps.forEachIndexed { idx, s ->
                                Text(
                                    "${idx + 1}. ${if (s.type == "tool") toolLabel(s.name) else "生成答复"}" +
                                        (if (s.summary.isNotEmpty()) " · ${s.summary}" else ""),
                                    fontSize = 11.sp,
                                    color = WwTextMuted,
                                    lineHeight = 15.sp
                                )
                            }
                        }
                    }
                }
            }
        }
        if (agentBusy) {
            Row(Modifier.padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                CircularProgressIndicator(modifier = Modifier.size(15.dp), strokeWidth = 2.dp, color = WwPrimary)
                Spacer(Modifier.width(8.dp))
                Text(agentBusyStage.ifEmpty { "智能体正在规划并调用工具…" }, fontSize = 12.sp, color = WwTextSecondary)
            }
        }

        if (agentPendingProposals.isNotEmpty()) {
            Spacer(Modifier.height(8.dp))
            Surface(color = Color(0xFFFFFBF2), shape = RoundedCornerShape(12.dp), border = BorderStroke(1.dp, Color(0xFFF3E2BE)), modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(10.dp)) {
                    Text("待你确认（${agentPendingProposals.size}）", fontSize = 13.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                    agentPendingProposals.forEach { p ->
                        Surface(color = Color.White, shape = RoundedCornerShape(10.dp), border = BorderStroke(1.dp, WwBorder), modifier = Modifier.fillMaxWidth().padding(top = 6.dp)) {
                            Column(Modifier.padding(9.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text(actionLabel(p.action), fontSize = 12.5.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                                    Spacer(Modifier.width(6.dp))
                                    Text(p.summary, fontSize = 12.sp, color = WwTextSecondary, modifier = Modifier.weight(1f), lineHeight = 17.sp)
                                }
                                p.fields.forEach { (label, value) ->
                                    Row(Modifier.padding(top = 3.dp)) {
                                        Text(label, fontSize = 11.5.sp, color = WwTextMuted, modifier = Modifier.width(68.dp))
                                        Text(value, fontSize = 11.5.sp, color = WwTextSecondary, modifier = Modifier.weight(1f), lineHeight = 16.sp)
                                    }
                                }
                                Row(Modifier.fillMaxWidth().padding(top = 6.dp), horizontalArrangement = Arrangement.End) {
                                    WwButton("忽略", onClick = { rejectAgentProposal(p) }, kind = WwButtonKind.GHOST, small = true, enabled = agentProposalBusyId != p.id)
                                    Spacer(Modifier.width(6.dp))
                                    WwButton(if (agentProposalBusyId == p.id) "处理中…" else "确认执行", onClick = { confirmAgentProposal(p) }, small = true, enabled = agentProposalBusyId != p.id)
                                }
                            }
                        }
                    }
                }
            }
        }
        WwErrorText(agentError)
        Spacer(Modifier.height(8.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(
                value = agentInput,
                onValueChange = { if (it.length <= 1000) agentInput = it },
                modifier = Modifier.weight(1f),
                placeholder = { Text("说你的目标，例如：帮我蹲 明天福州飞成都 预算800 两张", fontSize = 12.5.sp, color = WwTextMuted) },
                maxLines = 3,
                shape = RoundedCornerShape(12.dp),
                textStyle = androidx.compose.ui.text.TextStyle(fontSize = 13.sp)
            )
            Spacer(Modifier.width(8.dp))
            WwButton(
                if (agentBusy) "…" else "发送",
                onClick = { sendAgentInput() },
                enabled = !agentBusy && agentInput.trim().isNotEmpty(),
                height = 46.dp
            )
        }
        Row(Modifier.fillMaxWidth().padding(top = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            WwButton("🎤 语音对话", onClick = { startSpeechInput("agent") }, kind = WwButtonKind.GHOST, small = true, enabled = !agentBusy)
            Spacer(Modifier.width(8.dp))
            Text("语音识别后自动回填并发送，请核对内容", fontSize = 11.5.sp, color = WwTextMuted)
        }
        Text(
            "AI 只提供查询结果与待确认方案；不会代付、自动下单或替你确认决策卡。所有修改都需你点「确认执行」。",
            fontSize = 11.5.sp,
            color = WwTextMuted,
            lineHeight = 16.sp,
            modifier = Modifier.padding(top = 6.dp)
        )
    }
}
