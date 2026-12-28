package com.wingwatch.app

import org.json.JSONArray
import org.json.JSONObject

internal data class PassengerMix(
    val adults: Int,
    val children: Int,
    val infants: Int,
    val seats: Int,
    val active: Boolean
)

internal fun passengerMixOf(adultsRaw: String, childrenRaw: String, infantsRaw: String): PassengerMix {
    val adults = adultsRaw.trim().ifEmpty { "1" }.toIntOrNull()
        ?: throw IllegalArgumentException("成人数需为 1–99 的整数")
    val children = childrenRaw.trim().ifEmpty { "0" }.toIntOrNull()
        ?: throw IllegalArgumentException("儿童数需为 0–99 的整数")
    val infants = infantsRaw.trim().ifEmpty { "0" }.toIntOrNull()
        ?: throw IllegalArgumentException("婴儿数需为 0–99 的整数")
    if (adults < 1 || adults > 99) throw IllegalArgumentException("成人数需为 1–99 的整数")
    if (children < 0 || children > 99) throw IllegalArgumentException("儿童数需为 0–99 的整数")
    if (infants < 0 || infants > 99) throw IllegalArgumentException("婴儿数需为 0–99 的整数")
    if (infants > adults) throw IllegalArgumentException("婴儿数不能超过成人数（每名成人最多带 1 名不占座婴儿）")
    if (adults + children > 99) throw IllegalArgumentException("占座乘客（成人+儿童）不能超过 99 人")
    val seats = adults + children
    val active = adults != 1 || children > 0 || infants > 0
    return PassengerMix(adults, children, infants, seats, active)
}

internal fun safePassengerMix(adults: String, children: String, infants: String): PassengerMix =
    try {
        passengerMixOf(adults, children, infants)
    } catch (_: Exception) {
        PassengerMix(1, 0, 0, 1, false)
    }

internal fun emptyCreateForm(): CreateOrderForm {
    val today = todayIso()
    val date = addDaysIso(today, 2)
    return CreateOrderForm(
        date = date,
        dateStart = addDaysIso(today, 1),
        dateEnd = addDaysIso(today, 7),
        backDate = addDaysIso(date, 3),
        backDateStart = addDaysIso(date, 3),
        backDateEnd = addDaysIso(date, 5),
        legs = listOf(
            CreateLeg(date = addDaysIso(today, 2)),
            CreateLeg(date = addDaysIso(today, 5))
        ),
        validUntil = addDaysIso(today, 7)
    )
}

private fun fareTierLabel(value: String): String =
    FARE_TIER_OPTIONS.firstOrNull { it.first == value }?.second ?: value

