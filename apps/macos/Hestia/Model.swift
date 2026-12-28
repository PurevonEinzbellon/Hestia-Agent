import Foundation
import ServiceManagement
import SwiftUI

enum TaskType: String, CaseIterable {
    case memo = "备忘", alarm = "定时", deadline = "截止"
}

struct Draft {
    var title = ""
    var type = TaskType.alarm
    var relative = false
    var minutes = 15
    var due = Date().addingTimeInterval(900)
    var deadline = Date().addingTimeInterval(7200)
    var once = false
    var margin = 0
    var minimum = 0
    var notice = 0
    var editing: LocalTask?

    init() {}
    init(_ task: LocalTask) {
        title = task.title
        editing = task
        guard let window = task.schedule else { return }
        type = window.deadline == nil ? .alarm : .deadline
        due = Date(timeIntervalSince1970: Double(window.due ?? 0))
        if let end = window.deadline { deadline = Date(timeIntervalSince1970: Double(end)) }
        once = task.once
        margin = (window.margin ?? 0) / 60
        minimum = (window.minimum ?? 0) / 60
        notice = (window.notice ?? 0) / 60
    }

    func command() -> Command {
        var request = Command.write(editing == nil ? (type == .memo ? "memo" : "alarm") : "reschedule", task: editing)
        if editing == nil { request.title = title }
        if type != .memo {
            // The editor displays minutes. Do not truncate untouched second-precision
            // fields or silently move an existing plan to the Mac's current zone.
            func seconds(_ minutes: Int, preserving original: Int?) -> Int {
                if let original, original / 60 == minutes { return original }
                return minutes * 60
            }
            let original = editing?.schedule
            var window = WindowPlan(zone: original?.zone ?? TimeZone.current.identifier)
            if relative { window.after = minutes * 60 }
            else {
                window.due = seconds(Int(due.timeIntervalSince1970) / 60, preserving: original?.due)
            }
            if type == .deadline {
                window.deadline = seconds(Int(deadline.timeIntervalSince1970) / 60, preserving: original?.deadline)
                window.margin = once ? 0 : seconds(margin, preserving: original?.margin)
                window.minimum = seconds(minimum, preserving: original?.minimum)
                window.notice = once ? 0 : seconds(notice, preserving: original?.notice)
            }
            request.schedule = window
            if editing == nil { request.once = once }
        }
        return request
    }
}

@MainActor
final class Model: ObservableObject {
    @Published var view: Reply?
    @Published var draft = Draft()
    @Published var page: Page = .talk
    @Published var dialogue: Reply?
    @Published var memoryPage: Reply?
    @Published var memoryQuestion: String?
    @Published var memoryAnswer: LocalMemoryAnswer?
    @Published var memoryOffset = 0
    @Published var deleteReview: DeletionReview?
    @Published var composition = ""
    @Published var localOnly = false
    @Published var link: LinkTarget?
    @Published var usageOffset = 0
    @Published var preview: Mapping?
    @Published var alias = ""
    @Published var backup = false
    @Published var quickTalk = true
    @Published var offset = 0
    @Published var busy = false
    @Published var message = ""
    @Published var failed = false
    @Published private var uncertainWrites: [Command] = []
    @Published var stoppedWaiting = false
    var pending: Command? { uncertainWrites.first }
    @Published var login = Client.agent.status
    @Published var selected: String?
    @Published var until = Date().addingTimeInterval(600)
    @Published var confirm = false
    @Published var hidden = false
    var showWindow: () -> Void = {}
    private var reading = false
    private var readAgain = false
    private var generation = 0

    var tasks: [LocalTask] { view?.tasks ?? [] }
    var status: String {
        guard let view else { return Client.stopped ? "已停止" : "未连接" }
        if view.isolated == true { return "旧库隔离 · 对话与用量已隐藏，禁止派发" }
        if view.held == true { return "已暂停派发" }
        return view.mode == "agent" ? "登录代理运行中" : "本机服务运行中"
    }
    var permission: String {
        switch view?.permission {
        case 2: "系统通知已允许"
        case 1: "通知未获允许 · 仅应用内记录"
        case 0: "尚未申请通知 · 仅应用内记录"
        default: "通知状态未知"
        }
    }

