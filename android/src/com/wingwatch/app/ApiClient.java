package com.wingwatch.app;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.security.cert.X509Certificate;
import java.util.Locale;

import javax.net.ssl.HostnameVerifier;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSession;
import javax.net.ssl.SSLSocketFactory;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/**
 * 望航纯原生 Android 客户端网络层：
 * - 匿名身份（user_id + user_secret）保存在本机 SharedPreferences；
 * - 统一 JSON 请求、错误解析与 401 自动重新注册重试；
 * - 仅对私有网段 HTTPS 自签名证书放行（与局域网 -Https 开发模式一致）。
 */
public class ApiClient {
    public static class ApiException extends Exception {
        public final int status;

        public ApiException(int status, String message) {
            super(message);
            this.status = status;
        }
    }

    private final SharedPreferences prefs;
    private String baseUrl = "";

    public ApiClient(Context context) {
        this.prefs = context.getSharedPreferences("wingwatch", Context.MODE_PRIVATE);
    }

    public void setBaseUrl(String baseUrl) {
        this.baseUrl = baseUrl == null ? "" : baseUrl;
    }

    public String getBaseUrl() {
        return baseUrl;
    }

    public String getUserId() {
        return prefs.getString("user_id", "");
    }

    public String getUserSecret() {
        return prefs.getString("user_secret", "");
    }

    public boolean hasCreds() {
        return !getUserId().isEmpty() && !getUserSecret().isEmpty();
    }

    public void clearCreds() {
        prefs.edit().remove("user_id").remove("user_secret").apply();
    }

    public void register() throws Exception {
        JSONObject res = request("POST", "/api/users/register", null, false, true);
        String userId = res.optString("user_id", "");
        String secret = res.optString("user_secret", "");
        if (userId.isEmpty() || secret.isEmpty()) {
            throw new ApiException(500, "注册匿名身份失败：响应缺少凭证");
        }
        prefs.edit().putString("user_id", userId).putString("user_secret", secret).apply();
    }

    public void ensureUser() throws Exception {
        if (!hasCreds()) {
            register();
        }
    }