internal fun buildCreateSummary(f: CreateOrderForm): String {
    val parts = ArrayList<String>()
    if (f.tripType == "multicity") {
        f.legs.forEachIndexed { idx, leg ->
            parts.add("第${idx + 1}程 ${leg.origin.ifBlank { "出发" }}→${leg.destination.ifBlank { "到达" }} ${leg.date.takeIf { it.isNotBlank() }?.let { formatDate(it) } ?: "未选"}")
            val bits = ArrayList<String>()
            if (leg.budget.isNotBlank()) bits.add("¥${leg.budget}")
            if (leg.quantity.isNotBlank()) bits.add("${leg.quantity}张")
            if (bits.isNotEmpty()) parts.add(bits.joinToString("/"))
        }
    } else {
        val origin = f.origin.trim().ifEmpty { "出发地" }
        val dest = f.destination.trim().ifEmpty { "目的地" }
        parts.add("$origin → $dest")
        if (f.tripType == "roundtrip") {
            parts.add("往返")
            if (f.roundtripWindow) {
                parts.add("去 ${f.dateStart.takeIf { it.isNotBlank() }?.let { formatDate(it) } ?: "未选"}–${f.dateEnd.takeIf { it.isNotBlank() }?.let { formatDate(it) } ?: "未选"} 任一天")
                parts.add("回 ${f.backDateStart.takeIf { it.isNotBlank() }?.let { formatDate(it) } ?: "未选"}–${f.backDateEnd.takeIf { it.isNotBlank() }?.let { formatDate(it) } ?: "未选"} 任一天")
            } else {
                parts.add("去 ${f.date.takeIf { it.isNotBlank() }?.let { formatDate(it) } ?: "未选"}")
                parts.add("回 ${f.backDate.takeIf { it.isNotBlank() }?.let { formatDate(it) } ?: "未选"}")
            }
        } else if (f.dateMode == "window") {
            parts.add("${f.dateStart.takeIf { it.isNotBlank() }?.let { formatDate(it) } ?: "未选"} 至 ${f.dateEnd.takeIf { it.isNotBlank() }?.let { formatDate(it) } ?: "未选"} 任一天")
        } else {
            parts.add(f.date.takeIf { it.isNotBlank() }?.let { formatDate(it) } ?: "未选日期")
        }
    }
    if (f.timePref.isNotEmpty()) parts.add(TIME_LABELS[f.timePref] ?: f.timePref)
    if (f.directOnly) parts.add("只看直飞")
    if (f.cabin.isNotEmpty()) parts.add(CABIN_LABELS[f.cabin] ?: f.cabin)
    if (f.airline.isNotEmpty()) parts.add(f.airline)
    if (f.flightNo.trim().isNotEmpty()) parts.add(f.flightNo.trim().uppercase())
    if (f.arriveBefore.isNotEmpty()) parts.add("${f.arriveBefore} 前到达")
    if (f.maxDurationHours.isNotEmpty()) parts.add("全程≤${f.maxDurationHours}小时")
    if (f.minBaggageKg.isNotEmpty()) parts.add("需托运${f.minBaggageKg}kg")
    if (f.refundable) parts.add("可退票")
    if (f.changeable) parts.add("可改签")
    if (f.fareTier.isNotEmpty()) parts.add(fareTierLabel(f.fareTier))
    if (f.quietStart.isNotBlank() && f.quietEnd.isNotBlank()) parts.add("免打扰 ${f.quietStart}–${f.quietEnd} 点")
    if (!f.notifyExternal) parts.add("仅站内提醒")
    if (f.priorityHigh) parts.add("高优先级巡检")
    val mix = safePassengerMix(f.adults, f.children, f.infants)
    if (mix.active) {
        val sb = StringBuilder("${mix.adults}成人")
        if (mix.children > 0) sb.append("+${mix.children}儿童")
        if (mix.infants > 0) sb.append("+${mix.infants}婴儿")
        parts.add(sb.toString())
    }
    if (f.tripType != "multicity") {
        parts.add("${if (mix.active) mix.seats.toString() else f.quantity.ifBlank { "—" }} 张")
        parts.add(
            if (f.budget.isNotBlank()) {
                if (mix.active) "总预算 ¥${f.budget}" else "预算 ¥${f.budget}/张"
            } else {
                if (mix.active) "整单不限预算" else "不限预算"
            }
        )
    } else {
        parts.add(
            if (f.budget.isNotBlank()) {
                if (mix.active) "每程总预算 ¥${f.budget}" else "默认预算 ¥${f.budget}/张"
            } else {
                "每程默认不限预算"
            }
        )
    }
    return parts.joinToString(" · ")
}

internal fun parseBudget(raw: String): Int? {
    val text = raw.trim()
    if (text.isEmpty()) return null
    val value = text.toIntOrNull()
    if (value == null || value <= 0 || value > 10_000_000) {
        throw IllegalArgumentException("预算请输入正整数（元），或留空表示不限预算")
    }
    return value
}

internal fun parseQuantity(raw: String): Int {
    val value = raw.trim().toIntOrNull()
    if (value == null || value < 1 || value > 99) {
        throw IllegalArgumentException("数量请输入 1–99 的整数")
    }
    return value
}

internal fun parseFlightNos(raw: String): List<String> {
    val list = raw.split(Regex("[,，\\s]+")).map { it.trim().uppercase() }.filter { it.isNotEmpty() }
    for (flightNo in list) {
        if (!Regex("^[A-Z0-9]{2}\\d{3,5}$").matches(flightNo)) {
            throw IllegalArgumentException("航班号「$flightNo」格式不对，示例：MU5108（多个用逗号分隔）")
        }
    }
    return list
}

