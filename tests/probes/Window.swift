import AppKit

// One disposable, non-activating window. No settings, notifications or login item.
@MainActor
final class CloseObserver: NSObject, NSWindowDelegate {
    private(set) var closes = 0

    func windowWillClose(_ notification: Notification) {
        closes += 1
    }
}

func report(_ event: String) {
    FileHandle.standardOutput.write(Data((event + "\n").utf8))
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
app.finishLaunching()

let observer = CloseObserver()
let panel = NSPanel(
    contentRect: NSRect(x: 32, y: 64, width: 220, height: 52),
    styleMask: [.titled, .closable, .nonactivatingPanel],
    backing: .buffered, defer: false
)
panel.title = "Hestia · 关窗计时探针"
panel.isReleasedWhenClosed = false
panel.isRestorable = false
panel.hidesOnDeactivate = false
panel.delegate = observer
panel.orderFront(nil)
guard panel.isVisible, observer.closes == 0 else { exit(10) }
report("visible")

// The coordinator arms its timer before acknowledging this short handshake.
guard readLine() == "close" else { exit(11) }
panel.close()
guard !panel.isVisible, observer.closes == 1 else { exit(12) }
report("closed")
