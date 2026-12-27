// Parts of this file come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
// (engines/unity/LICENSE).
import AppKit
import Combine
import UniformTypeIdentifiers

/// What the check of the chosen game (`gametransfer.preflight`) has found so far.
enum PreflightState: Equatable {
    case idle  // no game chosen
    case checking
    case loaded(PreflightResult)
    case failed(String)  // this can't be used, or the check itself failed
    case noPython(String)  // nothing works before the user has installed one
}

/// State of the window: the chosen game, the running conversion or game, and the result.
@MainActor
final class AppModel: ObservableObject {
    enum Screen { case setup, converting, playing, result }

    // MARK: State

    /// The Windows game: a file (.exe, .pck) or a folder, passed to the converter as it was chosen.
    @Published private(set) var game: URL?
    /// Where the Mac app goes, with its reports and its test mode.
    @Published private(set) var outputFolder: URL
    /// How the converted game is started once, protected, to see whether it works. (Without a default here: with one, setting
    /// it in init would count as a change, and store what nobody chose.)
    @Published var testStart: TestStart { didSet { defaults.set(testStart.rawValue, forKey: "testStart") } }
    @Published var showDetails = false { didSet { defaults.set(showDetails, forKey: "showDetails") } }

    @Published private(set) var screen = Screen.setup
    @Published private(set) var progress = 0.0
    @Published private(set) var status = ""
    @Published private(set) var gameIsRunning = false  // on the playing screen: the game has started
    @Published private(set) var isStopping = false
    @Published private(set) var log: [String] = []
    @Published private(set) var result: ConversionResult?
    @Published private(set) var notice: String?
    @Published var isDropTarget = false  // something is being dragged over the window

    @Published private(set) var preflightState = PreflightState.idle
    /// Convert without the packages that are missing or have no Mac version (`--allow-missing-packages`).
    @Published var allowMissingPackages = false
    @Published private(set) var packageNotice: String?  // a package was just added
    @Published private(set) var packageError: String?  // a package could not be added
    @Published private(set) var isImportingPackage = false

    @Published private(set) var savesMessage: String?
    @Published private(set) var savesError: String?  // the last change of the save folder wasn't possible
    @Published private(set) var isChangingSaves = false

    /// The language chosen for this app; nil: the system's. The window speaks it from the next start on.
    @Published private(set) var language: Language?

    /// Set by the app: shows the window again when it was closed while something ran.
    var showWindow: () -> Void = {}
    /// Set by the app: a game that was played with the window closed has ended.
    var closeIfHidden: () -> Void = {}
    /// Set by the app: opens it a second time and quits this one.
    var restart: () -> Void = {}
    /// Shows a message or a question and waits for the answer. The tests answer it themselves: it would open a window.
    var ask: (NSAlert) -> NSApplication.ModalResponse = { $0.runModal() }
    /// Shows an open panel, prepared by what it is given, and waits for the choice. nil: cancelled. The tests answer
    /// this, too.
    var pick: ((NSOpenPanel) -> Void) -> URL? = { prepare in
        let panel = NSOpenPanel()
        prepare(panel)
        return panel.runModal() == .OK ? panel.url : nil
    }
    /// Opens an app, a folder, a page or a report, and shows a file in Finder. The tests only note what that would be.
    var open: (URL) -> Void = { url in
        // A report; not every Mac has an app that claims those.
        if url.pathExtension == "md" && NSWorkspace.shared.urlForApplication(toOpen: url) == nil {
            NSWorkspace.shared.open([url], withApplicationAt: URL(fileURLWithPath: "/System/Applications/TextEdit.app"),
                                    configuration: NSWorkspace.OpenConfiguration())
        } else {
            NSWorkspace.shared.open(url)
        }
    }
    var showFile: (URL) -> Void = { NSWorkspace.shared.activateFileViewerSelecting([$0]) }

