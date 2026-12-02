package com.deskpet.todo;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.os.Handler;
import android.os.Looper;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Talks to the desktop pet's LAN sync server. */
public class Sync {
    public interface Callback {
        void done(boolean ok, String message);
    }

    public static void background(final Context ctx, final Callback cb) {
        final Context app = ctx.getApplicationContext();
        new Thread(new Runnable() {
            @Override
            public void run() {
                final boolean[] ok = new boolean[]{false};
                final String[] msg = new String[]{""};
                try {
                    msg[0] = runOnce(app);
                    ok[0] = true;
                } catch (Exception e) {
                    msg[0] = e.getMessage() == null ? e.toString() : e.getMessage();
                }
                if (cb != null) {
                    new Handler(Looper.getMainLooper()).post(new Runnable() {
                        @Override
                        public void run() {
                            cb.done(ok[0], msg[0]);
                        }
                    });
                }
            }
        }, "deskpet-sync").start();
    }

    /**
     * One round trip: send every local task, receive the merged list, store it.
     *
     * Two addresses are tried in order. On the home WiFi the short LAN address
     * answers first; away from it the same server is reachable through its
     * Tailscale address, so the phone keeps syncing on mobile data.
     */
    public static String runOnce(Context ctx) throws Exception {
        Store store = new Store(ctx);
        java.util.List<String> candidates = new java.util.ArrayList<>();
        addCandidate(candidates, store.lastGoodUrl());   // usually the right one
        addCandidate(candidates, store.serverUrl());
        addCandidate(candidates, store.fallbackUrl());

        Exception first = null;
        for (String candidate : candidates) {
            try {
                String result = doSync(ctx, store, normalize(candidate));
                store.setLastGoodUrl(candidate.trim());
                return result;
            } catch (Exception error) {
                if (first == null) first = error;
            }
        }
        if (candidates.isEmpty()) {
            throw new IllegalStateException("还没填同步地址（设置里填电脑的 IP，端口不写默认 8765）");
        }
        throw first;
    }

    private static void addCandidate(java.util.List<String> list, String raw) {
        if (raw == null) return;
        String value = raw.trim();
        if (value.isEmpty() || list.contains(value)) return;
        list.add(value);
    }

    /** Accepts "1.2.3.4", "1.2.3.4:8765", "host" or a full http(s) URL. */
    private static String normalize(String raw) {
        String base = raw.trim();
        if (!base.startsWith("http")) base = "http://" + base;
        while (base.endsWith("/")) base = base.substring(0, base.length() - 1);

        int scheme = base.indexOf("://");
        if (scheme < 0) return base;
        String rest = base.substring(scheme + 3);
        int slash = rest.indexOf('/');
        String authority = slash >= 0 ? rest.substring(0, slash) : rest;
        String tail = slash >= 0 ? rest.substring(slash) : "";

        boolean hasPort;
        if (authority.startsWith("[")) {
            int close = authority.indexOf(']');
            hasPort = close >= 0 && authority.indexOf(':', close) > close;
        } else {
            hasPort = authority.contains(":");
        }
        // A bare address means the LAN/Tailscale server: plain http on 8765.
        // An https URL keeps its default 443 (a tunnel domain, for example).
        if (!hasPort && base.startsWith("http://")) {
            authority = authority + ":8765";
        }
        return base.substring(0, scheme + 3) + authority + tail;
    }

    private static String doSync(Context ctx, Store store, String base) throws Exception {

        JSONArray tasks = new JSONArray();
        for (Task t : store.all()) tasks.put(t.toJson());
        JSONObject body = new JSONObject();
        body.put("tasks", tasks);
        // Tells the PC this phone speaks the real 1..5 scale instead of the
        // legacy three levels, so priority survives the round trip intact.
        body.put("prioScale", 5);
        body.put("client", "android");
        body.put("clientTime", System.currentTimeMillis());

        HttpURLConnection conn = (HttpURLConnection) new URL(base + "/sync").openConnection();
        conn.setConnectTimeout(4000);
        conn.setReadTimeout(10000);
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        conn.setRequestProperty("X-Pet-Token", store.token());
        OutputStream os = conn.getOutputStream();
        os.write(body.toString().getBytes("UTF-8"));
        os.close();

        int code = conn.getResponseCode();
        InputStream is = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
        StringBuilder sb = new StringBuilder();
        if (is != null) {
            BufferedReader br = new BufferedReader(new InputStreamReader(is, "UTF-8"));
            String line;
            while ((line = br.readLine()) != null) sb.append(line);
            br.close();
        }
        conn.disconnect();
        if (code != 200) {
            throw new IllegalStateException("电脑返回 " + code + "：" + cut(sb.toString()));
        }

        JSONObject resp = new JSONObject(sb.toString());
        JSONArray merged = resp.optJSONArray("tasks");
        if (merged == null) throw new IllegalStateException("电脑没有返回任务列表");

        List<Task> incoming = new ArrayList<>();
        for (int i = 0; i < merged.length(); i++) incoming.add(Task.fromJson(merged.getJSONObject(i)));

        // The server merges by last-write-wins, so its answer wins; a local task
        // uploaded a moment ago but not echoed back is still kept.
        Map<String, Task> byId = new HashMap<>();
        for (Task t : incoming) byId.put(t.id, t);
        for (Task local : store.all()) {
            Task remote = byId.get(local.id);
            if (remote == null || local.updatedAt > remote.updatedAt) byId.put(local.id, local);
        }
        store.writeAll(new ArrayList<>(byId.values()));
        // The server has just acknowledged everything we sent, so a completed
        // task no longer needs a local record.
        store.dropCompleted();
        Alarms.rescheduleAll(ctx);
        store.setLastSync(nowStamp());

        int pending = 0;
        for (Task t : byId.values()) if (t.pending()) pending++;
        return "已同步，未完成 " + pending + " 条";
    }

    public static void schedulePeriodic(Context ctx) {
        AlarmManager am = (AlarmManager) ctx.getSystemService(Context.ALARM_SERVICE);
        if (am == null) return;
        Intent i = new Intent(ctx, PeriodicSyncReceiver.class);
        PendingIntent pi = PendingIntent.getBroadcast(ctx, 4321, i,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        long every = 2L * 3600 * 1000;
        try {
            am.setInexactRepeating(AlarmManager.RTC, System.currentTimeMillis() + every, every, pi);
        } catch (Exception ignored) {
            // repeating alarms are only a fallback; the app also syncs when opened
        }
    }

    private static String nowStamp() {
        return new java.text.SimpleDateFormat("MM-dd HH:mm", java.util.Locale.CHINA)
                .format(new java.util.Date());
    }

    private static String cut(String text) {
        if (text == null) return "";
        return text.length() > 120 ? text.substring(0, 120) : text;
    }
}
