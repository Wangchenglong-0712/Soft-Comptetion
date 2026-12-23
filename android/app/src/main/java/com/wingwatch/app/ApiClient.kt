package com.wingwatch.app

import android.content.Context
import android.content.SharedPreferences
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

    fun clearCreds() {
        prefs.edit().remove("user_id").remove("user_secret").apply()
    }

    fun register() {
        val res = request("POST", "/api/users/register", null, auth = false, retried = true)
        val id = res.optString("user_id", "")
        val secret = res.optString("user_secret", "")
        if (id.isEmpty() || secret.isEmpty()) {
            throw ApiException(500, "注册匿名身份失败：响应缺少凭证")
        }
        prefs.edit().putString("user_id", id).putString("user_secret", secret).apply()
    }

    fun ensureUser() {
        if (!hasCreds) register()
    }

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

    fun listOrders(): JSONObject =
        request("GET", "/api/orders?user_id=${enc(userId)}", null, auth = true)

    fun listCards(): JSONObject =
        request("GET", "/api/cards?user_id=${enc(userId)}", null, auth = true)

    fun parseOrder(text: String): JSONObject {
        val body = JSONObject().put("text", text)
        return request("POST", "/api/orders/parse", body, auth = true)
    }

    fun createOrder(spec: JSONObject): JSONObject {
        val body = JSONObject(spec.toString()).put("user_id", userId)
        return request("POST", "/api/orders", body, auth = true)
    }

    fun activateOrder(orderId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/activate", JSONObject(), auth = true)

    fun cancelOrder(orderId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/cancel", JSONObject(), auth = true)

    fun refreshOrder(orderId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/refresh", JSONObject(), auth = true)

    fun confirmCard(cardId: Long): JSONObject =
        request("POST", "/api/cards/$cardId/confirm", JSONObject(), auth = true)

    fun rejectCard(cardId: Long): JSONObject =
        request("POST", "/api/cards/$cardId/reject", JSONObject(), auth = true)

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
        return request("POST", "/api/orders/$orderId/payment/proof-analyze", body, auth = true)
    }

    fun getTripPlan(orderId: Long): JSONObject =
        request("GET", "/api/orders/$orderId/trip-plan", null, auth = true)

    fun createTripPlan(orderId: Long, notes: String): JSONObject {
        val body = JSONObject().put("notes", notes)
        return request("POST", "/api/orders/$orderId/trip-plan", body, auth = true)
    }

    fun getOrderIntel(orderId: Long): JSONObject =
        request("GET", "/api/intel/orders/$orderId", null, auth = true)

    fun agentRun(text: String, sessionId: String?): JSONObject {
        val body = JSONObject().put("text", text)
        if (!sessionId.isNullOrBlank()) body.put("session_id", sessionId)
        return request("POST", "/api/agent/run", body, auth = true)
    }

    fun agentConfirmProposal(sessionId: String, proposalId: String): JSONObject =
        request("POST", "/api/agent/sessions/${enc(sessionId)}/proposals/${enc(proposalId)}/confirm", JSONObject(), auth = true)

    fun agentRejectProposal(sessionId: String, proposalId: String): JSONObject =
        request("POST", "/api/agent/sessions/${enc(sessionId)}/proposals/${enc(proposalId)}/reject", JSONObject(), auth = true)

    fun createShare(orderId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/share", JSONObject(), auth = true)

    fun getShare(orderId: Long): JSONObject =
        request("GET", "/api/orders/$orderId/share", null, auth = true)

    fun applyShare(orderId: Long): JSONObject =
        request("POST", "/api/orders/$orderId/share/apply", JSONObject(), auth = true)

    fun closeShare(orderId: Long): JSONObject =
        request("DELETE", "/api/orders/$orderId/share", null, auth = true)

    fun mediateShareByCode(code: String): JSONObject =
        request("POST", "/api/shares/${enc(code)}/mediate", JSONObject(), auth = true)

    fun joinShare(code: String, displayName: String): JSONObject {
        val body = JSONObject()
            .put("code", code)
            .put("display_name", displayName)
        return request("POST", "/api/shares/join", body, auth = true)
    }

    fun listShares(): JSONObject =
        request("GET", "/api/shares", null, auth = true)

    fun getShareByCode(code: String): JSONObject =
        request("GET", "/api/shares/${enc(code)}", null, auth = true)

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
        retried: Boolean = false
    ): JSONObject {
        if (auth && !hasCreds) ensureUser()
        var conn: HttpURLConnection? = null
        try {
            val c = openConnection(baseUrl + path, 8000, 15000) as HttpURLConnection
            conn = c
            c.requestMethod = method
            c.setRequestProperty("Accept", "application/json")
            c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            if (auth) {
                c.setRequestProperty("X-User-Id", userId)
                c.setRequestProperty("X-User-Secret", userSecret)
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
            if (status == 401 && auth && !retried) {
                clearCreds()
                register()
                return request(method, path, body, auth = true, retried = true)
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

    private fun openConnection(urlString: String, connectTimeout: Int, readTimeout: Int): HttpURLConnection {
        val url = URL(urlString)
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
        private fun trustAllSocketFactory(): SSLSocketFactory {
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

        private fun isPrivateHost(host: String?): Boolean {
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
