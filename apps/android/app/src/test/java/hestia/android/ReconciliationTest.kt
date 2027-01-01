package hestia.android

import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFails
import kotlin.test.assertFailsWith
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

class ReconciliationTest {
    private val raw = checkNotNull(javaClass.getResource("/m5c.json")).readText().trim()
    private val applied = BusinessReply.parse(raw)
    private val before = applied.event.copy(revision = 1, control = 1, acknowledged = false)
    private val pin = "f".repeat(64)
    private val phone = "a".repeat(64)
    private val link = Link(Endpoint("192.168.10.1", 41857, pin), phone)
    private val savedId = "9".repeat(32)
    private val initial = Checkpoint(pin, phone, before, null, null, false)
    private val current = BusinessReply(before, "current", null)

    private class Storage(var value: Checkpoint? = null, private val trace: MutableList<String>? = null) : Journal {
        override fun load() = value
        override fun clear() { value = null }
        override fun persist(value: Checkpoint) {
            this.value = value
            trace?.add("persist:${value.registration?.state}:${value.event.phase}")
        }
    }

    private class FakeAlarm(
        var ready: AlarmReadiness = AlarmReadiness(exact = true, notifications = true),
        private val trace: MutableList<String>? = null,
    ) : SystemAlarm {
        val scheduled = mutableListOf<Pair<String, String>>()
        val canceled = mutableListOf<String>()
        var allCanceled = false
        override fun readiness() = ready
        override fun schedule(event: CoreEvent, registrationId: String) {
            trace?.add("schedule")
            scheduled.add(event.stamp to registrationId)
        }
        override fun cancel(registrationId: String) { canceled.add(registrationId) }
        override fun cancelAll() { allCanceled = true }
    }

    @Test fun fixtureIsCanonicalBusinessOnly() {
        assertEquals(applied, decode("act", "event " + raw))
        assertTrue(applied.event.obsolete && applied.event.acknowledged && !applied.event.closed)
        assertFails { decode("read", "event " + raw) }
        assertFails { decode("sync", "sample {}") }
        for (invalid in listOf(
            raw.replace("yielded", "phone_verified"), raw.replace("\"revision\":2", "\"revision\":\"2\""),
            raw.replace("\"generation\":1", "\"generation\":0"),
            raw.replace("\"control_version\":2", "\"control_version\":0"),
            raw.replace("\"control_id\":", "\"control_id\":null,\"control_id\":"),
            raw.replace("\"stopped\":false", "\"stopped\":false,\"completed\":true"),
            raw.replace("1800000030", "1800000060"), raw.replace("applied", "pending"),
        )) assertFails { decode("act", "event $invalid") }
    }

    @Test fun registrationAndVerificationRepliesUseTheSharedBusinessDecoder() {
        val registrationId = "c".repeat(32)
        val yielded = before.copy(deviceId = phone, savedId = savedId)
        val active = yielded.copy(phase = "phone_active", registrationId = registrationId)
        val verified = active.copy(phase = "phone_verified")
        fun frame(event: CoreEvent) = "event " + Json.encodeToString(
            BusinessReply(event, "current", null)
        )

        assertEquals(BusinessReply(active, "current", null), decode("registered", frame(active)))
        assertEquals(BusinessReply(verified, "current", null), decode("verify", frame(verified)))
        assertFailsWith<IOException> { decode("read", frame(active)) }
    }

    @Test fun terminalCancellationCanInvalidateVerifiedPhoneAssignment() {
        val registrationId = "c".repeat(32)
        val verified = before.copy(phase = "phone_verified", deviceId = phone,
            registrationId = registrationId)
        val canceled = verified.copy(revision = 2, control = 2, cancelled = true, savedId = null)

        assertTrue(canceled.obsolete)
        val reply = BusinessReply.parse(Json.encodeToString(BusinessReply(canceled, "current", null)))
        assertEquals(canceled, reply.event)
        reply.event.follows(verified)
    }

