package com.wingwatch.app

import androidx.compose.foundation.BorderStroke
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
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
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
import org.json.JSONArray
import org.json.JSONObject

@Composable
private fun LoadingLine(text: String) {
    Row(Modifier.fillMaxWidth().padding(vertical = 12.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.Center) {
        CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp, color = WwPrimary)
        Spacer(Modifier.width(8.dp))
        Text(text, fontSize = 13.sp, color = WwTextSecondary)
    }
}

@Composable
private fun EmptyLine(text: String) {
    Text(
        text,
        fontSize = 12.5.sp,
        color = WwTextMuted,
        textAlign = TextAlign.Center,
        lineHeight = 18.sp,
        modifier = Modifier.fillMaxWidth().padding(vertical = 10.dp)
    )
}

@Composable
private fun TipText(text: String) {
    if (text.isNotEmpty()) {
        Text(text, fontSize = 11.5.sp, color = WwTextMuted, lineHeight = 16.sp, modifier = Modifier.padding(top = 6.dp))
    }
}

@Composable
private fun InfoBlock(title: String, content: @Composable () -> Unit) {
    Surface(
        color = WwBackgroundSoft,
        shape = RoundedCornerShape(12.dp),
        modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp)
    ) {
        Column(Modifier.padding(11.dp)) {
            Text(title, fontSize = 12.5.sp, fontWeight = FontWeight.Bold, color = WwTextSecondary)
            Spacer(Modifier.height(5.dp))
            content()
        }
    }
}

@Composable
internal fun MainActivity.DiagnosticsSheet(order: OrderItem) {
    WwSheet(title = "未命中诊断", onClose = { diagOrder = null }, maxHeightFraction = 0.88f) {
        Text(
            "每次真实巡检都会记录：看到多少报价、被哪些偏好过滤、有几条进入预算、为什么还没通知你。只读诊断，不修改委托，也不代表官方最终价格。",
            fontSize = 12.5.sp,
            color = WwTextMuted,
            lineHeight = 18.sp,
            modifier = Modifier.padding(bottom = 8.dp)
        )
        if (diagLoading && diagReport == null) {
            LoadingLine("正在读取最近巡检诊断…")
        } else if (diagError.isNotEmpty()) {
            WwErrorText(diagError)
        } else if (diagReport != null) {
            val report = diagReport!!
            Surface(color = WwPrimarySoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp)) {
                Text(
                    report.optString("summary", ""),
                    fontSize = 13.sp,
                    color = WwPrimaryDark,
                    lineHeight = 19.sp,
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp)
                )
            }
            val latest = report.optJSONObject("latest")
            if (latest != null) {
                Row(Modifier.fillMaxWidth().padding(bottom = 10.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    DiagStat("本轮报价", latest.optString("total_quotes", "0"), Modifier.weight(1f))
                    DiagStat("符合偏好", latest.optString("eligible", "0"), Modifier.weight(1f))
                    DiagStat("进入预算", latest.optString("in_budget", "0"), Modifier.weight(1f))
                    DiagStat("最近巡检", latest.optString("created_at_local", "—"), Modifier.weight(1f))
                }
            }
            val rejected = report.optJSONArray("rejected_totals")
            if (rejected != null && rejected.length() > 0) {
                InfoBlock("近 ${report.optInt("window")} 轮过滤原因累计") {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        for (i in 0 until rejected.length()) {
                            val item = rejected.optJSONObject(i) ?: continue
                            Surface(color = Color.White, shape = RoundedCornerShape(50), border = BorderStroke(1.dp, WwBorder)) {
                                Text(
                                    "${item.optString("label", "")} ${item.optInt("count")}",
                                    fontSize = 11.5.sp,
                                    color = WwTextSecondary,
                                    modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp)
                                )
                            }
                        }
                    }
                }
            }
            val polls = report.optJSONArray("polls")
            if (polls != null && polls.length() > 0) {
                InfoBlock("最近巡检记录") {
                    for (i in 0 until minOf(polls.length(), 6)) {
                        val poll = polls.optJSONObject(i) ?: continue
                        Column(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                                Text(poll.optString("outcome_label", ""), fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = WwTextSecondary)
                                Text(poll.optString("created_at_local", ""), fontSize = 11.5.sp, color = WwTextMuted)
                            }
                            Text(poll.optString("summary", ""), fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp)
                            val labels = poll.optJSONArray("rejected_labels")
                            if (labels != null && labels.length() > 0) {
                                val parts = ArrayList<String>()
                                for (j in 0 until labels.length()) {
                                    val r = labels.optJSONObject(j) ?: continue
                                    parts.add("${r.optString("label", "")} ${r.optInt("count")}")
                                }
                                Text(parts.joinToString(" · "), fontSize = 11.sp, color = WwTextMuted)
                            }
                        }
                    }
                }
            } else {
                EmptyLine("还没有巡检诊断记录；下一轮真实巡检后会生成（需真实盯票开启）。")
            }
        }
    }
}

