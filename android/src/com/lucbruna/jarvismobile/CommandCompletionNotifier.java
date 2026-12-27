package com.lucbruna.jarvismobile;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;

/** Posts a private notification when a remote PC command finishes in background. */
public final class CommandCompletionNotifier {
    private static final String CHANNEL_ID = "jarvis_command_completion_v1";
    private static final int NOTIFICATION_ID = 91001;

    private CommandCompletionNotifier() {}

    public static boolean notifyCompletion(Context context) {
        if (context == null) return false;
        if (Build.VERSION.SDK_INT >= 33
                && context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                    != PackageManager.PERMISSION_GRANTED) {
            return false;
        }

        NotificationManager manager =
            (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null || !manager.areNotificationsEnabled()) return false;

        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID, "Respostas do Jarvis", NotificationManager.IMPORTANCE_DEFAULT
            );
            channel.setDescription("Avisos de conclusão de comandos enviados ao Jarvis no PC.");
            manager.createNotificationChannel(channel);
        }

        Intent launchIntent = context.getPackageManager()
            .getLaunchIntentForPackage(context.getPackageName());
        PendingIntent contentIntent = null;
        if (launchIntent != null) {
            launchIntent.addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
            int flags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 23) flags |= PendingIntent.FLAG_IMMUTABLE;
            contentIntent = PendingIntent.getActivity(context, NOTIFICATION_ID, launchIntent, flags);
        }

        Notification.Builder builder = Build.VERSION.SDK_INT >= 26
            ? new Notification.Builder(context, CHANNEL_ID)
            : new Notification.Builder(context);
        builder.setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle("JARVIS — resposta pronta")
            .setContentText("O Jarvis concluiu sua solicitação no PC. Toque para voltar à conversa.")
            .setStyle(new Notification.BigTextStyle().bigText(
                "O Jarvis concluiu sua solicitação no PC. Abra o aplicativo para ver a resposta."
            ))
            .setCategory(Notification.CATEGORY_STATUS)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setAutoCancel(true);
        if (contentIntent != null) builder.setContentIntent(contentIntent);
        manager.notify(NOTIFICATION_ID, builder.build());
        return true;
    }
}
