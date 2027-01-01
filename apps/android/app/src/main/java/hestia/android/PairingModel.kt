package hestia.android

import android.app.Application
import android.content.Context
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import java.security.cert.CertificateException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

internal fun operationFailureHint(error: Exception): String =
    error.message?.takeIf { it.matches(Regex("[A-Za-z0-9_]{1,64}")) }
        ?: error.javaClass.simpleName

internal data class PairingPanel(
    val status: String,
    val link: Link? = null,
    val record: ReminderRecord? = null,
    val damaged: Boolean = false,
    val checkpoint: Checkpoint? = null,
    val orphaned: Boolean = false,
)

/** The activity can be recreated without owning or cancelling a key operation. */
internal class PairingModel(app: Application) : AndroidViewModel(app) {
    val controller = PairingController(Installation(app),
        ReminderQueueStore(app.getSharedPreferences("m5_queue", Context.MODE_PRIVATE)), viewModelScope)
}

internal interface LinkStore {
    val business: BusinessSync? get() = null
    fun saved(): Link?
    fun join(invite: Invite): Link
    suspend fun confirm(): Reply
    fun status(): Reply
    fun read(): Reply
    fun revoke(): Reply
    fun forget()
}

internal interface SnapshotStore {
    fun load(): HandoffSnapshot?
    fun save(raw: String): HandoffSnapshot
    fun clear()
}

