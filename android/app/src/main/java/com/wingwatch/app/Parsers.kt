package com.wingwatch.app

import org.json.JSONObject

internal fun parsePaymentInfo(payObj: JSONObject?): PaymentInfo? {
    if (payObj == null) return null
    val monitor = payObj.optJSONObject("monitor_state")
    return PaymentInfo(
        url = payObj.optStringOrEmpty("url"),
        total = payObj.optInt("total", 0),
        quantity = payObj.optInt("quantity", 1),
        deadlineLocal = payObj.optStringOrEmpty("deadline_local"),
        leg = payObj.optStringOrEmpty("leg"),
        monitorNotice = monitor?.optStringOrEmpty("notice") ?: ""
    )
}

internal fun parseOrderItem(o: JSONObject): OrderItem {
    val cond = o.optJSONObject("conditions") ?: JSONObject()
    val quantity = o.optInt("quantity", 1)
    val progress = o.optJSONObject("leg_progress") ?: JSONObject()
    val legs = cond.optJSONArray("legs")
    val legProgressText = buildString {
        if (legs != null && legs.length() >= 2) {
            val parts = ArrayList<String>()
            for (i in 0 until legs.length()) {
                val leg = legs.optJSONObject(i) ?: continue
                val id = leg.optString("id", "")
                val legQty = leg.optString("quantity", "").toIntOrNull() ?: quantity
                parts.add("第${i + 1}程已付 ${progress.optInt(id, 0)}/${legQty} 张")
            }
            append(parts.joinToString(" · "))
        } else if (cond.optStringOrEmpty("round_trip") == "1") {
            append("去程已付 ${progress.optInt("out", 0)} 张 · 回程已付 ${progress.optInt("back", 0)} 张")
        }
    }
    val status = o.optString("status", "")
    val hasBookedLegs = status == "executed" || run {
        if (legs != null && legs.length() >= 2) {
            val keys = progress.keys()
            var any = false
            while (keys.hasNext()) {
                if (progress.optInt(keys.next(), 0) > 0) any = true
            }
            any
        } else {
            cond.optStringOrEmpty("round_trip") == "1" &&
                (progress.optInt("out", 0) > 0 || progress.optInt("back", 0) > 0)
        }
    }
    val condPairs = ArrayList<Pair<String, String>>()
    val keys = cond.keys()
    while (keys.hasNext()) {
        val key = keys.next()
        if (cond.isNull(key)) continue
        val raw = cond.opt(key)
        val value = if (raw is JSONObject || raw is org.json.JSONArray) raw.toString() else raw.toString()
        if (value.isNotEmpty()) condPairs.add(conditionLabel(key) to formatConditionValue(key, value))
    }
    return OrderItem(
        id = o.optLong("id"),
        target = o.optStringOrEmpty("target"),
        category = o.optStringOrEmpty("category").ifEmpty { "flight" },
        status = status,
        budgetMax = o.optIntOrNull("budget_max"),
        quantity = quantity,
        validUntilLocal = o.optStringOrEmpty("valid_until_local"),
        validUntilUtc = o.optStringOrEmpty("valid_until_utc"),
        conditions = condPairs,
        rawConditions = cond,
        legProgressText = legProgressText,
        hasBookedLegs = hasBookedLegs,
        payment = parsePaymentInfo(o.optJSONObject("payment")),
        createdAtLocal = o.optStringOrEmpty("created_at_local"),
        aiAutonomy = o.optStringOrEmpty("ai_autonomy").ifEmpty { "assist" }
    )
}

