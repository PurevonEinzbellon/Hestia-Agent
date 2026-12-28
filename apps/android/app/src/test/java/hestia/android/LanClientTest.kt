package hestia.android

import java.io.ByteArrayInputStream
import java.io.IOException
import java.security.KeyPairGenerator
import java.security.spec.ECGenParameterSpec
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertIs

class LanClientTest {
    @Test
    fun qr_endpoint_requires_a_canonical_private_address_and_pinned_key() {
        val pin = "a".repeat(64)
        val endpoint = Endpoint("192.168.5.5", 41857, pin)
        assertEquals("H5B1:192.168.5.5:41857:$pin", endpoint.encode())
        assertEquals(endpoint, Endpoint.parse(endpoint.encode()))
        assertFailsWith<IllegalArgumentException> { Endpoint("8.8.8.8", 41857, pin) }
        assertFailsWith<IllegalArgumentException> { Endpoint("192.168.5.5", 41857, "a") }
        assertFailsWith<IllegalArgumentException> {
            Endpoint.parse("H5B1:192.168.005.5:41857:$pin")
        }
        assertFailsWith<IllegalArgumentException> { Invite("H5B1:192.168.5.5:41857:$pin") }
    }

    @Test
    fun signed_join_reply_is_bounded_and_verb_specific() {
        assertIs<Reply.Verify>(decode("join", "verify ${"f".repeat(32)}"))
        assertEquals(Reply.Denied, decode("read", "denied"))
        assertEquals(Reply.Waiting, decode("confirm", "waiting"))
        assertEquals(Reply.Paired, decode("confirm", "paired"))
        assertEquals(Reply.Paired, decode("status", "paired"))
        assertFailsWith<IOException> { decode("status", "sample {}") }
        assertEquals(Reply.Revoked, decode("revoke", "revoked"))
        assertFailsWith<IOException> { decode("read", "paired") }
        assertFailsWith<IllegalArgumentException> { decode("join", "verify ${"f".repeat(31)}") }
    }

    @Test
    fun stored_sample_round_trips_without_claiming_phone_registration() {
        val source = HandoffSnapshotParser.parse(
            """{"kind":"status_projection","client":"android","tasks":[{
            "target":"m5b-012345abcdef","title":"M5B Core 连通测试",
            "revision":1,"control_version":1,"handoff_owner":"mac","handoff_pending":false,
            "handoff":{"phase":"mac_owned","generation":0,"device_id":null,
            "task_revision":1,"control_version":1,"valid_until":null,"registration_id":null}}]}"""
        ).tasks.single()
        val wire = snapshotJson(source)
        val restored = HandoffSnapshotParser.parse(wire).tasks.single()
        assertEquals(source, restored)
        assertEquals(HandoffPhase.MAC_OWNED, restored.handoff.phase)
        assertEquals(false, restored.pending)
        assertIs<Reply.Sample>(decode("read", "sample $wire"))
        // A nonzero Mac counter is valid, read-only historical evidence.
        // It is not the fresh, isolated sample allowed on the M5B channel.
        val older = snapshotJson(source.copy(handoff = source.handoff.copy(generation = 1)))
        assertEquals(1, HandoffSnapshotParser.parse(older).tasks.single().handoff.generation)
        assertFailsWith<IllegalArgumentException> { decode("read", "sample $older") }
        val other = snapshotJson(source.copy(title = "unexpected"))
        assertFailsWith<IllegalArgumentException> { decode("read", "sample $other") }
    }

    @Test
    fun frame_parser_rejects_missing_terminator_and_oversize() {
        assertEquals("hello", ByteArrayInputStream("hello\n".toByteArray()).line(5))
        assertFailsWith<IOException> {
            ByteArrayInputStream("123456\n".toByteArray()).line(5)
        }
        assertFailsWith<IOException> {
            ByteArrayInputStream("unfinished".toByteArray()).line(32)
        }
    }

    @Test
    fun keystore_compatible_ecdsa_key_uses_the_wire_proof_algorithm() {
        val key = KeyPairGenerator.getInstance("EC").run {
            initialize(ECGenParameterSpec("secp256r1"))
            generateKeyPair()
        }
        val signature = java.security.Signature.getInstance("SHA256withECDSA").run {
            initSign(key.private)
            update("synthetic".toByteArray())
            sign()
        }
        java.security.Signature.getInstance("SHA256withECDSA").run {
            initVerify(key.public)
            update("synthetic".toByteArray())
            assertEquals(true, verify(signature))
        }
        assertEquals(182, key.public.encoded.hex().length)
    }
}
