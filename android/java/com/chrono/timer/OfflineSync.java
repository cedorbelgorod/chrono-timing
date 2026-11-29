package com.chrono.timer;

import android.content.Context;
import android.os.SystemClock;
import android.webkit.CookieManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.SecureRandom;
import java.security.cert.X509Certificate;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/** Отправка офлайн-очереди на сервер и обновление якоря времени. */
public class OfflineSync {

    private static final AtomicBoolean SYNCING = new AtomicBoolean(false);

    public interface Callback {
        void onDone(String summaryJson);
    }

    public static boolean isSyncing() {
        return SYNCING.get();
    }

    public static void refreshAnchor(final Context ctx, final String baseUrl,
                                     final OfflineQueue queue) {
        new Thread(new Runnable() {
            public void run() {
                try {
                    Resp r = request("GET", baseUrl + "/api/offline/time", null, null);
                    if (r.code != 200) return;
                    JSONObject o = new JSONObject(r.body);
                    if (!o.optBoolean("ok", false)) return;
                    String serverTime = o.optString("server_time", "");
                    if (serverTime.isEmpty()) return;
                    JSONObject anchor = new JSONObject();
                    anchor.put("server_time", serverTime);
                    anchor.put("mono_ms", SystemClock.elapsedRealtime());
                    anchor.put("boot_ms", System.currentTimeMillis()
                            - SystemClock.elapsedRealtime());
                    queue.setMeta("anchor", anchor.toString());
                } catch (Exception ignored) {
                }
            }
        }).start();
    }

    public static void sync(final Context ctx, final String baseUrl, final OfflineQueue queue,
                            final String deviceId, final String competitionId, final Callback cb) {
        if (!SYNCING.compareAndSet(false, true)) return;
        new Thread(new Runnable() {
            public void run() {
                String summary;
                try {
                    summary = doSync(ctx, baseUrl, queue, deviceId, competitionId);
                } catch (Exception e) {
                    summary = "{\"ok\":false,\"error\":\"sync: " + escape(e.getMessage()) + "\"}";
                } finally {
                    SYNCING.set(false);
                }
                if (cb != null) cb.onDone(summary);
            }
        }).start();
    }

    private static String doSync(Context ctx, String baseUrl, OfflineQueue queue,
                                 String deviceId, String competitionId) {
        if (competitionId == null || competitionId.isEmpty()) {
            return summary(false, 0, 0, 0, "no_competition");
        }
        int expired = queue.purgeExpired(3 * 60 * 60 * 1000L);
        List<OfflineQueue.Event> pending = queue.pending(100, competitionId);
        if (pending.isEmpty()) {
            return summary(true, 0, 0, expired, null);
        }
        Map<String, Long> ids = new HashMap<String, Long>();
        try {
            JSONArray events = new JSONArray();
            for (OfflineQueue.Event e : pending) {
                ids.put(e.uuid, e.id);
                events.put(new JSONObject(e.payload));
            }
            JSONObject body = new JSONObject();
            body.put("device_id", deviceId);
            body.put("competition_id", competitionId);
            body.put("events", events);

            String cookie = CookieManager.getInstance().getCookie(baseUrl);
            long t0 = SystemClock.elapsedRealtime();
            Resp r = request("POST", baseUrl + "/api/offline/sync", body.toString(), cookie);
            long t1 = SystemClock.elapsedRealtime();

            if (r.code != 200) {
                String err = r.code == 401 ? "auth" : (r.code == 403 ? "read_only" : "http_" + r.code);
                queue.setMeta("last_error", err);
                return summary(false, 0, 0, expired, err);
            }
            JSONObject resp = new JSONObject(r.body);
            JSONArray results = resp.optJSONArray("results");
            int applied = 0;
            int conflicts = 0;
            if (results != null) {
                for (int i = 0; i < results.length(); i++) {
                    JSONObject item = results.optJSONObject(i);
                    if (item == null) continue;
                    String uuid = item.optString("uuid", "");
                    String status = item.optString("status", "");
                    Long id = ids.get(uuid);
                    if (id == null) continue;
                    if ("applied".equals(status) || "duplicate".equals(status)) {
                        queue.markSent(id.longValue());
                        applied++;
                    } else if ("conflict".equals(status) || "error".equals(status)) {
                        queue.markStatus(id.longValue(), status, item.optString("message", ""));
                        conflicts++;
                    }
                }
            }
            String serverTime = resp.optString("server_time", "");
            if (!serverTime.isEmpty()) {
                JSONObject anchor = new JSONObject();
                anchor.put("server_time", serverTime);
                anchor.put("mono_ms", t0 + (t1 - t0) / 2);
                anchor.put("boot_ms", System.currentTimeMillis()
                        - SystemClock.elapsedRealtime());
                queue.setMeta("anchor", anchor.toString());
            }
            queue.setMeta("last_error", "");
            return summary(true, applied, conflicts, expired, null);
        } catch (Exception e) {
            queue.setMeta("last_error", "sync: " + e.getMessage());
            return summary(false, 0, 0, expired, e.getMessage());
        }
    }

    private static String summary(boolean ok, int applied, int conflicts, int expired,
                                  String error) {
        try {
            JSONObject o = new JSONObject();
            o.put("ok", ok);
            o.put("applied", applied);
            o.put("conflicts", conflicts);
            o.put("expired", expired);
            o.put("error", error == null ? JSONObject.NULL : error);
            return o.toString();
        } catch (Exception e) {
            return "{\"ok\":" + ok + "}";
        }
    }

    private static String escape(String value) {
        return value == null ? "" : value.replace("\\", "\\\\").replace("\"", "\\\"");
    }

    private static class Resp {
        int code;
        String body;
    }

    private static Resp request(String method, String url, String body, String cookie)
            throws Exception {
        String currentMethod = method;
        String currentBody = body;
        String currentUrl = url;
        for (int hop = 0; hop < 4; hop++) {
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
                conn.setConnectTimeout(4000);
                conn.setReadTimeout(8000);
                conn.setRequestProperty("Accept", "application/json");
                String cookieHeader = CookieManager.getInstance().getCookie(currentUrl);
                if (cookieHeader == null || cookieHeader.isEmpty()) cookieHeader = cookie;
                if (cookieHeader != null && !cookieHeader.isEmpty()) {
                    conn.setRequestProperty("Cookie", cookieHeader);
                }
                if ("POST".equals(currentMethod)) {
                    conn.setDoOutput(true);
                    conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                    byte[] data = currentBody == null ? new byte[0] : currentBody.getBytes("UTF-8");
                    OutputStream out = conn.getOutputStream();
                    out.write(data);
                    out.close();
                }
                int code = conn.getResponseCode();
                String location = conn.getHeaderField("Location");
                if (location != null && hop < 3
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
                InputStream in = r.code >= 400 ? conn.getErrorStream() : conn.getInputStream();
                r.body = readAll(in);
                return r;
            } finally {
                if (conn != null) conn.disconnect();
            }
        }
        Resp r = new Resp();
        r.code = 508;
        r.body = "";
        return r;
    }

    private static String readAll(InputStream in) throws Exception {
        if (in == null) return "";
        BufferedReader reader = new BufferedReader(new InputStreamReader(in, "UTF-8"));
        StringBuilder sb = new StringBuilder();
        String line;
        while ((line = reader.readLine()) != null) {
            sb.append(line).append('\n');
        }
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