@Composable
private fun DiagStat(label: String, value: String, modifier: Modifier = Modifier) {
    Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(10.dp), modifier = modifier) {
        Column(Modifier.padding(vertical = 7.dp, horizontal = 4.dp), horizontalAlignment = Alignment.CenterHorizontally) {
            Text(label, fontSize = 10.5.sp, color = WwTextMuted, maxLines = 1)
            Text(value, fontSize = 13.5.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary, maxLines = 1, textAlign = TextAlign.Center)
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun MainActivity.InsightSheet(order: OrderItem) {
    WwSheet(title = "🩺 等待体检 · What-if", onClose = { if (insightAdopting.isEmpty()) insightOrder = null }, maxHeightFraction = 0.92f) {
        Text(order.target, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = WwTextSecondary)
        Spacer(Modifier.height(6.dp))
        if (insightLoading && insightReport == null) {
            LoadingLine("正在基于历史数据做体检…")
        } else if (insightError.isNotEmpty()) {
            WwErrorText(insightError)
        } else if (insightReport != null) {
            val report = insightReport!!
            val disclaimer = report.optStringOrEmpty("disclaimer")
            if (disclaimer.isNotEmpty()) {
                Surface(color = WwWarningSoft, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth().padding(bottom = 7.dp)) {
                    Text("⚠ $disclaimer", fontSize = 12.sp, color = WwWarning, lineHeight = 17.sp, modifier = Modifier.padding(horizontal = 10.dp, vertical = 7.dp))
                }
            }
            val summary = report.optStringOrEmpty("summary")
            if (summary.isNotEmpty()) {
                Text(summary, fontSize = 13.sp, color = WwTextSecondary, lineHeight = 19.sp, modifier = Modifier.padding(bottom = 5.dp))
            }
            Text("预算与历史命中均按含税估算价（票面价 + 机场建设费 + 燃油附加费）统计；升级前只含票面价的旧快照不参与分析。", fontSize = 11.5.sp, color = WwTextMuted, lineHeight = 16.sp, modifier = Modifier.padding(bottom = 8.dp))

            val history = report.optJSONObject("history")
            val days = history?.optInt("days", 0) ?: 0
            val candidates = history?.optInt("candidate_count", 0) ?: 0
            InfoBlock("为什么还没蹲到（基于近 $days 天 $candidates 条历史候选）") {
                val blocked = ArrayList<JSONObject>()
                val attrArr = report.optJSONArray("attribution")
                if (attrArr != null) {
                    for (i in 0 until attrArr.length()) {
                        val r = attrArr.optJSONObject(i) ?: continue
                        if (r.optInt("blocked_count", 0) > 0) blocked.add(r)
                    }
                } else {
                    val rules = report.optJSONObject("attribution")?.optJSONObject("rules")
                    if (rules != null) {
                        val keys = rules.keys()
                        while (keys.hasNext()) {
                            val r = rules.optJSONObject(keys.next()) ?: continue
                            if (r.optInt("blocked_count", 0) > 0) blocked.add(r)
                        }
                    }
                }
                if (blocked.isEmpty()) {
                    EmptyLine("当前条件下历史样本均可命中，或暂无足够历史数据")
                } else {
                    blocked.forEach { r ->
                        Column(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(r.optString("label", r.optString("key", "")), fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary, modifier = Modifier.weight(1f))
                                Text("拦下 ${r.optInt("blocked_count")} 次", fontSize = 11.5.sp, color = WwWarning)
                            }
                            val latest = r.optJSONObject("latest")
                            if (latest != null) {
                                Text(
                                    "最近 ¥${latest.optInt("price")} · ${formatDate(latest.optString("date", ""))}" +
                                        (if (latest.optStringOrEmpty("flight_no").isNotEmpty()) " · ${latest.optString("flight_no")}" else ""),
                                    fontSize = 11.5.sp,
                                    color = WwTextMuted
                                )
                            }
                        }
                    }
                }
            }

            val whatIf = report.optJSONArray("what_if")
            InfoBlock("放宽什么更容易蹲到（历史命中估算）") {
                if (whatIf == null || whatIf.length() == 0) {
                    EmptyLine("暂无可模拟的放宽项")
                } else {
                    for (i in 0 until whatIf.length()) {
                        val s = whatIf.optJSONObject(i) ?: continue
                        val applicable = s.optBoolean("applicable", false)
                        val id = s.optString("id", "")
                        Surface(
                            color = Color.White,
                            shape = RoundedCornerShape(10.dp),
                            border = BorderStroke(1.dp, WwBorder),
                            modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp)
                        ) {
                            Column(Modifier.padding(9.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text(s.optString("title", ""), fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary, modifier = Modifier.weight(1f))
                                    val hits = s.optInt("hits", 0)
                                    val delta = s.optInt("delta_hits", 0)
                                    Text(
                                        "历史可命中 $hits 次" + if (delta > 0) "（+$delta）" else "",
                                        fontSize = 11.5.sp,
                                        color = if (delta > 0) WwSuccess else WwTextMuted
                                    )
                                }
                                val desc = s.optStringOrEmpty("description")
                                if (desc.isNotEmpty()) Text(desc, fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp)
                                val latestHit = s.optJSONObject("latest_hit")
                                if (latestHit != null) {
                                    Text(
                                        "最近一次：¥${latestHit.optInt("price")} · ${formatDate(latestHit.optString("date", ""))}" +
                                            (if (latestHit.optStringOrEmpty("flight_no").isNotEmpty()) " · ${latestHit.optString("flight_no")}" else ""),
                                        fontSize = 11.5.sp,
                                        color = WwTextMuted
                                    )
                                }
                                Row(Modifier.fillMaxWidth().padding(top = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                                    Text("历史估算 · 不构成保证", fontSize = 11.sp, color = WwTextMuted, modifier = Modifier.weight(1f))
                                    if (applicable) {
                                        WwButton(
                                            if (insightAdopting == id) "正在改单…" else "确认采纳",
                                            onClick = { adoptInsight(s) },
                                            small = true,
                                            enabled = insightAdopting.isEmpty()
                                        )
                                    } else {
                                        Text("当前条件已满足", fontSize = 11.5.sp, color = WwTextMuted)
                                    }
                                }
                            }
                        }
                    }
                }
            }
            TipText("AI 只给出建议，不会自动改单；点「确认采纳」并在系统弹窗确认后，才会通过改单接口更新委托条件。")
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun MainActivity.ForecastSheet(order: OrderItem) {
    WwSheet(title = "📈 AI 时机预测", onClose = { forecastOrder = null }, maxHeightFraction = 0.9f) {
        Text(order.target, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = WwTextSecondary)
        Spacer(Modifier.height(6.dp))
        if (forecastLoading && forecastData == null) {
            LoadingLine("正在基于本地历史报价计算…")
        } else if (forecastError.isNotEmpty()) {
            WwErrorText(forecastError)
        } else if (forecastData != null) {
            val fc = forecastData!!
            Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp)) {
                Row(Modifier.padding(horizontal = 12.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(fc.optIntOrNull("buy_score")?.toString() ?: "—", fontSize = 26.sp, fontWeight = FontWeight.Bold, color = WwPrimaryDark)
                    Spacer(Modifier.width(4.dp))
                    Text("/100 时机评分", fontSize = 12.sp, color = WwTextMuted, modifier = Modifier.weight(1f))
                    Text(fc.optString("recommendation_label", ""), fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = WwPrimary)
                }
            }
            val disclaimer = fc.optStringOrEmpty("disclaimer")
            if (disclaimer.isNotEmpty()) {
                Surface(color = WwWarningSoft, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth().padding(bottom = 7.dp)) {
                    Text("⚠ $disclaimer", fontSize = 12.sp, color = WwWarning, lineHeight = 17.sp, modifier = Modifier.padding(horizontal = 10.dp, vertical = 7.dp))
                }
            }
            val narrative = fc.optStringOrEmpty("narrative")
            if (narrative.isNotEmpty()) Text(narrative, fontSize = 13.sp, color = WwTextSecondary, lineHeight = 19.sp, modifier = Modifier.padding(bottom = 7.dp))

            val explain = explainData
            if (explain != null) {
                InfoBlock("AI 决策解释 · ${explain.optString("stance_label", "")}") {
                    val headline = explain.optStringOrEmpty("headline")
                    if (headline.isNotEmpty()) Text(headline, fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary, lineHeight = 18.sp)
                    explain.stringList("reasons").forEachIndexed { idx, r ->
                        Text("依据 ${idx + 1}：$r", fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp, modifier = Modifier.padding(top = 3.dp))
                    }
                    explain.stringList("risks").forEach { r ->
                        Text("风险提示：$r", fontSize = 12.sp, color = WwWarning, lineHeight = 17.sp, modifier = Modifier.padding(top = 3.dp))
                    }
                    val source = explain.optStringOrEmpty("source")
                    val fallback = explain.optStringOrEmpty("fallback_reason")
                    TipText(
                        "来源：${if (source == "cloud_llm") "云端 AI 叙述（数字事实已校验）" else "本地解释模板"}" +
                            (if (fallback.isNotEmpty()) " · 降级原因：$fallback" else "")
                    )
                }
            }

            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(5.dp), modifier = Modifier.padding(bottom = 8.dp)) {
                val kvs = ArrayList<String>()
                fc.optIntOrNull("current_price")?.let { kvs.add("当前 ¥$it") }
                fc.optIntOrNull("history_low")?.let { kvs.add("历史最低 ¥$it") }
                fc.optIntOrNull("history_median")?.let { kvs.add("历史中位 ¥$it") }
                fc.optIntOrNull("probability_percent")?.let { kvs.add("校准买入时机概率约 $it%") }
                kvs.add("样本 ${fc.optInt("sample_count")} 条 · 置信度 ${fc.optString("confidence", "")}")
                kvs.forEach { k ->
                    Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(50)) {
                        Text(k, fontSize = 11.5.sp, color = WwTextSecondary, modifier = Modifier.padding(horizontal = 9.dp, vertical = 3.dp))
                    }
                }
            }

            val factors = fc.optJSONArray("factors")
            if (factors != null && factors.length() > 0) {
                InfoBlock("评分依据（可解释因子）") {
                    for (i in 0 until factors.length()) {
                        val f = factors.optJSONObject(i) ?: continue
                        Column(Modifier.fillMaxWidth().padding(vertical = 3.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(f.optString("label", ""), fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                                Spacer(Modifier.width(6.dp))
                                Text(f.optString("value", ""), fontSize = 12.sp, color = WwPrimaryDark)
                            }
                            val detail = f.optStringOrEmpty("detail")
                            if (detail.isNotEmpty()) Text(detail, fontSize = 11.5.sp, color = WwTextMuted, lineHeight = 16.sp)
                        }
                    }
                }
            }

            val backtest = fc.optJSONObject("backtest")
            if (backtest != null) {
                InfoBlock("历史回测（滚动一步预测，仅供参考）") {
                    val evaluated = backtest.optInt("evaluated_days", 0)
                    if (evaluated > 0) {
                        val parts = ArrayList<String>()
                        parts.add("评估 $evaluated 天")
                        parts.add("MAE ¥${backtest.optString("mae", "")}")
                        backtest.optDouble("mape_pct").takeIf { !it.isNaN() }?.let { parts.add("MAPE $it%") }
                        val dirAcc = backtest.opt("direction_accuracy")
                        if (dirAcc != null && dirAcc != JSONObject.NULL) {
                            parts.add("方向准确率 ${Math.round(backtest.optDouble("direction_accuracy", 0.0) * 100)}%")
                        }
                        val brier = backtest.opt("brier_score")
                        if (brier != null && brier != JSONObject.NULL) parts.add("Brier ${backtest.optString("brier_score")}")
                        Text(parts.joinToString(" · "), fontSize = 12.sp, color = WwTextSecondary, lineHeight = 18.sp)
                    }
                    TipText(backtest.optStringOrEmpty("note"))
                }
            }

            val nextDays = fc.optJSONArray("forecast_next_days")
            if (nextDays != null && nextDays.length() > 0) {
                InfoBlock("未来 5 天趋势外推（线性回归，仅供参考）") {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        for (i in 0 until nextDays.length()) {
                            val d = nextDays.optJSONObject(i) ?: continue
                            Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(50)) {
                                Text(
                                    "${formatDate(d.optString("date", ""))} · ¥${d.optString("predicted_price", "")}",
                                    fontSize = 11.5.sp,
                                    color = WwTextSecondary,
                                    modifier = Modifier.padding(horizontal = 9.dp, vertical = 3.dp)
                                )
                            }
                        }
                    }
                }
            }
            TipText("模型：${fc.optString("model", "")}（本地统计学习，零网络）；仅提供参考，不会自动改单或下单。")
        }
    }
}