internal fun parseCardItem(c: JSONObject): CardItem {
    val price = c.optInt("price", 0)
    val quantity = c.optInt("quantity", 1)
    val breakdownObj = c.optJSONObject("passenger_breakdown")
    val breakdown = if (breakdownObj != null && breakdownObj.optIntOrNull("total_price") != null) {
        val lines = ArrayList<CardPassengerLine>()
        val arr = breakdownObj.optJSONArray("lines")
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val line = arr.optJSONObject(i) ?: continue
                lines.add(
                    CardPassengerLine(
                        count = line.optInt("count", 0),
                        label = line.optString("label", ""),
                        subtotal = line.optInt("subtotal", 0)
                    )
                )
            }
        }
        val pax = breakdownObj.optJSONObject("passengers")
        CardPassengerBreakdown(
            totalPrice = breakdownObj.optInt("total_price", 0),
            travelers = pax?.optInt("travelers", 0) ?: 0,
            seats = pax?.optInt("seats", 0) ?: 0,
            lines = lines
        )
    } else {
        null
    }
    val comparisons = ArrayList<CardComparison>()
    val cmpArr = c.optJSONArray("comparisons")
    if (cmpArr != null) {
        for (i in 0 until cmpArr.length()) {
            val item = cmpArr.optJSONObject(i) ?: continue
            comparisons.add(
                CardComparison(
                    flightNo = item.optString("flight_no", ""),
                    airline = item.optString("airline", ""),
                    departTime = item.optString("depart_time", ""),
                    arrTime = item.optString("arr_time", ""),
                    stops = item.optInt("stops", 0),
                    journeyType = item.optString("journey_type", ""),
                    price = item.optInt("price", 0),
                    diff = item.optInt("diff", 0)
                )
            )
        }
    }
    return CardItem(
        id = c.optLong("id"),
        orderId = c.optLong("order_id"),
        orderTarget = c.optStringOrEmpty("order_target"),
        title = c.optStringOrEmpty("title").ifEmpty { "决策卡" },
        status = c.optStringOrEmpty("status"),
        price = price,
        quantity = quantity,
        totalPrice = price * quantity,
        deadlineLocal = c.optStringOrEmpty("deadline_local"),
        remainingSeconds = c.optInt("remaining_seconds", 0),
        reasons = c.stringList("reasons"),
        sourceNote = c.optStringOrEmpty("source_note"),
        weather = c.optStringOrEmpty("weather"),
        ticketPrice = c.optIntOrNull("ticket_price"),
        airportFee = c.optIntOrNull("airport_fee"),
        fuelSurcharge = c.optIntOrNull("fuel_surcharge"),
        tax = c.optIntOrNull("tax"),
        fareSource = c.optStringOrEmpty("fare_source"),
        passengerBreakdown = breakdown,
        farePolicy = c.optJSONObject("fare_policy"),
        comparisons = comparisons,
        alternatives = c.stringList("alternatives"),
        createdAtLocal = c.optStringOrEmpty("created_at_local")
    )
}

/* ---------- 智能体会话 / 待确认方案解析 ---------- */

private fun metaFromJson(data: JSONObject): Pair<String, String> {
    fun valOf(key: String): String {
        val raw = data.opt(key)
        return if (raw == null || raw == JSONObject.NULL) "" else raw.toString()
    }
    return valOf("label") to valOf("value")
}

private fun formatPropValue(key: String, value: Any?): String {
    if (value == null || value == JSONObject.NULL || value == "") return "不限"
    return when (key) {
        "direct_only" -> if (value.toString() == "true") "是" else "否"
        "time_pref" -> TIME_LABELS[value.toString()] ?: value.toString()
        "cabin" -> CABIN_LABELS[value.toString()] ?: value.toString()
        "budget_max", "quantity" -> value.toString()
        "valid_until" -> value.toString().replace('T', ' ').take(16)
        else -> if (value is org.json.JSONArray) "${value.length()} 段行程" else value.toString()
    }
}

