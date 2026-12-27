import Foundation

/// Where a game keeps its saves: the `saves` object of docs/app-protocol.md. The engine always looks in `folder`; when the
/// user chose another place, that is a link to `location`.
struct SavesInfo: Sendable, Equatable {
    var folder: String  // where the engine looks; may start with "~/"
    var location: String  // where the files really are
    var custom: Bool  // the user chose the place
    var reachable: Bool  // false: the folder is gone, for example because its disk isn't connected
    var files: Int
    var problem: String?  // why the saves can't be used now, in the converter's words
    var message: String?  // what a change did, in the converter's words
    var otherSaves: String?  // a folder with saves that differ from the present ones and could be used instead

    /// nil when there is no save folder in `json`.
    init?(_ json: JSON) {
        guard let folder = json["folder"].string ?? json["location"].string else { return nil }
        let text = { (key: String) in json[key].string.flatMap { $0.isEmpty ? nil : $0 } }
        self.folder = folder
        location = json["location"].string ?? folder
        custom = json["custom"].bool ?? false
        reachable = json["reachable"].bool ?? true
        files = json["files"].int ?? 0
        (problem, message, otherSaves) = (text("problem"), text("message"), text("other_saves"))
    }
}

/// A change of the saves, as an option of gametransfer.saves.
enum SavesChange: Sendable, Equatable {
    case move(to: URL)  // keep them in this folder from now on
    case useDefault  // bring them back to the normal place
    case use(URL)  // go on with a copy of other saves; the present ones are kept

    var arguments: [String] {
        switch self {
        case .move(let folder): return ["--move-to", folder.path]
        case .useDefault: return ["--default"]
        case .use(let folder): return ["--use", folder.path]
        }
    }
}

extension String {
    /// "~/Games" for "/Users/me/Games", as the Finder's users know it.
    var withTilde: String { (self as NSString).abbreviatingWithTildeInPath }

    /// The file at this path, which may start with "~/".
    var fileURL: URL { URL(fileURLWithPath: (self as NSString).expandingTildeInPath) }
}
