import Foundation

/// Where a game keeps its saves: the `saves` object of docs/app-protocol.md. The engine always looks in `folder`; when the
/// user chose another place, that is a link to `location`.
struct SavesInfo: Sendable, Equatable {
    var folder: String  // where the engine looks; may start with "~/"
    var location: String  // where the files really are
    var custom: Bool  // the user chose the place
    var reachable: Bool  // false: the chosen folder is gone, e.g. a disk that isn't connected
    var files: Int
    var message: String?  // the converter's own words, e.g. what happened to saves that were there

    /// nil when there is no save folder in `json`.
    init?(_ json: JSON) {
        guard let folder = json["folder"].string ?? json["location"].string else { return nil }
        self.folder = folder
        location = json["location"].string ?? folder
        custom = json["custom"].bool ?? false
        reachable = json["reachable"].bool ?? true
        files = json["files"].int ?? 0
        message = json["message"].string.flatMap { $0.isEmpty ? nil : $0 }
    }

    /// The game's own folder inside the one the user chose, which is what the converter makes of it (own_folder() in
    /// converter/gametransfer/saves.py). Only for showing a choice that wasn't used yet.
    static func folder(for appName: String?, in chosen: URL) -> URL {
        guard let appName, !appName.isEmpty, chosen.lastPathComponent != appName else { return chosen }
        return chosen.appendingPathComponent(appName, isDirectory: true)
    }
}

/// A change of the place, as an option of gametransfer.saves.
enum SavesChange: Sendable, Equatable {
    case move(to: URL)
    case useDefault

    var arguments: [String] {
        switch self {
        case .move(let folder): return ["--move-to", folder.path]
        case .useDefault: return ["--default"]
        }
    }
}

extension String {
    /// "~/Games" for "/Users/me/Games", as the Finder's users know it.
    var withTilde: String { (self as NSString).abbreviatingWithTildeInPath }

    /// The file at this path, which may start with "~/".
    var fileURL: URL { URL(fileURLWithPath: (self as NSString).expandingTildeInPath) }
}
