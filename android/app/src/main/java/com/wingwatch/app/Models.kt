package com.wingwatch.app

import org.json.JSONObject

data class PaymentInfo(
    val url: String,
    val total: Int,
    val quantity: Int,
    val deadlineLocal: String,
    val leg: String,
    val monitorNotice: String
)

data class OrderItem(
    val id: Long,
    val target: String,
    val category: String,
    val status: String,
    val budgetMax: Int?,
    val quantity: Int,
    val validUntilLocal: String,
    val validUntilUtc: String,
    val conditions: List<Pair<String, String>>,
    val rawConditions: JSONObject,
    val legProgressText: String,
    val hasBookedLegs: Boolean,
    val payment: PaymentInfo?,
    val createdAtLocal: String,
    val aiAutonomy: String = "advise"
)

data class CardPassengerLine(val count: Int, val label: String, val subtotal: Int)

data class CardPassengerBreakdown(
    val totalPrice: Int,
    val travelers: Int,
    val seats: Int,
    val lines: List<CardPassengerLine>
)

data class CardComparison(
    val flightNo: String,
    val airline: String,
    val departTime: String,
    val arrTime: String,
    val stops: Int,
    val journeyType: String,
    val price: Int,
    val diff: Int
)

data class CardItem(
    val id: Long,
    val orderId: Long,
    val orderTarget: String,
    val title: String,
    val status: String,
    val price: Int,
    val quantity: Int,
    val totalPrice: Int,
    val deadlineLocal: String,
    val remainingSeconds: Int,
    val reasons: List<String>,
    val sourceNote: String,
    val weather: String,
    val ticketPrice: Int?,
    val airportFee: Int?,
    val fuelSurcharge: Int?,
    val tax: Int?,
    val fareSource: String,
    val passengerBreakdown: CardPassengerBreakdown?,
    val farePolicy: JSONObject?,
    val comparisons: List<CardComparison>,
    val alternatives: List<String>,
    val createdAtLocal: String
)

data class ConfirmDialogState(
    val title: String,
    val message: String,
    val positive: String,
    val action: () -> Unit
)

data class MessageDialogState(val title: String, val message: String)

data class AgentProposal(
    val id: String,
    val action: String,
    val summary: String,
    val status: String = "pending",
    val fields: List<Pair<String, String>> = emptyList()
)

data class AgentStep(
    val type: String,
    val name: String,
    val status: String,
    val summary: String
)

data class AgentMessage(
    val role: String,
    val content: String,
    val proposals: List<AgentProposal> = emptyList(),
    val streaming: Boolean = false,
    val metaMode: String = "",
    val metaWorkflow: String = "",
    val metaModel: String = "",
    val metaLatencyMs: Int? = null,
    val steps: List<AgentStep> = emptyList(),
    val clarification: List<String> = emptyList(),
    val fallbackReason: String = "",
    val guardrailsPassed: Boolean = true,
    val notice: Boolean = false,
    val error: Boolean = false
)

data class ProofResult(
    val orderId: Long,
    val text: String,
    val summary: String,
    val verified: Boolean,
    val orderNo: String,
    val paidAmount: Int?,
    val invocationId: Int?
)

data class CreateLeg(
    val origin: String = "",
    val destination: String = "",
    val date: String = "",
    val budget: String = "",
    val quantity: String = ""
)

/** 新建委托表单（与 Web 端 NewOrderSheet 字段保持一致，以 Web 为主）。 */
data class CreateOrderForm(
    val tripType: String = "oneway",
    val origin: String = "",
    val destination: String = "",
    val dateMode: String = "single",
    val date: String = "",
    val dateStart: String = "",
    val dateEnd: String = "",
    val backDate: String = "",
    val roundtripWindow: Boolean = false,
    val backDateStart: String = "",
    val backDateEnd: String = "",
    val legs: List<CreateLeg> = listOf(CreateLeg(), CreateLeg()),
    val budget: String = "",
    val quantity: String = "1",
    val adults: String = "1",
    val children: String = "0",
    val infants: String = "0",
    val timePref: String = "",
    val directOnly: Boolean = false,
    val cabin: String = "",
    val airline: String = "",
    val flightNo: String = "",
    val fareTier: String = "",
    val arriveBefore: String = "",
    val maxDurationHours: String = "",
    val minBaggageKg: String = "",
    val refundable: Boolean = false,
    val changeable: Boolean = false,
    val quietStart: String = "",
    val quietEnd: String = "",
    val notifyExternal: Boolean = true,
    val priorityHigh: Boolean = false,
    val validUntil: String = "",
    /** AI 分级授权：assist=助手代办可逆小事；advise=只提醒与建议 */
    val aiAutonomy: String = "assist"
)

/** 修改委托表单（与 Web 端编辑弹层字段保持一致）。 */
data class EditOrderForm(
    val dateMode: String = "single",
    val date: String = "",
    val dateStart: String = "",
    val dateEnd: String = "",
    val backDate: String = "",
    val roundtripWindow: Boolean = false,
    val backDateStart: String = "",
    val backDateEnd: String = "",
    val budget: String = "",
    val quantity: String = "1",
    val adults: String = "1",
    val children: String = "0",
    val infants: String = "0",
    val timePref: String = "",
    val directOnly: Boolean = false,
    val cabin: String = "",
    val airline: String = "",
    val flightNo: String = "",
    val fareTier: String = "",
    val arriveBefore: String = "",
    val maxDurationHours: String = "",
    val minBaggageKg: String = "",
    val refundable: Boolean = false,
    val changeable: Boolean = false,
    val quietStart: String = "",
    val quietEnd: String = "",
    val notifyExternal: Boolean = true,
    val priorityHigh: Boolean = false,
    val validUntil: String = ""
)

/** 搭子共享偏好表单。 */
data class SharePrefsForm(
    val budget: String = "",
    val timePref: String = "",
    val directOnly: Boolean = false,
    val airline: String = ""
)

/** AI 记忆手工偏好表单。 */
data class PrefForm(
    val timePref: String = "",
    val directOnly: Boolean = false,
    val cabin: String = "",
    val airline: String = "",
    val quantity: String = "",
    val budgetMax: String = "",
    val route: String = ""
)

data class ReceiptRow(
    val id: Long,
    val action: String,
    val summary: String,
    val createdAtLocal: String
)

data class OrderPanelState(
    val kind: String,
    val order: OrderItem,
    val loading: Boolean = true,
    val error: String = "",
    val data: JSONObject? = null,
    val explain: JSONObject? = null,
    val busy: Boolean = false,
    val message: String = ""
)

data class TripBannerInfo(
    val order: OrderItem,
    val tripDate: String,
    val label: String,
    val daysLeft: Int,
    val done: Int,
    val total: Int,
    val weather: String
)

/** 通用解析工具：兼容后端字段为字符串/数字/null 的情况。 */
internal fun JSONObject.optStringOrEmpty(key: String): String {
    if (!has(key) || isNull(key)) return ""
    return optString(key, "")
}

internal fun JSONObject.optIntOrNull(key: String): Int? {
    if (!has(key) || isNull(key)) return null
    return when (val value = opt(key)) {
        is Number -> value.toInt()
        is String -> value.trim().toIntOrNull()
        else -> null
    }
}

internal fun JSONObject.stringList(key: String): List<String> {
    val arr = optJSONArray(key) ?: return emptyList()
    val out = ArrayList<String>()
    for (i in 0 until arr.length()) {
        val value = arr.optString(i, "")
        if (value.isNotEmpty()) out.add(value)
    }
    return out
}
