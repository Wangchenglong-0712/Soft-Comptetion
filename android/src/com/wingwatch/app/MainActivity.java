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
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;
import android.provider.Settings;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.HashSet;
import java.util.Iterator;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * 望航 WingWatch 纯原生 Android 客户端：
 * - 不使用 WebView，全部界面由 Android 原生控件构建；
 * - 首次填写并记住后端地址，匿名身份保存在本机；
 * - 原生实现委托列表/新建（一句话解析预览）/立即查价/取消/回执、
 *   决策卡确认/拒绝、待付款回填/放弃、我的数据导出/删除；
 * - 轮询后端刷新数据，新决策卡/待付款通过原生 NotificationManager 弹系统通知。
 */
public class MainActivity extends Activity {
    private static final String PREFS = "wingwatch";
    private static final String KEY_SERVER_URL = "server_url";
    private static final String KEY_NOTIFY_ASKED = "notify_permission_asked";
    private static final int REQ_NOTIFY_PERMISSION = 1003;
    private static final String NOTIFY_CHANNEL_ID = "wingwatch_alerts";
    private static final AtomicInteger NOTIFY_ID = new AtomicInteger(1000);
    private static final long POLL_INTERVAL_MS = 15000L;

    private SharedPreferences prefs;
    private ApiClient api;
    private ExecutorService executor;
    private Handler mainHandler;

    private LinearLayout mainPanel;
    private LinearLayout loadingPanel;
    private LinearLayout offlinePanel;
    private ScrollView setupPanel;
    private TextView offlineDetail;
    private TextView setupStatus;
    private TextView statusText;
    private TextView notifyBannerText;
    private LinearLayout notifyBanner;
    private Button notifyBannerButton;
    private EditText serverInput;
    private ScrollView ordersScroll;
    private ScrollView cardsScroll;
    private ScrollView mineScroll;
    private LinearLayout ordersList;
    private LinearLayout cardsList;
    private LinearLayout mineList;
    private Button tabOrders;
    private Button tabCards;
    private Button tabMine;

    private String serverUrl = "";
    private boolean polling = false;
    private boolean destroyed = false;
    private int currentTab = 0;
    private JSONArray ordersData = new JSONArray();
    private JSONArray cardsData = new JSONArray();
    private final Set<Long> seenCardIds = new HashSet<>();
    private final Set<Long> seenPaymentOrderIds = new HashSet<>();

