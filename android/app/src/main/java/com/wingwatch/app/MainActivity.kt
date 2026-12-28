package com.wingwatch.app

import android.Manifest
import android.app.NotificationManager
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.provider.Settings
import android.util.Base64
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.wingwatch.app.ui.WingWatchTheme
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.nio.charset.StandardCharsets
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

class MainActivity : ComponentActivity() {
    internal lateinit var prefs: SharedPreferences
    internal lateinit var api: ApiClient
    private lateinit var executor: ExecutorService
    private lateinit var mainHandler: Handler

    /* ---------- 全局 / 连接状态 ---------- */
    internal var screen by mutableStateOf("discovering")
    internal var discoveryText by mutableStateOf("正在连接望航服务器…")
    internal var offlineDetail by mutableStateOf("")
    internal var serverUrl by mutableStateOf("")
    internal var serverInput by mutableStateOf("")
    internal var serverBusy by mutableStateOf(false)
    internal var online by mutableStateOf(false)
    internal var statusLine by mutableStateOf("")
    internal var notifyPerm by mutableStateOf("default")
    private var deepLinkOrderId by mutableStateOf<Long?>(null)
    private var deepLinkCardId by mutableStateOf<Long?>(null)

    private var destroyed = false
    private var discoveryRunning = false
    private var discoveryGeneration = 0
    private var refreshInFlight = false
    private var consecutiveFailures = 0
    private var polling = false
    private var identityGeneration = 0

    /* ---------- 主列表 / 简报 ---------- */
    internal var orders by mutableStateOf<List<OrderItem>>(emptyList())
    internal var cards by mutableStateOf<List<CardItem>>(emptyList())
    internal var serviceStatus by mutableStateOf<JSONObject?>(null)
    internal var dailyBrief by mutableStateOf<JSONObject?>(null)
    internal var dailyBriefBusy by mutableStateOf(false)

    /* ---------- AI 主理值守：站会 / 策略师 / 购买顾问 / 可逆小代办 / 周复盘 ---------- */
    internal var standup by mutableStateOf<JSONObject?>(null)
    internal var standupReplyBusy by mutableStateOf(false)
    internal var standupReplyInput by mutableStateOf("")
    internal var standupReplyResult by mutableStateOf<JSONObject?>(null)
    internal var strategyOrder by mutableStateOf<OrderItem?>(null)
    internal var strategyPlan by mutableStateOf<JSONObject?>(null)
    internal var strategyLoading by mutableStateOf(false)
    internal var strategyError by mutableStateOf("")
    internal var strategyBusyId by mutableStateOf("")
    internal var aiHubOpen by mutableStateOf(false)
    internal var aiHubLoading by mutableStateOf(false)
    internal var aiHubError by mutableStateOf("")
    internal var aiHubBusyId by mutableStateOf("")
    internal var weeklyReview by mutableStateOf<JSONObject?>(null)
    internal var aiActionsList by mutableStateOf<List<JSONObject>>(emptyList())
    internal var aiLogsList by mutableStateOf<List<JSONObject>>(emptyList())
    internal val purchaseAdviceByCard = mutableStateMapOf<Long, JSONObject>()
    private val adviceRequested = mutableSetOf<Long>()
    internal var showAllHistory by mutableStateOf(false)
    internal var refreshingOrderId by mutableStateOf<Long?>(null)

    /* ---------- 新建委托 / AI 帮填 ---------- */
    internal var createOpen by mutableStateOf(false)
    internal var createForm by mutableStateOf(emptyCreateForm())
    internal var createError by mutableStateOf("")
    internal var submitting by mutableStateOf(false)
    internal var aiDraftText by mutableStateOf("")
    internal var aiDraftBusy by mutableStateOf(false)
    internal var aiDraftError by mutableStateOf("")
    internal var aiDraftResult by mutableStateOf<JSONObject?>(null)
    internal var aiDraftImageBase64 by mutableStateOf("")
    internal var aiDraftImageType by mutableStateOf("image/png")
    internal var aiDraftImageName by mutableStateOf("")

    /* ---------- 修改委托 ---------- */
    internal var editOrder by mutableStateOf<OrderItem?>(null)
    internal var editForm by mutableStateOf(EditOrderForm())
    internal var editBusy by mutableStateOf(false)
    internal var editError by mutableStateOf("")

    /* ---------- 支付 / 截图核验 ---------- */
    internal val payOrderNos = mutableStateMapOf<Long, String>()
    internal val payAmounts = mutableStateMapOf<Long, String>()
    internal val proofAnalysis = mutableStateMapOf<Long, JSONObject>()
    internal var proofAnalyzingId by mutableStateOf<Long?>(null)

    /* ---------- 回执 / 价格走势 ---------- */
    internal var expandedReceiptOrderId by mutableStateOf<Long?>(null)
    internal val receiptsByOrder = mutableStateMapOf<Long, List<JSONObject>>()
    internal val auditByOrder = mutableStateMapOf<Long, JSONObject>()
    internal var loadingReceiptsId by mutableStateOf<Long?>(null)
    internal var expandedTrendOrderId by mutableStateOf<Long?>(null)
    internal val trendsByOrder = mutableStateMapOf<Long, JSONObject>()
    internal var loadingTrendId by mutableStateOf<Long?>(null)

    /* ---------- 出行提醒 ---------- */
    internal val remindersByOrder = mutableStateMapOf<Long, JSONObject>()
    internal var reminderOrder by mutableStateOf<OrderItem?>(null)
    internal var reminderLoading by mutableStateOf(false)
    internal var reminderBusyItemId by mutableStateOf<Long?>(null)
    internal var newReminderTitle by mutableStateOf("")
    internal var addingReminder by mutableStateOf(false)

    /* ---------- 通用对话框 / 各类弹层 ---------- */
    internal var messageDialog by mutableStateOf<MessageDialogState?>(null)
    internal var confirmDialog by mutableStateOf<ConfirmDialogState?>(null)
    internal var manualOpen by mutableStateOf(false)

    internal var diagOrder by mutableStateOf<OrderItem?>(null)
    internal var diagReport by mutableStateOf<JSONObject?>(null)
    internal var diagLoading by mutableStateOf(false)
    internal var diagError by mutableStateOf("")

    internal var insightOrder by mutableStateOf<OrderItem?>(null)
    internal var insightReport by mutableStateOf<JSONObject?>(null)
    internal var insightLoading by mutableStateOf(false)
    internal var insightError by mutableStateOf("")
    internal var insightAdopting by mutableStateOf("")

    internal var forecastOrder by mutableStateOf<OrderItem?>(null)
    internal var forecastData by mutableStateOf<JSONObject?>(null)
    internal var explainData by mutableStateOf<JSONObject?>(null)
    internal var forecastLoading by mutableStateOf(false)
    internal var forecastError by mutableStateOf("")

    internal var fareProbeOrder by mutableStateOf<OrderItem?>(null)
    internal var fareProbeResult by mutableStateOf<JSONObject?>(null)
    internal var fareProbeLoading by mutableStateOf(false)
    internal var fareProbeError by mutableStateOf("")

    internal var altOrder by mutableStateOf<OrderItem?>(null)
    internal var altData by mutableStateOf<JSONObject?>(null)
    internal var altLoading by mutableStateOf(false)
    internal var altError by mutableStateOf("")

    internal var tripOrder by mutableStateOf<OrderItem?>(null)
    internal var tripPlan by mutableStateOf<JSONObject?>(null)
    internal var tripLoading by mutableStateOf(false)
    internal var tripError by mutableStateOf("")
    internal var tripNotes by mutableStateOf("")
    internal var tripImageBase64 by mutableStateOf("")
    internal var tripImageType by mutableStateOf("image/png")
    internal var tripImageName by mutableStateOf("")

    internal var intelOrder by mutableStateOf<OrderItem?>(null)
    internal var intelData by mutableStateOf<JSONObject?>(null)
    internal var intelLoading by mutableStateOf(false)
    internal var intelError by mutableStateOf("")

    internal var shareOpen by mutableStateOf(false)
    internal var shareOrder by mutableStateOf<OrderItem?>(null)
    internal var shareData by mutableStateOf<JSONObject?>(null)
    internal var shareList by mutableStateOf<List<JSONObject>>(emptyList())
    internal var shareLoading by mutableStateOf(false)
    internal var shareError by mutableStateOf("")
    internal var shareJoinCode by mutableStateOf("")
    internal var shareJoinName by mutableStateOf("")
    internal var shareJoinPrefs by mutableStateOf(SharePrefsForm())
    internal var shareJoining by mutableStateOf(false)
    internal var shareMediation by mutableStateOf<JSONObject?>(null)
    internal var shareMediating by mutableStateOf(false)
    internal var shareSavingPrefs by mutableStateOf(false)

    /* ---------- AI 智能体 ---------- */
    internal var agentOpen by mutableStateOf(false)
    internal var agentSessionId by mutableStateOf("")
    internal var agentMessages by mutableStateOf<List<AgentMessage>>(emptyList())
    internal var agentPendingProposals by mutableStateOf<List<AgentProposal>>(emptyList())
    internal var agentInput by mutableStateOf("")
    internal var agentBusy by mutableStateOf(false)
    internal var agentBusyStage by mutableStateOf("")
    internal var agentError by mutableStateOf("")
    internal var agentCapabilities by mutableStateOf<JSONObject?>(null)
    internal var agentLoadingHistory by mutableStateOf(false)
    internal var agentProposalBusyId by mutableStateOf("")

    /* ---------- 我的数据 / AI 记忆 / 跨端 ---------- */
    internal var dataSheetOpen by mutableStateOf(false)
    internal var dataBusy by mutableStateOf("")
    internal var deleteArmed by mutableStateOf(false)
    internal var recoveryCodeInput by mutableStateOf("")
    internal var recoveryBusy by mutableStateOf(false)
    internal var transferCode by mutableStateOf<JSONObject?>(null)
    internal var transferCodeBusy by mutableStateOf(false)
    internal var transferClaimInput by mutableStateOf("")
    internal var transferClaimBusy by mutableStateOf(false)
    internal var aiPolicy by mutableStateOf<JSONObject?>(null)
    internal var aiPolicyBusy by mutableStateOf(false)
    internal var notifyStatus by mutableStateOf<JSONObject?>(null)
    internal var notifyTestBusy by mutableStateOf(false)
    internal var notifyTestResults by mutableStateOf<JSONObject?>(null)
    internal var calendarStatus by mutableStateOf<JSONObject?>(null)
    internal var calendarUrl by mutableStateOf("")
    internal var calendarBusy by mutableStateOf(false)

    internal var prefsOpen by mutableStateOf(false)
    internal var prefsProfile by mutableStateOf<JSONObject?>(null)
    internal var prefsLoading by mutableStateOf(false)
    internal var prefsSaving by mutableStateOf(false)
    internal var prefsError by mutableStateOf("")
    internal var prefForm by mutableStateOf(PrefForm())

    internal var bindOpen by mutableStateOf(false)
    internal var bindLoading by mutableStateOf(false)
    internal var bindError by mutableStateOf("")
    internal var bindCode by mutableStateOf<JSONObject?>(null)
    internal var bindings by mutableStateOf<List<JSONObject>>(emptyList())

    /* ---------- 图片选择 / 语音输入 / 系统分享 ---------- */
    internal var pendingImageTarget: String? = null
    internal var launchImagePicker: ((String) -> Unit)? = null
    internal var launchSpeech: (() -> Unit)? = null
    internal var speechTarget: String? = null
    internal var pendingShareText by mutableStateOf("")
    internal var pendingShareImageUri by mutableStateOf<Uri?>(null)

