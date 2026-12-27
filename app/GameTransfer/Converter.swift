// Parts of this file come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
// (engines/unity/LICENSE).
import Foundation

/// Runs the Python converter, `python3 -m gametransfer.<command>` (docs/app-protocol.md). Converting and playing report
/// what they do while they do it (run); checking a game, adding a package and the save folder give one answer (ask).
/// Foundation only, so the app window and the headless mode share it.

/// How a converted app is test-started (`--test`). The converter also knows "quiet", for developers: never with a window.
/// That is set with $GAMETRANSFER_TEST, which only counts without the option, so the default isn't passed on as one.
enum TestStart: String, Sendable {
    case auto  // without a window or sound; with a window only when that finds a problem, or the engine can't do it
    case window  // always with a window, for a look at the first screen too
    case off

    var arguments: [String] { self == .auto ? [] : ["--test", rawValue] }
}

/// What takes long and reports its progress: a conversion, or playing the Windows game without one.
struct ConverterJob: Sendable {
    var game: URL  // a file (.exe, .pck) or a folder, passed on as it was chosen
    var output: URL?  // where the Mac app goes; nil: play
    var saves: URL?  // keep the game's saves in this folder (--saves). Only without a window: that changes them right away
    var testStart = TestStart.auto
    var allowMissingPackages = false  // convert without the parts that have no Mac version (--allow-missing-packages)

    var isPlay: Bool { output == nil }

    var arguments: [String] {
        let options = saves.map { ["--saves", $0.path] } ?? []
        guard let output else { return ["gametransfer.run", game.path] + options + ["--progress-json"] }
        return ["gametransfer.convert", game.path, output.path] + options
            + testStart.arguments
            + (allowMissingPackages ? ["--allow-missing-packages"] : [])
            + ["--progress-json"]
    }
}

/// One thing the converter reported, in the order it happened. `.exited` always comes last.
enum ConverterEvent: Sendable {
    case stage(name: String, message: String, progress: Double)
    case check(ConverterCheck)
    case warning(String)
    case playing(pid: Int?)  // the game's window is open, or about to
    case done(ConverterDone)
    case log(String)  // a stdout line that is not a known JSON event
    case stderr(String)
    case exited(code: Int32, cancelled: Bool)
}

/// One check the converter ran on this Mac after building the app (or could not run, or was told to skip).
struct ConverterCheck: Sendable, Equatable {
    enum State: String, Sendable { case passed, failed, unavailable, skipped }

    var name: String  // "boot", "picture", "shaders" or "files"
    var state: State
    var message: String

    /// For plain-text output: passed ✓, failed ⚠, unavailable or skipped –.
    var mark: String {
        switch state {
        case .passed: return "✓"
        case .failed: return "⚠"
        case .unavailable, .skipped: return "–"
        }
    }
}

struct ConverterDone: Sendable {
    var result: String  // "built", "played", "unsupported" or "failed"
    var headline: String
    var message: String
    var app: String?
    var reportMD: String?
    var reportJSON: String?
    var evidence: String?  // "boot-tested" or "built" for a built app
    var attention: Bool  // a check failed
    var existingSaves: [String]  // display paths (with ~) of saves the real game already has on this Mac
    var testMode: String?  // the protected test-mode launcher (.command) next to the app
    var saves: SavesInfo?
    var summary: ReportSummary?  // nil when there is no report

    init(_ json: JSON) {
        result = json["result"].string ?? "failed"
        headline = json["headline"].string ?? ""
        message = json["message"].string ?? ""
        app = json["app"].string
        reportMD = json["report_md"].string
        reportJSON = json["report_json"].string
        evidence = json["evidence"].string
        attention = json["attention"].bool ?? false
        existingSaves = json["existing_saves"].strings
        testMode = json["test_mode"].string
        saves = SavesInfo(json["saves"])
        summary = ReportSummary(json["summary"])
    }
}

enum ConverterError: LocalizedError, Equatable {
    case noPython([PythonFinder.Attempt])
    case noConverter(String?)
    case refused(String)  // the converter's own explanation
    case noAnswer(String)  // it stopped without one

