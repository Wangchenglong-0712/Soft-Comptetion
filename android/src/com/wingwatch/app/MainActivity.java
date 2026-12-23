package com.wingwatch.app;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.ActivityNotFoundException;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Message;
import android.provider.MediaStore;
import android.util.Base64;
import android.view.Menu;
import android.view.MenuItem;
import android.view.View;
import android.view.inputmethod.InputMethodManager;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.SslErrorHandler;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebChromeClient.FileChooserParams;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * 望航 WingWatch Android WebView 壳：
 * - 首次启动填写（并记住）后端地址，之后直接进入手机用户端 /u；
 * - 同源页面在 WebView 内打开，飞猪等外部链接交给系统浏览器；
 * - 支持文件选择（截图帮填/付款截图核验）、麦克风权限、系统浏览器打开；
 * - 通过 WingWatchAndroid JS 桥接保存导出的 JSON 审计包 / .ics 日历到系统下载目录。
 */
public class MainActivity extends Activity {
    private static final String PREFS = "wingwatch";
    private static final String KEY_SERVER_URL = "server_url";
    private static final String KEY_NOTIFY_ASKED = "notify_permission_asked";
    private static final int REQ_FILE_CHOOSER = 1001;
    private static final int REQ_AUDIO_PERMISSION = 1002;
    private static final int REQ_NOTIFY_PERMISSION = 1003;
    private static final String UA_TAG = " WingWatchAndroid/1.0";
    private static final String NOTIFY_CHANNEL_ID = "wingwatch_alerts";
    private static final AtomicInteger NOTIFY_ID = new AtomicInteger(1000);

    private WebView webView;
    private ProgressBar progressBar;
    private View offlinePanel;
    private TextView offlineDetail;
    private View setupPanel;
    private EditText serverInput;

    private SharedPreferences prefs;
    private String serverUrl = "";
    private ValueCallback<Uri[]> filePathCallback;
    private PermissionRequest pendingPermissionRequest;
    private int loadGeneration = 0;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        serverUrl = prefs.getString(KEY_SERVER_URL, "");

        webView = findViewById(R.id.webview);
        progressBar = findViewById(R.id.progress);
        offlinePanel = findViewById(R.id.offlinePanel);
        offlineDetail = findViewById(R.id.offlineDetail);
        setupPanel = findViewById(R.id.setupPanel);
        serverInput = findViewById(R.id.serverInput);

        findViewById(R.id.saveButton).setOnClickListener(v -> onSaveServer());
        findViewById(R.id.retryButton).setOnClickListener(v -> {
            if (!serverUrl.isEmpty()) loadServer(serverUrl);
        });
        findViewById(R.id.offlineSettingsButton).setOnClickListener(v -> showSetup());
        serverInput.setOnEditorActionListener((v, actionId, event) -> {
            onSaveServer();
            return true;
        });

        ensureNotificationChannel();
        configureWebView();

