package com.lucbruna.jarvismobile;

import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;

import java.util.Map;

public class ReminderReceiver extends BroadcastReceiver {
    static final String PREFS = "jarvis_reminders";
    static final String CHANNEL = "jarvis_reminders_v1";
    static final String EXTRA_ID = "reminder_id";
    static final String EXTRA_MESSAGE = "reminder_message";

    @Override
    public void onReceive(Context context, Intent intent) {
        int id = intent.getIntExtra(EXTRA_ID, 0);
        String message = intent.getStringExtra(EXTRA_MESSAGE);
        if (id <= 0 || message == null) return;

        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel channel = new NotificationChannel(
                CHANNEL, "Lembretes do Jarvis", NotificationManager.IMPORTANCE_DEFAULT
            );
            manager.createNotificationChannel(channel);
        }
        Notification.Builder builder = Build.VERSION.SDK_INT >= 26
            ? new Notification.Builder(context, CHANNEL)
            : new Notification.Builder(context);
        builder.setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle("JARVIS — Lembrete")
            .setContentText(message)
            .setStyle(new Notification.BigTextStyle().bigText(message))
            .setAutoCancel(true);
        manager.notify(id, builder.build());

        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        prefs.edit().remove(String.valueOf(id)).apply();
    }

    static PendingIntent pendingIntent(Context context, int id, String message) {
        Intent intent = new Intent(context, ReminderReceiver.class);
        intent.putExtra(EXTRA_ID, id);
        intent.putExtra(EXTRA_MESSAGE, message);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 23) flags |= PendingIntent.FLAG_IMMUTABLE;
        return PendingIntent.getBroadcast(context, id, intent, flags);
    }

    public static void schedule(Context context, int id, long triggerAt, String message) {
        AlarmManager alarms = (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        alarms.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerAt, pendingIntent(context, id, message));
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putString(String.valueOf(id), triggerAt + "|" + message).apply();
    }

    public static void cancel(Context context, int id) {
        AlarmManager alarms = (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        alarms.cancel(pendingIntent(context, id, ""));
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().remove(String.valueOf(id)).apply();
    }
}
