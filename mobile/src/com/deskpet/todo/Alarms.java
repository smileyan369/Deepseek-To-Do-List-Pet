package com.deskpet.todo;

import android.app.AlarmManager;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;

import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * Two reminders per task: 30 minutes before the deadline and 2 minutes before it.
 * The request codes are remembered so a reschedule can cancel exactly what it made.
 */
public class Alarms {
    public static final String CHANNEL = "reminder";
    public static final long LEAD_LONG = 30L * 60 * 1000;
    public static final long LEAD_SHORT = 2L * 60 * 1000;
    public static final long LEAD_EXACT = 0L;
    private static final String KEY_IDS = "alarm_ids";
    private static final String KEY_PLAN = "alarm_plan_v3";

    public static void ensureChannel(Context ctx) {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager nm =
                (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;
        NotificationChannel ch = new NotificationChannel(
                CHANNEL, "待办提醒", NotificationManager.IMPORTANCE_HIGH);
        ch.setDescription("任务截止前的提醒");
        ch.enableVibration(true);
        ch.setShowBadge(true);
        nm.createNotificationChannel(ch);
    }

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("deskpet", Context.MODE_PRIVATE);
    }

    public static void cancelAll(Context ctx) {
        AlarmManager am = (AlarmManager) ctx.getSystemService(Context.ALARM_SERVICE);
        Set<String> ids = prefs(ctx).getStringSet(KEY_IDS, new HashSet<String>());
        if (am != null) {
            for (String s : ids) {
                try {
                    int code = Integer.parseInt(s);
                    Intent i = new Intent(ctx, AlarmReceiver.class);
                    PendingIntent pi = PendingIntent.getBroadcast(ctx, code, i,
                            PendingIntent.FLAG_NO_CREATE | PendingIntent.FLAG_IMMUTABLE);
                    if (pi != null) {
                        am.cancel(pi);
                        pi.cancel();
                    }
                } catch (Exception ignored) {
                    // a stale code only costs one orphan alarm
                }
            }
        }
        prefs(ctx).edit().putStringSet(KEY_IDS, new HashSet<String>()).apply();
    }

    public static void rescheduleAll(Context ctx) {
        rescheduleAll(ctx, false);
    }

    /**
     * Recompute every alarm.
     *
     * The foreground sync calls this every ten seconds, so an unchanged plan is
     * skipped outright; `force` is for the cases where the stored plan no longer
     * matches reality - a reboot wiped the alarms, or the app was force-stopped.
     */
    public static void rescheduleAll(Context ctx, boolean force) {
        ensureChannel(ctx);
        List<Task> tasks = new Store(ctx).pending();
        String plan = planSignature(tasks);
        if (!force && plan.equals(prefs(ctx).getString(KEY_PLAN, ""))) return;
        cancelAll(ctx);
        Set<String> codes = new HashSet<>();
        long now = System.currentTimeMillis();
        for (Task t : tasks) {
            if (t.dueAt <= 0) continue;
            schedule(ctx, t, t.dueAt - LEAD_LONG, 30, codes, now);
            schedule(ctx, t, t.dueAt - LEAD_SHORT, 2, codes, now);
            schedule(ctx, t, t.dueAt - LEAD_EXACT, 0, codes, now);   // 刚好到点
        }
        prefs(ctx).edit().putStringSet(KEY_IDS, codes).putString(KEY_PLAN, plan).apply();
    }

    private static String planSignature(List<Task> tasks) {
        StringBuilder builder = new StringBuilder();
        for (Task t : tasks) {
            if (t.dueAt <= 0) continue;
            builder.append(t.id).append('@').append(t.dueAt).append(';');
        }
        return builder.toString();
    }

    private static void schedule(Context ctx, Task t, long at, int lead,
                                 Set<String> codes, long now) {
        if (at <= now) return;
        int code = (t.id + "#" + lead).hashCode() & 0x7fffffff;
        Intent i = new Intent(ctx, AlarmReceiver.class);
        i.putExtra("taskId", t.id);
        i.putExtra("title", t.title);
        i.putExtra("lead", lead);
        i.putExtra("dueAt", t.dueAt);
        PendingIntent pi = PendingIntent.getBroadcast(ctx, code, i,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        AlarmManager am = (AlarmManager) ctx.getSystemService(Context.ALARM_SERVICE);
        if (am == null) return;
        try {
            if (Build.VERSION.SDK_INT >= 31 && !am.canScheduleExactAlarms()) {
                // No "Alarms & reminders" permission: still deliver, just not to the second.
                am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, pi);
            } else if (Build.VERSION.SDK_INT >= 23) {
                am.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, pi);
            } else {
                am.setExact(AlarmManager.RTC_WAKEUP, at, pi);
            }
            codes.add(String.valueOf(code));
        } catch (Exception e) {
            try {
                am.set(AlarmManager.RTC_WAKEUP, at, pi);
                codes.add(String.valueOf(code));
            } catch (Exception ignored) {
                // nothing else to try
            }
        }
    }
}
