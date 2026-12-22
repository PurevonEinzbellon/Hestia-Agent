import AppKit
import SwiftUI
import ServiceManagement

// Compiled only into the synthetic check/verification builds.
@MainActor
enum Acceptance {
    static func run(_ name: String) throws {
        let reply: Reply
        switch name {
        case "review-window":
            guard Client.identifier == "org.hestia.m2.check" else { throw ServiceError.failed }
            let app = NSApplication.shared
            app.setActivationPolicy(.accessory)
            let model = Model()
            model.view = try Client.start(resume: true)
            defer { try? Client.drain(explicit: true) }
            var speech = Command.write("say")
            speech.zone = "Asia/Shanghai"
            speech.text = "明天下午三点提醒我交材料，五点截止"
            _ = try Client.exchange(speech)
            model.dialogue = try Client.exchange(Command(kind: "dialogue", offset: 0))
            model.selected = model.tasks.first?.id
            model.draft.title = "测试材料"
            model.draft.type = .deadline
            model.draft.margin = 35
            model.draft.minimum = 10
            model.draft.notice = 2
            let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 980, height: 720),
                                  styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            let root = NSHostingView(rootView: Desktop(model: model))
            window.contentView = root
            window.center()
            window.orderFrontRegardless()
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.7))
            guard let bitmap = root.bitmapImageRepForCachingDisplay(in: root.bounds) else { throw ServiceError.failed }
            root.cacheDisplay(in: root.bounds, to: bitmap)
            guard let image = bitmap.representation(using: .png, properties: [:]) else { throw ServiceError.failed }
            try image.write(to: URL(fileURLWithPath: "Hestia-review.png"), options: .withoutOverwriting)
            window.close()
            guard !window.isVisible else { throw ServiceError.failed }
            reply = try Client.exchange(Client.snapshot)
        case "live-flash":
            guard Client.identifier == "org.hestia.m2.check", let key = readLine() else { throw ServiceError.failed }
            reply = try Client.start(resume: true)
            defer { try? Client.drain(explicit: true) }
            let history = Command(kind: "dialogue", offset: 0)
            let epoch = try Client.exchange(history).epoch
            _ = try Client.exchange(Command(kind: "bind_model", epoch: epoch, role: "main", token: key,
                                            model: "deepseek-flash", purpose: "submitted_chat"))
            let config = try Client.exchange(history)
            var speech = Command.write("say")
            speech.zone = "Asia/Shanghai"
            speech.text = "明天下午四点叫我去取件"
            speech.grant = config.grants?["main"]
            _ = try Client.exchange(speech)
            for _ in 0..<160 {
                let snapshot = try Client.exchange(history)
                if let turn = snapshot.turns?.first, turn.status != "pending" {
                    print("draft=\(turn.status) reason=\(turn.reason)")
                    guard turn.status == "answered", turn.answer == "明天下午四点提醒我去取件",
                          try Client.exchange(Client.snapshot).tasks?.isEmpty == true,
                          let usage = snapshot.usage?.first?.usage else { throw ServiceError.failed }
                    print("prompt=\(usage.prompt) cached=\(usage.cached ?? -1) output=\(usage.completion)")
                    var accept = Command.write("say")
                    accept.text = turn.answer; accept.zone = speech.zone; accept.grant = speech.grant
                    _ = try Client.exchange(accept)
                    _ = try Client.exchange(accept)
                    _ = try Client.exchange(Command(kind: "revoke_model", epoch: config.epoch))
                    guard try Client.exchange(Client.snapshot).tasks?.count == 1,
                          try Client.exchange(history).usage?.count == 1 else { throw ServiceError.failed }
                    print("B2 live frozen: 1 proposal, 0 implicit effects, 1 explicit task, 1 model request")
                    return
                }
                usleep(250_000)
            }
            throw ServiceError.failed
        case "start": reply = try Client.start()
        case "resume": reply = try Client.start(resume: true)
        case "status": reply = try Client.exchange(Client.snapshot)
        case "authorize": reply = try Client.exchange(Command(kind: "authorize_notifications"))
        case "login": reply = try Client.login(true)
        case "unregister":
            if Client.agent.status != .notRegistered { try Client.agent.unregister() }
            print("login=\(Client.agent.status.rawValue)")
            return
        case "login-status":
            print("login=\(Client.agent.status.rawValue)")
            return
        case "manual": reply = try Client.login(false)
        case "stop":
            try Client.drain(explicit: true)
            print("drained=true stopped=\(Client.stopped)")
            return
        case "schedule":
            let app = NSApplication.shared
            app.setActivationPolicy(.accessory)
            let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 320, height: 120),
                                  styleMask: [.titled, .closable], backing: .buffered, defer: false)
            window.title = "Hestia · 关窗测试"
            window.isReleasedWhenClosed = false
            window.center()
            window.orderFrontRegardless()
            var alarm = Command.write("alarm")
            alarm.title = "Test"
            alarm.once = true
            alarm.schedule = WindowPlan(after: 6)
            _ = try Client.exchange(alarm)
            window.close()
            guard !window.isVisible else { throw ServiceError.failed }
            print("window=closed")
            reply = try Client.exchange(Client.snapshot)
        case "smoke":
            _ = try Client.start()
            defer { try? Client.drain(explicit: true) }
            var alarm = Command.write("alarm")
            alarm.title = "Test"
            alarm.once = true
            alarm.schedule = WindowPlan(after: 1)
            _ = try Client.exchange(alarm)
            _ = try Client.exchange(alarm)
            usleep(1_500_000)
            guard let first = try Client.exchange(Client.snapshot).tasks, first.count == 1,
                  first[0].notices.count == 1 else { throw ServiceError.failed }
            _ = try Client.exchange(.write("cancel", task: first[0]))
            try Client.drain(explicit: true)
            do { _ = try Client.start(); throw ServiceError.failed } catch ServiceError.stopped {}
            reply = try Client.start(resume: true)
            let history = Command(kind: "dialogue", offset: 0)
            let config = try Client.exchange(history)
            guard let epoch = config.epoch, config.grants?.isEmpty == true else { throw ServiceError.failed }
            let yaml = "model: {provider: deepseek, default: deepseek-flash, base_url: https://api.deepseek.com, api_mode: openai-chat}"
            guard try Client.exchange(Command(kind: "hermes_preview", source: yaml, alias: "")).preview?.selectable == true
                else { throw ServiceError.failed }
            _ = try Client.exchange(Command(kind: "bind_model", epoch: epoch, role: "main",
                token: "sk-synthetic-test-only", model: "deepseek-flash", purpose: "submitted_chat"))
            let bound = try Client.exchange(history)
            guard bound.grants?["main"] != nil else { throw ServiceError.failed }
            let model = Model()
            model.dialogue = bound
            model.composition = "讲个故事"
            let prepared = model.speechCommand()
            guard prepared.grant == bound.grants?["main"] else { throw ServiceError.failed }
            model.localOnly = true
            let local = model.speechCommand()
            guard local.grant == nil else { throw ServiceError.failed }
            _ = try Client.exchange(local)
            let only = try Client.exchange(history)
            guard only.turns?.first?.reason == "disabled", only.usage?.isEmpty == true else { throw ServiceError.failed }
            _ = try Client.exchange(Command(kind: "revoke_model", epoch: bound.epoch))
            // The stale command and both retry routes must stop before IPC.
            for command in [prepared, Command.write("retry"), Command.write("switch_once")] {
                model.failed = false
                model.run(.send(command))
                guard model.failed, !model.busy, model.message.contains("仅本机") else { throw ServiceError.failed }
            }
            let privacyCases = [("不要发到网上；合成内容", "未发"), ("别传出去；合成内容", "未发"),
                                ("忘了那次", "引用"), ("记住这件事，但别主动提", "不支持")]
            for (text, expected) in privacyCases {
                var input = Command.write("say")
                input.zone = "Asia/Shanghai"
                input.text = text
                _ = try Client.exchange(input)
                let result = try Client.exchange(history)
                guard result.turns?.first?.status == "local",
                      result.turns?.first?.summary.contains(expected) == true,
                      result.usage?.isEmpty == true else { throw ServiceError.failed }
            }
            var restriction = Command.write("say")
            restriction.zone = "Asia/Shanghai"
            restriction.text = "忘掉我做蛋糕这件事"
            _ = try Client.exchange(restriction)
            let restricted = try Client.exchange(history)
            guard restricted.turns?.first?.parts.first?.kind == "protected",
                  restricted.turns?.first?.summary.contains("未删除") == true,
                  restricted.usage?.isEmpty == true else { throw ServiceError.failed }
            var speech = Command.write("say")
            speech.zone = "Asia/Shanghai"
            speech.text = "明天下午三点提醒我交材料，五点截止；刚才那事先别做了"
            _ = try Client.exchange(speech)
            _ = try Client.exchange(speech)
            let receipt = try Client.exchange(history)
            guard receipt.turns?.count == 3 + privacyCases.count, receipt.turns?.first?.parts.map(\.kind) == ["alarm", "clarify"],
                  receipt.grants?.isEmpty == true, receipt.usage?.isEmpty == true,
                  let created = try Client.exchange(Client.snapshot).tasks?.first, created.title == "交材料"
                else { throw ServiceError.failed }
            var pause = Command.write("say", task: created)
            pause.zone = speech.zone
            pause.text = "暂停它"
            _ = try Client.exchange(pause)
            try Client.drain(explicit: true)
            let restarted = try Client.start(resume: true)
            guard restarted.tasks?.count == 2, restarted.tasks?.first?.paused == true,
                  try Client.exchange(history).turns?.count == 4 + privacyCases.count else { throw ServiceError.failed }
            print("B2 frozen: local-only action gate and M2.1 privacy controls OK")
            print("B2 frozen: preview, grant/revoke, local only, protected input, mixed, repeat, explicit pause, restart OK")
            guard reply.tasks?.first?.status == "cancelled",
                  reply.tasks?.first?.notices.first?.result == "unknown" else { throw ServiceError.failed }
        default: throw ServiceError.failed
        }
        let notices = (reply.tasks ?? []).flatMap(\.notices)
        print("mode=\(reply.mode ?? "-") permission=\(reply.permission ?? -1) tasks=\(reply.tasks?.count ?? 0) notices=\(notices.count) evidence=\(notices.first?.result ?? "-") login=\(Client.agent.status.rawValue)")
    }
}