internal fun buildCreateSpec(f: CreateOrderForm): JSONObject {
    val today = todayIso()
    val quantity = parseQuantity(f.quantity)
    val budget = parseBudget(f.budget)
    val validUntil = validUntilToUtcIso(f.validUntil)
    val mix = passengerMixOf(f.adults, f.children, f.infants)
    val conditions = JSONObject().put("live_only", "true")
    var effectiveQuantity = quantity
    if (mix.active) {
        conditions.put("adults", mix.adults.toString())
        conditions.put("children", mix.children.toString())
        conditions.put("infants", mix.infants.toString())
        conditions.put("budget_scope", "total")
        effectiveQuantity = mix.seats
    }
    var target: String
    if (f.tripType == "multicity") {
        val rows = f.legs
        if (rows.size < 2 || rows.size > 4) throw IllegalArgumentException("多程/缺口程需包含 2–4 程")
        val legsPayload = JSONArray()
        val routeParts = ArrayList<String>()
        rows.forEachIndexed { idx, leg ->
            val legLabel = "第${idx + 1}程"
            val origin = leg.origin.trim()
            val dest = leg.destination.trim()
            if (origin.isEmpty() || dest.isEmpty()) throw IllegalArgumentException("${legLabel}请填写出发地和目的地")
            if (origin == dest) throw IllegalArgumentException("${legLabel}出发地和目的地不能相同")
            if (leg.date.isBlank()) throw IllegalArgumentException("${legLabel}请选择日期")
            if (leg.date < today) throw IllegalArgumentException("${legLabel}日期不能早于今天")
            val item = JSONObject().put("id", "leg${idx + 1}").put("route", "$origin-$dest").put("date", leg.date)
            parseBudget(leg.budget)?.let { item.put("budget_max", it.toString()) }
            if (leg.quantity.isNotBlank()) item.put("quantity", parseQuantity(leg.quantity).toString())
            legsPayload.put(item)
            routeParts.add("$origin-$dest")
        }
        conditions.put("legs", legsPayload)
        val first = legsPayload.getJSONObject(0)
        conditions.put("route", first.getString("route"))
        conditions.put("date", first.getString("date"))
        target = "多程 ${routeParts.joinToString(" / ")}"
    } else {
        val origin = f.origin.trim()
        val destination = f.destination.trim()
        if (origin.isEmpty() || destination.isEmpty()) throw IllegalArgumentException("请选择或填写出发地和目的地")
        if (origin == destination) throw IllegalArgumentException("出发地和目的地不能相同")
        val route = "$origin-$destination"
        conditions.put("route", route)
        target = route
        if (f.tripType == "roundtrip") {
            conditions.put("round_trip", "1")
            conditions.put("back_route", "$destination-$origin")
            if (f.roundtripWindow) {
                if (f.dateStart.isBlank() || f.dateEnd.isBlank()) throw IllegalArgumentException("请选择去程日期窗口的最早和最晚出发日")
                if (f.dateStart < today) throw IllegalArgumentException("去程最早日期不能早于今天")
                if (f.dateEnd < f.dateStart) throw IllegalArgumentException("去程最晚日期不能早于最早日期")
                if (diffDaysIso(f.dateStart, f.dateEnd) + 1 > 14) throw IllegalArgumentException("灵活日期窗口最长 14 天")
                if (f.backDateStart.isBlank() || f.backDateEnd.isBlank()) throw IllegalArgumentException("请选择回程日期窗口的最早和最晚返程日")
                if (f.backDateStart < f.dateStart) throw IllegalArgumentException("回程日期不能早于去程日期")
                if (f.backDateEnd < f.backDateStart) throw IllegalArgumentException("回程最晚日期不能早于最早日期")
                if (diffDaysIso(f.backDateStart, f.backDateEnd) + 1 > 14) throw IllegalArgumentException("灵活日期窗口最长 14 天")
                conditions.put("date_start", f.dateStart)
                conditions.put("date_end", f.dateEnd)
                conditions.put("back_date_start", f.backDateStart)
                conditions.put("back_date_end", f.backDateEnd)
            } else {
                if (f.date.isBlank()) throw IllegalArgumentException("请选择去程日期")
                if (f.backDate.isBlank()) throw IllegalArgumentException("请选择回程日期")
                if (f.date < today) throw IllegalArgumentException("去程日期不能早于今天")
                if (f.backDate < f.date) throw IllegalArgumentException("回程日期不能早于去程日期")
                conditions.put("date", f.date)
                conditions.put("back_date", f.backDate)
            }
            target = "$route 往返"
        } else if (f.dateMode == "window") {
            if (f.dateStart.isBlank() || f.dateEnd.isBlank()) throw IllegalArgumentException("请选择日期窗口的最早和最晚出发日")
            if (f.dateStart < today) throw IllegalArgumentException("最早出发日期不能早于今天")
            if (f.dateEnd < f.dateStart) throw IllegalArgumentException("最晚出发日期不能早于最早出发日")
            if (diffDaysIso(f.dateStart, f.dateEnd) + 1 > 14) throw IllegalArgumentException("灵活日期窗口最长 14 天")
            conditions.put("date_start", f.dateStart)
            conditions.put("date_end", f.dateEnd)
        } else {
            if (f.date.isBlank()) throw IllegalArgumentException("请选择出发日期")
            if (f.date < today) throw IllegalArgumentException("出发日期不能早于今天")
            conditions.put("date", f.date)
        }
    }
    val flightNos = parseFlightNos(f.flightNo)
    if (flightNos.isNotEmpty()) {
        conditions.put("flight_no", flightNos.joinToString(","))
        if (f.tripType != "roundtrip" && f.tripType != "multicity") {
            target = "${flightNos[0]} ${conditions.optString("route")}"
        }
    }
    if (f.timePref.isNotEmpty()) conditions.put("time_pref", f.timePref)
    if (f.directOnly) conditions.put("direct_only", "true")
    if (f.cabin.isNotEmpty()) conditions.put("cabin", f.cabin)
    if (f.airline.trim().isNotEmpty()) conditions.put("airline", f.airline.trim())
    if (f.fareTier.isNotEmpty()) conditions.put("fare_tier", f.fareTier)
    val arrive = f.arriveBefore.trim()
    if (arrive.isNotEmpty()) {
        if (!Regex("^([01]?\\d|2[0-3]):[0-5]\\d$").matches(arrive)) throw IllegalArgumentException("最晚到达时间格式应为 HH:MM")
        conditions.put("arrive_before", arrive.padStart(5, '0'))
    }
    if (f.maxDurationHours.isNotBlank()) {
        val hours = f.maxDurationHours.trim().toIntOrNull()
        if (hours == null || hours < 1 || hours > 48) throw IllegalArgumentException("最长总时长请输入 1–48 的整数（小时）")
        conditions.put("max_duration_hours", hours.toString())
    }
    if (f.minBaggageKg.isNotBlank()) {
        val kg = f.minBaggageKg.trim().toIntOrNull()
        if (kg == null || kg < 0 || kg > 50) throw IllegalArgumentException("免费托运行李额请输入 0–50 的整数（kg）")
        conditions.put("min_checked_baggage_kg", kg.toString())
    }
    if (f.refundable) conditions.put("refundable", "true")
    if (f.changeable) conditions.put("changeable", "true")
    val qs = f.quietStart.trim()
    val qe = f.quietEnd.trim()
    if ((qs.isNotEmpty() || qe.isNotEmpty()) && (qs.isEmpty() || qe.isEmpty())) {
        throw IllegalArgumentException("免打扰开始与结束小时需同时填写（0–23，留空 = 使用全局设置）")
    }
    if (qs.isNotEmpty() && qe.isNotEmpty()) {
        for (raw in listOf(qs, qe)) {
            val h = raw.toIntOrNull()
            if (h == null || h < 0 || h > 23) throw IllegalArgumentException("免打扰小时需为 0–23 的整数")
        }
        conditions.put("quiet_start", qs)
        conditions.put("quiet_end", qe)
    }
    if (!f.notifyExternal) conditions.put("notify_external", "false")
    if (f.priorityHigh) conditions.put("priority", "high")
    val spec = JSONObject()
        .put("target", target)
        .put("category", "flight")
        .put("conditions", conditions)
        .put("quantity", effectiveQuantity)
        .put("budget_max", budget ?: JSONObject.NULL)
        .put("alternatives", JSONArray())
        .put("raw_text", "")
        .put("parse_mode", "rules")
        .put("ai_autonomy", if (f.aiAutonomy == "advise") "advise" else "assist")
    if (validUntil != null) spec.put("valid_until", validUntil)
    return spec
}

