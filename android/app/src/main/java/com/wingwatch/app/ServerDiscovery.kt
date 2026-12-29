package com.wingwatch.app

import android.content.Context
import android.net.ConnectivityManager
import java.net.HttpURLConnection
import java.net.URI
import java.net.Inet4Address
import java.net.InetAddress
import java.net.NetworkInterface
import java.net.URL
import java.util.Collections
import java.util.Locale
import java.util.concurrent.ExecutorCompletionService
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.HostnameVerifier
import org.json.JSONObject

/**
 * 望航 WingWatch 服务连接地址解析（服务器部署优先，局域网仅作本机演示模拟）：
 * 1. 优先复用用户填写 / 上次连接成功的服务器地址（公网 HTTPS 域名或局域网演示地址）；
 * 2. 其次使用构建时注入的默认服务器地址（BuildConfig.DEFAULT_SERVER_URL）；
 * 3. 演示模式兜底：检查本机 / Android 模拟器宿主地址（adb reverse、10.0.2.2）；
 * 4. 演示模式兜底：扫描手机当前所在局域网（同网段 HTTP/HTTPS 8000 端口）模拟服务器运行；
 * 5. 所有候选地址均通过 /health 的 service=wingwatch 确认是望航后端，发现结果持久化。
 */
class ServerDiscovery(context: Context) {
    data class Outcome(
        val baseUrl: String?,
        val detail: String,
        val scanned: Int,
        val elapsedMs: Long
    )

    private val appContext = context.applicationContext

    fun discover(
        savedUrl: String?,
        defaultServerUrl: String? = "",
        onProgress: (String) -> Unit,
        isCancelled: () -> Boolean
    ): Outcome {
        val startedAt = System.currentTimeMillis()
        var scanned = 0

        if (!savedUrl.isNullOrBlank() && !isCancelled()) {
            onProgress("正在连接服务器 $savedUrl…")
            scanned += 1
            if (probe(savedUrl, 4000, 4000)) {
                return Outcome(savedUrl, "已连接服务器 $savedUrl", scanned, System.currentTimeMillis() - startedAt)
            }
        }

        val defaultUrl = defaultServerUrl?.trim()?.trimEnd('/').orEmpty()
        if (defaultUrl.isNotEmpty() && defaultUrl != savedUrl?.trim()?.trimEnd('/') && !isCancelled()) {
            onProgress("正在连接默认服务器 $defaultUrl…")
            scanned += 1
            if (probe(defaultUrl, 5000, 5000)) {
                return Outcome(defaultUrl, "已连接默认服务器 $defaultUrl", scanned, System.currentTimeMillis() - startedAt)
            }
        }

        // 以下为本机 / 模拟器 / 局域网演示兜底：仅用于本地演示时模拟服务器运行。
        // 本机 / 模拟器场景：10.0.2.2 是 Android 模拟器访问电脑宿主机的固定地址；
        // 127.0.0.1 适配 adb reverse tcp:8000 tcp:8000；10.0.3.2 适配 Genymotion。
        val localHosts = listOf("127.0.0.1", "10.0.2.2", "10.0.3.2")
        val localCandidates = localHosts.flatMap { host ->
            listOf("http://$host:8000", "https://$host:8000")
        }
        if (!isCancelled()) {
            onProgress("正在识别本机 / 模拟器演示服务…")
            val found = scan(localCandidates, 900, 9, isCancelled)
            scanned += localCandidates.size
            if (found != null) {
                return Outcome(found, "已连接本机 / 模拟器演示服务 $found", scanned, System.currentTimeMillis() - startedAt)
            }
        }

        val subnets = collectSubnets()
        val hostIps = LinkedHashSet<String>()
        for (subnet in subnets) {
            hostIps.addAll(subnet.hosts(excludeIp = subnet.localIp))
            subnet.gateways.forEach { hostIps.add(it) }
        }
        // 常见网关地址兜底（即使 LinkProperties 未返回默认路由）
        for (subnet in subnets) {
            val first = subnet.firstHost()
            if (first != null && first != subnet.localIp) hostIps.add(first)
        }

        if (hostIps.isNotEmpty() && !isCancelled()) {
            val labels = subnets.map { it.cidrLabel() }.distinct().joinToString("、")
            val total = hostIps.size
            val httpTargets = hostIps.map { "http://$it:8000" }
            onProgress("正在扫描局域网演示服务 $labels（HTTP，$total 个地址）…")
            val httpFound = scan(httpTargets, 650, 48, isCancelled, onEach = { scanned += 1 })
            if (httpFound != null) {
                return Outcome(httpFound, "已连接局域网演示服务（模拟服务器运行）$httpFound", scanned, System.currentTimeMillis() - startedAt)
            }
            if (!isCancelled()) {
                val httpsTargets = hostIps.map { "https://$it:8000" }
                onProgress("正在扫描局域网演示服务 $labels（HTTPS，$total 个地址）…")
                val httpsFound = scan(httpsTargets, 1000, 32, isCancelled, onEach = { scanned += 1 })
                if (httpsFound != null) {
                    return Outcome(httpsFound, "已连接局域网演示服务（HTTPS，模拟服务器运行）$httpsFound", scanned, System.currentTimeMillis() - startedAt)
                }
            }
        }

        val detail = buildString {
            append("没有连接到望航服务器")
            if (scanned > 0) append("（已探测 $scanned 个地址）")
            append("。\n\n请确认：\n")
            append("• 已在服务器上部署并启动望航后端\n")
            append("• 下方填写的服务器地址正确且手机可访问（正式环境请用 HTTPS 域名）\n")
            append("• 若使用本机 / 局域网演示（模拟服务器运行）：电脑已运行「启动服务.ps1」、手机与电脑连接同一 Wi-Fi、电脑防火墙允许 8000 端口\n\n")
            append("请在下方填写服务器地址并点「保存并连接」；应用也会自动重试。")
        }
        return Outcome(null, detail, scanned, System.currentTimeMillis() - startedAt)
    }