    public boolean health() {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) openConnection(baseUrl + "/health", 3000, 3000);
            conn.setRequestMethod("GET");
            conn.setRequestProperty("Accept", "application/json");
            return conn.getResponseCode() == 200;
        } catch (Exception e) {
            return false;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    public JSONObject listOrders() throws Exception {
        return request("GET", "/api/orders?user_id=" + enc(getUserId()), null, true, false);
    }

    public JSONObject listCards() throws Exception {
        return request("GET", "/api/cards?user_id=" + enc(getUserId()), null, true, false);
    }

    public JSONObject parseOrder(String text) throws Exception {
        JSONObject body = new JSONObject();
        body.put("text", text);
        return request("POST", "/api/orders/parse", body, true, false);
    }

    public JSONObject createOrder(JSONObject spec) throws Exception {
        JSONObject body = new JSONObject(spec.toString());
        body.put("user_id", getUserId());
        return request("POST", "/api/orders", body, true, false);
    }

    public JSONObject activateOrder(long orderId) throws Exception {
        return request("POST", "/api/orders/" + orderId + "/activate", new JSONObject(), true, false);
    }

    public JSONObject cancelOrder(long orderId) throws Exception {
        return request("POST", "/api/orders/" + orderId + "/cancel", new JSONObject(), true, false);
    }

    public JSONObject refreshOrder(long orderId) throws Exception {
        return request("POST", "/api/orders/" + orderId + "/refresh", new JSONObject(), true, false);
    }

    public JSONObject confirmCard(long cardId) throws Exception {
        return request("POST", "/api/cards/" + cardId + "/confirm", new JSONObject(), true, false);
    }

    public JSONObject rejectCard(long cardId) throws Exception {
        return request("POST", "/api/cards/" + cardId + "/reject", new JSONObject(), true, false);
    }

    public JSONObject confirmPayment(long orderId, String orderNo, Integer paidAmount) throws Exception {
        JSONObject body = new JSONObject();
        if (orderNo != null && !orderNo.trim().isEmpty()) {
            body.put("order_no", orderNo.trim());
        }
        if (paidAmount != null) {
            body.put("paid_amount", paidAmount);
        }
        return request("POST", "/api/orders/" + orderId + "/payment/confirm", body, true, false);
    }

    public JSONObject abandonPayment(long orderId) throws Exception {
        return request("POST", "/api/orders/" + orderId + "/payment/abandon", new JSONObject(), true, false);
    }

    public JSONObject getReceipts(long orderId) throws Exception {
        return request("GET", "/api/orders/" + orderId + "/receipts", null, true, false);
    }

    public JSONObject exportData() throws Exception {
        return request("GET", "/api/me/export", null, true, false);
    }

    public JSONObject deleteData() throws Exception {
        return request("DELETE", "/api/me/data?confirm=true", null, true, false);
    }

    private JSONObject request(
            String method,
            String path,
            JSONObject body,
            boolean auth,
            boolean retried
    ) throws Exception {
        if (auth && !hasCreds()) {
            ensureUser();
        }
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) openConnection(baseUrl + path, 8000, 15000);
            conn.setRequestMethod(method);
            conn.setRequestProperty("Accept", "application/json");
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            if (auth) {
                conn.setRequestProperty("X-User-Id", getUserId());
                conn.setRequestProperty("X-User-Secret", getUserSecret());
            }
            if (body != null) {
                byte[] data = body.toString().getBytes(StandardCharsets.UTF_8);
                conn.setDoOutput(true);
                conn.setFixedLengthStreamingMode(data.length);
                try (OutputStream out = conn.getOutputStream()) {
                    out.write(data);
                }
            }
            int status = conn.getResponseCode();
            InputStream stream = status >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String text = readAll(stream);
            JSONObject json = null;
            if (text != null && !text.trim().isEmpty()) {
                try {
                    json = new JSONObject(text);
                } catch (Exception ignored) {
                    json = null;
                }
            }
            if (status == 401 && auth && !retried) {
                clearCreds();
                register();
                return request(method, path, body, true, true);
            }
            if (status < 200 || status >= 300) {
                String detail = json != null ? json.optString("detail", "") : "";
                if (detail.isEmpty()) detail = text == null ? "" : text.trim();
                if (detail.isEmpty()) detail = "HTTP " + status;
                throw new ApiException(status, detail);
            }
            return json == null ? new JSONObject() : json;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private HttpURLConnection openConnection(String urlString, int connectTimeout, int readTimeout)
            throws Exception {
        URL url = new URL(urlString);
        HttpURLConnection conn = (HttpURLConnection) url.openConnection();
        if (conn instanceof HttpsURLConnection && isPrivateHost(url.getHost())) {
            HttpsURLConnection https = (HttpsURLConnection) conn;
            https.setSSLSocketFactory(trustAllSocketFactory());
            https.setHostnameVerifier(new HostnameVerifier() {
                @Override
                public boolean verify(String hostname, SSLSession session) {
                    return true;
                }
            });
        }
        conn.setConnectTimeout(connectTimeout);
        conn.setReadTimeout(readTimeout);
        conn.setUseCaches(false);
        return conn;
    }

    private static SSLSocketFactory trustAllSocketFactory() throws Exception {
        TrustManager[] trustAll = new TrustManager[]{
                new X509TrustManager() {
                    @Override
                    public void checkClientTrusted(X509Certificate[] chain, String authType) {
                    }

                    @Override
                    public void checkServerTrusted(X509Certificate[] chain, String authType) {
                    }

                    @Override
                    public X509Certificate[] getAcceptedIssuers() {
                        return new X509Certificate[0];
                    }
                }
        };
        SSLContext context = SSLContext.getInstance("TLS");
        context.init(null, trustAll, new SecureRandom());
        return context.getSocketFactory();
    }

    private static boolean isPrivateHost(String host) {
        if (host == null) return false;
        String h = host.toLowerCase(Locale.ROOT);
        if (h.startsWith("[") && h.endsWith("]")) {
            h = h.substring(1, h.length() - 1);
        }
        if ("localhost".equals(h) || "127.0.0.1".equals(h) || "::1".equals(h)) return true;
        if (h.startsWith("10.") || h.startsWith("192.168.") || h.startsWith("169.254.")) return true;
        if (h.startsWith("172.")) {
            String[] parts = h.split("\\.");
            if (parts.length >= 2) {
                try {
                    int second = Integer.parseInt(parts[1]);
                    return second >= 16 && second <= 31;
                } catch (NumberFormatException ignored) {
                    return false;
                }
            }
        }
        return h.startsWith("fc") || h.startsWith("fd") || h.startsWith("fe80:");
    }

    private static String readAll(InputStream stream) throws Exception {
        if (stream == null) return "";
        try (InputStream in = stream; ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[4096];
            int n;
            while ((n = in.read(buffer)) != -1) {
                out.write(buffer, 0, n);
            }
            return out.toString("UTF-8");
        }
    }

    private static String enc(String value) throws Exception {
        return URLEncoder.encode(value == null ? "" : value, "UTF-8");
    }
}
