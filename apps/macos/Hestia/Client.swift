import Darwin
import CoreServices
import Foundation
import ServiceManagement

struct WindowPlan: Codable, Sendable {
    var zone = TimeZone.current.identifier
    var due: Int?
    var after: Int?
    var deadline: Int?
    var margin: Int?
    var minimum: Int?
    var notice: Int?
}

struct Command: Encodable, Sendable {
    var protocol_version = 1
    var kind: String
    var request_id: String?
    var occurred_at: Int?
    var target: String?
    var title: String?
    var schedule: WindowPlan?
    var once: Bool?
    var revision: Int?
    var until: Int?
    var offset: Int?
    var text, zone, grant, parent, replace, claim, scope: String?
    var epoch, role, token, model, purpose, source, alias: String?
    var enabled: Bool?

    static func write(_ kind: String, task: LocalTask? = nil) -> Command {
        Command(kind: kind, request_id: UUID().uuidString, occurred_at: Int(Date().timeIntervalSince1970),
                target: task?.target, revision: kind == "cancel" ? nil : task?.revision)
    }
}

struct Evidence: Decodable, Identifiable, Sendable {
    let operation: String
    let result: String
    let submitted: Int
    let stage: String
    var id: String { operation }
}

struct LocalTask: Decodable, Identifiable, Sendable {
    let target, title, status: String
    let revision, rank: Int
    let stopped, once, read, acknowledged, elapsed, paused: Bool
    let schedule: WindowPlan?
    let plan, handoff_warning: String?
    let wake, snooze: Int?
    let notices: [Evidence]
    var id: String { target }
}

struct Reply: Decodable, Sendable {
    struct Receipt: Decodable, Sendable {
        let request_id, kind: String
        let action, target, purpose, scope, cleanup, plan: String?
        let wake: Int?
        let revision: Int?
        let enabled: Bool?
    }
    let memories: [PinnedMemory]?
    let memory: PinnedMemory?
    let affected_count: Int?
    let more: Bool?
    let automatic_capture: Bool?
    let claim, scope: String?
    let ok: Bool
    let code, mode: String?
    let permission: Int?
    let held, isolated, drained: Bool?
    let tasks: [LocalTask]?
    let receipt: Receipt?
    let epoch: String?
    let grants: [String:String]?
    let turns: [Turn]?
    let usage: [Charge]?
    let preview: Mapping?
    let memory_answer: LocalMemoryAnswer?
    let worker_error: Bool?
}

enum ServiceError: Error {
    case offline, incompatible, failed, refused(String), waiting, stopped
    case loginUnconfirmed
}

// Registration is not a running Core. Only the matching handshake and the
// current registration state together confirm a switch in either direction.
struct LoginTransition {
    let status: () -> SMAppService.Status
    let snapshot: () throws -> Reply
    let drain: () throws -> Void
    let register: () throws -> Void
    let unregister: () throws -> Void
    let waitForAgent: () throws -> Reply
    let startManual: () throws -> Reply

    private var disabled: Bool {
        let value = status()
        return value == .notRegistered || value == .notFound
    }

