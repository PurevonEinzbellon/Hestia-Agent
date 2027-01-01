package hestia.android

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.io.File
import java.io.IOException
import java.net.Inet4Address
import java.net.InetAddress
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.PublicKey
import java.security.spec.ECGenParameterSpec

internal class Installation(private val context: Context, private val name: String = "m5b") : LinkStore {
    override val business = BusinessSync(
        FileJournal(File(context.noBackupFilesDir, "$name-m5c.json")),
        AndroidSystemAlarm(context),
        send = { verb, argument -> query(verb, argument) },
    )
    private val preferences = context.getSharedPreferences(name, Context.MODE_PRIVATE)
    private val alias = "hestia.$name.phone"
    private fun store() = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
    private fun phoneId(key: PublicKey) = MessageDigest.getInstance("SHA-256").digest(key.encoded).hex()

    override fun saved(): Link? {
        val raw = preferences.getString("endpoint", null)
        val attempt = preferences.getString("attempt", null)
        if (raw == null) {
            check(attempt == null && !store().containsAlias(alias)) { "incomplete_installation" }
            return null
        }
        val certificate = store().getCertificate(alias) ?: throw LostPhoneKey()
        val id = phoneId(certificate.publicKey)
        // Older M5B records predate the local binding. A different current
        // key must never inherit a newer pairing checkpoint or its cache.
        val expected = preferences.getString("phone", null)
        if (expected != null && expected != id) throw LostPhoneKey()
        return Link(Endpoint.parse(raw), id, attempt)
    }

    private fun remember(link: Link) {
        check(preferences.edit().putString("endpoint", link.endpoint.encode())
            .putString("attempt", link.attempt).putString("phone", link.phoneId)
            .commit()) { "link_persist_failed" }
    }

    override fun forget() {
        business.clear()
        store().deleteEntry(alias)
        check(preferences.edit().clear().commit()) { "link_clear_failed" }
    }

    /** Runs as one serialized I/O operation. No confirm is sent before the durable checkpoint. */
    override fun join(invite: Invite): Link {
        check(saved() == null)
        val pair = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, "AndroidKeyStore").run {
            initialize(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
                .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
                .setDigests(KeyProperties.DIGEST_SHA256).build())
            generateKeyPair()
        }
        val reply = try {
            send(invite.endpoint, pair, "join", invite.ticket) as? Reply.Verify
                ?: throw IOException("join_refused")
        } catch (error: Exception) {
            // Only this fresh, never-confirmed installation may be discarded automatically.
            store().deleteEntry(alias)
            throw error
        }
        return Link(invite.endpoint, phoneId(pair.public), reply.id).also(::remember)
    }

    private fun keys(): KeyPair {
        val key = store().getEntry(alias, null) as? KeyStore.PrivateKeyEntry
            ?: throw IOException("missing_phone_key")
        return KeyPair(key.certificate.publicKey, key.privateKey)
    }

    @Suppress("DEPRECATION")
    private fun wifi(endpoint: Endpoint): Network {
        val cm = context.getSystemService(ConnectivityManager::class.java)
        val host = InetAddress.getByName(endpoint.host)
        return localWifi(cm.allNetworks.mapNotNull { network ->
            val caps = cm.getNetworkCapabilities(network) ?: return@mapNotNull null
            val prefix = cm.getLinkProperties(network)?.routes?.filter {
                !it.hasGateway() && it.matches(host)
            }?.maxOfOrNull { it.destination.prefixLength } ?: return@mapNotNull null
            LocalRoute(network, prefix, caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI),
                caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) ||
                    !caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN))
        })
    }

    private fun send(endpoint: Endpoint, keys: KeyPair, verb: String, argument: String = "-") =
        exchange(endpoint, keys, verb, argument) { wifi(endpoint).socketFactory.createSocket() }

    override suspend fun confirm(): Reply {
        val pending = checkNotNull(saved())
        val pair = keys()
        var endpoint = pending.endpoint
        val reply = pollPairing(checkNotNull(pending.attempt), { verb, argument ->
            val (resolved, result) = reconnect(endpoint, ::discover) { send(it, pair, verb, argument) }
            endpoint = resolved
            result
        })
        if (reply == Reply.Paired) remember(pending.copy(endpoint = endpoint, attempt = null))
        return reply
    }

    override fun status() = query("status")

    override fun read() = query("read")

    private fun query(verb: String, argument: String = "-"): Reply {
        val link = checkNotNull(saved())
        check(link.paired)
        val pair = keys()
        check(phoneId(pair.public) == link.phoneId)
        if (verb == "act" || verb == "saved") return send(link.endpoint, pair, verb, argument)
        val (fresh, result) = reconnect(link.endpoint, ::discover) { send(it, pair, verb, argument) }
        if (result is Reply.Sample || result == Reply.Paired || result is BusinessReply || result == Reply.Empty) {
            remember(link.copy(endpoint = fresh))
        }
        return result
    }

    override fun revoke(): Reply {
        val link = checkNotNull(saved())
        val pair = keys()
        return reconnect(link.endpoint, ::discover) { send(it, pair, "revoke") }.second
    }

    @Suppress("DEPRECATION")
    private fun discover(endpoint: Endpoint): Endpoint? {
        val nsd = context.getSystemService(NsdManager::class.java)
        val pending = Discovery(endpoint)
        val resolver = object : NsdManager.ResolveListener {
            override fun onResolveFailed(info: NsdServiceInfo, error: Int) { pending.finish() }
            override fun onServiceResolved(info: NsdServiceInfo) {
                // The first address on a dual-stack service may be link-local IPv6.
                val hosts = if (Build.VERSION.SDK_INT >= 34) info.hostAddresses else listOfNotNull(info.host)
                val network = if (Build.VERSION.SDK_INT >= 33) info.network else null
                val address = resolvedHost(endpoint, hosts.filterIsInstance<Inet4Address>()
                    .mapNotNull { it.hostAddress }, info.port) {
                    val route = wifi(it)
                    network == null || network == route
                }
                pending.finish(address, info.port)
            }
        }
        val lookup = object : NsdManager.DiscoveryListener {
            override fun onServiceFound(info: NsdServiceInfo) {
                if (pending.begin(info.serviceName)) {
                    runCatching { nsd.resolveService(info, resolver) }.onFailure { pending.finish() }
                }
            }
            override fun onDiscoveryStarted(type: String) {}
            override fun onDiscoveryStopped(type: String) { pending.finish() }
            override fun onStartDiscoveryFailed(type: String, error: Int) { pending.finish() }
            override fun onStopDiscoveryFailed(type: String, error: Int) {}
            override fun onServiceLost(info: NsdServiceInfo) {}
        }
        nsd.discoverServices("_hestia-m5b._tcp.", NsdManager.PROTOCOL_DNS_SD, lookup)
        return try { pending.await() }
        finally {
            pending.finish()
            runCatching { nsd.stopServiceDiscovery(lookup) }
        }
    }
}