internal fun applyDraftSpecToForm(form: CreateOrderForm, spec: JSONObject): CreateOrderForm {
    var f = form
    val c = spec.optJSONObject("conditions") ?: JSONObject()
    val route = c.optStringOrEmpty("route")
    if (route.contains("-")) {
        val pieces = route.split("-", limit = 2)
        if (pieces[0].trim().isNotEmpty()) f = f.copy(origin = pieces[0].trim())
        if (pieces.size > 1 && pieces[1].trim().isNotEmpty()) f = f.copy(destination = pieces[1].trim())
    }
    if (c.optStringOrEmpty("flight_no").isNotEmpty()) f = f.copy(flightNo = c.optStringOrEmpty("flight_no"))
    if (c.optStringOrEmpty("round_trip") == "1" && c.optStringOrEmpty("back_date").isNotEmpty()) {
        f = f.copy(tripType = "roundtrip")
        if (c.optStringOrEmpty("date").isNotEmpty()) f = f.copy(date = c.optStringOrEmpty("date"))
        f = f.copy(backDate = c.optStringOrEmpty("back_date"))
    } else if (c.optStringOrEmpty("date_start").isNotEmpty() && c.optStringOrEmpty("date_end").isNotEmpty()) {
        f = f.copy(tripType = "oneway", dateMode = "window", dateStart = c.optStringOrEmpty("date_start"), dateEnd = c.optStringOrEmpty("date_end"))
    } else if (c.optStringOrEmpty("date").isNotEmpty()) {
        f = f.copy(tripType = "oneway", dateMode = "single", date = c.optStringOrEmpty("date"))
    }
    if (c.optStringOrEmpty("time_pref").isNotEmpty()) f = f.copy(timePref = c.optStringOrEmpty("time_pref"))
    if (c.optStringOrEmpty("direct_only") == "true") f = f.copy(directOnly = true)
    if (c.optStringOrEmpty("cabin").isNotEmpty()) f = f.copy(cabin = c.optStringOrEmpty("cabin"))
    if (c.optStringOrEmpty("airline").isNotEmpty()) f = f.copy(airline = c.optStringOrEmpty("airline"))
    if (c.optStringOrEmpty("fare_tier").isNotEmpty()) f = f.copy(fareTier = c.optStringOrEmpty("fare_tier"))
    if (c.optStringOrEmpty("arrive_before").isNotEmpty()) f = f.copy(arriveBefore = c.optStringOrEmpty("arrive_before"))
    if (c.optStringOrEmpty("max_duration_hours").isNotEmpty()) f = f.copy(maxDurationHours = c.optStringOrEmpty("max_duration_hours"))
    if (c.optStringOrEmpty("min_checked_baggage_kg").isNotEmpty()) f = f.copy(minBaggageKg = c.optStringOrEmpty("min_checked_baggage_kg"))
    if (c.optStringOrEmpty("refundable") == "true") f = f.copy(refundable = true)
    if (c.optStringOrEmpty("changeable") == "true") f = f.copy(changeable = true)
    if (c.optStringOrEmpty("quiet_start").isNotEmpty() && c.optStringOrEmpty("quiet_end").isNotEmpty()) {
        f = f.copy(quietStart = c.optStringOrEmpty("quiet_start"), quietEnd = c.optStringOrEmpty("quiet_end"))
    }
    if (c.optStringOrEmpty("notify_external") == "false") f = f.copy(notifyExternal = false)
    if (c.optStringOrEmpty("priority") == "high") f = f.copy(priorityHigh = true)
    c.optStringOrEmpty("adults").takeIf { it.isNotEmpty() }?.let { f = f.copy(adults = it) }
    c.optStringOrEmpty("children").takeIf { it.isNotEmpty() }?.let { f = f.copy(children = it) }
    c.optStringOrEmpty("infants").takeIf { it.isNotEmpty() }?.let { f = f.copy(infants = it) }
    spec.optIntOrNull("budget_max")?.let { f = f.copy(budget = it.toString()) }
    spec.optIntOrNull("quantity")?.let { f = f.copy(quantity = it.toString()) }
    localDateFromUtcIso(spec.optStringOrEmpty("valid_until")).takeIf { it.isNotEmpty() }?.let { f = f.copy(validUntil = it) }
    return f
}

