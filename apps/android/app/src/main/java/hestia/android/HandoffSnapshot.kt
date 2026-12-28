package hestia.android

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.longOrNull

private val identifier = Regex("[A-Za-z0-9._:-]{1,128}")

enum class HandoffPhase(val wire: String, val label: String) {
    MAC_OWNED("mac_owned", "Mac 本地"),
    YIELDED("yielded", "待手机接管"),
    PHONE_ACTIVE("phone_active", "手机已登记，待核"),
    PHONE_VERIFIED("phone_verified", "手机登记已核实"),
    ;

    companion object {
        fun parse(value: String): HandoffPhase = entries.firstOrNull { it.wire == value }
            ?: throw SnapshotRejected("unknown_handoff_phase")
    }
}

data class HandoffRecord(
    val phase: HandoffPhase,
    val generation: Int,
    val deviceId: String?,
    val taskRevision: Int,
    val controlVersion: Int,
    val validUntil: Long?,
    val registrationId: String?,
    val activateBy: Long? = null,
)

data class ReminderRecord(
    val target: String,
    val title: String,
    val revision: Int,
    val controlVersion: Int,
    val owner: String,
    val pending: Boolean,
    val handoff: HandoffRecord,
) {
    val staleEvidence: Boolean
        get() = handoff.taskRevision != revision || handoff.controlVersion != controlVersion
}

data class HandoffSnapshot(val tasks: List<ReminderRecord>)

class SnapshotRejected(val code: String) : IllegalArgumentException(code)

object HandoffSnapshotParser {
    fun parse(raw: String): HandoffSnapshot {
        val root = try {
            Json.parseToJsonElement(raw).jsonObject
        } catch (_: Exception) {
            throw SnapshotRejected("invalid_json")
        }
        root.stringOrNull("kind", "status_projection").takeIf { it == "status_projection" }
            ?: throw SnapshotRejected("invalid_kind")
        root.stringOrNull("client", "android").takeIf { it == "android" }
            ?: throw SnapshotRejected("invalid_client")
        val tasks = root["tasks"]?.let { it as? kotlinx.serialization.json.JsonArray }
            ?: throw SnapshotRejected("missing_tasks")
        return HandoffSnapshot(tasks.map { element ->
            val task = element as? JsonObject ?: throw SnapshotRejected("invalid_task")
            parseTask(task)
        })
    }

    private fun parseTask(task: JsonObject): ReminderRecord {
        val target = task.string("target")
        val title = task.string("title")
        val revision = task.positiveInt("revision")
        val controlVersion = task.positiveInt("control_version")
        val owner = task.string("handoff_owner")
        val pending = task.exactBoolean("handoff_pending")
        val handoff = parseHandoff(task["handoff"] as? JsonObject ?: throw SnapshotRejected("missing_handoff"))
        val stale = handoff.taskRevision != revision || handoff.controlVersion != controlVersion
        if (handoff.taskRevision > revision || handoff.controlVersion > controlVersion ||
            (handoff.phase == HandoffPhase.MAC_OWNED && stale)) {
            throw SnapshotRejected("handoff_version_mismatch")
        }
        // Old evidence remains visible only as pending. This projection
        // never authorizes registration, even for an exact version match.
        val expectedPending = stale || handoff.phase == HandoffPhase.YIELDED ||
            handoff.phase == HandoffPhase.PHONE_ACTIVE
        if (pending != expectedPending) throw SnapshotRejected("handoff_pending_mismatch")
        val expectedOwner = when (handoff.phase) {
            HandoffPhase.MAC_OWNED -> "mac"
            HandoffPhase.YIELDED -> "none"
            HandoffPhase.PHONE_ACTIVE, HandoffPhase.PHONE_VERIFIED -> "phone"
        }
        if (owner != expectedOwner) throw SnapshotRejected("handoff_owner_mismatch")
        return ReminderRecord(target, title, revision, controlVersion, owner, pending, handoff)
    }

