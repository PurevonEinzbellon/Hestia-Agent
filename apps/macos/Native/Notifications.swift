import Foundation
import Synchronization
import UserNotifications

// The helper, not the menu-bar process, owns notification authorization and receipts.
private let results = Mutex<[String: String]>([:])
struct SettingsCache: Sendable {
    private var requested = 0
    private var applied = 0
    private(set) var status: Int32 = -1

    mutating func begin() -> Int {
        requested += 1
        return requested
    }

    mutating func finish(_ request: Int, status: Int32) {
        guard request > applied, request <= requested else { return }
        applied = request
        self.status = status
    }
}

private let authorization = Mutex(SettingsCache())

private func refresh() {
    let request = authorization.withLock { $0.begin() }
    UNUserNotificationCenter.current().getNotificationSettings { settings in
        let status: Int32
        switch settings.authorizationStatus {
        case .authorized, .provisional: status = 2
        case .notDetermined: status = 0
        default: status = 1
        }
        authorization.withLock { $0.finish(request, status: status) }
    }
}

@_cdecl("hestia_settings")
public func settings(_ request: Int32) -> Int32 {
    if request == 1 {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in
            refresh()
        }
    } else if request == 0 {
        refresh()
    }
    return authorization.withLock { $0.status }
}

@_cdecl("hestia_post")
public func post(_ operation: UnsafePointer<CChar>) {
    let identifier = String(cString: operation)
    let status = authorization.withLock { $0.status }
    guard status == 2 else {
        results.withLock { $0[identifier] = status == 1 ? "denied" : "unavailable" }
        return
    }
    let content = UNMutableNotificationContent()
    content.title = "Hestia"
    content.body = "有一项提醒到期了。打开 Hestia 查看。"
    content.sound = .default
    let request = UNNotificationRequest(identifier: identifier, content: content, trigger: nil)
    UNUserNotificationCenter.current().add(request) { error in
        results.withLock {
            if $0[identifier] != "visible" { $0[identifier] = error == nil ? "system" : "failed" }
        }
    }
}

@_cdecl("hestia_reconcile")
public func reconcile() {
    UNUserNotificationCenter.current().getDeliveredNotifications { delivered in
        results.withLock { rows in
            for item in delivered { rows[item.request.identifier] = "visible" }
        }
    }
}

@_cdecl("hestia_results")
public func takeResults() -> UnsafeMutablePointer<CChar>? {
    let rows = results.withLock { rows in
        let copy = rows
        rows.removeAll()
        return copy
    }
    guard !rows.isEmpty, let data = try? JSONEncoder().encode(rows) else { return nil }
    return strdup(String(decoding: data, as: UTF8.self))
}

@_cdecl("hestia_free")
public func releaseResults(_ buffer: UnsafeMutablePointer<CChar>) {
    free(buffer)
}