    @Test fun durableCheckpointBoundToBothKeysNotToAddress() {
        val dir = Files.createTempDirectory("m5c-test").toFile()
        try {
            val file = File(dir, "checkpoint")
            FileJournal(file).persist(initial)
            File(dir, "checkpoint.new").writeText("incomplete")
            val sync = BusinessSync(FileJournal(file)) { _, _ -> error("no network") }
            assertEquals(initial, sync.load(link.copy(endpoint = link.endpoint.copy(port = 33000))))
            assertNull(sync.load(link.copy(phoneId = "1".repeat(64))))
            assertNull(sync.load(link.copy(endpoint = link.endpoint.copy(pin = "2".repeat(64)))))
            assertNull(sync.load(link.copy(attempt = "3".repeat(32))))
            file.writeText(Json.encodeToString(initial).replace("yielded", "phone_active"))
            assertFails { sync.load(link) }
            sync.clear()
            assertNull(sync.load(link))
        } finally { dir.deleteRecursively() }
    }

    @Test fun storageFirstAndNoBlindRetryAfterLostSave() {
        val disk = Storage()
        val calls = mutableListOf<String>()
        val sync = BusinessSync(disk) { verb, arg ->
            calls.add(verb)
            if (verb == "sync") current else {
                assertEquals(before.stamp, arg)
                assertEquals(initial, disk.load())
                throw IOException()
            }
        }
        assertFailsWith<IOException> { sync.reconcile(link, null, null) }
        assertEquals(listOf("sync", "saved"), calls)
        val recovered = BusinessSync(disk) { verb, arg ->
            assertEquals("sync", verb)
            assertEquals("-", arg)
            current.copy(event = before.copy(savedId = savedId))
        }
        recovered.reconcile(link, initial, null)
        assertEquals(savedId, disk.load()?.event?.savedId)
    }

    @Test fun localWriteFailureCannotClaimStorageOrDispatchControl() {
        val disk = object : Journal {
            override fun load() = initial
            override fun clear() = Unit
            override fun persist(value: Checkpoint) { throw IOException() }
        }
        val sync = BusinessSync(disk) { verb, _ ->
            assertEquals("sync", verb)
            current
        }
        assertFailsWith<IOException> { sync.reconcile(link, initial, null) }
        assertFailsWith<IOException> { sync.reconcile(link, initial, "ack") }
    }

    @Test fun lostControlResponseRecoversByReceiptBeforeAnyResend() {
        val disk = Storage(initial)
        val calls = mutableListOf<String>()
        val sync = BusinessSync(disk) { verb, arg ->
            calls.add(verb)
            assertEquals("ack", disk.load()?.pending)
            assertEquals(before.stamp + ".ack", arg)
            if (verb == "sync") current.copy(outcome = "pending") else throw IOException()
        }
        assertFailsWith<IOException> { sync.reconcile(link, initial, "ack") }
        val restored = BusinessSync(disk) { verb, _ ->
            calls.add(verb)
            if (verb == "sync") applied else {
                assertNull(disk.load()?.pending)
                assertEquals(applied.controlId, disk.load()?.lastControl)
                BusinessReply(applied.event.copy(savedId = savedId), "current", null)
            }
        }
        restored.reconcile(link, disk.load(), null)
        assertEquals(listOf("sync", "act", "sync", "saved"), calls)
        assertEquals(savedId, disk.load()?.event?.savedId)
        assertEquals(applied.controlId, disk.load()?.lastControl)
    }

