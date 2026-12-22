import AppKit

@main
enum Hestia {
    @MainActor static func main() {
        #if ACCEPTANCE
        if CommandLine.arguments.count == 2 {
            do { try Acceptance.run(CommandLine.arguments[1]) }
            catch { print("check failed: \(error) login=\(Client.agent.status.rawValue)"); exit(1) }
            return
        }
        #endif
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        withExtendedLifetime(delegate) { app.run() }
    }
}
