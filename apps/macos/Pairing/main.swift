import AppKit
import CoreImage
import CoreImage.CIFilterBuiltins

struct BusinessEvent: Decodable, Equatable {
    let instance_id, acceptance_id, phase: String
    let device_id, registration_id: String?
    let revision, control_version, generation, assigned_revision, assigned_control, due: Int
    let activate_by: Int?
    let valid_until: Int
    let acknowledged, stopped, cancelled: Bool
    let saved_id: String?
    var closed: Bool { stopped || cancelled }

    var description: String {
        let status = cancelled ? "已取消" : (stopped ? "已停催" : "已受理")
        let whenDue = DateFormatter.localizedString(from: Date(timeIntervalSince1970: Double(due)),
                                                    dateStyle: .short, timeStyle: .short)
        let saved = saved_id.map { "已核对手机保存回执 " + $0.prefix(10) } ?? "手机是否保存当前版本：待核"
        let assignment: String
        let now = Int(Date().timeIntervalSince1970)
        if assigned_revision != revision || assigned_control != control_version {
            assignment = "旧交接版本失效 · 不自动迁回"
        } else if now >= valid_until {
            assignment = "已过有效窗口 · 不补响"
        } else if phase == "yielded", let activate_by {
            if now >= activate_by {
                assignment = "接管已超时 · 不自动迁回"
            } else if now >= activate_by - 10 {
                assignment = "接管即将超时 · 两端均无执行资格"
            } else {
                assignment = "已交出 · 两端均无执行资格"
            }
        } else {
            assignment = "归属 Mac · 开发环境未调度"
        }
        let registration: String
        switch phase {
        case "phone_active": registration = "Android 系统已登记 · Core 核实待完成"
        case "phone_verified": registration = "手机系统登记已核实 · 实际展示未确认"
        default: registration = "手机系统未登记"
        }
        return [
            "实例 \(instance_id)",
            "修订 \(revision) · 控制 \(control_version) · 交接代次 \(generation)",
            "原定 \(whenDue) · \(status)" + (acknowledged ? " · 已知晓（非完成）" : ""),
            "受理回执 \(acceptance_id.prefix(10))", saved, assignment, registration
        ].joined(separator: "\n")
    }
}

struct PanelState: Decodable, Equatable {
    let qr, attempt, peer, sample, service, host: String
    let approved, business: Bool
    let stamp, error: String
    let event: BusinessEvent?
    let count, port, due_seconds: Int
}

func advertise(_ name: String, port: Int) -> NetService {
    let service = NetService(domain: "local.", type: "_hestia-m5b._tcp.",
                             name: name, port: Int32(port))
    service.publish(options: .noAutoRename)
    return service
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
    let create = NSButton()
    let cancel = NSButton()
    let transfer = NSButton()
    let note = NSTextField(labelWithString: "")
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
        note.textColor = .secondaryLabelColor
        title.font = .boldSystemFont(ofSize: 21)
        detail.alignment = .center
        detail.maximumNumberOfLines = 4
        detail.textColor = .secondaryLabelColor
        code.font = .monospacedSystemFont(ofSize: 27, weight: .semibold)
        image.imageScaling = .scaleProportionallyUpOrDown
        for button in [action, reset, create, cancel, transfer] {
            button.bezelStyle = .rounded
            button.target = self
            button.isHidden = true
        }
        cancel.title = "取消这条提醒"
        transfer.title = "交出到手机（仍待登记）"
        for button in [create, cancel, transfer] { button.action = #selector(change(_:)) }
        action.action = #selector(accept)
        reset.action = #selector(refresh)
        for view in [title, detail, image, code, create, transfer, cancel, action, reset, note] as [NSView] {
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
        guard next != state || next.event != nil else { return }
        let online = !next.host.isEmpty
        if state?.host != next.host {
            service?.stop()
            service = online ? advertise(next.service, port: next.port) : nil
        }
        state = next
        create.title = "创建 \(max(1, (next.due_seconds + 59) / 60)) 分钟后对账提醒"
        let paired = !next.peer.isEmpty
        let verifying = !next.attempt.isEmpty
        let show = paired && next.business
        note.stringValue = next.business ? "M5D  /  隔离对账与系统登记 · 关窗即停止连接" : "M5B  /  仅测试数据 · 关窗即停止连接"
        detail.maximumNumberOfLines = show ? 11 : 4
        create.isHidden = !show || (next.event != nil && !(next.event?.closed == true && next.event?.saved_id != nil))
        cancel.isHidden = !show || next.event?.closed != false
        transfer.isHidden = cancel.isHidden || next.event?.phase != "mac_owned" || next.event?.saved_id == nil
        image.isHidden = next.qr.isEmpty
        image.image = nil
        code.isHidden = !verifying && !paired
        reset.isHidden = paired || !online
        action.isHidden = !paired && (!verifying || next.approved)
        if show {
            title.stringValue = online ? "M5D · 隔离提醒对账" : "M5D · 接口暂停"
            detail.stringValue = [
                "已配对手机 " + next.peer.prefix(12),
                next.event?.description ?? "请先创建提醒，再在手机上同步。",
                next.error
            ].filter { !$0.isEmpty }.joined(separator: "\n")
            code.isHidden = true
            action.title = "撤销这部手机"
        } else if !online {
            title.stringValue = "局域网连接已暂停"
            detail.stringValue = paired ? "等待原接口恢复。已保留手机授权，仍可撤销。" :
                "原配对码已失效。等待原接口恢复后请重新生成二维码。"
            code.stringValue = next.business ? "M5C" : "M5B"
            action.title = "撤销这部手机"
        } else if paired {
            title.stringValue = "已配对 · 仅允许读取测试快照"
            detail.stringValue = "手机公钥：\(next.peer.prefix(12))\n本次实例：\(next.sample)\n本次监听返回样本 \(next.count) 次，不代表手机登记"
            code.stringValue = next.business ? "M5C" : "M5B"
            action.title = "撤销这部手机"
        } else if verifying {
            title.stringValue = next.approved ? "等待手机确认" : "请核对两端确认码"
            detail.stringValue = "请核对短码，并在手机和 Mac 两端分别确认。\n若不是你发起的配对，请取消。"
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

    @objc func change(_ button: NSButton) {
        guard let state, state.business, !state.peer.isEmpty else { return }
        let verb = button === create ? "create" : (button === cancel ? "cancel" : "yield")
        send(verb + " " + state.peer + " " + state.stamp)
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

if CommandLine.arguments.dropFirst() == ["--check-event"] {
    // Decode the shared fixture without a window, service or network access.
    guard let line = readLine(),
          let event = try? JSONDecoder().decode(BusinessEvent.self, from: Data(line.utf8))
    else { exit(1) }
    print(event.description)
} else if CommandLine.arguments.dropFirst() == ["--probe-mdns"] {
    // Bounded, headless publisher for the isolated on-device integration test.
    guard let name = readLine(), name.range(of: "^Hestia-[0-9a-f]{12}$", options: .regularExpression) != nil,
          let line = readLine(), let port = Int(line), (1024...65535).contains(port) else { exit(1) }
    let service = advertise(name, port: port)
    DispatchQueue.global().async {
        _ = readLine()
        DispatchQueue.main.async { CFRunLoopStop(CFRunLoopGetMain()) }
    }
    CFRunLoopRunInMode(.defaultMode, 120, false)
    service.stop()
} else if CommandLine.arguments.dropFirst() == ["--qr-stdin"] {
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
