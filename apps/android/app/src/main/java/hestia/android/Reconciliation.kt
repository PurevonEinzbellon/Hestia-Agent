package hestia.android

import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

private val identifier = Regex("[0-9a-f]{32}")
private val verbs = setOf("ack", "stop")

/** Development protocol 1 only: neither phase authorizes a phone alarm. */
@Serializable
internal data class CoreEvent(
    @SerialName("request_id") val request: String,
    @SerialName("task_id") val task: String,
    @SerialName("instance_id") val instance: String,
    @SerialName("operation_id") val operation: String,
    @SerialName("acceptance_id") val acceptance: String,
    val revision: Int,
    @SerialName("control_version") val control: Int,
    val generation: Int,
    val phase: String,
    @SerialName("device_id") val deviceId: String?,
    @SerialName("assigned_revision") val assignedRevision: Int,
    @SerialName("assigned_control") val assignedControl: Int,
    @SerialName("activate_by") val activateBy: Long?,
    val due: Long,
    @SerialName("valid_until") val validUntil: Long,
    val acknowledged: Boolean,
    val stopped: Boolean,
    val cancelled: Boolean,
    @SerialName("registration_id") val registrationId: String?,
    @SerialName("saved_id") val savedId: String?,
) {
    val stamp get() = "1.$request.$instance.$operation.$revision.$control.$generation"
    val closed get() = stopped || cancelled
    val obsolete get() = assignedRevision != revision || assignedControl != control

    init {
        require(request.matches(Regex("m5c-[0-9a-f]{32}")))
        require(listOfNotNull(task, instance, operation, acceptance, savedId).all(identifier::matches))
        require(assignedRevision in 1..revision && assignedControl in 1..control)
        require(due in 946684800L..4102444799L && validUntil == due + 60)
        require(!(stopped && cancelled))
        when (phase) {
            "mac_owned" -> require(generation == 0 && !obsolete && activateBy == null &&
                deviceId == null && registrationId == null)
            "yielded" -> require(generation > 0 && activateBy == due + 30 &&
                deviceId != null && registrationId == null)
            // Closing a reminder advances task/control versions and invalidates
            // the old phone assignment. Keep that terminal receipt readable so
            // the phone can reconcile cancellation and retire its alarm.
            "phone_active", "phone_verified" -> require(generation > 0 && activateBy == due + 30 &&
                deviceId != null && registrationId != null && (closed || !obsolete))
            else -> error("unsupported_phase")
        }
    }

    fun assignment(now: Long): String = when {
        obsolete -> "原交接版本已失效 · 无执行资格"
        now >= validUntil -> "已过有效窗口 · 不补响"
        activateBy == null -> "归属 Mac · 开发环境未调度"
        now >= activateBy -> "接管已超时 · 不自动迁回"
        now >= activateBy - 10 -> "接管即将超时 · 两端均不执行"
        else -> "Mac 已交出 · 待接管，两端均不执行"
    }

    fun follows(old: CoreEvent) {
        if (request != old.request) {
            // The Mac only moves on after a terminal revision was stored here.
            require(old.closed)
            return
        }
        require(task == old.task && instance == old.instance && operation == old.operation &&
            acceptance == old.acceptance && due == old.due)
        require(revision >= old.revision && control >= old.control && generation >= old.generation)
        require(old.deviceId == null || deviceId == old.deviceId)
        require(old.registrationId == null || registrationId == old.registrationId)
        require(when (old.phase) {
            "mac_owned" -> phase == "mac_owned" || phase == "yielded"
            // A lost phase-2 reply may leave Core already at phase 3 before
            // the phone's next sync. The durable registration ID below still
            // binds that direct recovery to the same system alarm.
            "yielded" -> phase in setOf("yielded", "phone_active", "phone_verified")
            "phone_active" -> phase in setOf("phone_active", "phone_verified")
            else -> phase == "phone_verified"
        })
        require((!old.stopped || stopped) && (!old.cancelled || cancelled) &&
            (!old.acknowledged || acknowledged))
        if (generation == old.generation && phase == "yielded") {
            require(assignedRevision == old.assignedRevision && assignedControl == old.assignedControl &&
                activateBy == old.activateBy)
        }
        if (stamp == old.stamp) {
            require(copy(savedId = old.savedId, phase = old.phase,
                registrationId = old.registrationId) == old &&
                (old.savedId == null || savedId == old.savedId))
        }
    }
}