    private val pollRunnable = object : Runnable {
        override fun run() {
            if (destroyed) return
            if (screen == "main" && serverUrl.isNotEmpty() && !polling && !discoveryRunning) {
                refreshData(true)
            }
            mainHandler.postDelayed(this, POLL_INTERVAL_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Android 15+ 强制 edge-to-edge：页面为浅色背景，显式使用深色状态栏/导航栏图标保证可读。
        try {
            var flags = window.decorView.systemUiVisibility
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                flags = flags or android.view.View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                flags = flags or android.view.View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
            }
            window.decorView.systemUiVisibility = flags
        } catch (_: Exception) {
            // 忽略系统 UI 标志设置失败
        }
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE)
        api = ApiClient(this)
        executor = Executors.newFixedThreadPool(4)
        mainHandler = Handler(Looper.getMainLooper())

        ensureNotificationChannel()
        serverUrl = prefs.getString(KEY_SERVER_URL, "") ?: ""
        serverInput = serverUrl.ifBlank { BuildConfig.DEFAULT_SERVER_URL }
        api.baseUrl = serverUrl
        notifyPerm = currentNotificationPermission()
        agentSessionId = prefs.getString(KEY_AGENT_SESSION, "") ?: ""

        setContent {
            WingWatchTheme {
                AppRoot()
            }
        }

        captureShareIntent(intent)
        captureDeepLinkIntent(intent)
        // 服务器部署优先：已保存服务器地址 → 构建时默认服务器地址 → 本机/局域网演示自动发现。
        startDiscovery()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        captureShareIntent(intent)
        captureDeepLinkIntent(intent)
    }

    /** 系统通知携带订单/决策卡目标：打开 App 后定位并展开对应记录。 */
    private fun captureDeepLinkIntent(intent: Intent?) {
        if (intent == null) return
        val orderId = intent.getLongExtra(EXTRA_ORDER_ID, -1L)
        val cardId = intent.getLongExtra(EXTRA_CARD_ID, -1L)
        if (orderId <= 0L && cardId <= 0L) return
        deepLinkOrderId = orderId.takeIf { it > 0L }
        deepLinkCardId = cardId.takeIf { it > 0L }
        intent.removeExtra(EXTRA_ORDER_ID)
        intent.removeExtra(EXTRA_CARD_ID)
        runOnUiThread { tryOpenDeepLink() }
    }

    private fun tryOpenDeepLink() {
        val wantedOrder = deepLinkOrderId
        val wantedCard = deepLinkCardId
        if (wantedOrder == null && wantedCard == null) return
        if (!online || screen != "main") {
            refreshData(true)
            return
        }
        val card = wantedCard?.let { id -> cards.firstOrNull { it.id == id } }
        val targetOrderId = wantedOrder ?: card?.orderId
        val order = targetOrderId?.let { id -> orders.firstOrNull { it.id == id } }
        if (order == null) {
            if (card == null) toast("通知对应的委托或决策卡已处理或不存在")
        } else {
            expandedReceiptOrderId = order.id
            loadReceipts(order.id, quiet = true)
            val tip = if (order.status == "awaiting_payment") "已定位到待付款委托：${order.target}" else "已定位到委托：${order.target}"
            toast(tip)
        }
        deepLinkOrderId = null
        deepLinkCardId = null
    }

