// Parts of this file come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
// (engines/unity/LICENSE).
import AppKit
import SwiftUI

struct ContentView: View {
    @ObservedObject var model: AppModel

    var body: some View {
        Group {
            switch model.screen {
            case .setup:
                SetupView(model: model)
            case .converting:
                ConvertingView(model: model)
            case .playing:
                PlayingView(model: model)
            case .result:
                if let result = model.result { ResultView(model: model, result: result) }
            }
        }
        .frame(minWidth: 560, minHeight: 500)
    }
}

// MARK: - Choosing a game

struct SetupView: View {
    @ObservedObject var model: AppModel

    var body: some View {
        VStack(spacing: 0) {
            if model.game == nil {
                Welcome(model: model)
            } else {
                Form {
                    GameSection(model: model)
                    RequirementsSection(model: model)
                    if model.mayBeConverted { PlacesSection(model: model) }
                }
                .formStyle(.grouped)
                Divider()
                SetupButtons(model: model)
            }
        }
        .overlay {
            RoundedRectangle(cornerRadius: 10)
                .strokeBorder(Color.accentColor, lineWidth: 3)
                .padding(4)
                .opacity(model.isDropTarget && model.canChooseGame ? 1 : 0)
                .allowsHitTesting(false)
        }
        .dropDestination(for: URL.self) { urls, _ in model.drop(urls) } isTargeted: { model.isDropTarget = $0 }
    }
}

/// Asks for the game: in the menu, on the first screen and next to the chosen game. In the menu it has to be a view
/// that observes the model: what the app's `body` says about a button there isn't looked at again when the model
/// changes.
struct ChooseGameButton: View {
    @ObservedObject var model: AppModel
    var title: LocalizedStringKey = "Choose Game…"

    var body: some View { Button(title, action: model.chooseGame).disabled(!model.canChooseGame) }
}

/// The first thing to see: where to drop a game.
struct Welcome: View {
    @ObservedObject var model: AppModel

    var body: some View {
        VStack(spacing: 18) {
            VStack(spacing: 14) {
                Image(systemName: "gamecontroller")
                    .font(.system(size: 46))
                    .foregroundStyle(.tint)
                    .accessibilityHidden(true)
                Text("Drop a Windows game here").font(.title.bold())
                Text("Its .exe file, or the folder it is in.").foregroundStyle(.secondary)
                ChooseGameButton(model: model)
                    .controlSize(.large)
                    .keyboardShortcut(.defaultAction)
                    .padding(.top, 4)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background {
                RoundedRectangle(cornerRadius: 14)
                    .strokeBorder(Color.secondary.opacity(0.35), style: StrokeStyle(lineWidth: 1.5, dash: [7, 5]))
            }
            Text("Game Transfer knows games made with Godot, RPG Maker and Unity. It looks at the game first and tells you whether it can be converted.")
                .font(.callout)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: 460)
        }
        .padding(24)
    }
}

/// A symbol and what belongs to it. Every row uses this, so that all texts start at the same place, which is also where
/// a checkbox's text starts.
struct SymbolRow<Content: View>: View {
    let symbol: String
    var tint = Color.secondary
    var label: LocalizedStringKey?  // for VoiceOver, when the symbol says something that the text doesn't
    @ViewBuilder let content: Content

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: symbol)
                .foregroundStyle(tint)
                .frame(width: 16)
                .accessibilityLabel(label.map { Text($0) } ?? Text(verbatim: ""))
                .accessibilityHidden(label == nil)
            content
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

struct Notice: View {
    let text: String

    var body: some View {
        SymbolRow(symbol: "info.circle") { Text(verbatim: text).foregroundStyle(.secondary).textSelection(.enabled) }
    }
}

struct SetupButtons: View {
    @ObservedObject var model: AppModel

    var body: some View {
        HStack(spacing: 10) {
            Spacer()
            if model.offersPlay {
                Button("Play Now", action: model.play)
                    .help("Plays the Windows game right away, without making an app.")
                    .disabled(!model.canPlay)
            }
            Button(action: model.convert) {
                if model.isConvertingWithOverride { Text("Convert Anyway") } else { Text("Convert to Mac App") }
            }
            .keyboardShortcut(.defaultAction)
            .disabled(!model.canConvert)
        }
        .controlSize(.large)
        .padding(16)
    }
}

