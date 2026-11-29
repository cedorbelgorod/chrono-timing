package com.chrono.timer;

import android.app.Activity;
import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.provider.Settings;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;

import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.UUID;

/**
 * Мост для страницы хронометража в WebView.
 * JS кладёт отметки в локальную очередь, когда сеть недоступна.
 */
public class OfflineBridge {

    private final Activity activity;
    private final WebView web;
    private final OfflineQueue queue;
    private final String deviceId;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private volatile String baseUrl;
    private volatile String competitionId = "";

    private static long bootMs() {
        return System.currentTimeMillis() - SystemClock.elapsedRealtime();
    }

    private final Runnable anchorTick = new Runnable() {
        public void run() {
            if (baseUrl != null && !baseUrl.isEmpty()) refreshAnchor();
            handler.postDelayed(this, 30000);
        }
    };

    private final Runnable tick = new Runnable() {
        public void run() {
            if (baseUrl != null && !competitionId.isEmpty()
                    && queue.countByStatus("queued", competitionId) > 0) {
                triggerSync();
            }
            handler.postDelayed(this, 15000);
        }
    };

    public OfflineBridge(Activity activity, WebView web, OfflineQueue queue) {
        this.activity = activity;
        this.web = web;
        this.queue = queue;
        this.deviceId = resolveDeviceId(activity);
        handler.postDelayed(tick, 15000);
        handler.postDelayed(anchorTick, 30000);
    }

    private static String resolveDeviceId(Activity activity) {
        try {
            String id = Settings.Secure.getString(activity.getContentResolver(),
                    Settings.Secure.ANDROID_ID);
            if (id != null && !id.isEmpty()) return id;
        } catch (Exception ignored) {
        }
        String id = activity.getSharedPreferences("chrono", Context.MODE_PRIVATE)
                .getString("offline_device_id", null);
        if (id == null || id.isEmpty()) {
            id = UUID.randomUUID().toString();
            activity.getSharedPreferences("chrono", Context.MODE_PRIVATE)
                    .edit().putString("offline_device_id", id).apply();
        }
        return id;
    }

    public void setBaseUrl(String baseUrl) {
        this.baseUrl = baseUrl;
    }

    @JavascriptInterface
    public void setCompetition(String competitionId) {
        this.competitionId = competitionId == null ? "" : competitionId.trim();
    }

    public void destroy() {
        handler.removeCallbacks(tick);
        handler.removeCallbacks(anchorTick);
    }

    @JavascriptInterface
    public long queueEvent(String json) {
        try {
            JSONObject src = new JSONObject(json == null ? "{}" : json);
            String raw = src.optString("raw_input", "").trim();
            if (raw.isEmpty()) return -1;
            String uuid = UUID.randomUUID().toString();
            JSONObject event = new JSONObject();
            event.put("uuid", uuid);
            event.put("raw_input", raw);
            event.put("kind", src.optString("kind", "mark"));
            event.put("created_at", new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US)
                    .format(new Date()));
            long mono = SystemClock.elapsedRealtime();
            long boot = bootMs();
            event.put("mono_ms", mono);
            event.put("boot_ms", boot);
            String anchorRaw = queue.getMeta("anchor");
            if (anchorRaw != null && !anchorRaw.isEmpty()) {
                JSONObject anchor = new JSONObject(anchorRaw);
                boolean usable = true;
                if (anchor.has("boot_ms")) {
                    long anchorBoot = anchor.optLong("boot_ms", 0);
                    if (Math.abs(anchorBoot - boot) > 5000) usable = false;
                }
                if (anchor.has("mono_ms")) {
                    long delta = mono - anchor.optLong("mono_ms", 0);
                    if (delta < -60000 || delta > 12L * 3600L * 1000L) usable = false;
                }
                if (usable) event.put("anchor", anchor);
            }
            event.put("device_id", deviceId);
            String comp = src.optString("competition_id", competitionId);
            event.put("competition_id", comp);
            long id = queue.add(uuid, event.toString(), System.currentTimeMillis(), comp);
            triggerSync();
            return id;
        } catch (Exception e) {
            return -1;
        }
    }

    @JavascriptInterface
    public String status() {
        try {
            JSONObject o = new JSONObject();
            o.put("queued", queue.countByStatus("queued", competitionId));
            o.put("conflicts", queue.countByStatus("conflict", competitionId));
            o.put("expired", queue.countByStatus("expired", competitionId));
            o.put("syncing", OfflineSync.isSyncing());
            String error = queue.getMeta("last_error");
            o.put("last_error", error == null ? JSONObject.NULL : error);
            String anchor = queue.getMeta("anchor");
            o.put("anchor", anchor == null ? JSONObject.NULL : new JSONObject(anchor));
            return o.toString();
        } catch (Exception e) {
            return "{\"queued\":0,\"conflicts\":0,\"syncing\":false}";
        }
    }

    @JavascriptInterface
    public String getAnchor() {
        String anchor = queue.getMeta("anchor");
        return anchor == null ? "{}" : anchor;
    }

    @JavascriptInterface
    public void saveSnapshot(final String html, final String url) {
        final String base = baseUrl;
        final String comp = competitionId;
        if (base == null || base.isEmpty() || comp.isEmpty()) return;
        new Thread(new Runnable() {
            public void run() {
                OfflineSnapshot.save(activity, html, base, comp, url);
            }
        }).start();
    }

    @JavascriptInterface
    public int clearAll() {
        return queue.clearAll(competitionId);
    }

    @JavascriptInterface
    public int clearOld() {
        return queue.clearOld(competitionId);
    }

    @JavascriptInterface
    public void syncNow() {
        triggerSync();
    }

    @JavascriptInterface
    public void refreshAnchor() {
        final String url = baseUrl;
        if (url == null) return;
        OfflineSync.refreshAnchor(activity, url, queue);
    }

    private void triggerSync() {
        final String url = baseUrl;
        if (url == null || competitionId.isEmpty()) return;
        OfflineSync.sync(activity, url, queue, deviceId, competitionId, new OfflineSync.Callback() {
            public void onDone(String summary) {
                final String js = "window.ChronoOffline&&window.ChronoOffline.onSyncResult&&"
                        + "window.ChronoOffline.onSyncResult(" + summary + ");";
                web.post(new Runnable() {
                    public void run() {
                        try {
                            web.evaluateJavascript(js, null);
                        } catch (Exception ignored) {
                        }
                    }
                });
                // если во время синхронизации успели нажать ещё — сразу отправляем остаток
                if (summary != null && summary.indexOf("\"ok\":true") >= 0
                        && queue.countByStatus("queued", competitionId) > 0) {
                    handler.postDelayed(new Runnable() {
                        public void run() {
                            triggerSync();
                        }
                    }, 300);
                }
            }
        });
    }
}