    private let defaults: UserDefaults
    private let languageSetting: LanguageSetting
    private let windowLanguage = Converter.language  // looked up now, before the menu can change what it is made from
    private let converter = Converter()
    private var preflightTask: Task<Void, Never>?
    private var pendingLog: [String] = []
    private var lastStage = ""
    private var quitting: ((Bool) -> Void)?  // the user has quit; this waits for the end of what is going on

    /// The settings file named by $GAMETRANSFER_DEFAULTS (a path without ".plist"; the tests use that). nil: the user's
    /// settings.
    nonisolated static var settingsFile: String? {
        let path = ProcessInfo.processInfo.environment["GAMETRANSFER_DEFAULTS"] ?? ""
        return path.isEmpty ? nil : path
    }

    init(settings file: String? = AppModel.settingsFile) {
        defaults = file.flatMap(UserDefaults.init(suiteName:)) ?? .standard
        languageSetting = LanguageSetting(defaults: defaults, domain: file ?? Bundle.main.bundleIdentifier ?? "")
        language = languageSetting.choice
        game = Self.recall("game", in: defaults)
        outputFolder = Self.recall("outputFolder", in: defaults) ?? Self.defaultOutputFolder
        testStart = defaults.string(forKey: "testStart").flatMap(TestStart.init)
            ?? (defaults.object(forKey: "bootTest") as? Bool == false ? .off : .auto)  // it was only on or off at first
        showDetails = defaults.bool(forKey: "showDetails")
        NotificationCenter.default.addObserver(forName: NSApplication.willTerminateNotification, object: nil,
                                               queue: nil) { [converter] _ in converter.stopNow() }
        refreshPreflight()
    }

    // MARK: What the screens show

    var preflight: PreflightResult? {
        if case .loaded(let result) = preflightState { return result }
        return nil
    }

    /// The game's own title once it is known, else the name of what was chosen.
    var title: String {
        if let product = preflight?.game.product, !product.isEmpty { return product }
        return game?.deletingPathExtension().lastPathComponent ?? ""
    }

    var isBusy: Bool { screen == .converting || screen == .playing }

    /// A package is being added, or the saves are being changed. Never both, and no Check Again meanwhile: a check
    /// follows every new package, and its answer would replace what the converter says about the saves.
    var isChangingSetup: Bool { isImportingPackage || isChangingSaves }

    /// No other game while this one is being converted or played, or its saves are being changed: everything on the
    /// screen, and what is said at the end, would name the wrong one.
    var canChooseGame: Bool { !isBusy && !isChangingSaves }

    /// false when it is clear already that this game can't be converted, whatever the user adds. An engine that is only
    /// missing on this Mac can be added.
    var mayBeConverted: Bool {
        switch preflightState {
        case .idle, .checking: return true
        case .loaded(let preflight):
            return !preflight.requirements.contains { $0.blocking && $0.kind == "engine" && $0.status == .unsupported }
        case .failed, .noPython: return false
        }
    }

    var canConvert: Bool {
        guard let preflight, !isChangingSetup, !isBusy else { return false }
        return preflight.ok || isConvertingWithOverride
    }

    /// Convert would leave out the packages this game needs, as the user asked.
    var isConvertingWithOverride: Bool {
        guard let preflight else { return false }
        return !preflight.ok && preflight.canOverride && allowMissingPackages
    }

    /// The converter can play this game without converting it.
    var offersPlay: Bool { preflight?.canPlay ?? false }
    var canPlay: Bool { offersPlay && !isChangingSetup && !isBusy }

    /// Where the game on the screen keeps its saves: the chosen one, or the app that was made of it.
    var saves: SavesInfo? { screen == .result ? result?.saves : preflight?.game.saves }

    // MARK: Choosing the game and the output folder

    /// Shows this game on the setup screen and checks it. The ways that lead here ask canChooseGame first.
    func setGame(_ url: URL?) {
        if screen == .result { (result, screen) = (nil, .setup) }
        game = url
        defaults.set(url?.path, forKey: "game")
        allowMissingPackages = false
        (notice, savesMessage, savesError) = (nil, nil, nil)
        recheck()
    }

