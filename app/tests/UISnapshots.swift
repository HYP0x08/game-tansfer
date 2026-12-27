// Parts of this file come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
// (engines/unity/LICENSE).
import AppKit
import SwiftUI
import UniformTypeIdentifiers

/// Drives the window's AppModel through real runs of the stub converter, checks what the window would show and do, and
/// renders the screens as pictures. No window is opened and no window server is needed: keep it that way. Whoever runs
/// the tests is working on this Mac. Built by run_tests.sh from the app's sources, without their "@main", into a small
/// app bundle, so that it finds the app's translations.
///   UISnapshots <game.exe> <work folder> <picture folder>              every check, pictures in English
///   UISnapshots --pictures <game.exe> <work folder> <picture folder>   only pictures, in the language it is started with
///   UISnapshots --real <game.exe> <work folder> <converted app>        a few checks with the real converter: does the
///                                                                      window understand its answers?
///   UISnapshots --quit <game.exe> <work folder> <picture folder>       one check: AppKit really quits the app
/// $GAMETRANSFER_STUB_DIR has to be a folder for the stub's notes. Exit code 0 when every check passed.
@main
enum UISnapshots {
    static var pictures = ""
    static var work = ""
    static var stub = ""
    static var failures = 0

    @MainActor static func main() {
        var args = Array(CommandLine.arguments.dropFirst())
        let mode = ["--pictures", "--real", "--quit"].contains(args[0]) ? args.removeFirst() : ""
        let game = URL(fileURLWithPath: args[0])
        (work, pictures, stub) = (args[1], args[2], ProcessInfo.processInfo.environment["GAMETRANSFER_STUB_DIR"] ?? "")
        if mode == "--quit" { quitForReal(game) }
        let model = newModel()
        model.showDetails = true  // render the log expanded
        if mode == "--pictures" {
            tour(model, game)
        } else if mode == "--real" {
            checkRealConverter(model, game, app: URL(fileURLWithPath: args[2]))
        } else {
            checkChoosing(model, game)
            checkConversions(model)
            checkPlaying(model, game)
            checkSaves(model, game)
            checkRequirements(model, game)
            checkOneAtATime(model, game)
            checkOtherGame(model, game)
            checkQuestions(model)
            checkQuitting(model, game)
            checkLanguage(game)
        }
        let left = { ["preflight", "convert", "run", "saves"].flatMap(processes).filter { !gone($0) } }
        check("ui-nothing-left-running", wait(3) { left().isEmpty }, "every converter that was started has ended \(left())")
        exit(failures == 0 ? 0 : 1)
    }

    /// A model with a settings file of its own; the user's settings are never touched.
    @MainActor static func newModel(_ settings: String = "main") -> AppModel {
        quiet(AppModel(settings: "\(work)/settings-\(settings)"))
    }

    /// A question or a panel that nobody expected fails the test, and so does opening something: the real ones would
    /// show a window.
    @MainActor static func quiet(_ model: AppModel) -> AppModel {
        model.ask = { alert in
            check("ui-unexpected-question", false, alert.messageText)
            return .abort
        }
        model.pick = { _ in
            check("ui-unexpected-panel", false, "an open panel")
            return nil
        }
        model.open = { check("ui-unexpected-open", false, $0.absoluteString) }
        model.showFile = { check("ui-unexpected-in-finder", false, $0.path) }
        return model
    }

    // MARK: - Choosing a game

    @MainActor static func checkChoosing(_ model: AppModel, _ game: URL) {
        check("ui-start", model.preflightState == .idle && !model.canConvert && !model.offersPlay && model.testStart == .auto,
              "no game chosen: nothing to check, convert or play; the test start is in the background")
        check("ui-output-default", model.outputFolder.path == NSHomeDirectory() + "/Applications/Games" && !exists(model.outputFolder),
              "\(model.outputFolder.path), made by the converter when it is needed")
        render(SetupView(model: model), "1-welcome")
        render(SetupView(model: model), "1-welcome-dark", dark: true)

        mode(preflight: "ready")
        model.setGame(game)
        check("ui-exe-stays-a-file", model.game == game && calls("preflight").isEmpty, "\(model.game?.path ?? "none")")
        check("ui-checking", model.preflightState == .checking && !model.canConvert && !model.offersPlay, "Convert waits for the check")
        render(SetupView(model: model), "2-setup-checking")
        settle(model)
        check("ui-exe-reaches-the-converter", calls("preflight").last?.first == game.path, calls("preflight").last?.joined(separator: " ") ?? "no call")
        check("ui-ready", model.canConvert && model.canPlay && model.title == "Stub Game"
                  && model.preflight?.game.engine == "Godot 4.6.1", "\(model.title) · \(model.preflight?.game.engine ?? "?")")
        render(SetupView(model: model), "2-setup-ready", height: 620)
        render(SetupView(model: model), "2-setup-ready-dark", dark: true, height: 620)
        model.isDropTarget = true
        render(SetupView(model: model), "2-setup-drop-target", height: 620)
        model.isDropTarget = false

        let again = newModel()
        check("ui-remembered", again.game == game && settle(again)?.ok == true,
              "a new window starts with the last game, also when that is a file, and checks it")
    }

    // MARK: - Converting

    @MainActor static func checkConversions(_ model: AppModel) {
        let expected: [(mode: String, outcome: ConversionResult.Outcome)] = [
            ("built", .built), ("no-summary", .built), ("unsupported", .unsupported), ("failed", .failed), ("crash", .failed),
            ("boot-tested", .built), ("check-failed", .built), ("existing-saves", .built), ("odd", .built)]
        for (mode, outcome) in expected {
            let result = convert(model, mode, snapshot: mode == "boot-tested")
            check("ui-convert-\(mode)", result?.outcome == outcome && model.screen == .result,
                  "\(result?.outcome.rawValue ?? "no result"): \(result?.headline ?? "")")
            guard let result else { continue }
            render(ResultView(model: model, result: result), "4-result-\(mode)", height: 820)
            if mode == "boot-tested" || mode == "failed" {
                render(ResultView(model: model, result: result), "4-result-\(mode)-dark", dark: true, height: 820)
            }
            checkResult(mode, model, result)
            let before = model.game
            model.startOver()
            check("ui-after-\(mode)", model.screen == .setup && model.game == (outcome == .built ? nil : before),
                  outcome == .built ? "ready for another game" : "Back keeps the game")
            if model.game == nil { model.setGame(before) }
            settle(model)
        }

        checkTestStart(model)

        mode(convert: "slow")
        model.convert()
        wait { model.log.contains { $0.contains("[inspect]") } }
        let pid = processes("convert").last
        model.stop()
        let stopping = model.isStopping
        wait(8) { model.screen == .setup }
        check("ui-cancel", stopping && model.screen == .setup && model.notice?.isEmpty == false && gone(pid), model.notice ?? "still running")
        settle(model)
        render(SetupView(model: model), "3-setup-after-cancel", height: 660)

        let job = ConverterJob(game: URL(fileURLWithPath: "/x"), output: URL(fileURLWithPath: "/y"))
        let events: [[ConverterEvent]] = [[], [.stderr("KeyboardInterrupt")], [.stage(name: "tools", message: "", progress: 0)]]
        let said = events.map { events -> String in
            var collector = ResultCollector(job)
            for event in events + [.exited(code: 143, cancelled: true)] { collector.add(event) }
            return collector.result?.headline ?? ""
        }
        check("ui-cancel-without-an-answer", said[0] == "The conversion was cancelled." && said[1] == said[0]
                  && said[2].contains("unfinished files"),
              "before it had begun, also when Python complains about that, and when it had to be forced: \(said)")

        mode(convert: "late")
        model.setOutputFolder(URL(fileURLWithPath: "\(work)/out-late"))
        model.convert()
        wait { model.progress >= 1 }
        model.stop()
        let asked = model.isStopping
        wait { model.screen != .converting }
        check("ui-cancel-too-late", asked && model.result?.outcome == .built && model.result?.app != nil,
              "the app was finished already, so it is shown: \(model.result?.headline ?? model.notice ?? "nothing")")
        goBack(model)
    }

