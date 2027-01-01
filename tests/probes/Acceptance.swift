import AppKit
import SwiftUI
import ServiceManagement

// Compiled only into the check/verification builds. Never part of the ordinary app.
@MainActor
enum Acceptance {
    // Exercise the same transition as the UI. No system registration call,
    // helper launch or real ServiceManagement status is used here.
    private static func verifyLoginSwitch() throws {
        let manual = try JSONDecoder().decode(Reply.self, from: Data(#"{"ok":true,"mode":"manual"}"#.utf8))
        let agent = try JSONDecoder().decode(Reply.self, from: Data(#"{"ok":true,"mode":"agent"}"#.utf8))
        var current: Result<Reply, ServiceError> = .success(manual)
        var state: SMAppService.Status = .notRegistered
        var events: [String] = []
        var registerFails = false, unregisterFails = false
        var deferred = false, oldAgentStillResponds = false, regressed = false, stopped = false
        let transition = LoginTransition(
            status: { state }, snapshot: { try current.get() },
            drain: { events.append("drain") },
            register: {
                events.append("register")
                if registerFails { throw ServiceError.failed }
                state = deferred ? .requiresApproval : .enabled
            }, unregister: {
                events.append("unregister")
                state = .notRegistered
                if unregisterFails { throw ServiceError.failed }
            }, waitForAgent: {
                events.append("wait")
                if regressed { state = .notRegistered }
                return agent
            }, startManual: {
                events.append("manual")
                if stopped { throw ServiceError.stopped }
                return oldAgentStillResponds ? agent : manual
            })
        func check(_ expected: [String]) throws {
            guard events == expected else { throw ServiceError.failed }
            events.removeAll()
        }
        func unconfirmed(_ enabled: Bool) throws {
            do { _ = try transition.change(enabled); throw ServiceError.failed }
            catch ServiceError.loginUnconfirmed {}
        }
        guard try transition.change(true).mode == "agent" else { throw ServiceError.failed }
        try check(["drain", "register", "wait"])
        current = .success(agent)
        _ = try transition.change(true)
        try check([])
        current = .failure(.incompatible)
        do { _ = try transition.change(false); throw ServiceError.failed }
        catch ServiceError.incompatible {}
        try check([])
        current = .success(agent)
        oldAgentStillResponds = true
        try unconfirmed(false)
        try check(["drain", "unregister", "manual"])
        state = .enabled
        unregisterFails = true
        try unconfirmed(false)
        try check(["drain", "unregister"])
        state = .enabled
        unregisterFails = false
        oldAgentStillResponds = false
        guard try transition.change(false).mode == "manual" else { throw ServiceError.failed }
        try check(["drain", "unregister", "manual"])
        current = .success(manual)
        _ = try transition.change(false)
        try check([])
        registerFails = true
        try unconfirmed(true)
        try check(["drain", "register", "manual"])
        registerFails = false
        regressed = true
        try unconfirmed(true)
        try check(["drain", "register", "wait"])
        deferred = true
        do { _ = try transition.change(true); throw ServiceError.failed }
        catch ServiceError.waiting {}
        try check(["drain", "register"])
        do { _ = try transition.change(true); throw ServiceError.failed }
        catch ServiceError.waiting {}
        try check([])
        current = .failure(.offline)
        stopped = true
        do { _ = try transition.change(false); throw ServiceError.failed }
        catch ServiceError.stopped {}
        try check(["unregister", "manual"])
        print("E-03 frozen: synthetic registration, mode, approval and failure transitions OK")
    }

    private static func verifyRearm() throws {
        guard Client.identifier == "org.hestia.m3a.check",
              try Client.start().permission == -1 else { throw ServiceError.failed }
        defer { try? Client.drain(explicit: true) }
        func afterNotices(_ count: Int) throws -> LocalTask {
            let deadline = Date().addingTimeInterval(10)
            while Date() < deadline {
                if let row = try Client.exchange(Client.snapshot).tasks?.first,
                   row.notices.count == count { return row }
                usleep(100_000)
            }
            throw ServiceError.failed
        }
        var alarm = Command.write("alarm")
        alarm.title = "reschedule-check"
        alarm.once = false
        alarm.schedule = WindowPlan(after: 1)
        _ = try Client.exchange(alarm)
        let first = try afterNotices(1)
        guard first.rank == 0, first.wake == nil,
              first.notices.first?.result == "unknown" else { throw ServiceError.failed }
        var draft = Draft(first)
        draft.relative = true
        var move = draft.command()
        // Use the same command with a shorter interval than the minute stepper.
        move.schedule?.after = 4
        let original = try Client.exchange(move)
        guard let id = move.request_id, let due = original.receipt?.wake,
              original.receipt?.plan == "scheduled", original.receipt?.revision == 2,
              due == (move.occurred_at ?? 0) + 4 else { throw ServiceError.failed }
        // The write actually committed. Dismissing its uncertain state is not a cancel.
        let model = Model()
        model.recordUncertain(move)
        model.stopWaiting(id)
        model.retryPending(id)
        let deadline = Date().addingTimeInterval(4)
        while model.view == nil && Date() < deadline {
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.02))
        }
        guard model.pending == nil, model.tasks.first?.revision == 2,
              model.tasks.first?.status == "active" else { throw ServiceError.failed }
        try Client.drain(explicit: true)
        _ = try Client.start(resume: true)
        guard try Client.exchange(move).receipt?.wake == due else { throw ServiceError.failed }
        let latest = try afterNotices(2)
        guard Set(latest.notices.map(\.stage)) == ["first", "first@2"],
              Set(latest.notices.map(\.operation)).count == 2,
              latest.notices.allSatisfy({ $0.result == "unknown" }),
              latest.wake == nil, latest.revision == 2 else { throw ServiceError.failed }
        var deadlineAlarm = Command.write("alarm")
        deadlineAlarm.title = "seconds"
        deadlineAlarm.once = false
        deadlineAlarm.schedule = WindowPlan(zone: "UTC", due: due + 103, deadline: due + 3603,
                                            margin: 1851, minimum: 301, notice: 125)
        _ = try Client.exchange(deadlineAlarm)
        guard let detail = try Client.exchange(Client.snapshot).tasks?.first,
              detail.id == deadlineAlarm.request_id else { throw ServiceError.failed }
        var partial = Draft(detail)
        let untouched = partial.command().schedule
        guard untouched?.zone == "UTC", untouched?.due == due + 103, untouched?.deadline == due + 3603,
              untouched?.margin == 1851, untouched?.minimum == 301, untouched?.notice == 125
        else { throw ServiceError.failed }
        partial.minimum += 1
        partial.deadline.addTimeInterval(60)
        let change = partial.command()
        guard try Client.exchange(change).receipt?.wake == due + 103,
              let edited = try Client.exchange(Client.snapshot).tasks?.first?.schedule,
              edited.zone == "UTC", edited.due == due + 103, edited.deadline == (due + 3663) / 60 * 60,
              edited.margin == 1851, edited.minimum == 360, edited.notice == 125
        else { throw ServiceError.failed }
        print("F-01/F-07 frozen: new cycle, committed unknown exit, replay, restart and edit precision OK")
    }

    private static func verifyPendingExit() throws {
        let model = Model()
        var lost = Command.write("memo")
        lost.title = "must not be dispatched"
        let separate = Command.write("hold")
        guard let id = lost.request_id, let second = separate.request_id else { throw ServiceError.failed }
        model.recordUncertain(lost)
        model.recordUncertain(lost)
        model.recordUncertain(separate)
        model.stopWaiting(second)
        model.busy = true
        model.stopWaiting(id)
        guard model.pending?.request_id == id else { throw ServiceError.failed }
        model.busy = false
        model.stopWaiting(id)
        model.retryPending(id)
        guard model.pending?.request_id == second, !model.busy else { throw ServiceError.failed }
        model.stopWaiting(second)
        let deadline = Date().addingTimeInterval(4)
        while model.view == nil && Date() < deadline {
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.02))
        }
        guard model.pending == nil, model.stoppedWaiting, !model.busy,
              model.view?.held == false, model.tasks.isEmpty,
              try Client.exchange(Client.snapshot).tasks?.isEmpty == true else { throw ServiceError.failed }
        print("F-07 frozen: stop waiting refreshes without retry, cancellation or new writes")
    }

