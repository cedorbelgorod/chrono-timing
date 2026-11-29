package com.chrono.timer;

import android.content.Context;
import android.content.SharedPreferences;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;

/** Последняя открытая страница хронометража — чтобы продолжить работу без сервера. */
public class OfflineSnapshot {

    private static final String FILE = "manual_snapshot.html";
    private static final String PREFS = "chrono";
    private static final long MAX_SIZE = 2 * 1024 * 1024;

    public static class Snapshot {
        public String html;
        public String baseUrl;
        public String competitionId;
        public String url;
    }

    private static File file(Context ctx) {
        return new File(ctx.getFilesDir(), FILE);
    }

    public static boolean exists(Context ctx) {
        try {
            File f = file(ctx);
            return f.exists() && f.length() > 1000;
        } catch (Exception e) {
            return false;
        }
    }

    public static void save(Context ctx, String html, String baseUrl, String competitionId,
                            String url) {
        if (html == null || html.length() < 500 || baseUrl == null || baseUrl.isEmpty()
                || competitionId == null || competitionId.isEmpty()) {
            return;
        }
        if (html.length() > MAX_SIZE) return;
        File tmp = new File(ctx.getFilesDir(), FILE + ".tmp");
        try {
            FileOutputStream out = new FileOutputStream(tmp);
            OutputStreamWriter writer = new OutputStreamWriter(out, "UTF-8");
            writer.write(html);
            writer.close();
            File target = file(ctx);
            if (target.exists()) target.delete();
            if (!tmp.renameTo(target)) {
                tmp.delete();
                return;
            }
            SharedPreferences.Editor e = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit();
            e.putString("snapshot_base", baseUrl);
            e.putString("snapshot_comp", competitionId);
            e.putString("snapshot_url", url == null ? "" : url);
            e.putLong("snapshot_time", System.currentTimeMillis());
            e.apply();
        } catch (Exception ignored) {
            tmp.delete();
        }
    }

    public static Snapshot load(Context ctx) {
        if (!exists(ctx)) return null;
        try {
            FileInputStream in = new FileInputStream(file(ctx));
            BufferedReader reader = new BufferedReader(new InputStreamReader(in, "UTF-8"));
            StringBuilder sb = new StringBuilder();
            String line;
            while ((line = reader.readLine()) != null) sb.append(line).append('\n');
            reader.close();
            SharedPreferences p = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            Snapshot s = new Snapshot();
            s.html = sb.toString();
            s.baseUrl = p.getString("snapshot_base", "");
            s.competitionId = p.getString("snapshot_comp", "");
            s.url = p.getString("snapshot_url", "");
            if (s.baseUrl.isEmpty() || s.competitionId.isEmpty()) return null;
            return s;
        } catch (Exception e) {
            return null;
        }
    }
}
