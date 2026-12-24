package com.wingwatch.app

import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/* ---------- 日期工具（仅用 API 24 可用的 java.util 日期类，不依赖 java.time） ---------- */

private val DATE_FMT: ThreadLocal<SimpleDateFormat> =
    ThreadLocal.withInitial { SimpleDateFormat("yyyy-MM-dd", Locale.US) }
private val UTC_FMT: ThreadLocal<SimpleDateFormat> =
    ThreadLocal.withInitial {
        SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US).apply {
            timeZone = TimeZone.getTimeZone("UTC")
        }
    }
private val LOCAL_DATETIME_FMT: ThreadLocal<SimpleDateFormat> =
    ThreadLocal.withInitial { SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US) }

internal fun todayIso(): String = DATE_FMT.get()!!.format(Date())

internal fun addDaysIso(iso: String, days: Int): String {
    val cal = Calendar.getInstance()
    return try {
        cal.time = DATE_FMT.get()!!.parse(iso) ?: Date()
        cal.add(Calendar.DAY_OF_MONTH, days)
        DATE_FMT.get()!!.format(cal.time)
    } catch (_: Exception) {
        ""
    }
}

internal fun diffDaysIso(startIso: String, endIso: String): Int {
    return try {
        val a = DATE_FMT.get()!!.parse(startIso)?.time ?: return 0
        val b = DATE_FMT.get()!!.parse(endIso)?.time ?: return 0
        Math.round((b - a) / 86400000.0).toInt()
    } catch (_: Exception) {
        0
    }
}

internal fun validUntilToUtcIso(dateStr: String): String? {
    if (dateStr.isBlank()) return null
    val cal = Calendar.getInstance()
    val parsed = try {
        DATE_FMT.get()!!.parse(dateStr)
    } catch (_: Exception) {
        null
    } ?: throw IllegalArgumentException("有效期格式不正确")
    cal.time = parsed
    cal.set(Calendar.HOUR_OF_DAY, 23)
    cal.set(Calendar.MINUTE, 59)
    cal.set(Calendar.SECOND, 59)
    cal.set(Calendar.MILLISECOND, 0)
    if (cal.timeInMillis <= System.currentTimeMillis()) {
        throw IllegalArgumentException("有效期必须晚于当前时间")
    }
    return UTC_FMT.get()!!.format(cal.time)
}

internal fun localDateFromUtcIso(iso: String?): String {
    if (iso.isNullOrBlank()) return ""
    return try {
        // 后端返回的 valid_until_utc 为 UTC（可能带 Z/微秒/时区偏移）；按 UTC 解析后转成设备本地日期。
        val clean = iso.trim().replace(' ', 'T')
        val cut = clean.take(19)
        val sdf = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).apply {
            timeZone = TimeZone.getTimeZone("UTC")
        }
        val parsed = sdf.parse(cut) ?: return ""
        DATE_FMT.get()!!.format(parsed)
    } catch (_: Exception) {
        ""
    }
}

internal fun formatDate(dateStr: String?, fallback: String = ""): String {
    if (dateStr.isNullOrBlank()) return fallback
    val m = Regex("""^(\d{4})-(\d{2})-(\d{2})""").find(dateStr) ?: return dateStr
    val month = (m.groupValues[2].toIntOrNull() ?: return dateStr)
    val day = (m.groupValues[3].toIntOrNull() ?: return dateStr)
    return "${month}月${day}日"
}

internal fun formatCountdown(seconds: Int): String {
    val s = maxOf(0, seconds)
    return String.format(Locale.US, "%02d:%02d", s / 60, s % 60)
}

internal fun tripDaysText(days: Int): String = when {
    days == 0 -> "今天出发"
    days == 1 -> "明天出发"
    else -> "还有 $days 天出发"
}

/* ---------- 状态 / 条件 / 选项文案（与 Web 端 utils/order.js、StatusBadge 对齐） ---------- */