    /** 手动连接前校验服务器地址（/health 返回 service=wingwatch）。 */
    fun check(baseUrl: String): Boolean = probe(baseUrl.trimEnd('/'), 4000, 4000)

    private fun probe(baseUrl: String, connectTimeoutMs: Int, readTimeoutMs: Int): Boolean {
        val target = "${baseUrl.trimEnd('/')}/health"
        if (!isAllowedProbeUrl(target)) return false
        var conn: HttpURLConnection? = null
        return try {
            val url = URL(target)
            conn = url.openConnection() as HttpURLConnection
            if (conn is HttpsURLConnection && ApiClient.isPrivateHost(url.host)) {
                conn.sslSocketFactory = ApiClient.trustAllSocketFactory()
                conn.hostnameVerifier = HostnameVerifier { _, _ -> true }
            }
            conn.connectTimeout = connectTimeoutMs
            conn.readTimeout = readTimeoutMs
            conn.useCaches = false
            conn.requestMethod = "GET"
            conn.setRequestProperty("Accept", "application/json")
            if (conn.responseCode != 200) return false
            val body = conn.inputStream.use { input ->
                val out = java.io.ByteArrayOutputStream()
                val buf = ByteArray(1024)
                var total = 0
                while (total < 8192) {
                    val n = input.read(buf)
                    if (n <= 0) break
                    out.write(buf, 0, n)
                    total += n
                }
                out.toString("UTF-8")
            }
            val json = JSONObject(body)
            json.optString("status") == "ok" && json.optString("service") == "wingwatch"
        } catch (_: Exception) {
            false
        } finally {
            conn?.disconnect()
        }
    }