internal class PairingController(
    private val installation: LinkStore,
    private val queue: SnapshotStore,
    private val scope: CoroutineScope,
    private val io: CoroutineDispatcher = Dispatchers.IO,
) {
    var panel by mutableStateOf(PairingPanel("正在核对本机状态…"))
        private set
    var busy by mutableStateOf(false)
        private set

    // A replacement activity after final destruction also waits for any old
    // blocking I/O to finish. A second tap in the current UI is never queued.
    companion object { private val device = Mutex() }

    init {
        perform("正在核对本机状态…") {
            val link = installation.saved()
            when {
                link == null -> {
                    queue.clear()
                    PairingPanel("尚未配对")
                }
                !link.paired -> {
                    queue.clear()
                    PairingPanel("上次配对待核，请核对短码后继续。", link)
                }
                else -> {
                    val record = try {
                        val cached = queue.load()?.tasks
                        val sample = cached?.singleOrNull()?.takeIf { it.isProbeSample() }
                        if (cached != null && sample == null) queue.clear()
                        sample
                    } catch (_: SnapshotRejected) {
                        queue.clear()
                        null
                    }
                    PairingPanel("已存配对记录；缓存不是在线回执，请连接核对。", link, record)
                }
            }
        }
    }

    private fun perform(label: String, work: suspend () -> PairingPanel) {
        if (busy) return
        busy = true
        panel = panel.copy(status = label, record = null)
        scope.launch {
            try {
                panel = withContext(io) {
                    device.withLock {
                        try {
                            withCheckpoint(work())
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (error: Exception) {
                            withCheckpoint(recover(error))
                        }
                    }
                }
            } finally {
                busy = false
            }
        }
    }

    private fun withCheckpoint(state: PairingPanel): PairingPanel {
        val link = state.link ?: return state
        if (!link.paired || state.damaged) return state
        return try {
            state.copy(checkpoint = installation.business?.load(link))
        } catch (_: Exception) {
            state.copy(status = "对账缓存异常，未覆盖待核记录。仍可核对配对状态或撤销。")
        }
    }

    private fun recover(error: Exception): PairingPanel {
        return try {
            queue.clear()
            val link = installation.saved()
            val message = when {
                generateSequence<Throwable>(error) { it.cause }.take(8).any { it is CertificateException } ->
                    "Mac 身份验证失败。未信任新公钥，请核对原 Mac，勿直接重新配对。"
                link == null -> "未建立本机配对。请核对同一 Wi-Fi 和二维码；远端状态以 Mac 为准。"
                link.paired -> "操作未获可靠回执（${operationFailureHint(error)}）。" +
                    "已保留本机凭据，请重试并核对 Mac 状态。"
                else -> "结果未明，已保留本机密钥与尝试码。请核对后继续。"
            }
            PairingPanel(message, link)
        } catch (_: LostPhoneKey) {
            PairingPanel("手机密钥已丢失或变化，旧配对不能恢复。请先在 Mac 撤销这部手机，" +
                "再清理本机记录并重新扫码。", damaged = true,
                orphaned = runCatching { installation.business?.orphaned(null) == true }.getOrDefault(false))
        } catch (_: Exception) {
            PairingPanel("本机凭据或缓存异常，未确认清理。请核对 Mac 授权并重试。", damaged = true)
        }
    }

    fun cameraDenied() {
        if (!busy) panel = panel.copy(status = "相机权限被拒绝，尚未读取或配对")
    }

    // Called with the device lock held. Do not clear even the replacement's cache.
    private fun changedSince(previous: Link?, damaged: Boolean = false): PairingPanel? {
        val current = if (damaged) runCatching { installation.saved() }.getOrNull()
            else installation.saved()
        if (current == previous || (damaged && current == null)) return null
        return PairingPanel("配对记录已经变化，未执行操作。请核对后再操作。", current)
    }

    fun join(raw: String) {
        if (panel.link != null || panel.damaged) return
        perform("正在通过 Wi-Fi 验证 Core 身份…") {
            changedSince(null)?.let { return@perform it }
            val pending = installation.join(Invite(raw))
            PairingPanel("请在两端核对确认码；不一致时不要批准。", pending)
        }
    }

    fun confirm() {
        val link = panel.link ?: return
        if (link.paired) return
        perform("正在等待两端确认…") {
            changedSince(link)?.let { return@perform it }
            val message = when (installation.confirm()) {
                Reply.Paired -> "已配对，尚未读取提醒。"
                Reply.Denied -> "Mac 未授权或尝试已过期。可重试核对，或删除本机密钥后重新扫码。"
                else -> "确认超时，结果未明。已保留本机密钥和尝试码，可继续核对。"
            }
            PairingPanel(message, installation.saved())
        }
    }

    fun reconcile(action: String? = null) {
        val link = panel.link ?: return
        val business = installation.business ?: return
        if (!link.paired || panel.damaged) return
        val displayed = panel.checkpoint
        perform("正在核对控制与收据…") {
            changedSince(link)?.let { return@perform it }
            queue.clear()
            val message = business.reconcile(link, displayed, action)
            PairingPanel(message, installation.saved())
        }
    }

    fun register() {
        val link = panel.link ?: return
        val displayed = panel.checkpoint ?: return
        val business = installation.business ?: return
        if (!link.paired || panel.damaged || busy) return
        perform("正在登记隔离提醒并核对 Core…") {
            changedSince(link)?.let { return@perform it }
            val message = business.register(link, displayed)
            PairingPanel(message, installation.saved(), checkpoint = business.load(link))
        }
    }

    /** Refresh local durable state after returning from Android permission settings. */
    fun refreshCheckpoint() {
        if (busy) return
        val link = panel.link?.takeIf { it.paired } ?: return
        val checkpoint = runCatching { installation.business?.load(link) }.getOrNull()
        panel = panel.copy(checkpoint = checkpoint)
    }

    fun checkStatus() = query(statusOnly = true)
    fun refresh() = query(statusOnly = false)

    private fun query(statusOnly: Boolean) {
        val link = panel.link ?: return
        if (!link.paired) return
        perform("正在核验手机身份…") {
            changedSince(link)?.let { return@perform it }
            queue.clear()
            val result = if (statusOnly) installation.status() else installation.read()
            val current = checkNotNull(installation.saved())
            val moved = if (link.endpoint != current.endpoint) "已通过局域网发现更新地址。" else ""
            when (result) {
                Reply.Paired -> {
                    check(statusOnly)
                    PairingPanel(moved + "Mac 已确认本机授权；未读取测试快照。", current)
                }
                is Reply.Sample -> {
                    check(!statusOnly)
                    queue.save(snapshotJson(result.task))
                    PairingPanel(moved + "双端身份已核验；已读取隔离测试快照（非提醒登记）。",
                        current, result.task)
                }
                Reply.Denied -> {
                    installation.business?.clear()
                    PairingPanel("Mac 已拒绝此设备。核对 Mac 已撤销后，可删除本机密钥并重新扫码。", link)
                }
                else -> PairingPanel("Core 等待确认，未保留在线测试快照。", link)
            }
        }
    }

    fun forget(remote: Boolean) {
        val link = panel.link
        val damaged = panel.damaged
        if ((link == null && !damaged) || (damaged && remote)) return
        perform(if (remote) "正在向 Mac 请求撤销…" else "正在清理本机密钥和缓存…") {
            changedSince(link, damaged)?.let { return@perform it }
            if (remote) {
                if (installation.revoke() != Reply.Revoked) {
                    queue.clear()
                    return@perform PairingPanel("Mac 未确认撤销；本机凭据保留，仍可重试。", link)
                }
            }
            // Synchronous cleanup on the I/O dispatcher; never infer a remote
            // revocation from a local clear, a lost reply or a failed clear.
            try {
                queue.clear()
                installation.forget()
                PairingPanel(if (remote) "Mac 已撤销此设备；本机密钥与快照已删除。"
                    else "本机密钥与快照已删除；Mac 侧授权需在 Mac 窗口撤销。")
            } catch (_: Exception) {
                PairingPanel((if (remote) "Mac 已撤销。" else "远端授权未变。") +
                    "本机清理未确认，请重试。", link, damaged = true)
            }
        }
    }
}