internal val TIME_LABELS = mapOf("早" to "早班", "午" to "午间", "晚" to "晚班", "红眼" to "凌晨/红眼")
internal val CABIN_LABELS = mapOf("economy" to "经济舱", "business" to "商务舱", "first" to "头等舱")
internal val SOURCE_LABELS = mapOf(
    "cloud_llm" to "云端大模型",
    "cloud_vision" to "云端多模态",
    "local_model" to "本地端侧模型",
    "rules" to "规则兜底",
    "none" to "未识别"
)

internal val CITY_OPTIONS = listOf(
    "福州", "成都", "北京", "上海", "广州", "深圳", "杭州", "重庆", "西安", "厦门",
    "昆明", "南京", "武汉", "长沙", "青岛", "三亚", "海口", "天津", "郑州", "济南",
    "大连", "沈阳", "哈尔滨", "长春", "贵阳", "南宁", "兰州", "太原", "乌鲁木齐",
    "呼和浩特", "银川", "西宁", "南昌", "合肥", "石家庄", "宁波", "温州", "珠海",
    "无锡", "桂林", "丽江", "泉州", "揭阳", "绵阳", "泸州", "宜宾", "南充", "万州",
    "香港", "澳门", "台北", "东京", "大阪", "首尔", "新加坡", "曼谷", "吉隆坡",
    "伦敦", "巴黎", "法兰克福", "纽约", "洛杉矶", "悉尼", "墨尔本", "迪拜"
)
internal val AIRLINE_OPTIONS = listOf(
    "国航", "东航", "南航", "海航", "川航", "厦航", "深航", "山航", "吉祥", "春秋",
    "奥凯", "天津航空", "首都航空", "西部航空", "成都航空", "长龙航空"
)
internal val TIME_OPTIONS = listOf(
    "" to "不限时段", "早" to "早班（05–12 点）", "午" to "午间（12–16 点）",
    "晚" to "晚班（16–24 点）", "红眼" to "凌晨/红眼（00–05 点）"
)
internal val CABIN_OPTIONS = listOf(
    "" to "不限舱等", "economy" to "经济舱", "business" to "商务舱", "first" to "头等舱"
)
internal val FARE_TIER_OPTIONS = listOf(
    "" to "不限票价档位",
    "economy_full" to "经济舱全价档",
    "economy_standard" to "经济舱标准/折扣档",
    "economy_discount" to "经济舱特价档",
    "business_flex" to "商务舱（灵活）",
    "first_flex" to "头等舱（灵活）",
    "basic" to "特价基础档（不可退改）"
)
internal val AIRLINE_SELECT_OPTIONS = listOf("" to "不限航司") + AIRLINE_OPTIONS.map { it to it }

internal fun orderStatusLabel(status: String): String = when (status) {
    "draft" -> "待确认"
    "watching" -> "盯着中"
    "triggered" -> "等你确认"
    "executing" -> "处理中"
    "awaiting_payment" -> "待付款"
    "executed" -> "已订好"
    "expired" -> "已到期"
    "cancelled" -> "已取消"
    else -> status
}

internal fun badgeLabel(status: String): String = when (status) {
    "draft" -> "待确认"
    "watching" -> "盯着中"
    "triggered" -> "等你确认"
    "executing" -> "处理中"
    "awaiting_payment" -> "待付款"
    "executed" -> "已订好"
    "expired" -> "已到期"
    "cancelled" -> "已取消"
    "pending" -> "等你确认"
    "confirmed" -> "已确认"
    "rejected" -> "不要了"
    "created" -> "新建委托"
    "activated" -> "开始盯了"
    "matched" -> "蹲到了"
    "notified" -> "已通知"
    "updated" -> "已更新"
    "price_locked" -> "已锁价"
    "payment_confirmed" -> "已付款"
    "payment_abandoned" -> "没付款"
    "blocked" -> "已拦下"
    "execution_failed" -> "下单没成"
    "card_expired" -> "超时放下"
    "payment_change_notice" -> "报价有变"
    "payment_expiring" -> "待付款催办"
    "trip_reminder" -> "出行提醒"
    "data_deleted" -> "已清理数据"
    else -> status
}