    private static func verifyMemory() throws {
        let list = Command(kind: "memory_list", offset: 0)
        var captureOff = Command.write("memory_capture")
        captureOff.enabled = false
        guard try Client.exchange(captureOff).receipt?.kind == "memory_capture_receipt",
              try Client.exchange(list).automatic_capture == false else { throw ServiceError.failed }
        var disabledExperience = Command.write("say")
        disabledExperience.zone = "Asia/Shanghai"
        disabledExperience.text = "我第一次独立做成了蛋糕"
        _ = try Client.exchange(disabledExperience)
        guard try Client.exchange(list).memories?.isEmpty == true else { throw ServiceError.failed }
        var input = Command.write("say")
        input.zone = "Asia/Shanghai"
        input.text = "记住：我第一次独立做成了蛋糕，但别主动提"
        let saved = try Client.exchange(input)
        guard let item = try Client.exchange(list).memories?.first,
              item.revision == 1, item.fact == "我第一次独立做成了蛋糕",
              item.proactive_blocked, !item.cloud_authorized, !item.recall_blocked,
              saved.receipt?.target == item.id, saved.receipt?.action == "remember",
              try Client.exchange(input).receipt?.target == item.id else { throw ServiceError.failed }
        _ = try Client.exchange(item.command("memory_disable", purpose: "cloud"))
        guard let next = try Client.exchange(list).memories?.first, next.cloud_blocked,
              next.revision == 2 else { throw ServiceError.failed }
        var recall = Command.write("say")
        recall.zone = "Asia/Shanghai"
        recall.text = "我那天说第一次独立做成了什么？"
        let recalled = try Client.exchange(recall)
        guard recalled.memory_answer?.status == "supported",
              recalled.memory_answer?.text.contains("蛋糕") == true,
              recalled.memory_answer?.references.first?.revision == 2,
              try Client.exchange(Command(kind: "dialogue", offset: 0)).usage?.isEmpty == true
        else { throw ServiceError.failed }
        let review = try Client.exchange(next.command("memory_review"))
        _ = try Client.exchange(next.command("memory_correct", text: "我第一次独立做成了饼干"))
        do {
            _ = try Client.exchange(next.command("memory_delete", claim: review.claim))
            throw ServiceError.failed
        } catch ServiceError.refused("stale_revision") {}
        try Client.drain(explicit: true)
        _ = try Client.start(resume: true)
        let page = try Client.exchange(list)
        guard page.memories?.count == 1, let current = page.memories?.first,
              current.id == item.id, current.revision == 3, current.fact == "我第一次独立做成了饼干",
              current.cloud_blocked, current.proactive_blocked else { throw ServiceError.failed }
        let corrected = try Client.exchange(recall)
        guard corrected.memory_answer?.status == "supported",
              corrected.memory_answer?.text.contains("饼干") == true,
              corrected.memory_answer?.text.contains("蛋糕") == false,
              corrected.memory_answer?.references.first?.revision == 3 else { throw ServiceError.failed }
        _ = try Client.exchange(current.command("memory_disable", purpose: "recall"))
        let blocked = try Client.exchange(recall)
        guard blocked.memory_answer?.status == "none",
              blocked.memory_answer?.text.contains("饼干") == false,
              blocked.memory_answer?.references.isEmpty == true else { throw ServiceError.failed }
        guard let disabled = try Client.exchange(list).memories?.first, disabled.revision == 4 else {
            throw ServiceError.failed
        }
        let confirmed = try Client.exchange(disabled.command("memory_review"))
        guard confirmed.memory?.fact == current.fact else { throw ServiceError.failed }
        let delete = disabled.command("memory_delete", claim: confirmed.claim)
        _ = try Client.exchange(delete)
        _ = try Client.exchange(delete)
        _ = try Client.exchange(input)
        var captureOn = Command.write("memory_capture")
        captureOn.enabled = true
        _ = try Client.exchange(captureOn)
        var experience = Command.write("say")
        experience.zone = "Asia/Shanghai"
        experience.text = "早安，今天第一次自己把蛋糕做成了，居然成功了！"
        _ = try Client.exchange(experience)
        guard let savedExperience = try Client.exchange(list).memories?.first,
              savedExperience.reason == "experience",
              savedExperience.fact == "第一次独立做成蛋糕",
              savedExperience.editableFact == "我第一次独立做成了蛋糕",
              savedExperience.source_id == experience.request_id,
              let experienceTurn = try Client.exchange(Command(kind: "dialogue", offset: 0)).turns?.first,
              experienceTurn.parts.contains(where: { $0.kind == "memory_saved" }) else {
            throw ServiceError.failed
        }
        var experienceQuestion = Command.write("say")
        experienceQuestion.zone = "Asia/Shanghai"
        experienceQuestion.text = "我之前说第一次独立做成了什么？"
        let experienceAnswer = try Client.exchange(experienceQuestion)
        guard experienceAnswer.memory_answer?.status == "supported",
              experienceAnswer.memory_answer?.text.contains("经历摘要") == true,
              experienceAnswer.memory_answer?.text.contains("蛋糕") == true else {
            throw ServiceError.failed
        }
        let replacement = savedExperience.editableFact.replacingOccurrences(of: "蛋糕", with: "面包")
        _ = try Client.exchange(savedExperience.command("memory_correct", text: replacement))
        let updatedAnswer = try Client.exchange(experienceQuestion).memory_answer
        guard let revised = try Client.exchange(list).memories?.first,
              revised.id == savedExperience.id, revised.revision == 2,
              revised.editableFact == "我第一次独立做成了面包", revised.cloud_blocked,
              updatedAnswer?.text.contains("面包") == true, updatedAnswer?.text.contains("蛋糕") == false,
              updatedAnswer?.references.first?.revision == revised.revision else { throw ServiceError.failed }
        let experienceReview = try Client.exchange(revised.command("memory_review"))
        guard experienceReview.affected_count == 1 else { throw ServiceError.failed }
        let experienceDelete = revised.command("memory_delete", claim: experienceReview.claim)
        _ = try Client.exchange(experienceDelete)
        try Client.drain(explicit: true)
        _ = try Client.start(resume: true)
        let history = try Client.exchange(Command(kind: "dialogue", offset: 0))
        guard try Client.exchange(list).memories?.isEmpty == true, history.usage?.isEmpty == true,
              history.turns?.contains(where: { $0.request_id == recall.request_id }) == false,
              try Client.exchange(Client.snapshot).tasks?.count == 2 else { throw ServiceError.failed }
        let afterDelete = try Client.exchange(recall)
        guard afterDelete.memory_answer?.status == "none",
              afterDelete.memory_answer?.references.isEmpty == true else { throw ServiceError.failed }
        print("M3 frozen: explicit and automatic capture, prefilled correction, local recall, dependency fences, deletion and restart OK")
    }

