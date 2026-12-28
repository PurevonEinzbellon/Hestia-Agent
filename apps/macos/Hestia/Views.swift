import SwiftUI
import ServiceManagement

private func stamp(_ seconds: Int) -> String {
    Date(timeIntervalSince1970: Double(seconds)).formatted(date: .abbreviated, time: .shortened)
}

extension LocalTask {
    var handoffWarning: String? {
        switch handoff_warning {
        case "version_changed": "事项已变更，手机仍是旧版本，远端状态待核。"
        case "activation_due": "接管即将超时，尚未收到手机确认，请自行留意。"
        case "activation_unconfirmed": "接管时限已过，手机登记情况不明，Mac 不会补响。"
        case "registration_unconfirmed": "手机登记待核，未确认呈现。"
        case "handoff_expired": "行动窗口已过，手机呈现情况不明，不再补响。"
        default: nil
        }
    }

    var symbol: String {
        if status == "reported_done" { return "checkmark.circle.fill" }
        if status == "cancelled" { return "xmark.circle" }
        if stopped { return "bell.slash" }
        if paused { return "pause.circle" }
        if snooze != nil { return "clock.badge" }
        return schedule == nil ? "note.text" : (schedule?.deadline == nil ? "bell" : "flag")
    }
    var summary: String {
        if status == "reported_done" { return "本人报告已完成" }
        if status == "cancelled" { return "任务已取消" }
        if stopped { return "已停催 · 完成待核" }
        if paused { return "已暂停" }
        if schedule == nil { return "备忘" }
        if plan == "handoff_pending" { return handoffWarning ?? "手机接管状态待核" }
        if plan == "phone_verified" { return "手机登记已核实 · 呈现待核" }
        if schedule?.deadline == nil && rank >= 0 && wake == nil { return "已记录交接 · 完成待核" }
        if elapsed { return "行动窗口已过 · 完成待核" }
        if plan == "held" { return "已暂停全部派发 · 恢复时复核窗口" }
        if plan == "expires_before_snooze" { return "暂缓超出可行动窗口 · 不会补响" }
        if let wake { return (snooze == nil ? "下次 " : "暂缓至 ") + stamp(wake) }
        return "无后续提醒 · 完成待核"
    }
}

struct StatusLine: View {
    @ObservedObject var model: Model
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(model.status, systemImage: model.view == nil ? "bolt.slash" : "bolt.horizontal.circle")
                .font(.headline)
            if model.view != nil { Text(model.permission).foregroundStyle(.secondary) }
            if let warning = model.tasks.compactMap(\.handoffWarning).first {
                Label(warning, systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
            }
            if !model.message.isEmpty {
                Text(model.message).foregroundStyle(model.failed ? Color.orange : Color.secondary)
            }
            if let id = model.pending?.request_id {
                Text("回执未明 · 请求 " + String(id.prefix(8))).foregroundStyle(.orange)
                Button("用原请求重试") { model.retryPending(id) }.disabled(model.busy)
                Button("停止等待并刷新核对") { model.stopWaiting(id) }.disabled(model.busy)
                Text("停止等待不会撤销已提交的操作。").font(.caption)
            }
            if model.stoppedWaiting {
                Text("已停止等待，原操作可能已生效。请先核对记录，重新提交会产生新请求。")
                    .foregroundStyle(.orange)
                Button("知道了") { model.stoppedWaiting = false }.buttonStyle(.link)
            }
        }.font(.callout).fixedSize(horizontal: false, vertical: true)
    }
}