    private fun parseHandoff(handoff: JsonObject): HandoffRecord {
        val phase = HandoffPhase.parse(handoff.string("phase"))
        val generation = handoff.nonNegativeInt("generation")
        val taskRevision = handoff.positiveInt("task_revision")
        val controlVersion = handoff.positiveInt("control_version")
        val deviceId = handoff.nullableIdentifier("device_id")
        val registrationId = handoff.nullableIdentifier("registration_id")
        val validUntil = handoff.nullablePositiveLong("valid_until")
        val activateBy = handoff.nullablePositiveLong("activate_by")
        if (activateBy != null && (validUntil == null || activateBy > validUntil - 30L)) {
            throw SnapshotRejected("invalid_activation_window")
        }
        if (phase != HandoffPhase.MAC_OWNED && generation == 0) {
            throw SnapshotRejected("invalid_handoff_generation")
        }
        when (phase) {
            HandoffPhase.MAC_OWNED -> {
                if (deviceId != null || registrationId != null || validUntil != null) {
                    throw SnapshotRejected("invalid_mac_handoff")
                }
            }
            HandoffPhase.YIELDED -> {
                if (deviceId == null || registrationId != null || validUntil == null) {
                    throw SnapshotRejected("invalid_yielded_handoff")
                }
            }
            HandoffPhase.PHONE_ACTIVE, HandoffPhase.PHONE_VERIFIED -> {
                if (deviceId == null || registrationId == null || validUntil == null) {
                    throw SnapshotRejected("invalid_phone_handoff")
                }
            }
        }
        return HandoffRecord(phase, generation, deviceId, taskRevision, controlVersion, validUntil,
            registrationId, activateBy)
    }

    private fun JsonObject.string(key: String): String {
        val primitive = this[key] as? JsonPrimitive
        val raw = primitive?.contentOrNull
        if (primitive == null || raw.isNullOrEmpty() || !primitive.isString) {
            throw SnapshotRejected("invalid_$key")
        }
        return raw
    }

    private fun JsonObject.stringOrNull(key: String, fallback: String): String? {
        val element = this[key] ?: return fallback
        val primitive = element as? JsonPrimitive
            ?: throw SnapshotRejected("invalid_$key")
        if (!primitive.isString) throw SnapshotRejected("invalid_$key")
        return primitive.contentOrNull
    }

    private fun JsonObject.exactBoolean(key: String): Boolean {
        val primitive = this[key] as? JsonPrimitive
            ?: throw SnapshotRejected("invalid_$key")
        if (primitive.isString) throw SnapshotRejected("invalid_$key")
        return primitive.booleanOrNull ?: throw SnapshotRejected("invalid_$key")
    }

    private fun JsonObject.positiveInt(key: String): Int = exactInt(key).also {
        if (it < 1) throw SnapshotRejected("invalid_$key")
    }

    private fun JsonObject.nonNegativeInt(key: String): Int = exactInt(key).also {
        if (it < 0) throw SnapshotRejected("invalid_$key")
    }

    private fun JsonObject.exactInt(key: String): Int {
        val primitive = this[key] as? JsonPrimitive
        if (primitive == null || primitive.isString) throw SnapshotRejected("invalid_$key")
        val raw = primitive.intOrNull
        return raw ?: throw SnapshotRejected("invalid_$key")
    }

    private fun JsonObject.nullableIdentifier(key: String): String? {
        val element = this[key] ?: return null
        if (element is JsonNull) return null
        val primitive = element as? JsonPrimitive
            ?: throw SnapshotRejected("invalid_$key")
        val raw = primitive.contentOrNull
        if (raw == null || !primitive.isString || !identifier.matches(raw)) {
            throw SnapshotRejected("invalid_$key")
        }
        return raw
    }

    private fun JsonObject.nullablePositiveLong(key: String): Long? {
        val element = this[key] ?: return null
        if (element is JsonNull) return null
        val primitive = element as? JsonPrimitive
            ?: throw SnapshotRejected("invalid_$key")
        if (primitive.isString) throw SnapshotRejected("invalid_$key")
        val result = primitive.longOrNull
            ?: throw SnapshotRejected("invalid_$key")
        if (result <= 0) throw SnapshotRejected("invalid_$key")
        return result
    }
}

internal class ReminderQueueStore(private val preferences: android.content.SharedPreferences) : SnapshotStore {
    override fun load(): HandoffSnapshot? = preferences.getString(KEY, null)?.let(HandoffSnapshotParser::parse)

    override fun save(raw: String): HandoffSnapshot {
        val parsed = HandoffSnapshotParser.parse(raw)
        check(preferences.edit().putString(KEY, raw).commit()) { "queue_persist_failed" }
        return parsed
    }

    override fun clear() {
        check(preferences.edit().remove(KEY).commit()) { "queue_clear_failed" }
    }

    companion object { private const val KEY = "handoff_snapshot" }
}
