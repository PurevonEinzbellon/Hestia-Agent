package hestia.android

import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.add

internal fun snapshotJson(task: ReminderRecord): String =
    buildJsonObject {
        put("kind", "status_projection")
        put("client", "android")
        putJsonArray("tasks") {
            add(buildJsonObject {
                put("target", task.target); put("title", task.title)
                put("revision", task.revision); put("control_version", task.controlVersion)
                put("handoff_owner", task.owner); put("handoff_pending", task.pending)
                put("handoff", buildJsonObject {
                    put("phase", task.handoff.phase.wire); put("generation", task.handoff.generation)
                    put("device_id", task.handoff.deviceId)
                    put("task_revision", task.handoff.taskRevision)
                    put("control_version", task.handoff.controlVersion)
                    put("valid_until", task.handoff.validUntil)
                    put("activate_by", task.handoff.activateBy)
                    put("registration_id", task.handoff.registrationId)
                })
            })
        }
    }.toString()

