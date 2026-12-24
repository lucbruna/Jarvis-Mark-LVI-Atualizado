package com.lucbruna.jarvismobile;

import android.app.AlarmManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;

import java.util.Map;

public class ReminderBootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (!Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) return;
        AlarmManager alarms = (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        SharedPreferences prefs = context.getSharedPreferences(ReminderReceiver.PREFS, Context.MODE_PRIVATE);
        for (Map.Entry<String, ?> entry : prefs.getAll().entrySet()) {
            if (!(entry.getValue() instanceof String)) continue;
            try {
                int id = Integer.parseInt(entry.getKey());
                String[] parts = ((String) entry.getValue()).split("\\|", 2);
                if (parts.length != 2) continue;
                long triggerAt = Long.parseLong(parts[0]);
                if (triggerAt <= System.currentTimeMillis()) {
                    prefs.edit().remove(entry.getKey()).apply();
                    continue;
                }
                alarms.setAndAllowWhileIdle(
                    AlarmManager.RTC_WAKEUP,
                    triggerAt,
                    ReminderReceiver.pendingIntent(context, id, parts[1])
                );
            } catch (NumberFormatException ignored) {
                prefs.edit().remove(entry.getKey()).apply();
            }
        }
    }
}
