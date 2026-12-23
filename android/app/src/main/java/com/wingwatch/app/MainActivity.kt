package com.wingwatch.app

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.provider.Settings
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.List
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ElevatedCard
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.wingwatch.app.ui.WwBorder
import com.wingwatch.app.ui.WwDanger
import com.wingwatch.app.ui.WwPageBg
import com.wingwatch.app.ui.WwPrimary
import com.wingwatch.app.ui.WwPrimaryDark
import com.wingwatch.app.ui.WwSuccess
import com.wingwatch.app.ui.WwTextMuted
import com.wingwatch.app.ui.WwTextPrimary
import com.wingwatch.app.ui.WwTextSecondary
import com.wingwatch.app.ui.WwWarning
import com.wingwatch.app.ui.WingWatchTheme
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.OutputStream
import java.nio.charset.StandardCharsets
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger

data class PaymentInfo(val url: String, val total: Int, val deadlineLocal: String)

data class OrderItem(
    val id: Long,
    val target: String,
    val status: String,
    val budgetMax: Int?,
    val quantity: Int,
    val validUntilLocal: String,
    val conditions: List<Pair<String, String>>,
    val payment: PaymentInfo?
)

data class CardItem(
    val id: Long,
    val title: String,
    val status: String,
    val price: Int,
    val quantity: Int,
    val totalPrice: Int,
    val deadlineLocal: String,
    val reasons: List<String>,
    val sourceNote: String
)

data class ConfirmDialogState(
    val title: String,
    val message: String,
    val positive: String,
    val action: () -> Unit
)

data class MessageDialogState(val title: String, val message: String)

/**
 * 望航 WingWatch 纯原生 Android 客户端（Jetpack Compose + Material 3）：
 * 使用 Android 原生 Compose 控件构建，不使用 WebView；连接电脑/服务器后端完成真实机票闭环。
 */
class MainActivity : ComponentActivity() {
    private lateinit var prefs: SharedPreferences
    private lateinit var api: ApiClient
    private lateinit var executor: ExecutorService
    private lateinit var mainHandler: Handler

    private var screen by mutableStateOf("loading")
    private var offlineDetail by mutableStateOf("")
    private var currentTab by mutableStateOf(0)
    private var orders by mutableStateOf<List<OrderItem>>(emptyList())
    private var cards by mutableStateOf<List<CardItem>>(emptyList())
    private var statusLine by mutableStateOf("正在连接后端服务…")
    private var serverUrl by mutableStateOf("")
    private var setupInput by mutableStateOf("")
    private var setupError by mutableStateOf("")
    private var notifyPerm by mutableStateOf("default")

    private var showCreateDialog by mutableStateOf(false)
    private var createText by mutableStateOf("")
    private var pendingSpec by mutableStateOf<JSONObject?>(null)
    private var previewText by mutableStateOf("")
    private var paymentOrder by mutableStateOf<OrderItem?>(null)
    private var payOrderNo by mutableStateOf("")
    private var payAmount by mutableStateOf("")
    private var showReceiptsDialog by mutableStateOf(false)
    private var receiptsTitle by mutableStateOf("")
    private var receiptsText by mutableStateOf("")
    private var messageDialog by mutableStateOf<MessageDialogState?>(null)
    private var confirmDialog by mutableStateOf<ConfirmDialogState?>(null)

    private var polling = false
    private var destroyed = false
    private val seenCardIds = HashSet<Long>()
    private val seenPaymentOrderIds = HashSet<Long>()