    @Test fun offlineStopNeverMigratesToNewGenerationOrCancelledRevision() {
        for (event in listOf(before.copy(generation = 2),
                before.copy(cancelled = true, revision = 2, control = 2))) {
            val disk = Storage(initial)
            val offline = BusinessSync(disk) { _, _ -> throw IOException() }
            assertFailsWith<IOException> { offline.reconcile(link, initial, "stop") }
            val restored = BusinessSync(disk) { verb, _ ->
                when (verb) {
                    "sync" -> BusinessReply(event, "stale", null)
                    "saved" -> BusinessReply(event.copy(savedId = savedId), "current", null)
                    else -> error("unexpected control")
                }
            }
            restored.reconcile(link, disk.load(), null)
            val state = assertNotNull(disk.load())
            assertTrue(state.conflict && !state.event.stopped)
            assertNull(state.pending)
        }
    }

    @Test fun stalePanelAndMismatchedReceiptCannotReplaceOutbox() {
        val disk = Storage(initial)
        val sync = BusinessSync(disk) { _, _ -> applied }
        assertFails { sync.reconcile(link, initial.copy(conflict = true), "stop") }
        assertFails { sync.reconcile(link, initial, "complete") }
        assertEquals(initial, disk.load())
        assertFails { sync.reconcile(link, initial, "stop") }
        assertEquals(initial.copy(pending = "stop"), disk.load())
        assertFails { sync.reconcile(link, initial, "ack") }
    }

    @Test fun cachePreservedWhenDisabledButRemovedWhenRevoked() {
        val disk = Storage(initial)
        for (reply in listOf(Reply.Disabled, Reply.Empty, Reply.Denied)) {
            BusinessSync(disk) { _, _ -> reply }.reconcile(link, initial, null)
            assertEquals(if (reply == Reply.Denied) null else initial, disk.load())
        }
    }

    @Test fun refuseRollbackOrChangedIdentityWithinOneRequest() {
        for (bad in listOf(before, applied.event.copy(operation = "8".repeat(32)),
                applied.event.copy(acknowledged = false), applied.event.copy(instance = "9".repeat(32)))) {
            assertFails { bad.follows(applied.event) }
        }
    }

    @Test fun lostPhaseTwoReplyCanRecoverDirectlyFromVerifiedCoreState() {
        val registrationId = "a".repeat(32)
        val yielded = before.copy(deviceId = phone, savedId = savedId)
        val scheduled = LocalRegistration(registrationId, yielded.stamp, yielded.due,
            yielded.validUntil, "scheduled")
        val local = initial.copy(event = yielded, registration = scheduled)
        val verified = yielded.copy(phase = "phone_verified", registrationId = registrationId)
        val disk = Storage(local)
        val calls = mutableListOf<String>()
        val sync = BusinessSync(disk, FakeAlarm(), now = { 1_799_999_990 }) { verb, _ ->
            calls.add(verb)
            when (verb) {
                "sync" -> BusinessReply(verified, "current", null)
                "saved" -> BusinessReply(verified, "current", null)
                else -> error("unexpected $verb")
            }
        }

        sync.reconcile(link, local, null)
        assertEquals(listOf("sync"), calls)
        assertEquals("phone_verified", disk.load()?.event?.phase)
        assertEquals(registrationId, disk.load()?.registration?.id)
    }

    @Test fun cancellationDuringStorageDoesNotDenyAnAppliedControl() {
        val disk = Storage(initial)
        val newer = applied.event.copy(cancelled = true, revision = 3, control = 3)
        val sync = BusinessSync(disk) { verb, _ ->
            when (verb) {
                "sync" -> current.copy(outcome = "pending")
                "act" -> applied
                "saved" -> BusinessReply(newer, "stale", null)
                else -> error("unknown")
            }
        }
        assertTrue(sync.reconcile(link, initial, "ack").contains("旧保存回执无效"))
        val state = assertNotNull(disk.load())
        assertEquals(newer, state.event)
        assertEquals(applied.controlId, state.lastControl)
        assertTrue(!state.conflict && state.pending == null)
    }

