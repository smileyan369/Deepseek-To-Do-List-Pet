package com.deskpet.todo;

import org.json.JSONException;
import org.json.JSONObject;

import java.util.UUID;

/** One task. Mirrors the desktop pet's model, plus timestamps for two-way sync. */
public class Task {
    public String id = "";
    public String title = "";
    public long dueAt = 0L;       // epoch ms, 0 = no deadline
    public int prio = 2;          // 1 = 高, 2 = 中, 3 = 低
    public long updatedAt = 0L;
    public boolean done = false;
    public boolean deleted = false;   // tombstone, kept so a delete can travel

    public Task() {}

    public static Task create(String title, long dueAt, int prio) {
        Task t = new Task();
        t.id = UUID.randomUUID().toString();
        t.title = title;
        t.dueAt = dueAt;
        t.prio = prio;
        t.updatedAt = System.currentTimeMillis();
        return t;
    }

    public boolean pending() {
        return !done && !deleted;
    }

    public JSONObject toJson() {
        JSONObject o = new JSONObject();
        try {
            o.put("id", id);
            o.put("title", title);
            o.put("dueAt", dueAt);
            o.put("prio", prio);
            o.put("updatedAt", updatedAt);
            o.put("done", done);
            o.put("deleted", deleted);
        } catch (JSONException ignored) {
            // every value above is a primitive; this cannot happen
        }
        return o;
    }

    public static Task fromJson(JSONObject o) {
        Task t = new Task();
        t.id = o.optString("id", "");
        t.title = o.optString("title", "");
        t.dueAt = o.optLong("dueAt", 0L);
        t.prio = o.optInt("prio", 2);
        t.updatedAt = o.optLong("updatedAt", 0L);
        t.done = o.optBoolean("done", false);
        t.deleted = o.optBoolean("deleted", false);
        return t;
    }

    public static int clampPrio(int p) {
        return p < 1 ? 1 : (p > 5 ? 5 : p);
    }

    private static final String[] LABELS = {"最重要", "重要", "普通", "次要", "最低"};

    public static String prioLabel(int p) {
        return LABELS[clampPrio(p) - 1];
    }
}