    func chooseGame() {
        guard canChooseGame else { return }
        let chosen = pick { panel in
            panel.canChooseFiles = true
            panel.canChooseDirectories = true
            panel.allowedContentTypes = Self.contentTypes(for: ["exe", "pck"])
            panel.message = String(localized: "Choose the Windows game: its .exe file or the folder it is in.")
            panel.prompt = String(localized: "Choose")
            panel.directoryURL = game?.deletingLastPathComponent()
        }
        if let chosen { setGame(chosen) }
    }

    /// Takes the game that was dropped on the window. false: it was refused.
    func drop(_ urls: [URL]) -> Bool {
        guard canChooseGame, let url = urls.first, url.isFileURL else { return false }
        setGame(url)
        return true
    }

    /// The user's own Applications folder needs no password, and Spotlight finds the games there. No space in the name:
    /// some Unity versions can't play a game's videos from a path that has one.
    static var defaultOutputFolder: URL {
        FileManager.default.urls(for: .applicationDirectory, in: .userDomainMask)[0].appendingPathComponent("Games")
    }

    func setOutputFolder(_ url: URL) {
        outputFolder = url
        defaults.set(url.path, forKey: "outputFolder")
        notice = nil
    }

    func chooseOutputFolder() {
        if let url = pickFolder(String(localized: "Choose where to put the Mac app."), near: outputFolder) {
            setOutputFolder(url)
        }
    }

    // MARK: What the game needs

    /// Checks the chosen game again, for example after installing something it needs.
    func recheck() {
        packageNotice = nil
        packageError = nil
        refreshPreflight()
    }

    /// Checks the chosen game; a check that is still running is stopped and its answer ignored.
    func refreshPreflight() {
        preflightTask?.cancel()
        guard let game else {
            preflightState = .idle
            return
        }
        preflightState = .checking
        preflightTask = Task { [weak self, converter] in
            let state: PreflightState
            do {
                state = .loaded(try await converter.preflight(game))
            } catch let error as ConverterError {
                if case .noPython = error { state = .noPython(error.localizedDescription) }
                else { state = .failed(error.localizedDescription) }
            } catch {
                state = .failed(error.localizedDescription)
            }
            guard !Task.isCancelled, let self else { return }
            self.preflightState = state
            // The choice goes away with its checkbox, so it can't come back unseen.
            if self.preflight.map({ $0.ok || !$0.canOverride }) ?? true { self.allowMissingPackages = false }
        }
    }

    /// Asks for the downloaded package and adds it.
    func importPackage(for action: PreflightAction) {
        let chosen = pick { panel in
            panel.canChooseFiles = true
            panel.canChooseDirectories = false
            panel.treatsFilePackagesAsDirectories = false  // a .bundle is chosen as one item
            panel.allowsMultipleSelection = false
            panel.allowedContentTypes = Self.contentTypes(for: action.acceptExtensions)
            let kinds = action.acceptExtensions.map { ".\($0)" }.joined(separator: ", ")
            panel.message = String(localized: "Choose the package you downloaded (\(kinds)).")
            panel.prompt = String(localized: "Add")
            panel.directoryURL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
        }
        if let chosen { importPackage(kind: action.kind, from: chosen) }
    }

    func importPackage(kind: String, from url: URL) {
        guard !isChangingSetup else { return }
        isImportingPackage = true
        packageNotice = nil
        packageError = nil
        Task {
            defer { isImportingPackage = false }
            do {
                let added = try await converter.installPackage(kind: kind, source: url)
                packageNotice = String(localized: "Added \(added).")
                refreshPreflight()
            } catch {
                packageError = error.localizedDescription
            }
        }
    }

    /// The types an open panel has to allow for these file name extensions. Each extension is looked up twice: as a
    /// file (.unitypackage, .dylib) and as a folder shown as one item, because "bundle" on its own gives a made-up
    /// file type that real .bundle packages don't have.
    static func contentTypes(for extensions: [String]) -> [UTType] {
        extensions.flatMap { name in
            [UTType(filenameExtension: name), UTType(filenameExtension: name, conformingTo: .package)].compactMap { $0 }
        }
    }

