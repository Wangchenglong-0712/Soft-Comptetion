package com.wingwatch.app

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.wingwatch.app.ui.WwBackgroundSoft
import com.wingwatch.app.ui.WwBorder
import com.wingwatch.app.ui.WwDanger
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

private fun JSONObject.objList(key: String): List<JSONObject> {
    val result = ArrayList<JSONObject>()
    val arr = optJSONArray(key) ?: return result
    for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { result.add(it) }
    return result
}

private fun JSONObject.strList(key: String): List<String> {
    val result = ArrayList<String>()
    val arr = optJSONArray(key) ?: return result
    for (i in 0 until arr.length()) {
        val value = arr.optString(i, "")
        if (value.isNotEmpty()) result.add(value)
    }
    return result
}

private fun watchActionLabel(action: String): String = when (action) {
    "silent" -> "静默观察"
    "card_advice" -> "已命中·购买建议"
    "strategy_proposal" -> "策略建议"
    "notify" -> "主动提醒"
    "clarify" -> "需要澄清"
    else -> action
}

private fun watchModeLabel(mode: String): String = when (mode) {
    "cloud" -> "云端判断"
    "fallback" -> "云端降级·本地判断"
    else -> "本地判断"
}

@Composable
internal fun MainActivity.StandupExtras() {
    val data = standup ?: return
    val logs = data.objList("watch_logs").take(4)
    val strategyProposals = data.objList("strategy_proposals")
    val pendingProposals = data.objList("pending_proposals")
    val quickPrompts = data.strList("quick_prompts")
    val sessionId = data.optStringOrEmpty("session_id")
    val replyResult = standupReplyResult

    Surface(
        color = Color.White,
        shape = RoundedCornerShape(16.dp),
        border = BorderStroke(1.dp, Color(0xFFDBE6FF)),
        shadowElevation = 1.dp,
        modifier = Modifier.fillMaxWidth()
    ) {
        Column(Modifier.padding(13.dp)) {
            Text("✨ AI 值守站会", fontSize = 14.sp, fontWeight = FontWeight.Bold, color = Color(0xFF1E3A8A))
            Text("AI 值守回合判断 + 直接对话调整目标（改单只出待确认方案）", fontSize = 11.5.sp, color = WwTextMuted)

            if (logs.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                Text("AI 值守动态", fontSize = 12.sp, fontWeight = FontWeight.Bold, color = Color(0xFF1E3A8A))
                logs.forEach { log ->
                    Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth().padding(top = 5.dp)) {
                        Column(Modifier.padding(horizontal = 9.dp, vertical = 7.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                WwPill(log.optString("action_label", watchActionLabel(log.optStringOrEmpty("action"))), WwWarningSoft, WwWarning)
                                Spacer(Modifier.width(6.dp))
                                Text(
                                    "${log.optStringOrEmpty("created_at_local")} · ${watchModeLabel(log.optStringOrEmpty("mode"))}",
                                    fontSize = 10.5.sp,
                                    color = WwTextMuted,
                                    modifier = Modifier.weight(1f)
                                )
                            }
                            Spacer(Modifier.height(3.dp))
                            Text(log.optStringOrEmpty("summary"), fontSize = 12.sp, color = WwTextPrimary, lineHeight = 17.sp)
                            val reason = log.optStringOrEmpty("reason")
                            if (reason.isNotEmpty()) {
                                Text("依据：$reason", fontSize = 11.sp, color = WwTextMuted, lineHeight = 15.sp)
                            }
                        }
                    }
                }
            }

            if (strategyProposals.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                Text("AI 策略调整建议（待你确认）", fontSize = 12.sp, fontWeight = FontWeight.Bold, color = Color(0xFF1E3A8A))
                strategyProposals.forEach { p ->
                    val pid = p.optLong("id")
                    val orderId = p.optLong("order_id")
                    Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth().padding(top = 5.dp)) {
                        Column(Modifier.padding(horizontal = 9.dp, vertical = 7.dp)) {
                            Text(p.optStringOrEmpty("title"), fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                            Text(p.optStringOrEmpty("summary"), fontSize = 11.5.sp, color = WwTextSecondary, lineHeight = 16.sp)
                            Spacer(Modifier.height(5.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                WwButton("忽略", onClick = { rejectStrategyProposalFlow(orderId, pid, fromSheet = false) }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, small = true, enabled = strategyBusyId.isEmpty())
                                WwButton("采纳改单", onClick = { acceptStrategyProposalFlow(orderId, pid, fromSheet = false) }, modifier = Modifier.weight(1f), small = true, enabled = strategyBusyId.isEmpty())
                            }
                        }
                    }
                }
            }

            val pending = if (pendingProposals.isNotEmpty()) pendingProposals else replyResult?.objList("proposals") ?: emptyList()
            if (pending.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                Text("站会待确认方案", fontSize = 12.sp, fontWeight = FontWeight.Bold, color = Color(0xFF1E3A8A))
                pending.forEach { p ->
                    val pid = p.optStringOrEmpty("proposal_id")
                    val summary = p.optStringOrEmpty("summary")
                    val sid = replyResult?.optStringOrEmpty("session_id")?.ifEmpty { sessionId } ?: sessionId
                    Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth().padding(top = 5.dp)) {
                        Column(Modifier.padding(horizontal = 9.dp, vertical = 7.dp)) {
                            Text(summary, fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                            Spacer(Modifier.height(5.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                WwButton("忽略", onClick = { rejectStandupProposal(sid, pid) }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, small = true)
                                WwButton("确认执行", onClick = { confirmStandupProposal(sid, pid) }, modifier = Modifier.weight(1f), small = true)
                            }
                        }
                    }
                }
            }

            Spacer(Modifier.height(8.dp))
            Text("直接跟站会说话（改单只出待确认方案）", fontSize = 12.sp, fontWeight = FontWeight.Bold, color = Color(0xFF1E3A8A))
            if (quickPrompts.isNotEmpty()) {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.fillMaxWidth().padding(top = 4.dp)) {
                    quickPrompts.take(2).forEach { prompt ->
                        Surface(
                            color = Color.White,
                            shape = RoundedCornerShape(50),
                            border = BorderStroke(1.dp, Color(0xFFC7D8FF)),
                            modifier = Modifier.clip(RoundedCornerShape(50)).clickable(enabled = !standupReplyBusy) { submitStandupReply(prompt) }
                        ) {
                            Text(prompt, fontSize = 11.5.sp, color = Color(0xFF2457C5), modifier = Modifier.padding(horizontal = 9.dp, vertical = 4.dp))
                        }
                    }
                }
            }
            Spacer(Modifier.height(6.dp))
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedTextField(
                    value = standupReplyInput,
                    onValueChange = { if (it.length <= 300) standupReplyInput = it },
                    modifier = Modifier.weight(1f),
                    singleLine = true,
                    placeholder = { Text("例如：把预算改成 900", fontSize = 12.sp, color = WwTextMuted) },
                    shape = RoundedCornerShape(10.dp),
                    textStyle = androidx.compose.ui.text.TextStyle(fontSize = 12.5.sp)
                )
                WwButton(
                    if (standupReplyBusy) "思考中…" else "发送",
                    onClick = { submitStandupReply(standupReplyInput) },
                    small = true,
                    enabled = !standupReplyBusy && standupReplyInput.isNotBlank()
                )
            }
            if (replyResult != null) {
                val reply = replyResult.optStringOrEmpty("reply")
                if (reply.isNotEmpty()) {
                    Surface(color = WwPrimarySoft, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth().padding(top = 6.dp)) {
                        Column(Modifier.padding(horizontal = 9.dp, vertical = 7.dp)) {
                            Text(
                                "AI 站会回复 · ${if (replyResult.optString("mode", "") == "cloud") "云端" else if (replyResult.optString("fallback_reason", "").isNotEmpty()) "本地降级" else "本地"}",
                                fontSize = 10.5.sp,
                                color = WwTextMuted
                            )
                            Spacer(Modifier.height(2.dp))
                            Text(reply, fontSize = 12.sp, color = WwPrimaryDark, lineHeight = 17.sp)
                        }
                    }
                }
            }
            Text(
                data.optStringOrEmpty("disclaimer").ifEmpty { "AI 只给建议，关键操作需本人确认；不代付、不自动下单" },
                fontSize = 10.5.sp,
                color = WwTextMuted,
                lineHeight = 14.sp,
                modifier = Modifier.padding(top = 6.dp)
            )
        }
    }
}