/// A file path: with ~, in one line, and in full when the pointer rests on it.
struct PathText: View {
    let path: String

    var body: some View {
        Text(verbatim: path.withTilde)
            .font(.caption)
            .foregroundStyle(.secondary)
            .lineLimit(1)
            .truncationMode(.middle)
            .help(Text(verbatim: path.fileURL.path))
    }
}

/// The chosen game and what is known about it.
struct GameSection: View {
    @ObservedObject var model: AppModel

    var body: some View {
        Section {
            HStack(alignment: .top, spacing: 12) {
                if let game = model.game {
                    Image(nsImage: NSWorkspace.shared.icon(forFile: game.path))
                        .resizable()
                        .frame(width: 40, height: 40)
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 4) {
                        Text(verbatim: model.title)
                            .font(.title3.bold())
                            .lineLimit(2)
                            .textSelection(.enabled)
                            .help(Text(verbatim: model.title))
                        engine
                        PathText(path: game.path)
                    }
                }
                Spacer(minLength: 8)
                ChooseGameButton(model: model, title: "Choose…")
            }
            if model.preflight?.game.support == .experimental {
                SymbolRow(symbol: "testtube.2") {
                    Text("Support for this engine is new. The game may not start, or parts of it may not work.")
                        .foregroundStyle(.secondary)
                }
            }
            if let notice = model.notice { Notice(text: notice) }
        }
    }

    @ViewBuilder private var engine: some View {
        if let game = model.preflight?.game, !game.engine.isEmpty {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(verbatim: game.engine).foregroundStyle(.secondary).textSelection(.enabled)
                if game.support == .experimental { Badge("Experimental") }
            }
        }
    }
}

struct Badge: View {
    private let text: LocalizedStringKey

    init(_ text: LocalizedStringKey) { self.text = text }

    var body: some View {
        Text(text)
            .font(.caption.weight(.medium))
            .padding(.horizontal, 7)
            .padding(.vertical, 2)
            .background(Color.orange.opacity(0.2), in: Capsule())
            .fixedSize()
    }
}

// MARK: - Where things go

/// Where the Mac app goes, where the saves are kept, and the test start.
struct PlacesSection: View {
    @ObservedObject var model: AppModel

    var body: some View {
        Section {
            PlaceRow(symbol: "folder", title: "Put the Mac app in") {
                PathText(path: model.outputFolder.path)
            } buttons: {
                Button("Choose…", action: model.chooseOutputFolder)
            }
            if let saves = model.saves { SavesRow(model: model, saves: saves) }
            PlaceRow(symbol: "checkmark.shield", title: "Test-start the Mac app") {
                aboutTestStart.font(.caption).foregroundStyle(.secondary)
            } buttons: {
                TestStartPicker(model: model).labelsHidden().fixedSize()
            }
        }
    }

    private var aboutTestStart: Text {
        switch model.testStart {
        case .auto: return Text("A window may open for a few seconds if the check in the background finds a problem or isn't possible. The test is protected, so it can't change your saves.")
        case .window: return Text("A window opens for a few seconds. The test is protected, so it can't change your saves.")
        case .off: return Text("The Mac app is only made. Whether it works shows when you open it.")
        }
    }
}

struct TestStartPicker: View {
    @ObservedObject var model: AppModel

    var body: some View {
        Picker("Test-start the Mac app", selection: $model.testStart) {
            Text("In the background").tag(TestStart.auto)
            Text("With its window, to check the first screen too").tag(TestStart.window)
            Text("Off").tag(TestStart.off)
        }
    }
}

/// A title with what changes it, and below them some lines about it.
struct PlaceRow<Details: View, Buttons: View>: View {
    let symbol: String
    let title: LocalizedStringKey
    @ViewBuilder let details: Details
    @ViewBuilder let buttons: Buttons

    var body: some View {
        SymbolRow(symbol: symbol) {
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(title)
                    Spacer(minLength: 0)
                    buttons
                }
                details
            }
        }
    }
}