internal fun applyPreferenceDefaultsToForm(form: CreateOrderForm, entries: JSONObject): Pair<CreateOrderForm, Int> {
    var f = form
    var count = 0
    val route = entries.optJSONObject("route")?.optStringOrEmpty("value") ?: ""
    if (route.contains("-") && f.origin.isEmpty() && f.destination.isEmpty()) {
        val pieces = route.split("-", limit = 2)
        if (pieces.size >= 2 && pieces[0].isNotBlank() && pieces[1].isNotBlank()) {
            f = f.copy(origin = pieces[0].trim(), destination = pieces[1].trim())
            count++
        }
    }
    val timePref = entries.optJSONObject("time_pref")?.optStringOrEmpty("value") ?: ""
    if (timePref.isNotEmpty() && f.timePref.isEmpty()) {
        f = f.copy(timePref = timePref); count++
    }
    if (entries.optJSONObject("direct_only")?.optBoolean("value", false) == true && !f.directOnly) {
        f = f.copy(directOnly = true); count++
    }
    val cabin = entries.optJSONObject("cabin")?.optStringOrEmpty("value") ?: ""
    if (cabin.isNotEmpty() && f.cabin.isEmpty()) {
        f = f.copy(cabin = cabin); count++
    }
    val airline = entries.optJSONObject("airline")?.optStringOrEmpty("value") ?: ""
    if (airline.isNotEmpty() && f.airline.isEmpty()) {
        f = f.copy(airline = airline); count++
    }
    val budget = entries.optJSONObject("budget_max")?.opt("value")
    if (budget != null && budget != JSONObject.NULL && f.budget.isEmpty()) {
        f = f.copy(budget = budget.toString()); count++
    }
    val qty = entries.optJSONObject("quantity")?.opt("value")
    if (qty != null && qty != JSONObject.NULL) {
        f = f.copy(quantity = qty.toString()); count++
    }
    return f to count
}

/* ---------- 修改委托（只提交改动字段） ---------- */