    func change(_ enable: Bool) throws -> Reply {
        let current: Reply?
        do { current = try snapshot() }
        catch ServiceError.offline { current = nil }
        // A failed identity check or a malformed response is not an absent service.
        if let current, current.mode != "agent" && current.mode != "manual" {
            throw ServiceError.incompatible
        }
        if enable {
            if status() == .requiresApproval { throw ServiceError.waiting }
            if status() == .enabled {
                if let current, current.mode == "agent" { return current }
                if current != nil { throw ServiceError.loginUnconfirmed }
            } else {
                guard let current else { throw ServiceError.offline }
                guard current.mode == "manual", disabled else { throw ServiceError.loginUnconfirmed }
                try drain()
                do { try register() } catch {
                    if disabled { _ = try? startManual() }
                    throw ServiceError.loginUnconfirmed
                }
                if status() == .requiresApproval { throw ServiceError.waiting }
                guard status() == .enabled else { throw ServiceError.loginUnconfirmed }
            }
            let reply = try waitForAgent()
            guard reply.mode == "agent", status() == .enabled else { throw ServiceError.loginUnconfirmed }
            return reply
        }
        if disabled {
            if let current, current.mode == "manual" { return current }
            if current != nil { throw ServiceError.loginUnconfirmed }
        } else {
            if current?.mode == "agent" { try drain() }
            do { try unregister() } catch { throw ServiceError.loginUnconfirmed }
            guard disabled else { throw ServiceError.loginUnconfirmed }
        }
        // The normal start path respects an explicit stop. Never force resume.
        let reply = try startManual()
        guard reply.mode == "manual", disabled else { throw ServiceError.loginUnconfirmed }
        return reply
    }
}

enum Client {
    static let app = Bundle.main.bundleURL
    static let helper = app.appendingPathComponent("Contents/Helpers/HestiaCore.app")
    static let identifier = Bundle.main.bundleIdentifier!
    static let agentName = identifier + ".core.plist"
    static var agent: SMAppService { .agent(plistName: agentName) }
    static var profile: URL {
        let home = identifier == "org.hestia.m3a.check"
            ? URL(fileURLWithPath: ProcessInfo.processInfo.environment["HOME"]!)
            : FileManager.default.homeDirectoryForCurrentUser
        return home.appendingPathComponent("Library/Application Support/" + identifier)
    }
    static let snapshot = Command(kind: "snapshot", offset: 0)
    static var stopped: Bool {
        let path = profile.appendingPathComponent("stopped")
        return (try? String(contentsOf: path, encoding: .utf8)) == String(loginSession())
    }

