import SwiftUI
import AppKit

enum Page: String, CaseIterable { case talk = "主对话", tasks = "委托", memory = "记忆", settings = "模型与用量" }

struct LocalMemoryAnswer: Decodable, Sendable {
    struct Reference: Decodable, Sendable {
        let memory_id: String
        let revision: Int
    }
    let text, status: String
    let references: [Reference]
}

struct Turn: Decodable, Identifiable, Sendable {
    struct Part: Decodable, Identifiable, Sendable {
        let intent, kind, label: String
        let target: String?
        var id: String { intent }
    }
    let request_id, text, status, reason, answer, claim, binding: String
    let parent: String?
    let tries, anchor: Int
    let parts: [Part]
    var id: String { request_id }
    var feedback: String {
        switch status {
        case "pending": return "正在回答 · 其他委托照常"
        case "answered": return answer
        case "blocked" where reason == "clarify": return "无法从原话核实拟稿，请明确时间和事项。"
        case "blocked" where reason == "unconfirmed": return "已隐藏未经本机核实的操作声明。"
        case "blocked": return reason == "disabled" ? "本次仅在本机处理，未发给模型。" : "引用已失效、跨授权或过长，请另起一条。"
        case "revoked" where reason == "privacy": return "已停止使用这条旧对话，已发送的请求无法收回。"
        case "revoked": return "授权已变更，不再显示待交付的回答。"
        case "withdrawn": return "已停止回答，不影响已受理的委托。"
        case "interrupted": return "服务已重启，未自动重发。"
        case "failed":
            let why = ["timeout":"等待超时，可能已计费","limited":"服务限流","credentials":"凭据未获认可",
                       "balance":"余额不足","busy":"并行请求已满","truncated":"回答不完整",
                       "model_mismatch":"实际模型与授权不符","unconfirmed":"回答包含未核实的操作",
                       "network":"连接失败"][reason] ?? "未收到有效答复"
            return why + "。没有自动换线或重发。"
        default: return ""
        }
    }
    var summary: String { (parts.map(\.label) + [feedback]).filter { !$0.isEmpty }.joined(separator: "\n") }
}

enum LinkTarget {
    case task(LocalTask), parent(Turn), replace(Turn)
    var label: String {
        switch self {
        case .task(let task): "针对 · " + task.title + " · v\(task.revision)"
        case .parent(let turn): "继续 · " + turn.text
        case .replace(let turn): "改口 · 仅停止旧回答 · " + turn.text
        }
    }
}

struct Charge: Decodable, Identifiable, Sendable {
    struct Tokens: Decodable, Sendable {
        let prompt, completion: Int
        let cached, reasoning: Int?
    }
    let request_id, attempt_id, model, route, outcome: String
    let usage: Tokens?
    let started, held, number: Int
    let sent: Bool
    let micros: Int?
    let reference_nanos: [Int]?
    let currency: String?
    var id: String { attempt_id }
    var amount: String {
        guard let micros, let currency else { return sent ? "费用待核" : "未交接" }
        return "\(Double(micros) / 1000000) \(currency)"
    }
}

struct Mapping: Decodable, Sendable {
    let official, flash, compatible, conflict, selectable: Bool
}

struct TalkField: View {
    @ObservedObject var model: Model
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let link = model.link {
                HStack {
                    Text(link.label).lineLimit(1)
                    Button("移除引用", systemImage: "xmark.circle") { model.link = nil }.labelStyle(.iconOnly)
                }.font(.callout).foregroundStyle(.secondary)
            }
            HStack(alignment: .bottom) {
                TextField("说点什么，或交办一件事", text: $model.composition, axis: .vertical)
                    .lineLimit(1...5).textFieldStyle(.roundedBorder).onSubmit { model.say() }
                Button("发送", systemImage: "arrow.up") { model.say() }
                    .buttonStyle(.borderedProminent)
                    .disabled(model.composition.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            Toggle("新输入仅本机处理", isOn: $model.localOnly)
                .toggleStyle(.checkbox).font(.callout)
            Text(model.localOnly || model.mainGrant == nil
                 ? "不发给模型 · 明确记忆回忆也只在本机处理；明确说“记住”会单独保存到本机。"
                 : "仅用示例 · 闲聊和引用前文会发给 DeepSeek；明确记忆回忆只在本机处理。明确说“记住”会单独保存到本机。")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }.disabled(model.busy || model.pending != nil || model.dialogue == nil || model.view?.isolated == true)
    }
}