    var errorDescription: String? {
        switch self {
        case .noPython(let tried) where tried.isEmpty:
            return String(localized: "Game Transfer needs Python 3.9 or newer, and this Mac has none. Install it from python.org, then choose Check Again.")
        case .noPython(let tried):
            let found = tried.map { "\($0.path)" + ($0.version.map { " (\($0))" } ?? "") }.joined(separator: ", ")
            return String(localized: "Game Transfer needs Python 3.9 or newer, and none on this Mac works. Install it from python.org, then choose Check Again. Tried: \(found)")
        case .noConverter(let override?):
            return String(localized: "The converter wasn't found at \(override) (set by GAMETRANSFER_CONVERTER_PATH).")
        case .noConverter(nil):
            return String(localized: "The converter's files couldn't be found. Build Game Transfer again with app/build_app.sh.")
        case .refused(let message), .noAnswer(let message):
            return message
        }
    }
}

final class Converter: @unchecked Sendable {
    /// Cancel first sends SIGINT so Python can unwind and clean up, then SIGTERM after this many seconds.
    static let stopGrace: TimeInterval = 5

    private let lock = NSLock()
    private var process: Process?
    private var cancelRequested = false

    // MARK: Converting and playing

    /// Starts one conversion or game. Throws (through the stream) only if the converter could not be started. From this call
    /// on, cancel() is meant for this job.
    func run(_ job: ConverterJob) -> AsyncThrowingStream<ConverterEvent, Error> {
        lock.withLock { cancelRequested = false }
        return AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    try await self.execute(job, continuation)
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { termination in
                if case .cancelled = termination {
                    task.cancel()
                    self.cancel()
                }
            }
        }
    }

    /// Asks the running converter to stop, which also closes a game it plays; forces it after `stopGrace` seconds.
    func cancel() {
        let running: Process? = lock.withLock {
            cancelRequested = true
            return process
        }
        guard let running, running.isRunning else { return }
        running.interrupt()
        DispatchQueue.global().asyncAfter(deadline: .now() + Self.stopGrace) {
            if running.isRunning { running.terminate() }
        }
    }

    /// Stops the converter at once, for when the app quits.
    func stopNow() {
        lock.withLock { process }?.terminate()
    }

    private func execute(_ job: ConverterJob,
                         _ continuation: AsyncThrowingStream<ConverterEvent, Error>.Continuation) async throws {
        let process = try await Self.makeProcess(job.arguments)
        let out = Pipe(), err = Pipe()
        process.standardOutput = out
        process.standardError = err
        let exited = AsyncStream<Void> { stream in process.terminationHandler = { _ in stream.finish() } }

        let started = try lock.withLock {
            if cancelRequested { return false }  // Cancel was pressed while Python was being looked for
            try process.run()
            self.process = process
            return true
        }
        guard started else {
            continuation.yield(.exited(code: 130, cancelled: true))
            return
        }
        async let stdoutDone: Void = Self.forEachLine(out.fileHandleForReading) { continuation.yield(Self.parse($0)) }
        async let stderrDone: Void = Self.forEachLine(err.fileHandleForReading) { continuation.yield(.stderr($0)) }
        for await _ in exited {}
        await stdoutDone
        await stderrDone

        let cancelled = lock.withLock {
            self.process = nil
            return cancelRequested
        }
        let status = process.terminationStatus
        let code = process.terminationReason == .uncaughtSignal ? 128 + status : status
        continuation.yield(.exited(code: code, cancelled: cancelled))
    }

    /// Decodes one stdout line; anything that is not a known event is kept as a log line.
    static func parse(_ line: String) -> ConverterEvent {
        guard line.hasPrefix("{"), let json = JSON(object: Data(line.utf8)) else { return .log(line) }
        let message = json["message"].string ?? ""
        switch json["event"].string {
        case "stage":
            return .stage(name: json["stage"].string ?? "", message: message,
                          progress: min(max(json["progress"].double ?? 0, 0), 1))
        case "check":  // a state this app doesn't know yet is shown as neutral, like "unavailable"
            return .check(ConverterCheck(name: json["name"].string ?? "",
                                         state: json["state"].string.flatMap(ConverterCheck.State.init) ?? .unavailable,
                                         message: message))
        case "warning":
            return .warning(message)
        case "playing":
            return .playing(pid: json["pid"].int)
        case "done":
            return .done(ConverterDone(json))
        default:
            return .log(line)
        }
    }

    // MARK: One question, one answer

    /// Checks which game this is and what it needs before it can be converted. Cancelling the calling task stops it.
    func preflight(_ game: URL) async throws -> PreflightResult {
        let answer = try await ask("preflight", [game.path, "--json"])
        if let result = answer.json.flatMap(PreflightResult.init) { return result }
        throw answer.error(String(localized: "The check of this game didn't finish"))
    }

    /// Adds a downloaded package to where conversions look for it; returns the name of what was added.
    func installPackage(kind: String, source: URL) async throws -> String {
        let answer = try await ask("preflight", ["--install-package", kind, source.path, "--json"])
        if answer.status == 0, let json = answer.json, json["ok"].bool == true {
            return json["source"].string ?? source.lastPathComponent
        }
        throw answer.error(String(localized: "\(source.lastPathComponent) couldn't be added"))
    }

    /// Where a game keeps its saves; `target` is a converted app or a Windows game. With a change: moves them first.
    func saves(of target: URL, _ change: SavesChange? = nil) async throws -> SavesInfo {
        let answer = try await ask("saves", [target.path] + (change?.arguments ?? []) + ["--json"])
        if answer.status == 0, let info = answer.json.flatMap(SavesInfo.init) { return info }
        throw answer.error(String(localized: "The save folder couldn't be read or changed"))
    }

    private struct Answer {
        var status: Int32
        var stdout: Data
        var stderr: Data

        var json: JSON? { JSON(object: stdout) }

        /// What went wrong: the converter's own words, else `what` with the exit code and the last line of stderr.
        func error(_ what: String) -> ConverterError {
            if let explanation = json?["error"].string { return .refused(explanation) }
            let last = String(decoding: stderr, as: UTF8.self).split(whereSeparator: \.isNewline).last.map(String.init)
            return .noAnswer(last.map { String(localized: "\(what) (exit code \(Int(status))): \($0)") }
                             ?? String(localized: "\(what) (exit code \(Int(status)))."))
        }
    }

    private func ask(_ command: String, _ arguments: [String]) async throws -> Answer {
        let process = try await Self.makeProcess(["gametransfer.\(command)"] + arguments)
        let out = Pipe(), err = Pipe()
        process.standardOutput = out
        process.standardError = err
        let exited = AsyncStream<Void> { stream in process.terminationHandler = { _ in stream.finish() } }

        return try await withTaskCancellationHandler {
            try lock.withLock {  // either this sees the cancellation, or onCancel sees the running process
                try Task.checkCancellation()
                try process.run()
            }
            async let stdout = Self.readAll(out.fileHandleForReading)
            async let stderr = Self.readAll(err.fileHandleForReading)
            let output = await (stdout, stderr)
            for await _ in exited {}
            process.waitUntilExit()  // a cancelled task leaves the loop above before the process has ended
            try Task.checkCancellation()
            return Answer(status: process.terminationStatus, stdout: output.0, stderr: output.1)
        } onCancel: {
            lock.withLock {
                guard process.isRunning else { return }
                process.interrupt()  // like Cancel: lets Python delete its temporary folder
                DispatchQueue.global().asyncAfter(deadline: .now() + Self.stopGrace) {
                    if process.isRunning { process.terminate() }
                }
            }
        }
    }

    // MARK: Starting Python

    /// `python3 -m <arguments>` in the converter's folder, not started yet.
    private static func makeProcess(_ arguments: [String]) async throws -> Process {
        let converter = try findConverter()
        let python = try await inBackground { try PythonFinder.shared.find() }
        let process = Process()
        process.executableURL = python
        process.arguments = ["-m"] + arguments
        process.currentDirectoryURL = converter
        process.environment = environment(converter: converter)
        process.standardInput = FileHandle.nullDevice
        return process
    }

    /// The converter inside a standalone app (build_app.sh --bundle).
    static func bundledConverter(_ bundle: Bundle) -> URL {
        bundle.bundleURL.appendingPathComponent("Contents/Resources/converter")
    }

    /// The folder holding `gametransfer/`: GAMETRANSFER_CONVERTER_PATH (tests), then the one inside a standalone app,
    /// then the Info.plist key of a development build, then a search near the app (in case the checkout was moved).
    static func findConverter(bundle: Bundle = .main) throws -> URL {
        let isConverter = { (folder: URL) in
            FileManager.default.fileExists(atPath: folder.appendingPathComponent("gametransfer/__init__.py").path)
        }
        if let override = ProcessInfo.processInfo.environment["GAMETRANSFER_CONVERTER_PATH"], !override.isEmpty {
            guard isConverter(URL(fileURLWithPath: override)) else { throw ConverterError.noConverter(override) }
            return URL(fileURLWithPath: override)
        }
        var candidates = [bundledConverter(bundle)]
        if let path = bundle.object(forInfoDictionaryKey: "GameTransferConverterPath") as? String {
            candidates.append(URL(fileURLWithPath: path))
        }
        var folder = bundle.bundleURL
        for _ in 0..<4 {
            folder.deleteLastPathComponent()
            candidates.append(folder.appendingPathComponent("converter"))
        }
        guard let found = candidates.first(where: isConverter) else { throw ConverterError.noConverter(nil) }
        return found
    }

    /// The language of the window, which the converter's texts have to match: "en" or "zh-Hans".
    static let language = Bundle.main.preferredLocalizations.first ?? "en"

    /// The same environment whether the app was opened from Finder or Terminal: a fixed PATH, no inherited PYTHON*
    /// settings, unbuffered UTF-8 output. The converter inside a standalone app also gets a data folder it can write to,
    /// unless one is set already; it finds a place in there for the Unity part by itself.
    static func environment(converter: URL, bundle: Bundle = .main) -> [String: String] {
        var env = ProcessInfo.processInfo.environment.filter { !$0.key.hasPrefix("PYTHON") }
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        env["PYTHONUNBUFFERED"] = "1"  // events must arrive as they happen, not when a pipe buffer fills
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONNOUSERSITE"] = "1"  // the converter uses nothing but Python itself
        env["PYTHONDONTWRITEBYTECODE"] = "1"  // a __pycache__ inside the app would break its signature
        env["GAMETRANSFER_LANG"] = language
        if (env["GAMETRANSFER_DATA_DIR"] ?? "").isEmpty,
           converter.standardizedFileURL.path == bundledConverter(bundle).standardizedFileURL.path {
            let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            env["GAMETRANSFER_DATA_DIR"] = support.appendingPathComponent("Game Transfer").path
        }
        return env
    }

    // MARK: Helpers

    /// Runs blocking work away from Swift's few shared threads.
    private static func inBackground<T: Sendable>(_ work: @escaping @Sendable () throws -> T) async throws -> T {
        try await withCheckedThrowingContinuation { finished in
            DispatchQueue.global(qos: .userInitiated).async { finished.resume(with: Result(catching: work)) }
        }
    }

    /// The pipe's whole content, read on its own thread (see forEachLine).
    private static func readAll(_ handle: FileHandle) async -> Data {
        await withCheckedContinuation { (finished: CheckedContinuation<Data, Never>) in
            Thread.detachNewThread { finished.resume(returning: handle.readDataToEndOfFile()) }
        }
    }

    /// Calls `body` with each non-empty line as soon as it arrives, until end of file. Each pipe gets its own
    /// thread: FileHandle.bytes runs all reads one after another, so stdout events waited for the next stderr line.
    private static func forEachLine(_ handle: FileHandle, _ body: @escaping @Sendable (String) -> Void) async {
        await withCheckedContinuation { (finished: CheckedContinuation<Void, Never>) in
            Thread.detachNewThread {
                let fd = handle.fileDescriptor
                var pending = Data(), chunk = [UInt8](repeating: 0, count: 65536)
                func emit(_ bytes: Data) {
                    var line = String(decoding: bytes, as: UTF8.self)
                    if line.hasSuffix("\r") { line.removeLast() }
                    if !line.isEmpty { body(line) }
                }
                while true {
                    let n = read(fd, &chunk, chunk.count)
                    if n < 0 && errno == EINTR { continue }
                    if n <= 0 { break }
                    pending.append(contentsOf: chunk[0..<n])
                    while let newline = pending.firstIndex(of: 0x0A) {
                        emit(pending[pending.startIndex..<newline])
                        pending.removeSubrange(pending.startIndex...newline)
                    }
                }
                if !pending.isEmpty { emit(pending) }
                finished.resume()
            }
        }
    }
}

/// The converter's test-mode launcher (`<Name>-test-mode/Play <Name> in test mode.command`). It starts the converted
/// game protected (its own home folder and a sandbox profile), so the game can't read or change the real game's
/// saves. The launcher writes its own log into `<Name>-test-mode/logs/`.
enum TestMode {
    static func launch(_ command: URL) throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/zsh")
        process.arguments = [command.path]
        process.currentDirectoryURL = command.deletingLastPathComponent()
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"  // the same whether the app was started from Finder or not
        process.environment = env
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        // Not waited for: the game keeps running if Game Transfer quits. Process starts it in its own process group
        // and reaps it when it ends.
        try process.run()
    }
}
