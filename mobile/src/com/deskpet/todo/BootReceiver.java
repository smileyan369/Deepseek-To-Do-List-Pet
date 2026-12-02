package com.deskpet.todo;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** After a reboot or an app update: restore the alarms, then try to sync once. */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context ctx, Intent intent) {
        Context app = ctx.getApplicationContext();
        Alarms.ensureChannel(app);
        Alarms.rescheduleAll(app, true);
        Notify.updateOngoing(app);
        Sync.schedulePeriodic(app);
        Sync.background(app, null);
    }
}