        if (serverUrl.isEmpty()) {
            showSetup();
        } else {
            loadServer(serverUrl);
        }
    }

    private void configureWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSupportMultipleWindows(false);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        settings.setUserAgentString(settings.getUserAgentString() + UA_TAG);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, false);

        webView.setBackgroundColor(Color.parseColor("#F4F5F7"));
        webView.addJavascriptInterface(new AndroidBridge(), "WingWatchAndroid");

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return handleNavigation(request.getUrl());
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                return handleNavigation(Uri.parse(url));
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                offlinePanel.setVisibility(View.GONE);
                progressBar.setVisibility(View.VISIBLE);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                progressBar.setVisibility(View.GONE);
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    showOffline(String.valueOf(error.getDescription()));
                }
            }

            @Override
            public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse errorResponse) {
                if (request.isForMainFrame() && errorResponse.getStatusCode() >= 500) {
                    showOffline("后端服务返回 HTTP " + errorResponse.getStatusCode());
                }
            }

            @Override
            public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
                String host = Uri.parse(error.getUrl()).getHost();
                if (!isPrivateHost(host)) {
                    handler.cancel();
                    Toast.makeText(MainActivity.this, "HTTPS 证书不受信任，已阻止访问", Toast.LENGTH_LONG).show();
                    return;
                }
                new AlertDialog.Builder(MainActivity.this)
                        .setTitle("HTTPS 证书不受信任")
                        .setMessage("当前服务器使用自签名/不受信任证书（" + host + "）。\n仅当你确认这是自己电脑上的望航服务时继续访问。")
                        .setPositiveButton("继续访问", (dialog, which) -> handler.proceed())
                        .setNegativeButton("取消", (dialog, which) -> handler.cancel())
                        .setOnCancelListener(dialog -> handler.cancel())
                        .show();
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progressBar.setProgress(newProgress);
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (filePathCallback != null) {
                    filePathCallback.onReceiveValue(null);
                }
                filePathCallback = callback;
                try {
                    Intent intent = params.createIntent();
                    if (intent == null) {
                        intent = new Intent(Intent.ACTION_GET_CONTENT);
                        intent.setType("image/*");
                        intent.addCategory(Intent.CATEGORY_OPENABLE);
                    }
                    if (params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE) {
                        intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                    }
                    startActivityForResult(Intent.createChooser(intent, "选择文件"), REQ_FILE_CHOOSER);
                } catch (Exception e) {
                    filePathCallback = null;
                    callback.onReceiveValue(null);
                    Toast.makeText(MainActivity.this, "无法打开文件选择器", Toast.LENGTH_SHORT).show();
                }
                return true;
            }

            @Override
            public void onPermissionRequest(PermissionRequest request) {
                boolean wantsAudio = false;
                for (String resource : request.getResources()) {
                    if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(resource)) {
                        wantsAudio = true;
                        break;
                    }
                }
                if (!wantsAudio) {
                    request.deny();
                    return;
                }
                if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                    request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                } else {
                    pendingPermissionRequest = request;
                    requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_AUDIO_PERMISSION);
                }
            }

            @Override
            public boolean onCreateWindow(WebView view, boolean isDialog, boolean isUserGesture, Message resultMsg) {
                // 不使用 WebView 弹窗；外部链接由 shouldOverrideUrlLoading 交给系统浏览器。
                return false;
            }
        });

        webView.setDownloadListener((url, userAgent, contentDisposition, mimetype, contentLength) -> {
            if (url != null && (url.startsWith("http://") || url.startsWith("https://"))) {
                openExternal(Uri.parse(url), "无法下载该文件");
            }
        });
    }

    private boolean handleNavigation(Uri uri) {
        if (uri == null) return false;
        String scheme = uri.getScheme();
        if (scheme == null) return false;
        String lower = scheme.toLowerCase(Locale.ROOT);
        if ("http".equals(lower) || "https".equals(lower)) {
            if (isSameOrigin(uri, Uri.parse(serverUrl))) return false;
            openExternal(uri, "无法打开外部链接");
            return true;
        }
        if ("about".equals(lower) || "javascript".equals(lower) || "data".equals(lower) || "blob".equals(lower)) {
            return false;
        }
        openExternal(uri, "无法打开该链接");
        return true;
    }

    private void openExternal(Uri uri, String errorMessage) {
        try {
            Intent intent = new Intent(Intent.ACTION_VIEW, uri);
            startActivity(intent);
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, errorMessage, Toast.LENGTH_SHORT).show();
        } catch (Exception e) {
            Toast.makeText(this, errorMessage, Toast.LENGTH_SHORT).show();
        }
    }

    private boolean isSameOrigin(Uri target, Uri base) {
        if (target == null || base == null) return false;
        String targetScheme = target.getScheme() == null ? "" : target.getScheme().toLowerCase(Locale.ROOT);
        String baseScheme = base.getScheme() == null ? "" : base.getScheme().toLowerCase(Locale.ROOT);
        if (!targetScheme.equals(baseScheme)) return false;
        String targetHost = target.getHost() == null ? "" : target.getHost().toLowerCase(Locale.ROOT);
        String baseHost = base.getHost() == null ? "" : base.getHost().toLowerCase(Locale.ROOT);
        if (targetHost.isEmpty() || !targetHost.equals(baseHost)) return false;
        return effectivePort(target) == effectivePort(base);
    }

    private int effectivePort(Uri uri) {
        int port = uri.getPort();
        if (port != -1) return port;
        String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
        if ("https".equals(scheme)) return 443;
        if ("http".equals(scheme)) return 80;
        return -1;
    }

    private boolean isPrivateHost(String host) {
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

    private void showOffline(String detail) {
        progressBar.setVisibility(View.GONE);
        String extra = detail == null || detail.isEmpty() ? "" : "\n原因：" + detail;
        offlineDetail.setText("后端服务不可用\n无法连接到 " + serverUrl + extra
                + "\n\n请确认电脑上的望航后端服务已开启（运行 启动服务.ps1），且手机与电脑处于同一 Wi-Fi，然后点击重试。");
        offlinePanel.setVisibility(View.VISIBLE);
        webView.setVisibility(View.INVISIBLE);
    }

    private void showSetup() {
        loadGeneration++;
        setupPanel.setVisibility(View.VISIBLE);
        webView.setVisibility(View.INVISIBLE);
        offlinePanel.setVisibility(View.GONE);
        progressBar.setVisibility(View.GONE);
        serverInput.setText(serverUrl);
        serverInput.setSelection(serverInput.getText().length());
        serverInput.requestFocus();
        setupPanel.postDelayed(() -> {
            InputMethodManager imm = (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
            if (imm != null) {
                imm.showSoftInput(serverInput, InputMethodManager.SHOW_IMPLICIT);
            }
        }, 200);
    }

    private void hideKeyboard() {
        InputMethodManager imm = (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
        if (imm != null) {
            imm.hideSoftInputFromWindow(serverInput.getWindowToken(), 0);
        }
    }

    private void onSaveServer() {
        String normalized = normalizeServerUrl(serverInput.getText().toString());
        if (normalized == null) {
            serverInput.setError("请输入有效地址，例如 http://192.168.1.100:8000/u");
            return;
        }
        serverInput.setError(null);
        hideKeyboard();
        serverUrl = normalized;
        prefs.edit().putString(KEY_SERVER_URL, serverUrl).apply();
        setupPanel.setVisibility(View.GONE);
        loadServer(serverUrl);
    }

    static String normalizeServerUrl(String input) {
        if (input == null) return null;
        String raw = input.trim();
        if (raw.isEmpty()) return null;
        if (!raw.contains("://")) {
            raw = "http://" + raw;
        }
        Uri uri = Uri.parse(raw);
        String scheme = uri.getScheme();
        if (scheme == null) return null;
        scheme = scheme.toLowerCase(Locale.ROOT);
        if (!"http".equals(scheme) && !"https".equals(scheme)) return null;
        String host = uri.getHost();
        if (host == null || host.trim().isEmpty()) return null;
        String path = uri.getPath();
        Uri.Builder builder = uri.buildUpon().scheme(scheme);
        if (path == null || path.isEmpty() || "/".equals(path)) {
            builder.path("/u");
        }
        return builder.build().toString();
    }

    private boolean probeBackend(String url) {
        HttpURLConnection connection = null;
        try {
            URL target = new URL(url);
            connection = (HttpURLConnection) target.openConnection();
            connection.setConnectTimeout(3000);
            connection.setReadTimeout(3000);
            connection.setRequestMethod("GET");
            connection.setInstanceFollowRedirects(true);
            connection.setRequestProperty("Connection", "close");
            int code = connection.getResponseCode();
            return code > 0 && code < 500;
        } catch (Exception e) {
            return false;
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    private void loadServer(final String url) {
        final int generation = ++loadGeneration;
        setupPanel.setVisibility(View.GONE);
        offlinePanel.setVisibility(View.GONE);
        progressBar.setProgress(0);
        progressBar.setVisibility(View.VISIBLE);
        webView.setVisibility(View.VISIBLE);
        Uri uri = Uri.parse(url);
        if ("http".equalsIgnoreCase(uri.getScheme())) {
            // 先探测后端是否可用，服务未开启时直接给出「服务不可用」提示（HTTPS 自签名交给 WebView 证书确认流程）
            new Thread(() -> {
                final boolean available = probeBackend(url);
                runOnUiThread(() -> {
                    if (generation != loadGeneration || isFinishing() || isDestroyed()) return;
                    if (available) {
                        webView.loadUrl(url);
                    } else {
                        showOffline("后端服务未开启或无法连接");
                    }
                });
            }).start();
        } else {
            webView.loadUrl(url);
        }
    }

    @Override
    public boolean onCreateOptionsMenu(Menu menu) {
        menu.add(0, 1, 0, "刷新");
        menu.add(0, 2, 1, "更改服务器地址");
        menu.add(0, 3, 2, "在浏览器中打开");
        return true;
    }

    @Override
    public boolean onOptionsItemSelected(MenuItem item) {
        switch (item.getItemId()) {
            case 1:
                if (setupPanel.getVisibility() == View.VISIBLE) {
                    onSaveServer();
                } else if (webView.getUrl() != null) {
                    offlinePanel.setVisibility(View.GONE);
                    webView.setVisibility(View.VISIBLE);
                    webView.reload();
                } else if (!serverUrl.isEmpty()) {
                    loadServer(serverUrl);
                }
                return true;
            case 2:
                showSetup();
                return true;
            case 3:
                String current = webView.getUrl() != null && !webView.getUrl().isEmpty()
                        ? webView.getUrl() : serverUrl;
                if (!current.isEmpty()) {
                    openExternal(Uri.parse(current), "无法打开系统浏览器");
                }
                return true;
            default:
                return super.onOptionsItemSelected(item);
        }
    }

    @Override
    public void onBackPressed() {
        if (setupPanel.getVisibility() == View.VISIBLE) {
            if (!serverUrl.isEmpty()) {
                setupPanel.setVisibility(View.GONE);
                offlinePanel.setVisibility(View.GONE);
                webView.setVisibility(View.VISIBLE);
                if (webView.getUrl() == null) {
                    loadServer(serverUrl);
                }
            } else {
                super.onBackPressed();
            }
            return;
        }
        if (offlinePanel.getVisibility() == View.VISIBLE && webView.canGoBack()) {
            offlinePanel.setVisibility(View.GONE);
            webView.setVisibility(View.VISIBLE);
            webView.goBack();
            return;
        }
        if (webView.canGoBack()) {
            webView.goBack();
            return;
        }
        super.onBackPressed();
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQ_FILE_CHOOSER) {
            if (filePathCallback == null) return;
            Uri[] results = null;
            if (resultCode == RESULT_OK && data != null) {
                if (data.getClipData() != null) {
                    int count = data.getClipData().getItemCount();
                    List<Uri> uris = new ArrayList<>();
                    for (int i = 0; i < count; i++) {
                        Uri uri = data.getClipData().getItemAt(i).getUri();
                        if (uri != null) uris.add(uri);
                    }
                    if (!uris.isEmpty()) {
                        results = uris.toArray(new Uri[0]);
                    }
                } else if (data.getData() != null) {
                    results = new Uri[]{data.getData()};
                }
            }
            filePathCallback.onReceiveValue(results);
            filePathCallback = null;
            return;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        if (requestCode == REQ_AUDIO_PERMISSION) {
            if (pendingPermissionRequest != null) {
                boolean granted = grantResults.length > 0
                        && grantResults[0] == PackageManager.PERMISSION_GRANTED;
                if (granted) {
                    pendingPermissionRequest.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                } else {
                    pendingPermissionRequest.deny();
                }
                pendingPermissionRequest = null;
            }
            return;
        }
        if (requestCode == REQ_NOTIFY_PERMISSION) {
            deliverNotificationPermission(currentNotificationPermission());
            return;
        }
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
    }

    @Override
    protected void onDestroy() {
        if (filePathCallback != null) {
            filePathCallback.onReceiveValue(null);
            filePathCallback = null;
        }
        if (webView != null) {
            webView.removeJavascriptInterface("WingWatchAndroid");
            webView.destroy();
        }
        super.onDestroy();
    }

    private static String sanitizeFileName(String name) {
        String safe = name == null ? "" : name.trim();
        int slash = Math.max(safe.lastIndexOf('/'), safe.lastIndexOf('\\'));
        if (slash >= 0) {
            safe = safe.substring(slash + 1);
        }
        safe = safe.replace("..", "")
                .replace(":", "_")
                .replace("*", "_")
                .replace("?", "_")
                .replace("\"", "_")
                .replace("<", "_")
                .replace(">", "_")
                .replace("|", "_");
        if (safe.isEmpty()) {
            safe = "wingwatch-download";
        }
        if (safe.length() > 120) {
            safe = safe.substring(safe.length() - 120);
        }
        return safe;
    }

    private void ensureNotificationChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null || manager.getNotificationChannel(NOTIFY_CHANNEL_ID) != null) return;
        NotificationChannel channel = new NotificationChannel(
                NOTIFY_CHANNEL_ID, "望航提醒", NotificationManager.IMPORTANCE_HIGH);
        channel.setDescription("决策卡、待付款变化与出行提醒");
        channel.enableVibration(true);
        manager.createNotificationChannel(channel);
    }

    private boolean notificationsEnabled() {
        NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        return manager != null && manager.areNotificationsEnabled();
    }

    private String currentNotificationPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                    != PackageManager.PERMISSION_GRANTED) {
                return prefs.getBoolean(KEY_NOTIFY_ASKED, false) ? "denied" : "default";
            }
        }
        return notificationsEnabled() ? "granted" : "denied";
    }

    private void deliverNotificationPermission(final String status) {
        runOnUiThread(() -> {
            if (webView == null || isFinishing() || isDestroyed()) return;
            String js = "window.__wingwatchNativeNotifyPermission && window.__wingwatchNativeNotifyPermission("
                    + JSONObject.quote(status) + ");";
            webView.evaluateJavascript(js, null);
        });
    }

    private void showSystemNotification(String title, String body) {
        if (!"granted".equals(currentNotificationPermission())) return;
        NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null) return;
        ensureNotificationChannel();

        String safeTitle = title == null ? "" : title.trim();
        if (safeTitle.isEmpty()) safeTitle = "望航";
        if (safeTitle.length() > 80) safeTitle = safeTitle.substring(0, 80);
        String safeBody = body == null ? "" : body.trim();
        if (safeBody.length() > 500) safeBody = safeBody.substring(0, 500);

        Intent intent = new Intent(this, MainActivity.class);
        intent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent pendingIntent = PendingIntent.getActivity(
                this, 0, intent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            builder = new Notification.Builder(this, NOTIFY_CHANNEL_ID);
        } else {
            builder = new Notification.Builder(this);
            builder.setPriority(Notification.PRIORITY_HIGH);
            builder.setDefaults(Notification.DEFAULT_ALL);
        }
        builder.setSmallIcon(R.drawable.ic_stat_notify)
                .setContentTitle(safeTitle)
                .setContentText(safeBody)
                .setStyle(new Notification.BigTextStyle().bigText(safeBody))
                .setAutoCancel(true)
                .setShowWhen(true)
                .setContentIntent(pendingIntent);
        manager.notify(NOTIFY_ID.incrementAndGet(), builder.build());
    }

    public class AndroidBridge {
        @JavascriptInterface
        public String getNotificationPermission() {
            return currentNotificationPermission();
        }

        @JavascriptInterface
        public void requestNotificationPermission() {
            runOnUiThread(() -> {
                if (isFinishing() || isDestroyed()) return;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                        && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                        != PackageManager.PERMISSION_GRANTED) {
                    prefs.edit().putBoolean(KEY_NOTIFY_ASKED, true).apply();
                    requestPermissions(
                            new String[]{Manifest.permission.POST_NOTIFICATIONS},
                            REQ_NOTIFY_PERMISSION);
                } else {
                    deliverNotificationPermission(currentNotificationPermission());
                }
            });
        }

        @JavascriptInterface
        public void notify(final String title, final String body) {
            runOnUiThread(() -> showSystemNotification(title, body));
        }

        @JavascriptInterface
        public void saveBase64(final String fileName, final String mimeType, final String base64) {
            new Thread(() -> {
                String safeName = sanitizeFileName(fileName);
                String safeMime = mimeType == null || mimeType.trim().isEmpty()
                        ? "application/octet-stream" : mimeType.trim();
                try {
                    byte[] bytes = Base64.decode(base64 == null ? "" : base64, Base64.DEFAULT);
                    String location;
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                        ContentValues values = new ContentValues();
                        values.put(MediaStore.Downloads.DISPLAY_NAME, safeName);
                        values.put(MediaStore.Downloads.MIME_TYPE, safeMime);
                        values.put(MediaStore.Downloads.RELATIVE_PATH,
                                Environment.DIRECTORY_DOWNLOADS + "/WingWatch");
                        values.put(MediaStore.Downloads.IS_PENDING, 1);
                        Uri uri = getContentResolver().insert(
                                MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                        if (uri == null) {
                            throw new IllegalStateException("无法创建下载文件");
                        }
                        try (OutputStream out = getContentResolver().openOutputStream(uri)) {
                            if (out == null) {
                                throw new IllegalStateException("无法写入下载文件");
                            }
                            out.write(bytes);
                        }
                        ContentValues done = new ContentValues();
                        done.put(MediaStore.Downloads.IS_PENDING, 0);
                        getContentResolver().update(uri, done, null, null);
                        location = "下载/WingWatch/" + safeName;
                    } else {
                        File baseDir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
                        if (baseDir == null) {
                            throw new IllegalStateException("外部存储不可用");
                        }
                        File dir = new File(baseDir, "WingWatch");
                        if (!dir.exists() && !dir.mkdirs()) {
                            throw new IllegalStateException("无法创建下载目录");
                        }
                        File outFile = new File(dir, safeName);
                        try (FileOutputStream out = new FileOutputStream(outFile)) {
                            out.write(bytes);
                        }
                        location = outFile.getAbsolutePath();
                    }
                    final String message = "已保存：" + location;
                    runOnUiThread(() -> Toast.makeText(MainActivity.this, message, Toast.LENGTH_LONG).show());
                } catch (Exception e) {
                    final String detail = e.getMessage() == null ? "未知错误" : e.getMessage();
                    runOnUiThread(() -> Toast.makeText(MainActivity.this,
                            "保存文件失败：" + detail, Toast.LENGTH_LONG).show());
                }
            }).start();
        }
    }
}