internal fun proposalFields(p: JSONObject): List<Pair<String, String>> {
    val action = p.optString("action", "")
    val payload = p.optJSONObject("payload") ?: JSONObject()
    val preview = p.optJSONObject("preview") ?: JSONObject()
    val fields = ArrayList<Pair<String, String>>()
    val patchLabels = mapOf(
        "budget_max" to "预算上限", "quantity" to "数量", "valid_until" to "有效期", "date" to "出发日期",
        "date_start" to "最早出发", "date_end" to "最晚出发", "back_date" to "回程日期", "time_pref" to "起飞时段",
        "direct_only" to "只要直飞", "cabin" to "舱等", "airline" to "航司", "flight_no" to "航班号",
        "route" to "航线", "back_route" to "回程航线", "round_trip" to "往返", "legs" to "多程行程",
        "quiet_start" to "免打扰开始", "quiet_end" to "免打扰结束", "priority" to "优先级",
        "fare_tier" to "票价档位", "min_checked_baggage_kg" to "行李额", "refundable" to "可退票",
        "changeable" to "可改签", "arrive_before" to "最晚到达", "max_duration_hours" to "最长时长"
    )
    when (action) {
        "create_order" -> {
            val spec = payload.optJSONObject("spec") ?: JSONObject()
            val cond = spec.optJSONObject("conditions") ?: JSONObject()
            fields.add("目标" to (spec.optStringOrEmpty("target").ifEmpty { cond.optStringOrEmpty("route").ifEmpty { "—" } }))
            if (cond.optStringOrEmpty("route").isNotEmpty()) fields.add("航线" to cond.optStringOrEmpty("route"))
            val dateText = cond.optStringOrEmpty("date").ifEmpty {
                if (cond.optStringOrEmpty("date_start").isNotEmpty() && cond.optStringOrEmpty("date_end").isNotEmpty()) {
                    "${cond.optStringOrEmpty("date_start")} ~ ${cond.optStringOrEmpty("date_end")}"
                } else if (cond.optJSONArray("legs") != null) {
                    "${cond.optJSONArray("legs")?.length()} 段多程"
                } else {
                    "未指定"
                }
            }
            fields.add("日期" to dateText)
            fields.add("数量" to "${spec.optInt("quantity", 1)} 张")
            fields.add("预算" to (spec.optIntOrNull("budget_max")?.let { "¥$it" } ?: "不限"))
            cond.optStringOrEmpty("time_pref").takeIf { it.isNotEmpty() }?.let { fields.add("时段" to (TIME_LABELS[it] ?: it)) }
            if (cond.optStringOrEmpty("direct_only") == "true") fields.add("直飞" to "只要直飞")
            cond.optStringOrEmpty("cabin").takeIf { it.isNotEmpty() }?.let { fields.add("舱等" to (CABIN_LABELS[it] ?: it)) }
            cond.optStringOrEmpty("airline").takeIf { it.isNotEmpty() }?.let { fields.add("航司" to it) }
            cond.optStringOrEmpty("flight_no").takeIf { it.isNotEmpty() }?.let { fields.add("航班号" to it) }
            preview.optStringOrEmpty("source").takeIf { it.isNotEmpty() }?.let { fields.add("草稿来源" to it) }
        }
        "update_order" -> {
            val changes = preview.optJSONObject("changes") ?: JSONObject()
            val keys = changes.keys()
            while (keys.hasNext()) {
                val key = keys.next()
                val pair = changes.optJSONArray(key)
                val oldValue = pair?.opt(0)
                val newValue = if (pair != null && pair.length() >= 2) pair.opt(1) else pair
                fields.add((patchLabels[key] ?: key) to "${formatPropValue(key, oldValue)} → ${formatPropValue(key, newValue)}")
            }
        }
        "activate_order", "cancel_order" -> {
            val orderId = payload.opt("order_id")?.toString()?.takeIf { it != "null" }
                ?: preview.opt("order_id")?.toString().orEmpty()
            fields.add("委托" to "#$orderId ${preview.optStringOrEmpty("target")}".trim())
            fields.add("当前状态" to orderStatusLabel(preview.optStringOrEmpty("status")))
        }
        "apply_share_consensus" -> {
            val orderId = payload.opt("order_id")?.toString()?.takeIf { it != "null" }
                ?: preview.opt("order_id")?.toString().orEmpty()
            fields.add("委托" to "#$orderId ${preview.optStringOrEmpty("target")}".trim())
            val consensus = preview.optJSONObject("consensus") ?: JSONObject()
            val patch = consensus.optJSONObject("patch") ?: JSONObject()
            val changeParts = ArrayList<String>()
            val keys = patch.keys()
            while (keys.hasNext()) {
                val key = keys.next()
                changeParts.add("${patchLabels[key] ?: key} → ${formatPropValue(key, patch.opt(key))}")
            }
            if (changeParts.isNotEmpty()) fields.add("共识改动" to changeParts.joinToString("；"))
            consensus.optIntOrNull("budget_max")?.let { fields.add("共识预算" to "¥$it") }
            val conflicts = consensus.stringList("conflicts")
            if (conflicts.isNotEmpty()) fields.add("需协调" to conflicts.joinToString("；"))
            preview.optStringOrEmpty("advice").takeIf { it.isNotEmpty() }?.let { fields.add("建议" to it) }
        }
        "add_reminder_item" -> {
            val orderId = payload.opt("order_id")?.toString()?.takeIf { it != "null" }
                ?: preview.opt("order_id")?.toString().orEmpty()
            fields.add("委托" to "#$orderId ${preview.optStringOrEmpty("target")}".trim())
            fields.add("物品" to (payload.optStringOrEmpty("title").ifEmpty { preview.optStringOrEmpty("title") }))
            val note = payload.optStringOrEmpty("note").ifEmpty { preview.optStringOrEmpty("note") }
            if (note.isNotEmpty()) fields.add("理由" to note)
        }
    }
    return fields
}

