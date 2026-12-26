// Parts of this file come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
// (engines/unity/LICENSE).
import AppKit
import SwiftUI
import UniformTypeIdentifiers

/// Drives the window's AppModel through real runs of the stub converter, checks what the window would show and do, and
/// renders the screens as pictures. No window is opened and no window server is needed. Built by run_tests.sh from the
/// app's sources (minus its entry point) into a small app bundle, so that it finds the app's translations.
///   UISnapshots <game.exe> <work folder> <picture folder>              every check, pictures in English
///   UISnapshots --pictures <game.exe> <work folder> <picture folder>   only pictures, in the language it is started with
///   UISnapshots --real <game.exe> <work folder> <converted app>        a few checks with the real converter: does the
///                                                                      window understand its answers?
/// $GAMETRANSFER_STUB_DIR has to be a folder for the stub's notes. Exit code 0 when every check passed.
@main
enum UISnapshots {
    static var pictures = ""
    static var work = ""
    static var stub = ""
    static var failures = 0

    @MainActor static func main() {
        var args = Array(CommandLine.arguments.dropFirst())
        let mode = ["--pictures", "--real"].contains(args[0]) ? args.removeFirst() : ""
        let game = URL(fileURLWithPath: args[0])
        (work, pictures, stub) = (args[1], args[2], ProcessInfo.processInfo.environment["GAMETRANSFER_STUB_DIR"] ?? "")
        let model = AppModel(defaults: settings("main"))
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
            checkQuestions(model)
        }
        exit(failures == 0 ? 0 : 1)
    }

    /// An empty settings file of its own; the user's settings are never touched.
    static func settings(_ name: String) -> UserDefaults { UserDefaults(suiteName: "\(work)/settings-\(name)")! }

    // MARK: - Choosing a game

    @MainActor static func checkChoosing(_ model: AppModel, _ game: URL) {
        check("ui-start", model.preflightState == .idle && !model.canConvert && !model.offersPlay && model.bootTest,
              "no game chosen: nothing to check, convert or play; the test start is on")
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

        let again = AppModel(defaults: settings("main"))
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

        model.bootTest = false
        let skipped = convert(model, "boot-tested")
        check("ui-no-test-start", calls("convert").last?.contains("--no-boot-test") == true && skipped?.evidence == "built"
                  && skipped?.checks.first?.state == .skipped, skipped?.checks.first?.message ?? "no check")
        check("ui-no-test-start-remembered", !AppModel(defaults: settings("main")).bootTest, "a new window starts with it off")
        model.bootTest = true
        goBack(model)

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
    }

    @MainActor static func checkResult(_ mode: String, _ model: AppModel, _ result: ConversionResult) {
        let states = result.checks.map { "\($0.name)=\($0.state.rawValue)" }.joined(separator: " ")
        let icon = ResultView.icon(for: result).symbol
        let detail = "checks [\(states)] evidence=\(result.evidence ?? "nil") attention=\(result.attention) icon=\(icon)"
        let tested = "checkmark.circle.fill", untested = "checkmark.circle", warning = "exclamationmark.triangle.fill"
        switch mode {
        case "built":
            let argv = calls("convert").last ?? []
            check("ui-plain-conversion", result.checks.isEmpty && icon == untested && result.openGamePlan == .openApp
                      && result.saves == nil && argv.first == model.game?.path && !argv.contains { $0.hasPrefix("--") && $0 != "--progress-json" },
                  argv.joined(separator: " "))
            check("ui-said-once", result.whatToKnow == ["The Steam overlay", "Windows-only plug-in not included: steam_api64.dll."]
                      && result.whatWasDone.count == 3 && result.nextSteps == ["Open the app and play."],
                  result.whatToKnow.joined(separator: " | "))
        case "no-summary":  // an empty headline and no lists: the app has words of its own
            check("ui-no-summary", result.headline == "The Mac app was made" && result.whatWasDone.isEmpty && result.whatToKnow.count == 2, detail)
        case "boot-tested":
            check("ui-checks-passed", states == "boot=passed picture=passed" && result.evidence == "boot-tested"
                      && !result.attention && icon == tested && result.testMode != nil && result.saves?.files == 3
                      && result.openGamePlan == .openApp, detail)
            check("ui-saves-place-once", result.nextSteps == ["Open the app and play."],
                  "the place of the saves has its own line, which stays right when they are moved: \(result.nextSteps)")
        case "check-failed":
            check("ui-check-failed", states == "boot=failed" && result.evidence == "built" && result.attention && icon == warning
                      && !result.whatToKnow.contains(result.checks[0].message), "\(detail); the reason stands with the check only")
        case "existing-saves":
            check("ui-checks-unavailable", states == "boot=unavailable" && !result.attention && icon == untested, detail)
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
        let marker = command.deletingLastPathComponent().appendingPathComponent("logs/stub-launch.log")
        model.playInTestMode()
        wait { FileManager.default.fileExists(atPath: marker.path) }
        let wrote = (try? String(contentsOf: marker, encoding: .utf8)) ?? ""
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

        mode(play: "slow")
        model.play()
        wait { model.progress > 0 }
        model.stop()
        wait(8) { model.screen == .setup }
        check("ui-play-cancelled", model.notice == "Stopped before the game started.", model.notice ?? "no notice")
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

        // Quitting: the game is closed first, then the app may go.
        mode(play: "long")
        model.play()
        wait { model.gameIsRunning }
        var mayQuit = false
        let last = pid(in: "game.pid")
        model.stop { mayQuit = true }
        let waited = !mayQuit
        wait(8) { mayQuit }
        check("ui-quit-closes-the-game", waited && mayQuit && gone(last), "the app waits until the game is closed")
        settle(model)
    }

    // MARK: - Saves

    @MainActor static func checkSaves(_ model: AppModel, _ game: URL) {
        let place = { model.savesPlace }
        let folder = { (name: String) -> URL in
            let url = URL(fileURLWithPath: "\(work)/\(name)")
            try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
            return url
        }
        forgetSaves()
        mode(preflight: "ready", convert: "boot-tested", play: "played")
        model.setGame(game)
        settle(model)
        check("ui-saves-normal", place()?.kind == .normal && place()?.files == 3, place()?.path ?? "none")

        model.planSaves(in: folder("My Saves"))
        check("ui-saves-planned", place()?.kind == .planned && place()?.path == "\(work)/My Saves/Stub Game" && calls("saves").isEmpty,
              "shown with the game's own folder, nothing is moved yet: \(place()?.path ?? "none")")
        render(SetupView(model: model), "2-setup-saves-planned", height: 640)
        let reopened = AppModel(defaults: settings("main"))
        settle(reopened)
        check("ui-saves-remembered", reopened.savesPlace == place(), "a new window still has the folder for this game")
        reopened.setGame(game.deletingLastPathComponent())
        settle(reopened)
        check("ui-saves-same-game", reopened.savesPlace == place(), "the game's folder means the same game as its .exe")
        model.useNormalSaves()
        check("ui-saves-plan-dropped", place()?.kind == .normal && calls("saves").isEmpty, "a plan is just forgotten")

        model.planSaves(in: folder("My Saves"))
        model.play()
        wait { model.screen == .setup }
        settle(model)
        check("ui-saves-play", calls("run").last == [game.path, "--saves", "\(work)/My Saves", "--progress-json"] && place()?.kind == .chosen,
              "\(calls("run").last?.joined(separator: " ") ?? "no call"), then \(place().map { "\($0.kind)" } ?? "none")")
        render(SetupView(model: model), "2-setup-saves-chosen", height: 640)

        var result = convert(model, "boot-tested")
        check("ui-saves-used-once", calls("convert").last?.contains("--saves") == false && result?.saves?.custom == true,
              "after that the converter knows the place by itself")
        model.changeSaves(of: result!.app!, .move(to: folder("Has Saves")))
        let busy = model.isChangingSaves
        wait { !model.isChangingSaves }
        check("ui-saves-move", busy && calls("saves").last == [result!.app!.path, "--move-to", "\(work)/Has Saves", "--json"]
                  && model.result?.saves?.location == "\(work)/Has Saves/Stub Game" && model.savesMessage?.contains("kept in") == true,
              model.savesMessage ?? model.savesError ?? "nothing")
        render(ResultView(model: model, result: model.result!), "4-result-saves-moved", height: 820)
        render(ResultView(model: model, result: model.result!), "4-result-saves-moved-narrow", width: 560, height: 820)
        model.changeSaves(of: result!.app!, .move(to: folder("Not Allowed")))
        wait { !model.isChangingSaves }
        check("ui-saves-refused", model.savesError?.contains("Permission denied") == true && model.result?.saves?.location == "\(work)/Has Saves/Stub Game",
              model.savesError ?? "no error")
        render(ResultView(model: model, result: model.result!), "4-result-saves-refused", height: 820)
        model.bringSavesBack()
        wait { !model.isChangingSaves }
        check("ui-saves-back", calls("saves").last?.contains("--default") == true && model.result?.saves?.custom == false && model.savesError == nil,
              model.savesMessage ?? "nothing")

        // A folder used by a conversion is not a plan any more: a later move must not be undone by the next conversion.
        goBack(model, game)
        model.planSaves(in: folder("My Saves"))
        result = convert(model, "boot-tested")
        let passed = calls("convert").last?.contains("\(work)/My Saves") == true
        model.changeSaves(of: result!.app!, .move(to: folder("Later")))
        wait { !model.isChangingSaves }
        goBack(model, game)
        let kept = place()?.path == "\(work)/Later/Stub Game"
        _ = convert(model, "boot-tested")
        check("ui-saves-later-move-stays", passed && kept && calls("convert").last?.contains("--saves") == false, "still in \(place()?.path ?? "?")")

        goBack(model, game)
        model.useNormalSaves()
        wait { !model.isChangingSaves }
        check("ui-saves-setup-default", calls("saves").last == [game.path, "--default", "--json"] && place()?.kind == .normal
                  && model.savesMessage != nil, model.savesMessage ?? "nothing")
        render(SetupView(model: model), "2-setup-saves-back", height: 660)

        let locked = folder("Locked")
        chmod(locked.path, 0o500)
        model.planSaves(in: locked)
        check("ui-saves-read-only", place()?.kind == .normal && model.savesError?.contains("Locked") == true, model.savesError ?? "no error")
        chmod(locked.path, 0o700)

        model.planSaves(in: folder("Not Connected"))
        model.play()
        wait { model.screen == .setup }
        settle(model)
        check("ui-saves-unreachable", place()?.kind == .chosen && place()?.reachable == false, "a folder on a disk that is gone")
        render(SetupView(model: model), "2-setup-saves-unreachable", height: 660)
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
                  && model.savesPlace != nil, "it can be converted once that is there: \(runtime?.checklist.first?.summary ?? "no result")")
        render(SetupView(model: model), "2-setup-missing-runtime", height: 780)

        choose(model, game, "recognized")
        check("ui-recognized", !model.mayBeConverted && !model.canConvert && !model.offersPlay && model.savesPlace == nil
                  && model.preflight?.checklist.map(\.summary) == ["This is a game made with GameMaker. Game Transfer can't convert those yet."],
              model.preflight?.checklist.first?.summary ?? "no message")
        render(SetupView(model: model), "2-setup-recognized")

        choose(model, game, "unity")
        check("ui-unity", model.canConvert && !model.offersPlay && model.preflight?.game.engine == "Unity 2022.3.38f1 · Mono"
                  && model.preflight?.optionalHelpers.count == 1, "no Play Now: \(model.preflight?.game.engine ?? "?")")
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

        checkPackages(model, game)
        checkGameChange(model, game)
        checkNoPython(model, game)
        choose(model, game, "ready")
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
        model.convert()
        let quit = model.quitAlert()
        check("ui-quit-question-converting", keys(quit) == "Keep Converting [return], Quit [none]", "\(quit.messageText): \(keys(quit))")
        model.stop()
        wait(8) { model.screen == .setup }
    }

    // MARK: - The real converter

    /// `game` is a made-up RPG Maker MV game, `app` a made-up converted app of it (run_tests.sh makes both). Nothing is
    /// converted, downloaded or started; the save folder is really moved, in the test's own home folder.
    @MainActor static func checkRealConverter(_ model: AppModel, _ game: URL, app: URL) {
        model.setGame(game)
        settle(model)
        let place = { model.savesPlace }
        let normal = "\(NSHomeDirectory())/Library/Application Support/Game Transfer/Saves/Made-Up Quest"
        check("real-preflight", model.title == "Made-Up Quest" && model.preflight?.game.engine == "RPG Maker MV 1.6.1"
                  && model.canConvert && model.preflight?.requirements.isEmpty == false,
              "\(model.title) · \(model.preflight?.game.engine ?? "\(model.preflightState)"), Play Now: \(model.offersPlay)")
        check("real-saves", place() == SavesPlace(kind: .normal, path: normal, files: 0, reachable: true), "\(place().map { "\($0)" } ?? "none")")

        let save = URL(fileURLWithPath: "\(normal)/file1.rpgsave"), chosen = URL(fileURLWithPath: "\(work)/My Saves")
        try? FileManager.default.createDirectory(at: save.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? FileManager.default.createDirectory(at: chosen, withIntermediateDirectories: true)
        try? Data("saved".utf8).write(to: save)
        let moved = chosen.appendingPathComponent("Made-Up Quest/file1.rpgsave")
        model.changeSaves(of: app, .move(to: chosen))
        wait { !model.isChangingSaves }
        let link = (try? FileManager.default.destinationOfSymbolicLink(atPath: save.deletingLastPathComponent().path)) ?? "no link"
        check("real-saves-move", place()?.kind == .chosen && place()?.path == moved.deletingLastPathComponent().path && place()?.files == 1
                  && exists(moved) && exists(save) && link == moved.deletingLastPathComponent().path,
              model.savesMessage ?? model.savesError ?? "nothing said")
        model.recheck()
        settle(model)
        check("real-saves-stay", place()?.kind == .chosen && place()?.files == 1, "the next check of the game knows the place: \(place()?.path ?? "none")")
        model.changeSaves(of: app, .move(to: app))
        wait { !model.isChangingSaves }
        check("real-saves-refused", model.savesError != nil && place()?.kind == .chosen, model.savesError ?? "no error")
        model.useNormalSaves()
        wait { !model.isChangingSaves }
        check("real-saves-back", place() == SavesPlace(kind: .normal, path: normal, files: 1, reachable: true) && exists(save),
              model.savesMessage ?? model.savesError ?? "nothing said")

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
        choose(model, game, "experimental")
        model.planSaves(in: URL(fileURLWithPath: work))
        render(SetupView(model: model), "2-setup-experimental", width: 560, height: 760)
        model.useNormalSaves()
        choose(model, game, "missing-runtime")
        render(SetupView(model: model), "2-setup-missing-runtime", height: 780)
        choose(model, game, "missing-packages")
        render(SetupView(model: model), "2-setup-missing", height: 1300)
        choose(model, game, "long-names")
        render(SetupView(model: model), "2-setup-long-names", width: 560, height: 760)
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
        for mode in ["boot-tested", "check-failed", "existing-saves", "crash"] {
            guard let result = convert(model, mode, snapshot: mode == "boot-tested") else { continue }
            render(ResultView(model: model, result: result), "4-result-\(mode)", height: 820)
            if mode == "existing-saves" { render(AppModel.savesAlert(for: result), "5-question-saves") }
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
        // A window would paint this background; offscreen it must be added, or dark mode renders on white.
        let host = NSHostingView(rootView: view.frame(width: width, height: height)
            .background(Color(nsColor: .windowBackgroundColor)))
        host.frame = NSRect(x: 0, y: 0, width: width, height: height)
        host.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
        host.layoutSubtreeIfNeeded()
        save(host, name)
    }

    /// An alert's panel, laid out as runModal would show it.
    @MainActor static func render(_ alert: NSAlert, _ name: String) {
        alert.layout()
        guard let view = alert.window.contentView else { return }
        view.appearance = NSAppearance(named: .aqua)
        save(view, name)
    }

    @MainActor static func save(_ view: NSView, _ name: String) {
        guard let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
        NSGraphicsContext.saveGraphicsState()  // an alert's own background is drawn by the window server
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        NSColor(white: 0.93, alpha: 1).setFill()
        view.bounds.fill()
        NSGraphicsContext.restoreGraphicsState()
        view.cacheDisplay(in: view.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: "\(pictures)/\(name).png"))
    }
}
