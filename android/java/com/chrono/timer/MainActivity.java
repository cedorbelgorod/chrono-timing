package com.chrono.timer;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.SharedPreferences;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Bundle;
import android.graphics.Typeface;
import android.text.InputType;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.TextView;
import android.webkit.CookieManager;
import android.webkit.SslErrorHandler;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.net.HttpURLConnection;
import java.net.URL;
import java.security.SecureRandom;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/**
 * Хронометраж — мобильное приложение.
 *
 * Строго онлайн: открывает веб-интерфейс хронометража на сервере,
 * все проверки выполняются на сервере.
 *
 * Адрес сервера: приложение по очереди проверяет известные адреса
 * (сохранённый, затем встроенные), открывает первый ответивший.
 * Если не ответил никто — спрашивает адрес у пользователя и запоминает его.
 *
 * Внутри приложения нет переходов на другие разделы сайта.
 */
public class MainActivity extends Activity {

    private static final String PREFS = "chrono";
    private static final String KEY_SERVER = "server_url";
    private static final String KEY_USER = "app_user";
    private static final String KEY_PASS = "app_password";
    private static final String KEY_SAVE_PASS = "save_password";
    private static final String KEY_COMP = "comp_slug";
    private static final String KEY_SERVERS = "servers_json";
    private static final String KEY_SERVER_DATA = "server_data_json";

    /** Встроенные адреса: Ethernet (локальная сеть) и точка доступа Wi-Fi этого ПК. */
    private static final String[] DEFAULT_SERVERS = {
            "http://192.168.88.58:5000",
            "http://192.168.111.1:5000"
    };

    private static final String START_PATH = "/?embed=1";
    /**
     * Разрешённые разделы. Сравнение идёт по префиксу пути без query-строки
     * (см. isAllowed), поэтому проходят /races?cid=…, /races/data,
     * /heats/12/startlist, /heats/12/startlist.pdf, /sl/<token>.
     * Других GET-маршрутов под этими префиксами нет: остальные /heats/*
     * принимают только POST, а /sl/<token> — публичный стартовый протокол
     * (только чтение). POST-формы («Создать старт», ▶ СТАРТ, DNS/DNF)
     * Android в shouldOverrideUrlLoading не передаёт вовсе, поэтому список
     * их не ограничивает — их защищает серверная авторизация.
     */
    private static final String[] ALLOWED_PATHS = {
            "/", "/c/", "/manual", "/races", "/heats", "/sl/", "/login", "/logout", "/static/"
    };

    private WebView web;
    private OfflineQueue offlineQueue;
    private OfflineBridge offlineBridge;
    private SharedPreferences prefs;
    private EditText serverInput;
    private EditText userInput;
    private EditText passInput;
    private CheckBox savePassBox;
    private TextView setupStatus;
    private Button connectButton;
    private LinearLayout workShell;
    private Button switchServerButton;
    private Button logoutButton;
    private Spinner serverSpinner;
    private List<String> savedServers = new ArrayList<String>();
    private String baseUrl;          // рабочий адрес без слэша на конце
    private boolean dialogShowing;   // чтобы не плодить диалоги
    private boolean pageLoaded;      // была ли уже успешная загрузка