internal fun parseAgentProposal(p: JSONObject): AgentProposal? {
    val id = p.optString("proposal_id", "")
    if (id.isEmpty()) return null
    val action = p.optString("action", "")
    val summary = p.optStringOrEmpty("summary").ifEmpty { action.ifEmpty { "待确认方案" } }
    return AgentProposal(id = id, action = action, summary = summary, fields = proposalFields(p))
}

internal fun parseAgentStepsForUi(data: JSONObject): List<AgentStep> {
    val steps = ArrayList<AgentStep>()
    val arr = data.optJSONArray("steps") ?: return steps
    for (i in 0 until arr.length()) {
        val s = arr.optJSONObject(i) ?: continue
        steps.add(
            AgentStep(
                type = s.optString("type", ""),
                name = s.optString("name", ""),
                status = s.optString("status", ""),
                summary = s.optStringOrEmpty("summary")
            )
        )
    }
    return steps
}

internal fun parseClarificationForUi(data: JSONObject): List<String> {
    val clar = data.optJSONObject("clarification") ?: return emptyList()
    return clar.stringList("questions")
}

internal fun parseAgentSession(data: JSONObject): Pair<List<AgentMessage>, List<AgentProposal>> {
    val messages = ArrayList<AgentMessage>()
    val runs = data.optJSONArray("runs")
    if (runs != null) {
        for (i in 0 until runs.length()) {
            val run = runs.optJSONObject(i) ?: continue
            val input = run.optStringOrEmpty("input_text")
            if (input.isNotEmpty()) messages.add(AgentMessage(role = "user", content = input))
            val guard = run.optJSONObject("guardrails")
            messages.add(
                AgentMessage(
                    role = "assistant",
                    content = run.optStringOrEmpty("reply"),
                    metaMode = run.optStringOrEmpty("mode"),
                    metaWorkflow = run.optStringOrEmpty("workflow_title").ifEmpty { run.optStringOrEmpty("workflow") },
                    metaModel = run.optStringOrEmpty("model"),
                    metaLatencyMs = run.optIntOrNull("latency_ms"),
                    steps = parseAgentStepsForUi(run),
                    clarification = parseClarificationForUi(run),
                    fallbackReason = run.optStringOrEmpty("fallback_reason"),
                    guardrailsPassed = guard?.optBoolean("passed", true) ?: true
                )
            )
        }
    }
    val proposals = ArrayList<AgentProposal>()
    val session = data.optJSONObject("session") ?: JSONObject()
    val pending = session.optJSONArray("pending_proposals")
    if (pending != null) {
        for (i in 0 until pending.length()) {
            val p = pending.optJSONObject(i) ?: continue
            parseAgentProposal(p)?.let { proposals.add(it) }
        }
    }
    return messages to proposals
}

internal fun parseProposalsFromResult(res: JSONObject): List<AgentProposal> {
    val proposals = ArrayList<AgentProposal>()
    val arr = res.optJSONArray("proposals")
    if (arr != null) {
        for (i in 0 until arr.length()) {
            val p = arr.optJSONObject(i) ?: continue
            parseAgentProposal(p)?.let { proposals.add(it) }
        }
    }
    return proposals
}

internal fun metaKeyValue(data: JSONObject, key: String): String = data.optString(key, "")

@Suppress("unused")
internal fun parseMetaPair(data: JSONObject): Pair<String, String> = metaFromJson(data)