@Composable
internal fun MainActivity.PurchaseAdviceBlock(card: CardItem) {
    val advice = purchaseAdviceByCard[card.id] ?: return
    Surface(
        color = Color(0xFFF5F8FF),
        shape = RoundedCornerShape(12.dp),
        border = BorderStroke(1.dp, Color(0xFFDBE6FF)),
        modifier = Modifier.fillMaxWidth().padding(top = 8.dp)
    ) {
        Column(Modifier.padding(horizontal = 10.dp, vertical = 9.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("✨ AI 购买顾问", fontSize = 12.sp, fontWeight = FontWeight.Bold, color = Color(0xFF1E3A8A), modifier = Modifier.weight(1f))
                WwPill(advice.optStringOrEmpty("recommendation_label"), Color.White, Color(0xFF2457C5))
            }
            Spacer(Modifier.height(4.dp))
            Text(advice.optStringOrEmpty("summary"), fontSize = 12.5.sp, color = WwTextPrimary, lineHeight = 18.sp)
            val alts = advice.objList("alternatives")
            if (alts.isNotEmpty()) {
                Spacer(Modifier.height(4.dp))
                alts.forEach { alt ->
                    val delta = alt.optIntOrNull("delta_vs_card")?.let { d ->
                        if (d == 0) "（同价）" else if (d > 0) "（比本卡 +¥$d）" else "（比本卡 -¥${-d}）"
                    } ?: ""
                    Text(
                        "· 历史备选：${alt.optStringOrEmpty("date")} · ${alt.optStringOrEmpty("flight_no")} ¥${alt.optInt("price", 0)}$delta",
                        fontSize = 11.5.sp,
                        color = WwTextSecondary,
                        lineHeight = 16.sp
                    )
                }
            }
            val risks = advice.strList("risks")
            if (risks.isNotEmpty()) {
                Spacer(Modifier.height(4.dp))
                Text("注意：${risks[0]}", fontSize = 11.5.sp, color = WwWarning, lineHeight = 16.sp)
            }
            val sourceLabel = when {
                advice.optString("source", "") == "cloud_llm" -> "云端 AI 叙述 · 事实数字已校验"
                advice.optString("mode", "") == "fallback" -> "本地统计建议（云端降级）"
                else -> "本地统计建议 · 零云端调用"
            }
            Text(
                "$sourceLabel · 仅作建议，确认与付款由你本人操作",
                fontSize = 10.5.sp,
                color = WwTextMuted,
                lineHeight = 14.sp,
                modifier = Modifier.padding(top = 5.dp)
            )
        }
    }
}

