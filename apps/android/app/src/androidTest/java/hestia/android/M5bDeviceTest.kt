package hestia.android

import android.content.Context
import android.graphics.BitmapFactory
import androidx.test.platform.app.InstrumentationRegistry
import com.google.zxing.BinaryBitmap
import com.google.zxing.RGBLuminanceSource
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader
import java.io.File
import java.security.KeyStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Test

/** Each step is a fresh process. ADB carries fixtures and assertions, never the LAN exchange. */
class M5bDeviceTest {
    private val context = InstrumentationRegistry.getInstrumentation().targetContext
    private val name = "m5b_probe"
    private val preferences = context.getSharedPreferences(name, Context.MODE_PRIVATE)
    private val installation = Installation(context, name)
    private val queue = ReminderQueueStore(context.getSharedPreferences(name + "_queue", Context.MODE_PRIVATE))
    private val qr = File(context.cacheDir, "m5b-probe.png")
    private val receipt = File(context.cacheDir, "m5b-probe-result")
    private val alias = "hestia.$name.phone"

    private fun qrText(): String {
        val image = try { checkNotNull(BitmapFactory.decodeFile(qr.path)) } finally { qr.delete() }
        val pixels = IntArray(image.width * image.height)
        image.getPixels(pixels, 0, image.width, 0, 0, image.width, image.height)
        val source = RGBLuminanceSource(image.width, image.height, pixels)
        return QRCodeReader().decode(BinaryBitmap(HybridBinarizer(source))).text
    }

