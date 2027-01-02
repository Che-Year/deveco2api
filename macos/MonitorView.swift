import AppKit
import Charts
import SwiftUI

struct MonitorView: View {
    let endpoint: GatewayEndpoint?
    let back: () -> Void

    @State private var days = 7
    @State private var model = ""
    @State private var status = ""
    @State private var data: MonitorSnapshot?
    @State private var message = ""
    @State private var selected: MonitorSnapshot.Record?
    @State private var confirmClear = false
    @State private var clearing = false
    @State private var visible = false
    @State private var refreshID = UUID()

    private struct Query: Equatable {
        let endpoint: GatewayEndpoint?
        let days: Int
        let visible: Bool
        let refreshID: UUID
    }

    private var filtered: [MonitorSnapshot.Record] {
        data?.records.filter {
            (model.isEmpty || $0.model == model) && (status.isEmpty || $0.status == status)
        } ?? []
    }

    private var query: Query {
        Query(endpoint: endpoint, days: days, visible: visible && !clearing, refreshID: refreshID)
    }

    var body: some View {
        GeometryReader { bounds in
            VStack(alignment: .leading, spacing: 10) {
                toolbar
                Text(endpoint == nil ? "服务已停止，请返回并启动服务。" : message)
                    .foregroundStyle(.secondary).font(.caption)
                if let data {
                    summary(data.today)
                    trend(data.trend)
                    filters(data.models)
                    records(filtered, wide: bounds.size.width >= 790)
                } else if endpoint != nil {
                    Spacer()
                    Button("重试") { refreshID = UUID() }
                        .frame(maxWidth: .infinity)
                }
                Spacer(minLength: 0)
                Text("保留 30 天汇总及最近 1,000 条记录 · 选择请求查看详情")
                    .font(.caption).foregroundStyle(.secondary)
            }
            .padding(16)
        }
        .background(WindowVisibility(visible: $visible))
        .task(id: query) { await poll(query) }
        .sheet(item: $selected) { details($0) }
    }

    private var toolbar: some View {
        HStack {
            Button(action: back) { Label("返回", systemImage: "chevron.left") }
            Text("监控").font(.title2.bold())
            Spacer()
            Button("刷新") { refreshID = UUID() }.disabled(endpoint == nil || clearing)
            Button("清空记录", role: .destructive) { confirmClear = true }
                .disabled(endpoint == nil || clearing)
                .confirmationDialog("删除所有日期汇总和请求明细？此操作无法撤销。", isPresented: $confirmClear) {
                    Button("清空", role: .destructive) {
                        clearing = true
                        Task { await clear() }
                    }
                }
        }
    }