internal fun editFormFromOrder(order: OrderItem): EditOrderForm {
    val c = order.rawConditions
    var f = EditOrderForm(
        budget = order.budgetMax?.toString() ?: "",
        quantity = order.quantity.toString(),
        validUntil = localDateFromUtcIso(order.validUntilUtc)
    )
    if (order.category == "flight") {
        val isRoundTrip = c.optStringOrEmpty("round_trip") == "1"
        val dateMode = if (!isRoundTrip && c.optStringOrEmpty("date_start").isNotEmpty() && c.optStringOrEmpty("date_end").isNotEmpty()) "window" else "single"
        val roundtripWindow = isRoundTrip && c.optStringOrEmpty("back_date_start").isNotEmpty() &&
            c.optStringOrEmpty("back_date_end").isNotEmpty() && c.optStringOrEmpty("date").isEmpty()
        f = f.copy(
            dateMode = dateMode,
            date = c.optStringOrEmpty("date"),
            dateStart = c.optStringOrEmpty("date_start"),
            dateEnd = c.optStringOrEmpty("date_end"),
            backDate = c.optStringOrEmpty("back_date"),
            roundtripWindow = roundtripWindow,
            backDateStart = c.optStringOrEmpty("back_date_start"),
            backDateEnd = c.optStringOrEmpty("back_date_end"),
            timePref = c.optStringOrEmpty("time_pref"),
            directOnly = c.optStringOrEmpty("direct_only") == "true",
            cabin = c.optStringOrEmpty("cabin"),
            airline = c.optStringOrEmpty("airline"),
            flightNo = c.optStringOrEmpty("flight_no"),
            fareTier = c.optStringOrEmpty("fare_tier"),
            arriveBefore = c.optStringOrEmpty("arrive_before"),
            maxDurationHours = c.optStringOrEmpty("max_duration_hours"),
            minBaggageKg = c.optStringOrEmpty("min_checked_baggage_kg"),
            refundable = c.optStringOrEmpty("refundable") == "true",
            changeable = c.optStringOrEmpty("changeable") == "true",
            adults = c.optStringOrEmpty("adults").ifEmpty { "1" },
            children = c.optStringOrEmpty("children").ifEmpty { "0" },
            infants = c.optStringOrEmpty("infants").ifEmpty { "0" },
            quietStart = c.optStringOrEmpty("quiet_start"),
            quietEnd = c.optStringOrEmpty("quiet_end"),
            notifyExternal = c.optStringOrEmpty("notify_external") != "false",
            priorityHigh = c.optStringOrEmpty("priority") == "high"
        )
    } else {
        f = f.copy(date = c.optStringOrEmpty("date"))
    }
    return f
}

private fun putNullable(obj: JSONObject, key: String, value: Any?) {
    obj.put(key, value ?: JSONObject.NULL)
}