    /// What each kind of test start passes on, says and leaves behind. The default passes on nothing, so that the tests'
    /// $GAMETRANSFER_TEST counts: "quiet", never a window.
    @MainActor static func checkTestStart(_ model: AppModel) {
        let expected: [(TestStart, String, [String], String, String)] = [
            (.auto, "In the background", [], "boot=passed picture=skipped", "Test-starting the game (without a window or sound)"),
            (.window, "With its window, to check the first screen too", ["--test", "window"], "boot=passed picture=passed",
             "Test-starting the game (a window opens for a few seconds)"),
            (.off, "Off", ["--test", "off"], "boot=skipped", "Skipping the test start")]
        for (choice, title, arguments, states, stage) in expected {
            if #available(macOS 14.4, *) {
                let picker = Choices(TestStartPicker(model: model))
                picker.click(title)
                check("ui-test-\(choice)-chosen", picker.titles == expected.map(\.1) && picker.chosen == [title] && model.testStart == choice,
                      "\(picker.titles.joined(separator: ", ")); chosen: \(picker.chosen.joined())")
            } else { model.testStart = choice }
            if choice != .auto { render(SetupView(model: model), "2-setup-test-\(choice)", height: 620) }
            let result = convert(model, "boot-tested")
            let argv = calls("convert").last ?? []
            check("ui-test-\(choice)", Array(argv.dropFirst(2)) == arguments + ["--progress-json"] && result.map(Self.states) == states
                      && result?.evidence == (choice == .off ? "built" : "boot-tested") && model.log.contains("▸ \(stage)"),
                  "\(argv.dropFirst(2).joined(separator: " ")): \(result.map(Self.states) ?? "no result")")
            check("ui-test-\(choice)-remembered", newModel().testStart == choice, "a new window starts with it")
            goBack(model)
        }
        model.testStart = .auto