internal fun badgeTone(status: String): String = when (status) {
    "watching", "executed", "confirmed", "payment_confirmed", "activated", "price_locked" -> "blue"
    "triggered", "executing", "awaiting_payment", "pending", "card_expired",
    "payment_change_notice", "payment_expiring" -> "amber"
    "matched", "notified", "updated", "trip_reminder" -> "blue"
    "blocked", "execution_failed", "data_deleted" -> "red"
    else -> ""
}

internal fun orderBadgeStatus(order: OrderItem): String = order.status

internal fun conditionLabel(key: String): String = when (key) {
    "route" -> "航线"
    "round_trip" -> "往返"
    "date" -> "出发日期"
    "date_start" -> "日期窗口起"
    "date_end" -> "日期窗口止"
    "back_route" -> "回程航线"
    "back_date" -> "回程日期"
    "back_date_start" -> "回程窗口起"
    "back_date_end" -> "回程窗口止"
    "legs" -> "多程行程"
    "time_pref" -> "时段偏好"
    "direct_only" -> "只看直飞"
    "cabin" -> "舱等"
    "airline" -> "航司"
    "flight_no" -> "航班号"
    "arrive_before" -> "最晚到达"
    "max_duration_hours" -> "最长总时长"
    "min_checked_baggage_kg" -> "免费托运行李额"
    "refundable" -> "可退票"
    "changeable" -> "可改签"
    "fare_tier" -> "票价档位"
    "adults" -> "成人"
    "children" -> "儿童"
    "infants" -> "婴儿"
    "budget_scope" -> "预算口径"
    "priority" -> "优先级"
    "route_region" -> "航线区域"
    "quiet_start" -> "免打扰开始(点)"
    "quiet_end" -> "免打扰结束(点)"
    "notify_external" -> "允许站外提醒"
    "live_only" -> "仅真实数据"
    else -> key
}

internal fun formatConditionValue(key: String, raw: String?): String {
    if (raw.isNullOrEmpty()) return "—"
    return when (key) {
        "time_pref" -> TIME_LABELS[raw] ?: raw
        "cabin" -> CABIN_LABELS[raw] ?: raw
        "direct_only" -> if (raw == "true") "只看直飞" else "不限"
        "round_trip" -> if (raw == "1" || raw == "true") "往返" else raw
        "live_only" -> if (raw == "true") "是（真实飞猪数据）" else raw
        "date", "date_start", "date_end", "back_date", "back_date_start", "back_date_end" -> formatDate(raw, "—")
        "flight_no" -> raw.replace(",", "、")
        "arrive_before" -> "$raw 前到达"
        "max_duration_hours" -> "全程 ≤$raw 小时"
        "min_checked_baggage_kg" -> "免费托运 ≥${raw}kg"
        "refundable", "changeable" -> if (raw == "true") "要求" else "不限"
        "fare_tier" -> FARE_TIER_OPTIONS.firstOrNull { it.first == raw }?.second ?: raw
        "adults", "children", "infants" -> "$raw 人"
        "budget_scope" -> if (raw == "total") "整单总预算" else "按张预算"
        "priority" -> if (raw == "high") "高优先级" else "普通"
        "route_region" -> when (raw) {
            "domestic" -> "国内"
            "hongkong_macau" -> "港澳"
            "taiwan" -> "台湾"
            "international" -> "国际"
            else -> raw
        }
        "quiet_start", "quiet_end" -> "$raw 点"
        "notify_external" -> if (raw == "false") "仅站内提醒" else "允许站外提醒"
        else -> raw
    }
}