/// Where the game's saves are kept, with the ways to change it. On the setup screen and on the result screen.
struct SavesRow: View {
    @ObservedObject var model: AppModel
    let saves: SavesInfo

    var body: some View {
        PlaceRow(symbol: "internaldrive", title: "Game saves") {
            PathText(path: saves.location)
            if let text = saves.problem { problem(text, .orange) } else {
                state.font(.caption).foregroundStyle(.secondary)
            }
            if let message = model.savesMessage ?? saves.message {
                Text(verbatim: message).font(.caption).textSelection(.enabled).padding(.top, 2)
            }
            if let others = saves.otherSaves {
                Button("Use the Other Saves Instead") { model.changeSaves(.use(others.fileURL)) }
                    .controlSize(.small)
                    .disabled(model.isChangingSaves)
                    .help(Text(verbatim: others.withTilde))
                    .padding(.top, 2)
            }
            if let error = model.savesError { problem(error, .red) }
        } buttons: {
            if model.isChangingSaves { ProgressView().controlSize(.small) }
            Button("Choose Folder…", action: model.chooseSavesFolder).disabled(model.isChangingSaves)
            Menu { SavesMenu(model: model, saves: saves) } label: {
                Image(systemName: "ellipsis.circle").accessibilityLabel(Text("More about the saves"))
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .disabled(model.isChangingSaves)
        }
    }

    private func problem(_ text: String, _ tint: Color) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 5) {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(tint).accessibilityHidden(true)
            Text(verbatim: text).textSelection(.enabled)
        }
        .font(.caption)
        .padding(.top, 2)
    }

    private var state: Text {
        switch (saves.custom, saves.files) {
        case (false, 0): return Text("The normal place for this game. There are no saves yet.")
        case (false, 1): return Text("The normal place for this game. 1 file is there.")
        case (false, let files): return Text("The normal place for this game. \(files) files are there.")
        case (true, 0): return Text("The folder you chose. There are no saves yet.")
        case (true, 1): return Text("The folder you chose. 1 file is there.")
        case (true, let files): return Text("The folder you chose. \(files) files are there.")
        }
    }
}

/// What else can be done with the saves.
struct SavesMenu: View {
    @ObservedObject var model: AppModel
    let saves: SavesInfo

    var body: some View {
        Button("Open Folder", action: model.openSavesFolder).disabled(!saves.reachable)
        Button("Import Saves…", action: model.importSaves)
        if saves.custom {
            Divider()
            Button("Use the Normal Place") { model.changeSaves(.useDefault) }
        }
    }
}

// MARK: - What the game needs

/// The preflight checklist for the chosen game.
struct RequirementsSection: View {
    @ObservedObject var model: AppModel