    @Test fun activationWindowIsFixedAndNeverGrantsExecution() {
        val cutoff = checkNotNull(before.activateBy)
        assertTrue(before.assignment(cutoff - 11).contains("待接管"))
        assertTrue(before.assignment(cutoff - 10).contains("即将超时"))
        assertTrue(before.assignment(cutoff).contains("已超时"))
        assertTrue(before.assignment(before.validUntil).contains("不补响"))
        assertTrue(applied.event.assignment(cutoff).contains("失效"))
        assertFails { applied.event.copy(assignedRevision = 2).follows(before) }
    }

    @Test fun registrationPersistsBeforeSchedulingThenReportsAndVerifiesCore() {
        val trace = mutableListOf<String>()
        val registrationId = "c".repeat(32)
        val yielded = before.copy(deviceId = phone, savedId = savedId)
        val disk = Storage(initial.copy(event = yielded), trace)
        val alarms = FakeAlarm(trace = trace)
        val calls = mutableListOf<Pair<String, String>>()
        val sync = BusinessSync(disk, alarms, now = { 1_799_999_990 },
            newId = { registrationId }) { verb, arg ->
            calls.add(verb to arg)
            trace.add(verb)
            when (verb) {
                "registered" -> BusinessReply(yielded.copy(phase = "phone_active",
                    registrationId = registrationId), "current", null)
                "verify" -> BusinessReply(yielded.copy(phase = "phone_verified",
                    registrationId = registrationId), "current", null)
                else -> error("unexpected $verb")
            }
        }

        assertTrue(sync.register(link, checkNotNull(disk.load())).contains("Core 已核实"))
        assertEquals(listOf("registered", "verify"), calls.map { it.first })
        assertEquals(listOf("persist:prepared:yielded", "schedule", "persist:scheduled:yielded",
            "registered", "persist:scheduled:phone_active", "verify",
            "persist:scheduled:phone_verified"), trace)
        assertEquals(listOf(yielded.stamp to registrationId), alarms.scheduled)
        assertEquals("phone_verified", disk.load()?.event?.phase)
        assertEquals(registrationId, disk.load()?.registration?.id)
    }

    @Test fun missingPlatformPermissionsNeverPartiallyRegisters() {
        val registrationId = "d".repeat(32)
        val yielded = before.copy(deviceId = phone, savedId = savedId)
        for (readiness in listOf(AlarmReadiness(false, true), AlarmReadiness(true, false))) {
            val disk = Storage(initial.copy(event = yielded))
            val alarms = FakeAlarm(readiness)
            var sends = 0
            val sync = BusinessSync(disk, alarms, now = { 1_799_999_990 },
                newId = { registrationId }) { _, _ -> sends++; error("network must stay idle") }
            val message = sync.register(link, checkNotNull(disk.load()))
            assertTrue(message.contains("当前未登记"))
            assertEquals(initial.copy(event = yielded), disk.load())
            assertTrue(alarms.scheduled.isEmpty())
            assertEquals(0, sends)
        }
    }

    @Test fun lostRegistrationAndVerificationRepliesRecoverWithoutChangingAlarmId() {
        val registrationId = "e".repeat(32)
        val yielded = before.copy(deviceId = phone, savedId = savedId)
        val disk = Storage(initial.copy(event = yielded))
        val alarms = FakeAlarm()
        var loseRegistration = true
        val first = BusinessSync(disk, alarms, now = { 1_799_999_990 },
            newId = { registrationId }) { verb, _ ->
            if (verb == "registered" && loseRegistration) {
                loseRegistration = false
                throw IOException("reply lost after commit")
            }
            when (verb) {
                "registered" -> BusinessReply(yielded.copy(phase = "phone_active",
                    registrationId = registrationId), "current", null)
                "verify" -> throw IOException("verification reply lost after commit")
                else -> error("unexpected $verb")
            }
        }
        assertFailsWith<IOException> { first.register(link, checkNotNull(disk.load())) }
        assertEquals("scheduled", disk.load()?.registration?.state)
        assertFailsWith<IOException> { first.register(link, checkNotNull(disk.load())) }
        assertEquals("phone_active", disk.load()?.event?.phase)

        val recovered = BusinessSync(disk, alarms, now = { 1_799_999_990 },
            newId = { "f".repeat(32) }) { verb, _ ->
            assertEquals("verify", verb)
            BusinessReply(yielded.copy(phase = "phone_verified", registrationId = registrationId),
                "current", null)
        }
        assertTrue(recovered.register(link, checkNotNull(disk.load())).contains("Core 已核实"))
        assertEquals(registrationId, disk.load()?.registration?.id)
        assertEquals(1, alarms.scheduled.size)
    }

