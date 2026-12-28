package com.wingwatch.app

import android.app.Activity
import android.content.Intent
import android.speech.RecognizerIntent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Warning
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.wingwatch.app.ui.WwBackgroundSoft
import com.wingwatch.app.ui.WwBorder
import com.wingwatch.app.ui.WwBrandMark
import com.wingwatch.app.ui.WwDanger
import com.wingwatch.app.ui.WwPageBg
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
import kotlinx.coroutines.delay
import org.json.JSONObject
import java.util.Locale

internal val ACTIVE_ORDER_STATUSES = setOf("draft", "watching", "triggered", "awaiting_payment")

@Composable
internal fun MainActivity.AppRoot() {
    val imagePicker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        val target = pendingImageTarget
        pendingImageTarget = null
        if (uri != null && target != null) handleImagePicked(target, uri)
    }
    launchImagePicker = { target ->
        pendingImageTarget = target
        imagePicker.launch("image/*")
    }
    val speechLauncher = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        if (result.resultCode == Activity.RESULT_OK) {
            val text = result.data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull().orEmpty()
            if (text.isNotBlank()) handleSpeechResult(text)
        }
    }
    launchSpeech = {
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, "zh-CN")
            putExtra(RecognizerIntent.EXTRA_PROMPT, "请说出你的目标")
        }
        try {
            speechLauncher.launch(intent)
        } catch (_: Exception) {
            speechTarget = null
            toast("当前设备不支持语音识别，请使用文字或截图")
        }
    }
    LaunchedEffect(screen, pendingShareText, pendingShareImageUri) {
        if (screen == "main" && (pendingShareText.isNotEmpty() || pendingShareImageUri != null)) {
            val sharedText = pendingShareText
            val sharedImage = pendingShareImageUri
            pendingShareText = ""
            pendingShareImageUri = null
            openCreateSheet()
            if (sharedText.isNotEmpty()) aiDraftText = sharedText
            if (sharedImage != null) handleImagePicked("draft_share", sharedImage) else runAiDraft()
        }
    }

    when (screen) {
        "discovering", "loading" -> DiscoveryScreen()
        "offline" -> OfflineScreen()
        else -> MainScreen()
    }
    AppOverlays()
}

@Composable
private fun MainActivity.DiscoveryScreen() {
    Box(Modifier.fillMaxSize().background(WwPageBg), contentAlignment = Alignment.Center) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(32.dp),
            horizontalAlignment = Alignment.CenterHorizontally
        ) {
            WwBrandMark(52.dp)
            Spacer(Modifier.height(12.dp))
            Text("望航 WingWatch", fontSize = 22.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
            Spacer(Modifier.height(4.dp))
            Text("真实机票盯守 · 你选条件，剩下的交给我", fontSize = 13.sp, color = WwTextMuted)
            Spacer(Modifier.height(26.dp))
            CircularProgressIndicator(color = WwPrimary, strokeWidth = 3.dp)
            Spacer(Modifier.height(16.dp))
            Text(
                discoveryText,
                fontSize = 14.sp,
                color = WwTextSecondary,
                textAlign = TextAlign.Center,
                lineHeight = 21.sp
            )
            Spacer(Modifier.height(14.dp))
            Text(
                "正在连接已配置的服务器地址；本机 / 模拟器 / 同一 Wi-Fi 局域网自动发现仅用于本地演示（模拟服务器运行）。",
                fontSize = 12.sp,
                color = WwTextMuted,
                textAlign = TextAlign.Center,
                lineHeight = 18.sp
            )
        }
    }
}