    func openURL(_ address: String) {
        if let url = URL(string: address) { open(url) }
    }

    // MARK: Where the saves are kept

    /// Asks for a folder and keeps the saves there from now on.
    func chooseSavesFolder() {
        let near = saves.flatMap { $0.custom ? $0.location.fileURL : nil }
        let message = String(localized: "Choose where to keep the saves of “\(title)”. The game gets a folder of its own in there.")
        if let url = pickFolder(message, near: near) { changeSaves(.move(to: url)) }
    }

    /// Asks for a folder with other saves. Those that were kept earlier are beside the present ones.
    func importSaves() {
        let message = String(localized: "Choose the folder with the saves, for example from the Windows game or a backup. “\(title)” goes on with a copy of them, and its present saves are kept.")
        if let url = pickFolder(message, near: saves?.location.fileURL) { changeSaves(.use(url)) }
    }

    /// Changes the saves of the game on the screen with `gametransfer.saves`, right away, and shows what it answers.
    /// nil: only looks again whether they can be reached. What the last change or the check has said stays then.
    func changeSaves(_ change: SavesChange?) {
        let isResult = screen == .result
        guard !isChangingSetup, !isBusy, let target = isResult ? result?.app : game else { return }
        isChangingSaves = true
        (savesMessage, savesError) = (nil, nil)
        Task {
            do {
                var saves = try await converter.saves(of: target, change)
                if change == nil, let before = self.saves {
                    (saves.message, saves.otherSaves) = (before.message, before.otherSaves)
                }
                if isResult {
                    result?.saves = saves
                } else if case .loaded(var preflight) = preflightState, preflight.game.saves?.folder == saves.folder {
                    preflight.game.saves = saves
                    preflightState = .loaded(preflight)
                }
            } catch {
                savesError = error.localizedDescription
            }
            isChangingSaves = false
            guard let reply = quitting else { return }
            quitting = nil
            if savesError != nil { showWindow() }  // it may have been closed, which quits too
            reply(savesError == nil)
        }
    }

    func openSavesFolder() {
        guard let saves, saves.reachable else { return }
        let folder = saves.location.fileURL
        if saves.problem != nil || FileManager.default.fileExists(atPath: folder.path) {
            open(folder)  // also one that this app can't see: Finder may be allowed to
        } else if saves.custom {  // it was there: the converter knows what to say about that
            changeSaves(nil)
        } else {
            savesMessage = String(localized: "The folder isn't there yet. The game makes it when it saves for the first time.")
        }
    }

    // MARK: Converting and playing

    func convert() {
        guard canConvert, let game else { return }
        start(ConverterJob(game: game, output: outputFolder, testStart: testStart,
                           allowMissingPackages: isConvertingWithOverride))
    }

    /// Plays the Windows game as it is, with its engine's Mac version.
    func play() {
        guard canPlay, let game else { return }
        start(ConverterJob(game: game))
    }

    private func start(_ job: ConverterJob) {
        screen = job.isPlay ? .playing : .converting
        (progress, status, isStopping, gameIsRunning) = (0, String(localized: "Starting…"), false, false)
        (log, pendingLog, lastStage) = ([], [], "")
        (result, notice, savesMessage, savesError) = (nil, nil, nil, nil)
        let events = converter.run(job)  // not in the task: a cancel that comes before that begins would be lost
        Task {
            var collector = ResultCollector(job)
            do {
                for try await event in events {
                    collector.add(event)
                    apply(event)
                }
            } catch {
                finish(.couldNotStart(error, isPlay: job.isPlay), job)
                return
            }
            finish(collector.result ?? .couldNotStart(ConverterError.noAnswer(""), isPlay: job.isPlay), job)
        }
    }

    /// Cancels the conversion, or closes the game.
    func stop() {
        guard isBusy, !isStopping else { return }
        isStopping = true
        status = String(localized: "Stopping…")
        converter.cancel()
    }