struct ExchangeRow: View {
    @ObservedObject var model: Model
    let turn: Turn
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Spacer(minLength: 36)
                Text(turn.text).textSelection(.enabled).padding(12)
                    .background(Color.accentColor.opacity(0.12), in: RoundedRectangle(cornerRadius: 14))
            }
            HStack {
                Label(turn.status == "answered" ? "Hestia · 模型回复不代表操作成功" : "Hestia", systemImage: "flame.fill").foregroundStyle(.orange)
                Text(Date(timeIntervalSince1970: Double(turn.anchor)), style: .time)
                if turn.tries > 0 { Text("· 尝试 \(turn.tries)") }
            }.font(.caption).foregroundStyle(.secondary)
            ForEach(turn.parts) { part in
                if !part.label.isEmpty {
                    Label(part.label, systemImage: part.target == nil ? "info.circle" : "checkmark.circle")
                        .textSelection(.enabled)
                }
            }
            if !turn.feedback.isEmpty {
                Text(turn.feedback).textSelection(.enabled).lineSpacing(4)
                    .foregroundStyle(turn.status == "answered" ? Color.primary : Color.secondary)
            }
            HStack {
                if turn.status == "answered" && turn.parts.first?.kind == "suggest" {
                    Button("填入输入框，核对后再发送") {
                        model.link = nil; model.composition = turn.answer
                    }.disabled(!model.composition.isEmpty || model.link != nil ||
                               !Calendar.current.isDateInToday(Date(timeIntervalSince1970: Double(turn.anchor))))
                } else if turn.status == "answered" && turn.binding == model.mainGrant {
                    Button("接着说") { model.link = .parent(turn) }
                }
                if turn.status == "pending" || turn.status == "failed" {
                    Button("改口") { model.link = .replace(turn) }
                    Button("停止回答") { model.choose("dismiss", turn) }
                }
                if turn.status == "failed" && turn.tries < 3 && !model.localOnly {
                    if model.mainGrant != nil { Button("重试主线") { model.choose("retry", turn) } }
                    if let backup = model.backupGrant, backup != turn.binding, turn.parent == nil {
                        Button("仅本次用备用凭据") { model.choose("switch_once", turn) }
                    }
                }
            }.controlSize(.small).disabled(model.busy || model.pending != nil)
        }.frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct Timeline: View {
    @ObservedObject var model: Model
    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("主对话").font(.title2.bold())
                Spacer()
                Text("本机最近 24 小时 · 最多 50 条").font(.caption).foregroundStyle(.secondary)
                Button("刷新") { model.refresh() }
            }.padding()
            Divider()
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 24) {
                    if model.dialogue?.worker_error == true { Text("部分回答异常，请核查尝试记录。").foregroundStyle(.orange) }
                    if model.view?.isolated == true {
                        Text("恢复检查点不一致，旧对话与用量已隔离。请保留当前资料，仍可在委托页停止或取消。")
                    } else {
                        if let question = model.memoryQuestion, let answer = model.memoryAnswer {
                            VStack(alignment: .leading, spacing: 10) {
                                HStack {
                                    Spacer(minLength: 36)
                                    Text(question).textSelection(.enabled).padding(12)
                                        .background(Color.accentColor.opacity(0.12), in: RoundedRectangle(cornerRadius: 14))
                                }
                                Label("Hestia · 本机记忆回忆", systemImage: "flame.fill")
                                    .foregroundStyle(.orange).font(.caption)
                                Text(answer.text).textSelection(.enabled).lineSpacing(4)
                                Text(answer.references.isEmpty
                                     ? "仅本机查询 · 未引用可用记忆 · 回答未保存到对话"
                                     : "仅本机查询 · 当前版本依据 \(answer.references.count) 条 · 回答未保存到对话")
                                    .font(.caption).foregroundStyle(.secondary)
                            }.frame(maxWidth: .infinity, alignment: .leading)
                        }
                        if let turns = model.dialogue?.turns, !turns.isEmpty {
                            ForEach(turns.reversed()) { ExchangeRow(model: model, turn: $0) }
                        } else if model.memoryAnswer == nil {
                            ContentUnavailableView("从一件小事开始", systemImage: "bubble.left.and.text.bubble.right",
                                description: Text("试试「明天下午三点提醒我交材料，五点截止」。\n浏览委托不会改变输入对象。"))
                        }
                    }
                }.padding(22)
            }.defaultScrollAnchor(.bottom, for: .initialOffset)
             .defaultScrollAnchor(.bottom, for: .sizeChanges)
            Divider()
            TalkField(model: model).padding()
        }
    }
}

struct ModelSettings: View {
    @ObservedObject var model: Model

