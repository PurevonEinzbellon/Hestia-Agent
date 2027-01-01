package hestia.android

import android.app.AlarmManager
import android.os.Build
import android.os.SystemClock
import android.util.Log
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.test.platform.app.InstrumentationRegistry
import android.Manifest
import android.content.pm.PackageManager
import android.os.Bundle
import android.app.NotificationManager
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Read Android's current permission state without requesting or changing any grant. */
class M5dReadinessTest {
    @Test
    fun reportsExactAlarmAndNotificationReadinessWithoutSideEffects() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val context = instrumentation.targetContext
        val readiness = AndroidSystemAlarm(context).readiness()
        val exact = Build.VERSION.SDK_INT < 31 ||
            context.getSystemService(AlarmManager::class.java).canScheduleExactAlarms()
        val notifications = NotificationManagerCompat.from(context).areNotificationsEnabled() &&
            (Build.VERSION.SDK_INT < 33 || ContextCompat.checkSelfPermission(
                context, Manifest.permission.POST_NOTIFICATIONS
            ) == PackageManager.PERMISSION_GRANTED)
        assertEquals(exact, readiness.exact)
        assertEquals(notifications, readiness.notifications)
        instrumentation.sendStatus(0, Bundle().apply {
            putString("m5d_readiness", "exact=${readiness.exact};notifications=${readiness.notifications}")
        })
        Log.i("HestiaM5D", "device readiness exact=${readiness.exact} notifications=${readiness.notifications}")
    }
}

/** Reports only Hestia's own M5D channel count; never reads other apps' notifications. */
class M5dNotificationStateTest {
    @Test
    fun reportsOwnActiveM5dNotificationCountWithoutReadingOtherApps() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val context = instrumentation.targetContext
        val ownM5d = context.getSystemService(NotificationManager::class.java)
            .activeNotifications.count {
                it.packageName == context.packageName &&
                    it.notification.channelId == M5D_CHANNEL
            }
        val checkpoint = FileJournal(
            File(context.noBackupFilesDir, "m5b-m5c.json")
        ).load()
        instrumentation.sendStatus(0, Bundle().apply {
            putString("m5d_active_notification_count", ownM5d.toString())
            putString("m5d_registration_state", checkpoint?.registration?.state ?: "absent")
        })
        Log.i("HestiaM5D", "own registration=${checkpoint?.registration?.state ?: "absent"}; active notification count=$ownM5d")
    }
}

/** The B5 test surface is visually assertable without reading notification drawer contents. */
class M5dChannelTest {
    @Test
    fun createsSilentHighImportanceChannelForVisiblePresentation() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        AndroidSystemAlarm(context).ensureNotificationChannel()
        val channel = checkNotNull(context.getSystemService(NotificationManager::class.java)
            .getNotificationChannel(M5D_CHANNEL))
        assertEquals(NotificationManager.IMPORTANCE_HIGH, channel.importance)
        assertEquals(null, channel.sound)
        assertEquals(false, channel.shouldVibrate())
        assertEquals(false, channel.shouldShowLights())
    }
}

/** Exercise the real AlarmManager -> receiver -> notification path on a disposable checkpoint. */
class M5dAlarmDeliveryTest {
    @Test
    fun exactAlarmRunsReceiverAndPostsOnlyItsIsolatedNotification() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val context = instrumentation.targetContext
        val journal = FileJournal(File(context.noBackupFilesDir, "m5b-m5c.json"))
        val original = journal.load()
        assertNotNull("paired M5D checkpoint required", original)
        val checkpoint = checkNotNull(original)
        val link = Installation(context).saved()
        assertTrue("same paired phone required", link?.paired == true &&
            link.phoneId == checkpoint.phone && link.endpoint.pin == checkpoint.pin)
        assertEquals("phone_verified", checkpoint.event.phase)
        assertTrue(!checkpoint.event.closed && !checkpoint.event.obsolete)

        val registrationId = java.util.UUID.randomUUID().toString().replace("-", "")
        val due = System.currentTimeMillis() / 1000 + 10
        val event = checkpoint.event.copy(
            due = due,
            validUntil = due + 60,
            activateBy = due + 30,
            registrationId = registrationId,
        )
        val registration = LocalRegistration(registrationId, event.stamp, due, due + 60, "scheduled")
        val disposable = checkpoint.copy(event = event, pending = null, registration = registration)
        val manager = context.getSystemService(NotificationManager::class.java)
        val alarm = AndroidSystemAlarm(context)
        try {
            assertTrue("exact alarm and notifications must be allowed",
                alarm.readiness().let { it.exact && it.notifications })
            journal.persist(disposable)
            alarm.schedule(event, registrationId)
            val deadline = SystemClock.elapsedRealtime() + 30_000
            var visible = manager.activeNotifications.any {
                it.packageName == context.packageName && it.notification.channelId == M5D_CHANNEL &&
                    it.id == registrationId.hashCode()
            }
            while (!visible && SystemClock.elapsedRealtime() < deadline) {
                SystemClock.sleep(250)
                visible = manager.activeNotifications.any {
                    it.packageName == context.packageName && it.notification.channelId == M5D_CHANNEL &&
                        it.id == registrationId.hashCode()
                }
            }
            val after = journal.load()
            assertEquals("fired", after?.registration?.state)
            assertTrue("receiver must post this isolated channel notification", visible)
            instrumentation.sendStatus(0, Bundle().apply {
                putString("m5d_alarm_probe", "receiver=fired;own_notification=active")
            })
            Log.i("HestiaM5D", "isolated exact alarm reached receiver and posted own notification")
        } finally {
            alarm.cancel(registrationId)
            manager.cancel(registrationId.hashCode())
            journal.persist(checkpoint)
        }
    }
}
