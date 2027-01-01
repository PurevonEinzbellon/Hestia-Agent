package hestia.android

import java.io.IOException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.yield

class PairingFlowTest {
    @Test fun operationFailureHintOnlyExposesBoundedDiagnosticCodes() {
        assertEquals("verification_not_confirmed", operationFailureHint(IOException("verification_not_confirmed")))
        assertEquals("IOException", operationFailureHint(IOException("Socket closed")))
    }

    private val endpoint = Endpoint("192.168.3.8", 41857, "a".repeat(64))
    private val id = "b".repeat(32)
    private val candidate = Link(endpoint, "f".repeat(64), id)

    @Test
    fun lost_final_reply_retries_the_same_attempt_and_never_fetches_a_sample() = runBlocking {
        var elapsed = 0L
        var count = 0
        val result = pollPairing(id, { verb, arg ->
            assertEquals("confirm", verb)
            assertEquals(id, arg)
            when (++count) {
                1 -> Reply.Waiting
                2 -> throw IOException("reply lost")
                else -> Reply.Paired
            }
        }, { elapsed }, { elapsed += 1_000_000_000L })
        assertEquals(Reply.Paired, result)
        assertEquals(3, count)
    }

    @Test
    fun restarted_mac_only_recovers_current_identity() = runBlocking {
        for (grant in listOf(Reply.Paired, Reply.Denied)) {
            val requests = mutableListOf<Pair<String, String>>()
            val result = pollPairing(id, { verb, arg ->
                requests.add(verb to arg)
                if (verb == "confirm") Reply.Denied else grant
            })
            assertEquals(grant, result)
            assertEquals(listOf("confirm" to id, "status" to "-"), requests)
        }
    }

    @Test
    fun polling_has_a_bound_and_propagates_cancellation() {
        var elapsed = 0L
        var count = 0
        val outcome = runBlocking {
            pollPairing(id, { _, _ -> count++; throw IOException() },
                { elapsed }, { elapsed += 60_000_000_000L })
        }
        assertEquals(2, count)
        assertEquals(Reply.Waiting, outcome)
        assertFailsWith<CancellationException> {
            runBlocking { pollPairing(id, { _, _ -> throw CancellationException() }) }
        }
    }

    @Test
    fun one_resolution_across_duplicate_callbacks_and_late_results_are_discarded() {
        val lookup = Discovery(endpoint)
        val name = "Hestia-" + endpoint.pin.take(12)
        assertFalse(lookup.begin("other"))
        val count = AtomicInteger()
        val start = CountDownLatch(1)
        val workers = List(8) { thread { start.await(); if (lookup.begin(name)) count.incrementAndGet() } }
        start.countDown()
        workers.forEach { it.join() }
        assertEquals(1, count.get())
        lookup.finish("192.168.3.7", 41857)
        lookup.finish()
        assertEquals(endpoint.copy(host = "192.168.3.7"), lookup.await(0))
        val timed = Discovery(endpoint)
        assertTrue(timed.begin(name))
        assertNull(timed.await(0))
        timed.finish("192.168.3.7", 41857)
        assertFalse(timed.begin(name))
        assertNull(timed.await(0))
    }

    @Test
    fun revoke_and_read_reconnect_to_a_new_address_with_original_pin_only() {
        val fresh = endpoint.copy(host = "192.168.3.9")
        val result = reconnect(endpoint, { fresh }) {
            if (it == endpoint) throw IOException()
            Reply.Revoked
        }
        assertEquals(fresh to Reply.Revoked, result)
        for (hint in listOf(null, endpoint, fresh.copy(pin = "c".repeat(64)))) {
            assertFailsWith<IOException> {
                reconnect(endpoint, { hint }) {
                    assertEquals(endpoint, it)
                    throw IOException()
                }
            }
        }
        assertEquals(endpoint to Reply.Denied, reconnect(endpoint, { error("must not rediscover") }) {
            Reply.Denied
        })
    }