        // The setting was only on or off at first.
        let old = UserDefaults(suiteName: "\(work)/settings-old")
        let found = [false, true].map { on -> TestStart in
            old?.set(on, forKey: "bootTest")
            return newModel("old").testStart
        }
        old?.set(false, forKey: "bootTest")
        newModel("old").testStart = .window
        check("ui-test-old-setting", found == [.off, .auto] && newModel("old").testStart == .window,
              "off: \(found[0]), on: \(found[1]), and a new choice wins: \(newModel("old").testStart)")
    }

    static func states(_ result: ConversionResult) -> String {
        result.checks.map { "\($0.name)=\($0.state.rawValue)" }.joined(separator: " ")
    }

    @MainActor static func checkResult(_ mode: String, _ model: AppModel, _ result: ConversionResult) {
        let states = states(result), icon = ResultView.icon(for: result).symbol
        let detail = "checks [\(states)] evidence=\(result.evidence ?? "nil") attention=\(result.attention) icon=\(icon)"
        let tested = "checkmark.circle.fill", untested = "checkmark.circle", warning = "exclamationmark.triangle.fill"
        switch mode {
        case "built":
            let argv = calls("convert").last ?? []
            check("ui-plain-conversion", result.checks.isEmpty && icon == untested && result.openGamePlan == .openApp
                      && result.saves == nil && argv.first == model.game?.path && !argv.contains { $0.hasPrefix("--") && $0 != "--progress-json" },
                  argv.joined(separator: " "))
            check("ui-open-game", opened(model, model.openGame) == [result.app?.path], result.app?.path ?? "no app")
            check("ui-said-once", result.whatToKnow == ["The Steam overlay", "Windows-only plug-in not included: steam_api64.dll."]
                      && result.whatWasDone.count == 3 && result.nextSteps == ["Open the app and play."],
                  result.whatToKnow.joined(separator: " | "))
        case "no-summary":  // an empty headline and no lists: the app has words of its own
            check("ui-no-summary", result.headline == "The Mac app was made" && result.whatWasDone.isEmpty && result.whatToKnow.count == 2, detail)
        case "boot-tested":
            check("ui-checks-passed", states == "boot=passed picture=skipped" && result.evidence == "boot-tested"
                      && !result.attention && icon == tested && result.testMode != nil && result.saves?.files == 3
                      && result.openGamePlan == .openApp, detail)
            check("ui-saves-place-once", result.nextSteps == ["Open the app and play."],
                  "the place of the saves has its own line, which stays right when they are moved: \(result.nextSteps)")
        case "check-failed":
            check("ui-check-failed", states == "boot=failed" && result.evidence == "built" && result.attention && icon == warning
                      && !result.whatToKnow.contains(result.checks[0].message), "\(detail); the reason stands with the check only")
        case "existing-saves":
            check("ui-checks-unavailable", states == "boot=unavailable" && !result.attention && icon == untested, detail)
            checkMovedApp(model, result)
            checkTestMode(model, result)
        case "odd":  // fields of another type than expected: they are left out, the result stays
            check("ui-odd-fields", states == "boot=unavailable" && result.evidence == nil && result.saves == nil
                      && result.app != nil && result.whatWasDone.count == 3, detail)
        case "unsupported":  // the reason is the message and also "what's missing": shown once
            check("ui-reason-once", !result.message.isEmpty && result.whatToKnow.isEmpty && icon == warning, result.message)
        default:
            break
        }
    }

    /// The buttons that need the finished app, after somebody has moved it to another folder.
    @MainActor static func checkMovedApp(_ model: AppModel, _ result: ConversionResult) {
        guard let app = result.app, let command = result.testMode else { return check("ui-moved-app", false, "no app") }
        let screen = Reading(ResultView(model: model, result: result)), buttons = ["Open Game", "Play in Test Mode", "Show in Finder"]
        let unexpected = model.ask, folder = app.deletingLastPathComponent().path
        var said: [String] = []
        model.ask = { alert in
            said.append("\(alert.messageText). \(alert.informativeText)")
            render(alert, "5-message-moved")
            return .abort
        }
        let shown = opened(model) { whileMoved(app) { buttons.forEach(screen.press) } }
        RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.5))  // a launcher would have written its note by then
        check("ui-moved-app", buttons.map(screen.buttons) == [[true], [true], [true]] && shown.isEmpty && !exists(launchNote(command))
                  && said == Array(repeating: "“Stub Game.app” isn't in its folder any more. Move it back to “\(folder)” first.", count: 3),
              "opened: \(shown), launched: \(exists(launchNote(command))), said: \(said)")
        model.ask = unexpected
        check("ui-show-in-finder", opened(model, model.showInFinder) == ["in Finder: \(app.path)"], "the app in its folder")
    }

    /// Does something while the finished app is in another folder.
    static func whileMoved(_ app: URL?, _ body: () -> Void) {
        guard let app else { return }
        let away = URL(fileURLWithPath: "\(work)/Moved.app")
        try? FileManager.default.moveItem(at: app, to: away)
        body()
        try? FileManager.default.moveItem(at: away, to: app)
    }

    /// Where the stub's launcher of the test mode notes that it was started.
    static func launchNote(_ command: URL) -> URL { command.deletingLastPathComponent().appendingPathComponent("logs/stub-launch.log") }

    /// Open Game when the real game already has saves: the question asked, and test mode really starts the launcher
    /// (the stub's only writes logs/stub-launch.log).
    @MainActor static func checkTestMode(_ model: AppModel, _ result: ConversionResult) {
        let (title, message) = result.savesQuestion
        check("ui-saves-question", result.openGamePlan == .askAboutSaves(testMode: result.testMode)
                  && title == "“Stub Game” already has saves on this Mac"
                  && message.contains("~/Library/Application Support/Stub Co/Stub Game")
                  && message.contains("~/Library/Preferences/unity.Stub Co.Stub Game.plist"), title)
        let alert = AppModel.savesAlert(for: result)
        check("ui-saves-question-buttons", keys(alert) == "Play in Test Mode [return], Play With My Saves [none], Cancel [escape]", keys(alert))
        render(alert, "5-question-saves")

        guard let command = result.testMode else { return }
        model.playInTestMode()
        wait { exists(launchNote(command)) }
        let wrote = (try? String(contentsOf: launchNote(command), encoding: .utf8)) ?? ""
        check("ui-test-mode", wrote.contains(command.lastPathComponent), wrote.trimmingCharacters(in: .newlines))
    }

    // MARK: - Playing without converting

    @MainActor static func checkPlaying(_ model: AppModel, _ game: URL) {
        mode(preflight: "ready", play: "long")
        model.setGame(game)
        settle(model)
        model.play()
        check("ui-play-prepares", model.screen == .playing && !model.gameIsRunning, "first the engine's Mac version is prepared")
        wait { model.progress >= 0.3 }
        render(PlayingView(model: model), "3-playing-preparing")
        wait { model.gameIsRunning }
        let (player, sleeper) = (processes("run").last, pid(in: "game.pid"))
        render(PlayingView(model: model), "3-playing")
        render(PlayingView(model: model), "3-playing-dark", dark: true)
        let running = model.gameIsRunning && !gone(sleeper)
        let alert = model.quitAlert()
        check("ui-quit-question-playing", keys(alert) == "Keep Playing [return], Quit [none]", "\(alert.messageText): \(keys(alert))")
        render(alert, "5-question-quit-playing")
        model.stop()
        wait(8) { model.screen == .setup }
        check("ui-stop-game", running && model.screen == .setup && model.notice == "“Stub Game” was closed." && gone(player) && gone(sleeper),
              "\(model.notice ?? "no notice"); converter \(player ?? 0) and game \(sleeper ?? 0) are gone")
        check("ui-play-arguments", calls("run").last == [game.path, "--progress-json"], calls("run").last?.joined(separator: " ") ?? "no call")

        settle(model)
        mode(play: "played")
        model.play()
        wait { model.screen == .setup }
        check("ui-game-ended", model.notice == "“Stub Game” was closed." && model.result == nil, model.notice ?? "no notice")
        settle(model)

        // What the converter says around the game is shown, but only once: the row of the saves has its own part.
        let leftOut = "\(stub)/left-out"
        FileManager.default.createFile(atPath: leftOut, contents: nil)
        choose(model, game, "ready")
        mode(play: "told")
        model.play()
        wait { model.gameIsRunning }
        model.stop()
        wait(8) { model.screen == .setup }
        settle(model)
        let row = model.saves?.message ?? ""
        check("ui-game-told", row.contains("aren't used") && model.notice == "“Stub Game” was closed.\nThose in www/save weren't taken.\n"
                  + "The game has written files beside its program.", "\(model.notice ?? "no notice"); the saves: \(row)")
        render(SetupView(model: model), "3-setup-after-playing", height: 660)
        try? FileManager.default.removeItem(atPath: leftOut)
        choose(model, game, "ready")

        mode(play: "slow")
        model.play()
        wait { model.progress > 0 }
        model.stop()
        wait(8) { model.screen == .setup }
        check("ui-play-cancelled", model.notice == "Stopped before the game started." && model.result == nil, model.notice ?? "no notice")
        settle(model)

        for (kind, outcome) in [("failed", ConversionResult.Outcome.failed), ("unsupported", .unsupported), ("crash", .failed)] {
            mode(play: kind)
            model.play()
            wait { model.screen == .result }
            check("ui-play-\(kind)", model.result?.outcome == outcome && model.result?.app == nil, "\(model.result?.headline ?? "none"): \(model.result?.message ?? "")")
            if kind == "failed", let result = model.result { render(ResultView(model: model, result: result), "4-result-play-failed") }
            model.startOver()
            settle(model)
        }
    }

    // MARK: - Saves

    @MainActor static func checkSaves(_ model: AppModel, _ game: URL) {
        let folder = { (name: String) -> URL in
            let url = URL(fileURLWithPath: "\(work)/\(name)")
            try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
            return url
        }
        let change = { (change: SavesChange?) in
            model.changeSaves(change)
            wait { !model.isChangingSaves }
        }
        let said = { model.savesError ?? model.saves?.message ?? "nothing" }
        forgetSaves()
        mode(preflight: "ready", convert: "boot-tested", play: "played")
        model.setGame(game)
        settle(model)
        check("ui-saves-normal", model.saves?.custom == false && model.saves?.files == 3 && model.saves?.message == nil,
              model.saves?.location ?? "none")

        let place = model.saves!.location.fileURL
        check("ui-saves-folder-not-yet", opened(model, model.openSavesFolder).isEmpty
                  && model.savesMessage?.contains("when it saves for the first time") == true, model.savesMessage ?? "nothing said")
        try? FileManager.default.createDirectory(at: place, withIntermediateDirectories: true)
        let shown = opened(model, model.openSavesFolder)
        check("ui-saves-folder", shown == [place.path], "\(shown)")
        try? FileManager.default.removeItem(at: place)
        choose(model, game, "ready")

        // Before converting.
        model.changeSaves(.move(to: folder("My Saves")))
        let busy = model.isChangingSaves && !model.canConvert && !model.canPlay
        render(SetupView(model: model), "2-setup-saves-moving", height: 640)
        wait { !model.isChangingSaves }
        check("ui-saves-chosen", busy && calls("saves").last == [game.path, "--move-to", "\(work)/My Saves", "--json"]
                  && model.saves?.location == "\(work)/My Saves/Stub Game" && model.saves?.custom == true && model.canConvert,
              "right away, and nothing else can be started meanwhile: \(said())")
        render(SetupView(model: model), "2-setup-saves-chosen", height: 660)
        let reopened = newModel()
        settle(reopened)
        check("ui-saves-remembered", reopened.saves?.location == model.saves?.location, "the converter knows the place, not the window")
        model.play()
        wait { model.screen == .setup }
        settle(model)
        check("ui-saves-play", calls("run").last == [game.path, "--progress-json"] && model.saves?.location == "\(work)/My Saves/Stub Game",
              calls("run").last?.joined(separator: " ") ?? "no call")

        // On the result screen: the place of the app's saves.
        guard let app = convert(model, "boot-tested")?.app else { return check("ui-saves-converted", false, "no app") }
        check("ui-saves-converted", calls("convert").last?.contains("--saves") == false && model.saves?.custom == true, app.path)
        change(.move(to: folder("Has Saves")))
        check("ui-saves-others-there", calls("saves").last == [app.path, "--move-to", "\(work)/Has Saves", "--json"]
                  && model.saves?.location == "\(work)/Has Saves/Stub Game" && model.saves?.otherSaves == "\(work)/My Saves/Stub Game", said())
        render(ResultView(model: model, result: model.result!), "4-result-saves-others", height: 820)
        render(ResultView(model: model, result: model.result!), "4-result-saves-others-narrow", width: 560, height: 820)

        // Its disk goes away after that, and comes back. Only the converter can tell.
        let (before, note) = (model.saves!, "\(stub)/disk-gone")
        let useOthers = { Reading(ResultView(model: model, result: model.result!)).buttons("Use the Other Saves Instead") }
        let menu = { () -> [String]? in
            if #available(macOS 14.4, *) { return Choices(SavesMenu(model: model, saves: model.saves!)).enabled }
            return nil
        }
        FileManager.default.createFile(atPath: note, contents: nil)
        let nothing = opened(model, model.openSavesFolder)
        let asks = model.isChangingSaves
        wait { !model.isChangingSaves }
        check("ui-saves-disk-gone", asks && nothing.isEmpty && calls("saves").last == [app.path, "--json"] && model.savesMessage == nil
                  && model.savesError == nil && model.saves?.reachable == false && model.saves?.problem?.contains("Connect that disk") == true
                  && useOthers() == [] && menu()?.first != "Open Folder", model.savesMessage ?? model.saves?.problem ?? "no problem")
        check("ui-saves-disk-gone-menu", menu().map { $0.first == "Check Again" } ?? true, "can be chosen: \(menu() ?? [])")
        try? FileManager.default.removeItem(atPath: note)
        change(nil)
        check("ui-saves-disk-back", model.saves == before && useOthers() == [true] && menu().map { $0.first == "Open Folder" } ?? true,
              "as before, with what was said: \(said())")

        change(.use(model.saves!.otherSaves!.fileURL))
        check("ui-saves-use-others", calls("saves").last == [app.path, "--use", "\(work)/My Saves/Stub Game", "--json"]
                  && model.saves?.location == "\(work)/Has Saves/Stub Game" && model.saves?.otherSaves?.contains("(kept ") == true,
              "and there is a way back: \(said())")
        change(.move(to: folder("Not Allowed")))
        check("ui-saves-refused", model.savesError?.contains("Permission denied") == true
                  && model.saves?.location == "\(work)/Has Saves/Stub Game", said())
        render(ResultView(model: model, result: model.result!), "4-result-saves-refused", height: 820)
        change(.useDefault)
        check("ui-saves-back", calls("saves").last == [app.path, "--default", "--json"] && model.saves?.custom == false
                  && model.savesError == nil, said())
        goBack(model, game)
        check("ui-saves-same-place", model.saves?.custom == false && model.saves?.message == nil, "the setup screen asks again")

        change(.move(to: folder("Not Connected")))
        model.recheck()
        settle(model)
        check("ui-saves-unreachable", model.saves?.problem?.contains("Connect that disk") == true, model.saves?.problem ?? "no problem")
        render(SetupView(model: model), "2-setup-saves-unreachable", height: 660)
        model.openSavesFolder()
        check("ui-saves-unreachable-once", model.savesMessage == nil, "nothing else is said about the folder: \(model.savesMessage ?? "nothing")")
        if #available(macOS 14.4, *) {
            let menu = Choices(SavesMenu(model: model, saves: model.saves!))
            check("ui-saves-unreachable-menu", menu.titles == ["Open Folder", "Check Again", "Import Saves…", "Use the Normal Place"]
                      && menu.enabled == ["Check Again", "Import Saves…", "Use the Normal Place"], "can be chosen: \(menu.enabled.joined(separator: ", "))")
        }
        forgetSaves()
    }

    // MARK: - What the game needs

    @MainActor static func checkRequirements(_ model: AppModel, _ game: URL) {
        choose(model, game, "experimental")
        check("ui-experimental", model.preflight?.game.support == .experimental && model.canConvert && model.canPlay, model.preflight?.game.engine ?? "?")
        render(SetupView(model: model), "2-setup-experimental", height: 700)
        render(SetupView(model: model), "2-setup-experimental-dark", dark: true, height: 700)

        let runtime = choose(model, game, "missing-runtime")
        check("ui-missing-runtime", model.mayBeConverted && !model.canConvert && !model.offersPlay && runtime?.canOverride == false
                  && model.saves != nil, "it can be converted once that is there: \(runtime?.checklist.first?.summary ?? "no result")")
        render(SetupView(model: model), "2-setup-missing-runtime", height: 780)

        choose(model, game, "recognized")
        check("ui-recognized", !model.mayBeConverted && !model.canConvert && !model.offersPlay && model.saves == nil
                  && model.preflight?.checklist.map(\.summary) == ["This is a game made with GameMaker. Game Transfer can't convert those yet."],
              model.preflight?.checklist.first?.summary ?? "no message")
        render(SetupView(model: model), "2-setup-recognized")

        choose(model, game, "unity")
        check("ui-unity", model.canConvert && !model.offersPlay && model.preflight?.game.engine == "Unity 2022.3.38f1 · Mono"
                  && model.preflight?.noteItems.count == 1, "no Play Now: \(model.preflight?.game.engine ?? "?")")
        render(SetupView(model: model), "2-setup-unity", height: 860)

        choose(model, game, "can-run-blocked")
        check("ui-play-blocked", !model.offersPlay && !model.canConvert, "nothing is offered that would only fail")

        let missing = choose(model, game, "missing-packages")
        render(SetupView(model: model), "2-setup-missing", height: 1300)
        render(SetupView(model: model), "2-setup-missing-dark", dark: true, height: 1300)
        let blocked = !model.canConvert
        model.convert()  // does nothing while something is missing
        let ignored = model.screen == .setup
        model.allowMissingPackages = true
        check("ui-missing", missing?.canOverride == true && blocked && ignored && model.canConvert && model.isConvertingWithOverride
                  && missing?.checklist.map(\.id) == ["fmod", "steam", "plugin:groundsdk", "unity", "hlslcc"],
              missing?.checklist.map(\.id).joined(separator: " ") ?? "no result")
        let converted = convert(model, "built")
        check("ui-missing-converted-anyway", converted?.outcome == .built && calls("convert").last?.contains("--allow-missing-packages") == true,
              calls("convert").last?.joined(separator: " ") ?? "no call")
        goBack(model, game)
        check("ui-missing-choice-forgotten", !model.allowMissingPackages && !model.canConvert, "choosing a game again forgets it")

        let plugin = choose(model, game, "unsupported-plugin")
        check("ui-unsupported-plugin", plugin?.canOverride == true && !model.canConvert && plugin?.checklist.first?.status == .unsupported,
              plugin?.checklist.first?.summary ?? "no result")
        let engine = choose(model, game, "engine-blocker")
        model.allowMissingPackages = true
        check("ui-engine-blocker", engine?.ok == false && !model.mayBeConverted && !model.canConvert, engine?.blockers.first ?? "no result")

        choose(model, game, "invalid")
        check("ui-no-game", model.preflightState == .failed("No Windows game was found here. Choose the game's .exe file or the folder it is in.")
                  && !model.canConvert, "\(model.preflightState)")
        render(SetupView(model: model), "2-setup-no-game")
        choose(model, game, "crash")
        check("ui-check-crash", model.preflightState == .failed(
                  "The check of this game didn't finish (exit code 1): RuntimeError: stub preflight crash"), "\(model.preflightState)")

        let newer = choose(model, game, "newer")
        check("ui-newer-converter", newer?.ok == true && newer?.game.support == nil && newer?.game.saves == nil && newer?.requirements.count == 1
                  && newer?.requirements.first?.status == .warning && model.canConvert, "unknown values are left out, the rest counts")

        choose(model, game, "long-names")
        check("ui-long-names", model.title.count > 40 && model.preflight?.warningItems.count == 4, model.title)
        for width in [560, 640] as [CGFloat] {
            render(SetupView(model: model), "2-setup-long-names-\(Int(width))", width: width, height: 760)
        }
        render(SetupView(model: model), "2-setup-long-names-dark", dark: true, width: 560, height: 760)
        mode(convert: "boot-tested", play: "long")
        model.play()
        wait { model.gameIsRunning }
        render(PlayingView(model: model), "3-playing-long-name", width: 560)
        model.stop()
        wait(8) { model.screen == .setup }
        settle(model)

        checkHints(model, game)
        checkPackages(model, game)
        checkGameChange(model, game)
        checkNoPython(model, game)
        choose(model, game, "ready")
    }

    /// Warnings and notes: one or two are shown as they are, more behind a line that counts them. What they are about
    /// is for the converter to say, so nothing else is in that line.
    @MainActor static func checkHints(_ model: AppModel, _ game: URL) {
        let shown = { (mode: String) -> [String] in
            choose(model, game, mode)
            render(SetupView(model: model), "2-setup-\(mode)", height: 760)
            return Reading(SetupView(model: model)).texts
        }
        let (few, many) = (shown("few-hints"), shown("hints"))
        let names = ["Windows functions", "Windows Media", "Scripts", "Other files"], counted = ["3 warnings", "3 notes"]
        check("ui-few-hints", names.allSatisfy(few.contains) && few.filter { $0 == "Warning" }.count == 2
                  && few.filter { $0 == "Note" }.count == 2, few.joined(separator: " | "))
        check("ui-many-hints", counted.allSatisfy(many.contains) && !many.contains(where: names.contains)
                  && !many.contains { $0.contains("plug-in") || $0.contains("helper") }, many.joined(separator: " | "))
    }

    @MainActor static func checkPackages(_ model: AppModel, _ game: URL) {
        choose(model, game, "missing-packages")
        model.importPackage(kind: "fmod", from: URL(fileURLWithPath: "\(work)/bad.unitypackage"))
        let busy = model.isImportingPackage && !model.canConvert
        wait { !model.isImportingPackage }
        check("ui-bad-package", busy && model.packageError == "This file is not a valid package." && model.packageNotice == nil,
              model.packageError ?? "no error")
        render(SetupView(model: model), "2-setup-package-error", height: 700)

        mode(preflight: "ready")  // what the check finds once the package is there
        model.importPackage(kind: "fmod", from: URL(fileURLWithPath: "\(work)/fmodstudio20220.unitypackage"))
        wait { !model.isImportingPackage }
        settle(model)
        check("ui-package-added", model.packageNotice == "Added fmodstudio20220.unitypackage." && model.canConvert,
              model.packageNotice ?? model.packageError ?? "no notice")
        choose(model, game, "ready")
        check("ui-package-notice-cleared", model.packageNotice == nil, "choosing a game clears the notice")

        // The open panel lets each kind of package be chosen: real files, and a .bundle folder as one item.
        let folder = URL(fileURLWithPath: "\(work)/packages")
        try? FileManager.default.createDirectory(at: folder.appendingPathComponent("fmodstudio.bundle/Contents/MacOS"),
                                                 withIntermediateDirectories: true)
        let names = ["Game.exe", "data.pck", "fmod.unitypackage", "libsteam_api.dylib", "notes.txt"]
        for name in names { try? Data("x".utf8).write(to: folder.appendingPathComponent(name)) }
        func selectable(_ extensions: [String]) -> [String] {
            let allowed = AppModel.contentTypes(for: extensions)
            return (names + ["fmodstudio.bundle"]).filter { name in
                let values = try? folder.appendingPathComponent(name)
                    .resourceValues(forKeys: [.contentTypeKey, .isDirectoryKey, .isPackageKey])
                guard let values, let type = values.contentType else { return false }
                return (values.isDirectory == false || values.isPackage == true) && allowed.contains { type.conforms(to: $0) }
            }
        }
        let (games, packages) = (selectable(["exe", "pck"]), selectable(["unitypackage", "bundle", "dylib"]))
        check("ui-panel-types", games == ["Game.exe", "data.pck"] && packages == ["fmod.unitypackage", "libsteam_api.dylib", "fmodstudio.bundle"],
              "games: \(games.joined(separator: " ")); packages: \(packages.joined(separator: " "))")
    }

    /// A game chosen while the last one is still being checked: the first check is stopped, not just ignored.
    @MainActor static func checkGameChange(_ model: AppModel, _ game: URL) {
        let count = calls("preflight").count
        mode(preflight: "slow")
        model.setGame(game)
        wait { calls("preflight").count > count }
        let first = processes("preflight").last
        choose(model, game, "engine-blocker")
        let stopped = wait { gone(first) }
        let settled = model.preflightState
        RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.3))  // the stopped check must not change the answer
        check("ui-game-change", stopped && model.preflight?.requirements.map(\.id) == ["engine"] && model.preflightState == settled,
              "first check stopped: \(stopped)")
    }

    @MainActor static func checkNoPython(_ model: AppModel, _ game: URL) {
        let message = ConverterError.noPython([.init(path: "/opt/homebrew/bin/python3", version: "3.15.0", problem: "ImportError")]).localizedDescription
        check("ui-no-python-message", message.contains("python.org") && message.contains("/opt/homebrew/bin/python3 (3.15.0)"), message)
    }

    // MARK: - Choosing another game

    /// A new package is followed by a check of the game. Its answer would replace what is said about the saves, so only
    /// one of the two can be changed at a time.
    @MainActor static func checkOneAtATime(_ model: AppModel, _ game: URL) {
        let package = URL(fileURLWithPath: "\(work)/fmodstudio20220.unitypackage")
        let slow = SavesChange.move(to: URL(fileURLWithPath: "\(work)/Slow Saves"))
        choose(model, game, "missing-packages")
        let buttons = { () -> [Bool] in
            let screen = Reading(SetupView(model: model))
            return ["Add FMOD Package…", "Choose Folder…"].flatMap(screen.buttons)
        }
        let free = buttons(), checks = calls("preflight").count

        mode(preflight: "slow")  // a check that began now would still run when the saves are moved
        model.changeSaves(slow)
        let whileMoving = buttons()
        model.importPackage(kind: "fmod", from: package)
        wait { !model.isChangingSaves }
        check("ui-package-while-moving", free == [true, true] && whileMoving == [false, false] && calls("preflight").count == checks
                  && model.saves?.message?.contains("now keeps its saves in") == true,
              "\(free) then \(whileMoving): \(model.saves?.message ?? "nothing said about the saves")")

        mode(preflight: "missing-packages")
        let changes = calls("saves").count
        model.importPackage(kind: "fmod", from: package)
        let whileAdding = buttons()
        model.changeSaves(slow)
        wait { !model.isImportingPackage }
        settle(model)
        check("ui-saves-while-adding", whileAdding == [false, false] && !model.isChangingSaves && calls("saves").count == changes
                  && model.packageNotice != nil && buttons() == [true, true], "\(whileAdding), \(model.packageNotice ?? "no notice")")
        forgetSaves()
    }

    /// Everything on the screen has to belong to one game: no other can be chosen while this one is being converted or
    /// played, or its saves are being changed.
    @MainActor static func checkOtherGame(_ model: AppModel, _ game: URL) {
        let other = game.deletingLastPathComponent().appendingPathComponent("Other Game.exe")
        try? Data("not really a program".utf8).write(to: other)
        var panels = 0, chosen: URL?
        let forbidden = model.pick
        model.pick = { _ in
            panels += 1
            return chosen
        }
        defer { model.pick = forbidden }
        var itemIsOn: (() -> Bool)?  // a menu without a window needs macOS 14.4
        if #available(macOS 14.4, *) {
            let menu = Choices(ChooseGameButton(model: model))  // made once, as the real menu is
            itemIsOn = { menu.enabled == ["Choose Game…"] }
        }
        let slow = { (name: String) in SavesChange.move(to: URL(fileURLWithPath: "\(work)/Slow \(name)")) }

        /// Tries every way to another game while something goes on.
        func refused(_ name: String) {
            RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.1))  // until then the menu shows what was before
            let (screen, before) = (model.screen, panels)
            model.chooseGame()
            let dropped = model.drop([other])
            check("ui-other-game-\(name)", !dropped && model.game == game && model.screen == screen && panels == before
                      && itemIsOn?() != true,
                  "no panel, nothing dropped, the menu item is off: \(model.game?.lastPathComponent ?? "none")")
        }

        choose(model, game, "ready")
        mode(convert: "slow", play: "long")
        model.convert()
        wait { model.progress > 0 }
        refused("converting")
        model.stop()
        wait(8) { model.screen == .setup }
        settle(model)
        model.play()
        wait { model.gameIsRunning }
        refused("playing")
        model.stop()
        wait(8) { model.screen == .setup }
        settle(model)

        let buttons = { () -> [Bool] in  // the game, where the Mac app goes, and the check
            let screen = Reading(SetupView(model: model))
            return screen.buttons("Choose…") + screen.buttons("Check Again")
        }
        let (free, border) = (buttons(), dropBorder(model))
        model.changeSaves(slow("Not Allowed"))
        refused("saves")
        check("ui-other-game-saves-buttons", free == [true, true, true] && buttons() == [false, true, false] && border && !dropBorder(model),
              "Choose… and Check Again are off, and no border invites to drop a game")
        wait { !model.isChangingSaves }
        check("ui-other-game-saves-error", model.savesError?.contains("Permission denied") == true && model.game == game,
              "said where the saves were changed: \(model.savesError ?? "nothing")")

        // On the result screen another game leads to its own setup screen.
        guard let result = convert(model, "boot-tested") else { return check("ui-other-game-result", false, "no result") }
        let again = { Reading(ResultView(model: model, result: result)).buttons("Convert Another Game") }
        model.changeSaves(slow("Saves"))
        refused("result-saves")
        model.startOver()
        check("ui-other-game-start-over", model.screen == .result && again() == [false], "the result stays until the saves are moved")
        wait { !model.isChangingSaves }
        check("ui-other-game-saves-said", model.saves?.message?.contains("now keeps its saves in") == true && again() == [true]
                  && itemIsOn?() != false, model.saves?.message ?? "nothing said")
        model.chooseGame()
        check("ui-other-game-cancelled", panels == 1 && model.screen == .result, "a cancelled panel changes nothing")
        chosen = other
        model.chooseGame()
        check("ui-other-game-result", model.screen == .setup && model.result == nil && model.game == other,
              "\(model.screen) with \(model.game?.lastPathComponent ?? "no game")")
        settle(model)
        check("ui-other-game-dropped", model.drop([game]) && model.game == game && !model.drop([]) && !model.drop([URL(string: "https://example.com")!]),
              "a file is taken, a link isn't")
        settle(model)
        forgetSaves()
        model.recheck()
        settle(model)
    }

    // MARK: - Questions

    @MainActor static func checkQuestions(_ model: AppModel) {
        let app = URL(fileURLWithPath: "/nowhere/Stub.app")
        var result = ConversionResult(outcome: .built, headline: "", message: "", app: app)
        let noSaves = result.openGamePlan
        result.existingSaves = ["~/Library/Application Support/Stub Co/Stub Game"]
        let noTestMode = result.openGamePlan  // saves but no launcher: still ask, without the test-mode choice
        let alert = AppModel.savesAlert(for: result)
        result.app = nil
        check("ui-open-game-plans", noSaves == .openApp && noTestMode == .askAboutSaves(testMode: nil)
                  && keys(alert) == "Play With My Saves [none], Cancel [escape]" && result.openGamePlan == nil
                  && alert.messageText == "“Stub” already has saves on this Mac", "\(alert.messageText): \(keys(alert))")
        mode(convert: "slow")
        let before = calls("convert").count
        model.convert()
        let quit = model.quitAlert()
        check("ui-quit-question-converting", keys(quit) == "Keep Converting [return], Quit [none]", "\(quit.messageText): \(keys(quit))")
        model.stop()  // before the converter has even been started
        let stopped = wait(3) { model.screen == .setup }
        check("ui-cancel-at-once", stopped && model.notice != nil && calls("convert").count == before, model.notice ?? "it runs on")
    }

    // MARK: - Quitting

    /// What macOS is told when the user quits. It asks the same after the window was closed, unless a game or a
    /// conversion runs.
    @MainActor static func checkQuitting(_ model: AppModel, _ game: URL) {
        var replies: [Bool] = [], questions = 0, windows = 0, answer = NSApplication.ModalResponse.alertFirstButtonReturn
        let unexpected = model.ask, quit = { model.quit { replies.append($0) } }
        model.ask = { _ in
            questions += 1
            return answer
        }
        model.showWindow = { windows += 1 }
        defer { (model.ask, model.showWindow) = (unexpected, {}) }
        /// Starts something, quits, and waits for the reply. It has to come once, and only when the thing is over.
        func quitting(_ start: () -> Void) -> Bool {
            (replies, questions, windows) = ([], 0, 0)
            start()
            let waits = quit() == .terminateLater && replies.isEmpty
            wait { !replies.isEmpty }
            RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.2))
            return waits && replies.count == 1 && !model.isBusy && !model.isChangingSaves
        }

        choose(model, game, "ready")
        check("ui-quit-now", quit() == .terminateNow && questions == 0, "nothing runs, so nothing is asked")
        mode(convert: "slow", play: "long")
        let stayed = quitting {
            model.convert()
            wait { model.progress > 0 }
            check("ui-quit-kept", quit() == .terminateCancel && questions == 1 && !model.isStopping, "Keep Converting")
            answer = .alertSecondButtonReturn
        }
        check("ui-quit-converting", stayed && replies == [true] && questions == 2 && gone(processes("convert").last), "asked, and then it is stopped")
        settle(model)
        var sleeper: pid_t?
        let closed = quitting {
            model.play()
            wait { model.gameIsRunning }
            sleeper = pid(in: "game.pid")
        }
        check("ui-quit-closes-the-game", closed && replies == [true] && questions == 1 && gone(sleeper), "the app waits until the game is closed")
        settle(model)

        // A change of the saves can't be broken off. How it ended has to be seen when it didn't work.
        let move = { (name: String) in { model.changeSaves(.move(to: URL(fileURLWithPath: "\(work)/Slow \(name)"))) } }
        let moved = quitting(move("Saves"))
        check("ui-quit-saves", moved && replies == [true] && questions + windows == 0 && model.saves?.custom == true,
              "waited for, without a question: \(model.saves?.message ?? "nothing said")")
        let refused = quitting(move("Not Allowed"))
        check("ui-quit-saves-failed", refused && replies == [false] && questions == 0 && windows == 1
                  && model.savesError?.contains("Permission denied") == true, "the app stays and shows why: \(model.savesError ?? "nothing said")")
        check("ui-quit-after-that", quit() == .terminateNow && replies == [false], "and can be quit then")
        forgetSaves()
        choose(model, game, "ready")
    }

    /// AppKit quits, with the app's own delegate, while the saves are being changed. It waits for the answer in a run
    /// loop mode of its own. If the change didn't go on in there, the app would hang, and no other test would notice.
    @MainActor static func quitForReal(_ game: URL) -> Never {
        let app = NSApplication.shared, delegate = AppDelegate(), model = quiet(delegate.model)
        app.delegate = delegate
        choose(model, game, "ready")
        model.changeSaves(.move(to: URL(fileURLWithPath: "\(work)/Slow Saves")))
        let whenClosed = delegate.applicationShouldTerminateAfterLastWindowClosed(app)
        NotificationCenter.default.addObserver(forName: NSApplication.willTerminateNotification, object: nil, queue: nil) { _ in
            MainActor.assumeIsolated {
                check("quit-waits-for-the-saves", whenClosed && !model.isChangingSaves && model.saves?.custom == true,
                      model.saves?.message ?? "the app was gone before the change was over")
                exit(failures == 0 ? 0 : 1)
            }
        }
        Thread.detachNewThread {
            Thread.sleep(forTimeInterval: 20)
            check("quit-waits-for-the-saves", false, "the app hangs")
            exit(1)
        }
        // Outside of the main queue, as a key or a click does it. In a block of that queue AppKit would wait for ever.
        RunLoop.main.perform { MainActor.assumeIsolated { app.terminate(nil) } }
        app.run()
        exit(1)
    }

    // MARK: - The language

    /// The menu, what it stores, and what it says. The window is English here. Whether macOS uses what is stored can only be
    /// seen when the app is really opened again, which these tests don't do.
    @MainActor static func checkLanguage(_ game: URL) {
        guard #available(macOS 14.4, *) else { return print("SKIP ui-language (a menu without a window needs macOS 14.4)") }
        let model = newModel("language"), languages = Choices(LanguageMenu(model: model))
        let file = "\(work)/settings-language"
        let stored = { NSDictionary(contentsOfFile: "\(file).plist")?["AppleLanguages"] as? [String] }
        let chosen = { languages.chosen }
        var questions: [NSAlert] = [], restarts = 0, answer = NSApplication.ModalResponse.alertFirstButtonReturn
        model.ask = { questions.append($0); return answer }
        model.restart = { restarts += 1 }
        /// Clicks an item, and returns the question that follows.
        func pick(_ title: String) -> NSAlert? {
            questions = []
            languages.click(title)
            return questions.first
        }

        check("ui-language-menu", languages.name == "Language" && languages.titles == ["System Default", "English", "简体中文"]
                  && chosen() == ["System Default"] && model.language == nil && stored() == nil,
              "\(languages.titles.joined(separator: ", ")); chosen: \(chosen().joined()), although macOS has \(Locale.preferredLanguages)")

        let question = pick("简体中文")
        check("ui-language-chosen", chosen() == ["简体中文"] && wait { stored() == ["zh-Hans"] } && newModel("language").language == .chinese,
              "AppleLanguages is \(stored() ?? []), also for the next start")
        check("ui-language-question", question?.messageText == "重新打开 Game Transfer 后，语言才会改变"
                  && question.map(keys) == "立即重新打开 [return], 稍后 [escape]" && restarts == 1,
              "\(question?.messageText ?? "nothing asked"): \(question.map(keys) ?? "")")
        if let question { render(question, "5-question-language") }
        answer = .alertSecondButtonReturn
        check("ui-language-later", pick("简体中文") != nil && restarts == 1 && stored() == ["zh-Hans"], "the language stays chosen, nothing is restarted")
        answer = .alertFirstButtonReturn

        check("ui-language-same", pick("English") == nil && chosen() == ["English"] && wait { stored() == ["en"] } && restarts == 1,
              "the window is English already, so nothing is asked")
        _ = pick("System Default")
        check("ui-language-system", chosen() == ["System Default"] && wait { stored() == nil } && newModel("language").language == nil,
              "the entry is gone, so macOS decides again")

        let settings = UserDefaults(suiteName: file)
        let found = [["zh-Hans-US"], ["en-GB"]].map { list -> Language? in  // System Settings adds the region
            settings?.set(list, forKey: "AppleLanguages")
            return newModel("language").language
        }
        settings?.removeObject(forKey: "AppleLanguages")
        check("ui-language-system-settings", found == [.chinese, .english], "a language chosen in System Settings is shown in the menu")

        // A restart would break these off, so it isn't offered.
        mode(preflight: "ready", play: "long")
        model.setGame(game)
        settle(model)
        model.changeSaves(.useDefault)
        let whileMoving = model.isChangingSaves && !model.canRestart
        wait { !model.isChangingSaves }
        let before = restarts, free = model.canRestart
        model.play()
        wait { model.gameIsRunning }
        let quiet = pick("简体中文")
        check("ui-language-while-playing", quiet.map(keys) == "好 [return]" && restarts == before && model.gameIsRunning && free && whileMoving,
              "\(quiet?.messageText ?? "nothing said"): \(quiet.map(keys) ?? ""); the game goes on")
        model.stop()
        wait(8) { model.screen == .setup }
        settle(model)
    }

    // MARK: - The real converter

    /// `game` is a made-up RPG Maker MV game, `app` a made-up converted app of it (run_tests.sh makes both). Nothing is
    /// converted, downloaded or started; the save folder is really moved, in the test's own home folder.
    @MainActor static func checkRealConverter(_ model: AppModel, _ game: URL, app: URL) {
        model.setGame(game)
        settle(model)
        let normal = "\(NSHomeDirectory())/Library/Application Support/Game Transfer/Saves/Made-Up Quest"
        check("real-preflight", model.title == "Made-Up Quest" && model.preflight?.game.engine == "RPG Maker MV 1.6.1"
                  && model.canConvert && model.preflight?.requirements.isEmpty == false,
              "\(model.title) · \(model.preflight?.game.engine ?? "\(model.preflightState)"), Play Now: \(model.offersPlay)")
        check("real-saves", model.saves?.location == normal && model.saves?.custom == false && model.saves?.files == 0
                  && model.saves?.problem == nil && model.saves?.reachable == true, "\(model.saves.map { "\($0)" } ?? "none")")

        let save = URL(fileURLWithPath: "\(normal)/file1.rpgsave"), chosen = URL(fileURLWithPath: "\(work)/My Saves")
        try? FileManager.default.createDirectory(at: save.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? FileManager.default.createDirectory(at: chosen, withIntermediateDirectories: true)
        try? Data("saved".utf8).write(to: save)
        let moved = chosen.appendingPathComponent("Made-Up Quest/file1.rpgsave")
        let change = { (change: SavesChange) in
            model.changeSaves(change)
            wait { !model.isChangingSaves }
        }
        let said = { model.savesError ?? model.saves?.message ?? "nothing" }
        change(.move(to: chosen))
        let link = (try? FileManager.default.destinationOfSymbolicLink(atPath: save.deletingLastPathComponent().path)) ?? "no link"
        check("real-saves-move", model.saves?.custom == true && model.saves?.location == moved.deletingLastPathComponent().path
                  && model.saves?.files == 1 && exists(moved) && exists(save) && link == moved.deletingLastPathComponent().path, said())
        model.recheck()
        settle(model)
        check("real-saves-stay", model.saves?.custom == true && model.saves?.files == 1,
              "the next check of the game knows the place: \(model.saves?.location ?? "none")")
        change(.move(to: app))
        check("real-saves-refused", model.savesError != nil && model.saves?.custom == true, said())
        let backup = URL(fileURLWithPath: "\(work)/Backup")
        try? FileManager.default.createDirectory(at: backup, withIntermediateDirectories: true)
        try? Data("another".utf8).write(to: backup.appendingPathComponent("file1.rpgsave"))
        change(.use(backup))
        let others = model.saves?.otherSaves
        check("real-saves-import", (try? String(contentsOf: save, encoding: .utf8)) == "another" && others != nil, said())
        change(.use((others ?? "/nowhere").fileURL))
        check("real-saves-import-undone", (try? String(contentsOf: save, encoding: .utf8)) == "saved", said())
        change(.useDefault)
        check("real-saves-back", model.saves?.location == normal && model.saves?.custom == false && model.saves?.files == 1 && exists(save),
              said())
        change(.move(to: chosen))

        // A folder that may not be read isn't one that the game will make. Finder may be allowed to open it.
        chmod(chosen.path, 0)
        model.recheck()
        settle(model)
        let shown = opened(model, model.openSavesFolder)
        check("real-saves-not-allowed", model.saves?.problem != nil && model.saves?.reachable == true && model.savesMessage == nil
                  && shown == [moved.deletingLastPathComponent().path], model.savesMessage ?? model.saves?.problem ?? "no problem")
        chmod(chosen.path, 0o755)
        model.recheck()
        settle(model)

        // The folder goes away while the window shows it.
        try? FileManager.default.moveItem(at: chosen, to: URL(fileURLWithPath: "\(work)/Unplugged"))
        let nothing = opened(model, model.openSavesFolder)
        wait { !model.isChangingSaves }
        check("real-saves-gone-meanwhile", nothing.isEmpty && model.saves?.reachable == false && model.saves?.problem != nil
                  && model.savesMessage == nil && model.saves?.message == nil, model.savesMessage ?? model.saves?.problem ?? "no problem")
        model.recheck()
        settle(model)
        check("real-saves-unreachable", model.saves?.problem != nil && model.saves?.reachable == false, model.saves?.problem ?? "no problem")
        try? FileManager.default.moveItem(at: URL(fileURLWithPath: "\(work)/Unplugged"), to: chosen)
        change(.useDefault)

        // Two buttons for a package that the user has to get: the web page, and adding the file. The converter names
        // the second.
        choose(model, URL(fileURLWithPath: "\(work)/Needs Pictures"), "")
        let needs = Reading(SetupView(model: model))
        let names = Converter.language == "zh-Hans" ? ["下载…", "使用已下载的安装包…"] : ["Download…", "Use Downloaded Package…"]
        check("real-package-buttons", names.map(needs.buttons) == [[true], [true]], needs.texts.joined(separator: " | "))

        model.setGame(chosen)  // a folder without a game
        settle(model)
        var message = ""
        if case .failed(let text) = model.preflightState { message = text }
        let isChinese = message.unicodeScalars.contains { (0x4E00...0x9FFF).contains($0.value) }
        check("real-language", !message.isEmpty && isChinese == (Converter.language == "zh-Hans"), "\(Converter.language): \(message)")
    }

    // MARK: - Pictures in another language

    @MainActor static func tour(_ model: AppModel, _ game: URL) {
        render(SetupView(model: model), "1-welcome")
        choose(model, game, "ready")
        render(SetupView(model: model), "2-setup-ready", height: 620)
        for choice in [TestStart.window, .off] {
            model.testStart = choice
            render(SetupView(model: model), "2-setup-test-\(choice)", height: 620)
        }
        model.testStart = .auto
        choose(model, game, "experimental")
        model.changeSaves(.move(to: URL(fileURLWithPath: "\(work)/Has Saves")))
        wait { !model.isChangingSaves }
        render(SetupView(model: model), "2-setup-experimental", width: 560, height: 760)
        forgetSaves()
        choose(model, game, "missing-runtime")
        render(SetupView(model: model), "2-setup-missing-runtime", height: 780)
        choose(model, game, "missing-packages")
        render(SetupView(model: model), "2-setup-missing", height: 1300)
        choose(model, game, "long-names")
        render(SetupView(model: model), "2-setup-long-names", width: 560, height: 760)
        for mode in ["few-hints", "hints"] {
            choose(model, game, mode)
            render(SetupView(model: model), "2-setup-\(mode)", height: 760)
        }
        choose(model, game, "invalid")
        render(SetupView(model: model), "2-setup-no-game")
        choose(model, game, "ready")
        mode(play: "long")
        model.play()
        wait { model.gameIsRunning }
        render(PlayingView(model: model), "3-playing")
        render(model.quitAlert(), "5-question-quit-playing")
        model.stop()
        wait(8) { model.screen == .setup }
        settle(model)
        render(SetupView(model: model), "3-setup-after-play", height: 660)
        model.ask = { alert in  // in the chosen language, whatever the window speaks
            render(alert, "5-question-language")
            return .alertSecondButtonReturn
        }
        model.chooseLanguage(.english)
        RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.1))
        model.chooseLanguage(nil)
        for mode in ["boot-tested", "check-failed", "existing-saves", "crash"] {
            guard let result = convert(model, mode, snapshot: mode == "boot-tested") else { continue }
            render(ResultView(model: model, result: result), "4-result-\(mode)", height: 820)
            if mode == "existing-saves" {
                render(AppModel.savesAlert(for: result), "5-question-saves")
                model.ask = { alert in
                    render(alert, "5-message-moved")
                    return .abort
                }
                whileMoved(result.app, model.showInFinder)
            }
            goBack(model, game)
        }
    }

    // MARK: - Helpers

    /// What the stub does from now on.
    static func mode(preflight: String? = nil, convert: String? = nil, play: String? = nil) {
        if let preflight { setenv("GAMETRANSFER_PREFLIGHT_STUB", preflight, 1) }
        if let convert { setenv("GAMETRANSFER_STUB", convert, 1) }
        if let play { setenv("GAMETRANSFER_RUN_STUB", play, 1) }
    }

    /// Chooses the game again, with the stub's check in this mode.
    @discardableResult
    @MainActor static func choose(_ model: AppModel, _ game: URL, _ mode: String) -> PreflightResult? {
        Self.mode(preflight: mode)
        model.setGame(game)
        return settle(model)
    }

    /// Waits for the check of the chosen game; returns its result (nil when it failed).
    @discardableResult
    @MainActor static func settle(_ model: AppModel) -> PreflightResult? {
        wait { model.preflightState != .checking }
        return model.preflight
    }

    /// Runs the main loop until `done` or some seconds have passed.
    @discardableResult
    @MainActor static func wait(_ seconds: Double = 10, _ done: () -> Bool) -> Bool {
        let deadline = Date(timeIntervalSinceNow: seconds)
        while !done() && Date() < deadline { RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.02)) }
        return done()
    }

    /// One conversion through the window's model; returns its result (nil for cancelled or no result).
    @MainActor static func convert(_ model: AppModel, _ mode: String, snapshot: Bool = false) -> ConversionResult? {
        Self.mode(convert: mode)
        model.setOutputFolder(URL(fileURLWithPath: "\(work)/out-\(mode)"))
        model.convert()
        if snapshot {
            wait { model.progress >= 0.8 && model.log.count > 4 }
            render(ConvertingView(model: model), "3-converting")
        }
        wait(30) { model.screen != .converting }
        return model.result
    }

    /// From the result screen back to the setup screen, with the game chosen again.
    @MainActor static func goBack(_ model: AppModel, _ game: URL? = nil) {
        let game = game ?? model.game
        model.startOver()
        if model.game == nil { model.setGame(game) }
        settle(model)
    }

    /// The paths that `body` would open, or show in Finder.
    @MainActor static func opened(_ model: AppModel, _ body: () -> Void) -> [String] {
        let forbidden = (model.open, model.showFile)
        var paths: [String] = []
        model.open = { paths.append($0.path) }
        model.showFile = { paths.append("in Finder: \($0.path)") }
        body()
        (model.open, model.showFile) = forbidden
        return paths
    }

    /// The arguments of every call of one of the stub's commands so far.
    static func calls(_ module: String) -> [[String]] { notes(module).map { $0["argv"] as? [String] ?? [] } }
    static func processes(_ module: String) -> [pid_t] { notes(module).compactMap { ($0["pid"] as? Int).map(pid_t.init) } }

    private static func notes(_ module: String) -> [[String: Any]] {
        ((try? String(contentsOfFile: "\(stub)/calls.jsonl", encoding: .utf8)) ?? "").split(separator: "\n")
            .compactMap { (try? JSONSerialization.jsonObject(with: Data($0.utf8))) as? [String: Any] }
            .filter { $0["module"] as? String == module }
    }

    static func exists(_ url: URL) -> Bool { FileManager.default.fileExists(atPath: url.path) }
    static func forgetSaves() { try? FileManager.default.removeItem(atPath: "\(stub)/saves.json") }

    static func pid(in file: String) -> pid_t? {
        (try? String(contentsOfFile: "\(stub)/\(file)", encoding: .utf8)).flatMap { pid_t($0) }
    }

    /// The process has ended. nil isn't gone: it was never seen.
    static func gone(_ pid: pid_t?) -> Bool { pid.map { kill($0, 0) != 0 } ?? false }

    /// "Title [key], …" for an alert's buttons, e.g. "Cancel [escape]".
    @MainActor static func keys(_ alert: NSAlert) -> String {
        let names = ["\r": "return", "\u{1b}": "escape", "": "none"]
        return alert.buttons.map { "\($0.title) [\(names[$0.keyEquivalent] ?? $0.keyEquivalent)]" }.joined(separator: ", ")
    }

    static func check(_ name: String, _ ok: Bool, _ detail: String) {
        print("\(ok ? "PASS" : "FAIL") \(name) (\(detail))")
        if !ok { failures += 1 }
    }

    @MainActor static func render<V: View>(_ view: V, _ name: String, dark: Bool = false, width: CGFloat = 640, height: CGFloat = 500) {
        save(host(view, dark: dark, width: width, height: height), name)
    }

    @MainActor static func host<V: View>(_ view: V, dark: Bool = false, width: CGFloat = 640, height: CGFloat = 500) -> NSView {
        // A window would paint this background; offscreen it must be added, or dark mode renders on white.
        let host = NSHostingView(rootView: view.frame(width: width, height: height)
            .background(Color(nsColor: .windowBackgroundColor)))
        host.frame = NSRect(x: 0, y: 0, width: width, height: height)
        host.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
        host.layoutSubtreeIfNeeded()
        return host
    }

    /// Whether the window invites to drop what is dragged over it: with a coloured border, 4 to 7 points from its edge.
    @MainActor static func dropBorder(_ model: AppModel) -> Bool {
        let colors = [true, false].map { dragging -> NSColor? in
            model.isDropTarget = dragging
            let picture = bitmap(host(SetupView(model: model)))
            return picture?.colorAt(x: picture!.pixelsWide * 55 / 6400, y: picture!.pixelsHigh / 2)
        }
        return colors[0] != colors[1]
    }

    /// An alert's panel, laid out as runModal would show it.
    @MainActor static func render(_ alert: NSAlert, _ name: String) {
        alert.layout()
        guard let view = alert.window.contentView else { return }
        view.appearance = NSAppearance(named: .aqua)
        save(view, name)
    }

    @MainActor static func save(_ view: NSView, _ name: String) {
        try? bitmap(view)?.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: "\(pictures)/\(name).png"))
    }

    @MainActor static func bitmap(_ view: NSView) -> NSBitmapImageRep? {
        guard let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return nil }
        NSGraphicsContext.saveGraphicsState()  // an alert's own background is drawn by the window server
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        NSColor(white: 0.93, alpha: 1).setFill()
        view.bounds.fill()
        NSGraphicsContext.restoreGraphicsState()
        view.cacheDisplay(in: view.bounds, to: rep)
        return rep
    }
}

