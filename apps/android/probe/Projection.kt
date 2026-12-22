package hestia.probe

import java.nio.charset.CharacterCodingException
import java.util.Base64
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.decodeFromJsonElement
import kotlinx.serialization.json.jsonObject

@Serializable
private data class Projection(
    val protocol_version: Int,
    val kind: String,
    val client: String,
    val request_id: String,
    val transfer_status: String,
    val acceptance_status: String? = null,
    val registration_status: String? = null,
    val effect_status: String? = null
) {
    val label: String get() = when {
        effect_status == "completed" -> "效果已确认"
        effect_status == "effect_unknown" -> "效果待核"
        registration_status != null -> "已登记"
        acceptance_status != null -> "已接下"
        transfer_status == "received" -> "已收到"
        else -> "待传输"
    }
    val lockScreen: String get() = "有一条更新"

    companion object {
        fun read(text: String): Projection {
            val fields = Json.parseToJsonElement(text).jsonObject
            // v1 contains only ASCII identifiers, enums and one integer. No valid
            // string contains a comma. Detect duplicates lost by the map decoder.
            require(text.count { it == ',' } + 1 == fields.size)
            require(fields["protocol_version"] == JsonPrimitive(1))
            require(fields.all { (name, value) ->
                name == "protocol_version" || (value is JsonPrimitive && value.isString)
            })
            val p = Json.decodeFromJsonElement<Projection>(fields)
            with(p) {
                require(kind == "status_projection" && client == "android")
                require(request_id.matches(Regex("[A-Za-z0-9._:-]{1,128}")))
                require(transfer_status in setOf("pending_transfer", "received"))
                if (acceptance_status != null) require(acceptance_status == "accepted" && transfer_status == "received")
                if (registration_status != null) require(registration_status == "registered" && acceptance_status != null)
                if (effect_status != null) require(effect_status in setOf("effect_unknown", "completed") && acceptance_status != null)
            }
            return p
        }
    }
}

fun main() {
    while (true) {
        val line = readlnOrNull() ?: break
        try {
            val bytes = Base64.getDecoder().decode(line)
            val p = Projection.read(bytes.decodeToString(throwOnInvalidSequence = true))
            println(p.label + "|" + p.lockScreen)
        } catch (_: IllegalArgumentException) {
            println("rejected")
        } catch (_: CharacterCodingException) {
            println("rejected")
        }
    }
}