struct PlanEditor: View {
    @Binding var draft: Draft
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if draft.editing == nil {
                TextField("填写备忘或提醒事项", text: $draft.title).textFieldStyle(.roundedBorder)
                Picker("类型", selection: $draft.type) {
                    ForEach(TaskType.allCases, id: \.self) { Text($0.rawValue) }
                }.labelsHidden().pickerStyle(.segmented)
            } else {
                Text("改时 · " + draft.title).font(.headline).lineLimit(2)
                if let original = draft.editing, original.rank >= 0 || original.snooze != nil {
                    Text("改到新的未来提醒时刻会重新约响并取代暂缓。仅调整截止会保留已响阶段和暂缓。")
                        .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
            }
            if draft.type != .memo {
                if draft.relative {
                    Stepper("\(draft.minutes) 分钟后", value: $draft.minutes, in: 1...1440)
                } else {
                    DatePicker("提醒", selection: $draft.due, displayedComponents: [.date,.hourAndMinute])
                }
                Toggle("从提交时算起", isOn: $draft.relative)
                if draft.type == .deadline {
                    DatePicker("截止", selection: $draft.deadline, displayedComponents: [.date,.hourAndMinute])
                    Toggle("只提醒一次", isOn: $draft.once).disabled(draft.editing != nil)
                    if !draft.once {
                        Stepper("从容办理需 \(draft.margin) 分钟", value: $draft.margin, in: 0...1440, step: 5)
                    }
                    Stepper("最少办理需 \(draft.minimum) 分钟", value: $draft.minimum, in: 0...1440)
                    if !draft.once {
                        Stepper("最后提示再留 \(draft.notice) 分钟", value: $draft.notice, in: 0...1440)
                        Text("按填写的余量分阶段提醒。0 表示不设该节点，不会定时重复催促。")
                            .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    }
                } else {
                    Text("只提醒一次，晚到 60 秒不再补响。").font(.caption).foregroundStyle(.secondary)
                }
            }
        }
    }
}

struct Composer: View {
    @ObservedObject var model: Model
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            PlanEditor(draft: $model.draft)
            HStack {
                if model.draft.editing != nil {
                    Button("放弃改时") { model.draft = Draft() }
                }
                Spacer()
                Button(model.draft.editing == nil ? "保存" : "更新时刻") { model.commit() }
                    .buttonStyle(.borderedProminent)
                    .disabled(model.draft.title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                              || model.view == nil || model.view?.isolated == true)
            }
        }.disabled(model.busy || model.pending != nil)
    }
}

struct Quick: View {
    @ObservedObject var model: Model
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Label("Hestia", systemImage: "flame.fill").font(.title2.bold())
                Spacer()
                Button("打开主窗口", action: model.showWindow)
            }
            StatusLine(model: model)
            Divider()
            if model.hidden {
                Button("显示本机内容") { model.hidden = false }
            } else {
                Picker("操作", selection: $model.quickTalk) {
                    Text("主对话").tag(true)
                    Text("委托").tag(false)
                }.pickerStyle(.segmented).labelsHidden()
                if model.quickTalk {
                    if let turn = model.dialogue?.turns?.first {
                        Button {
                            model.page = .talk; model.showWindow()
                        } label: {
                            Text(turn.summary).lineLimit(4).frame(maxWidth: .infinity, alignment: .leading)
                        }.buttonStyle(.plain)
                    }
                    TalkField(model: model)
                } else {
                    Composer(model: model)
                }
                ForEach(model.tasks.prefix(2)) { task in
                    Button {
                        model.selected = task.id; model.page = .tasks
                        model.showWindow()
                    } label: {
                        Label(task.title, systemImage: task.symbol).lineLimit(1)
                        Spacer()
                        Text(task.summary).font(.caption).foregroundStyle(.secondary)
                    }.buttonStyle(.plain)
                }
            }
            Divider()
            Button("退出界面 · 不停止服务") { NSApp.terminate(nil) }
        }.padding(20).frame(width: 365).fixedSize(horizontal: false, vertical: true)
    }
}

struct Details: View {
    @ObservedObject var model: Model
    let task: LocalTask

    func send(_ kind: String) {
        var cmd = Command.write(kind, task: task)
        if kind == "snooze" { cmd.until = Int(model.until.timeIntervalSince1970) / 60 * 60 }
        model.run(.send(cmd))
    }

