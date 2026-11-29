package com.chrono.timer;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;

import java.util.ArrayList;
import java.util.List;

/** Локальная очередь офлайн-отметок: переживает перезапуск приложения. */
public class OfflineQueue extends SQLiteOpenHelper {

    private static final String DB_NAME = "chrono_offline.db";
    private static final int DB_VERSION = 1;

    public static class Event {
        public long id;
        public String uuid;
        public String payload;
    }

    public OfflineQueue(Context context) {
        super(context, DB_NAME, null, DB_VERSION);
    }

    @Override
    public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE events (" +
                "id INTEGER PRIMARY KEY AUTOINCREMENT," +
                "uuid TEXT NOT NULL UNIQUE," +
                "payload TEXT NOT NULL," +
                "status TEXT NOT NULL DEFAULT 'queued'," +
                "detail TEXT," +
                "created_ms INTEGER NOT NULL," +
                "sent_ms INTEGER)");
        db.execSQL("CREATE INDEX idx_events_status ON events (status, id)");
        db.execSQL("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)");
    }

    @Override
    public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) {
        // схема пока одна; при изменении — аккуратная миграция
    }

    public long add(String uuid, String payload, long createdMs) {
        ContentValues v = new ContentValues();
        v.put("uuid", uuid);
        v.put("payload", payload);
        v.put("status", "queued");
        v.put("created_ms", createdMs);
        return getWritableDatabase().insert("events", null, v);
    }

    public List<Event> pending(int limit) {
        List<Event> out = new ArrayList<Event>();
        Cursor c = getReadableDatabase().query(
                "events", new String[]{"id", "uuid", "payload"},
                "status = ?", new String[]{"queued"}, null, null, "id ASC", String.valueOf(limit));
        try {
            while (c.moveToNext()) {
                Event e = new Event();
                e.id = c.getLong(0);
                e.uuid = c.getString(1);
                e.payload = c.getString(2);
                out.add(e);
            }
        } finally {
            c.close();
        }
        return out;
    }

    public int countByStatus(String status) {
        Cursor c = getReadableDatabase().rawQuery(
                "SELECT COUNT(*) FROM events WHERE status = ?", new String[]{status});
        try {
            return c.moveToFirst() ? c.getInt(0) : 0;
        } finally {
            c.close();
        }
    }

    public void markSent(long id) {
        getWritableDatabase().delete("events", "id = ?", new String[]{String.valueOf(id)});
    }

    public void markStatus(long id, String status, String detail) {
        ContentValues v = new ContentValues();
        v.put("status", status);
        v.put("detail", detail);
        v.put("sent_ms", System.currentTimeMillis());
        getWritableDatabase().update("events", v, "id = ?", new String[]{String.valueOf(id)});
    }

    /** События старше срока жизни (3 часа) помечаем expired и больше не отправляем. */
    public int purgeExpired(long maxAgeMs) {
        long cutoff = System.currentTimeMillis() - maxAgeMs;
        Cursor c = getReadableDatabase().rawQuery(
                "SELECT COUNT(*) FROM events WHERE status = 'queued' AND created_ms < ?",
                new String[]{String.valueOf(cutoff)});
        int count = 0;
        try {
            if (c.moveToFirst()) count = c.getInt(0);
        } finally {
            c.close();
        }
        if (count > 0) {
            ContentValues v = new ContentValues();
            v.put("status", "expired");
            v.put("detail", "срок хранения истёк");
            getWritableDatabase().update("events", v,
                    "status = 'queued' AND created_ms < ?", new String[]{String.valueOf(cutoff)});
        }
        return count;
    }

    public void setMeta(String key, String value) {
        ContentValues v = new ContentValues();
        v.put("key", key);
        v.put("value", value);
        getWritableDatabase().insertWithOnConflict("meta", null, v, SQLiteDatabase.CONFLICT_REPLACE);
    }

    public String getMeta(String key) {
        Cursor c = getReadableDatabase().query(
                "meta", new String[]{"value"}, "key = ?", new String[]{key}, null, null, null);
        try {
            return c.moveToFirst() ? c.getString(0) : null;
        } finally {
            c.close();
        }
    }
}