    @Test fun syncRecoveryDoesNotOverwriteNewerVerifiedCheckpoint() {
        val registrationId = "7".repeat(32)
        val yielded = before.copy(deviceId = phone, savedId = savedId)
        val active = yielded.copy(phase = "phone_active", registrationId = registrationId)
        val verified = active.copy(phase = "phone_verified")
        val local = initial.copy(event = yielded, registration = LocalRegistration(
            registrationId, yielded.stamp, yielded.due, yielded.validUntil, "scheduled"))
        val disk = Storage(local)
        val calls = mutableListOf<String>()
        val sync = BusinessSync(disk, FakeAlarm(), now = { 1_799_999_990 }) { verb, _ ->
            calls.add(verb)
            when (verb) {
                "sync" -> BusinessReply(yielded, "current", null)
                "registered" -> BusinessReply(active, "current", null)
                "verify" -> BusinessReply(verified, "current", null)
                else -> error("unexpected $verb")
            }
        }
        sync.reconcile(link, local, null)
        assertEquals(listOf("sync", "registered", "verify"), calls)
        assertEquals("phone_verified", disk.load()?.event?.phase)
    }

    @Test fun pairedDeviceDenialCancelsRegisteredSystemAlarmAndClearsJournal() {
        val registrationId = "8".repeat(32)
        val active = before.copy(deviceId = phone, savedId = savedId,
            phase = "phone_active", registrationId = registrationId)
        val registration = LocalRegistration(registrationId, active.stamp, active.due,
            active.validUntil, "scheduled")
        val disk = Storage(initial.copy(event = active, registration = registration))
        val alarms = FakeAlarm()
        val sync = BusinessSync(disk, alarms, now = { 1_799_999_990 }) { verb, _ ->
            assertEquals("verify", verb)
            Reply.Denied
        }

        assertTrue(sync.register(link, checkNotNull(disk.load())).contains("已清理"))
        assertNull(disk.load())
        assertTrue(alarms.allCanceled)
    }

    @Test fun newerCoreRevisionCancelsOldAlarmBeforePersistingCurrentCheckpoint() {
        val registrationId = "9".repeat(32)
        val yielded = before.copy(deviceId = phone, savedId = savedId)
        val local = initial.copy(event = yielded, registration = LocalRegistration(
            registrationId, yielded.stamp, yielded.due, yielded.validUntil, "scheduled"))
        val newer = yielded.copy(revision = 2, control = 2, acknowledged = true,
            assignedRevision = 1, assignedControl = 1, savedId = null)
        val disk = Storage(local)
        val alarms = FakeAlarm()
        val sync = BusinessSync(disk, alarms) { verb, _ ->
            when (verb) {
                "sync" -> BusinessReply(newer, "current", null)
                "saved" -> BusinessReply(newer.copy(savedId = savedId), "current", null)
                else -> error("unexpected $verb")
            }
        }

        sync.reconcile(link, local, null)
        assertEquals(listOf(registrationId), alarms.canceled)
        assertEquals("canceled", disk.load()?.registration?.state)
        assertEquals(newer.stamp, disk.load()?.event?.stamp)
    }