    @Test
    fun discovery_accepts_only_one_distinct_direct_private_ipv4() {
        val first = "192.168.3.7"
        val second = "192.168.3.9"
        val hints = listOf("fe80::1", "8.8.8.8", "10.0.0.5", first, first)
        assertEquals(first, resolvedHost(endpoint, hints, 41857) {
            if (it.host == "10.0.0.5") throw IOException("no network")
            true
        })
        assertNull(resolvedHost(endpoint, listOf(first, second), 41857) { true })
        assertNull(resolvedHost(endpoint, listOf(first), 0) { true })
        assertNull(resolvedHost(endpoint, listOf(first), 41857) { false })
    }

    @Test
    fun no_vpn_default_route_or_ambiguous_network() {
        val lan = LocalRoute("wifi", 24, true, false)
        val invalid = listOf(lan.copy(vpn = true), lan.copy(wifi = false), lan.copy(prefix = 0))
        assertFailsWith<IOException> { localWifi(invalid) }
        assertFailsWith<IOException> { localWifi(listOf(lan, lan.copy(network = "second"))) }
        assertEquals("wifi", localWifi(invalid + lan + lan.copy(network = "second", prefix = 16)))
    }

    private inner class FakePhone : LinkStore, SnapshotStore {
        var stored: Link? = candidate
        var confirmation = CompletableDeferred<Reply>()
        var remote = Reply.Revoked as Reply
        var authorization = Reply.Paired as Reply
        var missing = false
        var cache: HandoffSnapshot? = null
        var revocations = 0
        var erasures = 0
        var clearFails = false
        var clears = 0
        var beforeErase = {}
        override fun saved(): Link? {
            if (missing) throw LostPhoneKey()
            return stored
        }
        override fun join(invite: Invite) = error("no new key expected")
        override suspend fun confirm(): Reply {
            return confirmation.await().also { if (it == Reply.Paired) stored = candidate.copy(attempt = null) }
        }
        override fun status(): Reply = authorization
        override fun read() = error("no sample expected")
        override fun revoke(): Reply { revocations++; return remote }
        override fun forget() { beforeErase(); erasures++; stored = null; missing = false }
        override fun clear() { clears++; check(!clearFails); cache = null }
        override fun load(): HandoffSnapshot? = cache
        override fun save(raw: String) = error("no sample expected")
        fun controller(scope: CoroutineScope) = PairingController(this, this, scope, Dispatchers.Unconfined)
    }

    @Test
    fun status_never_reads_a_sample_or_invents_a_revocation() {
        val scope = CoroutineScope(Dispatchers.Unconfined)
        val phone = FakePhone()
        phone.stored = candidate.copy(attempt = null)
        val model = phone.controller(scope)
        model.checkStatus()
        assertTrue(model.panel.status.contains("已确认本机授权"))
        assertNull(model.panel.record)
        phone.authorization = Reply.Denied
        model.checkStatus()
        assertTrue(model.panel.status.contains("已拒绝"))
        assertEquals(phone.stored, model.panel.link)
        assertEquals(0, phone.erasures)
        assertEquals(0, phone.revocations)
        scope.cancel()
    }

    @Test
    fun missing_key_requires_explicit_reset_without_remote_claim() {
        val scope = CoroutineScope(Dispatchers.Unconfined)
        val phone = FakePhone()
        phone.missing = true
        val model = phone.controller(scope)
        assertTrue(model.panel.damaged && model.panel.status.contains("丢失"))
        model.forget(remote = true)
        model.join("not an invitation")
        assertEquals(0, phone.erasures)
        assertEquals(0, phone.revocations)
        model.forget(remote = false)
        assertEquals(1, phone.erasures)
        assertFalse(model.panel.damaged)
        assertTrue(model.panel.status.contains("需在 Mac 窗口撤销"))
        scope.cancel()
    }

    @Test
    fun a_valid_non_probe_cache_is_not_displayed_as_a_test_sample() {
        val scope = CoroutineScope(Dispatchers.Unconfined)
        val phone = FakePhone()
        phone.stored = candidate.copy(attempt = null)
        val task = ReminderRecord("demo", "unrelated", 1, 1, "mac", false,
            HandoffRecord(HandoffPhase.MAC_OWNED, 0, null, 1, 1, null, null))
        phone.cache = HandoffSnapshot(listOf(task))
        val model = phone.controller(scope)
        assertNull(model.panel.record)
        assertNull(phone.cache)
        assertEquals(0, phone.erasures)
        scope.cancel()
    }

