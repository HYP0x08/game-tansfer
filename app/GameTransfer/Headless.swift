// Parts of this file come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
// (engines/unity/LICENSE).
import Foundation

/// The app's work without a window, for scripts and tests. Prints every event as it arrives, then the result, always in
/// English, and exits with the converter's exit code (128 + signal if it was stopped; 2 if it could not start; 64 for
/// bad arguments).
enum Headless {
    private static let usage = """
        usage: GameTransfer --headless [options] <game> <output folder>    convert the game
               GameTransfer --headless --play [options] <game>             play it without converting
               GameTransfer --headless --which-python                      the Python the converter runs with
        <game> is a Windows game's .exe or .pck file, or its folder.
        options: --saves <folder>            keep the game's saves in this folder
                 --test auto|window|off      test-start the Mac app in the background (default), with its window, or not
                 --no-boot-test              the same as --test off
                 --allow-missing-packages    convert without the parts that have no Mac version

        """

    static func run(_ arguments: [String]) -> Never {
        setvbuf(stdout, nil, _IOLBF, 0)
        UserDefaults.standard.setVolatileDomain(["AppleLanguages": ["en"]], forName: UserDefaults.argumentDomain)
        if arguments == ["--which-python"] { whichPython() }
        guard let job = job(arguments) else {
            FileHandle.standardError.write(Data(usage.utf8))
            exit(64)
        }
        let converter = Converter()
        // SIGINT and SIGTERM cancel like the Cancel button. A caught signal (unlike SIG_IGN) is reset to default in the
        // converter process, so Python still gets its own. Process starts the converter in its own process group, so
        // Ctrl-C in a terminal reaches only us and is always passed on.
        let sources = [SIGINT, SIGTERM].map { number in
            signal(number) { _ in }
            let source = DispatchSource.makeSignalSource(signal: number, queue: .main)
            source.setEventHandler { converter.cancel() }
            source.resume()
            return source
        }
        let start = Date(), events = converter.run(job)  // the signals above are handled from dispatchMain() on
        Task.detached {
            var collector = ResultCollector(job)
            do {
                for try await event in events {
                    print(String(format: "%6.2fs  ", Date().timeIntervalSince(start)) + describe(event))
                    collector.add(event)
                }
            } catch {
                printResult(.couldNotStart(error, isPlay: job.isPlay))
                exit(2)
            }
            guard let result = collector.result else { exit(2) }
            printResult(result)
            exit(result.exitCode)
        }
        withExtendedLifetime(sources) { dispatchMain() }
    }

    /// nil when the arguments make no sense.
    private static func job(_ arguments: [String]) -> ConverterJob? {
        var paths: [URL] = [], play = false, rest = arguments[...]
        var job = ConverterJob(game: URL(fileURLWithPath: "/"))
        let url = { (path: String) in URL(fileURLWithPath: path).absoluteURL }  // passed on as it was given
        while let argument = rest.popFirst() {
            switch argument {
            case "--play": play = true
            case "--test":
                guard let test = rest.popFirst().flatMap(TestStart.init) else { return nil }
                job.testStart = test
            case "--no-boot-test": job.testStart = .off
            case "--allow-missing-packages": job.allowMissingPackages = true
            case "--saves":
                guard let folder = rest.popFirst() else { return nil }
                job.saves = url(folder)
            case _ where argument.hasPrefix("--"): return nil
            default: paths.append(url(argument))
            }
        }
        guard paths.count == (play ? 1 : 2) else { return nil }
        job.game = paths[0]
        job.output = play ? nil : paths[1]
        return job
    }

    /// Every Python that was tried and what was wrong with it, then the one that is used.
    private static func whichPython() -> Never {
        do {
            for path in PythonFinder.candidates() {
                let attempt = PythonFinder.attempt(path)
                print("\(attempt.problem == nil ? "works " : "broken") \(path) (\(attempt.version ?? "?"))"
                      + (attempt.problem.map { ": \($0)" } ?? ""))
            }
            print("python \(try PythonFinder.shared.find().path)")
            exit(0)
        } catch {
            print("none   \(error.localizedDescription)")
            exit(2)
        }
    }

    private static func describe(_ event: ConverterEvent) -> String {
        switch event {
        case let .stage(name, message, progress):
            return "stage    \(name) \(Int((progress * 100).rounded()))% \(message)"
        case .check(let check):
            return "check    \(check.name) \(check.state.rawValue): \(check.message)"
        case .warning(let text):
            return "warning  \(text)"
        case .playing(let pid):
            return "playing  pid \(pid.map(String.init) ?? "-")"
        case .done(let done):
            return "done     \(done.result): \(done.headline)"
                + (done.message.isEmpty ? "" : " | \(done.message)")
                + " | app=\(done.app ?? "-") report_md=\(done.reportMD ?? "-") report_json=\(done.reportJSON ?? "-")"
                + " | evidence=\(done.evidence ?? "-") attention=\(done.attention)"
                + " existing_saves=\(done.existingSaves.count) test_mode=\(done.testMode ?? "-")"
                + " saves=\(done.saves?.location ?? "-")"
        case .log(let line):
            return "log      \(line)"
        case .stderr(let line):
            return "stderr   \(line)"
        case let .exited(code, cancelled):
            return "exited   code \(code)" + (cancelled ? " (cancelled)" : "")
        }
    }

    private static func printResult(_ result: ConversionResult) {
        print("result   \(result.outcome.rawValue)")
        print("headline \(result.headline)")
        if !result.message.isEmpty { print("message  \(result.message)") }
        if let evidence = result.evidence {
            print("evidence \(evidence)" + (result.attention ? " – needs attention: a check failed" : ""))
        }
        let checks = result.checks.map { "\($0.mark) \($0.name) \($0.state.rawValue): \($0.message)" }
        for (title, items) in [("what was done", result.whatWasDone), ("checks", checks), ("what to know", result.whatToKnow),
                               ("next steps", result.nextSteps), ("existing saves", result.existingSaves)]
            where !items.isEmpty {
            print("\(title):")
            items.forEach { print("  - \($0)") }
        }
        if let app = result.app { print("app      \(app.path)") }
        if let report = result.reportMD { print("report   \(report.path)") }
        if let testMode = result.testMode { print("test mode \(testMode.path)") }
        if let saves = result.saves {
            print("saves    \(saves.location)" + (saves.custom ? " (chosen)" : ""))
            if let message = saves.message { print("         \(message)") }
        }
    }
}