    // Manual B3 cross-check. The caller creates a private, disposable HOME.
    // No grant, arbitrary command, personal profile, or raw text on stdout.
    private static func verifySelectedMemory() throws {
        var stage = "setup"
        defer { if stage != "done" { print("b3-stop=" + stage) } }
        let env = ProcessInfo.processInfo.environment
        guard Client.identifier == "org.hestia.m3a.check",
              let home = env["HOME"], home.hasPrefix("/tmp/h3-"), home == env["TMPDIR"],
              !FileManager.default.fileExists(atPath: Client.profile.path) else { throw ServiceError.failed }
        stage = "input"
        guard let line = readLine(), line.utf8.count <= 131072 else { throw ServiceError.failed }
        let rows = try JSONDecoder().decode([[String]].self, from: Data(line.utf8))
        guard rows.count == 10, rows.allSatisfy({ $0.count == 5 }) else { throw ServiceError.failed }
        let list = Command(kind: "memory_list", offset: 0)
        let history = Command(kind: "dialogue", offset: 0)
        // A short answer key may occur in the generic refusal itself. Only
        // the complete refusal with no reference counts as evidence-free.
        let absent = "当前允许用于问答的本机记忆里没有足够依据；这不代表事情从未发生。"
        func send(_ text: String) throws -> Reply {
            var cmd = Command.write("say")
            cmd.zone = "Asia/Shanghai"
            cmd.text = text
            return try Client.exchange(cmd)
        }
        func launch(resume: Bool) throws {
            let status = Client.agent.status
            guard status == .notRegistered || status == .notFound else { throw ServiceError.failed }
            _ = try Client.start(resume: resume)
        }
        func restart() throws {
            try Client.drain(explicit: true)
            try launch(resume: true)
        }
        stage = "startup"
        try launch(resume: false)
        defer { try? Client.drain(explicit: true) }
        guard try Client.exchange(history).grants?.isEmpty == true,
              try Client.exchange(list).memories?.isEmpty == true else { throw ServiceError.failed }
        stage = "write"
        var sources = [String]()
        for row in rows {
            guard let source = try send(row[1]).receipt?.request_id else { throw ServiceError.failed }
            sources.append(source)
        }
        _ = try send("记住：我参加了南城的白帆项目")
        _ = try send("记住：我参加了北城联合实验室暑期举办的白帆项目")
        stage = "restart"
        try restart()
        stage = "collision"
        guard let items = try Client.exchange(list).memories,
              let collision = try send("我上次参加的白帆项目在哪个地方？").memory_answer,
              collision.status == "ambiguous", collision.references.isEmpty else { throw ServiceError.failed }
        var stored = [Int](), correct = [Int](), off = [Int]()
        for (i, row) in rows.enumerated() {
            stage = "query-\(i + 1)"
            let answer = try send(row[2]).memory_answer
            guard let item = items.first(where: { $0.source_id == sources[i] }),
                  item.fact_source == sources[i], item.revision == 1, item.reason == row[0],
                  item.fact == row[4], !item.recall_blocked, !item.cloud_authorized else {
                guard answer?.status == "none", answer?.text == absent,
                      answer?.references.isEmpty == true else { throw ServiceError.failed }
                continue
            }
            stored.append(i + 1)
            let summary = item.fact.hasPrefix("我") ? String(item.fact.dropFirst()) : item.fact
            let expected = row[0] == "experience"
                ? "据本机保留的经历摘要，你\(summary)。"
                : "据你明确保存的本机记忆：\(item.fact)。"
            if let answer, answer.status == "supported", answer.references.count == 1,
               answer.references[0].memory_id == item.id, answer.references[0].revision == 1,
               answer.text == expected, answer.text.contains(row[3]) {
                correct.append(i + 1)
            } else if answer?.references.isEmpty != true { throw ServiceError.failed }
        }
        stage = "disable"
        guard items.count == stored.count + 2 else { throw ServiceError.failed }
        for item in items { _ = try Client.exchange(item.command("memory_disable", purpose: "recall")) }
        try restart()
        stage = "disabled"
        let disabled = try Client.exchange(list).memories ?? []
        guard disabled.count == items.count,
              disabled.allSatisfy({ $0.recall_blocked && $0.revision == 2 }) else { throw ServiceError.failed }
        for (i, row) in rows.enumerated() {
            stage = "off-\(i + 1)"
            guard let answer = try send(row[2]).memory_answer, answer.status == "none",
                  answer.references.isEmpty, answer.text == absent else { throw ServiceError.failed }
            off.append(i + 1)
        }
        stage = "usage"
        let final = try Client.exchange(history)
        guard final.usage?.isEmpty == true, final.grants?.isEmpty == true,
              try Client.exchange(Client.snapshot).tasks?.isEmpty == true else { throw ServiceError.failed }
        let data = try JSONEncoder().encode(["stored": stored, "correct": correct, "off": off])
        stage = "done"
        print(String(decoding: data, as: UTF8.self))
    }

