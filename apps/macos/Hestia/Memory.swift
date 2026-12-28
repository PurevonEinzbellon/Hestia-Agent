import SwiftUI

struct PinnedMemory: Decodable, Identifiable, Sendable {
    let memory_id, fact, source_id, zone, fact_source, fact_zone, subject, reason: String
    let edit_text: String?
    var editableFact: String { edit_text ?? fact }
    let revision, source_at, recorded_at, fact_at, changed_at: Int
    let proactive_blocked, recall_blocked, cloud_blocked, cloud_authorized: Bool
    var id: String { memory_id }

    func command(_ kind: String, purpose: String? = nil, text: String? = nil, claim: String? = nil) -> Command {
        var cmd = kind == "memory_review" ? Command(kind: kind) : Command.write(kind)
        cmd.target = id
        cmd.revision = revision
        cmd.purpose = purpose
        cmd.text = text
        if kind == "memory_correct" { cmd.zone = TimeZone.current.identifier }
        if kind == "memory_review" || kind == "memory_delete" { cmd.scope = "local_memory_only" }
        cmd.claim = claim
        return cmd
    }

    static func capture(_ enabled: Bool) -> Command {
        var cmd = Command.write("memory_capture")
        cmd.enabled = enabled
        return cmd
    }
}

struct DeletionReview: Identifiable {
    let item: PinnedMemory
    let id: String
    let count: Int
}

@MainActor
private final class MemoryEdit: ObservableObject {
    @Published var editing = false
    @Published var replacement = ""
}

private struct MemoryCard: View {
    @ObservedObject var model: Model
    let item: PinnedMemory
    @StateObject private var edit = MemoryEdit()

    private func date(_ seconds: Int, _ zone: String) -> String {
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd HH:mm:ss"
        formatter.timeZone = TimeZone(identifier: zone)
        return formatter.string(from: Date(timeIntervalSince1970: Double(seconds))) + " " + zone
    }

    private func stop(_ title: String, _ purpose: String, _ blocked: Bool) -> some View {
        Button(blocked ? title + " · 已停用" : "停用" + title) {
            model.run(.send(item.command("memory_disable", purpose: purpose)))
        }.disabled(blocked)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label(item.reason == "experience" ? "自动保存的经历摘要" : "本人明确要求保存",
                      systemImage: item.reason == "experience" ? "sparkles" : "pin.fill")
                    .foregroundStyle(.secondary)
                Spacer()
                Text("v\(item.revision)").monospacedDigit()
            }.font(.callout)
            Text(item.fact).font(.title3).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            DisclosureGroup("来源与版本") {
                VStack(alignment: .leading, spacing: 5) {
                    Text("记忆编号   " + item.id)
                    Text("首次提交   " + date(item.source_at, item.zone))
                    Text("来源请求   " + item.source_id)
                    if item.fact_source != item.source_id {
                        Text("当前依据   " + date(item.fact_at, item.fact_zone))
                        Text("依据请求   " + item.fact_source)
                    }
                    Text("本机记录   " + date(item.recorded_at, item.zone))
                    Text("最后变更   " + date(item.changed_at, item.zone))
                    Text(item.reason == "experience"
                         ? "来源时间是本机收到输入的时间，不等于事件发生时间。这里只保存摘要，不保留原文副本；不会主动提起或发给模型。"
                         : "以上不是事件发生时间。固定保留，直至你删除；不会自动变成设置或委托。")
                }.font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.top, 4)
            }
            HStack {
                Button(item.proactive_blocked ? "已禁止主动提起" : "别主动提") {
                    model.run(.send(item.command("memory_disable", purpose: "proactive")))
                }.disabled(item.proactive_blocked)
                stop("问答引用", "recall", item.recall_blocked)
                stop("云端使用", "cloud", item.cloud_blocked)
            }.controlSize(.small)
            if edit.editing {
                TextField("以“我”开头，填写一条完整陈述", text: $edit.replacement, axis: .vertical)
                    .textFieldStyle(.roundedBorder).lineLimit(1...5)
                HStack {
                    Button("保存纠正") {
                        model.run(.send(item.command("memory_correct", text: edit.replacement)))
                    }.buttonStyle(.borderedProminent)
                        .disabled(edit.replacement == item.editableFact || edit.replacement.isEmpty || edit.replacement.count > 160)
                    Button("放弃更改") { edit.editing = false; edit.replacement = "" }
                    Text("替换旧正文并停用旧来源派生，保留用途限制。").font(.caption).foregroundStyle(.secondary)
                }
            } else {
                HStack {
                    Button("纠正", systemImage: "pencil") { edit.replacement = item.editableFact; edit.editing = true }
                    Spacer()
                    Button("删除这条记忆…", systemImage: "trash", role: .destructive) {
                        model.run(.send(item.command("memory_review")))
                    }
                }
            }
        }.padding(16).background(.background, in: RoundedRectangle(cornerRadius: 14))
            .overlay(RoundedRectangle(cornerRadius: 14).stroke(.quaternary))
            .disabled(model.busy || model.pending != nil)
    }
}

