// Parts of this file come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
// (engines/unity/LICENSE).
import Foundation

/// What the result screen (and headless mode) shows once a conversion, or a game played directly, is over.
struct ConversionResult {
    enum Outcome: String { case built, played, unsupported, failed, cancelled }

    var outcome: Outcome
    var headline: String
    var message: String
    var whatWasDone: [String] = []
    var whatToKnow: [String] = []  // what doesn't work as it does on Windows, and other warnings
    var nextSteps: [String] = []
    var checks: [ConverterCheck] = []  // in the order they were reported
    var evidence: String?  // "boot-tested" or "built"
    var attention = false  // built, but a check failed
    var existingSaves: [String] = []
    var testMode: URL?
    var saves: SavesInfo?
    var gameTitle: String?  // the game's own name, which the window knows from the check
    var app: URL?
    var reportMD: URL?
    var exitCode: Int32 = 2

    static func couldNotStart(_ error: Error, isPlay: Bool = false) -> ConversionResult {
        ConversionResult(outcome: .failed,
                         headline: isPlay ? String(localized: "The game couldn't be started")
                             : String(localized: "The conversion couldn't start"),
                         message: error.localizedDescription)
    }
}

/// What Open Game does. The converted app keeps its saves where the real game does, so when the real game already
/// has saves on this Mac, Game Transfer asks first and offers the protected test mode (when the converter made one).
enum OpenGamePlan: Equatable {
    case openApp
    case askAboutSaves(testMode: URL?)
}

extension ConversionResult {
    /// nil when there is no app to open.
    var openGamePlan: OpenGamePlan? {
        guard app != nil else { return nil }
        return existingSaves.isEmpty ? .openApp : .askAboutSaves(testMode: testMode)
    }

    /// The question Open Game asks when the real game already has saves on this Mac that this copy may use (the
    /// converter leaves them out when the test start showed that this copy saves in its own folder).
    var savesQuestion: (title: String, message: String) {
        let game = gameTitle ?? app?.deletingPathExtension().lastPathComponent ?? ""
        let found = existingSaves.joined(separator: "\n")
        let title = game.isEmpty ? String(localized: "This game already has saves on this Mac")
            : String(localized: "“\(game)” already has saves on this Mac")
        return (title, testMode == nil
            ? String(localized: "Found:\n\(found)\n\nThe Mac app may use the same saves, and playing changes them. Back them up first if you want to keep them as they are.")
            : String(localized: "Found:\n\(found)\n\nThe Mac app may use the same saves, and playing changes them. Test mode plays with separate, empty saves and leaves yours as they are."))
    }
}

/// The lists of a conversion's report, in the user's language (`summary` of the `done` event).
struct ReportSummary: Sendable {
    var whatWasDone: [String]
    var whatsMissing: [String]
    var nextSteps: [String]

    init?(_ json: JSON) {
        guard json.isObject else { return nil }
        whatWasDone = json["what_we_did"].strings
        whatsMissing = json["whats_missing"].strings
        nextSteps = json["next_steps"].strings
    }
}

/// Folds the events of one run into a ConversionResult (available after `.exited`).
struct ResultCollector {
    private let isPlay: Bool
    private var done: ConverterDone?
    private var warnings: [String] = []
    private var checks: [ConverterCheck] = []
    private var begun = false  // the converter itself has said something
    private(set) var result: ConversionResult?

    init(_ job: ConverterJob) { isPlay = job.isPlay }

    mutating func add(_ event: ConverterEvent) {
        switch event {
        case .warning(let text): warnings.append(text)
        case .check(let check): checks.append(check)
        case .done(let event): done = event
        case .exited(let code, let cancelled): result = make(code, cancelled)
        case .stderr: break  // Python complains there when it is stopped while it still loads the converter
        case .stage, .playing, .log: begun = true
        }
    }

    private func make(_ code: Int32, _ cancelled: Bool) -> ConversionResult {
        if cancelled && isPlay {  // the converter says whether the game had started already
            let said = done?.headline ?? ""
            return ConversionResult(outcome: .cancelled, headline: said.isEmpty ? String(localized: "The game was closed.") : said,
                                    message: "", whatToKnow: warnings, exitCode: code)
        }
        // "built": the cancel came too late, and the app is there. Otherwise a done event means that the converter stopped
        // cleanly; without one it had to be forced, or it hadn't begun yet.
        if cancelled && done?.result != "built" {
            return ConversionResult(outcome: .cancelled,
                                    headline: done != nil || !begun ? String(localized: "The conversion was cancelled.")
                                        : String(localized: "The conversion was cancelled. The output folder may contain unfinished files."),
                                    message: "", exitCode: code)
        }
        guard let done else {
            return ConversionResult(outcome: .failed,
                                    headline: isPlay ? String(localized: "Playing stopped unexpectedly")
                                        : String(localized: "The conversion stopped unexpectedly"),
                                    message: String(localized: "The converter quit before it finished. Open Details to see what it reported."),
                                    whatToKnow: warnings, exitCode: code)
        }
        let outcome = ConversionResult.Outcome(rawValue: done.result) ?? .failed
        var result = ConversionResult(outcome: outcome, headline: done.headline, message: done.message,
                                      checks: checks, evidence: done.evidence,
                                      // a failed check needs attention even if the converter forgot to say so
                                      attention: done.attention || checks.contains { $0.state == .failed },
                                      existingSaves: done.existingSaves, testMode: existing(done.testMode),
                                      saves: done.saves, app: existing(done.app), reportMD: existing(done.reportMD), exitCode: code)
        result.whatWasDone = done.summary?.whatWasDone ?? []
        // The save folder has a line of its own on the screen, which stays right when the saves are moved from there.
        let saves = done.saves.map { [$0.location, $0.location.withTilde] } ?? []
        result.nextSteps = (done.summary?.nextSteps ?? []).filter { step in !saves.contains { step.contains($0) } }
        // The same sentence often comes as a warning, in the summary, and as the message or a check: once is enough.
        var said = Set(checks.map(\.message) + result.whatWasDone + result.nextSteps)
        result.whatToKnow = ((done.summary?.whatsMissing ?? []) + warnings).filter {
            !done.message.contains($0) && said.insert($0).inserted
        }
        if result.headline.isEmpty {
            result.headline = outcome == .built ? String(localized: "The Mac app was made")
                : isPlay ? String(localized: "This game couldn't be played")
                : String(localized: "This game couldn't be converted")
        }
        if result.message == result.headline { result.message = "" }
        if outcome != .built { (result.app, result.testMode, result.saves) = (nil, nil, nil) }
        return result
    }

    private func existing(_ path: String?) -> URL? {
        guard let path, !path.isEmpty, FileManager.default.fileExists(atPath: path) else { return nil }
        return URL(fileURLWithPath: path)
    }
}
