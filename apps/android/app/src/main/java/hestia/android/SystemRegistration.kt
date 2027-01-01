package hestia.android

import android.Manifest
import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.SystemClock
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import java.io.File

private const val FIRE = "hestia.android.M5D_FIRE"
internal const val M5D_CHANNEL = "m5d_isolated_reminder_visible"

/** Android's alarm queue is the execution source; the app journal is its recovery proof. */
internal class AndroidSystemAlarm(private val context: Context) : SystemAlarm {
    private val manager = context.getSystemService(AlarmManager::class.java)

    override fun readiness(): AlarmReadiness = AlarmReadiness(
        exact = Build.VERSION.SDK_INT < 31 || manager.canScheduleExactAlarms(),
        notifications = NotificationManagerCompat.from(context).areNotificationsEnabled() &&
            (Build.VERSION.SDK_INT < 33 || ContextCompat.checkSelfPermission(
                context, Manifest.permission.POST_NOTIFICATIONS
            ) == PackageManager.PERMISSION_GRANTED),
    )

    override fun schedule(event: CoreEvent, registrationId: String) {
        check(readiness().let { it.exact && it.notifications }) { "system_permission_missing" }
        check(event.phase in setOf("yielded", "phone_active", "phone_verified") &&
            !event.obsolete && !event.closed && event.registrationId in setOf(null, registrationId))
        check(System.currentTimeMillis() / 1000 < event.validUntil) { "registration_expired" }
        val trigger = intent(registrationId, event.stamp)
        manager.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, event.due * 1000, trigger)
    }

    override fun cancel(registrationId: String) {
        manager.cancel(intent(registrationId, ""))
        context.getSystemService(NotificationManager::class.java).cancel(registrationId.hashCode())
    }

    override fun cancelAll() {
        runCatching {
            FileJournal(File(context.noBackupFilesDir, "m5b-m5c.json")).load()?.registration?.let {
                cancel(it.id)
            }
        }
    }

    internal fun ensureNotificationChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            val channel = NotificationChannel(M5D_CHANNEL, "Hestia 隔离提醒测试",
                NotificationManager.IMPORTANCE_HIGH).apply {
                setSound(null, null)
                enableVibration(false)
                enableLights(false)
                description = "无声无振动的隔离测试提醒；仅用于核对实际屏幕呈现。"
            }
            context.getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
        }
    }

    private fun intent(id: String, stamp: String): PendingIntent {
        val command = Intent(context, ReminderReceiver::class.java).apply {
            action = FIRE
            data = Uri.parse("hestia-m5d://registration/$id")
            putExtra("registration_id", id)
            putExtra("stamp", stamp)
        }
        return PendingIntent.getBroadcast(context, 0, command,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    }

    fun deliver(id: String, stamp: String) {
        synchronized(CheckpointTransactionLock.monitor) {
        val link = runCatching { Installation(context).saved() }.getOrNull()
        if (link?.paired != true) return
        val file = File(context.noBackupFilesDir, "m5b-m5c.json")
        val journal = FileJournal(file)
        val saved = runCatching { journal.load() }.getOrNull() ?: return
        val registration = saved.registration ?: return
        val event = saved.event
        if (registration.state in setOf("canceled", "fired", "permission_missing")) return
        if (registration.id != id || registration.stamp != stamp || event.stamp != stamp ||
            event.closed || event.obsolete || event.registrationId?.let { it != id } == true ||
            link.phoneId != saved.phone || link.endpoint.pin != saved.pin) return
        val now = System.currentTimeMillis() / 1000
        if (now >= registration.validUntil) {
            cancel(id)
            journal.persist(saved.copy(registration = registration.copy(state = "canceled")))
            return
        }
        val readiness = readiness()
        if (!readiness.notifications || !readiness.exact) {
            journal.persist(saved.copy(registration = registration.copy(state = "permission_missing")))
            cancel(id)
            return
        }
        // Phase 2 proves that Android accepted the registration. Only phase 3
        // authorizes presentation. Keep the one-shot alarm alive while Core's
        // confirmation is pending, bounded by the original validity window.
        if (event.phase != "phone_verified" || event.registrationId != id) {
            val retry = Intent(context, ReminderReceiver::class.java).apply {
                action = FIRE
                data = Uri.parse("hestia-m5d://registration/$id")
                putExtra("registration_id", id)
                putExtra("stamp", stamp)
            }
            runCatching {
                manager.setExactAndAllowWhileIdle(
                    AlarmManager.RTC_WAKEUP, (now + 15) * 1000,
                    PendingIntent.getBroadcast(context, 0, retry,
                        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE),
                )
            }.onFailure {
                journal.persist(saved.copy(registration = registration.copy(state = "permission_missing")))
                cancel(id)
            }
            return
        }
        ensureNotificationChannel()
        val open = PendingIntent.getActivity(context, 0,
            Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val notification = if (Build.VERSION.SDK_INT >= 26) {
            Notification.Builder(context, M5D_CHANNEL)
        } else {
            @Suppress("DEPRECATION") Notification.Builder(context)
        }.setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle("Hestia · 隔离提醒")
            .setContentText("M5D 登记实例 ${saved.event.instance.take(8)} 已到时间。")
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setContentIntent(open).setCategory(Notification.CATEGORY_REMINDER)
            .setAutoCancel(true).build()
        // Persist the one-shot transition before publishing the notification.
        journal.persist(saved.copy(registration = registration.copy(state = "fired")))
        context.getSystemService(NotificationManager::class.java).notify(id.hashCode(), notification)
        }
    }

    fun restoreAfterBoot() {
        synchronized(CheckpointTransactionLock.monitor) {
        val journal = FileJournal(File(context.noBackupFilesDir, "m5b-m5c.json"))
        val saved = runCatching { journal.load() }.getOrNull() ?: return
        val registration = saved.registration ?: return
        val link = runCatching { Installation(context).saved() }.getOrNull()
        val event = saved.event
        if (registration.state != "scheduled" || link?.paired != true || link.phoneId != saved.phone ||
            link.endpoint.pin != saved.pin || registration.stamp != event.stamp || event.closed ||
            event.obsolete || event.phase !in setOf("yielded", "phone_active", "phone_verified") ||
            event.registrationId?.let { it != registration.id } == true) return
        if (System.currentTimeMillis() / 1000 >= registration.validUntil) {
            journal.persist(saved.copy(registration = registration.copy(state = "canceled")))
            return
        }
        if (!readiness().let { it.exact && it.notifications }) {
            journal.persist(saved.copy(registration = registration.copy(state = "permission_missing")))
            return
        }
        runCatching { schedule(event, registration.id) }.onFailure {
            journal.persist(saved.copy(registration = registration.copy(state = "permission_missing")))
        }
        }
    }
}

internal class ReminderReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val alarm = AndroidSystemAlarm(context)
        when (intent.action) {
            FIRE -> alarm.deliver(intent.getStringExtra("registration_id") ?: "",
                intent.getStringExtra("stamp") ?: "")
            Intent.ACTION_BOOT_COMPLETED, Intent.ACTION_MY_PACKAGE_REPLACED -> alarm.restoreAfterBoot()
        }
    }
}