    var controls: some View {
        VStack(alignment: .leading, spacing: 12) {
            if task.schedule != nil && !task.stopped && !(task.once && task.rank >= 0) {
                HStack {
                    Button("改时") { model.draft = Draft(task) }
                        .disabled(!model.draft.title.isEmpty || model.pending != nil)
                    if task.paused || task.snooze != nil {
                        Button("恢复") { send("resume") }
                    } else if task.wake != nil {
                        Button("暂停") { send("pause") }
                    }
                }
                if !task.elapsed && !task.paused {
                    DatePicker("暂缓至", selection: $model.until, displayedComponents: [.date, .hourAndMinute])
                        .onAppear {
                            let next = max(Date().timeIntervalSince1970, Double(task.schedule?.due ?? 0))
                            model.until = Date(timeIntervalSince1970: next + 600)
                        }
                    Button("按此暂缓") { send("snooze") }
                }
            }
            HStack {
                if !task.read { Button("标为已读") { send("read") } }
                if !task.acknowledged { Button("知道了") { send("ack") } }
            }
            if task.schedule != nil && !task.stopped { Button("不用再提醒") { send("stop") } }
            HStack {
                Button("已完成") { send("complete") }.buttonStyle(.borderedProminent)
                Button("取消任务", role: .destructive) { send("cancel") }
            }
        }.disabled(model.busy)
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 13) {
                Image(systemName: task.symbol).font(.largeTitle).foregroundStyle(.tint)
                Text(task.title).font(.title2.bold()).textSelection(.enabled)
                Text(task.summary).font(.headline)
                if let warning = task.handoffWarning, task.summary != warning {
                    Text(warning).foregroundStyle(.orange)
                }
                if let due = task.schedule?.due { Text("提醒 " + stamp(due)) }
                if let end = task.schedule?.deadline { Text("截止 " + stamp(end)) }
                if task.once { Text("只提醒一次") }
                Text([task.read ? "已读" : "未标读", task.acknowledged ? "已知悉" : "未回应", "版本 \(task.revision)"].joined(separator: " · "))
                    .foregroundStyle(.secondary)
                Button("针对这项说…") {
                    model.link = .task(task); model.page = .talk; model.quickTalk = true
                }.disabled(model.busy || model.pending != nil)
                if task.status == "active" { controls }
                Divider()
                Text("最近交接").font(.headline)
                if task.notices.isEmpty { Text("尚无交接记录").foregroundStyle(.secondary) }
                ForEach(task.notices) { notice in
                    let stageKey = String(notice.stage.prefix { $0 != "@" })
                    let stage = ["first":"首次", "margin":"从容余量将尽", "last":"最后可行阶段"][stageKey] ?? "暂缓后复查"
                    let state = ["system":"系统已接收，展示待核", "visible":"在通知中心查到", "failed":"系统提交失败",
                                 "expired":"交接时窗口已变化，未提交", "denied":"未获通知权限", "unavailable":"通知不可用"][notice.result] ?? "效果待核，不重复投递"
                    VStack(alignment: .leading, spacing: 4) {
                        Text(stage + " · " + stamp(notice.submitted)).font(.caption).foregroundStyle(.secondary)
                        Text(state)
                    }
                }
                Text("已交接的提醒不能保证撤回。系统回执不代表你已读或事情已办完。")
                    .font(.caption).foregroundStyle(.secondary)
            }.frame(maxWidth: .infinity, alignment: .leading).padding(20)
        }
    }
}

struct ServicePanel: View {
    @ObservedObject var model: Model
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            StatusLine(model: model)
            if let view = model.view {
                if view.permission == 0 {
                    Button("允许系统通知…") { model.run(.send(Command(kind:"authorize_notifications"))) }
                } else if view.permission == 1 {
                    Text("请在系统设置 → 通知中检查 Hestia 提醒。").font(.caption)
                }
                Button(view.held == true ? "恢复派发" : "暂停派发，保留控制") {
                    model.run(.send(.write(view.held == true ? "release" : "hold")))
                }
                Button("停止 Core…") { model.confirm = true }.confirmationDialog("停止后，本机所有未到期提醒都不再触发，直到重新启动。", isPresented: $model.confirm) {
                    Button("排空并停止", role: .destructive) { model.run(.stop) }
                }
            } else {
                Button("启动服务") { model.run(.start(true)) }
            }
            if model.login == .requiresApproval {
                Button("登录项等待批准 · 系统设置") { SMAppService.openSystemSettingsLoginItems() }
            }
            if model.login == .enabled || model.login == .requiresApproval {
                Button("关闭登录启动") { model.run(.login(false)) }
            } else if model.view != nil {
                Button("设为登录后启动") { model.run(.login(true)) }
            }
        }.disabled(model.busy)
    }
}