@Composable
internal fun MainActivity.FareProbeSheet(order: OrderItem) {
    WwSheet(title = "🧾 AI 模拟下单核价", onClose = { closeFareProbe() }, maxHeightFraction = 0.92f) {
        Text(order.target, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = WwTextSecondary)
        Spacer(Modifier.height(6.dp))
        if (fareProbeLoading) {
            Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                Row(Modifier.padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
                    CircularProgressIndicator(modifier = Modifier.size(20.dp), strokeWidth = 2.dp, color = WwPrimary)
                    Spacer(Modifier.width(10.dp))
                    Column {
                        Text("正在模拟打开官方下单页核对真实费用…", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                        Text("读取真实票面价 → 观察官方页面 → AI/规则估算", fontSize = 11.5.sp, color = WwTextMuted)
                    }
                }
            }
        } else if (fareProbeError.isNotEmpty()) {
            WwErrorText(fareProbeError)
        } else if (fareProbeResult != null) {
            val r = fareProbeResult!!
            Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp)) {
                Row(Modifier.padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text("最终费用（每人）", fontSize = 11.5.sp, color = WwTextMuted)
                        Row(verticalAlignment = Alignment.Bottom) {
                            Text("¥", fontSize = 15.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                            Text(r.optString("price_per_person", "—"), fontSize = 26.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                        }
                        Text(
                            "共 ${r.optInt("quantity")} 张/人份 · 合计约 ¥${r.optInt("total_price")}" +
                                (if (r.optStringOrEmpty("flight_no").isNotEmpty()) " · ${r.optString("flight_no")}" else ""),
                            fontSize = 12.sp,
                            color = WwTextSecondary
                        )
                    }
                    WwBadge(
                        r.optStringOrEmpty("fare_source_label").ifEmpty { if (r.optBoolean("verified", false)) "已核验" else "估算" },
                        if (r.optBoolean("verified", false)) "green" else "amber"
                    )
                }
            }
            InfoBlock("费用明细（成人/人）") {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                    val items = ArrayList<Pair<String, String>>()
                    items.add("票面价" to "¥${r.optString("ticket_price", "0")}")
                    items.add("机场建设费" to "¥${r.optString("airport_fee", "0")}")
                    items.add("燃油附加费" to "¥${r.optString("fuel_surcharge", "0")}")
                    val tax = r.optIntOrNull("tax")
                    if (tax != null && tax > 0) items.add("境外/其他税费" to "¥$tax")
                    items.forEach { (k, v) ->
                        Row {
                            Text("$k ", fontSize = 12.sp, color = WwTextMuted)
                            Text(v, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                        }
                    }
                }
                val confidenceLabel = when (r.optString("confidence", "")) {
                    "high" -> "高"; "medium" -> "中"; "low" -> "低"; else -> r.optString("confidence", "低")
                }
                TipText(
                    "核价时间 ${r.optString("checked_at_local", "")} · 置信度 $confidenceLabel" +
                        (if (r.optStringOrEmpty("ai_model").isNotEmpty()) " · 模型 ${r.optString("ai_model")}" else "") +
                        (if (r.optBoolean("cached", false)) " · 短时缓存结果" else "")
                )
            }
            if (r.optBoolean("needs_login", false)) {
                Surface(color = WwWarningSoft, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth().padding(bottom = 7.dp)) {
                    Text(
                        "官方下单页要求登录后才能查看精准报价/结算费用；智能体未绕过登录，本次由「${r.optString("fare_source_label", "")}」给出参考结果。",
                        fontSize = 12.sp,
                        color = WwWarning,
                        lineHeight = 17.sp,
                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 7.dp)
                    )
                }
            }
            if (!r.optBoolean("verified", false)) {
                Surface(color = WwPrimarySoft, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth().padding(bottom = 7.dp)) {
                    Text("这是可解释估算，不是官方结算页实测金额；登录后以下单页为准。", fontSize = 12.sp, color = WwPrimaryDark, lineHeight = 17.sp, modifier = Modifier.padding(horizontal = 10.dp, vertical = 7.dp))
                }
            }
            val observation = r.optJSONObject("checkout_observation")
            if (observation != null && observation.optStringOrEmpty("note").isNotEmpty() && !r.optBoolean("verified", false)) {
                Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth().padding(bottom = 7.dp)) {
                    Text(
                        "页面观察：${observation.optString("note")}" +
                            (if (observation.optStringOrEmpty("title").isNotEmpty()) "（${observation.optString("title")}）" else ""),
                        fontSize = 12.sp,
                        color = WwTextSecondary,
                        lineHeight = 17.sp,
                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 7.dp)
                    )
                }
            }
            val breakdown = r.optJSONObject("passenger_breakdown")
            if (breakdown != null) {
                InfoBlock("乘客构成合计（整单）") {
                    val lines = breakdown.optJSONArray("lines")
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        if (lines != null) {
                            for (i in 0 until lines.length()) {
                                val line = lines.optJSONObject(i) ?: continue
                                Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(50)) {
                                    Text(
                                        "${line.optInt("count")} ${line.optString("label")} ¥${line.optInt("subtotal")}",
                                        fontSize = 11.5.sp,
                                        color = WwTextSecondary,
                                        modifier = Modifier.padding(horizontal = 9.dp, vertical = 3.dp)
                                    )
                                }
                            }
                        }
                    }
                    TipText("儿童/婴儿按公开规则比例估算，最终以飞猪官方页面为准。")
                }
            }
            val steps = r.optJSONArray("steps")
            if (steps != null && steps.length() > 0) {
                InfoBlock("智能体核价轨迹") {
                    for (i in 0 until steps.length()) {
                        val s = steps.optJSONObject(i) ?: continue
                        val blocked = s.optString("status", "") == "blocked"
                        val error = s.optString("status", "") == "error"
                        Row(Modifier.fillMaxWidth().padding(vertical = 3.dp), verticalAlignment = Alignment.Top) {
                            Surface(
                                color = when { error -> WwDangerSoft; blocked -> WwWarningSoft; else -> WwPrimarySoft },
                                shape = CircleShape,
                                modifier = Modifier.size(22.dp)
                            ) {
                                Box(contentAlignment = Alignment.Center) {
                                    Text(
                                        s.optString("step", "${i + 1}"),
                                        fontSize = 11.sp,
                                        fontWeight = FontWeight.Bold,
                                        color = when { error -> WwDanger; blocked -> WwWarning; else -> WwPrimaryDark }
                                    )
                                }
                            }
                            Spacer(Modifier.width(8.dp))
                            Column(Modifier.weight(1f)) {
                                Text(fareProbeStepLabel(s.optString("name", "")), fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                                val summary = s.optStringOrEmpty("summary")
                                if (summary.isNotEmpty()) Text(summary, fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp)
                            }
                        }
                    }
                }
            }
            val evidence = r.stringList("evidence")
            if (evidence.isNotEmpty()) {
                Surface(color = WwPrimarySoft, shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth().padding(bottom = 7.dp)) {
                    Text("页面证据：${evidence.joinToString(" ｜ ")}", fontSize = 11.5.sp, color = WwTextSecondary, lineHeight = 16.sp, modifier = Modifier.padding(horizontal = 10.dp, vertical = 7.dp))
                }
            }
            TipText(r.optStringOrEmpty("disclaimer"))
        }
        Row(Modifier.fillMaxWidth().padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            WwButton("关闭", onClick = { closeFareProbe() }, modifier = Modifier.weight(1f), kind = WwButtonKind.GHOST)
            WwButton(
                if (fareProbeLoading) "核价中…" else "重新核价",
                onClick = { openFareProbe(order, true) },
                modifier = Modifier.weight(1.5f),
                enabled = !fareProbeLoading
            )
        }
    }
}