    func describe(_ error: Error) -> String {
        switch error {
        case ServiceError.stopped: return "本次登录已停止。点启动服务可恢复。"
        case ServiceError.waiting: return "登录项等待批准，请在系统设置中检查。"
        case ServiceError.loginUnconfirmed: return "登录项切换未确认。请核对系统登记与服务运行模式，暂不能保证提醒。"
        case ServiceError.incompatible: return "身份或版本不匹配，已拒绝连接。"
        case ServiceError.offline: return "服务不可达。请检查版本和服务状态。"
        case ServiceError.refused(let code):
            return ["duplicate_binding":"备用凭据不能与主线相同。",
                    "credential_in_speech":"请勿在聊天中发送密钥。请到模型与用量中单独授权。",
                    "invalid_profile":"只可预览受支持的模型声明，请核对别名、格式及重复项。",
                    "invalid_credential":"请选择有效的单行 Key 文件。",
                    "attempt_limit":"本条已达到尝试上限，未继续调用。",
                    "not_available":"当前不可切换或重试，请核对最新状态。",
                    "invalid_window":"请检查时间、截止和行动余量。",
                    "outside_window":"暂缓须晚于当前及首次提醒时间，并在可行动窗口内。",
                    "expired_window":"这个时间已经过期。",
                    "restore_isolated":"旧库已隔离，只能停止或取消。",
                    "once_used":"仅一次的提醒已交接，不能再次登记。",
                    "no_remaining_stage":"这个安排没有剩余提醒。请把提醒时刻改到未来。",
                    "stale_revision":"记录已变更或不存在，请刷新核对后再操作。",
                    "invalid_memory":"请单独填写一条明确的本人陈述，如“我喜欢烘焙”，最多 160 字。",
                    "duplicate_memory":"已有相同的记忆，请先核对那条记录与用途限制。",
                    "review_required":"删除复核已失效，请重新核对条目。",
                    "no_active_alarm":"这项提醒已停止。",
                    "request_conflict":"同一请求内容不一致，请核对原记录。",
                    "invalid_title":"标题不能为空或含控制字符。"][code] ?? "操作未受理，请核对当前状态。"
        default: return "未收到可靠回执，请刷新核对。"
        }
    }

    func reloadMemories() {
        memoryPage = nil
        deleteReview = nil
        refresh()
    }

    func clearMemoryAnswer() {
        memoryQuestion = nil
        memoryAnswer = nil
    }

    func recordUncertain(_ command: Command) {
        guard let id = command.request_id, !uncertainWrites.contains(where: { $0.request_id == id }) else { return }
        uncertainWrites.append(command)
    }

    func retryPending(_ id: String) {
        guard !busy, let request = pending, request.request_id == id else { return }
        run(.send(request))
    }

    func stopWaiting(_ id: String) {
        guard !busy, pending?.request_id == id else { return }
        uncertainWrites.removeFirst()
        stoppedWaiting = true
        message = ""
        deleteReview = nil
        generation += 1
        refresh()
    }

    func refresh() {
        guard !busy else { return }
        guard !reading else { readAgain = true; return }
        reading = true
        let current = generation
        let request = Command(kind: "snapshot", offset: offset)
        let history = Command(kind: "dialogue", offset: usageOffset)
        let memory = page == .memory && !hidden ? Command(kind: "memory_list", offset: memoryOffset) : nil
        Task {
            defer {
                reading = false
                if readAgain { readAgain = false; refresh() }
            }
            do {
                let (snapshot, chat, notes) = try await Task.detached {
                    let snapshot = try Client.exchange(request)
                    let chat = try Client.exchange(history)
                    let notes = try? memory.map { try Client.exchange($0) }
                    return (snapshot, chat, notes)
                }.value
                guard current == generation, request.offset == offset else { return }
                view = snapshot
                if page == .memory && !hidden && memory?.offset == memoryOffset && snapshot.isolated != true {
                    memoryPage = notes
                    if let review = deleteReview, notes?.memories?.contains(where: {
                        $0.id == review.item.id && $0.revision == review.item.revision
                    }) != true { deleteReview = nil }
                } else {
                    memoryPage = nil; deleteReview = nil
                }
                if snapshot.isolated == true {
                    dialogue = nil
                    link = nil
                } else if history.offset == usageOffset { dialogue = chat }
            } catch {
                if current == generation && view != nil {
                    view = nil; dialogue = nil; memoryPage = nil; deleteReview = nil
                    failed = true
                    message = describe(error)
                }
            }
            login = Client.agent.status
        }
    }

    enum Operation: Sendable {
        case start(Bool), stop, login(Bool), send(Command)
    }