    private func apply(_ event: ConverterEvent) {
        switch event {
        case let .stage(_, message, value):
            progress = value
            if !isStopping { status = message }
            if message != lastStage { appendLog("▸ \(message)") }
            lastStage = message
        case .check(let check):
            appendLog("\(check.mark) \(check.name): \(check.message)")
        case .warning(let text):
            appendLog("⚠ \(text)")
        case .playing:
            gameIsRunning = true
        case .log(let line), .stderr(let line):
            appendLog(line)
        case .done, .exited:
            break
        }
    }

    /// Shows new lines a few times a second at most: a game can write thousands.
    private func appendLog(_ line: String) {
        pendingLog.append(line)
        guard pendingLog.count == 1 else { return }
        Task {
            try? await Task.sleep(nanoseconds: 150_000_000)
            flushLog()
        }
    }

    private func flushLog() {
        guard !pendingLog.isEmpty else { return }
        log = (log + pendingLog).suffix(2000)
        pendingLog = []
    }

    private func finish(_ result: ConversionResult, _ job: ConverterJob) {
        flushLog()
        // With what the converter has said meanwhile, but the row of the saves says its part itself.
        let closed = ([String(localized: "“\(title)” was closed.")] + result.whatToKnow.filter { $0 != saves?.message })
            .joined(separator: "\n")
        switch result.outcome {
        case .cancelled where job.isPlay:
            notice = gameIsRunning ? closed : String(localized: "Stopped before the game started.")
        case .cancelled:
            notice = result.headline
        case .played:
            notice = closed
        case .built, .unsupported, .failed:
            self.result = result
            self.result?.gameTitle = title
        }
        screen = self.result == nil ? .setup : .result
        (isStopping, gameIsRunning) = (false, false)
        if screen == .setup { refreshPreflight() }  // the saves may be somewhere else now
        if let reply = quitting {
            quitting = nil
            reply(true)
        } else if result.outcome == .played {
            closeIfHidden()
        } else if result.outcome != .cancelled {
            showWindow()
        }
    }

    // MARK: Result actions

    /// Back to the setup screen: with the same game when it didn't work, ready for another one when it did.
    func startOver() {
        guard canChooseGame else { return }
        let done = result?.app != nil
        (result, savesMessage, savesError) = (nil, nil, nil)
        screen = .setup
        if done { setGame(nil) } else { refreshPreflight() }
    }

    /// The app that was made. nil: it was moved or deleted since, and this has said so.
    private func finishedApp() -> URL? {
        guard let app = result?.app else { return nil }
        if FileManager.default.fileExists(atPath: app.path) { return app }
        let folder = app.deletingLastPathComponent().path.withTilde, alert = NSAlert()
        alert.messageText = String(localized: "“\(app.lastPathComponent)” isn't in its folder any more")
        alert.informativeText = String(localized: "Move it back to “\(folder)” first.")
        _ = ask(alert)
        return nil
    }

    /// Opens the app, unless the real game already has saves here: then it asks first (see OpenGamePlan).
    func openGame() {
        guard let result, let app = finishedApp() else { return }
        guard case .askAboutSaves(let testMode)? = result.openGamePlan else {
            open(app)
            return
        }
        let response = ask(Self.savesAlert(for: result))
        switch (testMode, response) {
        case (_?, .alertFirstButtonReturn):
            playInTestMode()
        case (_?, .alertSecondButtonReturn), (nil, .alertFirstButtonReturn):
            open(app)
        default:  // Cancel
            break
        }
    }

    /// The question Open Game asks when saves exist: Play in Test Mode (the default, when there is a test mode),
    /// Play With My Saves, Cancel.
    static func savesAlert(for result: ConversionResult) -> NSAlert {
        let alert = NSAlert()
        alert.alertStyle = .warning
        (alert.messageText, alert.informativeText) = result.savesQuestion
        if result.testMode != nil {  // the first button is the default
            alert.addButton(withTitle: String(localized: "Play in Test Mode"))
        }
        let mySaves = alert.addButton(withTitle: String(localized: "Play With My Saves"))
        alert.addButton(withTitle: String(localized: "Cancel")).keyEquivalent = "\u{1b}"
        if result.testMode == nil { mySaves.keyEquivalent = "" }  // Return must not risk the saves
        return alert
    }