    private fun scan(
        targets: List<String>,
        timeoutMs: Int,
        threads: Int,
        isCancelled: () -> Boolean,
        onEach: (() -> Unit)? = null
    ): String? {
        if (targets.isEmpty()) return null
        val poolSize = minOf(threads, targets.size).coerceAtLeast(1)
        val pool = Executors.newFixedThreadPool(poolSize) { runnable ->
            Thread(runnable, "ww-discovery").apply { isDaemon = true }
        }
        val completion = ExecutorCompletionService<String>(pool)
        val futures = ArrayList<Future<String>>()
        return try {
            for (target in targets) {
                if (isCancelled()) break
                futures.add(completion.submit(java.util.concurrent.Callable<String> {
                    if (isCancelled()) return@Callable ""
                    val ok = probe(target, timeoutMs, timeoutMs)
                    onEach?.invoke()
                    if (ok) target else ""
                }))
            }
            // 同一批次的探测会并行执行，整体等待时间需覆盖所有批次，避免网段后半段地址来不及扫描。
            // 以已取回结果的 Future 数量作为结束条件，避免最后一个成功结果在队列中尚未被取出就提前退出。
            val batches = (targets.size + poolSize - 1) / poolSize
            val deadline = System.currentTimeMillis() + batches.toLong() * timeoutMs + 1200L
            var result: String? = null
            var received = 0
            while (!isCancelled() && received < futures.size && System.currentTimeMillis() < deadline) {
                val future = completion.poll(120, TimeUnit.MILLISECONDS) ?: continue
                received += 1
                try {
                    val value = future.get()
                    if (value.isNotEmpty()) {
                        result = value
                        break
                    }
                } catch (_: Exception) {
                    // 忽略单个地址探测异常
                }
            }
            result
        } finally {
            for (f in futures) f.cancel(true)
            pool.shutdownNow()
            try {
                pool.awaitTermination(300, TimeUnit.MILLISECONDS)
            } catch (_: InterruptedException) {
                Thread.currentThread().interrupt()
            }
        }
    }

    private data class Subnet(val localIp: String, val prefix: Int, val gateways: List<String>) {
        private fun ipInt(ip: String): Long =
            ip.split(".").fold(0L) { acc, part -> (acc shl 8) or ((part.toLongOrNull() ?: 0L) and 0xFF) }

        private fun intIp(value: Long): String =
            "${(value shr 24) and 0xFF}.${(value shr 16) and 0xFF}.${(value shr 8) and 0xFF}.${value and 0xFF}"

        private fun scanPrefix(): Int = maxOf(prefix, 24)

        private fun network(): Long {
            val p = scanPrefix()
            val mask = if (p == 0) 0L else (0xFFFFFFFFL shl (32 - p)) and 0xFFFFFFFFL
            return ipInt(localIp) and mask
        }

        fun cidrLabel(): String {
            val net = intIp(network())
            return "$net/${scanPrefix()}"
        }

        fun firstHost(): String? {
            val p = scanPrefix()
            if (p >= 31) return null
            val base = network()
            val host = base + 1
            val broadcast = base or (0xFFFFFFFFL ushr p)
            return if (host < broadcast) intIp(host) else null
        }

        fun hosts(excludeIp: String): List<String> {
            val p = scanPrefix()
            if (p >= 31) return emptyList()
            val base = network()
            val broadcast = base or (0xFFFFFFFFL ushr p)
            val result = ArrayList<String>()
            var value = base + 1
            while (value < broadcast) {
                val text = intIp(value)
                if (text != excludeIp) result.add(text)
                value += 1
            }
            return result
        }
    }

