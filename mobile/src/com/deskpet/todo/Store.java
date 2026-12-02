package com.deskpet.todo;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONArray;

import java.util.ArrayList;
import java.util.List;

/** Local store: one JSON array in SharedPreferences. Small, atomic, no migrations. */
public class Store {
    private static final String PREFS = "deskpet";
    private static final String KEY_TASKS = "tasks";

    // Empty by default: open 手机同步 on the computer, then fill the address and
    // token shown there into 设置. Never commit a real address or token here.
    private static final String DEFAULT_SERVER = "";
    private static final String DEFAULT_FALLBACK = "";
    private static final String DEFAULT_TOKEN = "";
    private static final long TOMBSTONE_KEEP_MS = 30L * 24 * 3600 * 1000;

    private final Context ctx;

    public Store(Context c) {
        this.ctx = c.getApplicationContext();
    }

    private SharedPreferences prefs() {
        return ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    public synchronized List<Task> all() {
        List<Task> out = new ArrayList<>();
        String raw = prefs().getString(KEY_TASKS, "");
        if (raw == null || raw.isEmpty()) return out;
        try {
            JSONArray arr = new JSONArray(raw);
            for (int i = 0; i < arr.length(); i++) {
                out.add(Task.fromJson(arr.getJSONObject(i)));
            }
        } catch (Exception ignored) {
            // a corrupt blob must not take the app down; the next sync refills it
        }
        return out;
    }

    public synchronized void writeAll(List<Task> tasks) {
        JSONArray arr = new JSONArray();
        long cutoff = System.currentTimeMillis() - TOMBSTONE_KEEP_MS;
        for (Task t : tasks) {
            if (t.deleted && t.updatedAt < cutoff) continue;
            arr.put(t.toJson());
        }
        prefs().edit().putString(KEY_TASKS, arr.toString()).apply();
    }

    public synchronized List<Task> pending() {
        List<Task> out = new ArrayList<>();
        for (Task t : all()) if (t.pending()) out.add(t);
        return out;
    }

    public synchronized Task find(String id) {
        for (Task t : all()) if (t.id.equals(id)) return t;
        return null;
    }

    public synchronized void upsert(Task task) {
        task.updatedAt = System.currentTimeMillis();
        List<Task> list = all();
        boolean hit = false;
        for (int i = 0; i < list.size(); i++) {
            if (list.get(i).id.equals(task.id)) {
                list.set(i, task);
                hit = true;
                break;
            }
        }
        if (!hit) list.add(task);
        writeAll(list);
    }

    /**
     * Forget任务 that are already done.
     *
     * 完成的任务只需要在同步中当一次信号，电脑收到后就可以删掉；
     * 一直留着只会让“本地 N 条”越滚越大。
     */
    public synchronized void dropCompleted() {
        List<Task> keep = new ArrayList<>();
        for (Task task : all()) {
            if (!task.done) keep.add(task);
        }
        writeAll(keep);
    }

    public synchronized void finish(String id) {
        Task t = find(id);
        if (t == null) return;
        t.done = true;
        t.updatedAt = System.currentTimeMillis();
        upsert(t);
    }

    public synchronized void remove(String id) {
        Task t = find(id);
        if (t == null) return;
        t.deleted = true;
        t.updatedAt = System.currentTimeMillis();
        upsert(t);
    }

    public String serverUrl() {
        return prefs().getString("server", DEFAULT_SERVER);
    }

    public void setServerUrl(String value) {
        prefs().edit().putString("server", value).apply();
    }

    public String lastGoodUrl() {
        return prefs().getString("last_good", "");
    }

    public void setLastGoodUrl(String value) {
        prefs().edit().putString("last_good", value).apply();
    }

    public String fallbackUrl() {
        return prefs().getString("fallback", DEFAULT_FALLBACK);
    }

    public void setFallbackUrl(String value) {
        prefs().edit().putString("fallback", value).apply();
    }

    public String token() {
        return prefs().getString("token", DEFAULT_TOKEN);
    }

    public void setToken(String value) {
        prefs().edit().putString("token", value).apply();
    }

    public String lastSync() {
        return prefs().getString("last_sync", "");
    }

    public void setLastSync(String value) {
        prefs().edit().putString("last_sync", value).apply();
    }
}