internal fun prefParts(c: JSONObject): List<String> {
    val parts = ArrayList<String>()
    val timePref = c.optStringOrEmpty("time_pref")
    if (timePref.isNotEmpty()) parts.add(TIME_LABELS[timePref] ?: timePref)
    if (c.optStringOrEmpty("direct_only") == "true") parts.add("只看直飞")
    val cabin = c.optStringOrEmpty("cabin")
    if (cabin.isNotEmpty()) parts.add(CABIN_LABELS[cabin] ?: cabin)
    val airline = c.optStringOrEmpty("airline")
    if (airline.isNotEmpty()) parts.add(airline)
    val flightNo = c.optStringOrEmpty("flight_no")
    if (flightNo.isNotEmpty()) parts.add(flightNo.replace(",", "、"))
    val arriveBefore = c.optStringOrEmpty("arrive_before")
    if (arriveBefore.isNotEmpty()) parts.add("$arriveBefore 前到")
    val maxDuration = c.optStringOrEmpty("max_duration_hours")
    if (maxDuration.isNotEmpty()) parts.add("全程≤${maxDuration}小时")
    val baggage = c.optStringOrEmpty("min_checked_baggage_kg")
    if (baggage.isNotEmpty()) parts.add("托运≥${baggage}kg")
    if (c.optStringOrEmpty("refundable") == "true") parts.add("可退票")
    if (c.optStringOrEmpty("changeable") == "true") parts.add("可改签")
    val adults = c.optStringOrEmpty("adults")
    val children = c.optStringOrEmpty("children")
    val infants = c.optStringOrEmpty("infants")
    if (adults.isNotEmpty() || children.isNotEmpty() || infants.isNotEmpty()) {
        val a = adults.toIntOrNull() ?: 1
        val ch = children.toIntOrNull() ?: 0
        val inf = infants.toIntOrNull() ?: 0
        if (a != 1 || ch > 0 || inf > 0) {
            val sb = StringBuilder("${a}成人")
            if (ch > 0) sb.append("+${ch}儿童")
            if (inf > 0) sb.append("+${inf}婴儿")
            parts.add(sb.toString())
        }
    }
    return parts
}

internal fun orderMeta(o: OrderItem): String {
    val c = o.rawConditions
    val parts = ArrayList<String>()
    val legs = c.optJSONArray("legs")
    if (legs != null && legs.length() >= 2) {
        for (i in 0 until legs.length()) {
            val leg = legs.optJSONObject(i) ?: continue
            val route = leg.optString("route", "—")
            val dates = leg.optString("date", "").takeIf { it.isNotEmpty() }
                ?: "${formatDate(leg.optString("date_start", ""), "—")}–${formatDate(leg.optString("date_end", ""), "—")}"
            parts.add("第${i + 1}程 $route $dates")
        }
    } else if (c.optStringOrEmpty("round_trip") == "1") {
        val out = c.optStringOrEmpty("date").takeIf { it.isNotEmpty() }
            ?: "${formatDate(c.optStringOrEmpty("date_start"), "—")}–${formatDate(c.optStringOrEmpty("date_end"), "—")}"
        val back = c.optStringOrEmpty("back_date").takeIf { it.isNotEmpty() }
            ?: "${formatDate(c.optStringOrEmpty("back_date_start"), "—")}–${formatDate(c.optStringOrEmpty("back_date_end"), "—")}"
        parts.add("去 $out")
        parts.add("回 $back")
    } else if (c.optStringOrEmpty("date_start").isNotEmpty() && c.optStringOrEmpty("date_end").isNotEmpty()) {
        parts.add("${formatDate(c.optStringOrEmpty("date_start"))}–${formatDate(c.optStringOrEmpty("date_end"))} 任一天")
    } else if (c.optStringOrEmpty("date").isNotEmpty()) {
        parts.add(formatDate(c.optStringOrEmpty("date")))
    }
    parts.addAll(prefParts(c))
    parts.add("${o.quantity} 张")
    if (o.budgetMax != null) parts.add("预算 ¥${o.budgetMax}")
    if (o.validUntilLocal.isNotEmpty()) parts.add("至 ${o.validUntilLocal}")
    return parts.joinToString(" · ")
}

/* ---------- 回执文案与摘要（对齐 Web 端 receiptSummary / StatusBadge） ---------- */

