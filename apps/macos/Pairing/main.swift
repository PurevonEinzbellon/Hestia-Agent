import AppKit
import CoreImage
import CoreImage.CIFilterBuiltins

struct PanelState: Decodable, Equatable {
    let qr, attempt, peer, sample, service: String
    let approved: Bool
    let count, port: Int
}

func qrImage(_ text: String) -> CGImage? {
    let filter = CIFilter.qrCodeGenerator()
    filter.message = Data(text.utf8)
    filter.correctionLevel = "M"
    guard let code = filter.outputImage else { return nil }
    let framed = code.composited(over: CIImage(color: .white))
        .cropped(to: code.extent.insetBy(dx: -4, dy: -4))
        .transformed(by: CGAffineTransform(scaleX: 6, y: 6))
    return CIContext().createCGImage(framed, from: framed.extent)
}

@MainActor
final class PairingWindow: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 422, height: 554),
                          styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
    let title = NSTextField(labelWithString: "正在连接本机 Core…")
    let detail = NSTextField(wrappingLabelWithString: "")
    let code = NSTextField(labelWithString: "")
    let image = NSImageView()
    let action = NSButton()
    let reset = NSButton()
    var service: NetService?
    var state: PanelState?

    func applicationDidFinishLaunching(_ notification: Notification) {
        window.title = "Hestia  ·  同网配对"
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.center()
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 15
        stack.translatesAutoresizingMaskIntoConstraints = false
        let content = window.contentView!
        content.addSubview(stack)
        let note = NSTextField(labelWithString: "M5B  /  仅测试数据  ·  关窗即停止连接")
        note.textColor = .secondaryLabelColor
        title.font = .boldSystemFont(ofSize: 21)
        detail.alignment = .center
        detail.maximumNumberOfLines = 4
        detail.textColor = .secondaryLabelColor
        code.font = .monospacedSystemFont(ofSize: 27, weight: .semibold)
        image.imageScaling = .scaleProportionallyUpOrDown
        for button in [action, reset] {
            button.bezelStyle = .rounded
            button.target = self
            button.isHidden = true
        }
        action.action = #selector(accept)
        reset.action = #selector(refresh)
        for view in [title, detail, image, code, action, reset, note] as [NSView] {
            stack.addArrangedSubview(view)
        }
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: content.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: content.centerYAnchor),
            detail.widthAnchor.constraint(equalToConstant: 370),
            image.widthAnchor.constraint(equalToConstant: 290),
            image.heightAnchor.constraint(equalToConstant: 290)
        ])
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        DispatchQueue.global().async {
            while let line = readLine(), let state = try? JSONDecoder().decode(
                PanelState.self, from: Data(line.utf8)
            ) {
                DispatchQueue.main.async { self.render(state) }
            }
            DispatchQueue.main.async { NSApp.terminate(nil) }
        }
    }

    func render(_ next: PanelState) {
        guard next != state else { return }
        state = next
        if service == nil {
            service = NetService(domain: "local.", type: "_hestia-m5b._tcp.",
                                 name: next.service, port: Int32(next.port))
            service?.publish()
        }
        let paired = !next.peer.isEmpty
        let verifying = !next.attempt.isEmpty
        image.isHidden = next.qr.isEmpty
        image.image = nil
        code.isHidden = !verifying && !paired
        reset.isHidden = paired
        action.isHidden = !paired && (!verifying || next.approved)
        if paired {
            title.stringValue = "已配对 · 仅允许读取测试快照"
            detail.stringValue = "手机公钥：\(next.peer.prefix(12))\n本次实例：\(next.sample)\n已向连接写入 \(next.count) 次，不代表手机登记"
            code.stringValue = "M5B"
            action.title = "撤销这部手机"
        } else if verifying {
            title.stringValue = next.approved ? "等待手机确认" : "请核对两端确认码"
            detail.stringValue = "两端一致时才确认。若不是你发起的配对，请取消。"
            code.stringValue = next.attempt.prefix(8).uppercased()
            action.title = "一致，允许配对"
            reset.title = "取消并换码"
        } else {
            title.stringValue = next.qr.isEmpty ? "请生成新的配对码" : "用 Hestia 手机端扫码"
            detail.stringValue = "连接同一局域网。二维码 2 分钟内一次有效。\n请勿转发或截屏。"
            reset.title = "生成新二维码"
            if !next.qr.isEmpty, let cg = qrImage(next.qr) {
                image.image = NSImage(cgImage: cg, size: NSSize(width: cg.width, height: cg.height))
            }
        }
    }

    private func send(_ line: String) {
        FileHandle.standardOutput.write(Data((line + "\n").utf8))
    }

    @objc func accept() {
        guard let state else { return }
        if !state.peer.isEmpty { send("revoke " + state.peer) }
        else if !state.attempt.isEmpty { send("confirm " + state.attempt) }
    }

    @objc func refresh() { send("issue") }
    func windowWillClose(_ notification: Notification) {
        service?.stop()
        NSApp.terminate(nil)
    }
}

if CommandLine.arguments.dropFirst() == ["--qr-stdin"] {
    // Offline rendering probe: the input is delivered via pipe, never via argv.
    guard let line = readLine(), let cg = qrImage(line),
          let data = NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])
    else { exit(1) }
    FileHandle.standardOutput.write(data)
} else {
    let app = NSApplication.shared
    app.setActivationPolicy(.regular)
    let delegate = PairingWindow()
    app.delegate = delegate
    withExtendedLifetime(delegate) { app.run() }
}