    private func summary(_ day: MonitorSnapshot.Day) -> some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    metric("今日请求", compact(day.requests))
                    metric("失败", compact(day.errors))
                    metric("输入", day.usage_reported > 0 ? compact(day.input) : "—")
                    metric("输出", day.usage_reported > 0 ? compact(day.output_tokens) : "—")
                    metric("缓存命中", day.cache_hit_rate.map { String(format: "%.1f%%", $0 * 100) } ?? "—")
                }
                Text("中断 \(day.interrupted) 次 · 今日完整用量 \(day.usage_reported)/\(day.requests) 次 · 统计及趋势仅含完整用量")
                    .foregroundStyle(.secondary).font(.caption)
            }
            .padding(4)
        }
    }

    private func compact(_ value: Int) -> String {
        value.formatted(.number.notation(.compactName).precision(.fractionLength(0...1)))
    }

    private func metric(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title).font(.caption).foregroundStyle(.secondary)
            Text(value).font(.headline).monospacedDigit().lineLimit(1).minimumScaleFactor(0.7)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func trend(_ points: [MonitorSnapshot.Day]) -> some View {
        GroupBox {
            VStack(spacing: 6) {
                HStack {
                    Text("用量趋势").fontWeight(.semibold)
                    Spacer()
                    Picker("范围", selection: $days) {
                        Text("7 天").tag(7)
                        Text("30 天").tag(30)
                    }
                    .labelsHidden().pickerStyle(.segmented).frame(width: 140)
                }
                Chart(points) { day in
                    BarMark(x: .value("日期", String(day.date.suffix(5))), y: .value("Token", day.input))
                        .foregroundStyle(by: .value("类型", "输入"))
                    BarMark(x: .value("日期", String(day.date.suffix(5))), y: .value("Token", day.output_tokens))
                        .foregroundStyle(by: .value("类型", "输出"))
                }
                .chartXAxis {
                    AxisMarks(values: points.enumerated().compactMap { index, point in
                        index % (points.count > 7 ? 5 : 1) == 0 ? String(point.date.suffix(5)) : nil
                    })
                }
                .chartForegroundStyleScale(["输入": Color.blue, "输出": Color.teal])
                .frame(height: 110)
            }
            .padding(4)
        }
    }

    private func filters(_ names: [String]) -> some View {
        HStack {
            Picker("模型", selection: $model) {
                Text("全部模型").tag("")
                ForEach(names, id: \.self) { Text($0).tag($0) }
            }
            Picker("状态", selection: $status) {
                Text("全部状态").tag("")
                Text("成功").tag("completed")
                Text("失败").tag("error")
                Text("中断").tag("interrupted")
            }
            .frame(width: 106)
        }
        .labelsHidden()
    }

    @ViewBuilder
    private func records(_ rows: [MonitorSnapshot.Record], wide: Bool) -> some View {
        let selection = Binding<Int?>(
            get: { selected?.id },
            set: { id in selected = rows.first { $0.id == id } }
        )
        if rows.isEmpty {
            Text("暂无匹配的请求").foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if wide {
            Table(rows, selection: selection) {
                TableColumn("结束时间") { Text($0.finished_at.suffix(8)) }.width(70)
                TableColumn("协议", value: \.protocol).width(76)
                TableColumn("模型", value: \.model)
                TableColumn("状态", value: \.statusTitle).width(46)
                TableColumn("首字", value: \.first).width(76)
                TableColumn("总耗时", value: \.elapsed).width(76)
                TableColumn("速率", value: \.speed).width(88)
            }
        } else {
            Table(rows, selection: selection) {
                TableColumn("结束时间") { Text($0.finished_at.suffix(8)) }.width(70)
                TableColumn("协议", value: \.protocol).width(74)
                TableColumn("模型", value: \.model)
                TableColumn("状态", value: \.statusTitle).width(44)
            }
        }
    }

    private func tokenCount(_ count: Int, estimated: Bool?) -> String {
        guard let estimated else { return "—" }
        return count.formatted() + (estimated ? "（估算）" : "")
    }

    private func details(_ row: MonitorSnapshot.Record) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("请求详情").font(.title2.bold())
            Text(row.model).font(.headline).textSelection(.enabled)
            Text("\(row.finished_at.replacingOccurrences(of: "T", with: " ")) · \(row.protocol) · \(row.stream ? "流式" : "非流式")")
                .foregroundStyle(.secondary)
            Divider()
            LabeledContent("状态", value: row.statusTitle)
            if let category = row.error_category { LabeledContent("错误类别", value: category) }
            LabeledContent("输入", value: tokenCount(row.usage.prompt_tokens, estimated: row.input_estimated))
            LabeledContent("输出", value: tokenCount(row.usage.output_tokens, estimated: row.output_estimated))
            LabeledContent("首字", value: row.first)
            LabeledContent("总耗时", value: row.elapsed)
            LabeledContent("生成速率", value: row.speed)
            Button("关闭") { selected = nil }.keyboardShortcut(.defaultAction).frame(maxWidth: .infinity, alignment: .trailing)
        }
        .frame(width: 340).padding(22)
    }

    @MainActor private func poll(_ request: Query) async {
        guard request.visible, let endpoint = request.endpoint else { return }
        if data == nil { message = "正在加载监控数据…" }
        while !Task.isCancelled {
            do {
                let next: MonitorSnapshot = try await endpoint.request("/api/monitor?days=\(request.days)")
                guard !Task.isCancelled, request == query else { return }
                if !next.models.contains(model) { model = "" }
                data = next
                message = next.storage_error == nil
                    ? "更新于 \(Date().formatted(date: .omitted, time: .standard))"
                    : "历史存储异常，部分数据可能未保存。"
            } catch {
                guard !Task.isCancelled else { return }
                message = data == nil ? "无法读取监控，请检查服务后重试。" : "刷新失败，当前为上次读取的数据。"
            }
            try? await Task.sleep(nanoseconds: 3_000_000_000)
        }
    }

    @MainActor private func clear() async {
        defer { clearing = false }
        guard let endpoint else { return }
        struct Result: Decodable { let cleared: Bool }
        do {
            let result: Result = try await endpoint.request("/api/monitor", method: "DELETE")
            guard result.cleared else { throw URLError(.cannotWriteToFile) }
            data = nil
            model = ""
            status = ""
        } catch {
            message = "清空未完成，请检查服务和本地存储。"
        }
    }
}

private struct WindowVisibility: NSViewRepresentable {
    @Binding var visible: Bool

    func makeNSView(context: Context) -> Observer {
        let observer = Observer()
        observer.callback = { visible = $0 }
        return observer
    }

    func updateNSView(_ view: Observer, context: Context) {}

    final class Observer: NSView {
        var callback: ((Bool) -> Void)?
        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            NotificationCenter.default.removeObserver(self)
            guard let window else { return }
            NotificationCenter.default.addObserver(self, selector: #selector(update),
                name: NSWindow.didChangeOcclusionStateNotification, object: window)
            DispatchQueue.main.async { [weak self] in self?.update() }
        }

        @objc private func update() {
            callback?(window?.occlusionState.contains(.visible) == true)
        }
    }
}