internal fun formatChanges(changes: JSONObject?): String {
    if (changes == null || changes.length() == 0) return ""
    val labels = mapOf(
        "budget_max" to "预算", "quantity" to "数量", "date" to "出发日", "date_start" to "起始日",
        "date_end" to "结束日", "time_pref" to "时段", "direct_only" to "直飞", "cabin" to "舱等",
        "airline" to "航司", "flight_no" to "航班号", "valid_until" to "有效期", "back_date" to "回程",
        "quiet_start" to "免打扰开始", "quiet_end" to "免打扰结束", "notify_external" to "站外提醒",
        "arrive_before" to "最晚到达", "max_duration_hours" to "最长总时长(小时)",
        "min_checked_baggage_kg" to "免费托运行李额(kg)", "refundable" to "可退票", "changeable" to "可改签",
        "fare_tier" to "票价档位", "back_date_start" to "回程起始日", "back_date_end" to "回程结束日",
        "adults" to "成人数", "children" to "儿童数", "infants" to "婴儿数", "budget_scope" to "预算口径"
    )
    fun fmt(key: String, value: Any?): String {
        if (value == null || value == JSONObject.NULL) return "不限"
        val s = value.toString()
        return when (key) {
            "direct_only" -> if (s == "true") "只看直飞" else s
            "cabin" -> CABIN_LABELS[s] ?: s
            "time_pref" -> TIME_LABELS[s] ?: s
            "budget_max" -> "¥$s"
            else -> s
        }
    }
    val parts = ArrayList<String>()
    val keys = changes.keys()
    while (keys.hasNext()) {
        val key = keys.next()
        val raw = changes.opt(key)
        val label = labels[key] ?: key
        if (raw is JSONArray && raw.length() >= 2) {
            parts.add("$label ${fmt(key, raw.opt(0))} → ${fmt(key, raw.opt(1))}")
        } else {
            parts.add("$label ${fmt(key, raw)}")
        }
    }
    return parts.joinToString("；")
}

internal fun formatPaymentProof(proof: JSONObject?): String {
    if (proof == null) return ""
    val labels = mapOf(
        "order_no_and_amount" to "订单号与金额已核对",
        "order_no_format" to "订单号格式已核对",
        "amount_only" to "金额一致性已核对",
        "unverified" to "仅确认已付款（未回填凭证）"
    )
    var text = labels[proof.optString("verification", "")] ?: ""
    val ai = proof.optJSONObject("ai_verification")
    if (ai != null) {
        val aiLabel = if (ai.optBoolean("verified", false)) "AI 截图核验通过" else "已附 AI 截图核验记录"
        text = if (text.isNotEmpty()) "$text · $aiLabel" else aiLabel
    }
    return text
}

internal fun proofAnalysisSummary(result: JSONObject?): String {
    if (result == null) return ""
    val notes = result.stringList("notes")
    if (result.optString("source", "") != "cloud_vision") {
        return notes.firstOrNull() ?: "请手动核对并回填订单号与实付金额"
    }
    val parts = ArrayList<String>()
    parts.add(if (result.optBoolean("verified", false)) "AI 截图核验通过" else "AI 截图核验需人工确认")
    val fields = result.optJSONObject("fields")
    val orderNo = fields?.optStringOrEmpty("order_no") ?: ""
    if (orderNo.isNotEmpty()) parts.add("订单号 $orderNo")
    val paid = fields?.optIntOrNull("paid_amount")
    if (paid != null) parts.add("实付 ¥$paid")
    notes.firstOrNull()?.let { parts.add(it) }
    return parts.joinToString(" · ")
}