@Composable
private fun MainActivity.OfflineScreen() {
    Box(Modifier.fillMaxSize().background(WwPageBg), contentAlignment = Alignment.Center) {
        Column(
            modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(28.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center
        ) {
            Icon(Icons.Filled.Warning, contentDescription = null, tint = WwWarning, modifier = Modifier.size(52.dp))
            Spacer(Modifier.height(10.dp))
            Text("服务不可用", fontSize = 22.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
            Spacer(Modifier.height(12.dp))
            Text(
                offlineDetail,
                fontSize = 13.5.sp,
                color = WwTextSecondary,
                textAlign = TextAlign.Center,
                lineHeight = 21.sp
            )
            Spacer(Modifier.height(18.dp))
            OutlinedTextField(
                value = serverInput,
                onValueChange = { serverInput = it },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                placeholder = { Text("服务器地址，如 https://wingwatch.example.com", fontSize = 12.5.sp, color = WwTextMuted) },
                shape = RoundedCornerShape(12.dp),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                textStyle = androidx.compose.ui.text.TextStyle(fontSize = 13.sp)
            )
            Spacer(Modifier.height(8.dp))
            WwButton(
                text = if (serverBusy) "正在连接…" else "保存并连接服务器",
                onClick = { connectToServer(serverInput) },
                modifier = Modifier.fillMaxWidth(),
                height = 48.dp,
                enabled = !serverBusy && serverInput.isNotBlank()
            )
            Spacer(Modifier.height(8.dp))
            WwButton(
                text = "重新自动识别",
                onClick = { retryDiscoveryNow() },
                modifier = Modifier.fillMaxWidth(),
                kind = WwButtonKind.GHOST,
                height = 44.dp,
                enabled = !serverBusy
            )
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                CircularProgressIndicator(modifier = Modifier.size(14.dp), strokeWidth = 2.dp, color = WwPrimary)
                Spacer(Modifier.width(8.dp))
                Text("应用会自动持续重试；也可直接填写服务器地址", fontSize = 12.sp, color = WwTextMuted)
            }
        }
    }
}

@Composable
private fun MainActivity.MainScreen() {
    val pendingCards = cards.filter { it.status == "pending" }
    val pastCards = cards.filter { it.status != "pending" }
    val activeOrders = orders.filter { it.status in ACTIVE_ORDER_STATUSES }
    val finishedOrders = orders.filter { it.status !in ACTIVE_ORDER_STATUSES }
    val payOrders = orders.filter { it.status == "awaiting_payment" && it.payment != null }
    val tripBanner = computeTripBanner()

    Scaffold(
        modifier = Modifier.statusBarsPadding(),
        containerColor = WwPageBg,
        bottomBar = {
            Surface(color = Color.White, shadowElevation = 8.dp) {
                Box(Modifier.fillMaxWidth().navigationBarsPadding().padding(horizontal = 16.dp, vertical = 10.dp)) {
                    WwButton(
                        text = "＋ 选条件，盯真实机票",
                        onClick = { openCreateSheet() },
                        modifier = Modifier.fillMaxWidth(),
                        height = 48.dp
                    )
                }
            }
        }
    ) { padding ->
        LazyColumn(
            modifier = Modifier.padding(padding).fillMaxSize(),
            contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 22.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            item { MainHeader() }
            if (statusLine.isNotEmpty() && (screen != "main" || !online || statusLine.startsWith("服务") || statusLine.startsWith("正在"))) {
                item {
                    Text(
                        statusLine,
                        fontSize = 12.sp,
                        color = if (!online || statusLine.startsWith("服务")) WwWarning else WwTextMuted,
                        lineHeight = 17.sp,
                        modifier = Modifier.padding(horizontal = 2.dp)
                    )
                }
            }
            if (notifyPerm != "granted") {
                item { NotifyBar() }
            }
            if (tripBanner != null) {
                item { TripBanner(tripBanner) }
            }
            item { DailyBriefCard() }
            item { StandupExtras() }
            if (pendingCards.isNotEmpty()) {
                items(pendingCards, key = { "card-${it.id}" }) { card ->
                    DecisionCardView(card)
                }
            }
            if (payOrders.isNotEmpty()) {
                items(payOrders, key = { "pay-${it.id}" }) { order ->
                    PayCard(order)
                }
            }
            item {
                Column {
                    WwSectionHeader("正在帮你盯", activeOrders.size)
                    Spacer(Modifier.height(8.dp))
                    if (activeOrders.isEmpty()) {
                        WwEmptyCard("现在还没在盯什么\n点下面的按钮，选好条件就行")
                    } else {
                        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                            activeOrders.forEach { order -> OrderCard(order, finished = false) }
                        }
                    }
                }
            }
            if (finishedOrders.isNotEmpty()) {
                item {
                    Column {
                        WwSectionHeader("已经结束的")
                        Spacer(Modifier.height(8.dp))
                        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                            finishedOrders.forEach { order -> OrderCard(order, finished = true) }
                        }
                    }
                }
            }
            if (pastCards.isNotEmpty()) {
                item {
                    Column {
                        WwSectionHeader("历史提醒", pastCards.size)
                        Spacer(Modifier.height(8.dp))
                        val visible = if (showAllHistory) pastCards else pastCards.take(3)
                        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            visible.forEach { card -> HistoryCard(card) }
                        }
                        if (pastCards.size > 3) {
                            Text(
                                if (showAllHistory) "收起" else "查看全部 ${pastCards.size} 条",
                                fontSize = 12.5.sp,
                                color = WwTextMuted,
                                textAlign = TextAlign.Center,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(8.dp))
                                    .clickable { showAllHistory = !showAllHistory }
                                    .padding(vertical = 8.dp)
                            )
                        }
                    }
                }
            }
            item {
                Text(
                    "只走官方渠道 · 一人一单 · 每一步都有记录",
                    fontSize = 12.sp,
                    color = WwTextMuted,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.fillMaxWidth().padding(vertical = 10.dp)
                )
            }
        }
    }
}

private fun MainActivity.computeTripBanner(): TripBannerInfo? {
    var best: TripBannerInfo? = null
    for (o in orders) {
        if (o.status != "executed" || o.category != "flight") continue
        val r = remindersByOrder[o.id] ?: continue
        val daysLeft = r.optIntOrNull("days_left") ?: continue
        if (daysLeft < 0) continue
        if (best == null || daysLeft < best.daysLeft) {
            best = TripBannerInfo(
                order = o,
                tripDate = r.optStringOrEmpty("next_trip_date"),
                label = r.optStringOrEmpty("next_trip_label"),
                daysLeft = daysLeft,
                done = r.optInt("done", 0),
                total = r.optInt("total", 0),
                weather = r.optStringOrEmpty("weather")
            )
        }
    }
    return best
}