internal fun buildEditPatch(order: OrderItem, f: EditOrderForm): JSONObject {
    val c = order.rawConditions
    val patch = JSONObject()
    val today = todayIso()
    val isMultiLeg = c.optJSONArray("legs")?.length()?.let { it >= 2 } ?: false
    var quantityOverride: Int? = null
    if (order.category == "flight") {
        if (isMultiLeg) {
            // 多程行程的航线/日期请在取消后重新新建；此处仅编辑偏好、预算、通知等条件
        } else if (c.optStringOrEmpty("round_trip") == "1") {
            val origOutWindow = c.optStringOrEmpty("date").isEmpty() && c.optStringOrEmpty("date_start").isNotEmpty() && c.optStringOrEmpty("date_end").isNotEmpty()
            val origBackWindow = c.optStringOrEmpty("back_date").isEmpty() && c.optStringOrEmpty("back_date_start").isNotEmpty() && c.optStringOrEmpty("back_date_end").isNotEmpty()
            if (f.roundtripWindow) {
                if (f.dateStart.isBlank() || f.dateEnd.isBlank()) throw IllegalArgumentException("请选择去程日期窗口的最早和最晚出发日")
                if (f.dateStart < today) throw IllegalArgumentException("去程最早日期不能早于今天")
                if (f.dateEnd < f.dateStart) throw IllegalArgumentException("去程最晚日期不能早于最早日期")
                if (diffDaysIso(f.dateStart, f.dateEnd) + 1 > 14) throw IllegalArgumentException("灵活日期窗口最长 14 天")
                if (f.backDateStart.isBlank() || f.backDateEnd.isBlank()) throw IllegalArgumentException("请选择回程日期窗口的最早和最晚返程日")
                if (f.backDateStart < f.dateStart) throw IllegalArgumentException("回程日期不能早于去程日期")
                if (f.backDateEnd < f.backDateStart) throw IllegalArgumentException("回程最晚日期不能早于最早日期")
                if (diffDaysIso(f.backDateStart, f.backDateEnd) + 1 > 14) throw IllegalArgumentException("灵活日期窗口最长 14 天")
                if (!origOutWindow) {
                    putNullable(patch, "date", null)
                    patch.put("date_start", f.dateStart)
                    patch.put("date_end", f.dateEnd)
                } else {
                    if (f.dateStart != c.optStringOrEmpty("date_start")) patch.put("date_start", f.dateStart)
                    if (f.dateEnd != c.optStringOrEmpty("date_end")) patch.put("date_end", f.dateEnd)
                }
                if (!origBackWindow) {
                    putNullable(patch, "back_date", null)
                    patch.put("back_date_start", f.backDateStart)
                    patch.put("back_date_end", f.backDateEnd)
                } else {
                    if (f.backDateStart != c.optStringOrEmpty("back_date_start")) patch.put("back_date_start", f.backDateStart)
                    if (f.backDateEnd != c.optStringOrEmpty("back_date_end")) patch.put("back_date_end", f.backDateEnd)
                }
            } else {
                if (f.date.isBlank()) throw IllegalArgumentException("请选择去程日期")
                if (f.backDate.isBlank()) throw IllegalArgumentException("请选择回程日期")
                if (f.date < today) throw IllegalArgumentException("去程日期不能早于今天")
                if (f.backDate < f.date) throw IllegalArgumentException("回程日期不能早于去程日期")
                if (origOutWindow) {
                    patch.put("date", f.date)
                    putNullable(patch, "date_start", null)
                    putNullable(patch, "date_end", null)
                } else if (f.date != c.optStringOrEmpty("date")) patch.put("date", f.date)
                if (origBackWindow) {
                    patch.put("back_date", f.backDate)
                    putNullable(patch, "back_date_start", null)
                    putNullable(patch, "back_date_end", null)
                } else if (f.backDate != c.optStringOrEmpty("back_date")) patch.put("back_date", f.backDate)
            }
        } else {
            val origWindow = c.optStringOrEmpty("date_start").isNotEmpty() && c.optStringOrEmpty("date_end").isNotEmpty()
            if (f.dateMode == "window") {
                if (f.dateStart.isBlank() || f.dateEnd.isBlank()) throw IllegalArgumentException("请选择日期窗口的最早和最晚出发日")
                if (f.dateStart < today) throw IllegalArgumentException("最早出发日期不能早于今天")
                if (f.dateEnd < f.dateStart) throw IllegalArgumentException("最晚出发日期不能早于最早出发日")
                if (diffDaysIso(f.dateStart, f.dateEnd) + 1 > 14) throw IllegalArgumentException("灵活日期窗口最长 14 天")
                if (!origWindow) {
                    putNullable(patch, "date", null)
                    patch.put("date_start", f.dateStart)
                    patch.put("date_end", f.dateEnd)
                } else {
                    if (f.dateStart != c.optStringOrEmpty("date_start")) patch.put("date_start", f.dateStart)
                    if (f.dateEnd != c.optStringOrEmpty("date_end")) patch.put("date_end", f.dateEnd)
                }
            } else {
                if (f.date.isBlank()) throw IllegalArgumentException("请选择出发日期")
                if (f.date < today) throw IllegalArgumentException("出发日期不能早于今天")
                if (origWindow) {
                    patch.put("date", f.date)
                    putNullable(patch, "date_start", null)
                    putNullable(patch, "date_end", null)
                } else if (f.date != c.optStringOrEmpty("date")) patch.put("date", f.date)
            }
        }
        if (f.timePref != c.optStringOrEmpty("time_pref")) putNullable(patch, "time_pref", f.timePref.ifEmpty { null })
        if (f.directOnly != (c.optStringOrEmpty("direct_only") == "true")) putNullable(patch, "direct_only", if (f.directOnly) "true" else null)
        if (f.cabin != c.optStringOrEmpty("cabin")) putNullable(patch, "cabin", f.cabin.ifEmpty { null })
        val newAirline = f.airline.trim()
        if (newAirline != c.optStringOrEmpty("airline")) putNullable(patch, "airline", newAirline.ifEmpty { null })
        if (f.fareTier != c.optStringOrEmpty("fare_tier")) putNullable(patch, "fare_tier", f.fareTier.ifEmpty { null })
        val flightNos = parseFlightNos(f.flightNo).joinToString(",")
        if (flightNos != c.optStringOrEmpty("flight_no").uppercase()) putNullable(patch, "flight_no", flightNos.ifEmpty { null })
        val arriveRaw = f.arriveBefore.trim()
        if (arriveRaw.isNotEmpty() && !Regex("^([01]?\\d|2[0-3]):[0-5]\\d$").matches(arriveRaw)) {
            throw IllegalArgumentException("最晚到达时间格式应为 HH:MM")
        }
        val normalizedArrive = if (arriveRaw.isNotEmpty()) arriveRaw.padStart(5, '0') else ""
        if (normalizedArrive != c.optStringOrEmpty("arrive_before")) putNullable(patch, "arrive_before", normalizedArrive.ifEmpty { null })
        val maxDurRaw = f.maxDurationHours.trim()
        if (maxDurRaw.isNotEmpty()) {
            val hours = maxDurRaw.toIntOrNull()
            if (hours == null || hours < 1 || hours > 48) throw IllegalArgumentException("最长总时长请输入 1–48 的整数（小时）")
        }
        if (maxDurRaw != c.optStringOrEmpty("max_duration_hours")) putNullable(patch, "max_duration_hours", maxDurRaw.ifEmpty { null })
        val baggageRaw = f.minBaggageKg.trim()
        if (baggageRaw.isNotEmpty()) {
            val kg = baggageRaw.toIntOrNull()
            if (kg == null || kg < 0 || kg > 50) throw IllegalArgumentException("免费托运行李额请输入 0–50 的整数（kg）")
        }
        if (baggageRaw != c.optStringOrEmpty("min_checked_baggage_kg")) putNullable(patch, "min_checked_baggage_kg", baggageRaw.ifEmpty { null })
        val wantRefundable = if (f.refundable) "true" else ""
        if (wantRefundable != c.optStringOrEmpty("refundable")) putNullable(patch, "refundable", wantRefundable.ifEmpty { null })
        val wantChangeable = if (f.changeable) "true" else ""
        if (wantChangeable != c.optStringOrEmpty("changeable")) putNullable(patch, "changeable", wantChangeable.ifEmpty { null })
        val editMix = passengerMixOf(f.adults, f.children, f.infants)
        val hadPassengerMix = c.has("adults") || c.has("children") || c.has("infants")
        if (editMix.active) {
            if (editMix.adults.toString() != c.optStringOrEmpty("adults")) patch.put("adults", editMix.adults.toString())
            if (editMix.children.toString() != c.optStringOrEmpty("children")) patch.put("children", editMix.children.toString())
            if (editMix.infants.toString() != c.optStringOrEmpty("infants")) patch.put("infants", editMix.infants.toString())
            if (c.optStringOrEmpty("budget_scope") != "total") patch.put("budget_scope", "total")
            quantityOverride = editMix.seats
        } else if (hadPassengerMix) {
            putNullable(patch, "adults", null)
            putNullable(patch, "children", null)
            putNullable(patch, "infants", null)
            if (c.optStringOrEmpty("budget_scope").isNotEmpty()) putNullable(patch, "budget_scope", null)
        }
        val qs = f.quietStart.trim()
        val qe = f.quietEnd.trim()
        if ((qs.isNotEmpty() || qe.isNotEmpty()) && (qs.isEmpty() || qe.isEmpty())) {
            throw IllegalArgumentException("免打扰开始与结束小时需同时填写（0–23，留空 = 使用全局设置）")
        }
        if (qs.isNotEmpty() && qe.isNotEmpty()) {
            for (raw in listOf(qs, qe)) {
                val h = raw.toIntOrNull()
                if (h == null || h < 0 || h > 23) throw IllegalArgumentException("免打扰小时需为 0–23 的整数")
            }
        }
        if (qs != c.optStringOrEmpty("quiet_start")) putNullable(patch, "quiet_start", qs.ifEmpty { null })
        if (qe != c.optStringOrEmpty("quiet_end")) putNullable(patch, "quiet_end", qe.ifEmpty { null })
        val externalAllowed = f.notifyExternal
        val origExternal = c.optStringOrEmpty("notify_external") != "false"
        if (externalAllowed != origExternal) putNullable(patch, "notify_external", if (externalAllowed) null else "false")
        val highPriority = f.priorityHigh
        val origHigh = c.optStringOrEmpty("priority") == "high"
        if (highPriority != origHigh) putNullable(patch, "priority", if (highPriority) "high" else null)
    } else {
        if (f.date.isBlank()) throw IllegalArgumentException("请选择日期")
        if (f.date < today) throw IllegalArgumentException("日期不能早于今天")
        if (f.date != c.optStringOrEmpty("date")) patch.put("date", f.date)
    }
    val budget = parseBudget(f.budget)
    if (order.budgetMax != budget) putNullable(patch, "budget_max", budget)
    val quantity = quantityOverride ?: parseQuantity(f.quantity)
    if (order.quantity != quantity) patch.put("quantity", quantity)
    if (f.validUntil.isBlank()) throw IllegalArgumentException("请选择有效期")
    if (f.validUntil != localDateFromUtcIso(order.validUntilUtc)) {
        putNullable(patch, "valid_until", validUntilToUtcIso(f.validUntil))
    }
    return patch
}
