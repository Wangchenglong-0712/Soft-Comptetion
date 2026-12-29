package com.wingwatch.app

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.wingwatch.app.ui.WwBackgroundSoft
import com.wingwatch.app.ui.WwBorder
import com.wingwatch.app.ui.WwDanger
import com.wingwatch.app.ui.WwPageBg
import com.wingwatch.app.ui.WwPrimary
import com.wingwatch.app.ui.WwPrimaryDark
import com.wingwatch.app.ui.WwPrimarySoft
import com.wingwatch.app.ui.WwTextMuted
import com.wingwatch.app.ui.WwTextPrimary
import com.wingwatch.app.ui.WwTextSecondary
import com.wingwatch.app.ui.WwWarning
import org.json.JSONObject

@Composable
private fun FormLead(text: String) {
    Text(text, fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp, modifier = Modifier.padding(bottom = 8.dp))
}

@Composable
private fun FormBlock(title: String, content: @Composable ColumnScope.() -> Unit) {
    Surface(
        color = Color(0xFFFAFBFC),
        shape = RoundedCornerShape(12.dp),
        border = BorderStroke(1.dp, WwBorder),
        modifier = Modifier.fillMaxWidth().padding(bottom = 10.dp)
    ) {
        Column(Modifier.padding(11.dp)) {
            Text(title, fontSize = 13.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
            Spacer(Modifier.height(8.dp))
            content()
        }
    }
}

@Composable
private fun FormHint(text: String) {
    Text(text, fontSize = 11.5.sp, color = WwTextMuted, lineHeight = 16.sp, modifier = Modifier.padding(top = 4.dp))
}

@Composable
private fun QuickBudgetChips(selected: String, onSelect: (String) -> Unit) {
    Row(
        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 5.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        listOf(600, 800, 1000, 1500).forEach { b ->
            val active = selected.trim() == b.toString()
            Surface(
                color = if (active) WwPrimarySoft else WwBackgroundSoft,
                shape = RoundedCornerShape(50),
                border = BorderStroke(1.dp, if (active) WwPrimary else Color.Transparent),
                modifier = Modifier.clip(RoundedCornerShape(50)).clickable { onSelect(b.toString()) }
            ) {
                Text(
                    "¥$b",
                    fontSize = 11.5.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = if (active) WwPrimaryDark else WwTextSecondary,
                    modifier = Modifier.padding(horizontal = 9.dp, vertical = 3.dp)
                )
            }
        }
    }
}

@Composable
internal fun MainActivity.CreateOrderSheet() {
    val f = createForm
    val s = createForm
    val mix = safePassengerMix(f.adults, f.children, f.infants)
    val service = serviceStatus
    val liveReady = service != null &&
        service.optBoolean("real_flight_enabled", false) &&
        service.optBoolean("real_flight_poller_ready", false)

    WwSheet(
        title = "新建蹲守 · 自己选条件",
        onClose = { closeCreateSheet() },
        maxHeightFraction = 0.93f
    ) {
        FormLead("只盯真实飞猪机票价格：可以自己逐项选条件，也可以让 AI 先帮你填好草稿；最终条件必须由你确认后才会提交。")

        val liveText = when {
            service == null -> "正在确认真实价格源状态…"
            liveReady -> buildString {
                append("✓ 真实飞猪价格源已启用 · 每 ${Math.round(service.optInt("interval_seconds", 1800) / 60.0)} 分钟自动巡检")
                when (service.optString("source_state", "")) {
                    "open" -> append("（数据源熔断中，稍后自动重试）")
                    "half_open" -> append("（数据源试探恢复中）")
                }
            }
            else -> "⚠ 真实价格源未启用：请联系管理员确认已开通真实机票数据源并重启服务；未启用时不会产生真实提醒，也不会生成模拟委托。"
        }
        Surface(
            color = if (service != null && !liveReady) Color(0xFFFFF4E5) else WwPrimarySoft,
            shape = RoundedCornerShape(10.dp),
            modifier = Modifier.fillMaxWidth().padding(bottom = 10.dp)
        ) {
            Text(
                liveText,
                fontSize = 12.sp,
                color = if (service != null && !liveReady) WwWarning else WwPrimaryDark,
                lineHeight = 17.sp,
                modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp)
            )
        }

        Surface(
            color = Color(0xFFFFFBF2),
            shape = RoundedCornerShape(12.dp),
            border = BorderStroke(1.dp, Color(0xFFF3E2BE)),
            modifier = Modifier.fillMaxWidth().padding(bottom = 10.dp)
        ) {
            Column(Modifier.padding(11.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("✨ AI 帮填", fontSize = 13.5.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                    Spacer(Modifier.width(8.dp))
                    Text(
                        if (service?.optBoolean("ai_cloud_available", false) == true) {
                            "云端大模型" +
                                (if (service.optBoolean("ai_vision_available", false)) " + 多模态" else "") +
                                (if (service.optBoolean("weather_available", false)) " + 高德天气" else "") +
                                "已启用 · 失败自动降级本地端侧模型"
                        } else {
                            "云端未配置 · 使用本地端侧模型（离线可用）" +
                                (if (service?.optBoolean("weather_available", false) == true) " · 高德天气已启用" else "")
                        },
                        fontSize = 11.sp,
                        color = WwTextMuted,
                        lineHeight = 15.sp
                    )
                }
                Spacer(Modifier.height(6.dp))
                WwField(
                    label = "",
                    value = aiDraftText,
                    onValueChange = { if (it.length <= 500) aiDraftText = it },
                    placeholder = "一句话，例如：明天福州飞成都，预算 800 两张，晚班直飞",
                    singleLine = false,
                    minLines = 2
                )
                Spacer(Modifier.height(7.dp))
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    WwButton("📷 截图/图片", onClick = { launchImagePicker?.invoke("draft") }, kind = WwButtonKind.GHOST, small = true)
                    if (aiDraftImageName.isNotEmpty()) {
                        Text(aiDraftImageName, fontSize = 11.5.sp, color = WwTextSecondary)
                        WwLinkButton("移除", onClick = {
                            aiDraftImageBase64 = ""
                            aiDraftImageName = ""
                        }, color = WwDanger, fontSize = 11.5.sp)
                    }
                    WwButton(
                        if (aiDraftBusy) "AI 思考中…" else "AI 帮填表单",
                        onClick = { runAiDraft() },
                        enabled = !aiDraftBusy,
                        small = true
                    )
                    WwButton("按 AI 记忆预填", onClick = { applyPreferenceDefaultsToCreateForm() }, kind = WwButtonKind.GHOST, small = true)
                    WwButton("🎤 语音输入", onClick = { startSpeechInput("draft") }, kind = WwButtonKind.GHOST, small = true)
                }
                if (aiDraftError.isNotEmpty()) {
                    Text(aiDraftError, color = WwDanger, fontSize = 12.sp, modifier = Modifier.padding(top = 5.dp))
                }
                val draft = aiDraftResult
                if (draft != null) {
                    Spacer(Modifier.height(7.dp))
                    Surface(color = Color.White, shape = RoundedCornerShape(9.dp), border = BorderStroke(1.dp, WwBorder)) {
                        Column(Modifier.padding(9.dp)) {
                            val source = draft.optString("source", "")
                            Text(
                                "${SOURCE_LABELS[source] ?: source} · ${draft.optStringOrEmpty("reply")}",
                                fontSize = 12.sp,
                                color = WwTextPrimary,
                                lineHeight = 17.sp
                            )
                            val applied = draft.optJSONArray("preference_applied")
                            if (applied != null && applied.length() > 0) {
                                val labels = ArrayList<String>()
                                for (i in 0 until applied.length()) {
                                    val p = applied.optJSONObject(i) ?: continue
                                    p.optString("label", "").takeIf { it.isNotEmpty() }?.let { labels.add(it) }
                                }
                                if (labels.isNotEmpty()) {
                                    Text("AI 记忆补全：${labels.joinToString("、")}", fontSize = 11.5.sp, color = WwTextMuted)
                                }
                            }
                            val follow = draft.stringList("follow_up_questions")
                            if (follow.isNotEmpty()) {
                                Text("待确认：${follow.joinToString("；")}", fontSize = 11.5.sp, color = WwWarning)
                            }
                            val imageNote = draft.optStringOrEmpty("image_note")
                            if (imageNote.isNotEmpty()) Text(imageNote, fontSize = 11.5.sp, color = WwWarning)
                            val disclaimer = draft.optStringOrEmpty("disclaimer")
                            if (disclaimer.isNotEmpty()) Text(disclaimer, fontSize = 11.sp, color = WwTextMuted, lineHeight = 15.sp)
                        }
                    }
                }
            }
        }

        FormBlock("行程") {
            WwSegmented(
                options = listOf("oneway" to "单程", "roundtrip" to "往返", "multicity" to "多程/缺口程"),
                value = f.tripType,
                onValueChange = { createForm = createForm.copy(tripType = it) }
            )
            Spacer(Modifier.height(8.dp))
            if (f.tripType != "multicity") {
                Row(verticalAlignment = Alignment.Bottom) {
                    WwField(
                        "出发地",
                        f.origin,
                        { createForm = createForm.copy(origin = it.take(20)) },
                        modifier = Modifier.weight(1f),
                        placeholder = "选择或输入城市"
                    )
                    Spacer(Modifier.width(4.dp))
                    OutlinedButton(
                        onClick = { createForm = createForm.copy(origin = createForm.destination, destination = createForm.origin) },
                        modifier = Modifier.padding(bottom = 1.dp).height(50.dp).width(42.dp),
                        shape = RoundedCornerShape(10.dp),
                        contentPadding = androidx.compose.foundation.layout.PaddingValues(0.dp),
                        border = BorderStroke(1.dp, WwBorder)
                    ) { Text("⇄", fontSize = 15.sp, color = WwTextSecondary) }
                    Spacer(Modifier.width(4.dp))
                    WwField(
                        "目的地",
                        f.destination,
                        { createForm = createForm.copy(destination = it.take(20)) },
                        modifier = Modifier.weight(1f),
                        placeholder = "选择或输入城市"
                    )
                }
            } else {
                f.legs.forEachIndexed { idx, leg ->
                    Surface(color = Color.White, shape = RoundedCornerShape(10.dp), border = BorderStroke(1.dp, WwBorder), modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp)) {
                        Column(Modifier.padding(8.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text("第${idx + 1}程", fontSize = 12.5.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary, modifier = Modifier.weight(1f))
                                if (f.legs.size > 2) {
                                    WwLinkButton("移除", onClick = {
                                        createForm = createForm.copy(legs = createForm.legs.filterIndexed { i, _ -> i != idx })
                                    }, danger = true, fontSize = 12.sp)
                                }
                            }
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                WwField("出发地", leg.origin, { v ->
                                    createForm = createForm.copy(legs = createForm.legs.mapIndexed { i, l -> if (i == idx) l.copy(origin = v.take(20)) else l })
                                }, modifier = Modifier.weight(1f), placeholder = "城市")
                                WwField("目的地", leg.destination, { v ->
                                    createForm = createForm.copy(legs = createForm.legs.mapIndexed { i, l -> if (i == idx) l.copy(destination = v.take(20)) else l })
                                }, modifier = Modifier.weight(1f), placeholder = "城市")
                            }
                            Spacer(Modifier.height(6.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                WwDateField("日期", leg.date, { v ->
                                    createForm = createForm.copy(legs = createForm.legs.mapIndexed { i, l -> if (i == idx) l.copy(date = v) else l })
                                }, modifier = Modifier.weight(1.2f))
                                WwField("单张预算（可选）", leg.budget, { v ->
                                    createForm = createForm.copy(legs = createForm.legs.mapIndexed { i, l -> if (i == idx) l.copy(budget = v.filter { ch -> ch.isDigit() }) else l })
                                }, modifier = Modifier.weight(1f), placeholder = "留空=默认", keyboardType = KeyboardType.Number)
                            }
                            Spacer(Modifier.height(6.dp))
                            WwField("本程张数（可选）", leg.quantity, { v ->
                                createForm = createForm.copy(legs = createForm.legs.mapIndexed { i, l -> if (i == idx) l.copy(quantity = v.filter { ch -> ch.isDigit() }) else l })
                            }, modifier = Modifier.fillMaxWidth(), placeholder = "留空=默认数量", keyboardType = KeyboardType.Number)
                        }
                    }
                }
                if (f.legs.size < 4) {
                    WwButton("＋ 添加一程（最多 4 程）", onClick = {
                        val last = createForm.legs.lastOrNull()?.date ?: todayIso()
                        createForm = createForm.copy(legs = createForm.legs + CreateLeg(date = addDaysIso(last, 2)))
                    }, kind = WwButtonKind.GHOST, small = true)
                }
                FormHint("缺口程示例：第1程 福州→成都，第2程 西安→福州（不走回头路）。每程可单独设置预算/张数。")
            }
        }

        if (f.tripType != "multicity") {
            FormBlock("日期") {
                when {
                    f.tripType == "roundtrip" -> {
                        WwCheckRow(
                            checked = f.roundtripWindow,
                            onCheckedChange = { createForm = createForm.copy(roundtripWindow = it) },
                            text = "去程/回程都支持灵活日期窗口（各自最长 14 天，哪天便宜哪天走）"
                        )
                        if (f.roundtripWindow) {
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                WwDateField("去程最早", f.dateStart, { createForm = createForm.copy(dateStart = it) }, modifier = Modifier.weight(1f))
                                WwDateField("去程最晚", f.dateEnd, { createForm = createForm.copy(dateEnd = it) }, modifier = Modifier.weight(1f))
                            }
                            Spacer(Modifier.height(6.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                WwDateField("回程最早", f.backDateStart, { createForm = createForm.copy(backDateStart = it) }, modifier = Modifier.weight(1f))
                                WwDateField("回程最晚", f.backDateEnd, { createForm = createForm.copy(backDateEnd = it) }, modifier = Modifier.weight(1f))
                            }
                        } else {
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                WwDateField("去程日期", f.date, { createForm = createForm.copy(date = it) }, modifier = Modifier.weight(1f))
                                WwDateField("回程日期", f.backDate, { createForm = createForm.copy(backDate = it) }, modifier = Modifier.weight(1f))
                            }
                        }
                    }
                    else -> {
                        WwSegmented(
                            options = listOf("single" to "指定日期", "window" to "灵活日期 · 哪天便宜哪天走"),
                            value = f.dateMode,
                            onValueChange = { createForm = createForm.copy(dateMode = it) }
                        )
                        Spacer(Modifier.height(8.dp))
                        if (f.dateMode == "single") {
                            WwDateField("出发日期", f.date, { createForm = createForm.copy(date = it) }, modifier = Modifier.fillMaxWidth())
                        } else {
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                WwDateField("最早出发", f.dateStart, { createForm = createForm.copy(dateStart = it) }, modifier = Modifier.weight(1f))
                                WwDateField("最晚出发", f.dateEnd, { createForm = createForm.copy(dateEnd = it) }, modifier = Modifier.weight(1f))
                            }
                            FormHint("窗口最长 14 天，系统会逐日查询并挑最便宜的一天。")
                        }
                    }
                }
            }
        }

        FormBlock("乘客构成与预算") {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                WwField("成人（≥1）", f.adults, { createForm = createForm.copy(adults = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), keyboardType = KeyboardType.Number)
                WwField("儿童（2–12 岁）", f.children, { createForm = createForm.copy(children = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), keyboardType = KeyboardType.Number)
                WwField("婴儿（<2 岁）", f.infants, { createForm = createForm.copy(infants = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), keyboardType = KeyboardType.Number)
            }
            if (mix.active) {
                FormHint("共 ${mix.adults} 成人 + ${mix.children} 儿童 + ${mix.infants} 婴儿（占座 ${mix.seats} 人）；预算按整单估算总价比较：成人全价 + 儿童 50% + 婴儿 10%，儿童免机建、婴儿免机建燃油（实际以官方页面为准）。")
            }
            Spacer(Modifier.height(6.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Column(Modifier.weight(1.4f)) {
                    WwField(
                        if (mix.active) "整单总预算上限（元）" else "每张预算上限（元）",
                        f.budget,
                        { createForm = createForm.copy(budget = it.filter { ch -> ch.isDigit() }.take(8)) },
                        placeholder = if (mix.active) "留空 = 整单不限预算" else "留空 = 不限预算",
                        keyboardType = KeyboardType.Number
                    )
                    QuickBudgetChips(f.budget) { createForm = createForm.copy(budget = it) }
                }
                WwField(
                    "需要几张" + if (mix.active) "（自动计算）" else "",
                    if (mix.active) mix.seats.toString() else f.quantity,
                    { createForm = createForm.copy(quantity = it.filter { ch -> ch.isDigit() }.take(2)) },
                    modifier = Modifier.weight(1f),
                    enabled = !mix.active,
                    keyboardType = KeyboardType.Number
                )
            }
            FormHint("预算按含税估算价比较：票面价 + 机场建设费 + 燃油附加费（以飞猪官方页面为准）。")
        }

        FormBlock("偏好（可选，不选 = 不限）") {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                WwSelect("起飞时段", TIME_OPTIONS, f.timePref, { createForm = createForm.copy(timePref = it) }, Modifier.weight(1f))
                WwSelect("舱等", CABIN_OPTIONS, f.cabin, { createForm = createForm.copy(cabin = it) }, Modifier.weight(1f))
            }
            Spacer(Modifier.height(6.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                WwSelect("航司", AIRLINE_SELECT_OPTIONS, f.airline, { createForm = createForm.copy(airline = it) }, Modifier.weight(1f))
                WwField("指定航班号（可选）", f.flightNo, { createForm = createForm.copy(flightNo = it.take(80)) }, modifier = Modifier.weight(1f), placeholder = "如 MU5108，逗号分隔")
            }
            Spacer(Modifier.height(6.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                WwSelect("票价档位（可选）", FARE_TIER_OPTIONS, f.fareTier, { createForm = createForm.copy(fareTier = it) }, Modifier.weight(1f))
                WwField("最晚到达时间（可选）", f.arriveBefore, { createForm = createForm.copy(arriveBefore = it.take(5)) }, modifier = Modifier.weight(1f), placeholder = "HH:MM")
            }
            Spacer(Modifier.height(6.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                WwField("最长总时长（小时）", f.maxDurationHours, { createForm = createForm.copy(maxDurationHours = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), placeholder = "留空 = 不限", keyboardType = KeyboardType.Number)
                WwField("免费托运行李额至少（kg）", f.minBaggageKg, { createForm = createForm.copy(minBaggageKg = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), placeholder = "留空 = 不限", keyboardType = KeyboardType.Number)
            }
            Spacer(Modifier.height(4.dp))
            WwCheckRow(f.refundable, { createForm = createForm.copy(refundable = it) }, "要求可退票")
            WwCheckRow(f.changeable, { createForm = createForm.copy(changeable = it) }, "要求可改签")
            WwCheckRow(f.directOnly, { createForm = createForm.copy(directOnly = it) }, "只看直飞（不接受中转）")
            FormHint("支持成人/儿童/婴儿、港澳台与国际航线（国际/地区航线按跨境税费估算并附带护照/签证/时区提示，实际以官方页面为准）；行李额/退改签按数据源返回字段过滤，源未返回时设置该条件可能不命中。")
        }

        FormBlock("有效至") {
            WwDateField("有效至（到期自动结束）", f.validUntil, { createForm = createForm.copy(validUntil = it) }, modifier = Modifier.fillMaxWidth())
        }

        FormBlock("通知设置（可选，留空沿用全局）") {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                WwField("免打扰开始（0–23 点）", f.quietStart, { createForm = createForm.copy(quietStart = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), placeholder = "如 23", keyboardType = KeyboardType.Number)
                WwField("免打扰结束（0–23 点）", f.quietEnd, { createForm = createForm.copy(quietEnd = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), placeholder = "如 7", keyboardType = KeyboardType.Number)
            }
            WwCheckRow(f.notifyExternal, { createForm = createForm.copy(notifyExternal = it) }, "允许站外提醒（飞书私聊 / 群通知；关闭后仅站内与页面提醒）")
            WwCheckRow(f.priorityHigh, { createForm = createForm.copy(priorityHigh = it) }, "高优先级巡检（更短轮询间隔，适合限时/稀缺票；临近出发会自动加快）")
        }

        FormBlock("AI 分级授权") {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                WwButton(
                    if (f.aiAutonomy == "assist") "✓ 助手代办可逆小事" else "助手代办可逆小事",
                    onClick = { createForm = createForm.copy(aiAutonomy = "assist") },
                    modifier = Modifier.weight(1f),
                    kind = if (f.aiAutonomy == "assist") WwButtonKind.PRIMARY else WwButtonKind.GHOST,
                    small = true
                )
                WwButton(
                    if (f.aiAutonomy == "advise") "✓ 只提醒与建议" else "只提醒与建议",
                    onClick = { createForm = createForm.copy(aiAutonomy = "advise") },
                    modifier = Modifier.weight(1f),
                    kind = if (f.aiAutonomy == "advise") WwButtonKind.PRIMARY else WwButtonKind.GHOST,
                    small = true
                )
            }
            FormHint("默认「助手代办」：AI 会自动生成值守计划、整理价格提醒要点与备选摘要、写策略草稿/搭子消息草稿、付款后按天气补充出行清单项，均可一键撤销；改单、确认决策卡、付款始终必须由你本人操作。")
        }

        Surface(color = WwPrimarySoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp)) {
            Column(Modifier.padding(11.dp)) {
                Text("将按以下条件盯守", fontSize = 12.sp, color = WwTextSecondary)
                Text(buildCreateSummary(s), fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = WwPrimaryDark, lineHeight = 19.sp)
            }
        }
        WwErrorText(createError)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
            WwButton("取消", onClick = { closeCreateSheet() }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, enabled = !submitting)
            WwButton(
                if (submitting) "正在开始…" else "就按这些条件，开始盯",
                onClick = { submitCreateOrder() },
                modifier = Modifier.weight(1.7f),
                enabled = !submitting
            )
        }
    }
}

@Composable
internal fun MainActivity.EditOrderSheet(order: OrderItem) {
    val f = editForm
    val mix = safePassengerMix(f.adults, f.children, f.infants)
    val c = order.rawConditions
    val isMultiLeg = c.optJSONArray("legs")?.length()?.let { it >= 2 } ?: false
    WwSheet(title = "修改「${order.target}」的条件", onClose = { closeEditSheet() }, maxHeightFraction = 0.93f) {
        FormLead("直接调整下面条件，系统只提交你改动的项，不经大模型改写。")
        if (order.category == "flight") {
            val route = c.optStringOrEmpty("route")
            FormHint(
                "航线：$route" +
                    (if (isMultiLeg) "（多程/缺口程行程：日期与各程路线请在取消后重新新建）" else "") +
                    "（如需更换航线或目标，请取消后重新新建）"
            )
            if (!isMultiLeg) {
                FormBlock("日期") {
                    val roundTrip = c.optStringOrEmpty("round_trip") == "1"
                    if (roundTrip) {
                        WwCheckRow(f.roundtripWindow, { editForm = editForm.copy(roundtripWindow = it) }, "去程/回程都支持灵活日期窗口（各自最长 14 天）")
                        if (f.roundtripWindow) {
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                WwDateField("去程最早", f.dateStart, { editForm = editForm.copy(dateStart = it) }, modifier = Modifier.weight(1f))
                                WwDateField("去程最晚", f.dateEnd, { editForm = editForm.copy(dateEnd = it) }, modifier = Modifier.weight(1f))
                            }
                            Spacer(Modifier.height(6.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                WwDateField("回程最早", f.backDateStart, { editForm = editForm.copy(backDateStart = it) }, modifier = Modifier.weight(1f))
                                WwDateField("回程最晚", f.backDateEnd, { editForm = editForm.copy(backDateEnd = it) }, modifier = Modifier.weight(1f))
                            }
                        } else {
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                WwDateField("去程日期", f.date, { editForm = editForm.copy(date = it) }, modifier = Modifier.weight(1f))
                                WwDateField("回程日期", f.backDate, { editForm = editForm.copy(backDate = it) }, modifier = Modifier.weight(1f))
                            }
                        }
                    } else {
                        WwSegmented(
                            options = listOf("single" to "指定日期", "window" to "灵活日期"),
                            value = f.dateMode,
                            onValueChange = { editForm = editForm.copy(dateMode = it) }
                        )
                        Spacer(Modifier.height(8.dp))
                        if (f.dateMode == "single") {
                            WwDateField("出发日期", f.date, { editForm = editForm.copy(date = it) }, modifier = Modifier.fillMaxWidth())
                        } else {
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                WwDateField("最早出发", f.dateStart, { editForm = editForm.copy(dateStart = it) }, modifier = Modifier.weight(1f))
                                WwDateField("最晚出发", f.dateEnd, { editForm = editForm.copy(dateEnd = it) }, modifier = Modifier.weight(1f))
                            }
                        }
                    }
                }
            }
            FormBlock("乘客构成与预算") {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    WwField("成人（≥1）", f.adults, { editForm = editForm.copy(adults = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), keyboardType = KeyboardType.Number)
                    WwField("儿童（2–12 岁）", f.children, { editForm = editForm.copy(children = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), keyboardType = KeyboardType.Number)
                    WwField("婴儿（<2 岁）", f.infants, { editForm = editForm.copy(infants = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), keyboardType = KeyboardType.Number)
                }
                if (mix.active) {
                    FormHint("共 ${mix.adults} 成人 + ${mix.children} 儿童 + ${mix.infants} 婴儿（占座 ${mix.seats} 人）；预算按整单估算总价比较。")
                }
                Spacer(Modifier.height(6.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    WwField(if (mix.active) "整单总预算上限（元）" else "每张预算上限（元）", f.budget, { editForm = editForm.copy(budget = it.filter { ch -> ch.isDigit() }.take(8)) }, modifier = Modifier.weight(1.4f), placeholder = "留空 = 不限预算", keyboardType = KeyboardType.Number, hint = "按含税估算价比较（票面价 + 机场建设费 + 燃油附加费）。")
                    WwField("需要几张" + if (mix.active) "（自动计算）" else "", if (mix.active) mix.seats.toString() else f.quantity, { editForm = editForm.copy(quantity = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), enabled = !mix.active, keyboardType = KeyboardType.Number)
                }
            }
            FormBlock("偏好（不选 = 不限）") {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    WwSelect("起飞时段", TIME_OPTIONS, f.timePref, { editForm = editForm.copy(timePref = it) }, Modifier.weight(1f))
                    WwSelect("舱等", CABIN_OPTIONS, f.cabin, { editForm = editForm.copy(cabin = it) }, Modifier.weight(1f))
                }
                Spacer(Modifier.height(6.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    WwSelect("航司", AIRLINE_SELECT_OPTIONS, f.airline, { editForm = editForm.copy(airline = it) }, Modifier.weight(1f))
                    WwField("指定航班号（可选）", f.flightNo, { editForm = editForm.copy(flightNo = it.take(80)) }, modifier = Modifier.weight(1f), placeholder = "留空 = 不限航班")
                }
                Spacer(Modifier.height(6.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    WwSelect("票价档位（可选）", FARE_TIER_OPTIONS, f.fareTier, { editForm = editForm.copy(fareTier = it) }, Modifier.weight(1f))
                    WwField("最晚到达时间（可选）", f.arriveBefore, { editForm = editForm.copy(arriveBefore = it.take(5)) }, modifier = Modifier.weight(1f), placeholder = "HH:MM")
                }
                Spacer(Modifier.height(6.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    WwField("最长总时长（小时）", f.maxDurationHours, { editForm = editForm.copy(maxDurationHours = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), placeholder = "留空 = 不限", keyboardType = KeyboardType.Number)
                    WwField("免费托运行李额至少（kg）", f.minBaggageKg, { editForm = editForm.copy(minBaggageKg = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), placeholder = "留空 = 不限", keyboardType = KeyboardType.Number)
                }
                WwCheckRow(f.refundable, { editForm = editForm.copy(refundable = it) }, "要求可退票")
                WwCheckRow(f.changeable, { editForm = editForm.copy(changeable = it) }, "要求可改签")
                WwCheckRow(f.directOnly, { editForm = editForm.copy(directOnly = it) }, "只看直飞（不接受中转）")
            }
        } else {
            FormBlock("日期、数量与预算") {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    WwDateField("日期", f.date, { editForm = editForm.copy(date = it) }, modifier = Modifier.weight(1f))
                    WwField("数量", f.quantity, { editForm = editForm.copy(quantity = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), keyboardType = KeyboardType.Number)
                }
                Spacer(Modifier.height(6.dp))
                WwField("预算（元，可选）", f.budget, { editForm = editForm.copy(budget = it.filter { ch -> ch.isDigit() }.take(8)) }, modifier = Modifier.fillMaxWidth(), placeholder = "留空 = 不限预算", keyboardType = KeyboardType.Number)
            }
        }
        FormBlock("有效至") {
            WwDateField("有效至（到期自动结束）", f.validUntil, { editForm = editForm.copy(validUntil = it) }, modifier = Modifier.fillMaxWidth())
        }
        if (order.category == "flight") {
            FormBlock("通知设置（可选，留空沿用全局）") {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    WwField("免打扰开始（0–23 点）", f.quietStart, { editForm = editForm.copy(quietStart = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), placeholder = "留空 = 全局", keyboardType = KeyboardType.Number)
                    WwField("免打扰结束（0–23 点）", f.quietEnd, { editForm = editForm.copy(quietEnd = it.filter { ch -> ch.isDigit() }.take(2)) }, modifier = Modifier.weight(1f), placeholder = "留空 = 全局", keyboardType = KeyboardType.Number)
                }
                WwCheckRow(f.notifyExternal, { editForm = editForm.copy(notifyExternal = it) }, "允许站外提醒（飞书私聊 / 群通知）")
                WwCheckRow(f.priorityHigh, { editForm = editForm.copy(priorityHigh = it) }, "高优先级巡检（更短轮询间隔）")
            }
        }
        WwErrorText(editError)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
            WwButton("取消", onClick = { closeEditSheet() }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, enabled = !editBusy)
            WwButton(if (editBusy) "正在保存…" else "保存修改", onClick = { submitEdit() }, modifier = Modifier.weight(1.6f), enabled = !editBusy)
        }
    }
}

@Composable
internal fun MainActivity.ManualSheet() {
    WwSheet(title = "📖 用户使用手册", onClose = { manualOpen = false }, maxHeightFraction = 0.92f) {
        FormLead("「望航」帮你盯着真实飞猪机票价格和余票：可以自己逐项选条件，也可以让 AI 帮填草稿（一句话/截图）；最终条件由你确认，AI 只做建议与草稿，不自动下单、不代付。")
        val steps = listOf(
            "1. 选条件或用 AI 帮填，开始盯真实机票" to
                "点底部「＋ 选条件，盯真实机票」，可逐项选择行程、出发地/目的地、日期/灵活窗口/往返、预算与张数、时段、直飞、舱等、航司、航班号与有效期；也可以在顶部「AI 帮填」输入一句话或上传截图，由云端大模型或本地端侧模型生成草稿回填表单，底部实时显示条件摘要，核对无误后点「就按这些条件，开始盯」。AI 只会补全缺失字段并标注来源，不会直接提交。",
            "2. 蹲到票了，怎么确认" to
                "命中后会出现「决策卡」，带含税估算价（票面价 + 机场建设费 + 燃油附加费，附明细）、理由、同航线比价与确认倒计时。点「同意购买，去飞猪下单 →」后系统锁定意向价并跳转到飞猪官方购买页面；点「不要了」或超时未确认会继续帮你蹲守。到官方页面后请自行完成付款（AI 不代付），付完回来点「我已经付好了」，可回填订单号与实付金额；没付就点「没付，继续盯」。还支持「AI 模拟下单核价」：只做核价，不提交订单、不代付。",
            "3. 改条件、看走势、取消" to
                "委托卡片下方点「改一下」会用表单回填当前条件，保存时只提交你真正改动的项。如需更换航线或目标，请取消后按新条件重新新建。「看价格走势」可看近 7 天同航线最低含税估算价变化；「AI 时机预测」给出 0–100 时机评分与可解释因子；「AI 行程规划」结合订单事实、天气、城市距离与可选截图/备注生成行程时间线；「取消」会终止本次蹲守。",
            "4. 一直没蹲到？试试「等待体检」" to
                "机票委托点「等待体检」，系统会基于本地历史报价告诉你主要卡在哪条条件，并模拟放宽后的历史命中次数：预算上浮、日期前后 ±1 天或扩窗、接受中转、放宽时段/航司等，也有组合方案。结果只是基于历史估算，不构成价格保证，也不会自动改单；点「确认采纳」并二次确认后才会更新委托。",
            "5. 每一步都有记录，可验证" to
                "委托卡片点「看记录」可展开回执时间线，并显示「审计链完整 ✓」：每条回执都写入链式哈希，按顺序校验，发现异常会指出具体回执。改单、确认、拦截、提醒等全链路都留痕。",
            "6. 出行提醒助手" to
                "已成交的机票单会自动生成乘机必备清单（证件、充电宝、液体、常用药等），并结合目的地天气补充雨具/衣物建议。可勾选「已准备」、添加或删除自定义项；订票成功、出发前一天与当天会推送提醒，已成交单还可「加日历」导出 .ics 保存到系统下载目录。",
            "7. 通知与连接" to
                "点顶部「开启通知」可授权原生系统通知；未授权时页面打开期间仍会提醒。正式使用时在「我的数据」填写服务器地址（如 https://wingwatch.example.com），也可在构建 APK 时用 -ServerUrl 注入默认服务器地址；应用会优先连接已保存/默认服务器，失败时才回退到本机 / 模拟器 / 局域网演示自动发现（仅用于本地模拟服务器运行）。前台每 15 秒轮询刷新数据并推送新的决策卡、待付款提醒。",
            "8. AI 记忆与搭子共享" to
                "顶部「AI 记忆」会从你本人的委托里学习长期偏好（至少 2 条证据），全部显式展示、可手工修改、可清空并暂停学习；AI 帮填只在字段缺失时作为默认建议。顶部「搭子」支持邀请码共享委托：搭子加入并填写各自预算/时段/直飞偏好，系统按最严格约束汇总共识并列出冲突，只有发起人确认后才会更新委托；成员可对决策卡投票（仅参考），不会自动下单。",
            "9. 跨端连接与飞书机器人" to
                "顶部「跨端」可生成飞书一次性绑定码（10 分钟内有效，只能使用一次）。在飞书找到「望航」机器人单聊并发送「绑定 你的绑定码」即可完成绑定；绑定后发送「我的委托」「帮我蹲 明天福州飞成都 预算800 两张」「确认 单号」「取消 单号」「帮助」等命令，蹲到票、待付款变化与出行提醒会私聊推送。最终仍需回到飞猪官方页面自行付款。",
            "10. 我的数据与隐私" to
                "你使用的是一个只保存在本机的匿名身份，委托、回执、提醒、偏好记忆、AI 调用记录与共享关系只属于你自己。顶部「我的数据」可导出 JSON 审计包、复制/重新生成身份恢复码（WW1:...）、生成一次性设备迁移码、切换「仅本地 AI」数据边界、通知通道自检、管理系统日历只读订阅，也可在二次确认后彻底删除全部数据。恢复码等同于登录凭证，请勿泄露。"
        )
        steps.forEach { (title, body) ->
            Surface(
                color = Color.White,
                shape = RoundedCornerShape(12.dp),
                border = BorderStroke(1.dp, WwBorder),
                modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp)
            ) {
                Column(Modifier.padding(11.dp)) {
                    Text(title, fontSize = 13.5.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                    Spacer(Modifier.height(4.dp))
                    Text(body, fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 19.sp)
                }
            }
        }
        Surface(color = WwPrimarySoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(11.dp)) {
                Text("常见问题", fontSize = 13.sp, fontWeight = FontWeight.Bold, color = WwPrimaryDark)
                Spacer(Modifier.height(4.dp))
                Text("· 为什么没收到决策卡？超出预算、时段不符等条件不满足时不会打扰你；免打扰时段会先暂存，结束后补发；真实数据源异常时会自动熔断，稍后重试且不会用模拟数据冒充。点「立即查真实价」可查看当前结果。", fontSize = 12.sp, color = WwPrimaryDark, lineHeight = 18.sp)
                Text("· 为什么没有立刻锁到最低价？系统只按你设定的条件持续蹲守，命中预算内价格才会提醒；价格和余票随时变化，建议结合「等待体检」决定是否放宽条件。", fontSize = 12.sp, color = WwPrimaryDark, lineHeight = 18.sp)
            }
        }
    }
}