    // D4: неблокирующее сообщение об ошибке сети вместо выброса на setup.
    private LinearLayout netBanner;
    private TextView netBannerText;
    private Button netBannerAction;
    private String lastGoodUrl;      // последняя УСПЕШНО загруженная страница
    private String retryUrl;         // куда вернуться по кнопке баннера
    private boolean mainFrameError;  // ошибка текущей главной навигации

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        // Судья работает с телефоном без касаний между отметками —
        // WebView wakeLock доступен не всегда, поэтому держим экран нативно.
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);

        web = new WebView(this);
        web.setLayoutParams(new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setSupportZoom(false);
        s.setBuiltInZoomControls(false);
        s.setSupportMultipleWindows(false);
        s.setJavaScriptCanOpenWindowsAutomatically(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        s.setCacheMode(WebSettings.LOAD_DEFAULT);

        CookieManager cm = CookieManager.getInstance();
        cm.setAcceptCookie(true);
        cm.setAcceptThirdPartyCookies(web, true);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
                handler.proceed(); // самоподписанный сертификат в локальной сети
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return !isAllowed(request.getUrl().toString());
            }

            @Override
            @SuppressWarnings("deprecation")
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                return !isAllowed(url);
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request == null || !request.isForMainFrame()) return;
                String method = null;
                try {
                    method = request.getMethod();
                } catch (Exception ignored) {
                }
                String url = request.getUrl() != null ? request.getUrl().toString() : null;
                onLoadFailed(method, url);
            }

            @Override
            @SuppressWarnings("deprecation")
            public void onReceivedError(WebView view, int errorCode, String description, String failingUrl) {
                // Android 5.0/5.1: метода запроса здесь нет, а колбэк приходит
                // и на подресурсы. Реагируем только на страницы, не на /static/.
                if (isPageUrl(failingUrl)) onLoadFailed(null, failingUrl);
            }

            @Override
            public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
                mainFrameError = false;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                // Страница с ошибкой загрузки не считается рабочей: иначе
                // после обрыва связи судья остался бы без экрана настройки
                // при самом первом запуске.
                if (mainFrameError) return;
                pageLoaded = true;
                if (url != null && !url.isEmpty()
                        && !url.startsWith("data:") && !url.startsWith("about:")) {
                    lastGoodUrl = url;
                }
                hideNetBanner();
                if (offlineBridge != null) {
                    if (url != null && !url.isEmpty()) {
                        String finalBase = baseOf(url);
                        if (finalBase != null && !finalBase.equals(baseUrl)) {
                            baseUrl = finalBase;
                            offlineBridge.setBaseUrl(finalBase);
                        }
                    }
                    offlineBridge.refreshAnchor();
                    offlineBridge.syncNow();
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient());

        offlineQueue = new OfflineQueue(this);
        offlineBridge = new OfflineBridge(this, web, offlineQueue);
        web.addJavascriptInterface(offlineBridge, "ChronoOfflineNative");

        buildWorkShell();
        showSetup(null);
    }

    /** Экран работы: тонкая нативная панель управления сервером + WebView. */
    private void buildWorkShell() {
        workShell = new LinearLayout(this);
        workShell.setOrientation(LinearLayout.VERTICAL);

        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.END | Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(6), dp(2), dp(6), dp(2));
        bar.setBackgroundColor(0xFFF3F4F6);

        switchServerButton = new Button(this);
        switchServerButton.setText("Сменить сервер");
        switchServerButton.setTextSize(11);
        switchServerButton.setAllCaps(false);
        switchServerButton.setMinWidth(0);
        switchServerButton.setMinimumWidth(0);
        switchServerButton.setMinHeight(0);
        switchServerButton.setMinimumHeight(0);
        switchServerButton.setPadding(dp(8), 0, dp(8), 0);
        switchServerButton.setOnClickListener(new android.view.View.OnClickListener() {
            public void onClick(android.view.View v) { confirmSwitchServer(); }
        });
        bar.addView(switchServerButton, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, dp(32)));

        logoutButton = new Button(this);
        logoutButton.setText("Выйти");
        logoutButton.setTextSize(11);
        logoutButton.setAllCaps(false);
        logoutButton.setMinWidth(0);
        logoutButton.setMinimumWidth(0);
        logoutButton.setMinHeight(0);
        logoutButton.setMinimumHeight(0);
        logoutButton.setPadding(dp(8), 0, dp(8), 0);
        logoutButton.setOnClickListener(new android.view.View.OnClickListener() {
            public void onClick(android.view.View v) { confirmLogout(); }
        });
        LinearLayout.LayoutParams logoutLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, dp(32));
        logoutLp.leftMargin = dp(4);
        bar.addView(logoutButton, logoutLp);

        workShell.addView(bar, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(38)));
        workShell.addView(buildNetBanner(), new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        workShell.addView(web, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
    }

    /**
     * D4: тонкая полоса «нет связи» над WebView. Не блокирует экран: судья
     * остаётся на текущей странице гонки и может обновить её, не теряя контекст.
     */
    private LinearLayout buildNetBanner() {
        netBanner = new LinearLayout(this);
        netBanner.setOrientation(LinearLayout.HORIZONTAL);
        netBanner.setGravity(Gravity.CENTER_VERTICAL);
        netBanner.setPadding(dp(8), dp(2), dp(8), dp(2));
        netBanner.setBackgroundColor(0xFFFDE68A); // янтарный: предупреждение, не ошибка

        netBannerText = new TextView(this);
        netBannerText.setTextSize(12);
        netBannerText.setTextColor(0xFF78350F);
        netBannerText.setPadding(0, 0, dp(8), 0);
        netBannerText.setText("Нет связи. Проверьте сеть и обновите страницу.");
        netBanner.addView(netBannerText, new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        netBannerAction = new Button(this);
        netBannerAction.setText("Обновить");
        netBannerAction.setTextSize(11);
        netBannerAction.setAllCaps(false);
        netBannerAction.setMinWidth(0);
        netBannerAction.setMinimumWidth(0);
        netBannerAction.setMinHeight(0);
        netBannerAction.setMinimumHeight(0);
        netBannerAction.setPadding(dp(8), 0, dp(8), 0);
        netBannerAction.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { retryAfterNetError(); }
        });
        netBanner.addView(netBannerAction, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, dp(32)));

        netBanner.setVisibility(View.GONE);
        return netBanner;
    }

    private void showWorkShell() {
        if (workShell == null) buildWorkShell();
        setContentView(workShell);
    }

    private void confirmSwitchServer() {
        new AlertDialog.Builder(this)
                .setTitle("Сменить сервер")
                .setMessage("Текущая сессия будет закрыта. Выбрать другой сервер?")
                .setPositiveButton("Сменить", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int w) {
                        leaveCurrentServer();
                        showSetup("Введите адрес другого сервера и войдите.");
                    }
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    private void confirmLogout() {
        new AlertDialog.Builder(this)
                .setTitle("Выйти")
                .setMessage("Выйти из текущего сервера? Сохранённые серверы, логины и пароли останутся.")
                .setPositiveButton("Выйти", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int w) {
                        // Выход завершает сессию, но сохранённые серверы,
                        // логины и пароли остаются для следующего входа.
                        leaveCurrentServer();
                        prefs.edit().remove(KEY_COMP).apply();
                        showSetup("Вы вышли. Сервер и сохранённые данные остаются.");
                    }
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    private void leaveCurrentServer() {
        try {
            if (web != null) {
                web.stopLoading();
                web.clearCache(true);
            }
            CookieManager.getInstance().removeAllCookies(null);
            CookieManager.getInstance().flush();
        } catch (Exception ignored) {
        }
        baseUrl = null;
        pageLoaded = false;
        lastGoodUrl = null;
        retryUrl = null;
        mainFrameError = false;
        hideNetBanner();
        prefs.edit().remove(KEY_COMP).apply();
    }

    /** Подбор адреса: сохранённый → встроенные → диалог. */
    private void connect() {
        showSplash("Поиск сервера…");
        new Thread(new Runnable() {
            public void run() {
                final String found = findServer();
                runOnUiThread(new Runnable() {
                    public void run() {
                        if (found != null) {
                            baseUrl = found;
                            saveServer(found);
                            offlineBridge.setBaseUrl(baseUrl);
                            offlineBridge.refreshAnchor();
                            openStart();
                            showWorkShell();
                        } else {
                            askServer(null);
                        }
                    }
                });
            }
        }).start();
    }

    private String findServer() {
        LinkedHashSet<String> candidates = new LinkedHashSet<String>();
        String saved = prefs.getString(KEY_SERVER, null);
        if (saved != null && !saved.isEmpty()) candidates.add(saved);
        for (String d : DEFAULT_SERVERS) candidates.add(d);
        for (String c : candidates) {
            if (probe(c)) return c;
        }
        return null;
    }

    /** Быстрая проверка: отвечает ли сервер по адресу. */
    private boolean probe(String base) {
        HttpURLConnection conn = null;
        try {
            URL u = new URL(base + "/login");
            conn = (HttpURLConnection) u.openConnection();
            if (conn instanceof HttpsURLConnection) {
                HttpsURLConnection h = (HttpsURLConnection) conn;
                h.setSSLSocketFactory(trustAll().getSocketFactory());
                h.setHostnameVerifier(new javax.net.ssl.HostnameVerifier() {
                    public boolean verify(String host, javax.net.ssl.SSLSession session) { return true; }
                });
            }
            conn.setRequestMethod("GET");
            conn.setConnectTimeout(1500);
            conn.setReadTimeout(2500);
            conn.setInstanceFollowRedirects(false);
            int code = conn.getResponseCode();
            return code > 0 && code < 500;
        } catch (Exception e) {
            return false;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private static SSLContext trustAll() throws Exception {
        SSLContext ctx = SSLContext.getInstance("TLS");
        ctx.init(null, new TrustManager[]{new X509TrustManager() {
            public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
            public void checkClientTrusted(X509Certificate[] chain, String authType) { }
            public void checkServerTrusted(X509Certificate[] chain, String authType) { }
        }}, new SecureRandom());
        return ctx;
    }

    private void showSplash(String text) {
        String html = "<html><head><meta name='viewport' content='width=device-width,initial-scale=1'>"
                + "<style>body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;"
                + "font-family:-apple-system,'Segoe UI',Roboto,sans-serif;background:#f4f6f8;color:#374151}"
                + "</style></head><body><div>" + text + "</div></body></html>";
        web.loadDataWithBaseURL(null, html, "text/html", "UTF-8", null);
    }

    private void openStart() {
        pageLoaded = false;
        web.loadUrl(baseUrl + START_PATH);
    }

    /**
     * D4. Ошибка главной навигации (main-frame).
     *
     * WebView не сообщает надёжно, была ли это GET-навигация или отправка
     * формы: WebResourceRequest.getMethod() на API 23+ даёт метод, а на
     * API 21–22 метода нет вовсе. Поэтому действуем безопасно:
     *  - первая загрузка, выбор соревнования, вход/выход — прежний экран
     *    настройки сервера;
     *  - если ошибка случилась на рабочем экране приложения (старты, табло,
     *    протокол, дашборд), НЕ выбрасываем судью на setup: показываем полосу
     *    «нет связи» и оставляем его на текущей странице.
     *    Для POST результат действия неизвестен (могло дойти, могло нет),
     *    поэтому «Обновить» открывает последнюю рабочую страницу заново,
     *    чтобы судья увидел фактический статус, а не повторял действие вслепую.
     */
    private void onLoadFailed(String method, String failingUrl) {
        mainFrameError = true;
        if (dialogShowing) return;
        boolean action = isActionRequest(method);
        // Рабочий экран: судью нельзя выбрасывать на настройку сервера —
        // он потеряет контекст, а результат POST всё равно неизвестен.
        boolean onAppScreen = isAppScreen(lastGoodUrl) || isAppScreen(web.getUrl());
        if (!onAppScreen && !(pageLoaded && action)) {
            showSetup("Нет связи с сервером. Проверьте адрес и сеть.");
            return;
        }
        String target = (action || method == null || method.isEmpty())
                ? lastGoodUrl : failingUrl;
        if (target == null || target.isEmpty() || target.startsWith("about:")
                || target.startsWith("data:")) {
            target = lastGoodUrl;
        }
        if (target == null || target.isEmpty()) {
            target = web.getUrl();
        }
        retryUrl = target;
        showNetBanner(action);
    }

    /**
     * Рабочий экран приложения: старты, табло, протокол, дашборд и т.п.
     * Исключены только стартовая страница выбора соревнования и вход/выход —
     * там экран настройки сервера остаётся уместным.
     */
    private static boolean isAppScreen(String url) {
        if (url == null || url.isEmpty() || url.startsWith("data:")
                || url.startsWith("about:")) return false;
        try {
            String path = Uri.parse(url).getPath();
            if (path == null) return false;
            return !(path.equals("/")
                    || path.startsWith("/login")
                    || path.startsWith("/logout"));
        } catch (Exception e) {
            return false;
        }
    }

    /** POST/PUT/PATCH — действие с неизвестным результатом, GET/HEAD — навигация. */
    private static boolean isActionRequest(String method) {
        if (method == null || method.isEmpty()) return false;
        return !"GET".equalsIgnoreCase(method) && !"HEAD".equalsIgnoreCase(method);
    }

    private void showNetBanner(boolean actionFailed) {
        if (netBanner == null) return;
        if (netBannerText != null) {
            netBannerText.setText(actionFailed
                    ? "Нет связи. Действие могло не сохраниться — проверьте статус."
                    : "Нет связи. Проверьте сеть и обновите страницу.");
        }
        if (netBannerAction != null) {
            netBannerAction.setText(actionFailed ? "Обновить" : "Повторить");
        }
        showWorkShell();
        netBanner.setVisibility(View.VISIBLE);
    }

    private void hideNetBanner() {
        if (netBanner != null) netBanner.setVisibility(View.GONE);
    }

    /** Кнопка баннера: перезагрузить безопасный экран, а не повторять POST. */
    private void retryAfterNetError() {
        hideNetBanner();
        mainFrameError = false;
        String target = retryUrl;
        retryUrl = null;
        if (target == null || target.isEmpty() || target.startsWith("about:")
                || target.startsWith("data:")) {
            target = lastGoodUrl;
        }
        if (target != null && !target.isEmpty() && !target.startsWith("about:")) {
            web.loadUrl(target);
            return;
        }
        if (baseUrl != null) {
            openStart();
        } else {
            showSetup("Нет связи с сервером. Проверьте адрес и сеть.");
        }
    }

    /** Страница приложения, а не подресурс (/static/) и не внешний адрес. */
    private boolean isPageUrl(String url) {
        if (url == null || !isAllowed(url)) return false;
        try {
            String path = Uri.parse(url).getPath();
            return path != null && !path.startsWith("/static/");
        } catch (Exception e) {
            return false;
        }
    }

    /** Диалог ввода адреса сервера. */
    private void askServer(String message) {
        dialogShowing = true;
        final EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_TEXT_VARIATION_URI);
        String prefill = baseUrl != null ? baseUrl : prefs.getString(KEY_SERVER, DEFAULT_SERVERS[0]);
        input.setText(prefill);
        input.setSelection(input.getText().length());

        AlertDialog.Builder b = new AlertDialog.Builder(this)
                .setTitle("Адрес сервера")
                .setView(input)
                .setCancelable(false)
                .setPositiveButton("Подключиться", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int w) {
                        dialogShowing = false;
                        tryConnect(normalize(input.getText().toString()));
                    }
                })
                .setNegativeButton("Отмена", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int w) {
                        dialogShowing = false;
                        if (baseUrl == null) finish();
                    }
                });
        if (message != null && !message.isEmpty()) b.setMessage(message);
        b.show();
    }

    /** Проверяет введённый адрес и открывает приложение. */
    private void tryConnect(final String candidate) {
        showSplash("Подключение к " + candidate + "…");
        new Thread(new Runnable() {
            public void run() {
                final boolean ok = probe(candidate);
                runOnUiThread(new Runnable() {
                    public void run() {
                        if (ok) {
                            baseUrl = candidate;
                            saveServer(candidate);
                            offlineBridge.setBaseUrl(baseUrl);
                            offlineBridge.refreshAnchor();
                            openStart();
                            showWorkShell();
                        } else {
                            Toast.makeText(MainActivity.this,
                                    "Сервер не отвечает: " + candidate, Toast.LENGTH_LONG).show();
                            askServer("Сервер не отвечает. Проверьте адрес и сеть.");
                        }
                    }
                });
            }
        }).start();
    }

    /** Приводит ввод к виду http://host:port без слэша на конце. */
    private static String normalize(String raw) {
        String s = raw == null ? "" : raw.trim();
        if (s.isEmpty()) return DEFAULT_SERVERS[0];
        if (!s.startsWith("http://") && !s.startsWith("https://")) s = "http://" + s;
        while (s.endsWith("/")) s = s.substring(0, s.length() - 1);
        return s;
    }

    private static String baseOf(String url) {
        try {
            Uri u = Uri.parse(url);
            String scheme = u.getScheme() == null ? "http" : u.getScheme();
            String host = u.getHost();
            int port = u.getPort();
            if (host == null) return DEFAULT_SERVERS[0];
            return scheme + "://" + host + (port > 0 ? ":" + port : "");
        } catch (Exception e) {
            return DEFAULT_SERVERS[0];
        }
    }

    private void saveServer(String url) {
        String base = normalize(url);
        prefs.edit().putString(KEY_SERVER, base).apply();
        rememberServerUrl(base);
    }

    private JSONObject readServerData() {
        try {
            return new JSONObject(prefs.getString(KEY_SERVER_DATA, "{}"));
        } catch (Exception e) {
            return new JSONObject();
        }
    }

    private void writeServerData(JSONObject data) {
        prefs.edit().putString(KEY_SERVER_DATA, data.toString()).apply();
    }

    private List<String> loadSavedServers() {
        List<String> out = new ArrayList<String>();
        try {
            JSONArray arr = new JSONArray(prefs.getString(KEY_SERVERS, "[]"));
            for (int i = 0; i < arr.length(); i++) {
                String s = normalize(arr.optString(i, ""));
                if (!s.isEmpty() && !out.contains(s)) out.add(s);
            }
        } catch (Exception ignored) {
        }
        String oldRaw = prefs.getString(KEY_SERVER, "");
        String old = oldRaw.isEmpty() ? "" : normalize(oldRaw);
        if (!old.isEmpty() && !out.contains(old)) out.add(0, old);

        // миграция старого одиночного логина/пароля в запись сервера
        if (!old.isEmpty()) {
            JSONObject data = readServerData();
            if (!data.has(old)) {
                try {
                    JSONObject rec = new JSONObject();
                    rec.put("user", prefs.getString(KEY_USER, ""));
                    rec.put("save", prefs.getBoolean(KEY_SAVE_PASS, true));
                    String pass = prefs.getString(KEY_PASS, "");
                    if (prefs.getBoolean(KEY_SAVE_PASS, true) && !pass.isEmpty()) rec.put("pass", pass);
                    data.put(old, rec);
                    writeServerData(data);
                } catch (Exception ignored) {
                }
            }
        }
        persistServerList(out);
        savedServers = out;
        return out;
    }

    private void persistServerList(List<String> servers) {
        try {
            JSONArray arr = new JSONArray();
            for (String s : servers) arr.put(s);
            prefs.edit().putString(KEY_SERVERS, arr.toString()).apply();
        } catch (Exception ignored) {
        }
    }

    private void rememberServerUrl(String raw) {
        if (raw == null || raw.trim().isEmpty()) return;
        String base = normalize(raw);
        if (base.isEmpty()) return;
        List<String> list = loadSavedServers();
        list.remove(base);
        list.add(0, base);
        persistServerList(list);
        savedServers = list;
        prefs.edit().putString(KEY_SERVER, base).apply();
    }

    private void rememberServerCredentials(String raw, String user, String pass, boolean save) {
        String base = normalize(raw);
        if (base.isEmpty()) return;
        rememberServerUrl(base);
        JSONObject data = readServerData();
        try {
            JSONObject rec = data.optJSONObject(base);
            if (rec == null) rec = new JSONObject();
            rec.put("user", user == null ? "" : user);
            rec.put("save", save);
            if (save && pass != null && !pass.isEmpty()) rec.put("pass", pass);
            else rec.remove("pass");
            data.put(base, rec);
            writeServerData(data);
        } catch (Exception ignored) {
        }
    }

    private void forgetServerCredentials(String raw) {
        String base = normalize(raw);
        if (base.isEmpty()) return;
        JSONObject data = readServerData();
        data.remove(base);
        writeServerData(data);
    }

    private void fillFromSavedServer(String raw) {
        if (raw == null || raw.trim().isEmpty()) return;
        String base = normalize(raw);
        if (base.isEmpty()) return;
        if (serverInput != null) serverInput.setText(base);
        JSONObject data = readServerData();
        JSONObject rec = data.optJSONObject(base);
        String user = rec == null ? "" : rec.optString("user", "");
        String pass = rec == null ? "" : rec.optString("pass", "");
        boolean save = rec == null || rec.optBoolean("save", true);
        if (userInput != null) userInput.setText(user);
        if (passInput != null) passInput.setText(save ? pass : "");
        if (savePassBox != null) savePassBox.setChecked(save);
    }

    /** Разрешены только страницы хронометража и вход; всё остальное — блокируем. */
    private boolean isAllowed(String url) {
        if (url == null || baseUrl == null) return false;
        try {
            Uri u = Uri.parse(url);
            String host = u.getHost();
            String baseHost = Uri.parse(baseUrl).getHost();
            if (host != null && baseHost != null && !host.equalsIgnoreCase(baseHost)) return false;

            String path = u.getPath();
            if (path == null || path.isEmpty()) return false;
            if (path.equals("/")) return true;   // выбор соревнования
            for (String allowed : ALLOWED_PATHS) {
                if (allowed.equals("/")) continue;
                if (path.equals(allowed) || path.startsWith(allowed)) return true;
            }
            return false;
        } catch (Exception e) {
            return false;
        }
    }

    private int dp(int value) {
        return (int) (value * getResources().getDisplayMetrics().density);
    }

    private TextView setupLabel(String text, int size, boolean bold) {
        TextView tv = new TextView(this);
        tv.setText(text);
        tv.setTextSize(size);
        if (bold) tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setPadding(0, dp(10), 0, dp(4));
        return tv;
    }

    private void showSetup(String message) {
        hideNetBanner();
        ScrollView scroll = new ScrollView(this);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(22), dp(22), dp(22), dp(22));
        scroll.addView(box);

        TextView title = new TextView(this);
        title.setText("⏱ Хронометраж");
        title.setTextSize(24);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        box.addView(title);

        TextView sub = new TextView(this);
        sub.setText("Укажите сервер и войдите. Пароль можно не сохранять.");
        sub.setTextSize(14);
        sub.setPadding(0, dp(6), 0, dp(8));
        box.addView(sub);

        box.addView(setupLabel("Сервер", 13, true));
        serverInput = new EditText(this);
        serverInput.setSingleLine(true);
        serverInput.setInputType(InputType.TYPE_TEXT_VARIATION_URI);
        serverInput.setText(prefs.getString(KEY_SERVER, "https://hrono.cedor.ru"));
        box.addView(serverInput);

        final List<String> storedServers = loadSavedServers();
        if (!storedServers.isEmpty()) {
            box.addView(setupLabel("Сохранённые серверы", 12, false));
            serverSpinner = new Spinner(this);
            ArrayAdapter<String> adapter = new ArrayAdapter<String>(
                    this, android.R.layout.simple_spinner_item, storedServers);
            adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
            serverSpinner.setAdapter(adapter);
            int current = storedServers.indexOf(prefs.getString(KEY_SERVER, ""));
            serverSpinner.setSelection(current >= 0 ? current : 0);
            serverSpinner.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
                @Override
                public void onItemSelected(AdapterView<?> parent, android.view.View view,
                                           int position, long id) {
                    if (position >= 0 && position < storedServers.size()) {
                        fillFromSavedServer(storedServers.get(position));
                    }
                }

                @Override
                public void onNothingSelected(AdapterView<?> parent) { }
            });
            box.addView(serverSpinner);
        }

        box.addView(setupLabel("Логин", 13, true));
        userInput = new EditText(this);
        userInput.setSingleLine(true);
        userInput.setInputType(InputType.TYPE_CLASS_TEXT);
        userInput.setText(prefs.getString(KEY_USER, ""));
        box.addView(userInput);

        box.addView(setupLabel("Пароль", 13, true));
        passInput = new EditText(this);
        passInput.setSingleLine(true);
        passInput.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        boolean savePass = prefs.getBoolean(KEY_SAVE_PASS, true);
        passInput.setText(savePass ? prefs.getString(KEY_PASS, "") : "");
        box.addView(passInput);

        savePassBox = new CheckBox(this);
        savePassBox.setText("Сохранять пароль");
        savePassBox.setChecked(savePass);
        box.addView(savePassBox);

        // Поля уже созданы: подставляем логин/пароль выбранного сервера.
        if (!savedServers.isEmpty()) {
            String current = prefs.getString(KEY_SERVER, "");
            int idx = savedServers.indexOf(current);
            fillFromSavedServer(savedServers.get(idx >= 0 ? idx : 0));
        }

        connectButton = new Button(this);
        connectButton.setText("Подключиться");
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(14);
        connectButton.setLayoutParams(lp);
        connectButton.setOnClickListener(new android.view.View.OnClickListener() {
            public void onClick(android.view.View v) {
                startConnect();
            }
        });
        box.addView(connectButton);

        if (OfflineSnapshot.exists(this)) {
            Button offlineButton = new Button(this);
            offlineButton.setText("Продолжить офлайн");
            LinearLayout.LayoutParams olp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            olp.topMargin = dp(8);
            offlineButton.setLayoutParams(olp);
            offlineButton.setOnClickListener(new android.view.View.OnClickListener() {
                public void onClick(android.view.View v) {
                    openOfflineSnapshot();
                }
            });
            box.addView(offlineButton);
        }

        setupStatus = new TextView(this);
        setupStatus.setText(message == null ? "" : message);
        setupStatus.setTextSize(13);
        setupStatus.setGravity(Gravity.START);
        setupStatus.setPadding(0, dp(12), 0, 0);
        box.addView(setupStatus);

        setContentView(scroll);
    }

    private void setSetupStatus(String text) {
        if (setupStatus != null) setupStatus.setText(text);
    }

    private void startConnect() {
        final String server = serverInput == null ? "" : serverInput.getText().toString().trim();
        final String user = userInput == null ? "" : userInput.getText().toString().trim();
        final String pass = passInput == null ? "" : passInput.getText().toString();
        final boolean save = savePassBox != null && savePassBox.isChecked();
        if (server.isEmpty() || user.isEmpty()) {
            setSetupStatus("Введите сервер и логин");
            if (connectButton != null) connectButton.setText("Подключиться");
            return;
        }
        saveServer(server);
        if (connectButton != null) {
            connectButton.setEnabled(false);
            connectButton.setText("Подключение…");
        }
        setSetupStatus("Проверяю сервер…");
        new Thread(new Runnable() {
            public void run() {
                final AppAuth.Probe probe = AppAuth.probe(server);
                runOnUiThread(new Runnable() {
                    public void run() {
                        if (!probe.ok) {
                            // Не уходим в офлайн автоматически: только по кнопке
                            // «Продолжить офлайн» после явного решения пользователя.
                            failConnect(probe.error);
                            return;
                        }
                        chooseCompetition(probe, user, pass, save);
                    }
                });
            }
        }).start();
    }

    private void failConnect(String message) {
        if (connectButton != null) {
            connectButton.setEnabled(true);
            connectButton.setText("Повторить подключение");
        }
        setSetupStatus((message == null ? "Не удалось подключиться" : message)
                + " Проверьте адрес сервера и сеть, затем нажмите «Повторить подключение».");
    }

    private void chooseCompetition(final AppAuth.Probe probe, final String user,
                                   final String pass, final boolean save) {
        String saved = prefs.getString(KEY_COMP, "");
        AppAuth.Comp chosen = null;
        for (AppAuth.Comp c : probe.competitions) {
            if (c.slug.equals(saved)) {
                chosen = c;
                break;
            }
        }
        if (chosen == null && probe.competitions.size() == 1) {
            chosen = probe.competitions.get(0);
        }
        if (chosen != null) {
            doLogin(probe.base, chosen.slug, user, pass, save);
            return;
        }
        if (probe.competitions.isEmpty()) {
            failConnect("На сервере нет соревнований");
            return;
        }
        final String[] names = new String[probe.competitions.size()];
        for (int i = 0; i < probe.competitions.size(); i++) {
            names[i] = probe.competitions.get(i).name;
        }
        new AlertDialog.Builder(this)
                .setTitle("Выберите соревнование")
                .setItems(names, new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        doLogin(probe.base, probe.competitions.get(which).slug, user, pass, save);
                    }
                })
                .setNegativeButton("Отмена", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        failConnect("Выбор соревнования отменён");
                    }
                })
                .show();
    }

    private void openOfflineSnapshot() {
        OfflineSnapshot.Snapshot snap = OfflineSnapshot.load(this);
        if (snap == null) {
            failConnect("Нет сохранённой офлайн-сессии");
            return;
        }
        baseUrl = snap.baseUrl;
        offlineBridge.setBaseUrl(baseUrl);
        offlineBridge.setCompetition(snap.competitionId);
        offlineBridge.refreshAnchor();
        offlineBridge.syncNow();
        web.loadDataWithBaseURL(baseUrl, snap.html, "text/html", "UTF-8", null);
        showWorkShell();
    }

    private void doLogin(final String base, final String slug, final String user,
                         final String pass, final boolean save) {
        setSetupStatus("Вход…");
        new Thread(new Runnable() {
            public void run() {
                final AppAuth.LoginResult result = AppAuth.login(base, slug, user, pass);
                runOnUiThread(new Runnable() {
                    public void run() {
                        if (!result.ok) {
                            failConnect(result.error);
                            return;
                        }
                        SharedPreferences.Editor e = prefs.edit()
                                .putString(KEY_SERVER, result.base)
                                .putString(KEY_USER, user)
                                .putString(KEY_COMP, slug)
                                .putBoolean(KEY_SAVE_PASS, save);
                        if (save) e.putString(KEY_PASS, pass);
                        else e.remove(KEY_PASS);
                        e.apply();
                        rememberServerCredentials(result.base, user, pass, save);
                        baseUrl = result.base;
                        offlineBridge.setBaseUrl(baseUrl);
                        offlineBridge.refreshAnchor();
                        web.loadUrl(baseUrl + "/manual?embed=1");
                        showWorkShell();
                        warnIfClockSkew(result);
                    }
                });
            }
        }).start();
    }

    private void warnIfClockSkew(AppAuth.LoginResult result) {
        if (result == null || result.serverEpoch <= 0) return;
        double delta = System.currentTimeMillis() / 1000.0 - result.serverEpoch;
        long seconds = Math.round(Math.abs(delta));
        if (seconds <= 15) return;
        String direction = delta > 0 ? "телефон впереди сервера" : "телефон отстаёт от сервера";
        new AlertDialog.Builder(this)
                .setTitle("Проверьте время")
                .setMessage("Время сервера и телефона отличается на " + seconds + " с.\n"
                        + direction + ".\n\n"
                        + "Это может привести к конфликтам и неверным отметкам. "
                        + "Проверьте часы сервера и телефона.")
                .setPositiveButton("Понятно", null)
                .show();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (baseUrl != null && offlineBridge != null) {
            offlineBridge.setBaseUrl(baseUrl);
            offlineBridge.refreshAnchor();
            offlineBridge.syncNow();
        }
    }

    @Override
    protected void onDestroy() {
        if (offlineBridge != null) offlineBridge.destroy();
        super.onDestroy();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        if (web != null && web.getUrl() != null) out.putString("url", web.getUrl());
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK && web != null && web.canGoBack()) {
            web.goBack();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }
}