private fun fareProbeStepLabel(name: String): String = when (name) {
    "plan" -> "规划核价步骤"
    "resolve_quote" -> "定位真实报价"
    "inspect_quote" -> "读取票面价"
    "probe_checkout" -> "打开官方下单页"
    "estimate_fees" -> "费用核验/估算"
    "provider_final" -> "数据源结算价"
    "final" -> "核价结论"
    else -> name.ifEmpty { "核价步骤" }
}

@Composable
internal fun MainActivity.AlternativesSheet(order: OrderItem) {
    WwSheet(title = "🧭 Pareto 组合备选", onClose = { altOrder = null }, maxHeightFraction = 0.9f) {
        Text("${order.target} · 基于本地历史快照的往返/日期组合优化（不自动下单）", fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp)
        Spacer(Modifier.height(6.dp))
        if (altLoading && altData == null) {
            LoadingLine("正在计算 Pareto 前沿与邻近日期价差…")
        } else if (altError.isNotEmpty()) {
            WwErrorText(altError)
        } else if (altData != null) {
            val data = altData!!
            val disclaimer = data.optStringOrEmpty("disclaimer")
            if (disclaimer.isNotEmpty()) {
                Text(disclaimer, fontSize = 12.sp, color = WwTextSecondary, lineHeight = 18.sp, modifier = Modifier.padding(bottom = 6.dp))
            }
            val candidates = data.optJSONArray("candidates")
            if (candidates == null || candidates.length() == 0) {
                EmptyLine("暂无足够历史报价快照，等待真实巡检累积后即可生成备选。")
            } else {
                val pareto = data.optJSONArray("pareto")
                if (pareto != null && pareto.length() > 0) {
                    InfoBlock("Pareto 前沿（价格 × 时长，越省越短）") {
                        for (i in 0 until pareto.length()) {
                            val c = pareto.optJSONObject(i) ?: continue
                            AltRow(
                                title = "${c.optString("flight_no", "")} · ${c.optString("airline", "")}",
                                subtitle = buildString {
                                    append(formatDate(c.optString("date", "")))
                                    append(" ${c.optString("depart_time", "")}")
                                    val dur = c.optIntOrNull("duration_min")
                                    if (dur != null) append(" · $dur 分钟")
                                    if (c.optStringOrEmpty("arr_time").isNotEmpty()) append(" 到达 ${c.optString("arr_time")}")
                                },
                                price = "¥${c.optString("price", "")}",
                                subPrice = ""
                            )
                        }
                    }
                }
                val slots = data.optJSONObject("by_time_slot")
                if (slots != null && slots.length() > 0) {
                    InfoBlock("时段最优备选") {
                        val keys = slots.keys()
                        while (keys.hasNext()) {
                            val s = slots.optJSONObject(keys.next()) ?: continue
                            AltRow(
                                title = s.optString("label", ""),
                                subtitle = "${s.optString("flight_no", "")} · ${formatDate(s.optString("date", ""))} ${s.optString("depart_time", "")}" +
                                    (s.optIntOrNull("duration_min")?.let { " · $it 分钟" } ?: ""),
                                price = "¥${s.optString("price", "")}",
                                subPrice = ""
                            )
                        }
                    }
                }
                val nearby = data.optJSONArray("nearby_dates")
                if (nearby != null && nearby.length() > 0) {
                    InfoBlock("邻近日期价差（±2 天）") {
                        for (i in 0 until nearby.length()) {
                            val d = nearby.optJSONObject(i) ?: continue
                            val delta = d.optIntOrNull("delta_vs_base")
                            AltRow(
                                title = "${formatDate(d.optString("date", ""))} · ${d.optString("flight_no", "")}",
                                subtitle = d.optString("depart_time", "") + (d.optIntOrNull("duration_min")?.let { " · $it 分钟" } ?: ""),
                                price = "¥${d.optString("min_price", "")}",
                                subPrice = when {
                                    delta == null -> "—"
                                    delta == 0 -> "持平"
                                    delta > 0 -> "贵 ¥$delta"
                                    else -> "便宜 ¥${-delta}"
                                },
                                subPriceColor = when {
                                    delta == null || delta == 0 -> WwTextMuted
                                    delta > 0 -> WwDanger
                                    else -> WwSuccess
                                }
                            )
                        }
                    }
                }
                TipText("共使用 ${data.optInt("snapshots_used")} 条历史快照 · 历史窗口 ${data.optInt("history_days")} 天 · 字段缺失时仅展示可得信息")
            }
        }
        Row(Modifier.fillMaxWidth().padding(top = 10.dp)) {
            WwButton("关闭", onClick = { altOrder = null }, modifier = Modifier.fillMaxWidth(), kind = WwButtonKind.GHOST)
        }
    }
}

