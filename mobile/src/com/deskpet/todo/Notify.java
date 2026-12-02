package com.deskpet.todo;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

import java.text.SimpleDateFormat;
import java.util.Calendar;
import java.util.Date;
import java.util.List;
import java.util.Locale;

/**
 * Notification channels plus the pinned "next up" card.
 *
 * The pinned card answers "what is due next" without opening the app. It is an
 * ongoing notification, so the system keeps it at the top of the shade and the
 * user cannot swipe it away by accident. Its text uses an absolute time instead
 * of a countdown, so it stays correct between updates.
 */
public class Notify {
    // New id on purpose: an existing channel keeps its old importance forever.
    public static final String CHANNEL_STATUS = "status_v2";
    public static final int ONGOING_ID = 1001;
    private static final int MAX_LINES = 4;

    public static void ensureChannels(Context ctx) {
        Alarms.ensureChannel(ctx);
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager manager =
                (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null) return;
        NotificationChannel status = new NotificationChannel(
                CHANNEL_STATUS, "下一件待办", NotificationManager.IMPORTANCE_DEFAULT);
        status.setDescription("常驻显示最近要截止的一件事，不响不震");
        status.setShowBadge(false);
        status.setShowBadge(false);
        status.enableVibration(false);
        status.setSound(null, null);
        status.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
        manager.createNotificationChannel(status);
    }

    /** Repaint the pinned notification. Silent, ongoing, opens the app on tap. */
    public static void updateOngoing(Context ctx) {
        ensureChannels(ctx);
        NotificationManager manager =
                (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null) return;

        List<Task> pending = new Store(ctx).pending();
        long now = System.currentTimeMillis();
        Task next = null;
        int overdue = 0;
        for (Task task : pending) {
            if (task.dueAt <= 0) continue;
            if (task.dueAt <= now) {
                overdue++;
                continue;
            }
            if (next == null || task.dueAt < next.dueAt) next = task;
        }

        Intent open = new Intent(ctx, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent content = PendingIntent.getActivity(ctx, 2001, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        // Upcoming tasks, soonest first, for the expanded view.
        java.util.List<Task> upcoming = new java.util.ArrayList<>();
        for (Task task : pending) {
            if (task.dueAt > now) upcoming.add(task);
        }
        java.util.Collections.sort(upcoming, new java.util.Comparator<Task>() {
            @Override
            public int compare(Task a, Task b) {
                return Long.compare(a.dueAt, b.dueAt);
            }
        });

        StringBuilder schedule = new StringBuilder();
        for (int i = 0; i < upcoming.size() && i < MAX_LINES; i++) {
            Task task = upcoming.get(i);
            schedule.append(whenText(task.dueAt))
                    .append("  ")
                    .append(task.title.length() > 24
                            ? task.title.substring(0, 24) + "…"
                            : task.title)
                    .append('\n');
        }
        int rest = upcoming.size() - Math.min(upcoming.size(), MAX_LINES);
        if (rest > 0) schedule.append("… 还有 ").append(rest).append(" 条").append('\n');
        if (schedule.length() == 0) {
            schedule.append(pending.isEmpty()
                    ? "点开记一条"
                    : pending.size() + " 条待办，都没设截止时间");
        } else {
            schedule.append("共 ").append(pending.size()).append(" 条未完成");
            if (overdue > 0) schedule.append("，").append(overdue).append(" 条已过期");
        }

        String title;
        String text;
        if (next == null) {
            title = "没有要截止的事";
            text = pending.isEmpty() ? "点开记一条" : pending.size() + " 条待办，都没设截止时间";
        } else {
            title = next.title;
            text = whenText(next.dueAt) + " 截止";
            if (pending.size() > 1) text += " · 共 " + pending.size() + " 条未完成";
            if (overdue > 0) text += " · " + overdue + " 条已过期";
        }

        Notification.Builder builder = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(ctx, CHANNEL_STATUS)
                : new Notification.Builder(ctx);
        Intent openList = new Intent(ctx, MainActivity.class);
        openList.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent seeAll = PendingIntent.getActivity(ctx, 2002, openList,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        builder.setSmallIcon(android.R.drawable.ic_popup_reminder)
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle()
                        .setBigContentTitle(title)
                        .bigText(schedule.toString().trim()))
                .setContentIntent(content)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setShowWhen(false)
                .setCategory(Notification.CATEGORY_STATUS)
                .setPriority(Notification.PRIORITY_DEFAULT)
                .addAction(new Notification.Action.Builder(
                        android.R.drawable.ic_menu_sort_by_size, "查看全部", seeAll).build());
        if (Build.VERSION.SDK_INT < 26) {
            builder.setDefaults(0);
        }
        try {
            manager.notify(ONGOING_ID, builder.build());
        } catch (SecurityException ignored) {
            // notifications revoked by the user
        }
    }

    private static String whenText(long dueAt) {
        Calendar due = Calendar.getInstance();
        due.setTimeInMillis(dueAt);
        Calendar today = Calendar.getInstance();
        boolean sameDay = due.get(Calendar.YEAR) == today.get(Calendar.YEAR)
                && due.get(Calendar.DAY_OF_YEAR) == today.get(Calendar.DAY_OF_YEAR);
        String time = new SimpleDateFormat("HH:mm", Locale.CHINA).format(new Date(dueAt));
        if (sameDay) return "今天 " + time;
        return new SimpleDateFormat("MM-dd HH:mm", Locale.CHINA).format(new Date(dueAt));
    }
}