    private fun collectSubnets(): List<Subnet> {
        val found = LinkedHashMap<String, Subnet>()
        val gateways = LinkedHashSet<String>()
        try {
            val cm = appContext.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
            val network = cm?.activeNetwork
            if (cm != null && network != null) {
                val capabilities = cm.getNetworkCapabilities(network)
                val link = cm.getLinkProperties(network)
                if (capabilities != null && capabilities.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_INTERNET)) {
                    link?.routes?.forEach { route ->
                        if (route.isDefaultRoute && route.gateway is Inet4Address) {
                            route.gateway?.hostAddress?.let { gateways.add(it) }
                        }
                    }
                }
                val localAddresses = ArrayList<Pair<String, Int>>()
                link?.linkAddresses?.forEach { addr ->
                    val inet = addr.address
                    if (inet is Inet4Address && !inet.isLoopbackAddress && !inet.isLinkLocalAddress) {
                        inet.hostAddress?.let { localAddresses.add(it to addr.prefixLength) }
                    }
                }
                for ((ip, prefix) in localAddresses) {
                    if (isPrivateIpv4(ip)) {
                        found[ip] = Subnet(ip, prefix, gateways.toList())
                    }
                }
            }
        } catch (_: Exception) {
            // 忽略 ConnectivityManager 异常，继续用 NetworkInterface 枚举
        }
        try {
            val interfaces = Collections.list(NetworkInterface.getNetworkInterfaces())
            for (nif in interfaces) {
                if (!nif.isUp || nif.isLoopback) continue
                val ifAddrs = nif.interfaceAddresses
                for (ia in ifAddrs) {
                    val inet = ia.address
                    if (inet !is Inet4Address) continue
                    if (inet.isLoopbackAddress || inet.isLinkLocalAddress) continue
                    val ip = inet.hostAddress ?: continue
                    if (!isPrivateIpv4(ip)) continue
                    val prefix = ia.networkPrefixLength.toInt().let { if (it <= 0) 24 else it }
                    val existing = found[ip]
                    if (existing == null) {
                        found[ip] = Subnet(ip, prefix, gateways.toList())
                    }
                }
            }
        } catch (_: Exception) {
            // 无网络接口时返回已收集结果
        }
        return found.values.toList()
    }

    private fun isPrivateIpv4(ip: String): Boolean {
        val parts = ip.split(".")
        if (parts.size != 4) return false
        val octets = parts.map { it.toIntOrNull() ?: return false }
        if (octets.any { it !in 0..255 }) return false
        val first = octets[0]
        val second = octets[1]
        if (first == 10) return true
        if (first == 192 && second == 168) return true
        if (first == 172 && second in 16..31) return true
        return false
    }

    companion object {
        /** 规范化用户输入的服务器地址：无协议时公网域名默认 https，本机/私网地址默认 http。 */
        fun normalizeServerUrl(raw: String): String {
            val trimmed = raw.trim()
            if (trimmed.isEmpty()) return ""
            // 仅填写协议（如 http://、https://、http:）时不能把协议本身误当主机名
            if (Regex("^[a-zA-Z][a-zA-Z0-9+.-]*:/*$").matches(trimmed)) {
                throw IllegalArgumentException("服务器地址格式不正确")
            }
            val text = trimmed.trimEnd('/')
            val withScheme = if (text.contains("://")) text else {
                val hostPart = text.substringBefore("/").substringBefore(":").lowercase(Locale.ROOT)
                val scheme = if (isPrivateOrLocalHost(hostPart)) "http" else "https"
                "$scheme://$text"
            }
            val uri = try {
                URI(withScheme)
            } catch (_: Exception) {
                throw IllegalArgumentException("服务器地址格式不正确")
            }
            if (uri.userInfo != null) throw IllegalArgumentException("服务器地址不能包含用户名或密码")
            val scheme = uri.scheme?.lowercase(Locale.ROOT).orEmpty()
            if (scheme != "http" && scheme != "https") {
                throw IllegalArgumentException("服务器地址需以 https:// 或 http:// 开头")
            }
            val host = uri.host
            if (host.isNullOrBlank()) throw IllegalArgumentException("服务器地址格式不正确")
            // 公网服务器必须使用 HTTPS；明文 HTTP 仅允许本机/局域网演示地址
            if (scheme == "http" && !isPrivateOrLocalHost(host)) {
                throw IllegalArgumentException("公网服务器必须使用 HTTPS（http:// 仅用于本机/局域网演示）")
            }
            val hostText = if (host.contains(":") && !host.startsWith("[")) "[$host]" else host
            val port = if (uri.port != -1) ":${uri.port}" else ""
            val path = (uri.path ?: "").trimEnd('/')
            return "$scheme://$hostText$port$path"
        }

        internal fun isPrivateOrLocalHost(host: String): Boolean {
            val h = host.lowercase(Locale.ROOT).removePrefix("[").removeSuffix("]")
            if (h == "localhost" || h == "127.0.0.1" || h == "::1") return true
            if (h.startsWith("fc") || h.startsWith("fd") || h.startsWith("fe80:")) return true
            val parts = h.split(".")
            if (parts.size != 4) return false
            val octets = parts.map { it.toIntOrNull() ?: return false }
            if (octets.any { it !in 0..255 }) return false
            return octets[0] == 10 ||
                (octets[0] == 192 && octets[1] == 168) ||
                (octets[0] == 172 && octets[1] in 16..31)
        }

        /** 探测地址校验：仅允许 https，或指向本机/私网地址的 http（本地局域网演示）。 */
        internal fun isAllowedProbeUrl(rawUrl: String): Boolean {
            val url = try {
                URL(rawUrl)
            } catch (_: Exception) {
                return false
            }
            val scheme = url.protocol.lowercase(Locale.ROOT)
            if (scheme != "http" && scheme != "https") return false
            if (url.host.isNullOrBlank()) return false
            if (scheme == "http" && !ApiClient.isPrivateHost(url.host)) return false
            return true
        }
    }
}