struct Desktop: View {
    @ObservedObject var model: Model
    var body: some View {
        HStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Label("Hestia", systemImage: "flame.fill").font(.largeTitle.bold())
                    Text("本机测试版 · 仅用示例内容").foregroundStyle(.secondary)
                    Picker("工作区", selection: $model.page) {
                        ForEach(Page.allCases, id: \.self) { Text($0.rawValue) }
                    }.labelsHidden().pickerStyle(.segmented)
                    if !model.hidden && model.page == .tasks { Composer(model: model) }
                    if model.page != .tasks {
                        Text(model.mainGrant == nil ? "模型已关闭 · 本机委托照常" : "DeepSeek Flash · 已授权对话")
                            .font(.callout).foregroundStyle(.secondary)
                    }
                    Button(model.hidden ? "显示内容" : "隐藏内容") {
                        model.hidden.toggle()
                        if model.hidden { model.clearMemoryAnswer() }
                    }
                    Divider()
                    ServicePanel(model: model)
                    Divider()
                    Button("退出界面 · 不停止服务") { NSApp.terminate(nil) }
                }.frame(maxWidth: .infinity, alignment: .leading).padding(20)
            }.frame(width: 320).background(.ultraThinMaterial)
            Divider()
            if model.hidden {
                ContentUnavailableView("内容已隐藏", systemImage: "eye.slash")
            } else if model.page == .talk {
                Timeline(model: model)
            } else if model.page == .memory {
                MemoryList(model: model)
            } else if model.page == .settings {
                ModelSettings(model: model)
            } else {
            VStack(alignment: .leading, spacing: 0) {
                HStack {
                    Text("委托").font(.title2.bold())
                    Spacer()
                    Button("刷新") { model.refresh() }
                }.padding()
                if model.hidden || model.tasks.isEmpty {
                    ContentUnavailableView(model.hidden ? "内容已隐藏" : "暂无委托",
                             systemImage: model.hidden ? "eye.slash" : "tray")
                } else {
                    List(model.tasks, selection: $model.selected) { task in
                        HStack(alignment: .top, spacing: 10) {
                            Image(systemName: task.symbol).frame(width: 18)
                            VStack(alignment: .leading, spacing: 5) {
                                Text(task.title).font(.headline).lineLimit(2)
                                Text(task.summary).font(.callout).foregroundStyle(.secondary)
                            }
                        }.padding(.vertical, 8).tag(task.id)
                    }
                }
                if !model.hidden && (model.offset > 0 || model.tasks.count == 50) {
                    HStack {
                        Button("上一页") { model.offset -= 50; model.refresh() }.disabled(model.offset == 0)
                        Button("下一页") { model.offset += 50; model.refresh() }.disabled(model.tasks.count < 50)
                    }.padding()
                }
            }.frame(minWidth: 230)
            Divider()
            Group {
                if !model.hidden, let task = model.tasks.first(where: { $0.id == model.selected }) {
                    Details(model: model, task: task).id(task.id)
                } else {
                    ContentUnavailableView("选择一项委托", systemImage: "text.badge.checkmark",
                        description: Text("查看时刻、操作和交接回执"))
                }
            }.frame(minWidth: 300, idealWidth: 330, maxWidth: 400)
            }
        }.frame(minWidth: 900, minHeight: 610).background(Color(nsColor: .windowBackgroundColor))
            .onChange(of: model.page) { if model.page != .talk { model.clearMemoryAnswer() } }
    }
}