    var body: some View {
        Section {
            packageStatus  // first, so it is in view next to the package that was just added
            switch model.preflightState {
            case .idle:
                EmptyView()
            case .checking:
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("Looking at the game…").foregroundStyle(.secondary)
                }
            case .failed(let message):
                problem(message)
            case .noPython(let message):
                problem(message)
                Button("Get Python…") { model.openURL("https://www.python.org/downloads/macos/") }
            case .loaded(let preflight):
                checklist(preflight)
            }
        } header: {
            HStack(alignment: .firstTextBaseline) {
                switch model.preflightState {
                case .failed, .noPython: EmptyView()
                default:
                    if model.mayBeConverted { Text("What this game needs") } else { Text("This game can't be converted") }
                }
                Spacer()
                Button("Check Again", action: model.recheck)  // its answer would replace that of a change of the saves
                    .controlSize(.small)
                    .disabled(model.preflightState == .checking || model.isImportingPackage || model.isChangingSaves)
            }
        }
    }

    private func problem(_ message: String) -> some View {
        SymbolRow(symbol: "xmark.octagon.fill", tint: .red, label: "Problem") { Text(verbatim: message).textSelection(.enabled) }
    }

    @ViewBuilder private func checklist(_ preflight: PreflightResult) -> some View {
        ForEach(preflight.blockingItems) { RequirementRow(model: model, requirement: $0) }
        let warnings = preflight.warningItems
        if warnings.count >= 3 {
            let allPlugins = warnings.allSatisfy { $0.kind == "plugin" }
            DisclosureGroup {
                ForEach(warnings) { RequirementRow(model: model, requirement: $0) }
            } label: {
                SymbolRow(symbol: "exclamationmark.triangle.fill", tint: .yellow, label: "Warning") {
                    if allPlugins {
                        Text("\(warnings.count) unknown Windows plug-ins (features that need them may not work)")
                    } else {
                        Text("\(warnings.count) warnings")
                    }
                }
            }
        } else {
            ForEach(warnings) { RequirementRow(model: model, requirement: $0) }
        }
        ForEach(preflight.readyItems) { RequirementRow(model: model, requirement: $0) }
        let helpers = preflight.optionalHelpers
        if !helpers.isEmpty {
            DisclosureGroup {
                ForEach(helpers) { RequirementRow(model: model, requirement: $0) }
            } label: {
                if helpers.count == 1 { Text("1 Windows helper that a Mac doesn't need") } else {
                    Text("\(helpers.count) Windows helpers that a Mac doesn't need")
                }
            }
            .foregroundStyle(.secondary)
        }
        if preflight.checklist.isEmpty && helpers.isEmpty {
            Text("Nothing else is needed.").foregroundStyle(.secondary)
        }
        if !preflight.ok && preflight.canOverride {
            Toggle(isOn: $model.allowMissingPackages) {
                Text("Convert anyway, without the missing parts")
                Text("What needs them, such as sound or Steam, won't work in the Mac app.")
            }
            .toggleStyle(.checkbox)
        }
    }

    /// How adding a package went.
    @ViewBuilder private var packageStatus: some View {
        if model.isImportingPackage {
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("Adding the package…").foregroundStyle(.secondary)
            }
        } else if let notice = model.packageNotice {
            SymbolRow(symbol: "checkmark.circle.fill", tint: .green) { Text(verbatim: notice) }
        } else if let error = model.packageError {
            problem(error)
        }
    }
}

struct RequirementRow: View {
    @ObservedObject var model: AppModel
    let requirement: PreflightRequirement

    static func icon(for status: PreflightRequirement.Status) -> (symbol: String, tint: Color, label: LocalizedStringKey) {
        switch status {
        case .ready: return ("checkmark.circle.fill", .green, "Ready")
        case .missing: return ("arrow.down.circle.fill", .orange, "Missing")
        case .unsupported: return ("xmark.octagon.fill", .red, "Not possible")
        case .warning: return ("exclamationmark.triangle.fill", .yellow, "Warning")
        case .optional: return ("minus.circle", .secondary, "Not needed")
        }
    }

    var body: some View {
        let icon = Self.icon(for: requirement.status)
        // For the game as a whole the engine's name is above already, so only the reason is shown.
        let showsName = requirement.kind != "engine" && !requirement.name.isEmpty
        SymbolRow(symbol: icon.symbol, tint: icon.tint, label: icon.label) {
            VStack(alignment: .leading, spacing: 3) {
                if showsName { Text(verbatim: requirement.name).fontWeight(.semibold).foregroundStyle(.primary) }
                Text(verbatim: requirement.summary).foregroundStyle(showsName ? .secondary : .primary)
                if let detail = requirement.detail {
                    Text(verbatim: detail).font(.caption).foregroundStyle(.secondary)
                }
                if let action = requirement.action {
                    Text(verbatim: action.instructions).font(.caption).padding(.top, 2)
                    buttons(for: action)
                }
            }
            .textSelection(.enabled)
        }
    }

    @ViewBuilder private func buttons(for action: PreflightAction) -> some View {
        // For a tool the page explains it; there is nothing on it to download and add here.
        let page: LocalizedStringKey = action.kind == "tool" ? "Learn More…" : "Download…"
        if action.url != nil || action.canImport {
            HStack {
                if let url = action.url { Button(page) { model.openURL(url) } }
                if action.canImport {
                    Button { model.importPackage(for: action) } label: { Text(verbatim: action.label) }
                        .disabled(model.isImportingPackage)
                }
            }
            .controlSize(.small)
            .padding(.top, 2)
        }
    }
}