@Serializable
internal data class BusinessReply(
    val event: CoreEvent,
    val outcome: String,
    @SerialName("control_id") val controlId: String?,
) : Reply {
    init {
        require(outcome in setOf("current", "pending", "applied", "stale"))
        require((outcome == "applied") == (controlId != null))
        require(controlId == null || identifier.matches(controlId))
    }

    companion object {
        fun parse(text: String): BusinessReply = Json.decodeFromString<BusinessReply>(text).also {
            // Reject duplicate keys, type coercion and noncanonical frames.
            require(Json.encodeToString(it) == text)
        }
    }
}

@Serializable
internal data class Checkpoint(
    val pin: String, val phone: String, val event: CoreEvent,
    val pending: String?, val lastControl: String?, val conflict: Boolean,
    val registration: LocalRegistration? = null,
) {
    init {
        require(pending == null || (pending in verbs && !event.closed &&
            !(pending == "ack" && event.acknowledged)))
        require(lastControl == null || identifier.matches(lastControl))
        registration?.takeIf { it.state != "canceled" }?.let {
            require(it.stamp == event.stamp && it.due == event.due && it.validUntil == event.validUntil)
            require(event.registrationId == null || event.registrationId == it.id)
        }
    }
}

@Serializable
internal data class LocalRegistration(
    @SerialName("registration_id") val id: String,
    val stamp: String,
    val due: Long,
    @SerialName("valid_until") val validUntil: Long,
    val state: String,
) {
    init {
        require(identifier.matches(id) && due in 946684800L..4102444799L)
        require(validUntil == due + 60 && state in setOf("prepared", "scheduled", "fired", "canceled", "permission_missing"))
        require(stamp.matches(Regex("$stampFormat")))
    }
}

private const val stampFormat = "1\\.m5c-[0-9a-f]{32}\\.[0-9a-f]{32}\\.[0-9a-f]{32}\\.[1-9][0-9]{0,9}\\.[1-9][0-9]{0,9}\\.(?:0|[1-9][0-9]{0,9})"

internal data class AlarmReadiness(val exact: Boolean, val notifications: Boolean)

internal interface SystemAlarm {
    fun readiness(): AlarmReadiness
    fun schedule(event: CoreEvent, registrationId: String)
    fun cancel(registrationId: String)
    fun cancelAll()
}

internal interface Journal {
    fun load(): Checkpoint?
    fun persist(value: Checkpoint)
    fun clear()
}

/** Serializes foreground reconciliation with alarm and boot receivers. */
internal object CheckpointTransactionLock {
    val monitor = Any()
}

/** One atomic record. The old copy survives a process exit before rename. */
internal class FileJournal(private val file: File) : Journal {
    private val staging = File(file.parentFile, file.name + ".new")

    override fun load(): Checkpoint? = synchronized(CheckpointTransactionLock.monitor) {
        if (!file.exists()) null else {
            require(file.length() in 1..8192)
            val raw = file.readText()
            Json.decodeFromString<Checkpoint>(raw).also { require(Json.encodeToString(it) == raw) }
        }
    }

    override fun persist(value: Checkpoint) = synchronized(CheckpointTransactionLock.monitor) {
        FileOutputStream(staging).use {
            it.write(Json.encodeToString(value).toByteArray())
            it.fd.sync()
        }
        check(staging.renameTo(file)) { "checkpoint_failed" }
    }

    override fun clear() = synchronized(CheckpointTransactionLock.monitor) {
        for (entry in listOf(staging, file)) check(!entry.exists() || entry.delete())
    }
}

