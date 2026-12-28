package com.wingwatch.app

import android.Manifest
import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.drawable.Icon
import android.os.Build
import android.os.SystemClock
import org.json.JSONObject
import java.util.concurrent.atomic.AtomicInteger

/* ---------- 纯逻辑：可脱离 Android 运行时在 JVM 单测中验证 ---------- */

internal data class CardSnapshot(
    val id: Long,
    val orderId: Long,
    val status: String,
    val title: String
)

internal data class OrderSnapshot(
    val id: Long,
    val status: String,
    val target: String
)

internal data class AlertItem(
    val kind: String,
    val orderId: Long,
    val cardId: Long,
    val title: String,
    val body: String
)

internal data class SyncDecision(
    val alerts: List<AlertItem>,
    val seenCards: Set<Long>,
    val seenPayments: Set<Long>
)

internal object BackgroundSyncLogic {
    const val MAX_SEEN = 500

    /**
     * 计算本轮后台同步需要提示的新变化：
     * - baseline=true：首次同步只记录基线，不补发旧通知；
     * - 新决策卡仅在 status=pending 时提示（所有见过的卡都记入 seen，避免重复）；
     * - 委托仅在进入 awaiting_payment 时提示一次；
     * - 返回的集合应写回本机，前台与后台共用同一已见集合避免重复通知。
     */
    fun plan(
        cards: List<CardSnapshot>,
        orders: List<OrderSnapshot>,
        seenCards: Set<Long>,
        seenPayments: Set<Long>,
        baseline: Boolean
    ): SyncDecision {
        val nextCards = LinkedHashSet<Long>().apply { addAll(seenCards) }
        val nextPayments = LinkedHashSet<Long>().apply { addAll(seenPayments) }
        val alerts = ArrayList<AlertItem>()
        if (baseline) {
            cards.forEach { nextCards.add(it.id) }
            orders.filter { it.status == "awaiting_payment" }.forEach { nextPayments.add(it.id) }
        } else {
            cards.forEach { card ->
                val isNew = nextCards.add(card.id)
                if (isNew && card.status == "pending") {
                    alerts.add(
                        AlertItem(
                            kind = "card",
                            orderId = card.orderId,
                            cardId = card.id,
                            title = "望航 · 蹲到了",
                            body = card.title.ifBlank { "有新的决策卡" }
                        )
                    )
                }
            }
            orders.forEach { order ->
                if (order.status == "awaiting_payment" && nextPayments.add(order.id)) {
                    alerts.add(
                        AlertItem(
                            kind = "payment",
                            orderId = order.id,
                            cardId = 0L,
                            title = "望航 · 待付款提醒",
                            body = "${order.target} 已锁定意向价，请到官方页面付款"
                        )
                    )
                }
            }
        }
        return SyncDecision(alerts, trim(nextCards), trim(nextPayments))
    }

    private fun trim(values: Set<Long>): Set<Long> {
        if (values.size <= MAX_SEEN) return values
        return values.toList().takeLast(MAX_SEEN).toCollection(LinkedHashSet())
    }

    fun parseCards(res: JSONObject): List<CardSnapshot> {
        val out = ArrayList<CardSnapshot>()
        val arr = res.optJSONArray("cards") ?: return out
        for (i in 0 until arr.length()) {
            val item = arr.optJSONObject(i) ?: continue
            val id = item.optLong("id", 0L)
            if (id <= 0L) continue
            out.add(
                CardSnapshot(
                    id = id,
                    orderId = item.optLong("order_id", 0L),
                    status = item.optString("status", ""),
                    title = item.optString("title", "")
                )
            )
        }
        return out
    }

    fun parseOrders(res: JSONObject): List<OrderSnapshot> {
        val out = ArrayList<OrderSnapshot>()
        val arr = res.optJSONArray("orders") ?: return out
        for (i in 0 until arr.length()) {
            val item = arr.optJSONObject(i) ?: continue
            val id = item.optLong("id", 0L)
            if (id <= 0L) continue
            out.add(
                OrderSnapshot(
                    id = id,
                    status = item.optString("status", ""),
                    target = item.optString("target", "")
                )
            )
        }
        return out
    }
}

/* ---------- 本机通知：统一通知渠道、深链与“同意购买 / 暂不”操作按钮 ---------- */

internal object LocalNotifier {
    const val PREFS = "wingwatch"
    const val CHANNEL_ID = "wingwatch_alerts"
    const val ACTION_CARD_CONFIRM = "com.wingwatch.app.action.CARD_CONFIRM"
    const val ACTION_CARD_REJECT = "com.wingwatch.app.action.CARD_REJECT"
    const val EXTRA_ORDER_ID = "ww_order_id"
    const val EXTRA_CARD_ID = "ww_card_id"
    const val EXTRA_NOTIFICATION_ID = "ww_notification_id"
    private val counter = AtomicInteger(1000)

