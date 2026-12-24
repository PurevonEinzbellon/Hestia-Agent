package hestia.android

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith

class HandoffSnapshotTest {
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