    static func exchange(_ command: Command) throws -> Reply {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { throw ServiceError.failed }
        defer { close(fd) }
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        let bytes = profile.appendingPathComponent("core.sock").path.utf8CString.map { UInt8(bitPattern: $0) }
        guard bytes.count <= MemoryLayout.size(ofValue: address.sun_path) else { throw ServiceError.failed }
        withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: bytes) }
        var timeout = timeval(tv_sec: 5, tv_usec: 0)
        for option in [SO_SNDTIMEO, SO_RCVTIMEO] {
            guard setsockopt(fd, SOL_SOCKET, option, &timeout, socklen_t(MemoryLayout.size(ofValue: timeout))) == 0 else {
                throw ServiceError.failed
            }
        }
        var one: Int32 = 1
        _ = setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, 4)
        let connected = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard connected == 0 else { throw ServiceError.offline }
        guard trustedPeer(fd, expected: helper) else { throw ServiceError.incompatible }

        func read(_ count: Int) throws -> Data {
            var buffer = Data(count: count)
            let size = buffer.withUnsafeMutableBytes { recv(fd, $0.baseAddress!, count, MSG_WAITALL) }
            guard size == count else { throw ServiceError.failed }
            return buffer
        }
        func frame() throws -> Data {
            let size = Int(try read(4).reduce(UInt32(0)) { ($0 << 8) | UInt32($1) })
            guard (1...1_048_576).contains(size) else { throw ServiceError.incompatible }
            return try read(size)
        }
        func sendFrame(_ data: Data) throws {
            var size = UInt32(data.count).bigEndian
            let payload = Data(bytes: &size, count: 4) + data
            try payload.withUnsafeBytes { buffer in
                var sent = 0
                while sent < payload.count {
                    let n = send(fd, buffer.baseAddress!.advanced(by: sent), payload.count - sent, 0)
                    guard n > 0 else { throw ServiceError.failed }
                    sent += n
                }
            }
        }
        struct Hello: Decodable { let protocol_version: Int; let capability, generation, nonce: String }
        let data = try frame()
        let hello = try JSONDecoder().decode(Hello.self, from: data)
        guard hello.protocol_version == 1, hello.capability == "mac_memory_v1",
              hello.generation.count == 32, hello.nonce.count == 32 else { throw ServiceError.incompatible }
        try sendFrame(data)
        try sendFrame(JSONEncoder().encode(command))
        let response = try JSONDecoder().decode(Reply.self, from: frame())
        guard response.ok else { throw ServiceError.refused(response.code ?? "invalid_command") }
        guard response.receipt?.request_id == command.request_id,
              command.kind != "snapshot" || response.tasks != nil,
              command.kind != "dialogue" || (response.epoch != nil && response.turns != nil && response.usage != nil) else { throw ServiceError.incompatible }
        if command.kind == "memory_list" {
            guard let items = response.memories, items.count <= 20, response.more != nil,
                  response.automatic_capture != nil,
                  items.allSatisfy({ $0.subject == "self" && ["explicit", "experience"].contains($0.reason) && !$0.cloud_authorized })
            else { throw ServiceError.incompatible }
        } else if command.kind == "memory_review" {
            guard let item = response.memory, item.id == command.target, item.revision == command.revision,
                  response.claim?.count == 32, response.scope == "local_memory_only"
            else { throw ServiceError.incompatible }
        } else if command.kind == "memory_capture" {
            guard let receipt = response.receipt, receipt.kind == "memory_capture_receipt",
                  receipt.request_id == command.request_id, receipt.enabled == command.enabled
            else { throw ServiceError.incompatible }
        } else if command.kind.hasPrefix("memory_") {
            guard let receipt = response.receipt, receipt.kind == "memory_receipt",
                  receipt.target == command.target, receipt.action == String(command.kind.dropFirst(7)),
                  receipt.revision == (command.revision ?? 0) + 1, receipt.purpose == command.purpose,
                  receipt.scope == command.scope, command.kind != "memory_delete" || receipt.cleanup == "local_logical"
            else { throw ServiceError.incompatible }
        }
        return response
    }

    static func start(resume: Bool = false) throws -> Reply {
        do { return try exchange(snapshot) } catch ServiceError.offline {}
        if stopped && !resume { throw ServiceError.stopped }
        if agent.status == .requiresApproval { throw ServiceError.waiting }
        if agent.status == .enabled {
            if resume {
                try agent.unregister()
                if stopped { try FileManager.default.removeItem(at: profile.appendingPathComponent("stopped")) }
                try agent.register()
            }
        } else {
            if identifier != "org.hestia.m3a.check" {
                guard LSRegisterURL(helper as CFURL, true) == noErr else { throw ServiceError.failed }
            }
            let task = Process()
            task.executableURL = helper.appendingPathComponent("Contents/MacOS/HestiaCore")
            task.arguments = [resume ? "--resume" : "--manual"]
            task.standardInput = FileHandle.nullDevice
            task.standardOutput = FileHandle.nullDevice
            task.standardError = FileHandle.nullDevice
            try task.run()
        }
        return try awaitReady()
    }

    static func awaitReady() throws -> Reply {
        for _ in 0..<60 {
            do { return try exchange(snapshot) } catch ServiceError.offline { usleep(100_000) }
        }
        throw ServiceError.offline
    }

    static func drain(explicit: Bool) throws {
        let reply = try exchange(Command(kind: explicit ? "shutdown" : "switch"))
        guard reply.drained == true else { throw ServiceError.failed }
        for _ in 0..<40 {
            if !FileManager.default.fileExists(atPath: profile.appendingPathComponent("core.sock").path) { return }
            usleep(50_000)
        }
        throw ServiceError.failed
    }

    static func login(_ enable: Bool) throws -> Reply {
        try LoginTransition(status: { agent.status }, snapshot: { try exchange(snapshot) },
                            drain: { try drain(explicit: false) }, register: { try agent.register() },
                            unregister: { try agent.unregister() }, waitForAgent: awaitReady,
                            startManual: { try start() }).change(enable)
    }
}