    fun canNotify(context: Context): Boolean {
        val manager =
            context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return false
        if (!manager.areNotificationsEnabled()) return false
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) !=
                PackageManager.PERMISSION_GRANTED
            ) {
                return false
            }
        }
        return true
    }

    fun ensureChannel(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager =
            context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
        if (manager.getNotificationChannel(CHANNEL_ID) != null) return
        val channel = NotificationChannel(
            CHANNEL_ID, "望航提醒", NotificationManager.IMPORTANCE_HIGH
        )
        channel.description = "决策卡、待付款变化与出行提醒"
        channel.enableVibration(true)
        manager.createNotificationChannel(channel)
    }

    fun notificationIdForCard(cardId: Long): Int =
        (700_000_000L + (cardId % 1_000_000L)).toInt()

    fun notificationIdForPayment(orderId: Long): Int =
        (710_000_000L + (orderId % 1_000_000L)).toInt()

    private fun safeText(value: String, limit: Int): String {
        val text = value.trim()
        return if (text.length > limit) text.substring(0, limit) else text
    }

    private fun contentIntent(
        context: Context,
        orderId: Long?,
        cardId: Long?,
        requestCode: Int
    ): PendingIntent {
        val intent = Intent(context, MainActivity::class.java)
        intent.flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        if (orderId != null && orderId > 0L) intent.putExtra(EXTRA_ORDER_ID, orderId)
        if (cardId != null && cardId > 0L) intent.putExtra(EXTRA_CARD_ID, cardId)
        return PendingIntent.getActivity(
            context, requestCode, intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
    }

    private fun actionIntent(
        context: Context,
        action: String,
        orderId: Long,
        cardId: Long,
        notificationId: Int,
        requestCode: Int
    ): PendingIntent {
        val intent = Intent(context, NotificationActionReceiver::class.java).apply {
            this.action = action
            setPackage(context.packageName)
            putExtra(EXTRA_ORDER_ID, orderId)
            putExtra(EXTRA_CARD_ID, cardId)
            putExtra(EXTRA_NOTIFICATION_ID, notificationId)
        }
        return PendingIntent.getBroadcast(
            context, requestCode, intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
    }

    private fun baseBuilder(context: Context): Notification.Builder {
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(context, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(context).setPriority(Notification.PRIORITY_HIGH)
                .setDefaults(Notification.DEFAULT_ALL)
        }
        return builder
            .setSmallIcon(R.drawable.ic_stat_notify)
            .setAutoCancel(true)
            .setShowWhen(true)
    }

    private fun post(context: Context, id: Int, notification: Notification) {
        val manager =
            context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
        manager.notify(id, notification)
    }

    fun showCard(context: Context, title: String, body: String, orderId: Long, cardId: Long) {
        if (cardId <= 0L || !canNotify(context)) return
        ensureChannel(context)
        val id = notificationIdForCard(cardId)
        val builder = baseBuilder(context)
            .setContentTitle(safeText(title, 80).ifEmpty { "望航" })
            .setContentText(safeText(body, 500))
            .setStyle(Notification.BigTextStyle().bigText(safeText(body, 500)))
            .setContentIntent(contentIntent(context, orderId, cardId, id))
        val icon = Icon.createWithResource(context, R.drawable.ic_stat_notify)
        builder.addAction(
            Notification.Action.Builder(
                icon,
                "同意购买",
                actionIntent(context, ACTION_CARD_CONFIRM, orderId, cardId, id, id + 1)
            ).build()
        )
        builder.addAction(
            Notification.Action.Builder(
                icon,
                "暂不",
                actionIntent(context, ACTION_CARD_REJECT, orderId, cardId, id, id + 2)
            ).build()
        )
        post(context, id, builder.build())
    }

    fun showPayment(context: Context, title: String, body: String, orderId: Long) {
        if (orderId <= 0L || !canNotify(context)) return
        ensureChannel(context)
        val id = notificationIdForPayment(orderId)
        val builder = baseBuilder(context)
            .setContentTitle(safeText(title, 80).ifEmpty { "望航" })
            .setContentText(safeText(body, 500))
            .setStyle(Notification.BigTextStyle().bigText(safeText(body, 500)))
            .setContentIntent(contentIntent(context, orderId, null, id))
        val icon = Icon.createWithResource(context, R.drawable.ic_stat_notify)
        builder.addAction(
            Notification.Action.Builder(
                icon,
                "打开去付款",
                contentIntent(context, orderId, null, id + 3)
            ).build()
        )
        post(context, id, builder.build())
    }

    fun showSimple(
        context: Context,
        title: String,
        body: String,
        orderId: Long? = null,
        cardId: Long? = null
    ) {
        if (!canNotify(context)) return
        ensureChannel(context)
        val id = 800_000_000 + (counter.incrementAndGet() % 100_000)
        val builder = baseBuilder(context)
            .setContentTitle(safeText(title, 80).ifEmpty { "望航" })
            .setContentText(safeText(body, 500))
            .setStyle(Notification.BigTextStyle().bigText(safeText(body, 500)))
            .setContentIntent(contentIntent(context, orderId, cardId, id))
        post(context, id, builder.build())
    }

    fun cancel(context: Context, id: Int) {
        if (id == 0) return
        val manager =
            context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
        manager.cancel(id)
    }
}

/* ---------- 后台周期同步（AlarmManager 非精确重复，约 15 分钟一次；受系统 Doze 影响可能延后） ---------- */

internal object BackgroundSync {
    const val ACTION_SYNC = "com.wingwatch.app.action.BACKGROUND_SYNC"
    const val SYNC_INTERVAL_MS = 15 * 60 * 1000L
    const val KEY_LAST_SYNC_AT = "bg_last_sync_at"
    const val KEY_LAST_SYNC_RESULT = "bg_last_sync_result"
    private const val ALARM_REQUEST_CODE = 4201
    private const val KEY_SEEN_CARDS_PREFIX = "bg_seen_cards_"
    private const val KEY_SEEN_PAYMENTS_PREFIX = "bg_seen_payments_"
    private const val KEY_BASELINE_PREFIX = "bg_baseline_"

    private fun prefs(context: Context) =
        context.getSharedPreferences(LocalNotifier.PREFS, Context.MODE_PRIVATE)

    private fun seenSet(context: Context, key: String): Set<Long> =
        prefs(context).getStringSet(key, emptySet())
            ?.mapNotNull { it.toLongOrNull() }
            ?.toSet()
            ?: emptySet()

    private fun saveSet(context: Context, key: String, values: Set<Long>) {
        val trimmed = if (values.size > BackgroundSyncLogic.MAX_SEEN) {
            values.toList().takeLast(BackgroundSyncLogic.MAX_SEEN).toSet()
        } else {
            values
        }
        prefs(context).edit().putStringSet(key, trimmed.map { it.toString() }.toSet()).apply()
    }

    fun schedule(context: Context) {
        val prefs = prefs(context)
        if (prefs.getString("server_url", "").isNullOrBlank()) return
        val manager = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
        val intent = Intent(context, SyncReceiver::class.java).setAction(ACTION_SYNC)
        val pending = PendingIntent.getBroadcast(
            context, ALARM_REQUEST_CODE, intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val triggerAt = SystemClock.elapsedRealtime() + SYNC_INTERVAL_MS
        try {
            manager.setInexactRepeating(
                AlarmManager.ELAPSED_REALTIME_WAKEUP, triggerAt, SYNC_INTERVAL_MS, pending
            )
        } catch (_: Exception) {
            // 系统省电/厂商限制导致定时失败时不影响前台轮询
        }
    }

    fun lastSyncText(context: Context): String {
        val prefs = prefs(context)
        val at = prefs.getLong(KEY_LAST_SYNC_AT, 0L)
        val result = prefs.getString(KEY_LAST_SYNC_RESULT, "") ?: ""
        if (at <= 0L) return "尚未后台同步"
        val time = java.text.SimpleDateFormat("MM-dd HH:mm", java.util.Locale.CHINA)
            .format(java.util.Date(at))
        return when (result) {
            "ok" -> "最近后台同步 $time"
            else -> "最近后台同步失败 $time"
        }
    }

    fun runSync(context: Context): Boolean {
        val prefs = prefs(context)
        val serverUrl = prefs.getString("server_url", "")?.trim().orEmpty()
        val userId = prefs.getString("user_id", "")?.trim().orEmpty()
        val userSecret = prefs.getString("user_secret", "")?.trim().orEmpty()
        if (serverUrl.isEmpty() || userId.isEmpty() || userSecret.isEmpty()) return false
        val api = ApiClient(context)
        api.baseUrl = serverUrl
        if (!api.hasCreds) return false
        return try {
            val cardsRes = api.listCards(allowReregister = false)
            val ordersRes = api.listOrders(allowReregister = false)
            val cards = BackgroundSyncLogic.parseCards(cardsRes)
            val orders = BackgroundSyncLogic.parseOrders(ordersRes)
            val cardKey = KEY_SEEN_CARDS_PREFIX + userId
            val payKey = KEY_SEEN_PAYMENTS_PREFIX + userId
            val baselineKey = KEY_BASELINE_PREFIX + userId
            val baseline = !prefs.getBoolean(baselineKey, false)
            val decision = BackgroundSyncLogic.plan(
                cards = cards,
                orders = orders,
                seenCards = seenSet(context, cardKey),
                seenPayments = seenSet(context, payKey),
                baseline = baseline
            )
            prefs.edit()
                .putBoolean(baselineKey, true)
                .putLong(KEY_LAST_SYNC_AT, System.currentTimeMillis())
                .putString(KEY_LAST_SYNC_RESULT, "ok")
                .apply()
            saveSet(context, cardKey, decision.seenCards)
            saveSet(context, payKey, decision.seenPayments)
            decision.alerts.forEach { alert ->
                if (alert.kind == "card") {
                    LocalNotifier.showCard(
                        context, alert.title, alert.body, alert.orderId, alert.cardId
                    )
                } else {
                    LocalNotifier.showPayment(context, alert.title, alert.body, alert.orderId)
                }
            }
            true
        } catch (e: Exception) {
            prefs.edit()
                .putLong(KEY_LAST_SYNC_AT, System.currentTimeMillis())
                .putString(KEY_LAST_SYNC_RESULT, e.message ?: "sync_failed")
                .apply()
            false
        }
    }

    /* 前台与后台共用已见集合，避免同一张卡被重复通知 */
    fun markSeenBaseline(
        context: Context,
        userId: String,
        cardIds: Collection<Long>,
        paymentOrderIds: Collection<Long>
    ) {
        if (userId.isBlank()) return
        val cardKey = KEY_SEEN_CARDS_PREFIX + userId
        val payKey = KEY_SEEN_PAYMENTS_PREFIX + userId
        saveSet(context, cardKey, seenSet(context, cardKey) + cardIds)
        saveSet(context, payKey, seenSet(context, payKey) + paymentOrderIds)
        prefs(context).edit().putBoolean(KEY_BASELINE_PREFIX + userId, true).apply()
    }

    fun claimCard(context: Context, userId: String, cardId: Long): Boolean {
        if (userId.isBlank() || cardId <= 0L) return false
        val key = KEY_SEEN_CARDS_PREFIX + userId
        val current = seenSet(context, key)
        if (cardId in current) return false
        saveSet(context, key, current + cardId)
        return true
    }

    fun claimPayment(context: Context, userId: String, orderId: Long): Boolean {
        if (userId.isBlank() || orderId <= 0L) return false
        val key = KEY_SEEN_PAYMENTS_PREFIX + userId
        val current = seenSet(context, key)
        if (orderId in current) return false
        saveSet(context, key, current + orderId)
        return true
    }
}

/* ---------- 广播接收器：后台同步 / 开机恢复 / 通知快捷操作 ---------- */

class SyncReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        val pending = goAsync()
        Thread {
            try {
                BackgroundSync.runSync(context.applicationContext)
            } finally {
                pending.finish()
            }
        }.start()
    }
}

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        BackgroundSync.schedule(context.applicationContext)
    }
}

class NotificationActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        val action = intent?.action ?: return
        val cardId = intent.getLongExtra(LocalNotifier.EXTRA_CARD_ID, 0L)
        val orderId = intent.getLongExtra(LocalNotifier.EXTRA_ORDER_ID, 0L)
        val notificationId = intent.getIntExtra(LocalNotifier.EXTRA_NOTIFICATION_ID, 0)
        if (cardId <= 0L) return
        val pending = goAsync()
        Thread {
            val appContext = context.applicationContext
            val prefs = appContext.getSharedPreferences(LocalNotifier.PREFS, Context.MODE_PRIVATE)
            val serverUrl = prefs.getString("server_url", "")?.trim().orEmpty()
            val api = ApiClient(appContext)
            api.baseUrl = serverUrl
            try {
                LocalNotifier.cancel(appContext, notificationId)
                if (serverUrl.isEmpty() || !api.hasCreds) {
                    LocalNotifier.showSimple(
                        appContext, "望航 · 操作未完成", "请先打开望航完成连接后再重试", orderId = orderId
                    )
                    return@Thread
                }
                when (action) {
                    LocalNotifier.ACTION_CARD_CONFIRM -> {
                        api.confirmCard(cardId, allowReregister = false)
                        LocalNotifier.showSimple(
                            appContext,
                            "望航 · 已同意购买",
                            "已锁定意向价，请打开望航前往飞猪官方页面付款（AI 不代付）",
                            orderId = orderId
                        )
                    }
                    LocalNotifier.ACTION_CARD_REJECT -> {
                        api.rejectCard(cardId, allowReregister = false)
                        LocalNotifier.showSimple(
                            appContext,
                            "望航 · 已忽略",
                            "已忽略本次提醒，继续按预算盯守",
                            orderId = orderId
                        )
                    }
                }
            } catch (e: Exception) {
                LocalNotifier.showSimple(
                    appContext,
                    "望航 · 操作未完成",
                    e.message ?: "网络不可用，请打开望航重试",
                    orderId = orderId,
                    cardId = cardId
                )
            } finally {
                pending.finish()
            }
        }.start()
    }
}
