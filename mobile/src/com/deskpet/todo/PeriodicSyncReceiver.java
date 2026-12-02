package com.deskpet.todo;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Every two hours, even when the app is closed: pull/push once. */
public class PeriodicSyncReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context ctx, Intent intent) {
        final Context app = ctx.getApplicationContext();
        final PendingResult result = goAsync();
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    Sync.runOnce(app);
                    Notify.updateOngoing(app);
                } catch (Exception ignored) {
                    // offline or PC asleep; the next trigger retries
                } finally {
                    result.finish();
                }
            }
        }, "deskpet-periodic-sync").start();
    }
}
