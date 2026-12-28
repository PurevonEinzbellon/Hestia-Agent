package hestia.android

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith

class HandoffSnapshotTest {
    @Test
    fun round_trips_actual_core_timeline_including_read_and_stop_after_yield() {
        val timeline = checkNotNull(javaClass.getResourceAsStream("/timeline.json"))
            .bufferedReader().use { it.readText() }
        val tasks = HandoffSnapshotParser.parse("""{"tasks":$timeline}""").tasks
        assertEquals(listOf(1, 1, 2, 3), tasks.map { it.revision })
        assertEquals(listOf(false, true, true, true), tasks.map { it.pending })
        assertEquals(listOf(false, false, true, true), tasks.map { it.staleEvidence })
        assertEquals(1797897990L, tasks.last().handoff.activateBy)
        tasks.forEach {
            assertEquals(1, it.handoff.taskRevision)
            assertEquals(it, HandoffSnapshotParser.parse(snapshotJson(it)).tasks.single())
        }
    }

    @Test
    fun rejects_misleading_pending_flags_future_versions_and_impossible_generations() {
        val task = validSnapshot()
        val verified = task.replace("yielded", "phone_verified")
            .replace("\"none\"", "\"phone\"").replace("\"registration_id\":null", "\"registration_id\":\"r\"")
        val current = verified.replace("true", "false")
        val outdated = verified.replace("\"revision\":1", "\"revision\":2")
        assertEquals(false, HandoffSnapshotParser.parse(current).tasks.single().pending)
        assertEquals(true, HandoffSnapshotParser.parse(outdated).tasks.single().pending)
        val restored = HandoffSnapshotParser.parse(outdated).tasks.single()
        assertEquals(restored, HandoffSnapshotParser.parse(snapshotJson(restored)).tasks.single())
        assertEquals("r", restored.handoff.registrationId)
        listOf(
            task.replace("true", "false"), task.replace("\"generation\":1", "\"generation\":0"),
            task.replace("\"task_revision\":1", "\"task_revision\":2"),
            task.replace("\"valid_until\"", "\"activate_by\":4102444800,\"valid_until\""),
            verified, outdated.replace("true", "false"), current.replace("phone_verified", "phone_active"),
        ).forEach { raw ->
            assertFailsWith<SnapshotRejected> { HandoffSnapshotParser.parse(raw) }
        }
    }

    @Test
    fun accepts_yielded_snapshot_without_claiming_completion() {
        val snapshot = HandoffSnapshotParser.parse(validSnapshot())
        assertEquals(HandoffPhase.YIELDED, snapshot.tasks.single().handoff.phase)
        assertEquals("none", snapshot.tasks.single().owner)
        assertEquals(true, snapshot.tasks.single().pending)
    }

    @Test
    fun rejects_boolean_version_and_owner_mismatch() {
        val booleanVersion = validSnapshot().replace("\"revision\":1", "\"revision\":true")
        assertFailsWith<SnapshotRejected> { HandoffSnapshotParser.parse(booleanVersion) }

        val stringVersion = validSnapshot().replace("\"revision\":1", "\"revision\":\"1\"")
        assertFailsWith<SnapshotRejected> { HandoffSnapshotParser.parse(stringVersion) }

        val wrongOwner = validSnapshot().replace("\"handoff_owner\":\"none\"", "\"handoff_owner\":\"phone\"")
        assertFailsWith<SnapshotRejected> { HandoffSnapshotParser.parse(wrongOwner) }
    }

    @Test
    fun rejects_phone_active_without_registration() {
        val missingRegistration = validSnapshot()
            .replace("\"phase\":\"yielded\"", "\"phase\":\"phone_active\"")
            .replace("\"handoff_owner\":\"none\"", "\"handoff_owner\":\"phone\"")
        assertFailsWith<SnapshotRejected> { HandoffSnapshotParser.parse(missingRegistration) }
    }

    private fun validSnapshot(): String = """
        {"kind":"status_projection","client":"android","tasks":[{
          "target":"demo","title":"开发样例提醒","revision":1,"control_version":1,
          "handoff_owner":"none","handoff_pending":true,
          "handoff":{"phase":"yielded","generation":1,"device_id":"phone.install-1",
          "task_revision":1,"control_version":1,"valid_until":4102444800,"registration_id":null}
        }]}
    """.trimIndent()
}
