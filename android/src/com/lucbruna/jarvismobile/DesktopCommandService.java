package com.lucbruna.jarvismobile;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

/**
 * Short-lived foreground service protecting an explicitly requested PC command.
 * It does not execute commands itself; it keeps the Android process at foreground
 * importance while the existing Python worker waits for the desktop response.
 */
public final class DesktopCommandService extends Service {
    private static final String CHANNEL_ID = "jarvis_desktop_task_v1";
    private static final int NOTIFICATION_ID = 91002;

    public static boolean start(Context context) {
        if (context == null) return false;
        try {
            Intent intent = new Intent(context, DesktopCommandService.class);
            if (Build.VERSION.SDK_INT >= 26) {
                context.startForegroundService(intent);
            } else {
                context.startService(intent);
            }
            return true;
        } catch (RuntimeException exception) {
            return false;
        }
    }

    public static void stop(Context context) {
        if (context == null) return;
        try {
            context.stopService(new Intent(context, DesktopCommandService.class));
        } catch (RuntimeException ignored) {
            // The service may already have stopped after an OS lifecycle event.
        }
    }

    @Override
    public void onCreate() {
        super.onCreate();
        NotificationManager manager =
            (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager != null && Build.VERSION.SDK_INT >= 26) {
            NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID, "Tarefas do Jarvis no PC", NotificationManager.IMPORTANCE_LOW
            );
            channel.setDescription("Indica quando o Jarvis está aguardando uma tarefa no PC.");
            channel.setShowBadge(false);
            manager.createNotificationChannel(channel);
        }
        startForegroundCompat();
    }

    private void startForegroundCompat() {
        Intent launchIntent = getPackageManager().getLaunchIntentForPackage(getPackageName());
        PendingIntent contentIntent = null;
        if (launchIntent != null) {
            launchIntent.addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
            int flags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 23) flags |= PendingIntent.FLAG_IMMUTABLE;
            contentIntent = PendingIntent.getActivity(this, NOTIFICATION_ID, launchIntent, flags);
        }

        Notification.Builder builder = Build.VERSION.SDK_INT >= 26
            ? new Notification.Builder(this, CHANNEL_ID)
            : new Notification.Builder(this);
        builder.setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle("JARVIS • tarefa em andamento")
            .setContentText("Aguardando a resposta do Jarvis no computador.")
            .setCategory(Notification.CATEGORY_SERVICE)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setOngoing(true)
            .setOnlyAlertOnce(true);
        if (contentIntent != null) builder.setContentIntent(contentIntent);

        Notification notification = builder.build();
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(
                NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
            );
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        // onCreate already promoted the service before returning to the caller.
        return START_NOT_STICKY;
    }

    @Override
    public void onDestroy() {
        stopForeground(true);
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
