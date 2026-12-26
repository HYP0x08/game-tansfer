// Parts of this file come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
// (engines/unity/LICENSE).
import SwiftUI

@main
enum Main {
    @MainActor static func main() {
        let args = Array(CommandLine.arguments.dropFirst())
        if args.first == "--headless" { Headless.run(Array(args.dropFirst())) }
        GameTransferApp.main()
    }
}

struct GameTransferApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate

    var body: some Scene {
        Window(Text(verbatim: "Game Transfer"), id: "main") {
            ContentView(model: appDelegate.model)
        }
        .defaultSize(width: 640, height: 700)  // room for what the game needs
        .commands {
            CommandGroup(replacing: .newItem) {
                Button("Choose Game…") { appDelegate.model.chooseGame() }
                    .keyboardShortcut("o")
            }
            CommandGroup(replacing: .appSettings) { LanguageMenu(model: appDelegate.model) }
            CommandGroup(replacing: .help) {}
        }
    }
}

/// Closing the window doesn't stop a game or a conversion: the app stays in the Dock until that is over. Only quitting
/// stops it, and asks first.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    let model = AppModel()

    func applicationDidFinishLaunching(_ notification: Notification) {
        model.showWindow = { [weak self] in
            guard let window = self?.window, !window.isVisible, !NSApp.isHidden else { return }
            window.makeKeyAndOrderFront(nil)
        }
        model.closeIfHidden = { [weak self] in
            if self?.window.map({ !$0.isVisible && !$0.isMiniaturized && !NSApp.isHidden }) ?? false { NSApp.terminate(nil) }
        }
        model.restart = {
            let configuration = NSWorkspace.OpenConfiguration()
            configuration.createsNewApplicationInstance = true
            // The new one first: when it can't be opened, this one stays.
            NSWorkspace.shared.openApplication(at: Bundle.main.bundleURL, configuration: configuration) { _, error in
                DispatchQueue.main.async {
                    if let error { NSAlert(error: error).runModal() } else { NSApp.terminate(nil) }
                }
            }
        }
    }

    /// SwiftUI keeps the window object when the window is closed.
    private var window: NSWindow? { NSApp.windows.first { $0.identifier?.rawValue == "main" } }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { !model.isBusy }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard model.isBusy else { return .terminateNow }
        guard model.isStopping || model.ask(model.quitAlert()) == .alertSecondButtonReturn else { return .terminateCancel }
        model.stop { sender.reply(toApplicationShouldTerminate: true) }
        return .terminateLater
    }
}