    /// Starts the game through its protected test-mode launcher, which keeps the real saves out of reach.
    func playInTestMode() {
        // The launcher looks for the app next to its own folder.
        guard let command = result?.testMode, finishedApp() != nil else { return }
        do { try TestMode.launch(command) } catch { _ = ask(NSAlert(error: error)) }
    }

    func showReport() {
        if let report = result?.reportMD { open(report) }
    }

    func showInFinder() {
        if let app = finishedApp() { showFile(app) }
    }

    // MARK: Quitting, and the language

    /// The user wants to quit, or has closed the window while no game or conversion runs. One that runs is stopped,
    /// after a question. A change of the saves can't be broken off, so it is waited for; when it didn't work, the app
    /// stays and shows why. `reply` tells macOS how that ended: whether the app may go.
    func quit(_ reply: @escaping (Bool) -> Void) -> NSApplication.TerminateReply {
        if isBusy && !isStopping && ask(quitAlert()) != .alertSecondButtonReturn { return .terminateCancel }
        guard isBusy || isChangingSaves else { return .terminateNow }  // or it ended while the question was there
        quitting = reply
        stop()
        return .terminateLater
    }

    /// The question before quitting while something runs.
    func quitAlert() -> NSAlert {
        let alert = NSAlert()
        if screen == .playing {
            alert.messageText = String(localized: "“\(title)” is still running")
            alert.informativeText = String(localized: "Quitting Game Transfer closes the game. What wasn't saved in the game is lost.")
            alert.addButton(withTitle: String(localized: "Keep Playing"))
        } else {
            alert.messageText = String(localized: "The conversion isn't finished")
            alert.informativeText = String(localized: "Quitting Game Transfer stops it. You can start it again later.")
            alert.addButton(withTitle: String(localized: "Keep Converting"))
        }
        alert.addButton(withTitle: String(localized: "Quit")).keyEquivalent = ""
        return alert
    }

    /// Remembers the language for the next start, and says that it counts from then on. nil: the system's.
    func chooseLanguage(_ choice: Language?) {
        languageSetting.choice = choice
        language = choice
        guard let alert = languageAlert() else { return }
        let offersRestart = canRestart
        Task {  // once the menu has closed
            if ask(alert) == .alertFirstButtonReturn && offersRestart { restart() }
        }
    }

    /// Nothing is going on that a restart would break off.
    var canRestart: Bool { !isBusy && !isChangingSetup }

    /// What is said after a change, in the language that was chosen: whoever chose it can read that. nil when the window
    /// speaks it already.
    func languageAlert() -> NSAlert? {
        guard languageSetting.next.rawValue != windowLanguage else { return nil }
        let texts = languageSetting.next.texts, alert = NSAlert()
        alert.messageText = String(localized: "The language changes when Game Transfer is opened again", bundle: texts)
        if canRestart {
            alert.addButton(withTitle: String(localized: "Restart Now", bundle: texts))
            alert.addButton(withTitle: String(localized: "Later", bundle: texts)).keyEquivalent = "\u{1b}"
        } else {
            alert.addButton(withTitle: String(localized: "OK", bundle: texts))
        }
        return alert
    }

    // MARK: Helpers

    private func pickFolder(_ message: String, near folder: URL?) -> URL? {
        pick { panel in
            panel.canChooseDirectories = true
            panel.canChooseFiles = false
            panel.canCreateDirectories = true
            panel.allowsMultipleSelection = false
            panel.message = message
            panel.prompt = String(localized: "Choose")
            panel.directoryURL = folder?.deletingLastPathComponent()
        }
    }

    private static func recall(_ key: String, in defaults: UserDefaults) -> URL? {
        guard let path = defaults.string(forKey: key), FileManager.default.fileExists(atPath: path) else { return nil }
        return URL(fileURLWithPath: path)
    }
}