    @Test
    fun step() = runBlocking {
        receipt.delete()
        val step = InstrumentationRegistry.getArguments().getString("step")
        if (step == "clean") {
            qr.delete()
            queue.clear()
            installation.forget()
            check(installation.saved() == null && queue.load() == null)
            return@runBlocking
        }
        val model = PairingController(installation, queue, this, Dispatchers.IO)
        suspend fun idle(controller: PairingController = model) {
            withTimeout(30_000) { while (controller.busy) delay(20) }
        }
        idle()
        val before = model.panel.link
        suspend fun read() {
            model.refresh()
            idle()
            val record = checkNotNull(model.panel.record) { model.panel.status }
            check(record.isProbeSample() && queue.load()?.tasks?.single() == record)
            receipt.writeText(record.target)
        }
        suspend fun reconcile(action: String? = null): Checkpoint {
            model.reconcile(action)
            idle()
            val checkpoint = checkNotNull(model.panel.checkpoint) { model.panel.status }
            check(checkpoint == installation.business.load(checkNotNull(before)))
            return checkpoint
        }
        when (step) {
            "disabled" -> {
                model.reconcile()
                idle()
                check(model.panel.checkpoint == null && model.panel.status.contains("未开启 M5C"))
            }
            "lostSave" -> {
                val state = reconcile()
                check(state.event.savedId == null && state.event.revision == 1)
                check(model.panel.status.contains("未获可靠回执"))
            }
            "recoverSave" -> {
                check(checkNotNull(model.panel.checkpoint).event.savedId == null)
                val state = reconcile()
                receipt.writeText(state.event.instance + ":" + checkNotNull(state.event.savedId))
            }
            "lostAck" -> {
                val state = reconcile("ack")
                check(state.pending == "ack" && !state.event.acknowledged)
                check(model.panel.status.contains("未获可靠回执"))
            }
            "recoverAck" -> {
                check(model.panel.checkpoint?.pending == "ack")
                val state = reconcile()
                check(state.pending == null && state.event.acknowledged && !state.event.closed)
                check(state.event.revision == 2 && state.event.savedId != null)
                receipt.writeText(state.event.instance + ":" + checkNotNull(state.lastControl))
            }
            "yielded" -> {
                val event = reconcile().event
                check(event.generation == 1 && event.phase == "yielded" && event.savedId != null)
                receipt.writeText(event.instance + ":" + event.savedId)
            }
            "offlineStop" -> {
                val state = reconcile("stop")
                check(state.pending == "stop" && !state.event.closed && state.event.phase == "yielded")
                check(model.panel.status.contains("未获可靠回执"))
            }
            "cancelWins" -> {
                check(model.panel.checkpoint?.pending == "stop")
                val state = reconcile()
                check(state.pending == null && state.conflict && state.event.cancelled)
                check(!state.event.stopped && state.event.obsolete && state.event.savedId != null)
            }
            "freshStop" -> {
                val old = checkNotNull(model.panel.checkpoint)
                val fresh = reconcile()
                check(fresh.event.instance != old.event.instance && !fresh.event.closed)
                check(fresh.lastControl == null && !fresh.conflict)
                val stopped = reconcile("stop")
                check(stopped.event.stopped && !stopped.event.acknowledged && stopped.event.revision == 2)
                check(stopped.event.savedId != null && stopped.lastControl != null)
            }
            "businessRevoked" -> {
                check(model.panel.checkpoint?.event?.stopped == true)
                model.reconcile()
                idle()
                check(model.panel.status.contains("已拒绝") && model.panel.checkpoint == null)
                check(installation.business.load(checkNotNull(before)) == null)
            }
            "join" -> {
                check(before == null && !model.panel.damaged)
                model.join(qrText())
                idle()
                val link = checkNotNull(model.panel.link) { model.panel.status }
                check(!link.paired && installation.saved() == link)
                receipt.writeText(link.phoneId + ":" + link.attempt)
            }
            "confirm" -> {
                check(before?.attempt != null)
                model.confirm()
                idle()
                check(installation.saved() == before.copy(attempt = null)) { model.panel.status }
                check(queue.load() == null)
            }
            "read" -> read()
            "offline", "wrongPin" -> {
                check(before?.paired == true)
                if (step == "offline") check(model.panel.record != null)
                model.refresh()
                idle()
                check(model.panel.record == null && queue.load() == null && installation.saved() == before)
                val expected = if (step == "offline") "未获可靠回执" else "身份验证失败"
                check(model.panel.status.contains(expected)) { model.panel.status }
            }
            "rediscover" -> {
                check(before?.paired == true)
                model.checkStatus()
                idle()
                val after = checkNotNull(installation.saved())
                check(after.endpoint.port != before.endpoint.port && after.endpoint.pin == before.endpoint.pin &&
                    after.phoneId == before.phoneId && model.panel.status.contains("更新地址")) { model.panel.status }
                check(queue.load() == null && model.panel.record == null)
            }
            "staleIp" -> {
                check(before?.paired == true)
                // A private address outside this Wi-Fi prefix emulates a persisted pre-DHCP address.
                val stale = if (before.endpoint.host.startsWith("10.")) "192.168.255.254" else "10.255.255.254"
                check(preferences.edit().putString("endpoint", before.endpoint.copy(host = stale).encode()).commit())
                val restored = PairingController(installation, queue, this)
                idle(restored)
                check(restored.panel.link?.endpoint?.host == stale)
                restored.refresh()
                idle(restored)
                check(installation.saved() == before && restored.panel.status.contains("更新地址")) { restored.panel.status }
                receipt.writeText(checkNotNull(restored.panel.record).target)
            }
            "revoked" -> {
                check(before?.paired == true)
                model.refresh()
                idle()
                check(model.panel.status.contains("已拒绝") && model.panel.record == null)
                check(installation.status() == Reply.Denied && queue.load() == null)
                check(installation.saved() == before)
                model.forget(remote = false)
                idle()
                check(installation.saved() == null)
            }
            "loseKey" -> {
                check(before?.paired == true && queue.load() != null)
                KeyStore.getInstance("AndroidKeyStore").apply { load(null); deleteEntry(alias) }
            }
            "recover" -> {
                check(model.panel.damaged && model.panel.status.contains("丢失"))
                check(model.panel.record == null && queue.load() == null)
                model.forget(remote = false)
                idle()
                check(installation.saved() == null && !model.panel.damaged)
            }
            "revoke" -> {
                model.forget(remote = true)
                idle()
                check(model.panel.status.contains("Mac 已撤销") && installation.saved() == null)
                check(queue.load() == null && !model.panel.damaged)
            }
            else -> error("use make probe-m5b or probe-m5c")
        }
        Unit
    }
}
