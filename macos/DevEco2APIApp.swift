import AppKit
import Foundation
import SwiftUI

// MARK: - App Delegate & Entry

final class AppDelegate: NSObject, NSApplicationDelegate {
    weak var controller: ProxyController?

    func applicationWillTerminate(_ notification: Notification) {
        controller?.shutdownForQuit()
    }
}

@main
struct DevEco2APIApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var controller = ProxyController()

    var body: some Scene {
        WindowGroup("DevEco2API") {
            ContentView(controller: controller)
                .onAppear {
                    appDelegate.controller = controller
                }
        }
        .windowResizability(.contentSize)

        MenuBarExtra {
            Text(controller.isRunning ? "运行中 · \(controller.displayBaseURL)" : "已停止")
            if let quota = controller.quota, let p = quota.current {
                Divider()
                Text("\(quota.periodLabel)：剩余 \(ContentView.formatTokens(p.remaining))（\(String(format: "%.1f", p.percent_left))%）")
                Text(ContentView.quotaMenuUsageText(p))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else if controller.loggedIn {
                Divider()
                Text("用量额度：暂无数据")
                    .foregroundStyle(.secondary)
            }
            Divider()
            Button(controller.isRunning ? "停止服务" : "启动服务") {
                controller.toggleServer(!controller.isRunning)
            }
            Divider()
            Button("复制 Base URL (\(controller.settings.protocolMode == .openai ? "OpenAI /v1" : "Anthropic"))") {
                controller.copyToClipboard(controller.displayBaseURL, field: "base_url")
            }
            Button("复制 API Key") {
                controller.copyToClipboard(controller.settings.apiKey, field: "api_key")
            }
            Divider()
            Button("打开主界面") {
                NSApp.activate(ignoringOtherApps: true)
                for window in NSApp.windows {
                    window.makeKeyAndOrderFront(nil)
                }
            }
            Button("退出") {
                controller.shutdownForQuit()
                NSApp.terminate(nil)
            }
        } label: {
            Image(systemName: controller.isRunning ? "bolt.horizontal.circle.fill" : "bolt.horizontal.circle")
        }
    }
}