    static func run(_ name: String) throws {
        let reply: Reply
        switch name {
        case "b3-selected":
            try verifySelectedMemory()
            return
        case "review-window":
            guard Client.identifier == "org.hestia.m3a.check" else { throw ServiceError.failed }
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
            var note = Command.write("say")
            note.text = "记住：我第一次独立做成了蛋糕，但别主动提"
            note.zone = "Asia/Shanghai"
            _ = try Client.exchange(note)
            model.page = .memory
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.8))
            guard model.memoryPage?.memories?.count == 1,
                  let preview = root.bitmapImageRepForCachingDisplay(in: root.bounds) else { throw ServiceError.failed }
            root.cacheDisplay(in: root.bounds, to: preview)
            guard let png = preview.representation(using: .png, properties: [:]) else { throw ServiceError.failed }
            try png.write(to: URL(fileURLWithPath: "Hestia-memory.png"), options: .withoutOverwriting)
            window.close()
            guard !window.isVisible else { throw ServiceError.failed }
            reply = try Client.exchange(Client.snapshot)
        case "live-flash":
            guard Client.identifier == "org.hestia.m3a.check", let key = readLine() else { throw ServiceError.failed }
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
        case "rearm":
            try verifyRearm()
            return
        case "crash-seed":
            guard Client.identifier == "org.hestia.m3a.check",
                  try Client.awaitReady().tasks?.isEmpty == true else { throw ServiceError.failed }
            var memo = Command.write("memo")
            memo.title = "crash-check"
            _ = try Client.exchange(memo)
            reply = try Client.exchange(Client.snapshot)
            guard reply.tasks?.count == 1, reply.permission == -1 else { throw ServiceError.failed }
        case "crash-recover":
            guard Client.identifier == "org.hestia.m3a.check" else { throw ServiceError.failed }
            do { try Client.drain(explicit: true); throw ServiceError.failed }
            catch ServiceError.offline {}
            guard !Client.stopped else { throw ServiceError.failed }
            let recovered = try Client.start()
            defer { try? Client.drain(explicit: true) }
            guard recovered.mode == "manual", recovered.permission == -1, recovered.isolated == false,
                  recovered.tasks?.count == 1, recovered.tasks?.first?.title == "crash-check",
                  recovered.tasks?.first?.notices.isEmpty == true else { throw ServiceError.failed }
            print("E-04 frozen: stale socket rejected, committed task recovered once")
            return
        case "smoke":
            try verifyLoginSwitch()
            _ = try Client.start()
            defer { try? Client.drain(explicit: true) }
            try verifyPendingExit()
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
            try verifyMemory()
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