internal class BusinessSync(
    private val journal: Journal,
    private val alarms: SystemAlarm? = null,
    private val now: () -> Long = { System.currentTimeMillis() / 1000 },
    private val newId: () -> String = { java.security.SecureRandom().let { random ->
        ByteArray(16).also(random::nextBytes).hex()
    } },
    private val send: (String, String) -> Reply,
) {
    fun clear() = synchronized(CheckpointTransactionLock.monitor) {
        alarms?.cancelAll()
        journal.clear()
    }

    fun load(link: Link): Checkpoint? = synchronized(CheckpointTransactionLock.monitor) { journal.load()?.takeIf {
        link.paired && it.pin == link.endpoint.pin && it.phone == link.phoneId
    } }

    fun orphaned(link: Link?): Boolean = synchronized(CheckpointTransactionLock.monitor) { journal.load()?.let { checkpoint ->
        checkpoint.registration?.state in setOf("prepared", "scheduled", "permission_missing") &&
            (link == null || checkpoint.pin != link.endpoint.pin || checkpoint.phone != link.phoneId)
    } ?: false }

    fun register(link: Link, displayed: Checkpoint): String {
        return synchronized(CheckpointTransactionLock.monitor) {
        check(link.paired && displayed.pending == null && displayed == load(link))
        val platform = checkNotNull(alarms) { "system_alarm_unavailable" }
        val event = displayed.event
        check(event.phase in setOf("yielded", "phone_active", "phone_verified") &&
            !event.obsolete && !event.closed &&
            event.deviceId == link.phoneId && event.savedId != null)
        check(now() < event.validUntil)
        if (event.phase == "yielded") check(now() < checkNotNull(event.activateBy))
        val readiness = platform.readiness()
        if (!readiness.notifications) return "请先允许通知，当前未登记。"
        if (!readiness.exact) return "请先允许精确闹钟，当前未登记。"
        var saved = displayed.registration
        if (saved?.stamp == event.stamp && saved.state in setOf("canceled", "fired")) {
            return "本次登记已触发或取消，不重复登记。通知实际展示未确认。"
        }
        if (saved != null && (saved.stamp != event.stamp ||
                (event.registrationId != null && saved.id != event.registrationId))) {
            platform.cancel(saved.id)
            saved = null
        }
        if (saved == null) {
            val id = event.registrationId ?: newId().also { require(identifier.matches(it)) }
            saved = LocalRegistration(id,
                event.stamp, event.due, event.validUntil, "prepared")
            journal.persist(displayed.copy(registration = saved))
        }
        check(saved.stamp == event.stamp && saved.due == event.due && saved.validUntil == event.validUntil)
        if (saved.state != "scheduled") {
            platform.schedule(event, saved.id)
            saved = saved.copy(state = "scheduled")
            journal.persist(displayed.copy(registration = saved))
        }
        val argument = event.stamp + "." + saved.id
        var current = event
        if (current.phase == "yielded") {
            val reply = send("registered", argument)
            if (reply == Reply.Denied) return denied()
            val response = reply as? BusinessReply ?: throw IOException("registration_not_confirmed")
            check(response.outcome == "current" && response.event.stamp == event.stamp &&
                response.event.phase in setOf("phone_active", "phone_verified") &&
                response.event.registrationId == saved.id)
            current = response.event
            journal.persist(displayed.copy(event = current, registration = saved))
        }
        if (current.phase == "phone_active") {
            val reply = send("verify", argument)
            if (reply == Reply.Denied) return denied()
            val response = reply as? BusinessReply ?: throw IOException("verification_not_confirmed")
            check(response.outcome == "current" && response.event.stamp == current.stamp &&
                response.event.phase == "phone_verified" && response.event.registrationId == saved.id)
            current = response.event
            journal.persist(displayed.copy(event = current, registration = saved))
        }
        return if (current.phase == "phone_verified")
            "手机系统已登记 · Core 已核实同一交接代次。未证明通知已实际展示。"
        else "手机系统已登记 · Core 核实待完成。通知尚不可展示。"
        }
    }

    fun reconcile(link: Link, displayed: Checkpoint?, action: String?): String {
        return synchronized(CheckpointTransactionLock.monitor) {
        check(link.paired)
        var old = load(link)
        if (orphaned(link)) throw IOException("old_phone_responsibility_pending")
        if (action != null) {
            val current = checkNotNull(old)
            check(current == displayed && current.pending == null)
            old = current.copy(pending = action, conflict = false).also(journal::persist)
            if (action == "stop") old.registration?.let { registration ->
                alarms?.cancel(registration.id)
                old = old.copy(registration = registration.copy(state = "canceled"))
                    .also(journal::persist)
            }
        }
        val pending = old?.pending
        val argument = if (pending == null) "-" else old.event.stamp + "." + pending
        val query = send("sync", argument)
        when (query) {
            Reply.Disabled -> return "Mac 未开启 M5C 对账；保留本机记录，未发送控制。"
            Reply.Empty -> return if (old == null) "请在 Mac 创建隔离提醒。" else
                "Mac 没有对应记录，保留本机版本待核。"
            Reply.Denied -> return denied()
            else -> Unit
        }
        var result = query as? BusinessReply ?: throw IOException("sync_unavailable")
        old?.let { result.event.follows(it.event) }
        if (pending == null) {
            check(result.outcome == "current")
        } else {
            if (result.outcome == "pending") {
                check(result.event.stamp == old.event.stamp)
                // Never retry a write on a new socket without querying its receipt first.
                val write = send("act", argument)
                if (write == Reply.Denied) return denied()
                val response = write as? BusinessReply ?: throw IOException("control_unconfirmed")
                response.event.follows(result.event)
                result = response
            }
            check(result.outcome == "applied" || result.outcome == "stale")
            if (result.outcome == "applied") {
                check(result.event.request == old.event.request && result.event.revision > old.event.revision)
                check(if (pending == "ack") result.event.acknowledged else result.event.stopped)
            }
        }
        val same = old?.event?.request == result.event.request
        val priorRegistration = old?.registration
        val registrationMatchesCheckpoint = priorRegistration?.stamp == old?.event?.stamp
        var registration = priorRegistration.takeIf { same && registrationMatchesCheckpoint }
        if ((!same || !registrationMatchesCheckpoint) && priorRegistration?.state != "canceled") {
            priorRegistration?.let { alarms?.cancel(it.id) }
        }
        if (same && registrationMatchesCheckpoint && priorRegistration != null && (result.event.closed ||
                result.event.stamp != priorRegistration.stamp ||
                result.event.registrationId?.let { it != priorRegistration.id } == true)) {
            if (priorRegistration.state != "canceled") alarms?.cancel(priorRegistration.id)
            registration = priorRegistration.copy(state = "canceled")
        }
        var next = Checkpoint(link.endpoint.pin, link.phoneId, result.event, null,
            result.controlId ?: old?.lastControl?.takeIf { same }, result.outcome == "stale" ||
                (pending == null && same && old.conflict), registration)
        val localRegistration = next.registration
        if (localRegistration?.state == "scheduled" && pending == null) {
            var current = next
            if (current.event.phase == "yielded") {
                val argument = current.event.stamp + "." + localRegistration.id
                val reply = send("registered", argument)
                if (reply == Reply.Denied) return denied()
                val response = reply as? BusinessReply ?: throw IOException("registration_not_confirmed")
                response.event.follows(current.event)
                check(response.event.registrationId == localRegistration.id &&
                    response.event.phase in setOf("phone_active", "phone_verified"))
                current = current.copy(event = response.event)
                journal.persist(current)
            }
            if (current.event.phase == "phone_active") {
                val argument = current.event.stamp + "." + localRegistration.id
                val reply = send("verify", argument)
                if (reply == Reply.Denied) return denied()
                val response = reply as? BusinessReply ?: throw IOException("verification_not_confirmed")
                response.event.follows(current.event)
                check(response.event.phase == "phone_verified" && response.event.registrationId == localRegistration.id)
                current = current.copy(event = response.event)
                journal.persist(current)
            }
            next = current
        }
        journal.persist(next)
        if (next.event.savedId == null) {
            val proof = send("saved", next.event.stamp)
            if (proof == Reply.Denied) return denied()
            val receipt = proof as? BusinessReply ?: throw IOException("storage_unconfirmed")
            receipt.event.follows(next.event)
            if (receipt.outcome == "stale") {
                // Only the storage proof was stale. An already committed control
                // still has its original receipt and must not be reported rejected.
                check(receipt.event.stamp != next.event.stamp)
                journal.persist(next.copy(event = receipt.event))
                return "Mac 版本已变化，旧保存回执无效。请再核对一次。"
            }
            check(receipt.outcome == "current" && receipt.event.stamp == next.event.stamp &&
                receipt.event.savedId != null)
            journal.persist(next.copy(event = receipt.event))
        }
        return if (next.conflict) "旧操作未生效，已取回 Core 当前版本。" else
            "已核对本次事件与保存回执，不代表系统登记。"
        }
    }

    private fun denied(): String {
        clear()
        return "Mac 已拒绝此设备，已清理本机对账缓存。"
    }
}
