package com.chrono.timer;

import android.net.Uri;
import android.webkit.CookieManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.security.SecureRandom;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/** Вход из приложения: проверка сервера, список соревнований и авторизация. */
public class AppAuth {

    private static final java.util.Map<String, java.util.Map<String, String>> COOKIE_JAR =
            new HashMap<String, java.util.Map<String, String>>();

    public static class Comp {
        public String slug;
        public String name;
        public String format;
    }

    public static class Probe {
        public boolean ok;
        public String base;
        public String error;
        public List<Comp> competitions = new ArrayList<Comp>();
    }

    public static class LoginResult {
        public boolean ok;
        public String base;
        public String error;
        public double serverEpoch;
        public String serverTime = "";
    }

    private static String cookieHost(String url) {
        try {
            Uri u = Uri.parse(url);
            return u.getHost() == null ? "" : u.getHost();
        } catch (Exception e) {
            return "";
        }
    }

    private static String nativeCookieHeader(String url) {
        String host = cookieHost(url);
        if (host.isEmpty()) return "";
        synchronized (COOKIE_JAR) {
            java.util.Map<String, String> jar = COOKIE_JAR.get(host);
            if (jar == null || jar.isEmpty()) return "";
            StringBuilder out = new StringBuilder();
            for (String name : jar.keySet()) {
                if (out.length() > 0) out.append("; ");
                out.append(name).append('=').append(jar.get(name));
            }
            return out.toString();
        }
    }

    private static void saveNativeCookie(String url, String header) {
        if (header == null) return;
        String host = cookieHost(url);
        if (host.isEmpty()) return;
        String pair = header.split(";", 2)[0].trim();
        int eq = pair.indexOf('=');
        if (eq <= 0) return;
        String name = pair.substring(0, eq);
        String value = pair.substring(eq + 1);
        boolean expired = header.toLowerCase().contains("max-age=0")
                || header.toLowerCase().contains("expires=thu, 01 jan 1970");
        synchronized (COOKIE_JAR) {
            java.util.Map<String, String> jar = COOKIE_JAR.get(host);
            if (jar == null) {
                jar = new HashMap<String, String>();
                COOKIE_JAR.put(host, jar);
            }
            if (expired) jar.remove(name);
            else jar.put(name, value);
        }
    }

    private static void syncCookiesToWebView(String url) {
        String host = cookieHost(url);
        if (host.isEmpty()) return;
        synchronized (COOKIE_JAR) {
            java.util.Map<String, String> jar = COOKIE_JAR.get(host);
            if (jar == null) return;
            for (String name : jar.keySet()) {
                CookieManager.getInstance().setCookie(url, name + "=" + jar.get(name) + "; Path=/");
            }
        }
        CookieManager.getInstance().flush();
    }

    public static String normalize(String raw) {
        String s = raw == null ? "" : raw.trim();
        if (s.isEmpty()) return "https://hrono.cedor.ru";
        if (!s.startsWith("http://") && !s.startsWith("https://")) {
            if (s.matches("^[0-9.]+(:[0-9]+)?.*")) s = "http://" + s;
            else s = "https://" + s;
        }
        while (s.endsWith("/")) s = s.substring(0, s.length() - 1);
        return s;
    }

    public static String baseOf(String url) {
        try {
            Uri u = Uri.parse(url);
            String scheme = u.getScheme() == null ? "http" : u.getScheme();
            String host = u.getHost();
            int port = u.getPort();
            if (host == null) return null;
            return scheme + "://" + host + (port > 0 ? ":" + port : "");
        } catch (Exception e) {
            return null;
        }
    }

