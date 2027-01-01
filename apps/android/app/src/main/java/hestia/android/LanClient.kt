package hestia.android

import java.io.IOException
import java.io.InputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.security.KeyPair
import java.security.MessageDigest
import java.security.Signature
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocket
import javax.net.ssl.X509TrustManager

private val digest = Regex("[0-9a-f]{64}")
private val attempt = Regex("[0-9a-f]{32}")

internal data class Endpoint(val host: String, val port: Int, val pin: String) {
    init {
        val octets = host.split(".").map {
            require(it.matches(Regex("0|[1-9][0-9]{0,2}")))
            it.toInt().also { n -> require(n <= 255) }
        }
        require(octets.size == 4 && (octets[0] == 10 ||
            octets[0] == 172 && octets[1] in 16..31 ||
            octets[0] == 192 && octets[1] == 168))
        require(port in 1024..65535 && digest.matches(pin))
    }

    fun encode() = "H5B1:$host:$port:$pin"

    companion object {
        fun parse(text: String): Endpoint {
            val parts = text.split(':')
            require(parts.size == 4 && parts[0] == "H5B1")
            return Endpoint(parts[1], parts[2].toInt(), parts[3]).also { require(it.encode() == text) }
        }
    }
}

internal class Invite(text: String) {
    val endpoint: Endpoint
    val ticket: String
    init {
        require(text.length <= 160)
        endpoint = Endpoint.parse(text.substringBeforeLast(':'))
        ticket = text.substringAfterLast(':')
        require(digest.matches(ticket))
    }
}

internal fun ByteArray.hex() = joinToString("") { "%02x".format(it) }

internal class MacTrust(private val pin: String) : X509TrustManager {
    override fun getAcceptedIssuers() = emptyArray<X509Certificate>()
    override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) {
        throw CertificateException()
    }
    override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
        val leaf = chain.singleOrNull() ?: throw CertificateException()
        leaf.checkValidity()
        val actual = MessageDigest.getInstance("SHA-256").digest(leaf.publicKey.encoded).hex()
        if (actual != pin) throw CertificateException()
    }
}

internal fun InputStream.line(limit: Int): String {
    val data = ByteArray(limit)
    for (i in 0..limit) {
        val b = read()
        if (b == 10) return data.decodeToString(0, i, throwOnInvalidSequence = true)
        if (b < 0 || i == limit) throw IOException("invalid_frame")
        data[i] = b.toByte()
    }
    throw IOException()
}

internal sealed interface Reply {
    class Verify(val id: String) : Reply
    class Sample(val task: ReminderRecord) : Reply
    data object Empty : Reply
    data object Disabled : Reply
    data object Waiting : Reply
    data object Paired : Reply
    data object Revoked : Reply
    data object Denied : Reply
}

internal fun ReminderRecord.isProbeSample() =
    target.matches(Regex("m5b-[0-9a-f]{12}")) && title == "M5B Core 连通测试" &&
        handoff.generation == 0 && revision == 1 && controlVersion == 1 &&
        handoff.phase == HandoffPhase.MAC_OWNED && !pending

internal fun decode(verb: String, text: String): Reply = when {
    text == "denied" -> Reply.Denied
    verb == "sync" && text == "disabled" -> Reply.Disabled
    verb == "sync" && text == "empty" -> Reply.Empty
    verb in setOf("sync", "saved", "act", "registered", "verify") && text.startsWith("event ") ->
        BusinessReply.parse(text.drop(6))
    text == "waiting" && verb in listOf("confirm", "read", "status") -> Reply.Waiting
    text == "paired" && verb in listOf("confirm", "status") -> Reply.Paired
    text == "revoked" && verb == "revoke" -> Reply.Revoked
    verb == "join" && text.startsWith("verify ") ->
        Reply.Verify(text.drop(7).also { require(attempt.matches(it)) })
    verb == "read" && text.startsWith("sample ") -> {
        val task = HandoffSnapshotParser.parse(text.drop(7)).tasks.single()
        require(task.isProbeSample())
        Reply.Sample(task)
    }
    else -> throw IOException("unexpected_reply")
}

internal fun exchange(
    endpoint: Endpoint, keys: KeyPair, verb: String, argument: String = "-",
    socket: () -> Socket,
): Reply {
    val context = SSLContext.getInstance("TLS")
    context.init(null, arrayOf(MacTrust(endpoint.pin)), null)
    return socket().use { raw ->
        raw.soTimeout = 4000
        raw.connect(InetSocketAddress(endpoint.host, endpoint.port), 3000)
        (context.socketFactory.createSocket(raw, endpoint.host, endpoint.port, true) as SSLSocket).use { tls ->
            tls.enabledProtocols = tls.supportedProtocols.filter {
                it == "TLSv1.3" || it == "TLSv1.2"
            }.toTypedArray()
            tls.startHandshake()
            val stream = tls.inputStream.buffered()
            val hello = stream.line(70)
            require(hello.startsWith("H5B1 ") && digest.matches(hello.drop(5)))
            val proof = "H5B1 ${endpoint.pin} ${hello.drop(5)} $verb $argument"
            val signature = Signature.getInstance("SHA256withECDSA").run {
                initSign(keys.private)
                update(proof.toByteArray())
                sign().hex()
            }
            val request = "$verb $argument ${keys.public.encoded.hex()} $signature\n"
            tls.outputStream.write(request.toByteArray())
            tls.outputStream.flush()
            decode(verb, stream.line(4096))
        }
    }
}