    func run(_ operation: Operation) {
        guard !busy else { return }
        // Also guard already-composed actions. Never rewrite an existing
        // request under the same identity just to remove its grant.
        if localOnly, case .send(let command) = operation,
           command.grant != nil || command.kind == "retry" || command.kind == "switch_once" {
            failed = true
            message = "仅本机处理已开启，本次没有提交模型请求。"
            return
        }
        if case .send = operation { clearMemoryAnswer() }
        busy = true
        generation += 1
        message = ""
        failed = false
        let page = offset
        Task {
            defer { busy = false; login = Client.agent.status; refresh() }
            do {
                let response = try await Task.detached { () throws -> Reply? in
                    switch operation {
                    case .start(let resume): return try Client.start(resume: resume)
                    case .stop: try Client.drain(explicit: true); return nil
                    case .login(let enabled): return try Client.login(enabled)
                    case .send(let command): return try Client.exchange(command)
                    }
                }.value
                switch operation {
                case .send(let cmd):
                    uncertainWrites.removeAll { $0.request_id == cmd.request_id }
                    if cmd.kind == "say" && composition == cmd.text {
                        composition = ""; link = nil; offset = 0
                    }
                    if cmd.kind == "hermes_preview" { preview = response?.preview }
                    if ["bind_model", "revoke_model"].contains(cmd.kind) { dialogue = nil }
                    if ["alarm","memo","reschedule"].contains(cmd.kind) {
                        draft = Draft()
                        if cmd.kind != "reschedule" { offset = 0; selected = cmd.request_id }
                    }
                    message = response?.receipt?.kind == "blocked" ? "已被先到的取消阻止。" :
                        (cmd.kind == "authorize_notifications" ? "请以系统通知权限状态为准。" : "已记录 · 以当前状态为准")
                    if cmd.kind == "hermes_preview" { message = "已本机预览，未连接模型。" }
                    if cmd.kind == "bind_model" { message = "已授权，尚未验证凭据。" }
                    if cmd.kind == "revoke_model" { message = "已停用模型。已发请求不能撤回，仍核对用量。" }
                    if cmd.kind == "say" { message = "输入已受理，操作结果以本机回执为准。" }
                    if cmd.kind == "reschedule" {
                        switch response?.receipt?.plan {
                        case "expires_before_snooze": message = "已调整截止。暂缓超出可行动窗口，不会补响。"
                        case "paused": message = "时刻已改，此项仍暂停。恢复时会复核剩余窗口。"
                        case "held": message = "时刻已改，全部派发仍暂停。恢复时会复核剩余窗口。"
                        case "handoff_pending": message = "时刻已改，手机接管状态待核，未确认新安排。"
                        case "scheduled":
                            if let next = response?.receipt?.wake {
                                message = "受理时的下次提醒：" + Date(timeIntervalSince1970: Double(next)).formatted()
                            }
                        default: message = "请刷新核对后续提醒。"
                        }
                    }
                    if let answer = response?.memory_answer, cmd.kind == "say" {
                        memoryQuestion = cmd.text
                        memoryAnswer = answer
                        message = "这次回忆只在本机处理，没有发给模型。"
                    }
                    if cmd.kind == "memory_review", let entry = response?.memory, let claim = response?.claim {
                        message = ""
                        if self.page == .memory && !hidden {
                            if let count = response?.affected_count, count > 0 {
                                deleteReview = DeletionReview(item: entry, id: claim, count: count)
                            } else {
                                deleteReview = nil
                                failed = true
                                message = "无法核对同源记录范围，请更新本机服务后重试。"
                            }
                        }
                    }
                    if response?.receipt?.kind == "memory_receipt" {
                        memoryPage = nil; deleteReview = nil
                        if cmd.kind == "say" { memoryOffset = 0 }
                        message = cmd.kind == "memory_delete"
                            ? "已复核的本机记忆及同源派生已删除。独立对话、委托、旧备份和外部副本不在范围内。"
                            : "本机记忆操作已受理 · 以「记忆」当前版本为准。"
                    }
                    if response?.receipt?.kind == "memory_capture_receipt" {
                        memoryPage = nil
                        message = response?.receipt?.enabled == true
                            ? "自动经历摘要已开启。"
                            : "自动经历摘要已关闭；既有记忆保留。"
                    }
                case .stop:
                    view = nil; dialogue = nil; memoryPage = nil; deleteReview = nil
                    message = "已排空并停服。本次登录不自动重启。"
                case .login(let enabled):
                    if page == 0 { view = response }
                    message = enabled ? "已连接登录代理。重新登录后的启动仍需实测。" : "已切回手动服务。"
                case .start:
                    if page == 0 { view = response }
                }
            } catch {
                if case .send(let command) = operation, command.request_id != nil {
                    if case ServiceError.refused(let code) = error, code != "service_unavailable" {
                        uncertainWrites.removeAll { $0.request_id == command.request_id }
                    } else { recordUncertain(command) }
                }
                failed = true
                message = describe(error)
            }
        }
    }

    var mainGrant: String? { dialogue?.grants?["main"] }
    var backupGrant: String? { dialogue?.grants?["backup"] }

    func speechCommand() -> Command {
        var cmd = Command.write("say")
        cmd.text = composition
        cmd.zone = TimeZone.current.identifier
        cmd.grant = localOnly ? nil : mainGrant
        switch link {
        case .task(let task): cmd.target = task.id; cmd.revision = task.revision
        case .parent(let turn): cmd.parent = turn.id
        case .replace(let turn): cmd.replace = turn.id; cmd.claim = turn.claim
        case nil: break
        }
        return cmd
    }

    func say() {
        guard !busy, pending == nil, !composition.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        run(.send(speechCommand()))
    }

    func choose(_ kind: String, _ turn: Turn) {
        var cmd = Command.write(kind)
        cmd.target = turn.id
        cmd.claim = turn.claim
        if kind == "retry" { cmd.grant = mainGrant }
        if kind == "switch_once" { cmd.grant = backupGrant }
        run(.send(cmd))
    }

    func commit() {
        let request = draft.command()
        if let due = request.schedule?.due, due <= Int(Date().timeIntervalSince1970),
           draft.editing?.rank ?? -1 < 0 {
            failed = true
            message = "提醒时间需要晚于现在。"
            return
        }
        run(.send(request))
    }
}