@Composable
private fun MainActivity.MainHeader() {
    Column {
        Row(verticalAlignment = Alignment.CenterVertically) {
            WwBrandMark(40.dp)
            Spacer(Modifier.width(10.dp))
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("望航", fontSize = 20.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                    Spacer(Modifier.width(6.dp))
                    WwPill("用户端")
                }
                Text("真实机票盯守 · 你选条件，剩下的交给我", fontSize = 12.5.sp, color = WwTextMuted)
            }
            Column(horizontalAlignment = Alignment.End) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Box(
                        Modifier
                            .size(8.dp)
                            .clip(CircleShape)
                            .background(if (online) WwSuccess else WwTextMuted)
                    )
                    Spacer(Modifier.width(5.dp))
                    Text(if (online) "在线" else "连接中", fontSize = 12.sp, color = WwTextMuted)
                }
                Spacer(Modifier.height(2.dp))
                WwLinkButton("刷新", onClick = { refreshData(false) }, color = WwPrimary, fontSize = 12.sp)
            }
        }
        Spacer(Modifier.height(4.dp))
        Row(
            modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(14.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            WwLinkButton("AI 值守室", onClick = { openAiHub() }, color = WwTextSecondary, fontSize = 12.5.sp)
            WwLinkButton("使用手册", onClick = { openManual() }, color = WwTextSecondary, fontSize = 12.5.sp)
            Row(verticalAlignment = Alignment.CenterVertically) {
                WwLinkButton("✨ AI 智能体", onClick = { openAgent() }, color = WwTextSecondary, fontSize = 12.5.sp)
                if (!prefs.getBoolean("agent_entry_seen", false)) {
                    Box(Modifier.padding(start = 2.dp).size(6.dp).clip(CircleShape).background(WwDanger))
                }
            }
            WwLinkButton("AI 记忆", onClick = { openPrefs() }, color = WwTextSecondary, fontSize = 12.5.sp)
            WwLinkButton("跨端", onClick = { openBindings() }, color = WwTextSecondary, fontSize = 12.5.sp)
            WwLinkButton("搭子", onClick = { openShareHub() }, color = WwTextSecondary, fontSize = 12.5.sp)
            WwLinkButton("我的数据", onClick = { openDataSheet() }, color = WwTextSecondary, fontSize = 12.5.sp)
        }
    }
}

@Composable
private fun MainActivity.NotifyBar() {
    val denied = notifyPerm == "denied" || notifyPerm == "unsupported"
    Surface(
        color = if (denied) WwBackgroundSoft else WwPrimarySoft,
        shape = RoundedCornerShape(12.dp),
        modifier = Modifier.fillMaxWidth()
    ) {
        Row(
            Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                when (notifyPerm) {
                    "default" -> "开启系统通知，蹲到票第一时间弹给你"
                    "denied" -> "系统通知未授权：页面打开时仍会提醒你"
                    else -> "当前访问方式不支持系统通知：页面打开时仍会提醒你"
                },
                modifier = Modifier.weight(1f),
                fontSize = 12.5.sp,
                color = if (denied) WwTextMuted else WwPrimaryDark,
                lineHeight = 18.sp
            )
            if (notifyPerm == "default") {
                Spacer(Modifier.width(8.dp))
                Surface(
                    color = WwPrimary,
                    shape = RoundedCornerShape(50),
                    modifier = Modifier.clip(RoundedCornerShape(50)).clickable { requestNotificationPermission() }
                ) {
                    Text(
                        "开启通知",
                        color = Color.White,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp)
                    )
                }
            } else if (notifyPerm == "denied") {
                Spacer(Modifier.width(8.dp))
                WwLinkButton("去设置", onClick = { openNotificationSettings() }, color = WwPrimary, fontSize = 12.sp)
            }
        }
    }
}

@Composable
private fun MainActivity.TripBanner(info: TripBannerInfo) {
    Surface(
        color = Color(0xFFEEF4FF),
        shape = RoundedCornerShape(16.dp),
        border = BorderStroke(1.dp, Color(0xFFD6E4FF)),
        shadowElevation = 1.dp,
        modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).clickable { openReminders(info.order) }
    ) {
        Row(Modifier.padding(horizontal = 14.dp, vertical = 11.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("🧳", fontSize = 22.sp)
            Spacer(Modifier.width(10.dp))
            Column(Modifier.weight(1f)) {
                Text(
                    "出行提醒助手 · ${if (info.label.isNotEmpty()) "${info.label} " else ""}${formatDate(info.tripDate)} ${tripDaysText(info.daysLeft)}",
                    fontSize = 13.5.sp,
                    fontWeight = FontWeight.Bold,
                    color = WwTextPrimary,
                    lineHeight = 18.sp
                )
                Text(
                    "乘机必备已准备 ${info.done}/${info.total}" + if (info.weather.isNotEmpty()) " · 目的地 ${info.weather}" else "",
                    fontSize = 12.sp,
                    color = WwTextMuted,
                    lineHeight = 17.sp
                )
            }
            Text("查看清单 ›", fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwPrimary)
        }
    }
}