struct MemoryList: View {
    @ObservedObject var model: Model
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("本机记忆").font(.title2.bold())
                Spacer()
                Button("刷新") { model.refresh() }
            }
            Text("明确说「记住」会保存你指定的陈述。普通对话只会按本机窄规则识别少数明确的第一人称经历，不为此额外调用模型。")
            Text("记忆只在你明确询问时于本机检索；不会主动提起，也不会把记忆加入模型上下文。停用问答引用后，仍可在这里查看。")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            Divider()
            if model.view?.isolated == true {
                ContentUnavailableView("旧库已隔离", systemImage: "lock.shield")
            } else if let result = model.memoryPage, let items = result.memories {
                Toggle("自动保存有明确依据的经历摘要", isOn: Binding(
                    get: { result.automatic_capture ?? true },
                    set: { model.run(.send(PinnedMemory.capture($0))) }
                )).disabled(model.busy || model.pending != nil)
                Text("关闭后只停止新自动摘要，不删除已有记录；明确的「记住」仍可使用。")
                    .font(.caption).foregroundStyle(.secondary)
                if items.isEmpty {
                    ContentUnavailableView(model.memoryOffset == 0 ? "还没有记忆" : "本页已空", systemImage: "pin")
                } else {
                    ScrollView {
                        LazyVStack(spacing: 12) {
                            ForEach(items) { item in
                                MemoryCard(model: model, item: item).id(item.id + ":\(item.revision)")
                            }
                        }
                    }
                }
                HStack {
                    Button("较新") { model.memoryOffset -= 20; model.reloadMemories() }.disabled(model.memoryOffset == 0)
                    Text("第 \(model.memoryOffset / 20 + 1) 页").foregroundStyle(.secondary)
                    Button("较早") { model.memoryOffset += 20; model.reloadMemories() }.disabled(result.more != true)
                }.disabled(model.busy)
            } else {
                ContentUnavailableView("暂未读到记忆清单", systemImage: "arrow.clockwise",
                    description: Text("请检查本机服务并刷新。"))
            }
        }.padding(20)
        .onAppear { model.reloadMemories() }
        .onDisappear { model.memoryPage = nil; model.deleteReview = nil }
        .alert(item: $model.deleteReview) { review in
            Alert(title: Text("删除这条本机记忆（v\(review.item.revision)）？"),
                  message: Text("\(review.item.fact)\n\n将删除本条及仍依赖同一来源的本机记忆正文，共 \(review.count) 条，无法撤销。保留无正文的失效标记、请求编号和操作回执。独立对话、委托、旧备份和外部副本不在范围内。"),
                  primaryButton: .destructive(Text("确认删除")) {
                      model.run(.send(review.item.command("memory_delete", claim: review.id)))
                  }, secondaryButton: .cancel(Text("保留")))
        }
    }
}