internal fun receiptSummary(r: JSONObject): String {
    val action = r.optString("action", "")
    val d = r.optJSONObject("detail") ?: JSONObject()
    return when (action) {
        "created" -> {
            val input = d.optStringOrEmpty("input")
            "创建委托：「$input」"
        }
        "activated" -> "已开始帮你盯"
        "matched" -> {
            val reasons = d.stringList("reasons")
            if (reasons.isNotEmpty()) "蹲到了：${reasons.joinToString("；")}" else "蹲到了"
        }
        "confirmed" -> "你确认了这次提醒"
        "price_locked" -> "已锁价 ¥${d.optInt("price")} × ${d.optInt("quantity")}，请到飞猪官方页面付款（AI 不代付）"
        "payment_confirmed" -> {
            val proofNote = formatPaymentProof(d.optJSONObject("payment_proof"))
            val orderNo = d.optStringOrEmpty("order_no")
            val suffix = (if (orderNo.isNotEmpty()) " · 飞猪订单 $orderNo" else "") +
                (if (proofNote.isNotEmpty()) " · $proofNote" else "")
            "已确认付款 · ${d.optInt("quantity")} 张 · 共 ¥${d.optInt("total_price")}$suffix"
        }
        "payment_abandoned" -> "这次没付款，继续帮你盯"
        "executed" -> if (d.optStringOrEmpty("mode") == "booking_link") {
            "已锁价 ¥${d.optInt("price")} × ${d.optInt("quantity")}，等你到官方页面付款"
        } else {
            "官方渠道已下单：${d.optStringOrEmpty("order_no")} · 总价 ¥${d.optInt("total_price")}"
        }
        "updated" -> if (d.optStringOrEmpty("source") == "user_edit") {
            "按你说的改了委托条件"
        } else {
            "数量 ${d.optStringOrEmpty("quantity_before")} → ${d.optStringOrEmpty("quantity_after")}（${d.optStringOrEmpty("reason").ifEmpty { "自动更新" }}）"
        }
        "rejected" -> "这次不要，继续蹲守"
        "expired" -> "有效期到，自动结束"
        "blocked" -> "已替你拦下不合规报价"
        "cancelled" -> "已取消委托"
        "card_expired" -> "确认超时，已自动释放继续蹲守"
        "payment_change_notice" -> d.optStringOrEmpty("message").ifEmpty { "待付款期间报价/余票/链接有变化，请查看" }
        "payment_expiring" -> "待付款即将到期（还剩约 ${maxOf(1, Math.round(d.optDouble("minutes_left", 0.0)).toInt())} 分钟）"
        "execution_failed" -> "下单没成功，已回蹲守：${d.optStringOrEmpty("reason")}"
        "trip_reminder" -> {
            val title = d.optStringOrEmpty("title")
            if (title.isNotEmpty()) "出行提醒已推送：$title" else "出行提醒已推送"
        }
        "data_deleted" -> "已按你的要求清理全部数据"
        else -> ""
    }
}

/* ---------- 付款回填校验 ---------- */

internal data class PaymentProofBody(val orderNo: String?, val paidAmount: Int?)

internal fun validatePaymentProof(orderNoRaw: String, amountRaw: String, lockedTotal: Int?): PaymentProofBody {
    val orderNo = orderNoRaw.trim()
    if (orderNo.isNotEmpty() && !Regex("^[A-Za-z0-9-]{6,32}$").matches(orderNo)) {
        throw IllegalArgumentException("订单号需为 6–32 位字母/数字/短横线（以飞猪官方页面为准）")
    }
    var paidAmount: Int? = null
    val raw = amountRaw.trim()
    if (raw.isNotEmpty()) {
        val value = raw.toIntOrNull() ?: throw IllegalArgumentException("实付金额需为正整数（元）")
        if (value <= 0) throw IllegalArgumentException("实付金额需为正整数（元）")
        if (lockedTotal != null && value != lockedTotal) {
            throw IllegalArgumentException("实付金额 ¥$value 与锁定金额 ¥$lockedTotal 不一致，请核对官方页面")
        }
        paidAmount = value
    }
    return PaymentProofBody(orderNo.ifEmpty { null }, paidAmount)
}

internal fun paymentLegLabel(order: OrderItem): String {
    val leg = order.payment?.leg?.trim().orEmpty()
    if (leg.isEmpty()) return ""
    val legs = order.rawConditions.optJSONArray("legs") ?: return leg
    for (i in 0 until legs.length()) {
        val item = legs.optJSONObject(i) ?: continue
        if (item.optString("id", "") == leg) {
            val route = item.optString("route", "")
            val date = formatDate(item.optString("date", ""))
            return "第${i + 1}程" + (if (route.isNotEmpty()) " $route" else "") + (if (date.isNotEmpty()) " $date" else "")
        }
    }
    return leg
}