@Composable
private fun MainActivity.DailyBriefCard() {
    val brief = dailyBrief
    Surface(
        color = Color(0xFFF4F2FF),
        shape = RoundedCornerShape(16.dp),
        border = BorderStroke(1.dp, Color(0xFFDBE6FF))
    ) {
        Column(
            Modifier
                .fillMaxWidth()
                .background(Brush.linearGradient(listOf(Color(0xFFEEF4FF), Color(0xFFF7F2FF))))
                .padding(13.dp)
        ) {
            Row(verticalAlignment = Alignment.Top) {
                Column(Modifier.weight(1f)) {
                    Text("✨ AI 守候简报", fontSize = 14.sp, fontWeight = FontWeight.Bold, color = Color(0xFF1E3A8A))
                    Text(
                        if (brief != null) "${brief.optStringOrEmpty("generated_at_local")} · ${briefSourceLabel(brief)}"
                        else "每天自动汇总你的委托状态与时机建议",
                        fontSize = 11.5.sp,
                        color = WwTextMuted,
                        lineHeight = 16.sp
                    )
                }
                Surface(
                    color = Color.White,
                    shape = RoundedCornerShape(50),
                    border = BorderStroke(1.dp, Color(0xFFC7D8FF)),
                    modifier = Modifier.clip(RoundedCornerShape(50)).clickable(enabled = !dailyBriefBusy) { generateDailyBrief() }
                ) {
                    Text(
                        if (dailyBriefBusy) "生成中…" else if (brief != null) "刷新" else "生成简报",
                        fontSize = 12.sp,
                        color = Color(0xFF2457C5),
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp)
                    )
                }
            }
            if (brief != null) {
                val headline = brief.optStringOrEmpty("headline")
                if (headline.isNotEmpty()) {
                    Spacer(Modifier.height(8.dp))
                    Text(headline, fontSize = 13.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary, lineHeight = 19.sp)
                }
                val summary = brief.optStringOrEmpty("summary")
                if (summary.isNotEmpty()) {
                    Spacer(Modifier.height(4.dp))
                    Text(summary, fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp)
                }
                val items = brief.optJSONArray("orders")
                if (items != null && items.length() > 0) {
                    Spacer(Modifier.height(6.dp))
                    for (i in 0 until minOf(items.length(), 4)) {
                        val item = items.optJSONObject(i) ?: continue
                        Column(Modifier.fillMaxWidth().padding(vertical = 5.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(
                                    "#${item.optInt("order_id")} ${item.optStringOrEmpty("target")}",
                                    fontSize = 12.5.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    color = WwTextPrimary
                                )
                                Spacer(Modifier.width(6.dp))
                                Text(item.optStringOrEmpty("status_label"), fontSize = 11.sp, color = WwTextMuted)
                            }
                            val note = item.optStringOrEmpty("ai_note").ifEmpty { item.optStringOrEmpty("suggestion") }
                            if (note.isNotEmpty()) {
                                Text(note, fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp)
                            }
                        }
                    }
                }
                val suggestions = brief.stringList("suggestions")
                if (suggestions.isNotEmpty()) {
                    Spacer(Modifier.height(4.dp))
                    suggestions.forEach { s ->
                        Text("· $s", fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp)
                    }
                }
                Text(
                    brief.optStringOrEmpty("disclaimer").ifEmpty { "AI 只给建议，关键操作需本人确认；不代付、不自动下单" },
                    fontSize = 11.sp,
                    color = WwTextMuted,
                    lineHeight = 15.sp,
                    modifier = Modifier.padding(top = 6.dp)
                )
            } else {
                Spacer(Modifier.height(8.dp))
                Text("还没有今日简报：点「生成简报」或等每日定时汇总。", fontSize = 12.5.sp, color = WwTextMuted)
            }
        }
    }
}

private fun briefSourceLabel(brief: JSONObject): String = when {
    brief.optString("source", "") == "cloud_llm" -> "云端 AI 叙述 · 事实数字已校验"
    brief.optString("mode", "") == "fallback" -> "本地简报（云端降级）"
    else -> "本地端侧简报"
}

