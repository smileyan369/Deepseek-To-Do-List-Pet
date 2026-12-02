package com.deskpet.todo;

import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.text.format.DateFormat;

/** Fires the "30 minutes left" / "2 minutes left" notification. */
public class AlarmReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context ctx, Intent intent) {
        String taskId = intent.getStringExtra("taskId");
        String title = intent.getStringExtra("title");
        if (title == null || title.isEmpty()) title = "待办提醒";
        int lead = intent.getIntExtra("lead", 30);
        long dueAt = intent.getLongExtra("dueAt", 0L);

        Alarms.ensureChannel(ctx);
        NotificationManager nm =
                (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;

        Intent open = new Intent(ctx, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int reqCode = 1024 + (taskId == null ? 0 : (taskId.hashCode() & 0x3ff));
        PendingIntent content = PendingIntent.getActivity(ctx, reqCode, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        String when = dueAt > 0 ? DateFormat.format("HH:mm", dueAt).toString() : "";
        String left;
        if (lead >= 30) {
            left = "还有 30 分钟";
        } else if (lead > 0) {
            left = "还有 " + lead + " 分钟";
        } else {
            left = "到截止时间了";
        }
        String text = when.isEmpty() ? left
                : (lead > 0 ? left + "到截止时间（" + when + " 截止）"
                            : left + "（" + when + "）");

        Notification.Builder b = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(ctx, Alarms.CHANNEL)
                : new Notification.Builder(ctx);
        b.setSmallIcon(android.R.drawable.ic_popup_reminder)
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setAutoCancel(true)
                .setContentIntent(content)
                .setWhen(System.currentTimeMillis())
                .setShowWhen(true)
                .setPriority(Notification.PRIORITY_HIGH)
                .setCategory(Notification.CATEGORY_REMINDER);
        if (Build.VERSION.SDK_INT < 26) {
            b.setDefaults(Notification.DEFAULT_ALL);
        }
        int id = taskId == null ? 7 : ((taskId.hashCode() * 31 + lead) & 0x7fffffff);
        try {
            nm.notify(id, b.build());
        } catch (SecurityException ignored) {
            // notifications revoked by the user
        }
    }
}
