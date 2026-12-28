package com.wingwatch.app

import android.content.Context
import android.content.SharedPreferences
import android.util.Base64
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.nio.charset.StandardCharsets
import java.security.SecureRandom
import java.security.cert.X509Certificate
import java.util.Locale
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocketFactory
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

/**
 * 望航 WingWatch 纯原生 Android 客户端网络层：
 * - 匿名身份（user_id + user_secret）保存在本机 SharedPreferences；
 * - 统一 JSON 请求、错误解析与 401 自动重新注册重试；
 * - 仅对私有网段 HTTPS 自签名证书放行（与局域网 -Https 开发模式一致）。
 */
class ApiClient(context: Context) {
    class ApiException(val status: Int, message: String) : Exception(message)

    private val prefs: SharedPreferences =
        context.getSharedPreferences("wingwatch", Context.MODE_PRIVATE)

    var baseUrl: String = ""

    val userId: String
        get() = prefs.getString("user_id", "") ?: ""

    val userSecret: String
        get() = prefs.getString("user_secret", "") ?: ""

    val hasCreds: Boolean
        get() = userId.isNotEmpty() && userSecret.isNotEmpty()

    fun saveCreds(id: String, secret: String) {
        prefs.edit().putString("user_id", id).putString("user_secret", secret).apply()
    }

    fun clearCreds() {
        prefs.edit().remove("user_id").remove("user_secret").apply()
    }

    /** 与 Web 端一致的 WW1 身份恢复码（WW1: + base64({"u":user_id,"s":user_secret})）。 */
    fun recoveryCode(): String {
        if (!hasCreds) return ""
        val payload = JSONObject().put("u", userId).put("s", userSecret).toString()
        return "WW1:" + Base64.encodeToString(payload.toByteArray(StandardCharsets.UTF_8), Base64.NO_WRAP)
    }

    fun decodeRecoveryCode(raw: String): Pair<String, String> {
        val text = raw.trim()
        if (!text.startsWith("WW1:")) throw IllegalArgumentException("恢复码格式不正确（应以 WW1: 开头）")
        val decoded = try {
            String(Base64.decode(text.substring(4), Base64.DEFAULT), StandardCharsets.UTF_8)
        } catch (_: Exception) {
            throw IllegalArgumentException("恢复码内容损坏或不是合法编码")
        }
        val json = try {
            JSONObject(decoded)
        } catch (_: Exception) {
            throw IllegalArgumentException("恢复码内容损坏或不是合法编码")
        }
        val uid = json.optString("u", "").trim()
        val secret = json.optString("s", "").trim()
        if (uid.isEmpty() || secret.isEmpty()) throw IllegalArgumentException("恢复码缺少身份信息")
        return uid to secret
    }

    fun register() {
        val res = request("POST", "/api/users/register", null, auth = false, retried = true)
        val id = res.optString("user_id", "")
        val secret = res.optString("user_secret", "")
        if (id.isEmpty() || secret.isEmpty()) {
            throw ApiException(500, "注册匿名身份失败：响应缺少凭证")
        }
        saveCreds(id, secret)
    }

    fun ensureUser() {
        if (!hasCreds) register()
    }

    /** 校验恢复码中的凭证是否有效（不触发自动注册）。 */
    fun verifyCreds(id: String, secret: String): JSONObject =
        request(
            "GET", "/api/users/me", null, auth = true, retried = true,
            credsOverride = id to secret, allowReregister = false
        )

    fun health(): Boolean {
        var conn: HttpURLConnection? = null
        return try {
            conn = openConnection("$baseUrl/health", 3000, 3000) as HttpURLConnection
            conn.requestMethod = "GET"
            conn.setRequestProperty("Accept", "application/json")
            conn.responseCode == 200
        } catch (_: Exception) {
            false
        } finally {
            conn?.disconnect()
        }
    }

    fun serviceStatus(): JSONObject = request("GET", "/api/status", null, auth = false)