@Composable
private fun MainActivity.DecisionCardView(card: CardItem) {
    var remaining by remember(card.id, card.remainingSeconds) { mutableIntStateOf(card.remainingSeconds) }
    LaunchedEffect(card.id, card.remainingSeconds) {
        remaining = card.remainingSeconds
        while (remaining > 0 && card.status == "pending") {
            delay(1000)
            remaining -= 1
        }
    }
    val actionable = card.status == "pending" && remaining > 0
    Surface(
        color = Color.White,
        shape = RoundedCornerShape(16.dp),
        border = BorderStroke(1.dp, Color(0xFFCDEEDA)),
        shadowElevation = 2.dp,
        modifier = Modifier.fillMaxWidth()
    ) {
        Column(Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                WwPill("蹲到了", WwSuccessSoft, WwSuccess)
                Spacer(Modifier.weight(1f))
                if (actionable) {
                    Text("还剩 ${formatCountdown(remaining)}", fontSize = 13.sp, color = WwWarning, fontWeight = FontWeight.SemiBold)
                }
            }
            Spacer(Modifier.height(8.dp))
            Text(card.title, fontSize = 17.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary, lineHeight = 23.sp)
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.Bottom) {
                val breakdown = card.passengerBreakdown
                if (breakdown != null) {
                    Column(Modifier.weight(1f)) {
                        Row(verticalAlignment = Alignment.Bottom) {
                            Text("¥", fontSize = 15.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                            Text(breakdown.totalPrice.toString(), fontSize = 26.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                        }
                        Text(
                            "整单估算（${breakdown.travelers} 位乘客，占座 ${breakdown.seats}）",
                            fontSize = 12.sp,
                            color = WwTextMuted
                        )
                    }
                } else {
                    Row(Modifier.weight(1f), verticalAlignment = Alignment.Bottom) {
                        Text("¥", fontSize = 15.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                        Text(card.price.toString(), fontSize = 26.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                        Text(" /张 × ${card.quantity} 张，共 ¥${card.totalPrice}", fontSize = 12.sp, color = WwTextMuted, modifier = Modifier.padding(bottom = 4.dp))
                    }
                }
                WwBadge("官方渠道", "blue")
            }
            val breakdown = card.passengerBreakdown
            if (breakdown != null && breakdown.lines.isNotEmpty()) {
                Spacer(Modifier.height(5.dp))
                CardFeeLine(
                    tag = "乘客票价估算",
                    text = breakdown.lines.joinToString(" + ") { "${it.count} ${it.label} ¥${it.subtotal}" } +
                        "（儿童免机建、婴儿免机建燃油；最终以飞猪官方页面为准）"
                )
            } else if (card.ticketPrice != null) {
                Spacer(Modifier.height(5.dp))
                val feeText = buildString {
                    append("票面价 ¥${card.ticketPrice} + 机场建设费 ¥${card.airportFee ?: 0} + 燃油附加费 ¥${card.fuelSurcharge ?: 0}/人")
                    if ((card.tax ?: 0) > 0) append(" + 境外税费估算 ¥${card.tax}/人")
                }
                CardFeeLine(
                    tag = fareSourceLabel(card.fareSource).ifEmpty { "含税估算价" },
                    text = "$feeText（${fareSourceHint(card.fareSource)}）"
                )
            }
            if (card.sourceNote.isNotEmpty()) {
                Spacer(Modifier.height(4.dp))
                Text(
                    "${card.sourceNote} · ${card.orderTarget}",
                    fontSize = 12.sp,
                    color = WwTextMuted
                )
            }
            if (card.weather.isNotEmpty()) {
                Spacer(Modifier.height(4.dp))
                Row {
                    Text("当地天气  ", fontSize = 13.sp, color = WwTextMuted)
                    Text(card.weather, fontSize = 13.sp, color = WwTextSecondary)
                }
            }
            val policy = card.farePolicy
            if (policy != null) {
                Spacer(Modifier.height(8.dp))
                WwBlock(title = "退改签估算（${policy.optStringOrEmpty("tier_label")}）") {
                    val refund = policy.optJSONObject("refund")
                    val change = policy.optJSONObject("change")
                    val refundText = if (refund != null && refund.optBoolean("allowed", false)) {
                        val rate = Math.round(refund.optDouble("rate", 0.0) * 100)
                        "退票：扣 $rate% 约 ¥${refund.optInt("fee")}，预计退回 ¥${refund.optInt("refund_amount")}"
                    } else "退票：不可退"
                    val changeText = if (change != null && change.optBoolean("allowed", false)) {
                        val rate = Math.round(change.optDouble("rate", 0.0) * 100)
                        if (change.optBoolean("fare_diff_estimated", false)) {
                            "改签：手续费 $rate% 约 ¥${change.optInt("fee")}，差价 ¥${change.optInt("fare_diff")}，合计约 ¥${change.optInt("total_cost")}"
                        } else {
                            "改签：手续费 $rate% 约 ¥${change.optInt("fee")}，票价差价按新票价另计"
                        }
                    } else "改签：不可改签"
                    Text("· $refundText", fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp)
                    Text("· $changeText", fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp)
                    Text("· 按票价档位与时间阶梯估算，最终以航司/飞猪官方退改规则为准", fontSize = 12.5.sp, color = WwTextMuted, lineHeight = 18.sp)
                }
            }
            if (card.comparisons.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                WwBlock(title = "同航线比价" + if (card.ticketPrice != null) "（含税估算）" else "") {
                    card.comparisons.forEach { c ->
                        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(vertical = 2.dp)) {
                            Column(Modifier.weight(1f)) {
                                Text(
                                    c.flightNo + if (c.airline.isNotEmpty()) " ${c.airline}" else "",
                                    fontSize = 12.5.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    color = WwTextPrimary
                                )
                                val timeText = c.departTime + (if (c.arrTime.isNotEmpty()) "-${c.arrTime}" else "") +
                                    (if (c.stops > 0) " · ${c.stops}次经停/中转" else if (c.journeyType.isNotEmpty() && c.journeyType != "直达") " · ${c.journeyType}" else "")
                                Text(timeText, fontSize = 12.sp, color = WwTextMuted)
                            }
                            Text("¥${c.price}", fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                            Spacer(Modifier.width(8.dp))
                            Text(
                                when {
                                    c.diff > 0 -> "贵 ¥${c.diff}"
                                    c.diff < 0 -> "便宜 ¥${-c.diff}"
                                    else -> "同价"
                                },
                                fontSize = 12.sp,
                                color = if (c.diff > 0) WwDanger else if (c.diff < 0) WwSuccess else WwTextMuted,
                                modifier = Modifier.widthIn(min = 44.dp),
                                textAlign = TextAlign.End
                            )
                        }
                    }
                }
            }
            if (card.reasons.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                WwBlock(title = "为什么提醒你") {
                    card.reasons.forEach { r -> Text("· $r", fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp) }
                }
            }
            if (card.alternatives.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                WwBlock(title = "其他选择") {
                    card.alternatives.forEach { a -> Text("· $a", fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp) }
                }
            }
            PurchaseAdviceBlock(card)
            if (actionable) {
                Spacer(Modifier.height(12.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    WwButton("不要了", onClick = { rejectCard(card) }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST)
                    WwButton("同意购买，去飞猪下单 →", onClick = { confirmCard(card) }, modifier = Modifier.weight(1.6f), kind = WwButtonKind.GREEN)
                }
            } else {
                Spacer(Modifier.height(10.dp))
                Text(
                    if (card.status == "pending") "确认已超时，这张已经失效了" else "这张已经失效了",
                    fontSize = 13.sp,
                    color = WwTextMuted,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.fillMaxWidth()
                )
            }
        }
    }
}

@Composable
private fun CardFeeLine(tag: String, text: String) {
    Row(verticalAlignment = Alignment.Top) {
        Surface(color = WwSuccessSoft, shape = RoundedCornerShape(6.dp)) {
            Text(
                tag,
                fontSize = 11.sp,
                fontWeight = FontWeight.SemiBold,
                color = WwSuccess,
                modifier = Modifier.padding(horizontal = 6.dp, vertical = 1.dp)
            )
        }
        Spacer(Modifier.width(6.dp))
        Text(text, fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp, modifier = Modifier.weight(1f))
    }
}

private fun fareSourceLabel(source: String): String = when (source) {
    "official_page" -> "官方下单页实测"
    "provider_final" -> "数据源结算价"
    "ai_estimate" -> "AI 模拟核价"
    "local_rule" -> "本地规则估算"
    else -> ""
}

private fun fareSourceHint(source: String): String = when (source) {
    "official_page" -> "官方页面读取，最终以你付款时页面为准"
    "provider_final" -> "数据源结算价，最终以飞猪官方页面为准"
    "ai_estimate" -> "AI 结合页面观察/规则估算，最终以飞猪官方页面为准"
    else -> "含税估算，最终以飞猪官方页面为准"
}

@Composable
private fun MainActivity.PayCard(order: OrderItem) {
    val pay = order.payment ?: return
    val legLabel = paymentLegLabel(order)
    val analyzing = proofAnalyzingId == order.id
    val proof = proofAnalysis[order.id]
    WwCard(border = Color(0xFFF3D9A4), padding = 16.dp) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            WwPill("已帮你锁价", WwWarningSoft, WwWarning)
            Spacer(Modifier.weight(1f))
            Text("¥${pay.total}", fontSize = 24.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
            Text("（${pay.quantity} 张）", fontSize = 12.5.sp, color = WwTextMuted)
        }
        Spacer(Modifier.height(5.dp))
        Text(
            buildString {
                append("${order.target} · 请到飞猪官方页面完成下单并付款（在官方页面提交订单后平台通常会短暂保留座位/价格，以页面为准；AI 不会替你付钱）")
                if (legLabel.isNotEmpty()) append(" · $legLabel")
                if (pay.deadlineLocal.isNotEmpty()) append(" · 请在 ${pay.deadlineLocal} 前完成付款，超时自动释放回蹲守")
            },
            fontSize = 13.sp,
            color = WwTextSecondary,
            lineHeight = 19.sp
        )
        if (pay.monitorNotice.isNotEmpty()) {
            Spacer(Modifier.height(5.dp))
            Text("价格/余票提示：${pay.monitorNotice}", fontSize = 12.5.sp, color = WwWarning, lineHeight = 18.sp)
        }
        Spacer(Modifier.height(10.dp))
        WwButton(
            "去飞猪官方付款 →",
            onClick = { openUrl(pay.url) },
            modifier = Modifier.fillMaxWidth(),
            kind = WwButtonKind.GREEN
        )
        Spacer(Modifier.height(8.dp))
        Surface(
            color = WwBackgroundSoft,
            shape = RoundedCornerShape(10.dp),
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(10.dp))
                .clickable(enabled = !analyzing) { launchImagePicker?.invoke("proof:${order.id}") }
        ) {
            Text(
                if (analyzing) "AI 正在核验付款截图…" else "📷 上传付款截图，AI 帮你核对并回填（可选）",
                fontSize = 12.5.sp,
                color = WwTextSecondary,
                textAlign = TextAlign.Center,
                modifier = Modifier.padding(vertical = 9.dp)
            )
        }
        if (proof != null) {
            val ok = proof.optBoolean("verified", false)
            Spacer(Modifier.height(5.dp))
            Text(
                proofAnalysisSummary(proof),
                fontSize = 12.sp,
                color = if (ok) WwSuccess else WwWarning,
                lineHeight = 17.sp
            )
        }
        Spacer(Modifier.height(8.dp))
        OutlinedTextField(
            value = payOrderNos[order.id] ?: "",
            onValueChange = { payOrderNos[order.id] = it },
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
            placeholder = { Text("付款后回填飞猪订单号（可选，6–32 位字母/数字/短横线，写入可核验支付回执）", fontSize = 12.sp, color = WwTextMuted) },
            shape = RoundedCornerShape(10.dp),
            textStyle = androidx.compose.ui.text.TextStyle(fontSize = 13.sp)
        )
        Spacer(Modifier.height(6.dp))
        OutlinedTextField(
            value = payAmounts[order.id] ?: "",
            onValueChange = { payAmounts[order.id] = it },
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
            placeholder = { Text("回填实付金额（可选，应与锁定金额 ¥${pay.total} 一致，用于一致性核对）", fontSize = 12.sp, color = WwTextMuted) },
            shape = RoundedCornerShape(10.dp),
            textStyle = androidx.compose.ui.text.TextStyle(fontSize = 13.sp)
        )
        Spacer(Modifier.height(8.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            WwButton("没付，继续盯", onClick = { abandonPay(order) }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, small = true)
            WwButton("我已经付好了", onClick = { confirmPay(order) }, modifier = Modifier.weight(1f), small = true)
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun MainActivity.OrderCard(order: OrderItem, finished: Boolean) {
    val isFlight = order.category == "flight"
    val cond = order.rawConditions
    val canRefresh = isFlight && order.status == "watching" && cond.optStringOrEmpty("live_only") == "true"
    val canShare = order.status in ACTIVE_ORDER_STATUSES
    val canFareProbe = isFlight && order.status in setOf("watching", "triggered", "awaiting_payment", "executed")
    val canEdit = order.status in setOf("draft", "watching")
    val canCancel = order.status in setOf("draft", "watching", "triggered", "awaiting_payment")
    val receipts = receiptsByOrder[order.id]
    val receiptsExpanded = expandedReceiptOrderId == order.id
    val trendExpanded = expandedTrendOrderId == order.id
    val reminder = remindersByOrder[order.id]
    val reminderSummary = if (reminder != null) "${reminder.optInt("done", 0)}/${reminder.optInt("total", 0)}" else ""

    Column {
        Surface(
            color = Color.White,
            shape = RoundedCornerShape(16.dp),
            shadowElevation = 1.dp,
            modifier = Modifier.fillMaxWidth()
        ) {
            Row(Modifier.padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            order.target,
                            fontSize = 15.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = WwTextPrimary.copy(alpha = if (finished) 0.72f else 1f),
                            maxLines = 1,
                            modifier = Modifier.weight(1f, fill = false)
                        )
                        if (!finished && order.aiAutonomy == "assist") {
                            Spacer(Modifier.width(4.dp))
                            WwPill("AI 代办可逆小事", WwPrimarySoft, WwPrimary)
                        }
                    }
                    Spacer(Modifier.height(2.dp))
                    Text(orderMeta(order), fontSize = 12.5.sp, color = WwTextMuted, lineHeight = 17.sp)
                    if (order.legProgressText.isNotEmpty()) {
                        Text(order.legProgressText, fontSize = 12.5.sp, color = WwTextMuted, lineHeight = 17.sp)
                    }
                }
                Spacer(Modifier.width(8.dp))
                WwStatusBadge(order.status)
            }
        }
        FlowRow(
            modifier = Modifier.fillMaxWidth().padding(start = 14.dp, end = 14.dp, top = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(16.dp),
            verticalArrangement = Arrangement.spacedBy(2.dp)
        ) {
            WwLinkButton(
                if (receiptsExpanded) "收起记录" else "看记录" + if (!receipts.isNullOrEmpty()) "（${receipts.size}）" else "",
                onClick = { toggleReceipts(order) }
            )
            if (!finished) {
                if (canRefresh) {
                    WwLinkButton(
                        if (refreshingOrderId == order.id) "真实查价中…" else "立即查真实价",
                        onClick = { refreshRealPrice(order) },
                        enabled = refreshingOrderId == null
                    )
                }
                if (canFareProbe) WwLinkButton("AI 模拟下单核价", onClick = { openFareProbe(order) })
                if (isFlight) WwLinkButton("AI 策略师", onClick = { openStrategy(order) })
                if (canEdit) WwLinkButton(if (order.aiAutonomy == "assist") "AI 代办：开" else "AI 代办：关", onClick = { toggleAutonomy(order) })
                if (isFlight) WwLinkButton("Pareto 备选", onClick = { openAlternatives(order) })
                if (isFlight) WwLinkButton("等待体检", onClick = { openInsight(order) })
                if (isFlight) WwLinkButton("未命中诊断", onClick = { openDiagnostics(order) })
                if (isFlight) WwLinkButton("AI 时机预测", onClick = { openForecast(order) })
                if (isFlight) WwLinkButton("AI 行程规划", onClick = { openTripPlan(order) })
                if (isFlight) WwLinkButton("实时情报", onClick = { openIntel(order) })
                if (canShare) WwLinkButton("搭子共享", onClick = { openOrderShare(order) })
                if (isFlight) {
                    WwLinkButton(
                        if (trendExpanded) "收起走势" else "看价格走势",
                        onClick = { toggleTrend(order) }
                    )
                }
                if (canEdit) WwLinkButton("改一下", onClick = { openEditSheet(order) })
                if (canCancel) WwLinkButton("取消", onClick = { cancelOrder(order) }, danger = true)
            } else {
                if (order.hasBookedLegs && isFlight) {
                    WwLinkButton(
                        "提醒助手" + if (reminderSummary.isNotEmpty()) " $reminderSummary" else "",
                        onClick = { openReminders(order) }
                    )
                }
                if (canFareProbe) WwLinkButton("AI 模拟下单核价", onClick = { openFareProbe(order) })
                if (isFlight) WwLinkButton("AI 时机预测", onClick = { openForecast(order) })
                if (isFlight) WwLinkButton("Pareto 备选", onClick = { openAlternatives(order) })
                if (isFlight) WwLinkButton("AI 行程规划", onClick = { openTripPlan(order) })
                if (isFlight) WwLinkButton("实时情报", onClick = { openIntel(order) })
                if (order.hasBookedLegs) WwLinkButton("加日历", onClick = { addToCalendar(order) })
                if (isFlight) {
                    WwLinkButton(
                        if (trendExpanded) "收起走势" else "看价格走势",
                        onClick = { toggleTrend(order) }
                    )
                }
            }
        }
        if (trendExpanded) {
            Spacer(Modifier.height(6.dp))
            Surface(color = Color.White, shape = RoundedCornerShape(12.dp), shadowElevation = 1.dp, modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp)) {
                Box(Modifier.padding(horizontal = 12.dp, vertical = 10.dp)) {
                    val trend = trendsByOrder[order.id]
                    if (loadingTrendId == order.id && trend == null) {
                        Text("正在加载走势…", fontSize = 12.5.sp, color = WwTextMuted, modifier = Modifier.fillMaxWidth(), textAlign = TextAlign.Center)
                    } else {
                        PriceTrendChart(trend)
                    }
                }
            }
        }
        if (receiptsExpanded) {
            Spacer(Modifier.height(6.dp))
            Surface(color = Color.White, shape = RoundedCornerShape(12.dp), shadowElevation = 1.dp, modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp)) {
                Column(Modifier.padding(horizontal = 12.dp, vertical = 6.dp)) {
                    val audit = auditByOrder[order.id]
                    if (audit != null) {
                        val valid = audit.optBoolean("valid", false)
                        Surface(
                            color = if (valid) WwSuccessSoft else androidx.compose.ui.graphics.Color(0xFFFDECEC),
                            shape = RoundedCornerShape(8.dp),
                            modifier = Modifier.fillMaxWidth().padding(top = 6.dp)
                        ) {
                            Text(
                                if (valid) "审计链完整 ✓ · 已核验 ${audit.optInt("checked_count")} 条回执"
                                else "审计链异常 ⚠ · 第 #${audit.optInt("broken_at")} 条回执校验失败",
                                fontSize = 12.sp,
                                color = if (valid) WwSuccess else WwDanger,
                                lineHeight = 17.sp,
                                modifier = Modifier.padding(horizontal = 9.dp, vertical = 6.dp)
                            )
                        }
                    }
                    if (loadingReceiptsId == order.id && receipts.isNullOrEmpty()) {
                        Text("正在加载记录…", fontSize = 12.5.sp, color = WwTextMuted, modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp), textAlign = TextAlign.Center)
                    } else if (receipts.isNullOrEmpty()) {
                        Text("还没有记录", fontSize = 12.5.sp, color = WwTextMuted, modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp), textAlign = TextAlign.Center)
                    } else {
                        receipts.forEachIndexed { index, r ->
                            Row(
                                Modifier.fillMaxWidth().padding(vertical = 8.dp),
                                verticalAlignment = Alignment.Top
                            ) {
                                WwStatusBadge(r.optString("action", ""))
                                Spacer(Modifier.width(8.dp))
                                Text(
                                    receiptSummary(r),
                                    fontSize = 12.5.sp,
                                    color = WwTextSecondary,
                                    lineHeight = 18.sp,
                                    modifier = Modifier.weight(1f)
                                )
                                Spacer(Modifier.width(6.dp))
                                Text(r.optString("created_at_local", ""), fontSize = 11.5.sp, color = WwTextMuted)
                            }
                            if (index < receipts.size - 1) {
                                Box(Modifier.fillMaxWidth().height(1.dp).background(WwBorder))
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun PriceTrendChart(trend: JSONObject?) {
    val points = ArrayList<Pair<String, Int>>()
    val arr = trend?.optJSONArray("points")
    if (arr != null) {
        for (i in 0 until arr.length()) {
            val p = arr.optJSONObject(i) ?: continue
            val price = p.optIntOrNull("min_price") ?: continue
            points.add(p.optStringOrEmpty("checked_at_local") to price)
        }
    }
    Column {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.Bottom) {
            Text(
                "近 ${trend?.optInt("days", 7) ?: 7} 天含税估算价走势",
                fontSize = 12.5.sp,
                fontWeight = FontWeight.SemiBold,
                color = WwTextSecondary,
                modifier = Modifier.weight(1f)
            )
            val low = trend?.optIntOrNull("low")
            val latest = trend?.optIntOrNull("latest")
            if (low != null && latest != null) {
                Text("最低 ¥$low · 最近 ¥$latest", fontSize = 12.sp, color = WwTextMuted)
            }
        }
        if (points.isEmpty()) {
            Text(
                "还没有价格记录：真实巡检每轮会记一次同航线最低含税估算价",
                fontSize = 12.5.sp,
                color = WwTextMuted,
                textAlign = TextAlign.Center,
                modifier = Modifier.fillMaxWidth().padding(vertical = 12.dp)
            )
        } else {
            val prices = points.map { it.second }
            val min = prices.minOrNull() ?: 0
            val max = prices.maxOrNull() ?: 0
            Canvas(Modifier.fillMaxWidth().height(76.dp)) {
                val padX = 10.dp.toPx()
                val padY = 12.dp.toPx()
                val span = maxOf(1, max - min).toFloat()
                val step = if (points.size > 1) (size.width - padX * 2) / (points.size - 1) else 0f
                val coords = points.mapIndexed { i, p ->
                    val x = if (points.size > 1) padX + i * step else size.width / 2f
                    val y = if (max == min) size.height / 2f else padY + ((max - p.second) / span) * (size.height - padY * 2)
                    Offset(x, y)
                }
                for (i in 1 until coords.size) {
                    drawLine(
                        color = WwPrimary,
                        start = coords[i - 1],
                        end = coords[i],
                        strokeWidth = 2.dp.toPx()
                    )
                }
                coords.forEach { drawCircle(color = WwPrimary, radius = 3.dp.toPx(), center = it) }
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text("${points.first().first} · ¥${points.first().second}", fontSize = 11.sp, color = WwTextMuted)
                Text("${points.last().first} · ¥${points.last().second}", fontSize = 11.sp, color = WwTextMuted)
            }
        }
    }
}

@Composable
private fun HistoryCard(card: CardItem) {
    Surface(color = Color.White, shape = RoundedCornerShape(12.dp), shadowElevation = 1.dp, modifier = Modifier.fillMaxWidth()) {
        Row(Modifier.padding(horizontal = 13.dp, vertical = 11.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(card.title, fontSize = 13.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary, maxLines = 1)
                Text(
                    "¥${card.price} × ${card.quantity} 张" + (if (card.ticketPrice != null) "（含税估算）" else "") + " · ${card.createdAtLocal}",
                    fontSize = 12.sp,
                    color = WwTextMuted
                )
            }
            WwStatusBadge(card.status)
        }
    }
}
