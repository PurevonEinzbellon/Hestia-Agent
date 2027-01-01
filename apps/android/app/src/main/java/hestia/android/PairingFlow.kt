package hestia.android

import java.io.IOException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive

internal class LostPhoneKey : IllegalStateException("phone_key_missing_or_changed")

/** Include the current phone public key identity when comparing two UI snapshots.
 * The same Mac may be re-paired at precisely the same address. */
internal data class Link(val endpoint: Endpoint, val phoneId: String, val attempt: String? = null) {
    init {
        require(phoneId.matches(Regex("[0-9a-f]{64}")))
        require(attempt == null || attempt.matches(Regex("[0-9a-f]{32}")))
    }
    val paired get() = attempt == null
}

/** A terminal reply requires the same pinned Mac and installation as the first exchange. */
internal suspend fun pollPairing(
    attempt: String,
    send: (String, String) -> Reply,
    now: () -> Long = System::nanoTime,
    pause: suspend () -> Unit = { delay(1_000) },
): Reply {
    val started = now()
    while (now() - started < 120_000_000_000L) {
        currentCoroutineContext().ensureActive()
        try {
            val reply = send("confirm", attempt)
            // The Mac may have restarted after recording consent. Query identity
            // without treating the old attempt as a grant or fetching a sample.
            val result = if (reply == Reply.Denied) send("status", "-") else reply
            if (result != Reply.Waiting) return result
        } catch (_: IOException) {
            // The last signed request might already be committed. Never rotate
            // or erase the key merely because its response failed to arrive.
        }
        pause()
    }
    return Reply.Waiting
}

internal fun reconnect(
    original: Endpoint,
    discover: (Endpoint) -> Endpoint?,
    send: (Endpoint) -> Reply,
): Pair<Endpoint, Reply> {
    return try {
        original to send(original)
    } catch (e: IOException) {
        val fresh = discover(original) ?: throw e
        if (fresh == original || fresh.pin != original.pin) throw e
        fresh to send(fresh)
    }
}

/** Only a unique on-link Wi-Fi hint can be tried; it is not proof of identity. */
internal fun resolvedHost(
    original: Endpoint, hosts: List<String>, port: Int, reachable: (Endpoint) -> Boolean,
): String? = hosts.distinct().filter { host ->
    runCatching { reachable(original.copy(host = host, port = port)) }.getOrDefault(false)
}.singleOrNull()

/** Ignore duplicate discoveries and late callbacks after the bounded wait. */
internal class Discovery(private val endpoint: Endpoint) {
    private val done = CountDownLatch(1)
    private var resolving = false
    private var closed = false
    private var result: Endpoint? = null

    @Synchronized fun begin(serviceName: String): Boolean {
        if (closed || resolving || serviceName != "Hestia-" + endpoint.pin.take(12)) return false
        resolving = true
        return true
    }

    @Synchronized fun finish(host: String? = null, port: Int = 0) {
        if (closed) return
        closed = true
        if (resolving && host != null) {
            result = runCatching { endpoint.copy(host = host, port = port) }.getOrNull()
        }
        done.countDown()
    }

    fun await(millis: Long = 3_000): Endpoint? {
        val signalled = done.await(millis, TimeUnit.MILLISECONDS)
        return synchronized(this) {
            closed = true
            if (signalled) result else null
        }
    }
}

internal data class LocalRoute<T>(val network: T, val prefix: Int, val wifi: Boolean, val vpn: Boolean)

/** Never choose the first of two equally specific LANs or route over a VPN. */
internal fun <T> localWifi(routes: List<LocalRoute<T>>): T {
    val eligible = routes.filter { it.wifi && !it.vpn && it.prefix > 0 }
    val best = eligible.maxOfOrNull { it.prefix } ?: throw IOException("no_local_wifi")
    return eligible.filter { it.prefix == best }.map { it.network }.distinct().singleOrNull()
        ?: throw IOException("ambiguous_local_wifi")
}