    public static Probe probe(String server) {
        Probe p = new Probe();
        try {
            String base = normalize(server);
            Resp r = request("GET", base + "/api/competitions", null, null);
            if (r.code != 200) {
                p.error = "Сервер ответил " + r.code;
                return p;
            }
            JSONObject o = new JSONObject(r.body);
            if (!o.optBoolean("ok", false)) {
                p.error = "Сервер не отдал список соревнований";
                return p;
            }
            JSONArray arr = o.optJSONArray("competitions");
            if (arr != null) {
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject item = arr.optJSONObject(i);
                    if (item == null) continue;
                    Comp c = new Comp();
                    c.slug = item.optString("slug", "");
                    c.name = item.optString("name", c.slug);
                    c.format = item.optString("format", "mass");
                    if (!c.slug.isEmpty()) p.competitions.add(c);
                }
            }
            String canonical = baseOf(r.url);
            p.base = canonical == null ? base : canonical;
            p.ok = true;
            return p;
        } catch (Exception e) {
            p.error = "Нет связи с сервером";
            return p;
        }
    }

    public static LoginResult login(String server, String slug, String user, String password) {
        LoginResult out = new LoginResult();
        try {
            String base = normalize(server);
            request("GET", base + "/c/" + URLEncoder.encode(slug, "UTF-8"), null, null);
            String form = "username=" + URLEncoder.encode(user, "UTF-8")
                    + "&password=" + URLEncoder.encode(password, "UTF-8")
                    + "&next=" + URLEncoder.encode("/manual?embed=1", "UTF-8");
            Resp r = request("POST", base + "/login", form,
                    "application/x-www-form-urlencoded");
            String canonical = baseOf(r.url);
            out.base = canonical == null ? base : canonical;
            String path = "";
            try {
                Uri u = Uri.parse(r.url);
                path = u.getPath() == null ? "" : u.getPath();
            } catch (Exception ignored) {
            }
            if (path.startsWith("/login")) {
                out.error = "Неверный логин или пароль";
                return out;
            }
            if (r.code >= 400) {
                out.error = "Сервер ответил " + r.code;
                return out;
            }

            // Время сервера для предупреждения о рассинхронизации часов.
            try {
                Resp timeResp = request("GET", out.base + "/api/offline/time", null, null);
                if (timeResp.code == 200) {
                    JSONObject timeObj = new JSONObject(timeResp.body);
                    out.serverEpoch = timeObj.optDouble("server_epoch", 0);
                    out.serverTime = timeObj.optString("server_time", "");
                }
            } catch (Exception ignored) {
            }

            syncCookiesToWebView(out.base);
            CookieManager.getInstance().flush();
            out.ok = true;
            return out;
        } catch (Exception e) {
            out.error = "Не удалось войти: " + e.getMessage();
            return out;
        }
    }

    private static class Resp {
        int code;
        String body;
        String url;
    }

    public static boolean reachable(String server, int timeoutMs) {
        try {
            Resp r = request("GET", normalize(server) + "/api/competitions", null, null,
                    timeoutMs, timeoutMs);
            return r.code == 200;
        } catch (Exception e) {
            return false;
        }
    }

    private static Resp request(String method, String url, String body, String contentType)
            throws Exception {
        return request(method, url, body, contentType, 6000, 10000);
    }

    private static Resp request(String method, String url, String body, String contentType,
                                int connectMs, int readMs) throws Exception {
        String currentMethod = method;
        String currentBody = body;
        String currentUrl = url;
        for (int hop = 0; hop < 5; hop++) {
            HttpURLConnection conn = null;
            try {
                conn = (HttpURLConnection) new URL(currentUrl).openConnection();
                if (conn instanceof HttpsURLConnection) {
                    HttpsURLConnection h = (HttpsURLConnection) conn;
                    h.setSSLSocketFactory(trustAll().getSocketFactory());
                    h.setHostnameVerifier(new javax.net.ssl.HostnameVerifier() {
                        public boolean verify(String host, javax.net.ssl.SSLSession session) {
                            return true;
                        }
                    });
                }
                conn.setRequestMethod(currentMethod);
                conn.setInstanceFollowRedirects(false);
                conn.setConnectTimeout(connectMs);
                conn.setReadTimeout(readMs);
                conn.setRequestProperty("Accept", "application/json, text/html");
                StringBuilder cookie = new StringBuilder();
                String nativeCookie = nativeCookieHeader(currentUrl);
                if (!nativeCookie.isEmpty()) cookie.append(nativeCookie);
                String webCookie = CookieManager.getInstance().getCookie(currentUrl);
                if (webCookie != null && !webCookie.isEmpty()) {
                    if (cookie.length() > 0) cookie.append("; ");
                    cookie.append(webCookie);
                }
                if (cookie.length() > 0) conn.setRequestProperty("Cookie", cookie.toString());
                if ("POST".equals(currentMethod)) {
                    conn.setDoOutput(true);
                    if (contentType != null) conn.setRequestProperty("Content-Type", contentType);
                    byte[] data = currentBody == null ? new byte[0] : currentBody.getBytes("UTF-8");
                    OutputStream out = conn.getOutputStream();
                    out.write(data);
                    out.close();
                }
                int code = conn.getResponseCode();
                storeCookies(currentUrl, conn);
                String location = conn.getHeaderField("Location");
                if (location != null && hop < 4
                        && (code == 301 || code == 302 || code == 303 || code == 307 || code == 308)) {
                    URL next = new URL(new URL(currentUrl), location);
                    if (code == 303 || ((code == 301 || code == 302) && "POST".equals(currentMethod))) {
                        currentMethod = "GET";
                        currentBody = null;
                    }
                    currentUrl = next.toString();
                    continue;
                }
                Resp r = new Resp();
                r.code = code;
                r.url = currentUrl;
                InputStream in = r.code >= 400 ? conn.getErrorStream() : conn.getInputStream();
                r.body = readAll(in);
                return r;
            } finally {
                if (conn != null) conn.disconnect();
            }
        }
        Resp r = new Resp();
        r.code = 508;
        r.url = currentUrl;
        r.body = "";
        return r;
    }

    private static void storeCookies(String url, HttpURLConnection conn) {
        try {
            for (Map.Entry<String, List<String>> entry : conn.getHeaderFields().entrySet()) {
                if (entry.getKey() == null || !"Set-Cookie".equalsIgnoreCase(entry.getKey())) continue;
                for (String value : entry.getValue()) {
                    saveNativeCookie(url, value);
                    String cookie = value.split(";", 2)[0];
                    if (!cookie.isEmpty()) CookieManager.getInstance().setCookie(url, cookie);
                }
            }
        } catch (Exception ignored) {
        }
    }

    private static String readAll(InputStream in) throws Exception {
        if (in == null) return "";
        BufferedReader reader = new BufferedReader(new InputStreamReader(in, "UTF-8"));
        StringBuilder sb = new StringBuilder();
        String line;
        while ((line = reader.readLine()) != null) sb.append(line).append('\n');
        reader.close();
        return sb.toString();
    }

    private static SSLContext trustAll() throws Exception {
        SSLContext ctx = SSLContext.getInstance("TLS");
        ctx.init(null, new TrustManager[]{new X509TrustManager() {
            public X509Certificate[] getAcceptedIssuers() {
                return new X509Certificate[0];
            }

            public void checkClientTrusted(X509Certificate[] chain, String authType) {
            }

            public void checkServerTrusted(X509Certificate[] chain, String authType) {
            }
        }}, new SecureRandom());
        return ctx;
    }
}
