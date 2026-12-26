import Foundation

/// Finds a Python that can run the converter, by trying it and not by its version number: Homebrew's Python can be built
/// for a newer macOS than the one it runs on, and then some of its modules can't be loaded (3.15.0 and 3.13.18 on macOS
/// 26.2: plistlib). Fixed paths, because apps opened from Finder have no shell PATH.
final class PythonFinder: @unchecked Sendable {
    static let shared = PythonFinder()

    /// One Python that was tried.
    struct Attempt: Sendable, Equatable {
        var path: String
        var version: String?  // nil: it didn't even start
        var problem: String?  // nil: it works
    }

    /// What the converter needs: Python 3.9 with the modules that depend on libraries of the system.
    private static let test = """
        import sys
        print("%d.%d.%d" % sys.version_info[:3], flush=True)
        if sys.version_info < (3, 9): sys.exit("older than 3.9")
        import plistlib, ssl, zlib, ctypes
        """
    private static let patience: TimeInterval = 20  // a Python that hasn't answered by then counts as broken

    private let lock = NSLock()
    private var found: URL?

    /// The first Python that works; remembered until the app quits. Blocks for a moment the first time.
    func find() throws -> URL {
        try lock.withLock {
            if let found { return found }
            var tried: [Attempt] = []
            for path in Self.candidates() {
                let attempt = Self.attempt(path)
                if attempt.problem == nil {
                    found = URL(fileURLWithPath: path)
                    return URL(fileURLWithPath: path)
                }
                tried.append(attempt)
            }
            throw ConverterError.noPython(tried)
        }
    }

    /// The Pythons on this Mac in the order they are tried, each program once: Homebrew's and python.org's (the plain
    /// `python3` first, then the newest version), then Apple's.
    /// $GAMETRANSFER_PYTHONS (paths separated by colons) replaces the list; the tests use that.
    static func candidates() -> [String] {
        var paths: [String] = []
        if let list = ProcessInfo.processInfo.environment["GAMETRANSFER_PYTHONS"], !list.isEmpty {
            paths = list.split(separator: ":").map(String.init)
        } else {
            for folder in ["/opt/homebrew/bin", "/usr/local/bin"] {
                paths += ["\(folder)/python3"] + (9...19).reversed().map { "\(folder)/python3.\($0)" }
            }
            paths += applePythons()
        }
        var programs = Set<String>()
        return paths.filter { path in
            FileManager.default.isExecutableFile(atPath: path)
                && programs.insert(URL(fileURLWithPath: path).resolvingSymlinksInPath().path).inserted
        }
    }

    /// /usr/bin/python3 is only a stand-in for the Python of Xcode or the Command Line Tools. Without them, starting it
    /// opens a window that offers to install them, so it is left alone unless they are really there. Their own Python
    /// comes second: the stand-in also refuses to work while Xcode's license hasn't been accepted.
    private static func applePythons() -> [String] {
        let answer = output(of: "/usr/bin/xcode-select", ["-p"])
        let tools = answer.text.trimmingCharacters(in: .whitespacesAndNewlines)
        // It also names a folder that is gone, so the program itself has to be there.
        let python = "\(tools)/usr/bin/python3"
        guard answer.status == 0, tools.hasPrefix("/"), FileManager.default.isExecutableFile(atPath: python) else { return [] }
        return ["/usr/bin/python3", python]
    }

    static func attempt(_ path: String) -> Attempt {
        let answer = output(of: path, ["-I", "-c", test])
        let lines = answer.text.split(whereSeparator: \.isNewline).map(String.init)
        let version = lines.first.flatMap { $0.allSatisfy { $0.isNumber || $0 == "." } ? $0 : nil }
        if answer.status == 0, version != nil { return Attempt(path: path, version: version, problem: nil) }
        // The end of a traceback names the error; dlopen's lists every place it looked, so its first line has it.
        let error = lines.last { $0.contains("Error: ") } ?? lines.last
        return Attempt(path: path, version: version, problem: error.map { String($0.prefix(300)) } ?? "exit code \(answer.status)")
    }

    /// Runs a program to its end: its exit code (-1: it didn't start, was stopped or crashed) and what it wrote.
    private static func output(of path: String, _ arguments: [String]) -> (status: Int32, text: String) {
        let process = Process(), pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: path)
        process.arguments = arguments
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = pipe
        process.standardError = pipe
        guard (try? process.run()) != nil else { return (-1, "") }
        let timeout = DispatchWorkItem { process.terminate() }
        DispatchQueue.global().asyncAfter(deadline: .now() + patience, execute: timeout)
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        timeout.cancel()
        return (process.terminationReason == .exit ? process.terminationStatus : -1, String(decoding: data, as: UTF8.self))
    }
}
