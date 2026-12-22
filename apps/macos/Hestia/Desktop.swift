import AppKit
import SwiftUI

@MainActor final class AppDelegate: NSObject, NSApplicationDelegate, NSPopoverDelegate {
    let model = Model()
    let panel = NSPopover()
    var status: NSStatusItem!
    var window: NSWindow!
    var previous: NSRunningApplication?
    var monitor: Task<Void, Never>?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        status = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        status.button?.image = NSImage(systemSymbolName: "flame.fill", accessibilityDescription: "Hestia")
        status.button?.target = self
        status.button?.action = #selector(toggle)
        model.showWindow = { [weak self] in self?.open() }
        panel.behavior = .transient
        panel.delegate = self
        panel.contentViewController = NSHostingController(rootView: Quick(model: model))
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 980, height: 690),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.title = "Hestia"
        window.contentView = NSHostingView(rootView: Desktop(model: model))
        window.center()
        model.run(.start(false))
        open()
        monitor = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(3))
                guard let self else { return }
                if window.isVisible || panel.isShown { model.refresh() }
            }
        }
        let center = NSWorkspace.shared.notificationCenter
        for event in [NSWorkspace.sessionDidResignActiveNotification, NSWorkspace.screensDidSleepNotification] {
            center.addObserver(self, selector: #selector(conceal), name: event, object: nil)
        }
    }

    @objc func conceal() { model.hidden = true; panel.close() }

    @objc func toggle() {
        if panel.isShown { panel.close(); return }
        guard let button = status.button else { return }
        previous = NSWorkspace.shared.frontmostApplication
        panel.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        model.refresh()
    }

    func popoverDidClose(_ notification: Notification) {
        if NSApp.isActive, previous?.processIdentifier != ProcessInfo.processInfo.processIdentifier {
            previous?.activate(options: [])
        }
        previous = nil
    }

    func open() {
        previous = nil
        panel.close()
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
        model.refresh()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        open()
        return true
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
    func applicationWillTerminate(_ notification: Notification) { monitor?.cancel() }
}