    /** 接收系统分享的文字/截图（对齐 Web PWA 的 share_target），进入「AI 帮填」自动生成草稿。 */
    private fun captureShareIntent(intent: Intent?) {
        if (intent?.action != Intent.ACTION_SEND) return
        val text = intent.getStringExtra(Intent.EXTRA_TEXT)?.trim().orEmpty()
        val stream: Uri? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
        } else {
            @Suppress("DEPRECATION")
            (intent.getParcelableExtra(Intent.EXTRA_STREAM) as? Uri)
        }
        if (text.isNotEmpty() || stream != null) {
            pendingShareText = text.take(500)
            pendingShareImageUri = stream
        }
    }

    internal fun startSpeechInput(target: String) {
        speechTarget = target
        val launcher = launchSpeech
        if (launcher == null) {
            toast("当前设备不支持语音识别，请使用文字或截图")
            return
        }
        launcher()
    }

    internal fun handleSpeechResult(text: String) {
        val target = speechTarget
        speechTarget = null
        val clean = text.trim()
        if (clean.isEmpty()) return
        when (target) {
            "draft" -> {
                aiDraftText = (aiDraftText + " " + clean).trim().take(500)
                toast("语音已转文字并回填草稿，请核对后再点 AI 帮填 / 提交")
            }
            "agent" -> {
                agentInput = (agentInput + " " + clean).trim().take(1000)
                if (!agentBusy) sendAgentInput()
            }
        }
    }

    /* ---------- 服务器连接 / 自动发现（局域网仅演示） ---------- */

    internal fun startDiscovery() {
        if (destroyed || discoveryRunning) return
        discoveryRunning = true
        val generation = ++discoveryGeneration
        online = false
        if (screen != "main") screen = "discovering"
        discoveryText = "正在连接望航服务器…"
        statusLine = "正在连接望航服务器…"

        executor.execute {
            val discovery = ServerDiscovery(this)
            val saved = prefs.getString(KEY_SERVER_URL, "") ?: ""
            val outcome = discovery.discover(
                savedUrl = saved,
                defaultServerUrl = BuildConfig.DEFAULT_SERVER_URL,
                onProgress = { text ->
                    runOnUiThread {
                        if (!destroyed && discoveryGeneration == generation) {
                            discoveryText = text
                            if (screen == "discovering") statusLine = text
                        }
                    }
                },
                isCancelled = { destroyed || discoveryGeneration != generation }
            )
            runOnUiThread {
                if (destroyed || discoveryGeneration != generation) return@runOnUiThread
                discoveryRunning = false
                val found = outcome.baseUrl
                if (found != null) {
                    serverUrl = found
                    serverInput = found
                    api.baseUrl = found
                    prefs.edit().putString(KEY_SERVER_URL, found).apply()
                    discoveryText = outcome.detail
                    statusLine = outcome.detail
                    connectAndLoad()
                } else {
                    offlineDetail = outcome.detail
                    discoveryText = "未连接到望航服务器"
                    if (screen != "main") {
                        screen = "offline"
                    } else {
                        statusLine = "服务不可用，正在自动重新连接服务器…"
                    }
                    scheduleDiscoveryRetry()
                }
            }
        }
    }

    private fun scheduleDiscoveryRetry() {
        mainHandler.postDelayed({
            if (destroyed || discoveryRunning) return@postDelayed
            if (screen == "offline" || (screen == "main" && !online)) {
                startDiscovery()
            }
        }, DISCOVERY_RETRY_MS)
    }

    internal fun retryDiscoveryNow() {
        if (destroyed) return
        discoveryGeneration++
        discoveryRunning = false
        mainHandler.removeCallbacks(pollRunnable)
        startDiscovery()
    }

    /** 保存并连接用户填写的服务器地址（正式部署填服务器 HTTPS 域名；局域网地址仅用于演示）。 */
    internal fun connectToServer(raw: String) {
        if (destroyed || serverBusy) return
        val normalized = try {
            ServerDiscovery.normalizeServerUrl(raw)
        } catch (e: Exception) {
            toast(e.message ?: "服务器地址格式不正确")
            return
        }
        if (normalized.isEmpty()) {
            toast("请填写服务器地址，例如 https://wingwatch.example.com")
            return
        }
        serverBusy = true
        discoveryGeneration++
        discoveryRunning = false
        mainHandler.removeCallbacks(pollRunnable)
        executor.execute {
            val ok = ServerDiscovery(this).check(normalized)
            runOnUiThread {
                if (destroyed) return@runOnUiThread
                serverBusy = false
                serverInput = normalized
                if (ok) {
                    serverUrl = normalized
                    api.baseUrl = normalized
                    prefs.edit().putString(KEY_SERVER_URL, normalized).apply()
                    dataSheetOpen = false
                    discoveryText = "已连接服务器 $normalized"
                    statusLine = ""
                    connectAndLoad()
                } else {
                    val msg = buildString {
                        append("无法连接服务器：$normalized\n")
                        append("请确认服务器地址正确、后端已部署并可从手机访问（正式环境推荐 HTTPS 域名）。\n")
                        if (!online) append("\n下方可修改服务器地址后重试，应用也会自动重试。")
                    }
                    if (!online) {
                        offlineDetail = msg
                        screen = "offline"
                        scheduleDiscoveryRetry()
                    } else {
                        toast("无法连接：$normalized（当前仍保持原连接）")
                    }
                }
            }
        }
    }

    /** 清除手动/自动保存的服务器地址并重新执行服务器优先的自动发现。 */
    internal fun clearServerAddressAndRediscover() {
        if (destroyed || serverBusy) return
        prefs.edit().remove(KEY_SERVER_URL).apply()
        serverInput = BuildConfig.DEFAULT_SERVER_URL
        dataSheetOpen = false
        toast("已清除保存的地址，正在重新自动连接…")
        retryDiscoveryNow()
    }

    private fun connectAndLoad() {
        screen = "loading"
        statusLine = "正在连接望航服务…"
        val target = serverUrl
        executor.execute {
            if (!api.health()) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    showOffline("后端服务未开启或无法连接：$target")
                }
                return@execute
            }
            try {
                api.ensureUser()
                val ordersRes = api.listOrders()
                val cardsRes = api.listCards()
                val statusRes = try {
                    api.serviceStatus()
                } catch (_: Exception) {
                    null
                }
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    serviceStatus = statusRes
                    applyData(ordersRes, cardsRes, initial = true)
                    online = true
                    consecutiveFailures = 0
                    statusLine = ""
                    screen = "main"
                    notifyPerm = currentNotificationPermission()
                    startPolling()
                    BackgroundSync.schedule(this)
                    loadDailyBrief()
                    prefetchReminders()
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
        online = false
        statusLine = "服务不可用"
        offlineDetail = buildString {
            append("无法连接望航服务器")
            if (serverUrl.isNotEmpty()) append("（最近地址：$serverUrl）")
            append("。\n")
            if (detail.isNotBlank()) append("原因：$detail\n")
            append("\n请确认：\n")
            append("• 已在服务器上部署并启动望航后端（见 docs/服务器部署.md）\n")
            append("• 填写的服务器地址正确且手机可访问（正式环境请用 HTTPS 域名）\n")
            append("• 若使用本机 / 局域网演示（模拟服务器运行）：电脑已运行「启动服务.ps1」、手机与电脑同一 Wi-Fi、防火墙允许 8000 端口\n\n")
            append("可在下方填写服务器地址并点「保存并连接」；应用也会自动重试。")
        }
        screen = "offline"
        scheduleDiscoveryRetry()
    }

    private fun startPolling() {
        polling = true
        mainHandler.removeCallbacks(pollRunnable)
        mainHandler.postDelayed(pollRunnable, POLL_INTERVAL_MS)
    }

    private fun applyData(ordersRes: JSONObject, cardsRes: JSONObject, initial: Boolean) {
        val parsedOrders = ArrayList<OrderItem>()
        val orderArr = ordersRes.optJSONArray("orders")
        if (orderArr != null) {
            for (i in 0 until orderArr.length()) {
                val o = orderArr.optJSONObject(i) ?: continue
                parsedOrders.add(parseOrderItem(o))
            }
        }
        val parsedCards = ArrayList<CardItem>()
        val cardArr = cardsRes.optJSONArray("cards")
        if (cardArr != null) {
            for (i in 0 until cardArr.length()) {
                val c = cardArr.optJSONObject(i) ?: continue
                parsedCards.add(parseCardItem(c))
            }
        }
        orders = parsedOrders
        cards = parsedCards
        detectNewNotifications(initial)
        loadPendingAdvice(parsedCards)
    }

    private fun loadPendingAdvice(list: List<CardItem>) {
        val pending = list.filter { it.status == "pending" && !adviceRequested.contains(it.id) }
        if (pending.isEmpty()) return
        pending.forEach { adviceRequested.add(it.id) }
        executor.execute {
            pending.forEach { card ->
                try {
                    val res = api.orderPurchaseAdvice(card.orderId, card.id)
                    val advice = res.optJSONObject("advice") ?: return@forEach
                    runOnUiThread { if (!destroyed) purchaseAdviceByCard[card.id] = advice }
                } catch (_: Exception) {
                    // 购买建议为增强能力：失败不阻塞卡片确认主流程
                }
            }
        }
    }

    private fun detectNewNotifications(initial: Boolean) {
        val userId = api.userId
        if (initial) {
            BackgroundSync.markSeenBaseline(
                this,
                userId,
                cards.map { it.id },
                orders.filter { it.status == "awaiting_payment" }.map { it.id }
            )
            return
        }
        cards.forEach { card ->
            // 与后台周期同步共用本机已见集合：先占位再判断是否待确认，避免重复通知
            val isNew = BackgroundSync.claimCard(this, userId, card.id)
            if (isNew && card.status == "pending") {
                showSystemNotification(
                    "望航 · 蹲到了",
                    card.title.ifBlank { "有新的决策卡" },
                    orderId = card.orderId,
                    cardId = card.id
                )
            }
        }
        orders.forEach { order ->
            if (order.status == "awaiting_payment" &&
                BackgroundSync.claimPayment(this, userId, order.id)
            ) {
                showSystemNotification(
                    "望航 · 待付款提醒",
                    "${order.target} 已锁定意向价，请到官方页面付款",
                    orderId = order.id
                )
            }
        }
    }

    internal fun refreshData(silent: Boolean = true) {
        if (refreshInFlight || serverUrl.isEmpty()) {
            if (!silent) toast("正在刷新…")
            return
        }
        refreshInFlight = true
        if (!silent) statusLine = "正在刷新…"
        val gen = identityGeneration
        executor.execute {
            try {
                api.ensureUser()
                val ordersRes = api.listOrders()
                val cardsRes = api.listCards()
                runOnUiThread {
                    refreshInFlight = false
                    if (destroyed) return@runOnUiThread
                    if (gen != identityGeneration) {
                        // 身份已切换（恢复/迁移/删除），丢弃旧身份响应并重新拉取。
                        refreshData(true)
                        return@runOnUiThread
                    }
                    applyData(ordersRes, cardsRes, initial = false)
                    online = true
                    consecutiveFailures = 0
                    if (screen != "main") screen = "main"
                    tryOpenDeepLink()
                    statusLine = ""
                    if (!silent) toast("已刷新")
                    loadDailyBrief()
                    prefetchReminders()
                    expandedReceiptOrderId?.let { loadReceipts(it, quiet = true) }
                    expandedTrendOrderId?.let { loadTrend(it, quiet = true) }
                }
            } catch (e: Exception) {
                runOnUiThread {
                    refreshInFlight = false
                    if (destroyed) return@runOnUiThread
                    if (gen != identityGeneration) {
                        refreshData(true)
                        return@runOnUiThread
                    }
                    online = false
                    consecutiveFailures++
                    val msg = messageOf(e)
                    statusLine = "服务不可用：$msg"
                    if (!silent) toast(msg)
                    if (consecutiveFailures >= 2 && !discoveryRunning) {
                        statusLine = "服务不可用，正在自动重新识别望航服务…"
                        startDiscovery()
                    }
                }
            }
        }
    }

    internal fun loadDailyBrief() {
        executor.execute {
            try {
                val res = api.aiStandup(false)
                val brief = res.optJSONObject("brief")
                runOnUiThread {
                    if (!destroyed) {
                        standup = res
                        if (brief != null) dailyBrief = brief
                    }
                }
            } catch (_: Exception) {
                // 站会/简报为增强能力，失败静默
            }
        }
    }

    internal fun submitStandupReply(text: String) {
        val clean = text.trim()
        if (clean.isEmpty() || standupReplyBusy) return
        standupReplyBusy = true
        executor.execute {
            try {
                val res = api.standupReply(clean)
                val result = res.optJSONObject("result")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    standupReplyBusy = false
                    standupReplyResult = result
                    standupReplyInput = ""
                    loadDailyBrief()
                    refreshData(true)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    standupReplyBusy = false
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun confirmStandupProposal(sessionId: String, proposalId: String) {
        executor.execute {
            try {
                val res = api.agentConfirmProposal(sessionId, proposalId)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    toast(res.optString("summary", "已确认执行").ifEmpty { "已确认执行" })
                    loadDailyBrief()
                    refreshData(true)
                }
            } catch (e: Exception) {
                runOnUiThread { if (!destroyed) toast(messageOf(e)) }
            }
        }
    }

    internal fun rejectStandupProposal(sessionId: String, proposalId: String) {
        executor.execute {
            try {
                val res = api.agentRejectProposal(sessionId, proposalId)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    toast(res.optString("summary", "已忽略该方案").ifEmpty { "已忽略该方案" })
                    loadDailyBrief()
                }
            } catch (e: Exception) {
                runOnUiThread { if (!destroyed) toast(messageOf(e)) }
            }
        }
    }

    internal fun openStrategy(order: OrderItem) {
        strategyOrder = order
        strategyPlan = null
        strategyError = ""
        strategyLoading = true
        executor.execute {
            try {
                val res = api.orderStrategyPlan(order.id)
                val plan = res.optJSONObject("plan")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    strategyLoading = false
                    strategyPlan = plan
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    strategyLoading = false
                    strategyError = messageOf(e)
                }
            }
        }
    }

    private fun reloadStrategyAndRefresh() {
        val order = strategyOrder ?: return
        executor.execute {
            try {
                val res = api.orderStrategyPlan(order.id)
                runOnUiThread { if (!destroyed) strategyPlan = res.optJSONObject("plan") }
            } catch (_: Exception) {
                // 忽略刷新失败
            }
        }
        loadDailyBrief()
        refreshData(true)
    }

    internal fun applyStrategyOption(optionId: String) {
        val order = strategyOrder ?: return
        if (strategyBusyId.isNotEmpty()) return
        strategyBusyId = "option:$optionId"
        executor.execute {
            try {
                val res = api.applyStrategyOption(order.id, optionId)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    strategyBusyId = ""
                    val count = res.optJSONObject("changes")?.length() ?: 0
                    toast("已按策略放宽改单（$count 项变更）")
                    reloadStrategyAndRefresh()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    strategyBusyId = ""
                    strategyError = messageOf(e)
                }
            }
        }
    }

    internal fun acceptStrategyProposalFlow(orderId: Long, proposalId: Long, fromSheet: Boolean) {
        if (strategyBusyId.isNotEmpty()) return
        strategyBusyId = "proposal:$proposalId"
        executor.execute {
            try {
                val res = api.acceptStrategyProposal(orderId, proposalId)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    strategyBusyId = ""
                    val count = res.optJSONObject("changes")?.length() ?: 0
                    toast("已按建议改单（$count 项变更）")
                    if (fromSheet) reloadStrategyAndRefresh() else {
                        loadDailyBrief()
                        refreshData(true)
                    }
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    strategyBusyId = ""
                    if (fromSheet) strategyError = messageOf(e) else toast(messageOf(e))
                }
            }
        }
    }

    internal fun rejectStrategyProposalFlow(orderId: Long, proposalId: Long, fromSheet: Boolean) {
        if (strategyBusyId.isNotEmpty()) return
        strategyBusyId = "proposal:$proposalId"
        executor.execute {
            try {
                api.rejectStrategyProposal(orderId, proposalId)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    strategyBusyId = ""
                    toast("已忽略该策略建议，委托条件未改动")
                    if (fromSheet) reloadStrategyAndRefresh() else loadDailyBrief()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    strategyBusyId = ""
                    if (fromSheet) strategyError = messageOf(e) else toast(messageOf(e))
                }
            }
        }
    }

    internal fun toggleAutonomy(order: OrderItem) {
        val next = if (order.aiAutonomy == "assist") "advise" else "assist"
        val tip = if (next == "assist") {
            "开启「助手代办」后，AI 可自动整理比价摘要、写搭子消息草稿、付款后补充清单项（均可撤销）；改单和付款仍需你确认。确定开启吗？"
        } else {
            "关闭后 AI 只提醒与建议，不再自动做可逆小事。确定关闭吗？"
        }
        confirmDialog = ConfirmDialogState(
            title = "AI 分级授权",
            message = tip,
            positive = "确定"
        ) {
            executor.execute {
                try {
                    api.updateOrderAutonomy(order.id, next)
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        toast(if (next == "assist") "已开启 AI 助手代办（可逆小事，可撤销）" else "已关闭 AI 助手代办，仅提醒与建议")
                        refreshData(true)
                    }
                } catch (e: Exception) {
                    runOnUiThread { if (!destroyed) toast(messageOf(e)) }
                }
            }
        }
    }

    internal fun loadAiHub() {
        aiHubLoading = true
        aiHubError = ""
        executor.execute {
            try {
                val weekly = api.weeklyRecap()
                val actionsRes = api.aiActions(30)
                val logsRes = api.watchLogs(40)
                val actions = ArrayList<JSONObject>()
                actionsRes.optJSONArray("actions")?.let { arr ->
                    for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { actions.add(it) }
                }
                val logs = ArrayList<JSONObject>()
                logsRes.optJSONArray("logs")?.let { arr ->
                    for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { logs.add(it) }
                }
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    aiHubLoading = false
                    weeklyReview = weekly
                    aiActionsList = actions
                    aiLogsList = logs
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    aiHubLoading = false
                    aiHubError = messageOf(e)
                }
            }
        }
    }

    internal fun openAiHub() {
        aiHubOpen = true
        loadAiHub()
    }

    internal fun undoAiAction(actionId: Long) {
        if (aiHubBusyId.isNotEmpty()) return
        aiHubBusyId = "action:$actionId"
        executor.execute {
            try {
                val res = api.undoAiAction(actionId)
                val removed = res.optInt("removed_items", 0)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    aiHubBusyId = ""
                    toast(if (removed > 0) "已撤销，并移除 $removed 条清单项" else "已撤销该小代办")
                    loadAiHub()
                    refreshData(true)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    aiHubBusyId = ""
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun resolveObservation(obsId: String, accept: Boolean) {
        if (aiHubBusyId.isNotEmpty()) return
        aiHubBusyId = "obs:$obsId"
        executor.execute {
            try {
                if (accept) api.acceptPreferenceObservation(obsId) else api.dismissPreferenceObservation(obsId)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    aiHubBusyId = ""
                    toast(if (accept) "已采纳为默认偏好" else "已忽略这条偏好线索")
                    loadAiHub()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    aiHubBusyId = ""
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun generateDailyBrief() {
        if (dailyBriefBusy) return
        dailyBriefBusy = true
        executor.execute {
            try {
                val res = api.generateDailyBrief()
                val brief = res.optJSONObject("brief")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    dailyBriefBusy = false
                    if (brief != null) {
                        dailyBrief = brief
                        toast("已生成今日守候简报")
                        loadDailyBrief()
                    } else {
                        toast(res.optString("message", "当前没有进行中的委托"))
                    }
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    dailyBriefBusy = false
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun prefetchReminders() {
        val list = orders.filter { it.status == "executed" && it.category == "flight" && !remindersByOrder.containsKey(it.id) }
        for (order in list) loadRemindersSilently(order.id)
    }

    private fun loadRemindersSilently(orderId: Long) {
        executor.execute {
            try {
                val res = api.getReminders(orderId)
                val reminder = res.optJSONObject("reminder") ?: return@execute
                runOnUiThread {
                    if (!destroyed) remindersByOrder[orderId] = reminder
                }
            } catch (_: Exception) {
                // 静默预取
            }
        }
    }

    /* ---------- 新建委托 / AI 帮填 ---------- */

    internal fun openCreateSheet() {
        createForm = emptyCreateForm()
        createError = ""
        aiDraftText = ""
        aiDraftError = ""
        aiDraftResult = null
        aiDraftImageBase64 = ""
        aiDraftImageType = "image/png"
        aiDraftImageName = ""
        createOpen = true
        loadServiceStatus()
    }

    internal fun closeCreateSheet() {
        if (submitting) return
        createOpen = false
    }

    internal fun loadServiceStatus() {
        executor.execute {
            try {
                val res = api.serviceStatus()
                runOnUiThread {
                    if (!destroyed) serviceStatus = res
                }
            } catch (_: Exception) {
                // 忽略状态读取失败
            }
        }
    }

    internal fun runAiDraft() {
        if (aiDraftBusy) return
        val text = aiDraftText.trim()
        if (text.isEmpty() && aiDraftImageBase64.isEmpty()) {
            aiDraftError = "先输入一句话，或上传一张航班/行程截图"
            return
        }
        aiDraftError = ""
        aiDraftBusy = true
        val imgB64 = aiDraftImageBase64.ifEmpty { null }
        val imgType = aiDraftImageType
        executor.execute {
            try {
                val res = api.aiDraft(text, usePreferences = true, imageBase64 = imgB64, imageMediaType = if (imgB64 != null) imgType else null)
                val draft = res.optJSONObject("draft")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    aiDraftBusy = false
                    aiDraftResult = draft
                    val spec = draft?.optJSONObject("spec")
                    if (spec != null) createForm = applyDraftSpecToForm(createForm, spec)
                    toast(if (draft?.optString("source") == "local_model") "本地端侧模型已生成草稿，请核对" else "AI 已生成草稿，请核对后提交")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    aiDraftBusy = false
                    aiDraftError = messageOf(e)
                }
            }
        }
    }

    internal fun applyPreferenceDefaultsToCreateForm() {
        executor.execute {
            try {
                val res = api.getPreferences()
                val entries = res.optJSONObject("preferences")?.optJSONObject("entries") ?: JSONObject()
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    val (next, count) = applyPreferenceDefaultsToForm(createForm, entries)
                    createForm = next
                    toast(if (count > 0) "已按 AI 记忆预填 $count 项，可继续修改" else "还没有可用的偏好记忆")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) toast(messageOf(e))
                }
            }
        }
    }

    internal fun submitCreateOrder() {
        if (submitting) return
        createError = ""
        val spec = try {
            buildCreateSpec(createForm)
        } catch (e: Exception) {
            createError = messageOf(e)
            return
        }
        submitting = true
        executor.execute {
            try {
                val created = api.createOrder(spec)
                val order = created.optJSONObject("order") ?: throw ApiClient.ApiException(500, "创建委托失败")
                api.activateOrder(order.optLong("id"))
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    submitting = false
                    createOpen = false
                    toast("好，开始帮你盯了")
                    refreshData(true)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    submitting = false
                    createError = messageOf(e)
                }
            }
        }
    }

    /* ---------- 修改委托 ---------- */

    internal fun openEditSheet(order: OrderItem) {
        editOrder = order
        editForm = editFormFromOrder(order)
        editError = ""
    }

    internal fun closeEditSheet() {
        if (editBusy) return
        editOrder = null
    }

    internal fun submitEdit() {
        val order = editOrder ?: return
        if (editBusy) return
        editError = ""
        val patch = try {
            buildEditPatch(order, editForm)
        } catch (e: Exception) {
            editError = messageOf(e)
            return
        }
        if (patch.length() == 0) {
            editError = "没有修改任何条件"
            return
        }
        editBusy = true
        executor.execute {
            try {
                val res = api.updateOrder(order.id, patch)
                val changes = res.optJSONObject("changes")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    editBusy = false
                    editOrder = null
                    toast("改好了：${formatChanges(changes)}")
                    refreshData(true)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    editBusy = false
                    editError = messageOf(e)
                }
            }
        }
    }

    /* ---------- 决策卡 / 取消 / 查价 ---------- */

    internal fun confirmCard(card: CardItem) {
        toast("正在确认并获取官方链接…")
        executor.execute {
            try {
                val res = api.confirmCard(card.id)
                val booking = res.optJSONObject("booking")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    if (booking != null && booking.optString("mode") == "booking_link") {
                        val url = booking.optString("url", "")
                        if (!isHttpUrl(url)) {
                            toast("未拿到有效的官方购买链接，请稍后在待付款卡片重试")
                        } else {
                            toast("已确认购买，正在跳转到飞猪官方页面…")
                            showSystemNotification(
                                "望航 · 已确认购买",
                                "正在跳转飞猪官方页面，请自行完成付款（AI 不代付）",
                                orderId = card.orderId,
                                cardId = card.id
                            )
                            openUrl(url)
                        }
                    } else if (booking != null) {
                        toast("订好了，订单号 ${booking.optString("order_no", "")}")
                    } else {
                        toast("已确认")
                    }
                    refreshData(true)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) {
                        toast(messageOf(e))
                        refreshData(true)
                    }
                }
            }
        }
    }

    internal fun rejectCard(card: CardItem) {
        executor.execute {
            try {
                api.rejectCard(card.id)
                runOnUiThread {
                    if (!destroyed) {
                        toast("好的，先不要这个，继续帮你盯")
                        refreshData(true)
                    }
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) {
                        toast(messageOf(e))
                        refreshData(true)
                    }
                }
            }
        }
    }

    internal fun cancelOrder(order: OrderItem) {
        confirmDialog = ConfirmDialogState(
            title = "取消委托",
            message = "确定取消这条蹲守吗？取消后就不再帮你盯了",
            positive = "确定取消"
        ) {
            executor.execute {
                try {
                    api.cancelOrder(order.id)
                    runOnUiThread {
                        if (!destroyed) {
                            toast("已经取消了")
                            refreshData(true)
                        }
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (!destroyed) {
                            toast(messageOf(e))
                            refreshData(true)
                        }
                    }
                }
            }
        }
    }

    internal fun refreshRealPrice(order: OrderItem) {
        if (refreshingOrderId != null) return
        refreshingOrderId = order.id
        executor.execute {
            try {
                val res = api.refreshOrder(order.id)
                val stats = res.optJSONObject("stats") ?: JSONObject()
                val msg = when {
                    res.optBoolean("pending", false) || stats.optBoolean("pending", false) ->
                        "已开始在后台定向查价，完成后会推送结果"
                    stats.optBoolean("skipped", false) || stats.optBoolean("skipped_locked", false) ->
                        if (stats.optBoolean("skipped_locked", false)) "后台正在巡检，稍后会自动重试本单" else "真实价格源暂时熔断，稍后会自动重试"
                    stats.optInt("events", 0) > 0 ->
                        "真实查价完成：命中 ${stats.optInt("events")} 个符合条件价格，已生成提醒"
                    stats.optInt("failed", 0) > 0 && stats.optInt("failed", 0) >= stats.optInt("queries", 1) ->
                        "真实价格源暂时不可用，已记录健康状态，稍后自动重试"
                    else ->
                        "真实查价完成：查询 ${stats.optInt("queries", 0)} 条日期，暂无符合条件的新低价"
                }
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    refreshingOrderId = null
                    toast(msg)
                    refreshData(true)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    refreshingOrderId = null
                    toast(messageOf(e))
                }
            }
        }
    }

    /* ---------- 回执 / 价格走势 ---------- */

    internal fun toggleReceipts(order: OrderItem) {
        if (expandedReceiptOrderId == order.id) {
            expandedReceiptOrderId = null
            return
        }
        expandedReceiptOrderId = order.id
        if (!receiptsByOrder.containsKey(order.id)) loadReceipts(order.id)
    }

    internal fun loadReceipts(orderId: Long, quiet: Boolean = false) {
        loadingReceiptsId = orderId
        executor.execute {
            try {
                val res = api.getReceipts(orderId)
                val list = ArrayList<JSONObject>()
                val arr = res.optJSONArray("receipts")
                if (arr != null) {
                    for (i in 0 until arr.length()) {
                        arr.optJSONObject(i)?.let { list.add(it) }
                    }
                }
                var audit: JSONObject? = null
                try {
                    audit = api.verifyOrderReceipts(orderId)
                } catch (_: Exception) {
                    // 审计链校验失败不阻塞回执展示
                }
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    if (loadingReceiptsId == orderId) loadingReceiptsId = null
                    receiptsByOrder[orderId] = list
                    if (audit != null) auditByOrder[orderId] = audit
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    if (loadingReceiptsId == orderId) loadingReceiptsId = null
                    if (!quiet) toast(messageOf(e))
                }
            }
        }
    }

    internal fun toggleTrend(order: OrderItem) {
        if (expandedTrendOrderId == order.id) {
            expandedTrendOrderId = null
            return
        }
        expandedTrendOrderId = order.id
        loadTrend(order.id)
    }

    internal fun loadTrend(orderId: Long, quiet: Boolean = false) {
        loadingTrendId = orderId
        executor.execute {
            try {
                val res = api.orderPriceTrend(orderId)
                val trend = res.optJSONObject("trend") ?: JSONObject()
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    if (loadingTrendId == orderId) loadingTrendId = null
                    trendsByOrder[orderId] = trend
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    if (loadingTrendId == orderId) loadingTrendId = null
                    if (!quiet) toast(messageOf(e))
                }
            }
        }
    }

    /* ---------- 付款闭环 ---------- */

    internal fun analyzeProofImage(orderId: Long, base64: String, mediaType: String) {
        proofAnalyzingId = orderId
        proofAnalysis.remove(orderId)
        executor.execute {
            try {
                val res = api.analyzePaymentProof(orderId, base64, mediaType)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    if (proofAnalyzingId == orderId) proofAnalyzingId = null
                    proofAnalysis[orderId] = res
                    val fields = res.optJSONObject("fields") ?: JSONObject()
                    if (fields.optStringOrEmpty("order_no").isNotEmpty()) payOrderNos[orderId] = fields.optStringOrEmpty("order_no")
                    fields.optIntOrNull("paid_amount")?.let { payAmounts[orderId] = it.toString() }
                    toast(proofAnalysisSummary(res))
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    if (proofAnalyzingId == orderId) proofAnalyzingId = null
                    toast(e.message?.takeIf { it.isNotBlank() } ?: "付款截图核验失败，请手动核对")
                }
            }
        }
    }

    internal fun confirmPay(order: OrderItem) {
        val phase = order.payment?.total
        val orderNoInput = payOrderNos[order.id] ?: ""
        val amountInput = payAmounts[order.id] ?: ""
        val body = try {
            validatePaymentProof(orderNoInput, amountInput, phase)
        } catch (e: Exception) {
            toast(messageOf(e))
            return
        }
        val proofId = proofAnalysis[order.id]?.optIntOrNull("invocation_id")
        executor.execute {
            try {
                val res = api.confirmPayment(order.id, body.orderNo, body.paidAmount, proofId)
                val done = res.optBoolean("done", false)
                val updated = res.optJSONObject("order")
                val receipt = res.optJSONObject("payment_receipt")
                val verifiedNote = formatPaymentProof(receipt?.optJSONObject("proof"))
                val suffix = (if (body.orderNo != null) "（订单 ${body.orderNo}）" else "") +
                    (if (verifiedNote.isNotEmpty()) " · $verifiedNote" else "")
                val msg = if (done) "已确认付款，订好了$suffix" else "已确认付款，继续帮你盯剩下的 ${updated?.optInt("quantity", 0)} 张$suffix"
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    payOrderNos.remove(order.id)
                    payAmounts.remove(order.id)
                    proofAnalysis.remove(order.id)
                    toast(msg)
                    refreshData(true)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) {
                        toast(messageOf(e))
                        refreshData(true)
                    }
                }
            }
        }
    }

    internal fun abandonPay(order: OrderItem) {
        executor.execute {
            try {
                api.abandonPayment(order.id)
                runOnUiThread {
                    if (!destroyed) {
                        toast("好，没付就继续帮你盯着")
                        refreshData(true)
                    }
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) {
                        toast(messageOf(e))
                        refreshData(true)
                    }
                }
            }
        }
    }

    /* ---------- 等待体检 / 未命中诊断 / 时机预测 / 核价 / 备选 ---------- */

    internal fun openDiagnostics(order: OrderItem) {
        diagOrder = order
        diagLoading = true
        diagError = ""
        diagReport = null
        executor.execute {
            try {
                val report = api.orderDiagnostics(order.id)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    diagLoading = false
                    diagReport = report
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    diagLoading = false
                    diagError = messageOf(e)
                }
            }
        }
    }

    internal fun openInsight(order: OrderItem) {
        insightOrder = order
        insightLoading = true
        insightError = ""
        insightReport = null
        executor.execute {
            try {
                val report = api.orderInsights(order.id)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    insightLoading = false
                    insightReport = report
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    insightLoading = false
                    insightError = messageOf(e)
                }
            }
        }
    }

    internal fun adoptInsight(suggestion: JSONObject) {
        val order = insightOrder ?: return
        if (!suggestion.optBoolean("applicable", false) || insightAdopting.isNotEmpty()) return
        val title = suggestion.optString("title", "")
        val description = suggestion.optString("description", "")
        val disclaimer = insightReport?.optString("disclaimer", "") ?: ""
        confirmDialog = ConfirmDialogState(
            title = "确认采纳建议",
            message = "确定采纳「$title」吗？\n$description\n\n$disclaimer\n\n确认后才会修改委托条件，AI 不会自动改单。",
            positive = "确认采纳"
        ) {
            val patch = suggestion.optJSONObject("patch") ?: return@ConfirmDialogState
            insightAdopting = suggestion.optString("id", "")
            executor.execute {
                try {
                    val res = api.updateOrder(order.id, patch)
                    val changes = res.optJSONObject("changes")
                    val nextReport = try {
                        api.orderInsights(order.id)
                    } catch (_: Exception) {
                        null
                    }
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        insightAdopting = ""
                        toast("已采纳建议：${formatChanges(changes)}")
                        res.optJSONObject("order")?.let { insightOrder = parseOrderItem(it) }
                        if (nextReport != null) insightReport = nextReport
                        refreshData(true)
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        insightAdopting = ""
                        toast(messageOf(e))
                    }
                }
            }
        }
    }

    internal fun openForecast(order: OrderItem) {
        forecastOrder = order
        forecastLoading = true
        forecastError = ""
        forecastData = null
        explainData = null
        executor.execute {
            try {
                val forecastRes = api.orderForecast(order.id)
                val forecast = forecastRes.optJSONObject("forecast")
                val explain = try {
                    api.orderExplain(order.id).optJSONObject("explain")
                } catch (_: Exception) {
                    null
                }
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    forecastLoading = false
                    forecastData = forecast
                    explainData = explain
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    forecastLoading = false
                    forecastError = messageOf(e)
                }
            }
        }
    }

    internal fun openFareProbe(order: OrderItem, refresh: Boolean = false) {
        fareProbeOrder = order
        fareProbeError = ""
        fareProbeResult = null
        fareProbeLoading = true
        val orderId = order.id
        executor.execute {
            try {
                val data = api.fareProbeOrder(orderId, refresh)
                val probe = data.optJSONObject("probe")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    if (fareProbeOrder?.id != orderId) return@runOnUiThread
                    fareProbeLoading = false
                    fareProbeResult = probe
                    if (probe == null) fareProbeError = "核价服务未返回结果"
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    if (fareProbeOrder?.id != orderId) return@runOnUiThread
                    fareProbeLoading = false
                    fareProbeError = messageOf(e)
                }
            }
        }
    }

    internal fun closeFareProbe() {
        fareProbeOrder = null
        fareProbeResult = null
        fareProbeError = ""
        fareProbeLoading = false
    }

    internal fun openAlternatives(order: OrderItem) {
        altOrder = order
        altData = null
        altError = ""
        altLoading = true
        executor.execute {
            try {
                val res = api.orderAlternatives(order.id)
                val data = res.optJSONObject("alternatives")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    altLoading = false
                    altData = data
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    altLoading = false
                    altError = messageOf(e)
                }
            }
        }
    }

    /* ---------- 行程规划 / 实时情报 / 出行提醒 / 日历 ---------- */

    internal fun openTripPlan(order: OrderItem) {
        tripOrder = order
        tripPlan = null
        tripNotes = ""
        tripImageBase64 = ""
        tripImageName = ""
        tripError = ""
        tripLoading = true
        executor.execute {
            try {
                val res = api.getTripPlan(order.id)
                val plan = res.optJSONObject("trip_plan")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    tripLoading = false
                    if (plan != null) tripPlan = plan
                }
            } catch (_: Exception) {
                runOnUiThread {
                    if (!destroyed) tripLoading = false
                }
            }
        }
    }

    internal fun generateTripPlan() {
        val order = tripOrder ?: return
        if (tripLoading) return
        tripLoading = true
        tripError = ""
        val notes = tripNotes.trim()
        val b64 = tripImageBase64.ifEmpty { null }
        val type = tripImageType
        executor.execute {
            try {
                val res = api.createTripPlan(order.id, notes, b64, if (b64 != null) type else null)
                val plan = res.optJSONObject("trip_plan")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    tripLoading = false
                    tripPlan = plan
                    toast("AI 行程规划已生成")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    tripLoading = false
                    tripError = messageOf(e)
                }
            }
        }
    }

    internal fun openIntel(order: OrderItem) {
        intelOrder = order
        intelData = null
        intelError = ""
        intelLoading = true
        executor.execute {
            try {
                val res = api.getOrderIntel(order.id)
                val intel = res.optJSONObject("intel")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    intelLoading = false
                    intelData = intel
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    intelLoading = false
                    intelError = messageOf(e)
                }
            }
        }
    }

    internal fun openReminders(order: OrderItem) {
        reminderOrder = order
        newReminderTitle = ""
        reminderLoading = true
        executor.execute {
            try {
                val res = api.getReminders(order.id)
                val reminder = res.optJSONObject("reminder")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    reminderLoading = false
                    if (reminder != null) remindersByOrder[order.id] = reminder
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    reminderLoading = false
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun toggleReminderItem(item: JSONObject) {
        val order = reminderOrder ?: return
        if (reminderBusyItemId != null) return
        val itemId = item.optLong("id")
        reminderBusyItemId = itemId
        val nextDone = !item.optBoolean("done", false)
        executor.execute {
            try {
                val res = api.updateReminderItem(order.id, itemId, nextDone)
                val reminder = res.optJSONObject("reminder")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    reminderBusyItemId = null
                    if (reminder != null) remindersByOrder[order.id] = reminder
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    reminderBusyItemId = null
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun addReminderItem() {
        val order = reminderOrder ?: return
        val title = newReminderTitle.trim()
        if (title.isEmpty() || addingReminder) return
        addingReminder = true
        executor.execute {
            try {
                val res = api.addReminderItem(order.id, title)
                val reminder = res.optJSONObject("reminder")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    addingReminder = false
                    newReminderTitle = ""
                    if (reminder != null) remindersByOrder[order.id] = reminder
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    addingReminder = false
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun deleteReminderItem(item: JSONObject) {
        val order = reminderOrder ?: return
        if (reminderBusyItemId != null) return
        val itemId = item.optLong("id")
        reminderBusyItemId = itemId
        executor.execute {
            try {
                val res = api.deleteReminderItem(order.id, itemId)
                val reminder = res.optJSONObject("reminder")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    reminderBusyItemId = null
                    if (reminder != null) remindersByOrder[order.id] = reminder
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    reminderBusyItemId = null
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun addToCalendar(order: OrderItem) {
        executor.execute {
            try {
                val ics = api.orderCalendarIcs(order.id)
                val location = saveTextToDownloads("wingwatch-order-${order.id}.ics", "text/calendar", ics)
                runOnUiThread {
                    if (!destroyed) toast("日历文件已保存：$location，打开即可加入日历")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) toast(messageOf(e))
                }
            }
        }
    }

    /* ---------- 搭子共享 ---------- */

    internal fun openShareHub() {
        shareOrder = null
        shareData = null
        shareError = ""
        shareMediation = null
        shareOpen = true
        shareLoading = true
        executor.execute {
            try {
                val res = api.listShares()
                val list = ArrayList<JSONObject>()
                val arr = res.optJSONArray("shares")
                if (arr != null) {
                    for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { list.add(it) }
                }
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    shareLoading = false
                    shareList = list
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    shareLoading = false
                    shareError = messageOf(e)
                }
            }
        }
    }

    internal fun openOrderShare(order: OrderItem) {
        shareOrder = order
        shareData = null
        shareError = ""
        shareMediation = null
        shareOpen = true
        shareLoading = true
        executor.execute {
            try {
                val res = api.getShare(order.id)
                val share = res.optJSONObject("share")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    shareLoading = false
                    shareData = share
                }
            } catch (e: Exception) {
                if (e is ApiClient.ApiException && e.status == 404) {
                    runOnUiThread {
                        if (!destroyed) {
                            shareLoading = false
                            shareData = null
                        }
                    }
                } else {
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        shareLoading = false
                        shareError = messageOf(e)
                    }
                }
            }
        }
    }

    internal fun loadShareByCode(codeRaw: String) {
        val code = codeRaw.trim().uppercase(Locale.ROOT)
        if (code.isEmpty()) return
        shareOrder = null
        shareData = null
        shareError = ""
        shareMediation = null
        shareOpen = true
        shareLoading = true
        executor.execute {
            try {
                val res = api.getShareByCode(code)
                val share = res.optJSONObject("share")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    shareLoading = false
                    shareData = share
                    shareJoinCode = ""
                    val members = share?.optJSONArray("members")
                    if (members != null) {
                        for (i in 0 until members.length()) {
                            val m = members.optJSONObject(i) ?: continue
                            if (m.optString("user_id", "") == api.userId) {
                                shareJoinPrefs = SharePrefsForm(
                                    budget = m.optIntOrNull("budget_max")?.toString() ?: "",
                                    timePref = m.optStringOrEmpty("time_pref"),
                                    directOnly = m.optBoolean("direct_only", false),
                                    airline = m.optStringOrEmpty("airline")
                                )
                                break
                            }
                        }
                    }
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    shareLoading = false
                    shareError = messageOf(e)
                }
            }
        }
    }

    internal fun createShareForOrder() {
        val order = shareOrder ?: return
        shareError = ""
        executor.execute {
            try {
                val res = api.createShare(order.id)
                val share = res.optJSONObject("share")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    shareData = share
                    if (share != null) toast("共享已开启，邀请码 ${share.optString("code")}")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) shareError = messageOf(e)
                }
            }
        }
    }

    internal fun mediateShare() {
        val code = shareData?.optString("code", "") ?: ""
        if (code.isEmpty() || shareMediating) return
        shareMediating = true
        shareError = ""
        executor.execute {
            try {
                val res = api.mediateShareByCode(code)
                val mediation = res.optJSONObject("mediation")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    shareMediating = false
                    shareMediation = mediation
                    if (mediation != null) toast("AI 搭子协调建议已生成")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    shareMediating = false
                    shareError = messageOf(e)
                }
            }
        }
    }

    internal fun applyShareConsensus() {
        val data = shareData ?: return
        confirmDialog = ConfirmDialogState(
            title = "应用共识",
            message = "确定按当前成员共识更新你的委托条件吗？",
            positive = "确认更新"
        ) {
            executor.execute {
                try {
                    val res = api.applyShare(data.optLong("order_id"))
                    val share = res.optJSONObject("share")
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        if (share != null) shareData = share
                        shareMediation = null
                        toast("已按共识更新委托条件")
                        refreshData(true)
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (!destroyed) shareError = messageOf(e)
                    }
                }
            }
        }
    }

    internal fun closeShareForOrder() {
        val data = shareData ?: return
        confirmDialog = ConfirmDialogState(
            title = "关闭共享",
            message = "确定关闭共享吗？成员将无法继续查看或投票。",
            positive = "确定关闭"
        ) {
            executor.execute {
                try {
                    api.closeShare(data.optLong("order_id"))
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        shareData = null
                        toast("共享已关闭")
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (!destroyed) shareError = messageOf(e)
                    }
                }
            }
        }
    }

    private fun sharePrefsJson(prefs: SharePrefsForm, includeNulls: Boolean): JSONObject {
        val obj = JSONObject()
        val budget = prefs.budget.trim().toIntOrNull()
        if (budget != null && budget > 0) obj.put("budget_max", budget)
        else if (includeNulls) obj.put("budget_max", JSONObject.NULL)
        if (prefs.timePref.isNotEmpty()) obj.put("time_pref", prefs.timePref)
        else if (includeNulls) obj.put("time_pref", JSONObject.NULL)
        if (prefs.directOnly) obj.put("direct_only", true)
        else if (includeNulls) obj.put("direct_only", JSONObject.NULL)
        val airline = prefs.airline.trim()
        if (airline.isNotEmpty()) obj.put("airline", airline)
        else if (includeNulls) obj.put("airline", JSONObject.NULL)
        return obj
    }

    internal fun joinShareFlow(codeOverride: String? = null) {
        if (shareJoining) return
        val code = (codeOverride ?: shareJoinCode).trim().uppercase(Locale.ROOT)
        if (code.isEmpty()) {
            shareError = "请输入邀请码"
            return
        }
        val name = shareJoinName.trim()
        if (name.isEmpty()) {
            shareError = "请填写你的昵称（方便同伴识别）"
            return
        }
        shareJoining = true
        shareError = ""
        val prefs = sharePrefsJson(shareJoinPrefs, includeNulls = false)
        executor.execute {
            try {
                api.joinShare(code, name, if (prefs.length() > 0) prefs else null)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    shareJoining = false
                    shareJoinPrefs = SharePrefsForm()
                    shareJoinName = ""
                    loadShareByCode(code)
                    toast("已加入共享委托")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    shareJoining = false
                    shareError = messageOf(e)
                }
            }
        }
    }

    internal fun saveShareMemberPrefs() {
        val data = shareData ?: return
        if (shareSavingPrefs) return
        shareSavingPrefs = true
        shareError = ""
        val prefs = sharePrefsJson(shareJoinPrefs, includeNulls = true)
        executor.execute {
            try {
                val res = api.updateShareMember(data.optString("code", ""), prefs)
                val share = res.optJSONObject("share")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    shareSavingPrefs = false
                    if (share != null) shareData = share
                    toast("你的偏好已更新")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    shareSavingPrefs = false
                    shareError = messageOf(e)
                }
            }
        }
    }

    internal fun voteShareCard(cardId: Long, vote: String) {
        val data = shareData ?: return
        val code = data.optString("code", "")
        if (code.isEmpty()) return
        executor.execute {
            try {
                api.voteShareCard(code, cardId, vote)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    toast(if (vote == "agree") "已投票：同意" else "已投票：再等等")
                    loadShareByCode(code)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) shareError = messageOf(e)
                }
            }
        }
    }

    internal fun leaveShare() {
        val data = shareData ?: return
        confirmDialog = ConfirmDialogState(
            title = "退出共享",
            message = "确定退出该共享委托吗？",
            positive = "确定退出"
        ) {
            executor.execute {
                try {
                    api.leaveShare(data.optString("code", ""))
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        shareData = null
                        shareOpen = false
                        toast("已退出共享")
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (!destroyed) shareError = messageOf(e)
                    }
                }
            }
        }
    }

    /* ---------- AI 智能体 ---------- */

    internal fun openAgent() {
        agentOpen = true
        agentError = ""
        prefs.edit().putBoolean(KEY_AGENT_SEEN, true).apply()
        loadAgentCapabilities()
        if (agentSessionId.isNotEmpty()) loadAgentSession(silent = false)
    }

    private fun loadAgentCapabilities() {
        executor.execute {
            try {
                val caps = api.agentCapabilities()
                runOnUiThread {
                    if (!destroyed) agentCapabilities = caps
                }
            } catch (_: Exception) {
                // 能力目录失败不阻塞聊天
            }
        }
    }

    internal fun loadAgentSession(silent: Boolean = false) {
        val id = agentSessionId
        if (id.isEmpty()) return
        agentLoadingHistory = true
        if (!silent) agentError = ""
        executor.execute {
            try {
                val data = api.agentGetSession(id)
                val (messages, proposals) = parseAgentSession(data)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    agentLoadingHistory = false
                    agentMessages = messages
                    agentPendingProposals = proposals
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    agentLoadingHistory = false
                    if (e is ApiClient.ApiException && e.status == 404) {
                        agentSessionId = ""
                        prefs.edit().remove(KEY_AGENT_SESSION).apply()
                        agentMessages = emptyList()
                        agentPendingProposals = emptyList()
                    } else if (!silent) {
                        agentError = messageOf(e)
                    }
                }
            }
        }
    }

    internal fun newAgentConversation() {
        if (agentBusy) return
        val old = agentSessionId
        if (old.isNotEmpty()) {
            executor.execute {
                try {
                    api.agentDeleteSession(old)
                } catch (_: Exception) {
                    // 关闭旧会话失败不影响新对话
                }
            }
        }
        agentSessionId = ""
        prefs.edit().remove(KEY_AGENT_SESSION).apply()
        agentMessages = emptyList()
        agentPendingProposals = emptyList()
        agentError = ""
        agentInput = ""
    }

    private fun updateStreamingAssistant(update: (AgentMessage) -> AgentMessage) {
        if (agentMessages.isEmpty()) return
        val last = agentMessages.last()
        if (last.role != "assistant") return
        agentMessages = agentMessages.dropLast(1) + update(last)
    }

    private fun metaFromEvent(data: JSONObject, current: AgentMessage): AgentMessage {
        val guard = data.optJSONObject("guardrails")
        return current.copy(
            metaMode = data.optStringOrEmpty("mode"),
            metaWorkflow = data.optStringOrEmpty("workflow_title").ifEmpty { data.optStringOrEmpty("workflow") },
            metaModel = data.optStringOrEmpty("model"),
            metaLatencyMs = data.optIntOrNull("latency_ms"),
            steps = parseAgentStepsForUi(data),
            clarification = parseClarificationForUi(data),
            fallbackReason = data.optStringOrEmpty("fallback_reason"),
            guardrailsPassed = guard?.optBoolean("passed", true) ?: true
        )
    }

    private fun sendAgentMessage(prompt: String? = null) {
        if (agentBusy) return
        val text = (prompt ?: agentInput).trim()
        if (text.isEmpty()) return
        if (prompt == null) agentInput = ""
        agentError = ""
        agentMessages = agentMessages + AgentMessage(role = "user", content = text) +
            AgentMessage(role = "assistant", content = "", streaming = true)
        agentBusy = true
        agentBusyStage = "智能体正在规划并调用工具…"
        val currentSession = agentSessionId
        executor.execute {
            try {
                val res = api.agentRunStream(text, currentSession.ifEmpty { null }) { event, data ->
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        when (event) {
                            "status" -> {
                                val message = data.optString("message", "")
                                if (message.isNotEmpty()) agentBusyStage = message
                            }
                            "step" -> {
                                val step = data.optJSONObject("step")
                                val name = step?.optString("name", "") ?: ""
                                if (name.isNotEmpty()) agentBusyStage = "正在调用：${toolLabel(name)}"
                            }
                            "meta" -> updateStreamingAssistant { metaFromEvent(data, it) }
                            "delta" -> {
                                val delta = data.optString("text", "")
                                if (delta.isNotEmpty()) updateStreamingAssistant { it.copy(content = it.content + delta) }
                            }
                            "done" -> {
                                val reply = data.optString("reply", "")
                                updateStreamingAssistant { msg ->
                                    val withMeta = metaFromEvent(data, msg)
                                    withMeta.copy(content = reply.ifEmpty { msg.content }, streaming = false)
                                }
                            }
                        }
                    }
                }
                val newSession = res.optString("session_id", "")
                val proposals = parseProposalsFromResult(res)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    if (newSession.isNotEmpty()) {
                        agentSessionId = newSession
                        prefs.edit().putString(KEY_AGENT_SESSION, newSession).apply()
                    }
                    // 若流式 done 事件未到达，使用最终结果兜底
                    val last = agentMessages.lastOrNull()
                    if (last != null && last.role == "assistant" && (last.streaming || last.content.isEmpty())) {
                        val reply = res.optString("reply", "")
                        updateStreamingAssistant { msg ->
                            val withMeta = metaFromEvent(res, msg)
                            withMeta.copy(content = reply.ifEmpty { msg.content.ifEmpty { "（智能体暂时没有返回内容）" } }, streaming = false)
                        }
                    }
                    val merged = ArrayList(agentPendingProposals)
                    for (p in proposals) {
                        if (merged.none { it.id == p.id }) merged.add(p)
                    }
                    agentPendingProposals = merged
                    agentBusy = false
                    agentBusyStage = ""
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    agentError = messageOf(e)
                    updateStreamingAssistant { it.copy(content = "调用失败：${messageOf(e)}", streaming = false, error = true) }
                    agentBusy = false
                    agentBusyStage = ""
                }
            }
        }
    }

    internal fun sendAgentInput() = sendAgentMessage(null)
    internal fun sendAgentQuickPrompt(text: String) = sendAgentMessage(text)

    internal fun confirmAgentProposal(proposal: AgentProposal) {
        if (agentProposalBusyId.isNotEmpty() || agentSessionId.isEmpty()) return
        agentProposalBusyId = proposal.id
        agentError = ""
        val sid = agentSessionId
        executor.execute {
            try {
                val res = api.agentConfirmProposal(sid, proposal.id)
                val summary = res.optStringOrEmpty("summary").ifEmpty { res.optStringOrEmpty("reply").ifEmpty { "已确认执行" } }
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    agentProposalBusyId = ""
                    agentPendingProposals = agentPendingProposals.filter { it.id != proposal.id }
                    agentMessages = agentMessages + AgentMessage(role = "assistant", content = "✅ $summary", notice = true)
                    toast("已确认执行")
                    refreshData(true)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    agentProposalBusyId = ""
                    agentError = messageOf(e)
                    if (e is ApiClient.ApiException && (e.status == 404 || e.status == 409)) loadAgentSession(silent = true)
                }
            }
        }
    }

    internal fun rejectAgentProposal(proposal: AgentProposal) {
        if (agentProposalBusyId.isNotEmpty() || agentSessionId.isEmpty()) return
        agentProposalBusyId = proposal.id
        agentError = ""
        val sid = agentSessionId
        executor.execute {
            try {
                api.agentRejectProposal(sid, proposal.id)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    agentProposalBusyId = ""
                    agentPendingProposals = agentPendingProposals.filter { it.id != proposal.id }
                    agentMessages = agentMessages + AgentMessage(role = "assistant", content = "已忽略该方案，没有做任何修改。", notice = true)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    agentProposalBusyId = ""
                    agentError = messageOf(e)
                    if (e is ApiClient.ApiException && (e.status == 404 || e.status == 409)) loadAgentSession(silent = true)
                }
            }
        }
    }

    internal fun toolLabel(name: String): String = when (name) {
        "list_orders" -> "查询委托列表"
        "get_order" -> "查看委托详情"
        "get_decision_card" -> "查看决策卡"
        "list_pending_cards" -> "待确认决策卡"
        "get_price_forecast" -> "预测蹲守时机"
        "get_wait_insight" -> "等待体检"
        "get_price_trend" -> "价格走势"
        "get_trip_reminder" -> "出行清单"
        "plan_trip" -> "行程规划"
        "get_preferences" -> "偏好记忆"
        "get_share_consensus" -> "搭子共识"
        "mediate_share_consensus" -> "AI 搭子协调"
        "search_my_history" -> "本地历史检索"
        "probe_fare_total" -> "AI 模拟下单核价"
        "parse_order_request" -> "解析委托草稿"
        "propose_create_order" -> "生成创建方案"
        "propose_order_update" -> "生成改单方案"
        "propose_activate_order" -> "生成开始盯守方案"
        "propose_cancel_order" -> "生成取消方案"
        "propose_apply_share_consensus" -> "生成共识改单方案"
        "propose_reminder_item" -> "清单补充建议"
        "create_order_draft" -> "创建委托草稿"
        else -> name.ifEmpty { "工具" }
    }

    /* ---------- AI 记忆 ---------- */

    internal fun openPrefs() {
        prefsOpen = true
        prefsError = ""
        prefsLoading = true
        executor.execute {
            try {
                val res = api.getPreferences()
                val profile = res.optJSONObject("preferences")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    prefsLoading = false
                    prefsProfile = profile
                    syncPrefForm(profile)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    prefsLoading = false
                    prefsError = messageOf(e)
                }
            }
        }
    }

    internal fun syncPrefForm(profile: JSONObject?) {
        val entries = profile?.optJSONObject("entries") ?: JSONObject()
        prefForm = PrefForm(
            timePref = entries.optJSONObject("time_pref")?.optStringOrEmpty("value") ?: "",
            directOnly = entries.optJSONObject("direct_only")?.optBoolean("value", false) ?: false,
            cabin = entries.optJSONObject("cabin")?.optStringOrEmpty("value") ?: "",
            airline = entries.optJSONObject("airline")?.optStringOrEmpty("value") ?: "",
            quantity = entries.optJSONObject("quantity")?.opt("value")?.toString()?.takeIf { it != "null" } ?: "",
            budgetMax = entries.optJSONObject("budget_max")?.opt("value")?.toString()?.takeIf { it != "null" } ?: "",
            route = entries.optJSONObject("route")?.optStringOrEmpty("value") ?: ""
        )
    }

    internal fun savePrefs() {
        if (prefsSaving) return
        prefsSaving = true
        prefsError = ""
        val entries = JSONObject()
        val f = prefForm
        if (f.timePref.isNotEmpty()) entries.put("time_pref", f.timePref)
        if (f.directOnly) entries.put("direct_only", true)
        if (f.cabin.isNotEmpty()) entries.put("cabin", f.cabin)
        if (f.airline.trim().isNotEmpty()) entries.put("airline", f.airline.trim())
        val qty = f.quantity.trim().toIntOrNull()
        if (qty != null) entries.put("quantity", qty)
        val budget = f.budgetMax.trim().toIntOrNull()
        if (budget != null) entries.put("budget_max", budget)
        if (f.route.trim().isNotEmpty()) entries.put("route", f.route.trim())
        if (entries.length() == 0) {
            prefsSaving = false
            prefsError = "至少填写一项偏好，或使用「清空记忆」"
            return
        }
        executor.execute {
            try {
                val res = api.updatePreferences(entries)
                val profile = res.optJSONObject("preferences")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    prefsSaving = false
                    prefsProfile = profile
                    syncPrefForm(profile)
                    toast("偏好记忆已更新（手工设置优先于自动学习）")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    prefsSaving = false
                    prefsError = messageOf(e)
                }
            }
        }
    }

    internal fun clearPrefs() {
        confirmDialog = ConfirmDialogState(
            title = "清空偏好记忆",
            message = "确定清空全部偏好记忆吗？清空后默认暂停自动学习，可随时点「重新学习」。",
            positive = "清空记忆"
        ) {
            executor.execute {
                try {
                    val res = api.clearPreferences()
                    val profile = res.optJSONObject("preferences")
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        prefsProfile = profile
                        syncPrefForm(profile)
                        toast("偏好记忆已清空")
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (!destroyed) prefsError = messageOf(e)
                    }
                }
            }
        }
    }

    internal fun refreshPrefs() {
        executor.execute {
            try {
                val res = api.refreshPreferences()
                val profile = res.optJSONObject("preferences")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    prefsProfile = profile
                    syncPrefForm(profile)
                    toast("已重新开启自动学习并更新偏好记忆")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) prefsError = messageOf(e)
                }
            }
        }
    }

    /* ---------- 跨端连接 ---------- */

    internal fun openBindings() {
        bindOpen = true
        bindError = ""
        bindCode = null
        bindLoading = true
        executor.execute {
            try {
                val res = api.listBindings()
                val list = ArrayList<JSONObject>()
                val arr = res.optJSONArray("bindings")
                if (arr != null) {
                    for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { list.add(it) }
                }
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    bindLoading = false
                    bindings = list
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    bindLoading = false
                    bindError = messageOf(e)
                }
            }
        }
    }

    internal fun generateBindCode() {
        bindError = ""
        executor.execute {
            try {
                val res = api.createBindCode("feishu")
                val code = res.optJSONObject("binding_code")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    bindCode = code
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!destroyed) bindError = messageOf(e)
                }
            }
        }
    }

    internal fun unbindChannel(id: Long) {
        confirmDialog = ConfirmDialogState(
            title = "解除绑定",
            message = "确定解除该渠道绑定吗？",
            positive = "解除绑定"
        ) {
            executor.execute {
                try {
                    api.deleteBinding(id)
                    val res = api.listBindings()
                    val list = ArrayList<JSONObject>()
                    val arr = res.optJSONArray("bindings")
                    if (arr != null) {
                        for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { list.add(it) }
                    }
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        bindings = list
                        toast("已解除绑定")
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (!destroyed) bindError = messageOf(e)
                    }
                }
            }
        }
    }

    /* ---------- 我的数据 ---------- */

    internal fun openDataSheet() {
        deleteArmed = false
        dataSheetOpen = true
        notifyTestResults = null
        calendarUrl = ""
        calendarStatus = null
        aiPolicy = null
        notifyStatus = null
        executor.execute {
            val policy = try { api.getAiPolicy().optJSONObject("ai_policy") } catch (_: Exception) { null }
            val notify = try { api.notificationsStatus() } catch (_: Exception) { null }
            val calendar = try { api.getCalendarStatus().optJSONObject("subscription") } catch (_: Exception) { null }
            runOnUiThread {
                if (destroyed) return@runOnUiThread
                aiPolicy = policy
                notifyStatus = notify
                calendarStatus = calendar
            }
        }
    }

    internal fun closeDataSheet() {
        if (dataBusy.isNotEmpty()) return
        dataSheetOpen = false
        deleteArmed = false
    }

    internal fun loadNotifyStatus() {
        executor.execute {
            try {
                val res = api.notificationsStatus()
                runOnUiThread {
                    if (!destroyed) notifyStatus = res
                }
            } catch (_: Exception) {
                // 忽略
            }
        }
    }

    internal fun exportMyData() {
        if (dataBusy.isNotEmpty()) return
        dataBusy = "export"
        executor.execute {
            try {
                val pkg = api.exportData()
                val json = pkg.toString(2)
                val uid = pkg.optString("user_id", api.userId)
                val shortId = if (uid.length > 12) uid.substring(0, 12) else uid
                val fileName = "wingwatch-audit-${shortId.ifEmpty { "me" }}.json"
                val location = saveTextToDownloads(fileName, "application/json", json)
                val data = pkg.optJSONObject("data")
                val orderCount = data?.optJSONArray("orders")?.length() ?: 0
                val receiptCount = data?.optJSONArray("receipts")?.length() ?: 0
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    dataBusy = ""
                    toast("审计包已导出（$orderCount 条委托 · $receiptCount 条回执）：$location")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    dataBusy = ""
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun copyRecoveryCode() {
        val code = api.recoveryCode()
        if (code.isEmpty()) {
            toast("当前没有可备份的匿名身份")
            return
        }
        try {
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
            cm?.setPrimaryClip(ClipData.newPlainText("wingwatch-recovery", code))
            toast("身份恢复码已复制，请妥善保管（等同于登录凭证）")
        } catch (_: Exception) {
            messageDialog = MessageDialogState("身份恢复码", code)
        }
    }

    internal fun rotateRecoveryCode() {
        if (recoveryBusy) return
        confirmDialog = ConfirmDialogState(
            title = "重新生成恢复码",
            message = "重新生成后旧恢复码与已迁移设备令牌立即失效，确定继续吗？",
            positive = "重新生成"
        ) {
            recoveryBusy = true
            executor.execute {
                try {
                    val res = api.rotateRecoveryCode()
                    val uid = res.optString("user_id", "")
                    val secret = res.optString("user_secret", "")
                    if (uid.isNotEmpty() && secret.isNotEmpty()) api.saveCreds(uid, secret)
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        recoveryBusy = false
                        toast("恢复码已重新生成，旧恢复码与已迁移设备已失效；请立即复制保存新恢复码")
                        refreshData(true)
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        recoveryBusy = false
                        toast(messageOf(e))
                    }
                }
            }
        }
    }

    internal fun restoreIdentity() {
        if (recoveryBusy) return
        val pair = try {
            api.decodeRecoveryCode(recoveryCodeInput)
        } catch (e: Exception) {
            toast(messageOf(e))
            return
        }
        recoveryBusy = true
        executor.execute {
            try {
                val me = api.verifyCreds(pair.first, pair.second)
                api.saveCreds(pair.first, pair.second)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    recoveryBusy = false
                    resetIdentityViewState()
                    recoveryCodeInput = ""
                    deleteArmed = false
                    dataSheetOpen = false
                    toast("已恢复匿名身份 ${me.optString("user_id")}")
                    refreshData(true)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    recoveryBusy = false
                    val msg = if (e is ApiClient.ApiException && e.status == 401) "恢复码无效或身份已不存在" else messageOf(e)
                    toast(msg)
                }
            }
        }
    }

    internal fun generateTransferCode() {
        if (transferCodeBusy) return
        transferCodeBusy = true
        executor.execute {
            try {
                val res = api.createTransferCode()
                val code = res.optJSONObject("transfer_code")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    transferCodeBusy = false
                    transferCode = code
                    toast("设备迁移码已生成，10 分钟内有效且仅可使用一次")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    transferCodeBusy = false
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun claimTransferIdentity() {
        if (transferClaimBusy) return
        val code = transferClaimInput.trim()
        if (code.isEmpty()) {
            toast("请输入迁移码")
            return
        }
        transferClaimBusy = true
        executor.execute {
            try {
                val res = api.claimTransferCode(code, "android")
                val uid = res.optString("user_id", "")
                val secret = res.optString("user_secret", "")
                if (uid.isEmpty() || secret.isEmpty()) throw ApiClient.ApiException(500, "迁移响应缺少凭证")
                api.saveCreds(uid, secret)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    transferClaimBusy = false
                    resetIdentityViewState()
                    transferClaimInput = ""
                    deleteArmed = false
                    dataSheetOpen = false
                    toast("已迁移到新设备身份 $uid")
                    refreshData(true)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    transferClaimBusy = false
                    val msg = if (e is ApiClient.ApiException && e.status == 400) "迁移码无效或已过期" else messageOf(e)
                    toast(msg)
                }
            }
        }
    }

    internal fun toggleAiPolicy() {
        val current = aiPolicy ?: return
        if (aiPolicyBusy) return
        aiPolicyBusy = true
        val nextEnabled = !current.optBoolean("cloud_ai_enabled", true)
        executor.execute {
            try {
                val res = api.updateAiPolicy(nextEnabled)
                val policy = res.optJSONObject("ai_policy")
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    aiPolicyBusy = false
                    aiPolicy = policy
                    toast(if (nextEnabled) "已允许云端 AI" else "已开启仅本地 AI：文本/截图/工具摘要不再发送到云端大模型")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    aiPolicyBusy = false
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun testBackendNotifications() {
        if (notifyTestBusy) return
        notifyTestBusy = true
        executor.execute {
            try {
                val res = api.testNotifications()
                val channels = res.optJSONArray("results")
                val count = res.optInt("channel_count", channels?.length() ?: 0)
                val okCount = if (channels != null) {
                    var n = 0
                    for (i in 0 until channels.length()) if (channels.optJSONObject(i)?.optBoolean("ok", false) == true) n++
                    n
                } else 0
                val msg = when {
                    count == 0 -> res.optString("hint", "尚未配置外部通知通道")
                    res.optBoolean("any_ok", false) -> "测试通知已发送：$okCount 个通道成功" + if (okCount < count) "，部分通道失败" else ""
                    else -> "测试通知全部失败，请查看各通道错误提示"
                }
                val statusRes = try { api.notificationsStatus() } catch (_: Exception) { null }
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    notifyTestBusy = false
                    notifyTestResults = res
                    if (statusRes != null) notifyStatus = statusRes
                    toast(msg)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    notifyTestBusy = false
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun createCalendarSubscription() {
        if (calendarBusy) return
        val already = calendarStatus?.optBoolean("active", false) == true
        if (already) {
            confirmDialog = ConfirmDialogState(
                title = "重新生成日历订阅",
                message = "重新生成后旧日历订阅链接立即失效，确定继续吗？",
                positive = "重新生成"
            ) {
                doCreateCalendarSubscription()
            }
        } else {
            doCreateCalendarSubscription()
        }
    }

    private fun doCreateCalendarSubscription() {
        if (calendarBusy) return
        calendarBusy = true
        executor.execute {
            try {
                val res = api.createCalendar("我的望航行程")
                val sub = res.optJSONObject("subscription")
                val path = sub?.optString("path", "").orEmpty()
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    calendarBusy = false
                    if (sub != null) {
                        if (!sub.has("active")) sub.put("active", true)
                        calendarStatus = sub
                    }
                    calendarUrl = if (path.isNotEmpty()) webcalUrl(path) else ""
                    toast("日历订阅链接已生成：请复制后在系统日历中添加只读订阅")
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    calendarBusy = false
                    toast(messageOf(e))
                }
            }
        }
    }

    internal fun revokeCalendarSubscription() {
        if (calendarBusy) return
        confirmDialog = ConfirmDialogState(
            title = "撤销日历订阅",
            message = "撤销后旧日历订阅链接立即失效，确定撤销吗？",
            positive = "确定撤销"
        ) {
            calendarBusy = true
            executor.execute {
                try {
                    api.revokeCalendar()
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        calendarBusy = false
                        calendarStatus = JSONObject().put("active", false)
                        calendarUrl = ""
                        toast("已撤销系统日历订阅，旧链接立即失效")
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (destroyed) return@runOnUiThread
                        calendarBusy = false
                        toast(messageOf(e))
                    }
                }
            }
        }
    }

    private fun webcalUrl(path: String): String {
        val base = try {
            val uri = Uri.parse(serverUrl)
            val host = uri.host ?: ""
            val port = if (uri.port != -1) ":${uri.port}" else ""
            "webcal://$host$port"
        } catch (_: Exception) {
            "webcal://"
        }
        return base + path
    }

    internal fun deleteMyData() {
        if (dataBusy.isNotEmpty()) return
        dataBusy = "delete"
        executor.execute {
            try {
                val res = api.deleteData()
                val deletedOrders = res.optJSONObject("deleted")?.optInt("orders", 0) ?: 0
                api.clearCreds()
                api.register()
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    dataBusy = ""
                    resetIdentityViewState()
                    deleteArmed = false
                    dataSheetOpen = false
                    toast("已删除 $deletedOrders 条委托及全部记录，并生成新的匿名身份")
                    refreshData(true)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    dataBusy = ""
                    toast(messageOf(e))
                }
            }
        }
    }

    private fun resetIdentityViewState() {
        identityGeneration++
        orders = emptyList()
        cards = emptyList()
        receiptsByOrder.clear()
        auditByOrder.clear()
        remindersByOrder.clear()
        trendsByOrder.clear()
        dailyBrief = null
        standup = null
        standupReplyResult = null
        standupReplyInput = ""
        strategyOrder = null
        strategyPlan = null
        strategyError = ""
        strategyBusyId = ""
        aiHubOpen = false
        weeklyReview = null
        aiActionsList = emptyList()
        aiLogsList = emptyList()
        purchaseAdviceByCard.clear()
        adviceRequested.clear()
        expandedReceiptOrderId = null
        expandedTrendOrderId = null
        shareData = null
        shareOrder = null
        shareList = emptyList()
        shareMediation = null
        if (agentSessionId.isNotEmpty()) {
            agentMessages = emptyList()
            agentPendingProposals = emptyList()
            agentSessionId = ""
            prefs.edit().remove(KEY_AGENT_SESSION).apply()
        }
    }

    /* ---------- 系统通知 ---------- */

    internal fun openManual() {
        manualOpen = true
    }

    private fun ensureNotificationChannel() {
        LocalNotifier.ensureChannel(this)
    }

    private fun notificationsEnabled(): Boolean {
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
        return manager != null && manager.areNotificationsEnabled()
    }

    internal fun currentNotificationPermission(): String {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                return if (prefs.getBoolean(KEY_NOTIFY_ASKED, false)) "denied" else "default"
            }
        }
        return if (notificationsEnabled()) "granted" else "denied"
    }

    internal fun requestNotificationPermission() {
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

    internal fun openNotificationSettings() {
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

    internal fun showSystemNotification(
        title: String,
        body: String,
        orderId: Long? = null,
        cardId: Long? = null
    ) {
        if (currentNotificationPermission() != "granted") return
        if (cardId != null && cardId > 0L) {
            // 决策卡通知附带「同意购买 / 暂不」快捷操作（与后台同步共用同一通知构造器）
            LocalNotifier.showCard(this, title, body, orderId ?: 0L, cardId)
        } else if (orderId != null && orderId > 0L) {
            LocalNotifier.showPayment(this, title, body, orderId)
        } else {
            LocalNotifier.showSimple(this, title, body)
        }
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

    /* ---------- 图片选择 / 保存文件 ---------- */

    internal fun handleImagePicked(target: String, uri: Uri) {
        executor.execute {
            try {
                val (base64, mediaType, name) = readImageBase64(uri)
                runOnUiThread {
                    if (destroyed) return@runOnUiThread
                    when {
                        target.startsWith("proof:") -> {
                            val orderId = target.removePrefix("proof:").toLongOrNull()
                            if (orderId != null) {
                                analyzeProofImage(orderId, base64, mediaType)
                            }
                        }
                        target == "draft" || target == "draft_share" -> {
                            aiDraftImageBase64 = base64
                            aiDraftImageType = mediaType
                            aiDraftImageName = name
                            if (target == "draft_share") runAiDraft()
                        }
                        target == "trip" -> {
                            tripImageBase64 = base64
                            tripImageType = mediaType
                            tripImageName = name
                        }
                    }
                }
            } catch (e: Exception) {
                toast("读取图片失败：${messageOf(e)}")
            }
        }
    }

    private fun readImageBase64(uri: Uri): Triple<String, String, String> {
        val bytes = contentResolver.openInputStream(uri)?.use { it.readBytes() }
            ?: throw IllegalStateException("无法读取图片")
        var data = bytes
        var mediaType = contentResolver.getType(uri) ?: "image/png"
        if (mediaType !in listOf("image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif")) {
            mediaType = "image/png"
        }
        if (data.size > 1_500_000) {
            val bmp = BitmapFactory.decodeByteArray(data, 0, data.size)
            if (bmp != null) {
                val out = ByteArrayOutputStream()
                bmp.compress(android.graphics.Bitmap.CompressFormat.JPEG, 80, out)
                data = out.toByteArray()
                mediaType = "image/jpeg"
            }
        }
        if (data.size > 2_000_000) throw IllegalStateException("图片过大，请压缩后再试")
        var name = "图片"
        try {
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
                if (cursor.moveToFirst()) {
                    val index = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (index >= 0) cursor.getString(index)?.let { if (it.isNotBlank()) name = it }
                }
            }
        } catch (_: Exception) {
            // 使用默认名称
        }
        return Triple(Base64.encodeToString(data, Base64.NO_WRAP), mediaType, name)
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

    /* ---------- 通用方法 ---------- */

    internal fun isHttpUrl(url: String): Boolean = Regex("^https?://", RegexOption.IGNORE_CASE).containsMatchIn(url)

    internal fun openUrl(url: String?) {
        if (url.isNullOrBlank()) {
            toast("没有可打开的链接")
            return
        }
        if (!isHttpUrl(url.trim())) {
            toast("链接格式不正确")
            return
        }
        try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url.trim())))
        } catch (_: Exception) {
            toast("无法打开外部链接")
        }
    }

    internal fun copyToClipboard(text: String, label: String) {
        if (text.isEmpty()) return
        try {
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
            cm?.setPrimaryClip(ClipData.newPlainText("wingwatch", text))
            toast("$label 已复制")
        } catch (_: Exception) {
            toast("复制失败")
        }
    }

    internal fun toast(text: String) {
        runOnUiThread {
            if (!destroyed) Toast.makeText(this, text, Toast.LENGTH_SHORT).show()
        }
    }

    internal fun messageOf(e: Exception): String =
        e.message?.takeIf { it.isNotBlank() } ?: "网络请求失败，请检查后端服务"

    internal fun notificationPermissionLabel(perm: String): String = when (perm) {
        "granted" -> "已开启"
        "denied" -> "未授权（可在系统设置中允许）"
        else -> "未开启"
    }

    /* ---------- 生命周期 ---------- */

    override fun onResume() {
        super.onResume()
        if (!::prefs.isInitialized) return
        notifyPerm = currentNotificationPermission()
        if (serverUrl.isNotEmpty()) BackgroundSync.schedule(this)
        if (screen == "main" && serverUrl.isNotEmpty()) refreshData(true)
        if (screen == "offline" && !discoveryRunning) startDiscovery()
    }

    override fun onDestroy() {
        destroyed = true
        discoveryGeneration++
        if (::mainHandler.isInitialized) mainHandler.removeCallbacksAndMessages(null)
        if (::executor.isInitialized) executor.shutdownNow()
        super.onDestroy()
    }

    companion object {
        private const val PREFS = "wingwatch"
        private const val KEY_SERVER_URL = "server_url"
        private const val KEY_NOTIFY_ASKED = "notify_permission_asked"
        private const val KEY_AGENT_SESSION = "agent_session_id"
        private const val KEY_AGENT_SEEN = "agent_entry_seen"
        private const val REQ_NOTIFY_PERMISSION = 1003
        private const val EXTRA_ORDER_ID = "ww_order_id"
        private const val EXTRA_CARD_ID = "ww_card_id"
        private const val POLL_INTERVAL_MS = 15000L
        private const val DISCOVERY_RETRY_MS = 6000L
    }
}