@Composable
internal fun MainActivity.StrategySheet(order: OrderItem) {
    WwSheet(title = "🧭 AI 策略师 · #${order.id}", onClose = { strategyOrder = null }, maxHeightFraction = 0.92f) {
        Text(
            "把目标变成「主策略 + 放宽阶梯 + 备选对比」；命中次数均为历史估算，不代表未来价格。任何改单必须由你点击确认。",
            fontSize = 12.sp,
            color = WwTextMuted,
            lineHeight = 17.sp
        )
        val plan = strategyPlan
        if (strategyLoading && plan == null) {
            Text("AI 正在整理你的策略…", fontSize = 13.sp, color = WwTextMuted, modifier = Modifier.fillMaxWidth().padding(vertical = 18.dp))
        } else if (plan == null) {
            if (strategyError.isNotEmpty()) WwErrorText(strategyError)
            WwButton("重新加载策略", onClick = { openStrategy(order) }, modifier = Modifier.fillMaxWidth(), small = true)
        } else {
            Surface(color = WwPrimarySoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth().padding(top = 8.dp)) {
                Column(Modifier.padding(11.dp)) {
                    val mode = when {
                        plan.optString("source", "") == "cloud_llm" -> "云端 AI 叙述 · 事实数字已校验"
                        plan.optString("mode", "") == "fallback" -> "本地策略（云端降级）"
                        else -> "本地策略（等待体检 What-if + 价格预测 + 历史备选）"
                    }
                    Text("$mode · ${plan.optStringOrEmpty("generated_at_local")}", fontSize = 10.5.sp, color = WwTextMuted)
                    Spacer(Modifier.height(3.dp))
                    Text(plan.optStringOrEmpty("headline"), fontSize = 13.5.sp, fontWeight = FontWeight.Bold, color = WwPrimaryDark, lineHeight = 19.sp)
                    Text(plan.optStringOrEmpty("summary"), fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp)
                    val primary = plan.optJSONObject("primary") ?: JSONObject()
                    val current = plan.optJSONObject("current") ?: JSONObject()
                    Spacer(Modifier.height(4.dp))
                    Text(
                        "路线/日期：${primary.optStringOrEmpty("route")} · ${primary.optStringOrEmpty("date")}",
                        fontSize = 11.5.sp,
                        color = WwTextSecondary
                    )
                    Text(
                        "预算：" + (primary.optIntOrNull("budget_max")?.let { "¥$it" } ?: "不限") + " · ${primary.optInt("quantity", 1)} 张",
                        fontSize = 11.5.sp,
                        color = WwTextSecondary
                    )
                    val candidates = current.optInt("candidate_count", 0)
                    Text(
                        if (candidates > 0) "历史样本：$candidates 条历史候选，当前预计命中 ${current.optInt("hits", 0)} 次"
                        else "历史样本不足：暂不编造命中率，继续积累巡检样本",
                        fontSize = 11.5.sp,
                        color = WwTextSecondary
                    )
                    Text(
                        if (primary.optStringOrEmpty("ai_autonomy") == "assist") "AI 授权：助手代办可逆小事（可撤销）" else "AI 授权：只提醒与建议",
                        fontSize = 11.5.sp,
                        color = WwTextSecondary
                    )
                }
            }

            Spacer(Modifier.height(8.dp))
            WwBlock(title = "放宽阶梯（待你确认）") {
                val ladder = plan.objList("relaxation_ladder")
                if (ladder.isEmpty()) {
                    Text("当前没有带历史证据的放宽建议，先继续蹲守积累样本。", fontSize = 12.sp, color = WwTextMuted)
                }
                ladder.forEach { option ->
                    val oid = option.optStringOrEmpty("id")
                    Surface(color = Color.White, shape = RoundedCornerShape(10.dp), border = BorderStroke(1.dp, WwBorder), modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp)) {
                        Column(Modifier.padding(10.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(option.optStringOrEmpty("title"), fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary, modifier = Modifier.weight(1f))
                                WwPill("历史估算", WwWarningSoft, WwWarning)
                            }
                            Text(option.optStringOrEmpty("description"), fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp)
                            val latest = option.optJSONObject("latest_hit")
                            val hitText = "历史预计命中 ${option.optInt("hits", 0)} 次（较当前 +${option.optInt("delta_hits", 0)}）" +
                                if (latest != null && latest.optIntOrNull("price") != null) " · 最近 ¥${latest.optInt("price")}（${latest.optStringOrEmpty("date")}）" else ""
                            Text(hitText, fontSize = 11.5.sp, color = WwTextSecondary)
                            val aiNote = option.optStringOrEmpty("ai_note")
                            if (aiNote.isNotEmpty()) Text("AI 解读：$aiNote", fontSize = 11.5.sp, color = WwPrimaryDark, lineHeight = 16.sp)
                            Spacer(Modifier.height(6.dp))
                            WwButton(
                                if (strategyBusyId == "option:$oid") "正在应用…" else "采纳这项放宽（会改单）",
                                onClick = { applyStrategyOption(oid) },
                                small = true,
                                enabled = strategyBusyId.isEmpty()
                            )
                        }
                    }
                }
            }

            val pending = plan.objList("pending_proposals")
            if (pending.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                WwBlock(title = "AI 值守回合生成的待确认建议") {
                    pending.forEach { p ->
                        val pid = p.optLong("id")
                        Surface(color = Color.White, shape = RoundedCornerShape(10.dp), border = BorderStroke(1.dp, WwBorder), modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp)) {
                            Column(Modifier.padding(10.dp)) {
                                Text(p.optStringOrEmpty("title"), fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                                Text(p.optStringOrEmpty("summary"), fontSize = 11.5.sp, color = WwTextSecondary, lineHeight = 16.sp)
                                Spacer(Modifier.height(5.dp))
                                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    WwButton("忽略", onClick = { rejectStrategyProposalFlow(order.id, pid, fromSheet = true) }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, small = true, enabled = strategyBusyId.isEmpty())
                                    WwButton("采纳改单", onClick = { acceptStrategyProposalFlow(order.id, pid, fromSheet = true) }, modifier = Modifier.weight(1f), small = true, enabled = strategyBusyId.isEmpty())
                                }
                            }
                        }
                    }
                }
            }

            val backups = plan.objList("backups")
            if (backups.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                WwBlock(title = "历史备选对比（不构成保证）") {
                    backups.forEach { item ->
                        val price = item.optIntOrNull("price")?.let { "¥$it" } ?: "价格未知"
                        val delta = item.optIntOrNull("delta_vs_base")?.let { d -> "（较基准 ${if (d > 0) "+" else ""}¥$d）" } ?: ""
                        val fno = item.optStringOrEmpty("flight_no")
                        Text("· ${item.optStringOrEmpty("label")} · $price$delta${if (fno.isNotEmpty()) " · $fno" else ""}", fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp)
                    }
                }
            }
            if (strategyError.isNotEmpty()) WwErrorText(strategyError)
            Spacer(Modifier.height(6.dp))
            WwButton("刷新策略", onClick = { openStrategy(order) }, modifier = Modifier.fillMaxWidth(), kind = WwButtonKind.GHOST, small = true, enabled = !strategyLoading)
            val disclaimer = plan.optStringOrEmpty("disclaimer")
            if (disclaimer.isNotEmpty()) {
                Text(disclaimer, fontSize = 11.sp, color = WwTextMuted, lineHeight = 15.sp, modifier = Modifier.padding(top = 6.dp))
            }
        }
    }
}