    fun getMe(): JSONObject = request("GET", "/api/users/me", null, auth = true)

    fun listOrders(allowReregister: Boolean = true): JSONObject =
        request("GET", "/api/orders?user_id=${enc(userId)}", null, auth = true, allowReregister = allowReregister)

    fun listCards(allowReregister: Boolean = true): JSONObject =
        request("GET", "/api/cards?user_id=${enc(userId)}", null, auth = true, allowReregister = allowReregister)

    fun parseOrder(text: String): JSONObject {
        val body = JSONObject().put("text", text)
        return request("POST", "/api/orders/parse", body, auth = true)
    }

    fun createOrder(spec: JSONObject): JSONObject {
        val body = JSONObject(spec.toString()).put("user_id", userId)
        return request("POST", "/api/orders", body, auth = true)
    }

    fun updateOrder(orderId: Long, patch: JSONObject): JSONObject {
        val body = JSONObject().put("patch", patch)
        return request("POST", "/api/orders/$orderId/update", body, auth = true, readTimeoutMs = 45000)
    }

    fun activateOrder(orderId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/activate", JSONObject(), auth = true)

    fun cancelOrder(orderId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/cancel", JSONObject(), auth = true)

    fun refreshOrder(orderId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/refresh", JSONObject(), auth = true, readTimeoutMs = 30000)

    fun confirmCard(cardId: Long, allowReregister: Boolean = true): JSONObject =
        request("POST", "/api/cards/$cardId/confirm", JSONObject(), auth = true, allowReregister = allowReregister)

    fun rejectCard(cardId: Long, allowReregister: Boolean = true): JSONObject =
        request("POST", "/api/cards/$cardId/reject", JSONObject(), auth = true, allowReregister = allowReregister)

    fun confirmPayment(
        orderId: Long,
        orderNo: String?,
        paidAmount: Int?,
        proofInvocationId: Int? = null
    ): JSONObject {
        val body = JSONObject()
        if (!orderNo.isNullOrBlank()) body.put("order_no", orderNo.trim())
        if (paidAmount != null) body.put("paid_amount", paidAmount)
        if (proofInvocationId != null) body.put("proof_invocation_id", proofInvocationId)
        return request("POST", "/api/orders/$orderId/payment/confirm", body, auth = true)
    }

    fun analyzePaymentProof(orderId: Long, imageBase64: String, mediaType: String): JSONObject {
        val body = JSONObject()
            .put("image_base64", imageBase64)
            .put("image_media_type", mediaType)
        return request("POST", "/api/orders/$orderId/payment/proof-analyze", body, auth = true, readTimeoutMs = 60000)
    }

    fun getTripPlan(orderId: Long): JSONObject =
        request("GET", "/api/orders/$orderId/trip-plan", null, auth = true)

    fun createTripPlan(
        orderId: Long,
        notes: String,
        imageBase64: String? = null,
        imageMediaType: String? = null
    ): JSONObject {
        val body = JSONObject().put("notes", notes)
        if (!imageBase64.isNullOrEmpty()) {
            body.put("image_base64", imageBase64)
            body.put("image_media_type", imageMediaType ?: "image/png")
        }
        return request("POST", "/api/orders/$orderId/trip-plan", body, auth = true, readTimeoutMs = 60000)
    }

    fun getOrderIntel(orderId: Long): JSONObject =
        request("GET", "/api/intel/orders/$orderId", null, auth = true)

    fun orderInsights(orderId: Long): JSONObject =
        request("GET", "/api/orders/$orderId/insights", null, auth = true, readTimeoutMs = 30000)

    fun orderDiagnostics(orderId: Long, limit: Int = 20): JSONObject =
        request("GET", "/api/orders/$orderId/diagnostics?limit=$limit", null, auth = true)

    fun orderAlternatives(orderId: Long): JSONObject =
        request("GET", "/api/orders/$orderId/alternatives", null, auth = true)

    fun orderForecast(orderId: Long): JSONObject =
        request("GET", "/api/orders/$orderId/forecast", null, auth = true)

    fun orderExplain(orderId: Long, cardId: Long? = null): JSONObject {
        val query = if (cardId != null) "?card_id=$cardId" else ""
        return request("GET", "/api/orders/$orderId/explain$query", null, auth = true, readTimeoutMs = 45000)
    }

    fun fareProbeOrder(orderId: Long, refresh: Boolean = false): JSONObject =
        request(
            "POST",
            "/api/orders/$orderId/fare-probe${if (refresh) "?refresh=1" else ""}",
            JSONObject(),
            auth = true,
            readTimeoutMs = 60000
        )

    fun orderPriceTrend(orderId: Long, days: Int = 7): JSONObject =
        request("GET", "/api/orders/$orderId/price-trend?days=$days", null, auth = true)

    fun verifyOrderReceipts(orderId: Long): JSONObject =
        request("GET", "/api/orders/$orderId/receipts/verify", null, auth = true)

    fun orderCalendarIcs(orderId: Long): String =
        requestText("GET", "/api/orders/$orderId/calendar.ics", auth = true)

    fun getReminders(orderId: Long): JSONObject =
        request("GET", "/api/orders/$orderId/reminders", null, auth = true)

    fun addReminderItem(orderId: Long, title: String, note: String = ""): JSONObject {
        val body = JSONObject().put("title", title).put("note", note)
        return request("POST", "/api/orders/$orderId/reminders/items", body, auth = true)
    }

    fun updateReminderItem(orderId: Long, itemId: Long, done: Boolean): JSONObject {
        val body = JSONObject().put("done", done)
        return request("PATCH", "/api/orders/$orderId/reminders/items/$itemId", body, auth = true)
    }

    fun deleteReminderItem(orderId: Long, itemId: Long): JSONObject =
        request("DELETE", "/api/orders/$orderId/reminders/items/$itemId", null, auth = true)

    fun aiDraft(
        text: String,
        usePreferences: Boolean = true,
        imageBase64: String? = null,
        imageMediaType: String? = null
    ): JSONObject {
        val body = JSONObject().put("text", text).put("use_preferences", usePreferences)
        if (!imageBase64.isNullOrEmpty()) {
            body.put("image_base64", imageBase64)
            body.put("image_media_type", imageMediaType ?: "image/png")
        }
        return request("POST", "/api/ai/draft", body, auth = true, readTimeoutMs = 60000)
    }

    fun dailyBrief(): JSONObject = request("GET", "/api/ai/daily-brief", null, auth = true)
    fun generateDailyBrief(): JSONObject =
        request("POST", "/api/ai/daily-brief/generate", JSONObject(), auth = true, readTimeoutMs = 45000)

    // ---- AI 主理值守：站会 / 策略师 / 购买顾问 / 可逆小代办 / 周复盘 ----
    fun updateOrderAutonomy(orderId: Long, autonomy: String): JSONObject {
        val body = JSONObject().put("ai_autonomy", autonomy)
        return request("PATCH", "/api/orders/$orderId/autonomy", body, auth = true)
    }

    fun aiStandup(generate: Boolean = false): JSONObject =
        request("GET", "/api/ai/standup${if (generate) "?generate=true" else ""}", null, auth = true, readTimeoutMs = 45000)

    fun standupReply(text: String): JSONObject {
        val body = JSONObject().put("text", text)
        return request("POST", "/api/ai/standup/reply", body, auth = true, readTimeoutMs = 90000)
    }

    fun watchLogs(limit: Int = 40): JSONObject =
        request("GET", "/api/ai/watch/logs?limit=$limit", null, auth = true)

    fun aiActions(limit: Int = 30): JSONObject =
        request("GET", "/api/ai/actions?limit=$limit", null, auth = true)

    fun undoAiAction(actionId: Long): JSONObject =
        request("POST", "/api/ai/actions/$actionId/undo", JSONObject(), auth = true)

    fun orderStrategyPlan(orderId: Long): JSONObject =
        request("GET", "/api/orders/$orderId/strategy-plan", null, auth = true, readTimeoutMs = 45000)

    fun applyStrategyOption(orderId: Long, optionId: String): JSONObject {
        val body = JSONObject().put("option_id", optionId)
        return request("POST", "/api/orders/$orderId/strategy/plan/apply", body, auth = true)
    }

    fun acceptStrategyProposal(orderId: Long, proposalId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/strategy/proposals/$proposalId/accept", JSONObject(), auth = true)

    fun rejectStrategyProposal(orderId: Long, proposalId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/strategy/proposals/$proposalId/reject", JSONObject(), auth = true)

    fun orderPurchaseAdvice(orderId: Long, cardId: Long): JSONObject =
        request("GET", "/api/orders/$orderId/purchase-advice?card_id=$cardId", null, auth = true, readTimeoutMs = 45000)

    fun weeklyRecap(): JSONObject = request("GET", "/api/me/wait-recap/weekly", null, auth = true)

    fun acceptPreferenceObservation(observationId: String): JSONObject =
        request("POST", "/api/me/preferences/observations/${enc(observationId)}/accept", JSONObject(), auth = true)

    fun dismissPreferenceObservation(observationId: String): JSONObject =
        request("POST", "/api/me/preferences/observations/${enc(observationId)}/dismiss", JSONObject(), auth = true)

    fun getPreferences(): JSONObject = request("GET", "/api/me/preferences", null, auth = true)
    fun updatePreferences(entries: JSONObject): JSONObject {
        val body = JSONObject().put("entries", entries)
        return request("PUT", "/api/me/preferences", body, auth = true)
    }
    fun clearPreferences(): JSONObject =
        request("DELETE", "/api/me/preferences?pause_learning=true", null, auth = true)
    fun refreshPreferences(): JSONObject =
        request("POST", "/api/me/preferences/refresh", JSONObject(), auth = true)

    fun getAiPolicy(): JSONObject = request("GET", "/api/me/ai-policy", null, auth = true)
    fun updateAiPolicy(cloudAiEnabled: Boolean): JSONObject {
        val body = JSONObject().put("cloud_ai_enabled", cloudAiEnabled)
        return request("PUT", "/api/me/ai-policy", body, auth = true)
    }

    fun notificationsStatus(): JSONObject = request("GET", "/api/me/notifications/status", null, auth = true)
    fun testNotifications(): JSONObject =
        request("POST", "/api/me/notifications/test", JSONObject(), auth = true, readTimeoutMs = 30000)

    fun createTransferCode(): JSONObject =
        request("POST", "/api/users/transfer/code", JSONObject(), auth = true)
    fun claimTransferCode(code: String, label: String = "android"): JSONObject {
        val body = JSONObject().put("code", code).put("label", label)
        return request("POST", "/api/users/transfer/claim", body, auth = false, readTimeoutMs = 15000)
    }
    fun rotateRecoveryCode(): JSONObject =
        request("POST", "/api/me/recovery-code/rotate", JSONObject(), auth = true)

    fun createBindCode(channel: String = "feishu"): JSONObject =
        request("POST", "/api/me/channel-bindings/$channel/code", JSONObject(), auth = true)
    fun listBindings(): JSONObject = request("GET", "/api/me/channel-bindings", null, auth = true)
    fun deleteBinding(id: Long): JSONObject =
        request("DELETE", "/api/me/channel-bindings/$id", null, auth = true)

    fun agentCapabilities(): JSONObject = request("GET", "/api/agent/capabilities", null, auth = false)
    fun agentRun(text: String, sessionId: String?): JSONObject {
        val body = JSONObject().put("text", text)
        if (!sessionId.isNullOrBlank()) body.put("session_id", sessionId)
        return request("POST", "/api/agent/run", body, auth = true, readTimeoutMs = 90000)
    }
    fun agentGetSession(sessionId: String): JSONObject =
        request("GET", "/api/agent/sessions/${enc(sessionId)}", null, auth = true)
    fun agentDeleteSession(sessionId: String): JSONObject =
        request("DELETE", "/api/agent/sessions/${enc(sessionId)}", null, auth = true)
    fun agentConfirmProposal(sessionId: String, proposalId: String): JSONObject =
        request("POST", "/api/agent/sessions/${enc(sessionId)}/proposals/${enc(proposalId)}/confirm", JSONObject(), auth = true)
    fun agentRejectProposal(sessionId: String, proposalId: String): JSONObject =
        request("POST", "/api/agent/sessions/${enc(sessionId)}/proposals/${enc(proposalId)}/reject", JSONObject(), auth = true)

    /**
     * 智能体流式运行（SSE）：与 Web 端 `/api/agent/run/stream` 一致。
     * onEvent 在后台线程回调 (event, data)；返回 done 事件的完整 JSON。
     */
    fun agentRunStream(
        text: String,
        sessionId: String?,
        onEvent: (String, JSONObject) -> Unit
    ): JSONObject {
        ensureUser()
        val body = JSONObject().put("text", text)
        if (!sessionId.isNullOrBlank()) body.put("session_id", sessionId)
        val data = body.toString().toByteArray(StandardCharsets.UTF_8)
        var conn: HttpURLConnection? = null
        try {
            val c = openConnection("$baseUrl/api/agent/run/stream", 8000, 120000) as HttpURLConnection
            conn = c
            c.requestMethod = "POST"
            c.doOutput = true
            c.setRequestProperty("Accept", "text/event-stream")
            c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            c.setRequestProperty("X-User-Id", userId)
            c.setRequestProperty("X-User-Secret", userSecret)
            c.setFixedLengthStreamingMode(data.size)
            c.outputStream.use { it.write(data) }
            val status = c.responseCode
            if (status < 200 || status >= 300) {
                val textErr = readAll(c.errorStream)
                val detail = try {
                    JSONObject(textErr).optString("detail", "")
                } catch (_: Exception) {
                    ""
                }.ifEmpty { textErr.trim().ifEmpty { "HTTP $status" } }
                throw ApiException(status, detail)
            }
            var finalResult: JSONObject? = null
            var streamError: JSONObject? = null
            val eventName = StringBuilder()
            val dataLines = StringBuilder()
            fun dispatch() {
                if (dataLines.isEmpty()) {
                    eventName.clear()
                    return
                }
                val raw = dataLines.toString().trim()
                val name = eventName.toString().trim().ifEmpty { "message" }
                var obj = try {
                    JSONObject(raw)
                } catch (_: Exception) {
                    JSONObject().put("text", raw)
                }
                if (name == "done") finalResult = obj
                if (name == "error") streamError = obj
                try {
                    onEvent(name, obj)
                } catch (_: Exception) {
                    // 回调异常不影响流解析
                }
                eventName.clear()
                dataLines.clear()
            }
            c.inputStream.bufferedReader(StandardCharsets.UTF_8).use { reader ->
                while (true) {
                    val line = reader.readLine() ?: break
                    when {
                        line.isEmpty() -> dispatch()
                        line.startsWith("event:") -> eventName.append(line.substring(6).trim())
                        line.startsWith("data:") -> {
                            if (dataLines.isNotEmpty()) dataLines.append("\n")
                            dataLines.append(line.substring(5).trimStart())
                        }
                    }
                }
                dispatch()
            }
            if (streamError != null) {
                val err = streamError!!
                throw ApiException(err.optInt("status", 500), err.optString("detail", "智能体调用失败"))
            }
            return finalResult ?: throw ApiException(500, "流式响应提前结束，请重试")
        } finally {
            conn?.disconnect()
        }
    }

    fun createShare(orderId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/share", JSONObject(), auth = true)

    fun getShare(orderId: Long): JSONObject =
        request("GET", "/api/orders/$orderId/share", null, auth = true)

    fun applyShare(orderId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/share/apply", JSONObject(), auth = true)

    fun closeShare(orderId: Long): JSONObject =
        request("DELETE", "/api/orders/$orderId/share", null, auth = true)

    fun mediateShareByCode(code: String): JSONObject =
        request("POST", "/api/shares/${enc(code)}/mediate", JSONObject(), auth = true, readTimeoutMs = 60000)

    fun joinShare(code: String, displayName: String, preferences: JSONObject? = null): JSONObject {
        val body = JSONObject()
            .put("code", code)
            .put("display_name", displayName)
        if (preferences != null) body.put("preferences", preferences)
        return request("POST", "/api/shares/join", body, auth = true)
    }

    fun listShares(): JSONObject =
        request("GET", "/api/shares", null, auth = true)

    fun getShareByCode(code: String): JSONObject =
        request("GET", "/api/shares/${enc(code)}", null, auth = true)

    fun updateShareMember(code: String, preferences: JSONObject): JSONObject {
        val body = JSONObject().put("preferences", preferences)
        return request("PATCH", "/api/shares/${enc(code)}/me", body, auth = true)
    }

    fun leaveShare(code: String): JSONObject =
        request("POST", "/api/shares/${enc(code)}/leave", JSONObject(), auth = true)

    fun voteShareCard(code: String, cardId: Long, vote: String): JSONObject {
        val body = JSONObject().put("vote", vote)
        return request("POST", "/api/shares/${enc(code)}/cards/$cardId/vote", body, auth = true)
    }

    fun getCalendarStatus(): JSONObject =
        request("GET", "/api/me/calendar/subscription", null, auth = true)

    fun createCalendar(label: String): JSONObject {
        val body = JSONObject().put("label", label)
        return request("POST", "/api/me/calendar/subscription", body, auth = true)
    }

    fun revokeCalendar(): JSONObject =
        request("DELETE", "/api/me/calendar/subscription", null, auth = true)

    fun abandonPayment(orderId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/payment/abandon", JSONObject(), auth = true)

    fun getReceipts(orderId: Long): JSONObject =
        request("GET", "/api/orders/$orderId/receipts", null, auth = true)

    fun exportData(): JSONObject =
        request("GET", "/api/me/export", null, auth = true)

    fun deleteData(): JSONObject =
        request("DELETE", "/api/me/data?confirm=true", null, auth = true)

    private fun request(
        method: String,
        path: String,
        body: JSONObject?,
        auth: Boolean,
        retried: Boolean = false,
        credsOverride: Pair<String, String>? = null,
        allowReregister: Boolean = true,
        readTimeoutMs: Int = 20000
    ): JSONObject {
        if (auth && credsOverride == null && !hasCreds) ensureUser()
        val effectiveId = credsOverride?.first ?: userId
        val effectiveSecret = credsOverride?.second ?: userSecret
        var conn: HttpURLConnection? = null
        try {
            val c = openConnection(baseUrl + path, 8000, readTimeoutMs) as HttpURLConnection
            conn = c
            c.requestMethod = method
            c.setRequestProperty("Accept", "application/json")
            c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            if (auth) {
                c.setRequestProperty("X-User-Id", effectiveId)
                c.setRequestProperty("X-User-Secret", effectiveSecret)
            }
            if (body != null) {
                val data = body.toString().toByteArray(StandardCharsets.UTF_8)
                c.doOutput = true
                c.setFixedLengthStreamingMode(data.size)
                c.outputStream.use { it.write(data) }
            }
            val status = c.responseCode
            val stream = if (status >= 400) c.errorStream else c.inputStream
            val text = readAll(stream)
            val json = if (text.isNotBlank()) {
                try {
                    JSONObject(text)
                } catch (_: Exception) {
                    null
                }
            } else {
                null
            }
            if (status == 401 && auth && !retried && allowReregister && credsOverride == null) {
                clearCreds()
                register()
                return request(method, path, body, auth = true, retried = true, readTimeoutMs = readTimeoutMs)
            }
            if (status < 200 || status >= 300) {
                val detail = json?.optString("detail", "")?.takeIf { it.isNotEmpty() }
                    ?: text.trim().ifEmpty { "HTTP $status" }
                throw ApiException(status, detail)
            }
            return json ?: JSONObject()
        } finally {
            conn?.disconnect()
        }
    }

    private fun requestText(
        method: String,
        path: String,
        auth: Boolean,
        retried: Boolean = false
    ): String {
        if (auth && !hasCreds) ensureUser()
        var conn: HttpURLConnection? = null
        try {
            val c = openConnection(baseUrl + path, 8000, 20000) as HttpURLConnection
            conn = c
            c.requestMethod = method
            if (auth) {
                c.setRequestProperty("X-User-Id", userId)
                c.setRequestProperty("X-User-Secret", userSecret)
            }
            val status = c.responseCode
            val text = readAll(if (status >= 400) c.errorStream else c.inputStream)
            if (status == 401 && auth && !retried) {
                clearCreds()
                register()
                return requestText(method, path, auth = true, retried = true)
            }
            if (status < 200 || status >= 300) {
                val detail = try {
                    JSONObject(text).optString("detail", "")
                } catch (_: Exception) {
                    ""
                }.ifEmpty { text.trim().ifEmpty { "HTTP $status" } }
                throw ApiException(status, detail)
            }
            return text
        } finally {
            conn?.disconnect()
        }
    }

    private fun openConnection(urlString: String, connectTimeout: Int, readTimeout: Int): HttpURLConnection {
        val url = URL(urlString)
        if (url.protocol.equals("http", ignoreCase = true) && !isPrivateHost(url.host)) {
            throw IllegalArgumentException("公网服务器必须使用 HTTPS（http:// 仅用于本机/局域网演示）")
        }
        val conn = url.openConnection() as HttpURLConnection
        if (conn is HttpsURLConnection && isPrivateHost(url.host)) {
            conn.sslSocketFactory = trustAllSocketFactory()
            conn.hostnameVerifier = HostnameVerifier { _, _ -> true }
        }
        conn.connectTimeout = connectTimeout
        conn.readTimeout = readTimeout
        conn.useCaches = false
        return conn
    }

    private fun readAll(stream: InputStream?): String {
        if (stream == null) return ""
        return stream.use { input ->
            ByteArrayOutputStream().use { out ->
                val buffer = ByteArray(4096)
                var n: Int
                while (true) {
                    n = input.read(buffer)
                    if (n == -1) break
                    out.write(buffer, 0, n)
                }
                out.toString("UTF-8")
            }
        }
    }

    private fun enc(value: String): String = URLEncoder.encode(value, "UTF-8")

    companion object {
        internal fun trustAllSocketFactory(): SSLSocketFactory {
            val trustAll = arrayOf<TrustManager>(
                object : X509TrustManager {
                    override fun checkClientTrusted(chain: Array<X509Certificate>?, authType: String?) {}
                    override fun checkServerTrusted(chain: Array<X509Certificate>?, authType: String?) {}
                    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
                }
            )
            val context = SSLContext.getInstance("TLS")
            context.init(null, trustAll, SecureRandom())
            return context.socketFactory
        }

        internal fun isPrivateHost(host: String?): Boolean {
            if (host == null) return false
            var h = host.lowercase(Locale.ROOT)
            if (h.startsWith("[") && h.endsWith("]")) {
                h = h.substring(1, h.length - 1)
            }
            if (h == "localhost" || h == "127.0.0.1" || h == "::1") return true
            if (h.startsWith("10.") || h.startsWith("192.168.") || h.startsWith("169.254.")) return true
            if (h.startsWith("172.")) {
                val parts = h.split(".")
                if (parts.size >= 2) {
                    val second = parts[1].toIntOrNull() ?: return false
                    return second in 16..31
                }
            }
            return h.startsWith("fc") || h.startsWith("fd") || h.startsWith("fe80:")
        }
    }
}