    @Test
    fun cancelled_screen_keeps_pending_key_and_restores_after_restart() {
        val phone = FakePhone()
        val first = CoroutineScope(Dispatchers.Unconfined)
        val old = phone.controller(first)
        old.confirm()
        assertTrue(old.busy)
        old.forget(remote = false)
        first.cancel()
        assertEquals(candidate, phone.stored)
        assertEquals(0, phone.erasures)
        val second = CoroutineScope(Dispatchers.Unconfined)
        val next = phone.controller(second)
        assertEquals(candidate, next.panel.link)
        phone.confirmation.complete(Reply.Paired)
        next.confirm()
        assertTrue(next.panel.link?.paired == true)
        assertEquals(0, phone.erasures)
        second.cancel()
    }

    @Test
    fun local_erase_holds_the_busy_gate_until_io_returns() = runBlocking {
        val phone = FakePhone()
        val model = PairingController(phone, phone, this, Dispatchers.IO)
        val started = CompletableDeferred<Unit>()
        val release = CountDownLatch(1)
        phone.beforeErase = {
            started.complete(Unit)
            check(release.await(10, TimeUnit.SECONDS))
        }
        withTimeout(10_000) {
            while (model.busy) yield()
            try {
                model.forget(remote = false)
                started.await()
                assertTrue(model.busy)
                model.forget(remote = false)
                model.forget(remote = true)
                model.confirm()
                model.refresh()
            } finally {
                release.countDown()
            }
            while (model.busy) yield()
        }
        assertNull(model.panel.link)
        assertEquals(1, phone.erasures)
        assertEquals(0, phone.revocations)
    }

    @Test
    fun stale_screen_cannot_erase_a_replaced_link() {
        val phone = FakePhone()
        val scope = CoroutineScope(Dispatchers.Unconfined)
        val old = phone.controller(scope)
        val renewed = Link(endpoint.copy(pin = "c".repeat(64)), "d".repeat(64))
        phone.stored = renewed
        old.forget(remote = false)
        assertEquals(0, phone.erasures)
        assertEquals(renewed, phone.stored)
        assertEquals(renewed, old.panel.link)
        scope.cancel()
    }

    @Test
    fun same_mac_new_phone_key_is_not_authority_for_an_old_screen() {
        val phone = FakePhone()
        val scope = CoroutineScope(Dispatchers.Unconfined)
        phone.stored = candidate.copy(attempt = null)
        val local = phone.controller(scope)
        val remote = phone.controller(scope)
        val reader = phone.controller(scope)
        phone.stored = candidate
        phone.clearFails = true
        val damaged = phone.controller(scope)
        assertTrue(damaged.panel.damaged)
        phone.clearFails = false
        val renewed = Link(endpoint, "d".repeat(64))
        phone.stored = renewed
        val initialClears = phone.clears
        local.forget(remote = false)
        remote.forget(remote = true)
        reader.refresh()
        damaged.forget(remote = false)
        assertEquals(renewed, phone.stored)
        assertEquals(0, phone.erasures)
        assertEquals(0, phone.revocations)
        assertEquals(initialClears, phone.clears)
        listOf(local, remote, reader, damaged).forEach { assertEquals(renewed, it.panel.link) }
        scope.cancel()
    }

    @Test
    fun deletion_is_serialized_and_does_not_invent_a_remote_receipt() {
        val phone = FakePhone()
        val scope = CoroutineScope(Dispatchers.Unconfined)
        val model = phone.controller(scope)
        phone.remote = Reply.Denied
        model.forget(remote = true)
        assertEquals(1, phone.revocations)
        assertEquals(0, phone.erasures)
        assertEquals(candidate, model.panel.link)
        phone.remote = Reply.Revoked
        phone.clearFails = true
        model.forget(remote = true)
        assertTrue(model.panel.damaged)
        assertTrue(model.panel.status.contains("Mac 已撤销"))
        assertEquals(0, phone.erasures)
        phone.clearFails = false
        model.forget(remote = false)
        assertEquals(1, phone.erasures)
        assertNull(model.panel.link)
        assertEquals(2, phone.revocations)
        scope.cancel()
    }
}