    @Test fun newInstanceDoesNotInheritPreviousCanceledRegistration() {
        val registrationId = "c".repeat(32)
        val terminal = before.copy(phase = "phone_verified", deviceId = phone,
            registrationId = registrationId, revision = 2, control = 2, cancelled = true)
        val priorRegistration = LocalRegistration(registrationId, terminal.stamp, terminal.due,
            terminal.validUntil, "canceled")
        val nextEvent = terminal.copy(request = "m5c-" + "8".repeat(32),
            task = "7".repeat(32), instance = "8".repeat(32), operation = "9".repeat(32),
            acceptance = "a".repeat(32), revision = 1, control = 1, generation = 1,
            phase = "yielded", deviceId = phone, assignedRevision = 1, assignedControl = 1,
            activateBy = terminal.due + 30, cancelled = false, registrationId = null, savedId = null)
        // A prior sync may already have moved the event forward while retaining
        // the canceled registration from the previous reminder.
        val local = initial.copy(event = nextEvent, registration = priorRegistration)
        val disk = Storage(local)
        val sync = BusinessSync(disk) { verb, _ ->
            when (verb) {
                "sync" -> BusinessReply(nextEvent, "current", null)
                "saved" -> BusinessReply(nextEvent.copy(savedId = savedId), "current", null)
                else -> error("unexpected $verb")
            }
        }

        sync.reconcile(link, local, null)

        assertEquals(nextEvent.request, disk.load()?.event?.request)
        assertEquals(savedId, disk.load()?.event?.savedId)
        assertNull(disk.load()?.registration)
    }

    @Test fun concurrentStopCannotBeOverwrittenByDelayedVerificationReply() {
        val registrationId = "b".repeat(32)
        val yielded = before.copy(deviceId = phone, savedId = savedId)
        val active = yielded.copy(phase = "phone_active", registrationId = registrationId)
        val verified = active.copy(phase = "phone_verified")
        val stopped = verified.copy(revision = 2, control = 2, assignedRevision = 2,
            assignedControl = 2, stopped = true, savedId = null)
        val disk = Storage(initial.copy(event = yielded))
        val alarms = FakeAlarm()
        val verifyEntered = CountDownLatch(1)
        val allowVerifyReply = CountDownLatch(1)
        val stopStarted = CountDownLatch(1)
        val pool = Executors.newFixedThreadPool(2)
        try {
            val registration = BusinessSync(disk, alarms, now = { 1_799_999_990 },
                newId = { registrationId }) { verb, _ ->
                when (verb) {
                    "registered" -> BusinessReply(active, "current", null)
                    "verify" -> {
                        verifyEntered.countDown()
                        check(allowVerifyReply.await(5, TimeUnit.SECONDS))
                        BusinessReply(verified, "current", null)
                    }
                    else -> error("unexpected $verb")
                }
            }
            val stop = BusinessSync(disk, alarms) { verb, _ ->
                when (verb) {
                    "sync" -> BusinessReply(verified, "pending", null)
                    "act" -> BusinessReply(stopped, "applied", "c".repeat(32))
                    "saved" -> BusinessReply(stopped.copy(savedId = savedId), "current", null)
                    else -> error("unexpected $verb")
                }
            }
            val registrationResult = pool.submit<String> {
                registration.register(link, checkNotNull(registration.load(link)))
            }
            assertTrue(verifyEntered.await(5, TimeUnit.SECONDS))
            val stopResult = pool.submit<String> {
                stopStarted.countDown()
                val displayed = checkNotNull(stop.load(link))
                stop.reconcile(link, displayed, "stop")
            }
            assertTrue(stopStarted.await(5, TimeUnit.SECONDS))
            allowVerifyReply.countDown()

            registrationResult.get(5, TimeUnit.SECONDS)
            stopResult.get(5, TimeUnit.SECONDS)
            assertTrue(checkNotNull(disk.load()).event.stopped)
            assertEquals("canceled", disk.load()?.registration?.state)
            assertEquals(listOf(registrationId), alarms.canceled)
        } finally {
            allowVerifyReply.countDown()
            pool.shutdownNow()
        }
    }
}