@Composable
internal fun MainActivity.AiHubSheet() {
    WwSheet(title = "✨ AI 值守室", onClose = { aiHubOpen = false }, maxHeightFraction = 0.93f) {
        Text(
            "每周复盘、AI 可逆小代办与值守日志都在这里：所有 AI 判断与自主动作都可核对、可撤销（默认助手代办：值守计划/价格提醒要点/策略草稿/备选摘要/清单补充）；改单/确认卡片/付款始终需要你本人操作。",
            fontSize = 12.sp,
            color = WwTextMuted,
            lineHeight = 17.sp
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth().padding(top = 6.dp)) {
            WwButton(if (aiHubLoading) "刷新中…" else "刷新全部", onClick = { loadAiHub() }, modifier = Modifier.fillMaxWidth(), small = true, kind = WwButtonKind.GHOST, enabled = !aiHubLoading)
        }
        if (aiHubError.isNotEmpty()) WwErrorText(aiHubError)

        val weekly = weeklyReview
        Spacer(Modifier.height(8.dp))
        WwBlock(title = "📊 每周等待复盘") {
            if (weekly == null) {
                Text(if (aiHubLoading) "正在汇总…" else "暂无复盘数据", fontSize = 12.5.sp, color = WwTextMuted)
            } else {
                val period = weekly.optJSONObject("period") ?: JSONObject()
                val activity = weekly.optJSONObject("activity") ?: JSONObject()
                val cardsObj = activity.optJSONObject("cards") ?: JSONObject()
                val watch = weekly.optJSONObject("ai_watch") ?: JSONObject()
                val strategy = weekly.optJSONObject("strategy_proposals") ?: JSONObject()
                val auto = weekly.optJSONObject("auto_actions") ?: JSONObject()
                val allTime = weekly.optJSONObject("all_time") ?: JSONObject()
                Text("${period.optStringOrEmpty("start_local")} ~ ${period.optStringOrEmpty("end_local")} · 近 ${period.optInt("days", 7)} 天", fontSize = 11.sp, color = WwTextMuted)
                Spacer(Modifier.height(4.dp))
                val confirmRate = Math.round(activity.optDouble("confirm_rate", 0.0) * 100)
                val lines = listOf(
                    "本周巡检：${activity.optInt("polls", 0)} 轮 · 生成决策卡 ${cardsObj.optInt("total", 0)} 张 · 确认率 $confirmRate%",
                    "本周实付：¥${activity.optInt("paid_total", 0)} · AI 值守回合 ${watch.optInt("rounds", 0)} 次",
                    "策略建议已采纳 ${strategy.optInt("accepted", 0)} 条 · AI 小代办 ${auto.optInt("done", 0)} 件（撤销 ${auto.optInt("undone", 0)}）",
                    "累计估算已省：¥${allTime.optInt("saved_total", 0)}"
                )
                lines.forEach { Text(it, fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp) }
                val insights = weekly.strList("insights")
                if (insights.isNotEmpty()) {
                    Spacer(Modifier.height(4.dp))
                    insights.forEach { Text("· $it", fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp) }
                }
                val blockers = weekly.objList("top_blockers")
                if (blockers.isNotEmpty()) {
                    Spacer(Modifier.height(5.dp))
                    Text("本周未命中主因", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                    blockers.forEach { b ->
                        Surface(color = WwWarningSoft, shape = RoundedCornerShape(9.dp), modifier = Modifier.fillMaxWidth().padding(top = 4.dp)) {
                            Column(Modifier.padding(horizontal = 9.dp, vertical = 6.dp)) {
                                Text("${b.optStringOrEmpty("label")} ×${b.optInt("count", 0)}", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = WwWarning)
                                Text(b.optStringOrEmpty("advice"), fontSize = 11.5.sp, color = WwTextSecondary, lineHeight = 16.sp)
                            }
                        }
                    }
                }
                val observations = weekly.objList("preference_observations")
                if (observations.isNotEmpty()) {
                    Spacer(Modifier.height(5.dp))
                    Text("AI 从你的改单行为学到的偏好线索", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                    observations.forEach { obs ->
                        val oid = obs.optStringOrEmpty("id")
                        val status = obs.optStringOrEmpty("status")
                        Surface(color = WwPrimarySoft, shape = RoundedCornerShape(9.dp), modifier = Modifier.fillMaxWidth().padding(top = 4.dp)) {
                            Column(Modifier.padding(horizontal = 9.dp, vertical = 6.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    WwPill(
                                        if (status == "pending") "待确认" else if (status == "accepted") "已采纳" else "已忽略",
                                        Color.White,
                                        if (status == "pending") WwPrimary else WwTextMuted
                                    )
                                    Spacer(Modifier.width(6.dp))
                                    Text(obs.optStringOrEmpty("title"), fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                                }
                                Text(obs.optStringOrEmpty("summary"), fontSize = 11.5.sp, color = WwTextSecondary, lineHeight = 16.sp)
                                if (status == "pending") {
                                    Spacer(Modifier.height(5.dp))
                                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                        WwButton("忽略", onClick = { resolveObservation(oid, accept = false) }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST, small = true, enabled = aiHubBusyId.isEmpty())
                                        WwButton("采纳为偏好", onClick = { resolveObservation(oid, accept = true) }, modifier = Modifier.weight(1f), small = true, enabled = aiHubBusyId.isEmpty())
                                    }
                                }
                            }
                        }
                    }
                }
                Text(weekly.optStringOrEmpty("disclaimer"), fontSize = 10.5.sp, color = WwTextMuted, lineHeight = 14.sp, modifier = Modifier.padding(top = 5.dp))
            }
        }

        Spacer(Modifier.height(8.dp))
        WwBlock(title = "🤖 AI 可逆小代办") {
            if (aiActionsList.isEmpty()) {
                Text("还没有 AI 小代办记录", fontSize = 12.5.sp, color = WwTextMuted)
            }
            aiActionsList.forEach { action ->
                val aid = action.optLong("id")
                val status = action.optStringOrEmpty("status")
                Surface(color = Color.White, shape = RoundedCornerShape(10.dp), border = BorderStroke(1.dp, WwBorder), modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp)) {
                    Column(Modifier.padding(10.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(action.optStringOrEmpty("title"), fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary, modifier = Modifier.weight(1f))
                            WwPill(if (status == "undone") "已撤销" else "已完成", if (status == "undone") WwBackgroundSoft else WwSuccessSoft, if (status == "undone") WwTextMuted else WwSuccess)
                        }
                        Text(action.optStringOrEmpty("summary"), fontSize = 11.5.sp, color = WwTextSecondary, lineHeight = 16.sp)
                        val payload = action.optJSONObject("payload")
                        val draftText = payload?.optStringOrEmpty("text") ?: ""
                        if (action.optStringOrEmpty("action_type") == "share_message_draft" && draftText.isNotEmpty()) {
                            Text(draftText, fontSize = 11.5.sp, color = WwTextPrimary, lineHeight = 16.sp, modifier = Modifier.padding(top = 3.dp))
                        }
                        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth().padding(top = 5.dp)) {
                            Text(action.optStringOrEmpty("created_at_local"), fontSize = 10.5.sp, color = WwTextMuted, modifier = Modifier.weight(1f))
                            if (status == "done") {
                                WwButton(if (aiHubBusyId == "action:$aid") "撤销中…" else "撤销", onClick = { undoAiAction(aid) }, small = true, kind = WwButtonKind.GHOST, enabled = aiHubBusyId.isEmpty())
                            }
                        }
                    }
                }
            }
        }

        Spacer(Modifier.height(8.dp))
        WwBlock(title = "🛰️ AI 值守日志") {
            if (aiLogsList.isEmpty()) {
                Text("还没有值守回合日志", fontSize = 12.5.sp, color = WwTextMuted)
            }
            aiLogsList.forEach { log ->
                Surface(color = Color.White, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth().padding(bottom = 5.dp)) {
                    Column(Modifier.padding(horizontal = 9.dp, vertical = 7.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(
                                "#${log.optInt("order_id", 0)} · ${log.optString("action_label", watchActionLabel(log.optStringOrEmpty("action")))}",
                                fontSize = 12.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = WwTextPrimary,
                                modifier = Modifier.weight(1f)
                            )
                            Text("${log.optStringOrEmpty("created_at_local")} · ${watchModeLabel(log.optStringOrEmpty("mode"))}", fontSize = 10.5.sp, color = WwTextMuted)
                        }
                        Text(log.optStringOrEmpty("summary"), fontSize = 12.sp, color = WwTextPrimary, lineHeight = 17.sp)
                        val reason = log.optStringOrEmpty("reason")
                        if (reason.isNotEmpty()) Text(reason, fontSize = 11.sp, color = WwTextMuted, lineHeight = 15.sp)
                    }
                }
            }
        }
    }
}