@Composable
private fun AltRow(title: String, subtitle: String, price: String, subPrice: String, subPriceColor: Color = WwTextMuted) {
    Surface(color = Color.White, shape = RoundedCornerShape(10.dp), border = BorderStroke(1.dp, WwBorder), modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp)) {
        Row(Modifier.padding(horizontal = 10.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(title, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                Text(subtitle, fontSize = 12.sp, color = WwTextMuted, lineHeight = 17.sp)
            }
            Column(horizontalAlignment = Alignment.End) {
                Text(price, fontSize = 13.5.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                if (subPrice.isNotEmpty()) Text(subPrice, fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, color = subPriceColor)
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun MainActivity.TripPlanSheet(order: OrderItem) {
    WwSheet(title = "🧭 AI 行程规划", onClose = { tripOrder = null }, maxHeightFraction = 0.92f) {
        Text(order.target, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = WwTextSecondary)
        Spacer(Modifier.height(8.dp))
        Surface(color = Color(0xFFFAFBFC), shape = RoundedCornerShape(12.dp), border = BorderStroke(1.dp, WwBorder), modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(11.dp)) {
                WwField(
                    "",
                    tripNotes,
                    { if (it.length <= 500) tripNotes = it },
                    modifier = Modifier.fillMaxWidth(),
                    placeholder = "补充备注：住哪里、和谁去、想吃什么…（可选）",
                    singleLine = false,
                    minLines = 2
                )
                Spacer(Modifier.height(6.dp))
                Row(Modifier.fillMaxWidth().horizontalScroll(androidx.compose.foundation.rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                    WwButton("📷 上传截图", onClick = { launchImagePicker?.invoke("trip") }, kind = WwButtonKind.GHOST, small = true)
                    if (tripImageName.isNotEmpty()) {
                        Text(tripImageName, fontSize = 11.5.sp, color = WwTextSecondary)
                        WwLinkButton("移除", onClick = { tripImageBase64 = ""; tripImageName = "" }, color = WwDanger, fontSize = 11.5.sp)
                    }
                    WwButton(
                        if (tripLoading) "AI 规划中…" else "生成 AI 行程规划",
                        onClick = { generateTripPlan() },
                        small = true,
                        enabled = !tripLoading
                    )
                }
            }
        }
        WwErrorText(tripError)
        Spacer(Modifier.height(8.dp))
        if (tripLoading && tripPlan == null) {
            LoadingLine("正在规划…")
        } else if (tripPlan != null) {
            val wrapper = tripPlan!!
            val plan = wrapper.optJSONObject("plan") ?: wrapper
            val facts = wrapper.optJSONObject("facts") ?: JSONObject()
            val source = plan.optStringOrEmpty("source")
            val model = plan.optStringOrEmpty("model")
            Surface(color = WwPrimarySoft, shape = RoundedCornerShape(50)) {
                Text(
                    "${SOURCE_LABELS[source] ?: source.ifEmpty { "本地规划" }} · $model" + if (wrapper.optBoolean("image_used", false)) " · 已识别图片" else "",
                    fontSize = 11.5.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = WwPrimaryDark,
                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 3.dp)
                )
            }
            Spacer(Modifier.height(7.dp))
            val summary = plan.optStringOrEmpty("summary")
            if (summary.isNotEmpty()) Text(summary, fontSize = 13.sp, color = WwTextSecondary, lineHeight = 19.sp, modifier = Modifier.padding(bottom = 6.dp))

            val factParts = ArrayList<String>()
            facts.optStringOrEmpty("flight_no").takeIf { it.isNotEmpty() }?.let { factParts.add("航班 $it") }
            facts.optStringOrEmpty("depart_time").takeIf { it.isNotEmpty() }?.let { factParts.add("起飞 $it") }
            val weatherRaw = facts.opt("weather")
            val weatherText = when (weatherRaw) {
                null, JSONObject.NULL -> ""
                is JSONObject -> weatherRaw.optStringOrEmpty("brief")
                else -> weatherRaw.toString()
            }
            weatherText.takeIf { it.isNotEmpty() }?.let { factParts.add("天气 $it") }
            facts.optStringOrEmpty("distance_km").takeIf { it.isNotEmpty() }?.let { factParts.add("直线距离约 $it km") }
            if (factParts.isNotEmpty()) {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(5.dp), modifier = Modifier.padding(bottom = 5.dp)) {
                    factParts.forEach { k ->
                        Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(50)) {
                            Text(k, fontSize = 11.5.sp, color = WwTextSecondary, modifier = Modifier.padding(horizontal = 9.dp, vertical = 3.dp))
                        }
                    }
                }
            }
            val mapNote = facts.optStringOrEmpty("map_note")
            if (mapNote.isNotEmpty()) TipText(mapNote)
            val liveIntel = facts.optJSONObject("live_intel")
            val liveSources = liveIntel?.stringList("sources") ?: emptyList()
            if (liveSources.isNotEmpty()) TipText("已接入实时情报：${liveSources.joinToString(" · ")}")
            val imageNote = wrapper.optStringOrEmpty("image_note")
            if (imageNote.isNotEmpty()) Text(imageNote, fontSize = 12.sp, color = WwWarning, lineHeight = 17.sp, modifier = Modifier.padding(top = 4.dp))

            val timeline = plan.optJSONArray("timeline")
            if (timeline != null && timeline.length() > 0) {
                Spacer(Modifier.height(6.dp))
                InfoBlock("行程时间线") {
                    for (i in 0 until timeline.length()) {
                        val item = timeline.optJSONObject(i) ?: continue
                        Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.Top) {
                            Text(item.optString("time", ""), fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = WwPrimaryDark, modifier = Modifier.width(52.dp))
                            Column(Modifier.weight(1f)) {
                                Text(item.optString("title", ""), fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = WwTextPrimary)
                                val detail = item.optStringOrEmpty("detail")
                                if (detail.isNotEmpty()) Text(detail, fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp)
                            }
                        }
                    }
                }
            }
            val tips = plan.stringList("tips")
            if (tips.isNotEmpty()) {
                InfoBlock("AI 建议") {
                    tips.forEach { t -> Text("· $t", fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp, modifier = Modifier.padding(vertical = 2.dp)) }
                }
            }
            val checks = plan.stringList("checklist_additions")
            if (checks.isNotEmpty()) {
                InfoBlock("建议加入出行清单") {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        checks.forEach { c ->
                            Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(50)) {
                                Text("＋ $c", fontSize = 11.5.sp, color = WwTextSecondary, modifier = Modifier.padding(horizontal = 9.dp, vertical = 3.dp))
                            }
                        }
                    }
                }
            }
            TipText(wrapper.optStringOrEmpty("disclaimer"))
        } else if (!tripLoading) {
            EmptyLine("还没有行程规划，填写备注或上传截图后点「生成 AI 行程规划」")
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun MainActivity.IntelSheet(order: OrderItem) {
    WwSheet(title = "🛰️ 实时出行情报", onClose = { intelOrder = null }, maxHeightFraction = 0.9f) {
        Text("${order.target} · 免 Key / 复用已有 Key 公开数据源", fontSize = 12.5.sp, color = WwTextSecondary, lineHeight = 18.sp)
        Spacer(Modifier.height(6.dp))
        if (intelLoading && intelData == null) {
            LoadingLine("正在查询天气、机场气象与地面交通…")
        } else if (intelError.isNotEmpty()) {
            WwErrorText(intelError)
        } else if (intelData != null) {
            val intel = intelData!!
            val sources = intel.stringList("sources")
            Surface(color = WwPrimarySoft, shape = RoundedCornerShape(50)) {
                Text(
                    "来源：${sources.joinToString(" · ").ifEmpty { "公开数据源" }}",
                    fontSize = 11.5.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = WwPrimaryDark,
                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 3.dp)
                )
            }
            Spacer(Modifier.height(8.dp))
            val dest = intel.optJSONObject("destination") ?: JSONObject()
            val origin = intel.optJSONObject("origin") ?: JSONObject()
            val weather = dest.optJSONObject("weather") ?: JSONObject()
            val forecast = weather.optJSONObject("forecast") ?: JSONObject()
            val air = weather.optJSONObject("air_quality") ?: JSONObject()
            InfoBlock("目的地天气与空气") {
                val parts = ArrayList<String>()
                dest.optStringOrEmpty("city").takeIf { it.isNotEmpty() }?.let { parts.add("目的地 $it") }
                weather.optStringOrEmpty("brief").takeIf { it.isNotEmpty() }?.let { parts.add("天气 $it") }
                forecast.opt("precipitation_probability")?.takeIf { it != JSONObject.NULL }?.let { parts.add("降水概率 $it%") }
                forecast.opt("wind_speed_max")?.takeIf { it != JSONObject.NULL }?.let { parts.add("风速 $it km/h") }
                if (parts.isNotEmpty()) {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        parts.forEach { p ->
                            Surface(color = WwBackgroundSoft, shape = RoundedCornerShape(50)) {
                                Text(p, fontSize = 11.5.sp, color = WwTextSecondary, modifier = Modifier.padding(horizontal = 9.dp, vertical = 3.dp))
                            }
                        }
                    }
                }
                val pm = air.opt("pm2_5")?.takeIf { it != JSONObject.NULL }
                val aqi = air.opt("us_aqi")?.takeIf { it != JSONObject.NULL }
                if (pm != null || aqi != null) {
                    TipText("空气质量：PM2.5 ${pm ?: "—"} · US AQI ${aqi ?: "—"}（${air.optString("level", "未知")}）")
                }
                if (weather.optStringOrEmpty("brief").isEmpty() && pm == null) {
                    TipText("暂未获取到目的地天气（可能超出预报范围或数据源暂不可用）")
                }
            }
            val destAirport = dest.optJSONObject("airport") ?: JSONObject()
            val metar = dest.optJSONObject("metar") ?: JSONObject()
            val taf = dest.optJSONObject("taf") ?: JSONObject()
            val flightStatus = intel.optJSONObject("flight_status") ?: JSONObject()
            if (destAirport.optStringOrEmpty("name").isNotEmpty() || metar.optStringOrEmpty("raw").isNotEmpty() || taf.optStringOrEmpty("raw").isNotEmpty() || flightStatus.opt("count") != null) {
                InfoBlock("机场与航空气象") {
                    val airportName = destAirport.optStringOrEmpty("name")
                    if (airportName.isNotEmpty()) {
                        val iata = destAirport.optStringOrEmpty("iata")
                        val icao = destAirport.optStringOrEmpty("icao")
                        val destLocal = dest.optJSONObject("local_time")?.optStringOrEmpty("local_time") ?: ""
                        val originLocal = origin.optJSONObject("local_time")?.optStringOrEmpty("local_time") ?: ""
                        Text(
                            airportName +
                                (if (iata.isNotEmpty()) "（$iata${if (icao.isNotEmpty()) " / $icao" else ""}）" else "") +
                                (if (destLocal.isNotEmpty()) " · 当地 $destLocal" else "") +
                                (if (originLocal.isNotEmpty()) " · 出发地当地 $originLocal" else ""),
                            fontSize = 12.sp,
                            color = WwTextSecondary,
                            lineHeight = 17.sp
                        )
                    }
                    val metarRaw = metar.optStringOrEmpty("raw")
                    if (metarRaw.isNotEmpty()) {
                        Surface(color = WwPrimarySoft, shape = RoundedCornerShape(8.dp), modifier = Modifier.fillMaxWidth().padding(top = 4.dp)) {
                            Text("METAR $metarRaw", fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp, modifier = Modifier.padding(horizontal = 9.dp, vertical = 7.dp))
                        }
                    }
                    val tafRaw = taf.optStringOrEmpty("raw")
                    if (tafRaw.isNotEmpty()) {
                        Surface(color = WwPrimarySoft, shape = RoundedCornerShape(8.dp), modifier = Modifier.fillMaxWidth().padding(top = 4.dp)) {
                            Text("TAF $tafRaw", fontSize = 12.sp, color = WwTextSecondary, lineHeight = 17.sp, modifier = Modifier.padding(horizontal = 9.dp, vertical = 7.dp))
                        }
                    }
                    val count = flightStatus.opt("count")?.takeIf { it != JSONObject.NULL }
                    if (count != null) {
                        val states = flightStatus.optJSONArray("states")
                        val example = if (states != null && states.length() > 0) {
                            val first = states.optJSONObject(0)
                            first?.optStringOrEmpty("callsign")?.ifEmpty { first.optStringOrEmpty("icao24") } ?: ""
                        } else ""
                        TipText("附近航班动态：$count 架" + if (example.isNotEmpty()) " · 如 $example" else "")
                    }
                }
            }
            val transfer = intel.optJSONObject("ground_transfer") ?: JSONObject()
            val route = transfer.optJSONObject("route")
            if (route != null && route.opt("distance_km") != null && route.opt("distance_km") != JSONObject.NULL) {
                InfoBlock("机场 ↔ 市区接驳") {
                    Text(
                        "${transfer.optStringOrEmpty("city")} 机场到市区约 ${route.opt("distance_km")} km" +
                            (route.opt("duration_minutes")?.takeIf { it != JSONObject.NULL }?.let { " · 驾车约 $it 分钟" } ?: "") +
                            "（${route.optStringOrEmpty("source_label").ifEmpty { "高德地图" }}，实时路况以实际为准）",
                        fontSize = 12.sp,
                        color = WwTextSecondary,
                        lineHeight = 17.sp
                    )
                }
            }
            val holiday = intel.optJSONObject("holiday")
            if (holiday != null && holiday.optStringOrEmpty("date").isNotEmpty()) {
                InfoBlock("节假日提示") {
                    Text(
                        "${holiday.optString("date", "")} · ${holiday.optStringOrEmpty("local_name").ifEmpty { holiday.optStringOrEmpty("name") }}（${holiday.optStringOrEmpty("source_label").ifEmpty { "Nager.Date" }}）",
                        fontSize = 12.sp,
                        color = WwTextSecondary,
                        lineHeight = 17.sp
                    )
                }
            }
            val fx = intel.optJSONObject("fx")
            if (fx != null && fx.opt("rate") != null && fx.opt("rate") != JSONObject.NULL) {
                InfoBlock("汇率参考") {
                    Text(
                        "1 ${fx.optStringOrEmpty("base")} ≈ ${fx.opt("rate")} ${fx.optStringOrEmpty("quote")}" +
                            (fx.opt("converted")?.takeIf { it != JSONObject.NULL }?.let { " · ${fx.opt("amount")} ${fx.optStringOrEmpty("base")} ≈ $it ${fx.optStringOrEmpty("quote")}" } ?: "") +
                            "（${fx.optStringOrEmpty("source_label").ifEmpty { fx.optStringOrEmpty("source") }}）",
                        fontSize = 12.sp,
                        color = WwTextSecondary,
                        lineHeight = 17.sp
                    )
                }
            }
            TipText(intel.optStringOrEmpty("disclaimer").ifEmpty { "外部公开信息仅作行程辅助，请以官方最新发布为准" })
        } else if (!intelLoading) {
            EmptyLine("暂无实时情报")
        }
    }
}