    private func selectFile(preview: Bool) {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.prompt = preview ? "仅预览声明" : "授权本次 Core"
        if preview { model.preview = nil }
        guard panel.runModal() == .OK, let file = panel.url else { return }
        do {
            let input = try FileHandle(forReadingFrom: file)
            defer { try? input.close() }
            let limit = preview ? 65536 : 256
            guard let bytes = try input.read(upToCount: limit + 1), bytes.count <= limit,
                  let content = String(data: bytes, encoding: .utf8) else { throw ServiceError.failed }
            if preview {
                model.run(.send(Command(kind: "hermes_preview", source: content, alias: model.alias)))
            } else if let epoch = model.dialogue?.epoch {
                let key = content.trimmingCharacters(in: .whitespacesAndNewlines)
                model.run(.send(Command(kind: "bind_model", epoch: epoch, role: model.backup ? "backup" : "main",
                    token: key, model: "deepseek-flash", purpose: "submitted_chat")))
            }
        } catch {
            model.failed = true; model.message = "文件不可用或过大。未发送。"
        }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Text("模型与用量").font(.title2.bold())
                Text("DeepSeek 官方 · deepseek-flash").font(.headline)
                Text("api.deepseek.com/chat/completions · 按服务商规则计费。只授权已发对话、提醒拟稿和明确续接的上下文。密钥仅留在本次 Core 内存；退出界面不撤权。").foregroundStyle(.secondary)
                Text("主线：\(model.mainGrant == nil ? "未授权" : "已绑定")　备用：\(model.backupGrant == nil ? "未授权" : "已绑定")")
                Toggle("独立绑定备用凭据（仅限手动单次选择）", isOn: $model.backup)
                HStack {
                    Button("选择单行 Key 文件并授权…") { selectFile(preview: false) }
                        .disabled(model.view?.isolated == true)
                    Button("撤销全部模型授权", role: .destructive) {
                        model.run(.send(Command(kind: "revoke_model", epoch: model.dialogue?.epoch)))
                    }.disabled(model.mainGrant == nil && model.backupGrant == nil)
                }
                Divider()
                Text("Hermes 声明预览").font(.headline)
                Text("只核对所选文件的模型、协议和接收方。不会继承凭据、工具或历史。").foregroundStyle(.secondary)
                HStack {
                    TextField("指定别名，留空查默认", text: $model.alias).textFieldStyle(.roundedBorder)
                        .onChange(of: model.alias) { model.preview = nil }
                    Button("选择配置…") { selectFile(preview: true) }
                }
                if let result = model.preview {
                    Text("官方地址 \(result.official ? "匹配" : "待核") · Flash \(result.flash ? "匹配" : "不符") · Chat 协议 \(result.compatible ? "匹配" : "待核")\(result.conflict ? " · 别名冲突" : "")")
                    if result.selectable {
                        Button("采用此 Flash 声明并独立选择 Key…") { selectFile(preview: false) }
                    } else { Text("与原生线路不完全匹配，不能采用。").foregroundStyle(.orange) }
                }
                Divider()
                Text("尝试记录").font(.headline)
                Text("每次尝试单列。缓存已含在输入里，预留不是实收。参考价按 2026-12-22 公示的谷价至峰价估算。").foregroundStyle(.secondary)
                ForEach(model.dialogue?.usage ?? []) { charge in
                    VStack(alignment: .leading, spacing: 5) {
                        HStack {
                            Text(Date(timeIntervalSince1970: Double(charge.started)), format: .dateTime.month().day().hour().minute())
                            Text("\(charge.route == "main" ? "主线" : "单次备用") · \(charge.request_id.prefix(6)) #\(charge.number)")
                            Spacer()
                            Text(charge.amount)
                        }
                        if let tokens = charge.usage {
                            Text("输入 \(tokens.prompt) · 其中缓存 \(tokens.cached.map(String.init) ?? "未知") · 输出 \(tokens.completion) Token")
                        } else { Text("用量待核 · 保留 \(charge.held) Token 预留") }
                        if let bounds = charge.reference_nanos, bounds.count == 2 {
                            Text(String(format: "Flash 参考价 US$%.8f 至 %.8f（非账单）", Double(bounds[0])/1e9, Double(bounds[1])/1e9))
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        Text(["answered":"已答复","late":"迟到，仅对账","pending":"交接待核","timeout":"超时"][charge.outcome] ?? "未交付")
                            .font(.caption).foregroundStyle(.secondary)
                    }.padding(.vertical, 4)
                }
                HStack {
                    Button("较新") { model.usageOffset -= 30; model.refresh() }.disabled(model.usageOffset == 0)
                    Button("较早") { model.usageOffset += 30; model.refresh() }.disabled(model.dialogue?.usage?.count != 30)
                }
            }.disabled(model.dialogue == nil || model.busy).padding(24)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}
