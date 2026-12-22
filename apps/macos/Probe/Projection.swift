import Foundation

// Single-intent snapshots only; no device registration or system notification.
struct Projection: Codable {
    let protocol_version: Int
    let kind: String
    let client: String
    let request_id: String
    let transfer_status: String
    let acceptance_status: String?
    let registration_status: String?
    let effect_status: String?

    static func read(_ data: Data) -> Projection? {
        guard let text = String(data: data, encoding: .utf8),
              let p = try? JSONDecoder().decode(Self.self, from: data),
              p.protocol_version == 1, p.kind == "status_projection", p.client == "macos",
              p.request_id.wholeMatch(of: /[A-Za-z0-9._:\-]{1,128}/) != nil,
              ["pending_transfer", "received"].contains(p.transfer_status),
              p.acceptance_status == nil || (p.acceptance_status == "accepted" && p.transfer_status == "received"),
              p.registration_status == nil || (p.registration_status == "registered" && p.acceptance_status != nil),
              p.effect_status == nil || (["effect_unknown", "completed"].contains(p.effect_status) && p.acceptance_status != nil)
        else { return nil }

        // v1 is flat and no allowed key or value can contain a comma. Count before
        // JSONDecoder can silently discard duplicates, explicit nulls or extra keys.
        let optional = [p.acceptance_status, p.registration_status, p.effect_status].compactMap { $0 }
        guard data.count(where: { $0 == 44 }) == 4 + optional.count,
              text.contains(/:\s*1\s*[,}]/)
        else { return nil }
        return p
    }

    var label: String {
        if effect_status == "completed" { return "效果已确认" }
        if effect_status == "effect_unknown" { return "效果待核" }
        if registration_status != nil { return "已登记" }
        if acceptance_status != nil { return "已接下" }
        return transfer_status == "received" ? "已收到" : "待传输"
    }

    var lockScreen: String { "有一条更新" }
}
