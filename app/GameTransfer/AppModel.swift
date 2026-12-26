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

/// Where the chosen game's saves are kept, as the setup screen shows it.
struct SavesPlace: Equatable {
    enum Kind { case normal, chosen, planned }

    var kind: Kind  // planned: chosen, but not used by a conversion or a game yet
    var path: String
    var files: Int
    var reachable: Bool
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

    /// Folders the user chose for saves that no conversion or game has used yet (`--saves`), by the place where the
    /// game's engine looks for them: the same for a game's .exe and its folder. Once the converter has used one, its own
    /// answers tell where the saves are.
    @Published private var plannedSaves: [String: String] = [:] { didSet { defaults.set(plannedSaves, forKey: "savesFolders") } }
    @Published private(set) var savesMessage: String?  // what the last change of the save folder did, in the converter's words
    @Published private(set) var savesError: String?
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

    private let defaults: UserDefaults
    private let languageSetting: LanguageSetting
    private let windowLanguage = Converter.language  // looked up now, before the menu can change what it is made from
    private let converter = Converter()
    private var preflightTask: Task<Void, Never>?
    private var pendingLog: [String] = []
    private var lastStage = ""
    private var afterStop: (() -> Void)?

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
        plannedSaves = defaults.dictionary(forKey: "savesFolders") as? [String: String] ?? [:]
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
        guard let preflight, !isImportingPackage, !isChangingSaves, !isBusy else { return false }
        return preflight.ok || isConvertingWithOverride
    }

    /// Convert would leave out the packages this game needs, as the user asked.
    var isConvertingWithOverride: Bool {
        guard let preflight else { return false }
        return !preflight.ok && preflight.canOverride && allowMissingPackages
    }

    /// The converter can play this game without converting it.
    var offersPlay: Bool { preflight?.canPlay ?? false }
    var canPlay: Bool { offersPlay && !isImportingPackage && !isChangingSaves && !isBusy }

    var savesPlace: SavesPlace? {
        guard let game = preflight?.game, let saves = game.saves else { return nil }
        if let planned = plannedSaves[saves.folder] {
            return SavesPlace(kind: .planned, path: SavesInfo.folder(for: game.appName, in: planned.fileURL).path,
                              files: 0, reachable: true)
        }
        return SavesPlace(kind: saves.custom ? .chosen : .normal, path: saves.location, files: saves.files,
                          reachable: saves.reachable)
    }

    // MARK: Choosing the game and the output folder

    func setGame(_ url: URL?) {
        game = url
        defaults.set(url?.path, forKey: "game")
        allowMissingPackages = false
        (notice, savesMessage, savesError) = (nil, nil, nil)
        recheck()
    }

    func chooseGame() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = true
        panel.allowedContentTypes = Self.contentTypes(for: ["exe", "pck"])
        panel.message = String(localized: "Choose the Windows game: its .exe file or the folder it is in.")
        panel.prompt = String(localized: "Choose")
        panel.directoryURL = game?.deletingLastPathComponent()
        if panel.runModal() == .OK, let url = panel.url { setGame(url) }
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
        if let url = Self.pickFolder(String(localized: "Choose where to put the Mac app."), near: outputFolder) {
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
            self.dropUsedSavesPlan()
            // The choice goes away with its checkbox, so it can't come back unseen.
            if self.preflight.map({ $0.ok || !$0.canOverride }) ?? true { self.allowMissingPackages = false }
        }
    }

    /// Asks for the downloaded package and adds it.
    func importPackage(for action: PreflightAction) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.treatsFilePackagesAsDirectories = false  // a .bundle is chosen as one item
        panel.allowsMultipleSelection = false
        panel.allowedContentTypes = Self.contentTypes(for: action.acceptExtensions)
        let kinds = action.acceptExtensions.map { ".\($0)" }.joined(separator: ", ")
        panel.message = String(localized: "Choose the package you downloaded (\(kinds)).")
        panel.prompt = String(localized: "Add")
        panel.directoryURL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
        if panel.runModal() == .OK, let url = panel.url { importPackage(kind: action.kind, from: url) }
    }

    func importPackage(kind: String, from url: URL) {
        guard !isImportingPackage else { return }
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
        if let url = URL(string: address) { NSWorkspace.shared.open(url) }
    }

    // MARK: Where the saves are kept

    /// Setup screen: asks for a folder, which the next conversion or game then uses.
    func chooseSavesFolder() {
        let near = savesPlace.flatMap { $0.kind == .normal ? nil : $0.path.fileURL }
        if let url = Self.pickFolder(savesPanelMessage, near: near) { planSaves(in: url) }
    }

    func planSaves(in folder: URL) {
        guard let key = preflight?.game.saves?.folder else { return }
        (savesMessage, savesError) = (nil, nil)
        guard FileManager.default.isWritableFile(atPath: folder.path) else {
            savesError = String(localized: "Nothing can be written into “\(folder.lastPathComponent)”. Choose another folder.")
            return
        }
        plannedSaves[key] = folder.path
        dropUsedSavesPlan()  // chosen again where the saves already are
    }

    /// Setup screen: forgets a folder that wasn't used yet; saves that are in one are brought back right away.
    func useNormalSaves() {
        guard let game, let saves = preflight?.game.saves else { return }
        (savesMessage, savesError) = (nil, nil)
        plannedSaves[saves.folder] = nil
        if saves.custom { changeSaves(of: game, .useDefault) }
    }

    /// Result screen: asks for a folder and moves the saves there right away.
    func moveSaves() {
        guard let app = result?.app else { return }
        let near = result?.saves.flatMap { $0.custom ? $0.location.fileURL : nil }
        if let url = Self.pickFolder(savesPanelMessage, near: near) { changeSaves(of: app, .move(to: url)) }
    }

    /// Result screen: brings the saves back to the normal place right away.
    func bringSavesBack() {
        if let app = result?.app { changeSaves(of: app, .useDefault) }
    }

    /// Changes the place with `gametransfer.saves` and shows what it answers.
    func changeSaves(of target: URL, _ change: SavesChange) {
        guard !isChangingSaves else { return }
        isChangingSaves = true
        (savesMessage, savesError) = (nil, nil)
        Task {
            defer { isChangingSaves = false }
            do {
                let saves = try await converter.saves(of: target, change)
                savesMessage = saves.message
                plannedSaves[saves.folder] = nil  // the latest choice counts
                if screen == .result {
                    result?.saves = saves
                } else if case .loaded(var preflight) = preflightState, preflight.game.saves?.folder == saves.folder {
                    preflight.game.saves = saves
                    preflightState = .loaded(preflight)
                }
            } catch {
                savesError = error.localizedDescription
            }
        }
    }

    func openSavesFolder(_ path: String) {
        let folder = path.fileURL
        if FileManager.default.fileExists(atPath: folder.path) {
            NSWorkspace.shared.open(folder)
        } else {
            savesMessage = String(localized: "The folder isn't there yet. The game makes it when it saves for the first time.")
        }
    }

    private var savesPanelMessage: String {
        String(localized: "Choose where to keep the saves of “\(title)”. The game gets a folder of its own in there.")
    }

    /// A planned folder that the converter has used in the meantime isn't a plan any more. Keeping it would undo a later
    /// change of the place. `now`: the converter's latest answer (default: the check's).
    private func dropUsedSavesPlan(_ now: SavesInfo? = nil) {
        guard let game = preflight?.game, let saves = now ?? game.saves, let planned = plannedSaves[saves.folder] else { return }
        let real = { (url: URL) in url.resolvingSymlinksInPath().standardizedFileURL.path }
        let same = real(SavesInfo.folder(for: game.appName, in: planned.fileURL)) == real(saves.location.fileURL)
        if same { plannedSaves[saves.folder] = nil }
    }

    // MARK: Converting and playing

    func convert() {
        guard canConvert, let game else { return }
        start(ConverterJob(game: game, output: outputFolder, saves: savesOption, testStart: testStart,
                           allowMissingPackages: isConvertingWithOverride))
    }

    /// Plays the Windows game as it is, with its engine's Mac version.
    func play() {
        guard canPlay, let game else { return }
        start(ConverterJob(game: game, saves: savesOption))
    }

    private var savesOption: URL? {
        (preflight?.game.saves?.folder).flatMap { plannedSaves[$0] }.map { URL(fileURLWithPath: $0) }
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

    /// Stops what is running, then calls `body` (for quitting).
    func stop(then body: @escaping () -> Void) {
        guard isBusy else { return body() }
        afterStop = body
        stop()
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
        let closed = String(localized: "“\(title)” was closed.")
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
            dropUsedSavesPlan(result.saves)
        }
        screen = self.result == nil ? .setup : .result
        (isStopping, gameIsRunning) = (false, false)
        if screen == .setup { refreshPreflight() }  // the saves may be somewhere else now
        if let body = afterStop {
            afterStop = nil
            body()
        } else if result.outcome == .played {
            closeIfHidden()
        } else if result.outcome != .cancelled {
            showWindow()
        }
    }

    // MARK: Result actions

    /// Back to the setup screen: with the same game when it didn't work, ready for another one when it did.
    func startOver() {
        let done = result?.app != nil
        (result, savesMessage, savesError) = (nil, nil, nil)
        screen = .setup
        if done { setGame(nil) } else { refreshPreflight() }
    }

    /// Opens the app, unless the real game already has saves here: then it asks first (see OpenGamePlan).
    func openGame() {
        guard let result, let app = result.app else { return }
        guard case .askAboutSaves(let testMode)? = result.openGamePlan else {
            NSWorkspace.shared.open(app)
            return
        }
        let response = ask(Self.savesAlert(for: result))
        switch (testMode, response) {
        case (_?, .alertFirstButtonReturn):
            playInTestMode()
        case (_?, .alertSecondButtonReturn), (nil, .alertFirstButtonReturn):
            NSWorkspace.shared.open(app)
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
        guard let command = result?.testMode else { return }
        do { try TestMode.launch(command) } catch { _ = ask(NSAlert(error: error)) }
    }

    func showReport() {
        guard let report = result?.reportMD else { return }
        if NSWorkspace.shared.urlForApplication(toOpen: report) != nil {
            NSWorkspace.shared.open(report)
        } else {  // no app claims .md files on this Mac
            NSWorkspace.shared.open([report], withApplicationAt: URL(fileURLWithPath: "/System/Applications/TextEdit.app"),
                                    configuration: NSWorkspace.OpenConfiguration())
        }
    }

    func showInFinder() {
        if let app = result?.app { NSWorkspace.shared.activateFileViewerSelecting([app]) }
    }

    // MARK: Quitting, and the language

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
    var canRestart: Bool { !isBusy && !isChangingSaves && !isImportingPackage }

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

    private static func pickFolder(_ message: String, near folder: URL?) -> URL? {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false
        panel.message = message
        panel.prompt = String(localized: "Choose")
        panel.directoryURL = folder?.deletingLastPathComponent()
        return panel.runModal() == .OK ? panel.url : nil
    }

    private static func recall(_ key: String, in defaults: UserDefaults) -> URL? {
        guard let path = defaults.string(forKey: key), FileManager.default.fileExists(atPath: path) else { return nil }
        return URL(fileURLWithPath: path)
    }
}