/// A view the way VoiceOver reads it: to see what is on it, and to press its buttons, without a window.
@MainActor struct Reading {
    private let host: NSView

    init<V: View>(_ view: V) {
        // VoiceOver switches this on in the app that it reads. Until then SwiftUI has nothing to read.
        NSApplication.shared.setValue(true, forKey: "accessibilityEnhancedUserInterface")
        host = NSHostingView(rootView: view.frame(width: 640, height: 1500))
        host.frame = NSRect(x: 0, y: 0, width: 640, height: 1500)
        host.layoutSubtreeIfNeeded()
    }

    /// All texts, from top to bottom. A symbol is there with what is said for it.
    var texts: [String] { parts.compactMap(Self.text) }

    /// The buttons with this name: whether each can be pressed.
    func buttons(_ name: String) -> [Bool] { parts(name).map { Self.get("accessibilityEnabled", $0) as? Bool ?? false } }

    func press(_ name: String) {
        _ = parts(name).first?.perform(NSSelectorFromString("accessibilityPerformPress"))
        RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.1))  // until then it shows what was before
    }

    private func parts(_ button: String) -> [NSObject] {
        parts.filter { Self.get("accessibilityRole", $0) as? String == "AXButton" && Self.text($0) == button }
    }

    private var parts: [NSObject] {
        func below(_ part: NSObject) -> [NSObject] {
            (Self.get("accessibilityChildren", part) as? [NSObject] ?? []).flatMap { [$0] + below($0) }
        }
        return below(host)
    }

    private static func text(_ part: NSObject) -> String? {
        ["accessibilityLabel", "accessibilityValue", "accessibilityTitle"].lazy.compactMap { get($0, part) as? String }.first { !$0.isEmpty }
    }

    private static func get(_ key: String, _ part: NSObject) -> Any? {
        let getters = [key, "is" + key.prefix(1).uppercased() + key.dropFirst()]
        return getters.contains { part.responds(to: NSSelectorFromString($0)) } ? part.value(forKey: key) : nil
    }
}

/// A Picker, or some buttons, the way macOS puts them into a menu: to read and to click the items without a window.
@available(macOS 14.4, *)
@MainActor struct Choices<Content: View> {
    private let menu: NSHostingMenu<Content>

    init(_ content: Content) { menu = NSHostingMenu(rootView: content) }

    var name: String? { menu.items.first?.title }
    var titles: [String] { items.map(\.title) }
    var enabled: [String] { items.filter(\.isEnabled).map(\.title) }
    var chosen: [String] { items.filter { $0.state == .on }.map(\.title) }

    func click(_ title: String) {  // performActionForItem does nothing unless an app is running
        guard let item = items.first(where: { $0.title == title }), let action = item.action else { return }
        _ = item.target?.perform(action, with: item)
        RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.1))  // until then the menu shows the last choice
    }

    private var items: [NSMenuItem] {
        menu.update()
        return (menu.items.first?.submenu ?? menu).items.filter { !$0.isSeparatorItem }
    }
}