    private final Runnable pollRunnable = new Runnable() {
        @Override
        public void run() {
            if (destroyed) return;
            if (mainPanel.getVisibility() == View.VISIBLE && !serverUrl.isEmpty() && !polling) {
                refreshData(true);
            }
            mainHandler.postDelayed(this, POLL_INTERVAL_MS);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        api = new ApiClient(this);
        executor = Executors.newSingleThreadExecutor();
        mainHandler = new Handler(Looper.getMainLooper());

        bindViews();
        bindListeners();
        ensureNotificationChannel();

        serverUrl = prefs.getString(KEY_SERVER_URL, "");
        api.setBaseUrl(serverUrl);
        if (serverUrl.isEmpty()) {
            showSetup();
        } else {
            connectAndLoad();
        }
    }

    private void bindViews() {
        mainPanel = findViewById(R.id.mainPanel);
        loadingPanel = findViewById(R.id.loadingPanel);
        offlinePanel = findViewById(R.id.offlinePanel);
        setupPanel = findViewById(R.id.setupPanel);
        offlineDetail = findViewById(R.id.offlineDetail);
        setupStatus = findViewById(R.id.setupStatus);
        statusText = findViewById(R.id.statusText);
        notifyBanner = findViewById(R.id.notifyBanner);
        notifyBannerText = findViewById(R.id.notifyBannerText);
        notifyBannerButton = findViewById(R.id.notifyBannerButton);
        serverInput = findViewById(R.id.serverInput);
        ordersScroll = findViewById(R.id.ordersScroll);
        cardsScroll = findViewById(R.id.cardsScroll);
        mineScroll = findViewById(R.id.mineScroll);
        ordersList = findViewById(R.id.ordersList);
        cardsList = findViewById(R.id.cardsList);
        mineList = findViewById(R.id.mineList);
        tabOrders = findViewById(R.id.tabOrders);
        tabCards = findViewById(R.id.tabCards);
        tabMine = findViewById(R.id.tabMine);
    }

    private void bindListeners() {
        findViewById(R.id.saveButton).setOnClickListener(v -> onSaveServer());
        findViewById(R.id.retryButton).setOnClickListener(v -> {
            if (!serverUrl.isEmpty()) connectAndLoad();
            else showSetup();
        });
        findViewById(R.id.offlineSettingsButton).setOnClickListener(v -> showSetup());
        findViewById(R.id.refreshButton).setOnClickListener(v -> {
            if (serverUrl.isEmpty()) showSetup();
            else refreshData(false);
        });
        findViewById(R.id.settingsButton).setOnClickListener(v -> showSetup());
        tabOrders.setOnClickListener(v -> switchTab(0));
        tabCards.setOnClickListener(v -> switchTab(1));
        tabMine.setOnClickListener(v -> switchTab(2));
        notifyBannerButton.setOnClickListener(v -> {
            if ("denied".equals(currentNotificationPermission())) {
                openNotificationSettings();
            } else {
                requestNotificationPermission();
            }
        });
        serverInput.setOnEditorActionListener((v, actionId, event) -> {
            onSaveServer();
            return true;
        });
    }

    /* ---------- 服务器地址与连接 ---------- */

    static String normalizeBaseUrl(String input) {
        if (input == null) return null;
        String raw = input.trim();
        if (raw.isEmpty()) return null;
        if (!raw.contains("://")) raw = "http://" + raw;
        Uri uri = Uri.parse(raw);
        String scheme = uri.getScheme();
        if (scheme == null) return null;
        scheme = scheme.toLowerCase(Locale.ROOT);
        if (!"http".equals(scheme) && !"https".equals(scheme)) return null;
        String host = uri.getHost();
        if (host == null || host.trim().isEmpty()) return null;
        StringBuilder sb = new StringBuilder();
        sb.append(scheme).append("://").append(host);
        if (uri.getPort() != -1) sb.append(":").append(uri.getPort());
        return sb.toString();
    }

    private void onSaveServer() {
        String base = normalizeBaseUrl(serverInput.getText().toString());
        if (base == null) {
            serverInput.setError("请输入有效地址，例如 http://192.168.1.100:8000");
            setupStatus.setText("地址格式不正确：请输入 http://IP:端口 或 https://域名");
            return;
        }
        serverInput.setError(null);
        hideKeyboard();
        serverUrl = base;
        prefs.edit().putString(KEY_SERVER_URL, serverUrl).apply();
        api.setBaseUrl(serverUrl);
        connectAndLoad();
    }

    private void connectAndLoad() {
        showLoading();
        final String target = serverUrl;
        executor.execute(() -> {
            boolean ok = api.health();
            if (!ok) {
                runOnUiThread(() -> {
                    if (destroyed) return;
                    showOffline("后端服务未开启或无法连接");
                });
                return;
            }
            try {
                api.ensureUser();
                JSONObject ordersRes = api.listOrders();
                JSONObject cardsRes = api.listCards();
                runOnUiThread(() -> {
                    if (destroyed) return;
                    seenCardIds.clear();
                    seenPaymentOrderIds.clear();
                    applyData(ordersRes, cardsRes, true);
                    showMain();
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (destroyed) return;
                    showOffline(messageOf(e));
                });
            }
        });
    }

    private void refreshData(boolean silent) {
        if (polling || serverUrl.isEmpty()) return;
        polling = true;
        if (!silent) statusText.setText("正在刷新…");
        executor.execute(() -> {
            try {
                api.ensureUser();
                JSONObject ordersRes = api.listOrders();
                JSONObject cardsRes = api.listCards();
                runOnUiThread(() -> {
                    polling = false;
                    if (destroyed) return;
                    applyData(ordersRes, cardsRes, false);
                    if (!silent) showToast("已刷新");
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    polling = false;
                    if (destroyed) return;
                    String msg = messageOf(e);
                    statusText.setText("服务不可用：" + msg);
                    if (!silent) showToast(msg);
                });
            }
        });
    }

    private void applyData(JSONObject ordersRes, JSONObject cardsRes, boolean initial) {
        JSONArray orders = ordersRes.optJSONArray("orders");
        JSONArray cards = cardsRes.optJSONArray("cards");
        ordersData = orders == null ? new JSONArray() : orders;
        cardsData = cards == null ? new JSONArray() : cards;
        renderOrders();
        renderCards();
        renderMine();
        updateStatus();
        detectNewNotifications(initial);
    }

    private void updateStatus() {
        int pendingCards = 0;
        for (int i = 0; i < cardsData.length(); i++) {
            JSONObject card = cardsData.optJSONObject(i);
            if (card != null && "pending".equals(card.optString("status"))) pendingCards++;
        }
        statusText.setText("在线 · 委托 " + ordersData.length() + " · 决策卡 " + cardsData.length()
                + (pendingCards > 0 ? "（待处理 " + pendingCards + "）" : ""));
    }

    private void detectNewNotifications(boolean initial) {
        if (initial) {
            for (int i = 0; i < cardsData.length(); i++) {
                JSONObject card = cardsData.optJSONObject(i);
                if (card != null) seenCardIds.add(card.optLong("id"));
            }
            for (int i = 0; i < ordersData.length(); i++) {
                JSONObject order = ordersData.optJSONObject(i);
                if (order != null && "awaiting_payment".equals(order.optString("status"))) {
                    seenPaymentOrderIds.add(order.optLong("id"));
                }
            }
            return;
        }
        for (int i = 0; i < cardsData.length(); i++) {
            JSONObject card = cardsData.optJSONObject(i);
            if (card == null) continue;
            long id = card.optLong("id");
            if (seenCardIds.contains(id)) continue;
            seenCardIds.add(id);
            if ("pending".equals(card.optString("status"))) {
                showSystemNotification("望航 · 蹲到了", card.optString("title", "有新的决策卡"));
            }
        }
        for (int i = 0; i < ordersData.length(); i++) {
            JSONObject order = ordersData.optJSONObject(i);
            if (order == null) continue;
            long id = order.optLong("id");
            if ("awaiting_payment".equals(order.optString("status"))) {
                if (!seenPaymentOrderIds.contains(id)) {
                    seenPaymentOrderIds.add(id);
                    showSystemNotification("望航 · 待付款提醒",
                            order.optString("target", "") + " 已锁定意向价，请到官方页面付款");
                }
            }
        }
    }

    /* ---------- 页面切换 ---------- */

    private void showLoading() {
        mainPanel.setVisibility(View.GONE);
        offlinePanel.setVisibility(View.GONE);
        setupPanel.setVisibility(View.GONE);
        loadingPanel.setVisibility(View.VISIBLE);
    }

    private void showOffline(String detail) {
        mainPanel.setVisibility(View.GONE);
        loadingPanel.setVisibility(View.GONE);
        setupPanel.setVisibility(View.GONE);
        offlinePanel.setVisibility(View.VISIBLE);
        String extra = detail == null || detail.isEmpty() ? "" : "\n原因：" + detail;
        offlineDetail.setText("后端服务不可用\n无法连接到 " + serverUrl + extra
                + "\n\n请确认电脑上的望航后端服务已开启（运行 启动服务.ps1），且手机与电脑处于同一 Wi-Fi，然后点击重试。");
    }

    private void showSetup() {
        mainPanel.setVisibility(View.GONE);
        loadingPanel.setVisibility(View.GONE);
        offlinePanel.setVisibility(View.GONE);
        setupPanel.setVisibility(View.VISIBLE);
        serverInput.setText(serverUrl);
        serverInput.setSelection(serverInput.getText().length());
        setupStatus.setText("提示：本应用为纯原生 Android 客户端，不内置后端；盯票、定时巡检与 AI 服务运行在你的电脑后端。");
        serverInput.requestFocus();
        setupPanel.postDelayed(() -> {
            InputMethodManager imm = (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
            if (imm != null) imm.showSoftInput(serverInput, InputMethodManager.SHOW_IMPLICIT);
        }, 200);
    }

    private void showMain() {
        loadingPanel.setVisibility(View.GONE);
        offlinePanel.setVisibility(View.GONE);
        setupPanel.setVisibility(View.GONE);
        mainPanel.setVisibility(View.VISIBLE);
        updateNotifyBanner();
        switchTab(currentTab);
        startPolling();
    }

    private void switchTab(int tab) {
        currentTab = tab;
        ordersScroll.setVisibility(tab == 0 ? View.VISIBLE : View.GONE);
        cardsScroll.setVisibility(tab == 1 ? View.VISIBLE : View.GONE);
        mineScroll.setVisibility(tab == 2 ? View.VISIBLE : View.GONE);
        styleTab(tabOrders, tab == 0);
        styleTab(tabCards, tab == 1);
        styleTab(tabMine, tab == 2);
        if (tab == 2) renderMine();
    }

    private void styleTab(Button button, boolean selected) {
        button.setTextColor(selected ? Color.parseColor("#2F6DF6") : Color.parseColor("#475569"));
        button.setTypeface(selected ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);
    }

    private void startPolling() {
        mainHandler.removeCallbacks(pollRunnable);
        mainHandler.postDelayed(pollRunnable, POLL_INTERVAL_MS);
    }

    private void hideKeyboard() {
        InputMethodManager imm = (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
        if (imm != null) imm.hideSoftInputFromWindow(serverInput.getWindowToken(), 0);
    }

    /* ---------- 委托列表 ---------- */

    private void renderOrders() {
        ordersList.removeAllViews();
        Button create = makeFullButton("＋ 新建真实机票委托", "#2F6DF6", v -> showCreateOrderDialog());
        ordersList.addView(create);
        if (ordersData.length() == 0) {
            ordersList.addView(makeEmptyText("还没有委托，点上方按钮用一句话创建，例如「明天福州飞成都的机票，预算800，两张」。"));
            return;
        }
        for (int i = 0; i < ordersData.length(); i++) {
            JSONObject order = ordersData.optJSONObject(i);
            if (order != null) ordersList.addView(buildOrderCard(order));
        }
    }

    private View buildOrderCard(JSONObject order) {
        final long id = order.optLong("id");
        String target = order.optString("target", "");
        String status = order.optString("status", "");
        LinearLayout card = makeCard();

        addText(card, "#" + id + " " + target, 16, "#0F172A", true, 0);
        addText(card, "状态：" + orderStatusLabel(status), 13, statusColor(status), true, 4);

        StringBuilder meta = new StringBuilder();
        if (!order.isNull("budget_max")) {
            meta.append("预算 ¥").append(order.optInt("budget_max")).append("/张");
        } else {
            meta.append("预算不限");
        }
        meta.append(" · 数量 ").append(order.optInt("quantity", 1));
        String valid = order.optString("valid_until_local", "");
        if (!valid.isEmpty()) meta.append(" · 有效期至 ").append(valid);
        addText(card, meta.toString(), 13, "#475569", false, 4);

        String cond = formatConditions(order.optJSONObject("conditions"));
        if (!cond.isEmpty()) addText(card, cond, 12, "#64748B", false, 4);

        JSONObject payment = order.optJSONObject("payment");
        if ("awaiting_payment".equals(status) && payment != null) {
            String payText = "待付款 ¥" + payment.optInt("total")
                    + " · 截止 " + payment.optString("deadline_local", "");
            addText(card, payText, 13, "#B45309", true, 6);
            LinearLayout row1 = makeButtonRow();
            addRowButton(row1, "去官方付款", "#2F6DF6", v -> openUrl(payment.optString("url", "")));
            addRowButton(row1, "我已付款", "#16A34A", v -> showPaymentDialog(order, payment));
            card.addView(row1);
            LinearLayout row2 = makeButtonRow();
            addRowButton(row2, "没付，继续盯", "#64748B", v -> abandonPayment(id));
            addRowButton(row2, "回执", "#475569", v -> showReceipts(id));
            card.addView(row2);
        } else {
            LinearLayout row = makeButtonRow();
            if ("watching".equals(status) || "draft".equals(status) || "triggered".equals(status)) {
                addRowButton(row, "立即查价", "#2F6DF6", v -> refreshOrder(id));
            }
            addRowButton(row, "回执", "#475569", v -> showReceipts(id));
            if (!isTerminalStatus(status)) {
                addRowButton(row, "取消委托", "#DC2626", v -> confirmCancelOrder(id));
            }
            if (row.getChildCount() > 0) card.addView(row);
        }
        return card;
    }

    private void showCreateOrderDialog() {
        EditText input = new EditText(this);
        input.setHint("例如：明天福州飞成都的机票，预算800，两张");
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        input.setMinLines(2);
        input.setMaxLines(4);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(20), dp(8), dp(20), 0);
        box.addView(input);
        new AlertDialog.Builder(this)
                .setTitle("新建真实机票委托")
                .setView(box)
                .setPositiveButton("解析", (dialog, which) -> {
                    String text = input.getText().toString().trim();
                    if (text.isEmpty()) {
                        showToast("请先输入委托内容");
                        return;
                    }
                    parseAndPreview(text);
                })
                .setNegativeButton("取消", null)
                .show();
    }

    private void parseAndPreview(String text) {
        showToast("正在解析…");
        executor.execute(() -> {
            try {
                JSONObject res = api.parseOrder(text);
                JSONObject spec = res.optJSONObject("spec");
                if (spec == null) throw new ApiClient.ApiException(500, "解析结果为空");
                runOnUiThread(() -> {
                    if (destroyed) return;
                    showPreviewDialog(spec);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (!destroyed) showToast(messageOf(e));
                });
            }
        });
    }

    private void showPreviewDialog(JSONObject spec) {
        String target = spec.optString("target", "");
        if (target.isEmpty()) {
            new AlertDialog.Builder(this)
                    .setTitle("还缺少目标")
                    .setMessage("没有解析出明确的出发地/目的地，请换个说法再试，例如「明天福州飞成都的机票，预算800，两张」。")
                    .setPositiveButton("知道了", null)
                    .show();
            return;
        }
        if (!"flight".equals(spec.optString("category", ""))) {
            new AlertDialog.Builder(this)
                    .setTitle("当前仅支持真实机票委托")
                    .setMessage("请把描述写清楚，例如「明天福州飞成都的机票，预算800，两张」。")
                    .setPositiveButton("知道了", null)
                    .show();
            return;
        }
        StringBuilder sb = new StringBuilder();
        sb.append("目标：").append(target).append("\n");
        sb.append("类别：").append(categoryLabel(spec.optString("category", "other"))).append("\n");
        if (!spec.isNull("quantity")) sb.append("数量：").append(spec.optInt("quantity")).append("\n");
        if (!spec.isNull("budget_max")) sb.append("预算：¥").append(spec.optInt("budget_max")).append("/张\n");
        String cond = formatConditions(spec.optJSONObject("conditions"));
        if (!cond.isEmpty()) sb.append("条件：").append(cond).append("\n");
        JSONArray questions = spec.optJSONArray("follow_up_questions");
        if (questions != null && questions.length() > 0) {
            sb.append("需要补充：");
            for (int i = 0; i < questions.length(); i++) {
                if (i > 0) sb.append(" ");
                sb.append(questions.optString(i));
            }
            sb.append("\n");
        }
        sb.append("\n确认后将创建并立即开始盯守（真实模式，只查真实票价）。");
        new AlertDialog.Builder(this)
                .setTitle("确认委托条件")
                .setMessage(sb.toString())
                .setPositiveButton("确认创建", (dialog, which) -> createAndActivate(spec))
                .setNegativeButton("取消", null)
                .show();
    }

    private void createAndActivate(JSONObject spec) {
        executor.execute(() -> {
            try {
                JSONObject created = api.createOrder(spec);
                JSONObject order = created.optJSONObject("order");
                if (order == null) throw new ApiClient.ApiException(500, "创建委托失败");
                long orderId = order.optLong("id");
                api.activateOrder(orderId);
                runOnUiThread(() -> {
                    if (destroyed) return;
                    showToast("好，开始帮你盯了");
                    refreshData(false);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (!destroyed) showToast(messageOf(e));
                });
            }
        });
    }

    private void refreshOrder(long orderId) {
        showToast("正在触发真实查价…");
        executor.execute(() -> {
            try {
                JSONObject res = api.refreshOrder(orderId);
                boolean pending = res.optBoolean("pending", false);
                runOnUiThread(() -> {
                    if (destroyed) return;
                    showToast(pending ? "后台查价中，稍后刷新查看结果" : "查价完成，已刷新");
                    refreshData(false);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (!destroyed) showToast(messageOf(e));
                });
            }
        });
    }

    private void confirmCancelOrder(long orderId) {
        new AlertDialog.Builder(this)
                .setTitle("取消委托")
                .setMessage("确定要终止委托 #" + orderId + " 吗？")
                .setPositiveButton("确定取消", (dialog, which) -> executor.execute(() -> {
                    try {
                        api.cancelOrder(orderId);
                        runOnUiThread(() -> {
                            if (destroyed) return;
                            showToast("已取消委托");
                            refreshData(false);
                        });
                    } catch (Exception e) {
                        runOnUiThread(() -> {
                            if (!destroyed) showToast(messageOf(e));
                        });
                    }
                }))
                .setNegativeButton("再想想", null)
                .show();
    }

    private void showPaymentDialog(JSONObject order, JSONObject payment) {
        final long orderId = order.optLong("id");
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(20), dp(8), dp(20), 0);

        addText(box, "飞猪订单号（6–32 位字母/数字/短横线，可选）", 12, "#475569", false, 0);
        EditText orderNoInput = new EditText(this);
        orderNoInput.setHint("例如 1234567890");
        orderNoInput.setSingleLine(true);
        box.addView(orderNoInput);

        addText(box, "实付金额（元，可选）", 12, "#475569", false, 8);
        EditText amountInput = new EditText(this);
        amountInput.setHint("例如 1000");
        amountInput.setInputType(InputType.TYPE_CLASS_NUMBER);
        amountInput.setSingleLine(true);
        int total = payment.optInt("total", 0);
        if (total > 0) amountInput.setText(String.valueOf(total));
        box.addView(amountInput);

        new AlertDialog.Builder(this)
                .setTitle("我已付款 · 回填凭证")
                .setView(box)
                .setPositiveButton("确认已付款", (dialog, which) -> {
                    String orderNo = orderNoInput.getText().toString().trim();
                    Integer amount = null;
                    String amountText = amountInput.getText().toString().trim();
                    if (!amountText.isEmpty()) {
                        try {
                            amount = Integer.parseInt(amountText);
                        } catch (NumberFormatException e) {
                            showToast("实付金额需为整数");
                            return;
                        }
                    }
                    confirmPayment(orderId, orderNo, amount);
                })
                .setNegativeButton("取消", null)
                .show();
    }

    private void confirmPayment(long orderId, String orderNo, Integer amount) {
        executor.execute(() -> {
            try {
                api.confirmPayment(orderId, orderNo, amount);
                runOnUiThread(() -> {
                    if (destroyed) return;
                    showToast("已确认付款，回执已写入审计链");
                    refreshData(false);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (!destroyed) showToast(messageOf(e));
                });
            }
        });
    }

    private void abandonPayment(long orderId) {
        executor.execute(() -> {
            try {
                api.abandonPayment(orderId);
                runOnUiThread(() -> {
                    if (destroyed) return;
                    showToast("好，没付就继续帮你盯着");
                    refreshData(false);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (!destroyed) showToast(messageOf(e));
                });
            }
        });
    }

    private void showReceipts(long orderId) {
        executor.execute(() -> {
            try {
                JSONObject res = api.getReceipts(orderId);
                JSONArray receipts = res.optJSONArray("receipts");
                StringBuilder sb = new StringBuilder();
                if (receipts == null || receipts.length() == 0) {
                    sb.append("暂无回执");
                } else {
                    for (int i = 0; i < receipts.length(); i++) {
                        JSONObject r = receipts.optJSONObject(i);
                        if (r == null) continue;
                        sb.append("#").append(r.optLong("id")).append(" ")
                                .append(receiptActionLabel(r.optString("action", "")))
                                .append(" · ").append(r.optString("created_at_local", "")).append("\n");
                        JSONObject detail = r.optJSONObject("detail");
                        if (detail != null && detail.length() > 0) {
                            String d = detail.toString();
                            if (d.length() > 180) d = d.substring(0, 180) + "…";
                            sb.append(d).append("\n");
                        }
                    }
                }
                final String message = sb.toString();
                runOnUiThread(() -> {
                    if (destroyed) return;
                    new AlertDialog.Builder(this)
                            .setTitle("回执 · 委托 #" + orderId)
                            .setMessage(message)
                            .setPositiveButton("关闭", null)
                            .show();
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (!destroyed) showToast(messageOf(e));
                });
            }
        });
    }

    /* ---------- 决策卡 ---------- */

    private void renderCards() {
        cardsList.removeAllViews();
        if (cardsData.length() == 0) {
            cardsList.addView(makeEmptyText("暂无决策卡：蹲到符合条件的机会时会出现在这里。"));
            return;
        }
        for (int i = 0; i < cardsData.length(); i++) {
            JSONObject card = cardsData.optJSONObject(i);
            if (card != null) cardsList.addView(buildCardView(card));
        }
    }

    private View buildCardView(JSONObject card) {
        final long id = card.optLong("id");
        String status = card.optString("status", "");
        LinearLayout view = makeCard();
        addText(view, card.optString("title", "决策卡"), 15, "#0F172A", true, 0);
        addText(view, "状态：" + cardStatusLabel(status) + " · 截止 " + card.optString("deadline_local", ""),
                12, statusColor(status), true, 4);
        int price = card.optInt("price", 0);
        int quantity = card.optInt("quantity", 1);
        int total = price * quantity;
        JSONObject breakdown = card.optJSONObject("passenger_breakdown");
        if (breakdown != null && breakdown.optInt("total_price", 0) > 0) {
            total = breakdown.optInt("total_price");
        }
        addText(view, "价格 ¥" + price + " × " + quantity + " = ¥" + total, 13, "#0F172A", false, 4);
        JSONArray reasons = card.optJSONArray("reasons");
        if (reasons != null && reasons.length() > 0) {
            StringBuilder sb = new StringBuilder("理由：");
            for (int i = 0; i < reasons.length(); i++) {
                if (i > 0) sb.append("；");
                sb.append(reasons.optString(i));
            }
            addText(view, sb.toString(), 12, "#475569", false, 4);
        }
        String sourceNote = card.optString("source_note", "");
        if (!sourceNote.isEmpty()) addText(view, "来源：" + sourceNote, 12, "#64748B", false, 4);
        if ("pending".equals(status)) {
            LinearLayout row = makeButtonRow();
            addRowButton(row, "同意购买", "#16A34A", v -> confirmCard(id));
            addRowButton(row, "不要了", "#64748B", v -> rejectCard(id));
            view.addView(row);
        }
        return view;
    }

    private void confirmCard(long cardId) {
        showToast("正在确认并获取官方链接…");
        executor.execute(() -> {
            try {
                JSONObject res = api.confirmCard(cardId);
                JSONObject booking = res.optJSONObject("booking");
                runOnUiThread(() -> {
                    if (destroyed) return;
                    if (booking != null && "booking_link".equals(booking.optString("mode"))) {
                        String url = booking.optString("url", "");
                        showToast("已确认，正在打开飞猪官方页面…");
                        openUrl(url);
                    } else if (booking != null) {
                        showToast("订好了，订单号 " + booking.optString("order_no", ""));
                    } else {
                        showToast("已确认");
                    }
                    refreshData(false);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (!destroyed) showToast(messageOf(e));
                });
            }
        });
    }

    private void rejectCard(long cardId) {
        executor.execute(() -> {
            try {
                api.rejectCard(cardId);
                runOnUiThread(() -> {
                    if (destroyed) return;
                    showToast("好的，先不要这个，继续帮你盯");
                    refreshData(false);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (!destroyed) showToast(messageOf(e));
                });
            }
        });
    }

    /* ---------- 我的 ---------- */

    private void renderMine() {
        mineList.removeAllViews();

        LinearLayout identityCard = makeCard();
        addText(identityCard, "身份与连接", 15, "#0F172A", true, 0);
        addText(identityCard, "服务器：" + serverUrl, 13, "#475569", false, 6);
        addText(identityCard, "用户 ID：" + (api.getUserId().isEmpty() ? "未注册" : api.getUserId()),
                13, "#475569", false, 4);
        addText(identityCard, "匿名身份凭证已保存在本机，仅用于访问自己的委托与决策卡。",
                12, "#64748B", false, 4);
        LinearLayout identityRow = makeButtonRow();
        addRowButton(identityRow, "更改服务器地址", "#2F6DF6", v -> showSetup());
        addRowButton(identityRow, "刷新数据", "#475569", v -> refreshData(false));
        identityCard.addView(identityRow);
        mineList.addView(identityCard);

        LinearLayout notifyCard = makeCard();
        addText(notifyCard, "系统通知", 15, "#0F172A", true, 0);
        String perm = currentNotificationPermission();
        addText(notifyCard, "当前状态：" + notificationPermissionLabel(perm), 13,
                "granted".equals(perm) ? "#16A34A" : "#B45309", true, 6);
        addText(notifyCard, "开启后，App 运行或后台存活时收到决策卡、待付款提醒会弹出系统通知；App 被系统彻底杀掉后需依赖后端外部通知通道。",
                12, "#64748B", false, 4);
        LinearLayout notifyRow = makeButtonRow();
        if ("granted".equals(perm)) {
            addRowButton(notifyRow, "发送测试通知", "#2F6DF6",
                    v -> showSystemNotification("望航 · 测试通知", "原生系统通知已开启"));
        } else if ("default".equals(perm)) {
            addRowButton(notifyRow, "开启系统通知", "#2F6DF6", v -> requestNotificationPermission());
        } else {
            addRowButton(notifyRow, "打开系统通知设置", "#B45309", v -> openNotificationSettings());
        }
        addRowButton(notifyRow, "通知设置", "#475569", v -> openNotificationSettings());
        notifyCard.addView(notifyRow);
        mineList.addView(notifyCard);

        LinearLayout dataCard = makeCard();
        addText(dataCard, "我的数据", 15, "#0F172A", true, 0);
        addText(dataCard, "导出 JSON 审计包（含回执审计链）或彻底删除全部数据；删除不可恢复。",
                12, "#64748B", false, 6);
        LinearLayout dataRow = makeButtonRow();
        addRowButton(dataRow, "导出数据", "#2F6DF6", v -> exportData());
        addRowButton(dataRow, "删除全部数据", "#DC2626", v -> confirmDeleteData());
        dataCard.addView(dataRow);
        mineList.addView(dataCard);

        LinearLayout aboutCard = makeCard();
        addText(aboutCard, "关于", 15, "#0F172A", true, 0);
        addText(aboutCard, "望航 WingWatch 纯原生 Android 客户端 v4.7\n"
                + "真实盯票、AI 与推送服务运行在电脑后端；本应用不内置后端，不代付、不自动下单、不绕过登录/验证码。",
                12, "#64748B", false, 6);
        mineList.addView(aboutCard);
    }

    private void exportData() {
        showToast("正在导出审计包…");
        executor.execute(() -> {
            try {
                JSONObject data = api.exportData();
                String json = data.toString(2);
                String uid = api.getUserId();
                String shortId = uid.length() > 12 ? uid.substring(0, 12) : uid;
                String fileName = "wingwatch-audit-" + (shortId.isEmpty() ? "me" : shortId) + ".json";
                String location = saveTextToDownloads(fileName, "application/json", json);
                runOnUiThread(() -> {
                    if (!destroyed) showToast("审计包已导出：" + location);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (!destroyed) showToast(messageOf(e));
                });
            }
        });
    }

    private void confirmDeleteData() {
        new AlertDialog.Builder(this)
                .setTitle("删除全部数据")
                .setMessage("将彻底删除当前匿名身份下的全部委托、决策卡、回执与设置，不可恢复。确定继续吗？")
                .setPositiveButton("确认删除", (dialog, which) -> executor.execute(() -> {
                    try {
                        api.deleteData();
                        api.clearCreds();
                        api.register();
                        runOnUiThread(() -> {
                            if (destroyed) return;
                            seenCardIds.clear();
                            seenPaymentOrderIds.clear();
                            showToast("已删除全部数据并生成新匿名身份");
                            refreshData(false);
                        });
                    } catch (Exception e) {
                        runOnUiThread(() -> {
                            if (!destroyed) showToast(messageOf(e));
                        });
                    }
                }))
                .setNegativeButton("取消", null)
                .show();
    }

    /* ---------- 原生系统通知 ---------- */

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

    private void requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            prefs.edit().putBoolean(KEY_NOTIFY_ASKED, true).apply();
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIFY_PERMISSION);
            return;
        }
        String perm = currentNotificationPermission();
        updateNotifyBanner();
        renderMine();
        showToast("granted".equals(perm) ? "系统通知已开启" : "系统通知未授权，请在系统设置中允许通知");
    }

    private void openNotificationSettings() {
        try {
            Intent intent = new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS);
            intent.putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName());
            startActivity(intent);
        } catch (Exception e) {
            try {
                startActivity(new Intent(Settings.ACTION_SETTINGS));
            } catch (Exception ignored) {
                showToast("无法打开系统设置");
            }
        }
    }

    private void updateNotifyBanner() {
        String perm = currentNotificationPermission();
        if ("granted".equals(perm)) {
            notifyBanner.setVisibility(View.GONE);
            return;
        }
        notifyBanner.setVisibility(View.VISIBLE);
        if ("default".equals(perm)) {
            notifyBannerText.setText("开启系统通知，蹲到票第一时间弹给你");
            notifyBannerButton.setText("开启通知");
        } else {
            notifyBannerText.setText("系统通知未授权：可在系统设置中允许通知");
            notifyBannerButton.setText("去设置");
        }
        notifyBannerButton.setVisibility(View.VISIBLE);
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

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        if (requestCode == REQ_NOTIFY_PERMISSION) {
            updateNotifyBanner();
            renderMine();
            String perm = currentNotificationPermission();
            showToast("granted".equals(perm) ? "已开启系统通知，蹲到票会弹通知" : "未授权系统通知，仍会在页面内提醒你");
            return;
        }
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
    }

    /* ---------- 文件导出 ---------- */

    private String saveTextToDownloads(String fileName, String mimeType, String content) throws Exception {
        byte[] bytes = content.getBytes(StandardCharsets.UTF_8);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ContentValues values = new ContentValues();
            values.put(MediaStore.Downloads.DISPLAY_NAME, fileName);
            values.put(MediaStore.Downloads.MIME_TYPE, mimeType);
            values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/WingWatch");
            values.put(MediaStore.Downloads.IS_PENDING, 1);
            Uri uri = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
            if (uri == null) throw new IllegalStateException("无法创建下载文件");
            try (OutputStream out = getContentResolver().openOutputStream(uri)) {
                if (out == null) throw new IllegalStateException("无法写入下载文件");
                out.write(bytes);
            }
            ContentValues done = new ContentValues();
            done.put(MediaStore.Downloads.IS_PENDING, 0);
            getContentResolver().update(uri, done, null, null);
            return "下载/WingWatch/" + fileName;
        }
        File baseDir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
        if (baseDir == null) throw new IllegalStateException("外部存储不可用");
        File dir = new File(baseDir, "WingWatch");
        if (!dir.exists() && !dir.mkdirs()) throw new IllegalStateException("无法创建下载目录");
        File outFile = new File(dir, fileName);
        try (FileOutputStream out = new FileOutputStream(outFile)) {
            out.write(bytes);
        }
        return outFile.getAbsolutePath();
    }

    /* ---------- 通用 UI 辅助 ---------- */

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private LinearLayout makeCard() {
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.WHITE);
        bg.setCornerRadius(dp(12));
        bg.setStroke(dp(1), Color.parseColor("#E2E8F0"));
        card.setBackground(bg);
        card.setPadding(dp(14), dp(14), dp(14), dp(14));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.bottomMargin = dp(10);
        card.setLayoutParams(lp);
        return card;
    }

    private TextView makeText(String text, float sp, String color, boolean bold) {
        TextView tv = new TextView(this);
        tv.setText(text);
        tv.setTextSize(sp);
        tv.setTextColor(Color.parseColor(color));
        if (bold) tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setLineSpacing(0, 1.15f);
        return tv;
    }

    private void addText(LinearLayout parent, String text, float sp, String color, boolean bold, int topMarginDp) {
        TextView tv = makeText(text, sp, color, bold);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(topMarginDp);
        tv.setLayoutParams(lp);
        parent.addView(tv);
    }

    private TextView makeEmptyText(String text) {
        TextView tv = makeText(text, 13, "#64748B", false);
        tv.setGravity(Gravity.CENTER);
        tv.setPadding(dp(20), dp(36), dp(20), dp(36));
        return tv;
    }

    private LinearLayout makeButtonRow() {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(8);
        row.setLayoutParams(lp);
        return row;
    }

    private Button addRowButton(LinearLayout row, String text, String color, View.OnClickListener listener) {
        Button button = new Button(this);
        button.setText(text);
        button.setAllCaps(false);
        button.setTextSize(12);
        button.setTextColor(Color.WHITE);
        button.setBackgroundTintList(ColorStateList.valueOf(Color.parseColor(color)));
        button.setPadding(dp(4), 0, dp(4), 0);
        button.setMinHeight(0);
        button.setMinimumHeight(0);
        button.setMinWidth(0);
        button.setMinimumWidth(0);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, dp(40), 1f);
        lp.setMargins(dp(3), 0, dp(3), 0);
        button.setLayoutParams(lp);
        button.setOnClickListener(listener);
        row.addView(button);
        return button;
    }

    private Button makeFullButton(String text, String color, View.OnClickListener listener) {
        Button button = new Button(this);
        button.setText(text);
        button.setAllCaps(false);
        button.setTextSize(14);
        button.setTextColor(Color.WHITE);
        button.setBackgroundTintList(ColorStateList.valueOf(Color.parseColor(color)));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(46));
        lp.bottomMargin = dp(10);
        button.setLayoutParams(lp);
        button.setOnClickListener(listener);
        return button;
    }

    private void showToast(String text) {
        runOnUiThread(() -> {
            if (!destroyed) Toast.makeText(MainActivity.this, text, Toast.LENGTH_SHORT).show();
        });
    }

    private void openUrl(String url) {
        if (url == null || url.trim().isEmpty()) {
            showToast("没有可打开的链接");
            return;
        }
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url.trim())));
        } catch (ActivityNotFoundException e) {
            showToast("无法打开外部链接");
        } catch (Exception e) {
            showToast("无法打开外部链接");
        }
    }

    private String messageOf(Exception e) {
        if (e == null) return "操作失败";
        String msg = e.getMessage();
        if (msg == null || msg.trim().isEmpty()) return "网络请求失败，请检查后端服务";
        return msg;
    }

    private String formatConditions(JSONObject conditions) {
        if (conditions == null || conditions.length() == 0) return "";
        StringBuilder sb = new StringBuilder();
        Iterator<String> keys = conditions.keys();
        while (keys.hasNext()) {
            String key = keys.next();
            String value = conditions.optString(key, "");
            if (value.isEmpty()) continue;
            if (sb.length() > 0) sb.append(" · ");
            sb.append(conditionLabel(key)).append(" ").append(value);
        }
        return sb.toString();
    }

    private String conditionLabel(String key) {
        switch (key) {
            case "route": return "航线";
            case "date": return "日期";
            case "date_start": return "起始日期";
            case "date_end": return "结束日期";
            case "time_pref": return "时段";
            case "direct_only": return "直飞";
            case "cabin": return "舱等";
            case "airline": return "航司";
            case "flight_no": return "航班号";
            case "round_trip": return "往返";
            case "back_date": return "返程日期";
            case "back_route": return "返程航线";
            case "live_only": return "真实模式";
            case "adults": return "成人";
            case "children": return "儿童";
            case "infants": return "婴儿";
            case "min_checked_baggage_kg": return "托运行李kg";
            case "refundable": return "可退";
            case "changeable": return "可改";
            default: return key;
        }
    }

    private String categoryLabel(String category) {
        switch (category) {
            case "flight": return "机票";
            case "ticket": return "票务";
            case "restaurant": return "餐厅";
            default: return "其他";
        }
    }

    private String orderStatusLabel(String status) {
        switch (status) {
            case "draft": return "草稿";
            case "watching": return "蹲守中";
            case "triggered": return "已触发";
            case "executing": return "执行中";
            case "awaiting_payment": return "待付款";
            case "executed": return "已成交";
            case "expired": return "已过期";
            case "cancelled": return "已终止";
            default: return status;
        }
    }

    private String cardStatusLabel(String status) {
        switch (status) {
            case "pending": return "待确认";
            case "confirmed": return "已确认";
            case "rejected": return "已拒绝";
            case "expired": return "已过期";
            default: return status;
        }
    }

    private String statusColor(String status) {
        switch (status) {
            case "watching":
            case "executed":
            case "confirmed":
                return "#16A34A";
            case "triggered":
            case "awaiting_payment":
            case "pending":
                return "#B45309";
            case "cancelled":
            case "expired":
            case "rejected":
                return "#64748B";
            default:
                return "#2F6DF6";
        }
    }

    private boolean isTerminalStatus(String status) {
        return "executed".equals(status) || "expired".equals(status) || "cancelled".equals(status);
    }

    private String receiptActionLabel(String action) {
        switch (action) {
            case "created": return "创建委托";
            case "activated": return "开始蹲守";
            case "matched": return "命中条件";
            case "notified": return "已推送决策卡";
            case "confirmed": return "用户确认";
            case "price_locked": return "锁定意向价";
            case "payment_confirmed": return "确认已付款";
            case "payment_abandoned": return "没付继续盯";
            case "executed": return "已成交";
            case "updated": return "委托更新";
            case "rejected": return "用户拒绝";
            case "expired": return "委托过期";
            case "blocked": return "规则拦截";
            case "cancelled": return "用户取消";
            case "execution_failed": return "执行失败";
            case "card_expired": return "决策卡过期";
            case "payment_change_notice": return "待付款变化提醒";
            case "payment_expiring": return "待付款催办";
            case "trip_reminder": return "出行提醒";
            case "data_deleted": return "数据删除";
            default: return action;
        }
    }

    private String notificationPermissionLabel(String perm) {
        switch (perm) {
            case "granted": return "已开启";
            case "denied": return "未授权（可在系统设置中允许）";
            default: return "未开启";
        }
    }

    /* ---------- 生命周期 ---------- */

    @Override
    protected void onResume() {
        super.onResume();
        if (mainPanel != null) {
            updateNotifyBanner();
            if (mainPanel.getVisibility() == View.VISIBLE && !serverUrl.isEmpty()) {
                startPolling();
                if (currentTab == 2) renderMine();
            }
        }
    }

    @Override
    public void onBackPressed() {
        if (setupPanel.getVisibility() == View.VISIBLE) {
            if (!serverUrl.isEmpty()) {
                showMain();
            } else {
                super.onBackPressed();
            }
            return;
        }
        if (mainPanel.getVisibility() == View.VISIBLE && currentTab != 0) {
            switchTab(0);
            return;
        }
        super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        destroyed = true;
        if (mainHandler != null) mainHandler.removeCallbacksAndMessages(null);
        if (executor != null) executor.shutdownNow();
        super.onDestroy();
    }
}