    private val pollRunnable = object : Runnable {
        override fun run() {
            if (destroyed) return
            if (screen == "main" && serverUrl.isNotEmpty() && !polling) {
                refreshData(true)
            }
            mainHandler.postDelayed(this, POLL_INTERVAL_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE)
        api = ApiClient(this)
        executor = Executors.newSingleThreadExecutor()
        mainHandler = Handler(Looper.getMainLooper())

        ensureNotificationChannel()
        serverUrl = prefs.getString(KEY_SERVER_URL, "") ?: ""
        api.baseUrl = serverUrl
        setupInput = serverUrl
        notifyPerm = currentNotificationPermission()

        setContent {
            WingWatchTheme {
                AppContent()
            }
        }

        if (serverUrl.isEmpty()) {
            screen = "setup"
        } else {
            connectAndLoad()
        }
    }

    /* ---------- 服务器地址与连接 ---------- */

    private fun normalizeBaseUrl(input: String?): String? {
        if (input == null) return null
        var raw = input.trim()
        if (raw.isEmpty()) return null
        if (!raw.contains("://")) raw = "http://$raw"
        val uri = Uri.parse(raw)
        var scheme = uri.scheme ?: return null
        scheme = scheme.lowercase(Locale.ROOT)
        if (scheme != "http" && scheme != "https") return null
        val host = uri.host
        if (host.isNullOrBlank()) return null
        val sb = StringBuilder()
        sb.append(scheme).append("://").append(host)
        if (uri.port != -1) sb.append(":").append(uri.port)
        return sb.toString()
    }

    private fun onSaveServer() {
        val base = normalizeBaseUrl(setupInput)
        if (base == null) {
            setupError = "地址格式不正确：请输入 http://IP:端口 或 https://域名"
            return
        }
        setupError = ""
        serverUrl = base
        prefs.edit().putString(KEY_SERVER_URL, serverUrl).apply()
        api.baseUrl = serverUrl
        connectAndLoad()
    }

    private fun openSetup() {
        setupInput = serverUrl
        setupError = ""
        screen = "setup"
    }

    private fun connectAndLoad() {
        screen = "loading"
        executor.execute {
            if (!api.health()) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    showOffline("后端服务未开启或无法连接")
                }
                return@execute
            }
            try {
                api.ensureUser()
                val ordersRes = api.listOrders()
                val cardsRes = api.listCards()
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    seenCardIds.clear()
                    seenPaymentOrderIds.clear()
                    applyData(ordersRes, cardsRes, initial = true)
                    screen = "main"
                    notifyPerm = currentNotificationPermission()
                    startPolling()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    showOffline(messageOf(e))
                }
            }
        }
    }

    private fun showOffline(detail: String) {
        offlineDetail = "后端服务不可用\n无法连接到 $serverUrl\n原因：$detail\n\n请确认电脑上的望航后端服务已开启（运行 启动服务.ps1），且手机与电脑处于同一 Wi-Fi，然后点击重试。"
        screen = "offline"
    }

    private fun refreshData(silent: Boolean) {
        if (polling || serverUrl.isEmpty()) return
        polling = true
        if (!silent) statusLine = "正在刷新…"
        executor.execute {
            try {
                api.ensureUser()
                val ordersRes = api.listOrders()
                val cardsRes = api.listCards()
                runOnUiThread {
                    polling = false
                    if (destroyed) return@runOnUiThread
                    applyData(ordersRes, cardsRes, initial = false)
                    if (!silent) toast("已刷新")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    polling = false
                    if (destroyed) return@runOnUiThread
                    val msg = messageOf(e)
                    statusLine = "服务不可用：$msg"
                    if (!silent) toast(msg)
                }
            }
        }
    }

    private fun applyData(ordersRes: JSONObject, cardsRes: JSONObject, initial: Boolean) {
        orders = parseOrders(ordersRes)
        cards = parseCards(cardsRes)
        val pendingCards = cards.count { it.status == "pending" }
        statusLine = "在线 · 委托 ${orders.size} · 决策卡 ${cards.size}" +
            if (pendingCards > 0) "（待处理 $pendingCards）" else ""
        detectNewNotifications(initial)
    }

    private fun detectNewNotifications(initial: Boolean) {
        if (initial) {
            cards.forEach { seenCardIds.add(it.id) }
            orders.filter { it.status == "awaiting_payment" }.forEach { seenPaymentOrderIds.add(it.id) }
            return
        }
        cards.forEach { card ->
            if (seenCardIds.add(card.id) && card.status == "pending") {
                showSystemNotification("望航 · 蹲到了", card.title.ifBlank { "有新的决策卡" })
            }
        }
        orders.forEach { order ->
            if (order.status == "awaiting_payment" && seenPaymentOrderIds.add(order.id)) {
                showSystemNotification("望航 · 待付款提醒", "${order.target} 已锁定意向价，请到官方页面付款")
            }
        }
    }

    private fun parseOrders(res: JSONObject): List<OrderItem> {
        val arr = res.optJSONArray("orders") ?: return emptyList()
        val list = ArrayList<OrderItem>()
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            val conditions = ArrayList<Pair<String, String>>()
            val cond = o.optJSONObject("conditions")
            if (cond != null) {
                val keys = cond.keys()
                while (keys.hasNext()) {
                    val key = keys.next()
                    val value = cond.optString(key, "")
                    if (value.isNotEmpty()) conditions.add(conditionLabel(key) to value)
                }
            }
            val payObj = o.optJSONObject("payment")
            val payment = if (payObj != null) {
                PaymentInfo(
                    payObj.optString("url", ""),
                    payObj.optInt("total", 0),
                    payObj.optString("deadline_local", "")
                )
            } else {
                null
            }
            list.add(
                OrderItem(
                    id = o.optLong("id"),
                    target = o.optString("target", ""),
                    status = o.optString("status", ""),
                    budgetMax = if (o.isNull("budget_max")) null else o.optInt("budget_max"),
                    quantity = o.optInt("quantity", 1),
                    validUntilLocal = o.optString("valid_until_local", ""),
                    conditions = conditions,
                    payment = payment
                )
            )
        }
        return list
    }

    private fun parseCards(res: JSONObject): List<CardItem> {
        val arr = res.optJSONArray("cards") ?: return emptyList()
        val list = ArrayList<CardItem>()
        for (i in 0 until arr.length()) {
            val c = arr.optJSONObject(i) ?: continue
            val price = c.optInt("price", 0)
            val quantity = c.optInt("quantity", 1)
            val breakdown = c.optJSONObject("passenger_breakdown")
            val total = if (breakdown != null && breakdown.optInt("total_price", 0) > 0) {
                breakdown.optInt("total_price")
            } else {
                price * quantity
            }
            val reasons = ArrayList<String>()
            val reasonsArr = c.optJSONArray("reasons")
            if (reasonsArr != null) {
                for (j in 0 until reasonsArr.length()) {
                    val reason = reasonsArr.optString(j, "")
                    if (reason.isNotEmpty()) reasons.add(reason)
                }
            }
            list.add(
                CardItem(
                    id = c.optLong("id"),
                    title = c.optString("title", "决策卡"),
                    status = c.optString("status", ""),
                    price = price,
                    quantity = quantity,
                    totalPrice = total,
                    deadlineLocal = c.optString("deadline_local", ""),
                    reasons = reasons,
                    sourceNote = c.optString("source_note", "")
                )
            )
        }
        return list
    }

    private fun startPolling() {
        mainHandler.removeCallbacks(pollRunnable)
        mainHandler.postDelayed(pollRunnable, POLL_INTERVAL_MS)
    }

    /* ---------- 委托操作 ---------- */

    private fun parseAndPreview(text: String) {
        toast("正在解析…")
        executor.execute {
            try {
                val res = api.parseOrder(text)
                val spec = res.optJSONObject("spec") ?: throw ApiClient.ApiException(500, "解析结果为空")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    val target = spec.optString("target", "")
                    if (target.isEmpty()) {
                        messageDialog = MessageDialogState(
                            "还缺少目标",
                            "没有解析出明确的出发地/目的地，请换个说法再试，例如「明天福州飞成都的机票，预算800，两张」。"
                        )
                        return@runOnUiThread
                    }
                    if (spec.optString("category", "") != "flight") {
                        messageDialog = MessageDialogState(
                            "当前仅支持真实机票委托",
                            "请把描述写清楚，例如「明天福州飞成都的机票，预算800，两张」。"
                        )
                        return@runOnUiThread
                    }
                    pendingSpec = spec
                    previewText = buildPreviewText(spec)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) toast(messageOf(e))
                }
            }
        }
    }

    private fun buildPreviewText(spec: JSONObject): String {
        val sb = StringBuilder()
        sb.append("目标：").append(spec.optString("target", "")).append("\n")
        sb.append("类别：").append(categoryLabel(spec.optString("category", "other"))).append("\n")
        if (!spec.isNull("quantity")) sb.append("数量：").append(spec.optInt("quantity")).append("\n")
        if (!spec.isNull("budget_max")) sb.append("预算：¥").append(spec.optInt("budget_max")).append("/张\n")
        val cond = spec.optJSONObject("conditions")
        val condText = formatConditions(cond)
        if (condText.isNotEmpty()) sb.append("条件：").append(condText).append("\n")
        val questions = spec.optJSONArray("follow_up_questions")
        if (questions != null && questions.length() > 0) {
            sb.append("需要补充：")
            for (i in 0 until questions.length()) {
                if (i > 0) sb.append(" ")
                sb.append(questions.optString(i))
            }
            sb.append("\n")
        }
        sb.append("\n确认后将创建并立即开始盯守（真实模式，只查真实票价）。")
        return sb.toString()
    }

    private fun formatConditions(conditions: JSONObject?): String {
        if (conditions == null || conditions.length() == 0) return ""
        val parts = ArrayList<String>()
        val keys = conditions.keys()
        while (keys.hasNext()) {
            val key = keys.next()
            val value = conditions.optString(key, "")
            if (value.isNotEmpty()) parts.add("${conditionLabel(key)} $value")
        }
        return parts.joinToString(" · ")
    }

    private fun createAndActivate(spec: JSONObject) {
        executor.execute {
            try {
                val created = api.createOrder(spec)
                val order = created.optJSONObject("order") ?: throw ApiClient.ApiException(500, "创建委托失败")
                api.activateOrder(order.optLong("id"))
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    toast("好，开始帮你盯了")
                    refreshData(false)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) toast(messageOf(e))
                }
            }
        }
    }

    private fun refreshOrder(orderId: Long) {
        toast("正在触发真实查价…")
        executor.execute {
            try {
                val res = api.refreshOrder(orderId)
                val pending = res.optBoolean("pending", false)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    toast(if (pending) "后台查价中，稍后刷新查看结果" else "查价完成，已刷新")
                    refreshData(false)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) toast(messageOf(e))
                }
            }
        }
    }

    private fun confirmCancel(orderId: Long) {
        confirmDialog = ConfirmDialogState(
            "取消委托",
            "确定要终止委托 #$orderId 吗？",
            "确定取消"
        ) {
            executor.execute {
                try {
                    api.cancelOrder(orderId)
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        toast("已取消委托")
                        refreshData(false)
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (!destroyed) toast(messageOf(e))
                    }
                }
            }
        }
    }

    private fun confirmPayment(orderId: Long, orderNo: String, amount: Int?) {
        executor.execute {
            try {
                api.confirmPayment(orderId, orderNo, amount)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    toast("已确认付款，回执已写入审计链")
                    refreshData(false)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) toast(messageOf(e))
                }
            }
        }
    }

    private fun abandonPayment(orderId: Long) {
        confirmDialog = ConfirmDialogState(
            "没付，继续盯",
            "确认没付款并回到蹲守状态继续盯价吗？",
            "继续盯"
        ) {
            executor.execute {
                try {
                    api.abandonPayment(orderId)
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        toast("好，没付就继续帮你盯着")
                        refreshData(false)
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (!destroyed) toast(messageOf(e))
                    }
                }
            }
        }
    }

    private fun showReceipts(orderId: Long) {
        executor.execute {
            try {
                val res = api.getReceipts(orderId)
                val receipts = res.optJSONArray("receipts")
                val sb = StringBuilder()
                if (receipts == null || receipts.length() == 0) {
                    sb.append("暂无回执")
                } else {
                    for (i in 0 until receipts.length()) {
                        val r = receipts.optJSONObject(i) ?: continue
                        sb.append("#").append(r.optLong("id")).append(" ")
                            .append(receiptActionLabel(r.optString("action", "")))
                            .append(" · ").append(r.optString("created_at_local", "")).append("\n")
                        val detail = r.optJSONObject("detail")
                        if (detail != null && detail.length() > 0) {
                            var d = detail.toString()
                            if (d.length > 180) d = d.substring(0, 180) + "…"
                            sb.append(d).append("\n")
                        }
                    }
                }
                val text = sb.toString()
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    receiptsTitle = "回执 · 委托 #$orderId"
                    receiptsText = text
                    showReceiptsDialog = true
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) toast(messageOf(e))
                }
            }
        }
    }

    private fun confirmCard(cardId: Long) {
        toast("正在确认并获取官方链接…")
        executor.execute {
            try {
                val res = api.confirmCard(cardId)
                val booking = res.optJSONObject("booking")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    if (booking != null && booking.optString("mode") == "booking_link") {
                        val url = booking.optString("url", "")
                        toast("已确认，正在打开飞猪官方页面…")
                        openUrl(url)
                    } else if (booking != null) {
                        toast("订好了，订单号 ${booking.optString("order_no", "")}")
                    } else {
                        toast("已确认")
                    }
                    refreshData(false)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) toast(messageOf(e))
                }
            }
        }
    }

    private fun rejectCard(cardId: Long) {
        executor.execute {
            try {
                api.rejectCard(cardId)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    toast("好的，先不要这个，继续帮你盯")
                    refreshData(false)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) toast(messageOf(e))
                }
            }
        }
    }

    /* ---------- 我的数据 ---------- */

    private fun exportData() {
        toast("正在导出审计包…")
        executor.execute {
            try {
                val data = api.exportData()
                val json = data.toString(2)
                val uid = api.userId
                val shortId = if (uid.length > 12) uid.substring(0, 12) else uid
                val fileName = "wingwatch-audit-${shortId.ifEmpty { "me" }}.json"
                val location = saveTextToDownloads(fileName, "application/json", json)
                runOnUiThread {
                    if (!destroyed) toast("审计包已导出：$location")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) toast(messageOf(e))
                }
            }
        }
    }

    private fun confirmDeleteData() {
        confirmDialog = ConfirmDialogState(
            "删除全部数据",
            "将彻底删除当前匿名身份下的全部委托、决策卡、回执与设置，不可恢复。确定继续吗？",
            "确认删除"
        ) {
            executor.execute {
                try {
                    api.deleteData()
                    api.clearCreds()
                    api.register()
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        seenCardIds.clear()
                        seenPaymentOrderIds.clear()
                        toast("已删除全部数据并生成新匿名身份")
                        refreshData(false)
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (!destroyed) toast(messageOf(e))
                    }
                }
            }
        }
    }

    private fun saveTextToDownloads(fileName: String, mimeType: String, content: String): String {
        val bytes = content.toByteArray(StandardCharsets.UTF_8)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val values = ContentValues()
            values.put(MediaStore.Downloads.DISPLAY_NAME, fileName)
            values.put(MediaStore.Downloads.MIME_TYPE, mimeType)
            values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/WingWatch")
            values.put(MediaStore.Downloads.IS_PENDING, 1)
            val uri = contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: throw IllegalStateException("无法创建下载文件")
            contentResolver.openOutputStream(uri)?.use { out ->
                out.write(bytes)
            } ?: throw IllegalStateException("无法写入下载文件")
            val done = ContentValues()
            done.put(MediaStore.Downloads.IS_PENDING, 0)
            contentResolver.update(uri, done, null, null)
            return "下载/WingWatch/$fileName"
        }
        val baseDir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS)
            ?: throw IllegalStateException("外部存储不可用")
        val dir = File(baseDir, "WingWatch")
        if (!dir.exists() && !dir.mkdirs()) throw IllegalStateException("无法创建下载目录")
        val outFile = File(dir, fileName)
        FileOutputStream(outFile).use { out -> out.write(bytes) }
        return outFile.absolutePath
    }

    /* ---------- 原生系统通知 ---------- */

    private fun ensureNotificationChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
        if (manager.getNotificationChannel(NOTIFY_CHANNEL_ID) != null) return
        val channel = NotificationChannel(
            NOTIFY_CHANNEL_ID, "望航提醒", NotificationManager.IMPORTANCE_HIGH
        )
        channel.description = "决策卡、待付款变化与出行提醒"
        channel.enableVibration(true)
        manager.createNotificationChannel(channel)
    }

    private fun notificationsEnabled(): Boolean {
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
        return manager != null && manager.areNotificationsEnabled()
    }

    private fun currentNotificationPermission(): String {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                return if (prefs.getBoolean(KEY_NOTIFY_ASKED, false)) "denied" else "default"
            }
        }
        return if (notificationsEnabled()) "granted" else "denied"
    }

    private fun requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            prefs.edit().putBoolean(KEY_NOTIFY_ASKED, true).apply()
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQ_NOTIFY_PERMISSION)
            return
        }
        notifyPerm = currentNotificationPermission()
        toast(if (notifyPerm == "granted") "系统通知已开启" else "系统通知未授权，请在系统设置中允许通知")
    }

    private fun openNotificationSettings() {
        try {
            val intent = Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
            intent.putExtra(Settings.EXTRA_APP_PACKAGE, packageName)
            startActivity(intent)
        } catch (_: Exception) {
            try {
                startActivity(Intent(Settings.ACTION_SETTINGS))
            } catch (_: Exception) {
                toast("无法打开系统设置")
            }
        }
    }

    private fun showSystemNotification(title: String, body: String) {
        if (currentNotificationPermission() != "granted") return
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
        ensureNotificationChannel()
        var safeTitle = title.trim().ifEmpty { "望航" }
        if (safeTitle.length > 80) safeTitle = safeTitle.substring(0, 80)
        var safeBody = body.trim()
        if (safeBody.length > 500) safeBody = safeBody.substring(0, 500)
        val intent = Intent(this, MainActivity::class.java)
        intent.flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        val pendingIntent = PendingIntent.getActivity(
            this, 0, intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, NOTIFY_CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this).setPriority(Notification.PRIORITY_HIGH)
                .setDefaults(Notification.DEFAULT_ALL)
        }
        builder.setSmallIcon(R.drawable.ic_stat_notify)
            .setContentTitle(safeTitle)
            .setContentText(safeBody)
            .setStyle(Notification.BigTextStyle().bigText(safeBody))
            .setAutoCancel(true)
            .setShowWhen(true)
            .setContentIntent(pendingIntent)
        manager.notify(NOTIFY_ID.incrementAndGet(), builder.build())
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_NOTIFY_PERMISSION) {
            notifyPerm = currentNotificationPermission()
            toast(if (notifyPerm == "granted") "已开启系统通知，蹲到票会弹通知" else "未授权系统通知，仍会在页面内提醒你")
        }
    }

    /* ---------- 通用方法 ---------- */

    private fun toast(text: String) {
        runOnUiThread {
            if (!destroyed) Toast.makeText(this, text, Toast.LENGTH_SHORT).show()
        }
    }

    private fun openUrl(url: String?) {
        if (url.isNullOrBlank()) {
            toast("没有可打开的链接")
            return
        }
        try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url.trim())))
        } catch (_: Exception) {
            toast("无法打开外部链接")
        }
    }

    private fun messageOf(e: Exception): String =
        e.message?.takeIf { it.isNotBlank() } ?: "网络请求失败，请检查后端服务"

    private fun conditionLabel(key: String): String = when (key) {
        "route" -> "航线"
        "date" -> "日期"
        "date_start" -> "起始日期"
        "date_end" -> "结束日期"
        "time_pref" -> "时段"
        "direct_only" -> "直飞"
        "cabin" -> "舱等"
        "airline" -> "航司"
        "flight_no" -> "航班号"
        "round_trip" -> "往返"
        "back_date" -> "返程日期"
        "back_route" -> "返程航线"
        "live_only" -> "真实模式"
        "adults" -> "成人"
        "children" -> "儿童"
        "infants" -> "婴儿"
        "min_checked_baggage_kg" -> "托运行李kg"
        "refundable" -> "可退"
        "changeable" -> "可改"
        else -> key
    }

    private fun categoryLabel(category: String): String = when (category) {
        "flight" -> "机票"
        "ticket" -> "票务"
        "restaurant" -> "餐厅"
        else -> "其他"
    }

    private fun orderStatusLabel(status: String): String = when (status) {
        "draft" -> "草稿"
        "watching" -> "蹲守中"
        "triggered" -> "已触发"
        "executing" -> "执行中"
        "awaiting_payment" -> "待付款"
        "executed" -> "已成交"
        "expired" -> "已过期"
        "cancelled" -> "已终止"
        else -> status
    }

    private fun cardStatusLabel(status: String): String = when (status) {
        "pending" -> "待确认"
        "confirmed" -> "已确认"
        "rejected" -> "已拒绝"
        "expired" -> "已过期"
        else -> status
    }

    private fun statusColor(status: String): Color = when (status) {
        "watching", "executed", "confirmed" -> WwSuccess
        "triggered", "awaiting_payment", "pending" -> WwWarning
        "cancelled", "expired", "rejected" -> WwTextMuted
        else -> WwPrimary
    }

    private fun isTerminal(status: String): Boolean =
        status == "executed" || status == "expired" || status == "cancelled"

    private fun receiptActionLabel(action: String): String = when (action) {
        "created" -> "创建委托"
        "activated" -> "开始蹲守"
        "matched" -> "命中条件"
        "notified" -> "已推送决策卡"
        "confirmed" -> "用户确认"
        "price_locked" -> "锁定意向价"
        "payment_confirmed" -> "确认已付款"
        "payment_abandoned" -> "没付继续盯"
        "executed" -> "已成交"
        "updated" -> "委托更新"
        "rejected" -> "用户拒绝"
        "expired" -> "委托过期"
        "blocked" -> "规则拦截"
        "cancelled" -> "用户取消"
        "execution_failed" -> "执行失败"
        "card_expired" -> "决策卡过期"
        "payment_change_notice" -> "待付款变化提醒"
        "payment_expiring" -> "待付款催办"
        "trip_reminder" -> "出行提醒"
        "data_deleted" -> "数据删除"
        else -> action
    }

    private fun notificationPermissionLabel(perm: String): String = when (perm) {
        "granted" -> "已开启"
        "denied" -> "未授权（可在系统设置中允许）"
        else -> "未开启"
    }

    /* ---------- 生命周期 ---------- */

    override fun onResume() {
        super.onResume()
        if (::prefs.isInitialized) {
            notifyPerm = currentNotificationPermission()
            if (screen == "main" && serverUrl.isNotEmpty()) startPolling()
        }
    }

    override fun onDestroy() {
        destroyed = true
        if (::mainHandler.isInitialized) mainHandler.removeCallbacksAndMessages(null)
        if (::executor.isInitialized) executor.shutdownNow()
        super.onDestroy()
    }

    /* ---------- Compose UI ---------- */

    @Composable
    private fun AppContent() {
        BackHandler(enabled = (screen == "setup" && serverUrl.isNotEmpty()) || (screen == "main" && currentTab != 0)) {
            if (screen == "setup") {
                screen = "main"
            } else if (screen == "main" && currentTab != 0) {
                currentTab = 0
            }
        }
        when (screen) {
            "setup" -> SetupScreen()
            "loading" -> LoadingScreen()
            "offline" -> OfflineScreen()
            else -> MainScreen()
        }
        if (showCreateDialog) CreateOrderDialog()
        pendingSpec?.let { spec ->
            AlertDialog(
                onDismissRequest = { pendingSpec = null },
                title = { Text("确认委托条件", fontWeight = FontWeight.Bold) },
                text = { Text(previewText, fontSize = 14.sp, lineHeight = 21.sp) },
                confirmButton = {
                    TextButton(onClick = {
                        pendingSpec = null
                        createAndActivate(spec)
                    }) { Text("确认创建") }
                },
                dismissButton = {
                    TextButton(onClick = { pendingSpec = null }) { Text("取消") }
                }
            )
        }
        paymentOrder?.let { order ->
            AlertDialog(
                onDismissRequest = { paymentOrder = null },
                title = { Text("我已付款 · 回填凭证", fontWeight = FontWeight.Bold) },
                text = {
                    Column {
                        Text("飞猪订单号（6–32 位字母/数字/短横线，可选）", fontSize = 12.sp, color = WwTextSecondary)
                        Spacer(Modifier.height(6.dp))
                        OutlinedTextField(
                            value = payOrderNo,
                            onValueChange = { payOrderNo = it },
                            modifier = Modifier.fillMaxWidth(),
                            singleLine = true,
                            placeholder = { Text("例如 1234567890") },
                            shape = RoundedCornerShape(10.dp)
                        )
                        Spacer(Modifier.height(10.dp))
                        Text("实付金额（元，可选）", fontSize = 12.sp, color = WwTextSecondary)
                        Spacer(Modifier.height(6.dp))
                        OutlinedTextField(
                            value = payAmount,
                            onValueChange = { payAmount = it },
                            modifier = Modifier.fillMaxWidth(),
                            singleLine = true,
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            placeholder = { Text("例如 1000") },
                            shape = RoundedCornerShape(10.dp)
                        )
                    }
                },
                confirmButton = {
                    TextButton(onClick = {
                        val amountText = payAmount.trim()
                        val amount = if (amountText.isEmpty()) null else amountText.toIntOrNull()
                        if (amountText.isNotEmpty() && amount == null) {
                            toast("实付金额需为整数")
                            return@TextButton
                        }
                        val no = payOrderNo.trim()
                        paymentOrder = null
                        confirmPayment(order.id, no, amount)
                    }) { Text("确认已付款") }
                },
                dismissButton = {
                    TextButton(onClick = { paymentOrder = null }) { Text("取消") }
                }
            )
        }
        if (showReceiptsDialog) {
            AlertDialog(
                onDismissRequest = { showReceiptsDialog = false },
                title = { Text(receiptsTitle, fontWeight = FontWeight.Bold) },
                text = {
                    Column(Modifier.verticalScroll(rememberScrollState())) {
                        Text(receiptsText, fontSize = 12.sp, lineHeight = 18.sp)
                    }
                },
                confirmButton = {
                    TextButton(onClick = { showReceiptsDialog = false }) { Text("关闭") }
                }
            )
        }
        messageDialog?.let { dialog ->
            AlertDialog(
                onDismissRequest = { messageDialog = null },
                title = { Text(dialog.title, fontWeight = FontWeight.Bold) },
                text = { Text(dialog.message) },
                confirmButton = {
                    TextButton(onClick = { messageDialog = null }) { Text("知道了") }
                }
            )
        }
        confirmDialog?.let { dialog ->
            AlertDialog(
                onDismissRequest = { confirmDialog = null },
                title = { Text(dialog.title, fontWeight = FontWeight.Bold) },
                text = { Text(dialog.message) },
                confirmButton = {
                    TextButton(onClick = {
                        confirmDialog = null
                        dialog.action()
                    }) { Text(dialog.positive, color = WwDanger) }
                },
                dismissButton = {
                    TextButton(onClick = { confirmDialog = null }) { Text("取消") }
                }
            )
        }
    }

    @Composable
    private fun SetupScreen() {
        Box(Modifier.fillMaxSize().background(WwPageBg)) {
            Column(
                Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(24.dp)
            ) {
                Spacer(Modifier.height(28.dp))
                Text("望航 WingWatch", fontSize = 28.sp, fontWeight = FontWeight.Bold, color = WwPrimary)
                Spacer(Modifier.height(6.dp))
                Text("纯原生 Compose 客户端 · 把无聊的守候外包出去", fontSize = 14.sp, color = WwTextSecondary)
                Spacer(Modifier.height(26.dp))
                Text("填写运行望航后端服务的电脑地址：", fontSize = 15.sp, color = WwTextPrimary)
                Spacer(Modifier.height(8.dp))
                OutlinedTextField(
                    value = setupInput,
                    onValueChange = {
                        setupInput = it
                        setupError = ""
                    },
                    modifier = Modifier.fillMaxWidth(),
                    label = { Text("后端服务地址") },
                    placeholder = { Text("http://192.168.1.100:8000") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                    shape = RoundedCornerShape(12.dp)
                )
                if (setupError.isNotEmpty()) {
                    Spacer(Modifier.height(6.dp))
                    Text(setupError, color = WwDanger, fontSize = 12.sp)
                }
                Spacer(Modifier.height(16.dp))
                Button(
                    onClick = { onSaveServer() },
                    modifier = Modifier.fillMaxWidth().height(50.dp),
                    shape = RoundedCornerShape(12.dp)
                ) {
                    Text("保存并进入", fontSize = 16.sp)
                }
                Spacer(Modifier.height(20.dp))
                ElevatedCard(
                    shape = RoundedCornerShape(16.dp),
                    colors = CardDefaults.elevatedCardColors(containerColor = Color.White),
                    elevation = CardDefaults.elevatedCardElevation(defaultElevation = 1.dp)
                ) {
                    Column(Modifier.padding(16.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Icon(Icons.Filled.Info, contentDescription = null, tint = WwPrimary, modifier = Modifier.size(18.dp))
                            Spacer(Modifier.width(6.dp))
                            Text("使用说明", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = WwTextPrimary)
                        }
                        Spacer(Modifier.height(8.dp))
                        Text(
                            "1. 在电脑上运行「启动服务.ps1」，手机与电脑连接同一 Wi-Fi。\n" +
                                "2. 填写电脑局域网地址，例如 http://192.168.1.100:8000（使用 -Https 启动时填 https:// 地址）。\n" +
                                "3. 只填 IP:端口 也可以，应用会自动补全 http://。",
                            fontSize = 13.sp,
                            color = WwTextSecondary,
                            lineHeight = 20.sp
                        )
                    }
                }
                Spacer(Modifier.height(12.dp))
                Text(
                    "提示：本应用为纯原生 Android 客户端（Jetpack Compose + Material 3），不内置后端；盯票、定时巡检与 AI 服务运行在你的电脑后端。",
                    fontSize = 12.sp,
                    color = WwTextMuted,
                    lineHeight = 18.sp
                )
            }
        }
    }

    @Composable
    private fun LoadingScreen() {
        Box(Modifier.fillMaxSize().background(WwPageBg), contentAlignment = Alignment.Center) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                CircularProgressIndicator(color = WwPrimary)
                Spacer(Modifier.height(16.dp))
                Text("正在连接后端服务…", color = WwTextSecondary, fontSize = 14.sp)
            }
        }
    }

    @Composable
    private fun OfflineScreen() {
        Box(Modifier.fillMaxSize().background(WwPageBg), contentAlignment = Alignment.Center) {
            Column(
                Modifier.fillMaxWidth().padding(32.dp),
                horizontalAlignment = Alignment.CenterHorizontally
            ) {
                Icon(Icons.Filled.Warning, contentDescription = null, tint = WwWarning, modifier = Modifier.size(52.dp))
                Spacer(Modifier.height(10.dp))
                Text("服务不可用", fontSize = 22.sp, fontWeight = FontWeight.Bold, color = WwTextPrimary)
                Spacer(Modifier.height(12.dp))
                Text(
                    offlineDetail,
                    fontSize = 14.sp,
                    color = WwTextSecondary,
                    textAlign = TextAlign.Center,
                    lineHeight = 21.sp
                )
                Spacer(Modifier.height(24.dp))
                Button(
                    onClick = { connectAndLoad() },
                    modifier = Modifier.fillMaxWidth().height(48.dp),
                    shape = RoundedCornerShape(12.dp)
                ) {
                    Text("重试", fontSize = 15.sp)
                }
                Spacer(Modifier.height(6.dp))
                TextButton(onClick = { openSetup() }) {
                    Text("更改服务器地址")
                }
            }
        }
    }

    @OptIn(ExperimentalMaterial3Api::class)
    @Composable
    private fun MainScreen() {
        Scaffold(
            containerColor = WwPageBg,
            topBar = {
                TopAppBar(
                    title = { Text("望航 WingWatch", fontWeight = FontWeight.Bold) },
                    colors = TopAppBarDefaults.topAppBarColors(
                        containerColor = WwPrimary,
                        titleContentColor = Color.White,
                        actionIconContentColor = Color.White
                    ),
                    actions = {
                        IconButton(onClick = { refreshData(false) }) {
                            Icon(Icons.Filled.Refresh, contentDescription = "刷新")
                        }
                        IconButton(onClick = { openSetup() }) {
                            Icon(Icons.Filled.Settings, contentDescription = "设置")
                        }
                    }
                )
            },
            bottomBar = {
                NavigationBar(containerColor = Color.White) {
                    NavigationBarItem(
                        selected = currentTab == 0,
                        onClick = { currentTab = 0 },
                        icon = { Icon(Icons.Filled.List, contentDescription = null) },
                        label = { Text("委托") }
                    )
                    NavigationBarItem(
                        selected = currentTab == 1,
                        onClick = { currentTab = 1 },
                        icon = { Icon(Icons.Filled.Notifications, contentDescription = null) },
                        label = { Text("决策卡") }
                    )
                    NavigationBarItem(
                        selected = currentTab == 2,
                        onClick = { currentTab = 2 },
                        icon = { Icon(Icons.Filled.Person, contentDescription = null) },
                        label = { Text("我的") }
                    )
                }
            }
        ) { padding ->
            Column(Modifier.padding(padding).fillMaxSize()) {
                if (notifyPerm != "granted") NotifyBanner()
                Text(
                    statusLine,
                    fontSize = 12.sp,
                    color = WwTextSecondary,
                    modifier = Modifier.padding(horizontal = 14.dp, vertical = 6.dp)
                )
                when (currentTab) {
                    0 -> OrdersTab()
                    1 -> CardsTab()
                    else -> MineTab()
                }
            }
        }
    }

    @Composable
    private fun NotifyBanner() {
        Surface(
            color = Color(0xFFFFF7E6),
            shape = RoundedCornerShape(12.dp),
            modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp)
        ) {
            Row(
                Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    if (notifyPerm == "default") "开启系统通知，蹲到票第一时间弹给你"
                    else "系统通知未授权：可在系统设置中允许通知",
                    modifier = Modifier.weight(1f),
                    fontSize = 12.sp,
                    color = Color(0xFF8A5A00)
                )
                TextButton(onClick = {
                    if (notifyPerm == "denied") openNotificationSettings() else requestNotificationPermission()
                }) {
                    Text(if (notifyPerm == "default") "开启通知" else "去设置", fontSize = 12.sp)
                }
            }
        }
    }

    @Composable
    private fun OrdersTab() {
        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            item {
                Button(
                    onClick = {
                        createText = ""
                        showCreateDialog = true
                    },
                    modifier = Modifier.fillMaxWidth().height(46.dp),
                    shape = RoundedCornerShape(12.dp)
                ) {
                    Icon(Icons.Filled.Add, contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.width(4.dp))
                    Text("新建真实机票委托", fontSize = 14.sp)
                }
            }
            if (orders.isEmpty()) {
                item {
                    EmptyCard("还没有委托，点上方按钮用一句话创建，例如「明天福州飞成都的机票，预算800，两张」。")
                }
            }
            items(orders, key = { it.id }) { order ->
                OrderCard(order)
            }
        }
    }

    @Composable
    private fun OrderCard(order: OrderItem) {
        ElevatedCard(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(16.dp),
            colors = CardDefaults.elevatedCardColors(containerColor = Color.White),
            elevation = CardDefaults.elevatedCardElevation(defaultElevation = 1.dp)
        ) {
            Column(Modifier.padding(16.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        "#${order.id} ${order.target}",
                        fontWeight = FontWeight.Bold,
                        fontSize = 16.sp,
                        color = WwTextPrimary,
                        modifier = Modifier.weight(1f)
                    )
                    StatusChip(orderStatusLabel(order.status), statusColor(order.status))
                }
                Spacer(Modifier.height(4.dp))
                val budget = order.budgetMax?.let { "¥$it/张" } ?: "不限"
                val valid = if (order.validUntilLocal.isNotEmpty()) " · 有效期至 ${order.validUntilLocal}" else ""
                Text("预算 $budget · 数量 ${order.quantity}$valid", fontSize = 13.sp, color = WwTextSecondary)
                if (order.conditions.isNotEmpty()) {
                    Spacer(Modifier.height(4.dp))
                    Text(
                        order.conditions.joinToString(" · ") { "${it.first} ${it.second}" },
                        fontSize = 12.sp,
                        color = WwTextMuted,
                        lineHeight = 18.sp
                    )
                }
                val pay = order.payment
                if (order.status == "awaiting_payment" && pay != null) {
                    Spacer(Modifier.height(8.dp))
                    Surface(color = Color(0xFFFFF7E6), shape = RoundedCornerShape(10.dp)) {
                        Column(Modifier.fillMaxWidth().padding(10.dp)) {
                            Text("待付款 ¥${pay.total} · 截止 ${pay.deadlineLocal}", color = WwWarning, fontWeight = FontWeight.Bold, fontSize = 13.sp)
                            Spacer(Modifier.height(8.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Button(
                                    onClick = { openUrl(pay.url) },
                                    modifier = Modifier.weight(1f),
                                    contentPadding = PaddingValues(horizontal = 8.dp),
                                    shape = RoundedCornerShape(10.dp)
                                ) { Text("去官方付款", fontSize = 13.sp) }
                                OutlinedButton(
                                    onClick = {
                                        payOrderNo = ""
                                        payAmount = if (pay.total > 0) pay.total.toString() else ""
                                        paymentOrder = order
                                    },
                                    modifier = Modifier.weight(1f),
                                    contentPadding = PaddingValues(horizontal = 8.dp),
                                    shape = RoundedCornerShape(10.dp)
                                ) { Text("我已付款", fontSize = 13.sp) }
                            }
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                TextButton(onClick = { abandonPayment(order.id) }, modifier = Modifier.weight(1f)) {
                                    Text("没付，继续盯", fontSize = 12.sp)
                                }
                                TextButton(onClick = { showReceipts(order.id) }, modifier = Modifier.weight(1f)) {
                                    Text("回执", fontSize = 12.sp)
                                }
                            }
                        }
                    }
                } else {
                    Spacer(Modifier.height(8.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (order.status == "watching" || order.status == "draft" || order.status == "triggered") {
                            Button(
                                onClick = { refreshOrder(order.id) },
                                modifier = Modifier.weight(1f),
                                contentPadding = PaddingValues(horizontal = 6.dp),
                                shape = RoundedCornerShape(10.dp)
                            ) { Text("立即查价", fontSize = 13.sp) }
                        }
                        OutlinedButton(
                            onClick = { showReceipts(order.id) },
                            modifier = Modifier.weight(1f),
                            contentPadding = PaddingValues(horizontal = 6.dp),
                            shape = RoundedCornerShape(10.dp)
                        ) { Text("回执", fontSize = 13.sp) }
                        if (!isTerminal(order.status)) {
                            TextButton(
                                onClick = { confirmCancel(order.id) },
                                modifier = Modifier.weight(1f),
                                colors = ButtonDefaults.textButtonColors(contentColor = WwDanger)
                            ) { Text("取消委托", fontSize = 13.sp) }
                        }
                    }
                }
            }
        }
    }

    @Composable
    private fun CardsTab() {
        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            if (cards.isEmpty()) {
                item { EmptyCard("暂无决策卡：蹲到符合条件的机会时会出现在这里。") }
            }
            items(cards, key = { it.id }) { card ->
                DecisionCard(card)
            }
        }
    }

    @Composable
    private fun DecisionCard(card: CardItem) {
        ElevatedCard(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(16.dp),
            colors = CardDefaults.elevatedCardColors(containerColor = Color.White),
            elevation = CardDefaults.elevatedCardElevation(defaultElevation = 1.dp)
        ) {
            Column(Modifier.padding(16.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        card.title,
                        fontWeight = FontWeight.Bold,
                        fontSize = 15.sp,
                        color = WwTextPrimary,
                        modifier = Modifier.weight(1f)
                    )
                    StatusChip(cardStatusLabel(card.status), statusColor(card.status))
                }
                Spacer(Modifier.height(4.dp))
                Text("截止 ${card.deadlineLocal}", fontSize = 12.sp, color = WwTextMuted)
                Spacer(Modifier.height(8.dp))
                Text("¥${card.price} × ${card.quantity} = ¥${card.totalPrice}", fontSize = 19.sp, fontWeight = FontWeight.Bold, color = WwPrimary)
                if (card.reasons.isNotEmpty()) {
                    Spacer(Modifier.height(8.dp))
                    Text(
                        card.reasons.joinToString("\n") { "· $it" },
                        fontSize = 12.sp,
                        color = WwTextSecondary,
                        lineHeight = 18.sp
                    )
                }
                if (card.sourceNote.isNotEmpty()) {
                    Spacer(Modifier.height(4.dp))
                    Text("来源：${card.sourceNote}", fontSize = 12.sp, color = WwTextMuted)
                }
                if (card.status == "pending") {
                    Spacer(Modifier.height(10.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(
                            onClick = { confirmCard(card.id) },
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(10.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = WwSuccess)
                        ) { Text("同意购买", fontSize = 13.sp) }
                        OutlinedButton(
                            onClick = { rejectCard(card.id) },
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(10.dp)
                        ) { Text("不要了", fontSize = 13.sp) }
                    }
                }
            }
        }
    }

    @Composable
    private fun MineTab() {
        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            item {
                SectionCard("身份与连接") {
                    Text("服务器：$serverUrl", fontSize = 13.sp, color = WwTextSecondary)
                    Spacer(Modifier.height(4.dp))
                    Text("用户 ID：${api.userId.ifEmpty { "未注册" }}", fontSize = 13.sp, color = WwTextSecondary)
                    Spacer(Modifier.height(4.dp))
                    Text("匿名身份凭证已保存在本机，仅用于访问自己的委托与决策卡。", fontSize = 12.sp, color = WwTextMuted)
                    Spacer(Modifier.height(10.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(
                            onClick = { openSetup() },
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(10.dp),
                            contentPadding = PaddingValues(horizontal = 8.dp)
                        ) { Text("更改服务器地址", fontSize = 13.sp) }
                        OutlinedButton(
                            onClick = { refreshData(false) },
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(10.dp),
                            contentPadding = PaddingValues(horizontal = 8.dp)
                        ) { Text("刷新数据", fontSize = 13.sp) }
                    }
                }
            }
            item {
                SectionCard("系统通知") {
                    Text(
                        "当前状态：${notificationPermissionLabel(notifyPerm)}",
                        fontSize = 13.sp,
                        fontWeight = FontWeight.Bold,
                        color = if (notifyPerm == "granted") WwSuccess else WwWarning
                    )
                    Spacer(Modifier.height(4.dp))
                    Text(
                        "开启后，App 运行或后台存活时收到决策卡、待付款提醒会弹出系统通知；App 被系统彻底杀掉后需依赖后端外部通知通道。",
                        fontSize = 12.sp,
                        color = WwTextMuted,
                        lineHeight = 18.sp
                    )
                    Spacer(Modifier.height(10.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (notifyPerm == "granted") {
                            Button(
                                onClick = { showSystemNotification("望航 · 测试通知", "原生系统通知已开启") },
                                modifier = Modifier.weight(1f),
                                shape = RoundedCornerShape(10.dp),
                                contentPadding = PaddingValues(horizontal = 8.dp)
                            ) { Text("发送测试通知", fontSize = 13.sp) }
                        } else if (notifyPerm == "default") {
                            Button(
                                onClick = { requestNotificationPermission() },
                                modifier = Modifier.weight(1f),
                                shape = RoundedCornerShape(10.dp),
                                contentPadding = PaddingValues(horizontal = 8.dp)
                            ) { Text("开启系统通知", fontSize = 13.sp) }
                        } else {
                            Button(
                                onClick = { openNotificationSettings() },
                                modifier = Modifier.weight(1f),
                                shape = RoundedCornerShape(10.dp),
                                contentPadding = PaddingValues(horizontal = 8.dp),
                                colors = ButtonDefaults.buttonColors(containerColor = WwWarning)
                            ) { Text("打开系统通知设置", fontSize = 12.sp) }
                        }
                        OutlinedButton(
                            onClick = { openNotificationSettings() },
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(10.dp),
                            contentPadding = PaddingValues(horizontal = 8.dp)
                        ) { Text("通知设置", fontSize = 13.sp) }
                    }
                }
            }
            item {
                SectionCard("我的数据") {
                    Text("导出 JSON 审计包（含回执审计链）或彻底删除全部数据；删除不可恢复。", fontSize = 12.sp, color = WwTextMuted)
                    Spacer(Modifier.height(10.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(
                            onClick = { exportData() },
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(10.dp)
                        ) { Text("导出数据", fontSize = 13.sp) }
                        OutlinedButton(
                            onClick = { confirmDeleteData() },
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(10.dp),
                            colors = ButtonDefaults.outlinedButtonColors(contentColor = WwDanger)
                        ) { Text("删除全部数据", fontSize = 13.sp) }
                    }
                }
            }
            item {
                SectionCard("关于") {
                    Text(
                        "望航 WingWatch 纯原生 Compose Android 客户端 v4.7\n" +
                            "真实盯票、AI 与推送服务运行在电脑后端；本应用不内置后端，不代付、不自动下单、不绕过登录/验证码。",
                        fontSize = 12.sp,
                        color = WwTextMuted,
                        lineHeight = 18.sp
                    )
                }
            }
        }
    }

    @Composable
    private fun SectionCard(title: String, content: @Composable ColumnScope.() -> Unit) {
        ElevatedCard(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(16.dp),
            colors = CardDefaults.elevatedCardColors(containerColor = Color.White),
            elevation = CardDefaults.elevatedCardElevation(defaultElevation = 1.dp)
        ) {
            Column(Modifier.padding(16.dp)) {
                Text(title, fontWeight = FontWeight.Bold, fontSize = 16.sp, color = WwTextPrimary)
                Spacer(Modifier.height(8.dp))
                content()
            }
        }
    }

    @Composable
    private fun StatusChip(label: String, color: Color) {
        Surface(color = color.copy(alpha = 0.12f), shape = RoundedCornerShape(50)) {
            Text(
                label,
                color = color,
                fontSize = 11.sp,
                fontWeight = FontWeight.Bold,
                modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp)
            )
        }
    }

    @Composable
    private fun EmptyCard(text: String) {
        ElevatedCard(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(16.dp),
            colors = CardDefaults.elevatedCardColors(containerColor = Color.White),
            elevation = CardDefaults.elevatedCardElevation(defaultElevation = 1.dp)
        ) {
            Text(
                text,
                fontSize = 13.sp,
                color = WwTextMuted,
                textAlign = TextAlign.Center,
                modifier = Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 34.dp)
            )
        }
    }

    @Composable
    private fun CreateOrderDialog() {
        AlertDialog(
            onDismissRequest = { showCreateDialog = false },
            title = { Text("新建真实机票委托", fontWeight = FontWeight.Bold) },
            text = {
                Column {
                    Text("用一句话描述，例如：明天福州飞成都的机票，预算800，两张", fontSize = 12.sp, color = WwTextSecondary)
                    Spacer(Modifier.height(8.dp))
                    OutlinedTextField(
                        value = createText,
                        onValueChange = { createText = it },
                        modifier = Modifier.fillMaxWidth(),
                        minLines = 3,
                        placeholder = { Text("明天福州飞成都的机票，预算800，两张") },
                        shape = RoundedCornerShape(10.dp)
                    )
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    val text = createText.trim()
                    if (text.isEmpty()) {
                        toast("请先输入委托内容")
                    } else {
                        showCreateDialog = false
                        parseAndPreview(text)
                    }
                }) { Text("解析") }
            },
            dismissButton = {
                TextButton(onClick = { showCreateDialog = false }) { Text("取消") }
            }
        )
    }

    companion object {
        private const val PREFS = "wingwatch"
        private const val KEY_SERVER_URL = "server_url"
        private const val KEY_NOTIFY_ASKED = "notify_permission_asked"
        private const val REQ_NOTIFY_PERMISSION = 1003
        private const val NOTIFY_CHANNEL_ID = "wingwatch_alerts"
        private const val POLL_INTERVAL_MS = 15000L
        private val NOTIFY_ID = AtomicInteger(1000)
    }
}
