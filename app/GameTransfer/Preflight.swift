// Parts of this file come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
// (engines/unity/LICENSE).
import Foundation

/// What `python3 -m gametransfer.preflight … --json` answers: which game this is, and everything it needs before it can
/// be converted. The contract is docs/app-protocol.md.
struct PreflightResult: Sendable, Equatable {
    var ok: Bool  // nothing blocks the conversion
    var canOverride: Bool  // not ok, but --allow-missing-packages would convert without the parts that block
    var game: PreflightGame
    var requirements: [PreflightRequirement]
    var blockers: [String]  // what blocks and can't be overridden

    /// nil when this isn't the answer of a check.
    init?(_ json: JSON) {
        guard let ok = json["ok"].bool, json["game"].isObject else { return nil }
        self.ok = ok
        canOverride = json["can_override"].bool ?? false
        game = PreflightGame(json["game"])
        blockers = json["blockers"].strings
        requirements = json["requirements"].array.enumerated().compactMap { PreflightRequirement($1, number: $0) }
        if !ok && !requirements.contains(where: \.blocking) {  // never "not ready" without a reason
            requirements += blockers.enumerated().map { PreflightRequirement(blocker: $1, number: $0) }
        }
    }

    /// Requirements that stop the conversion unless overridden (or at all).
    var blockingItems: [PreflightRequirement] { requirements.filter(\.blocking) }

    /// What may be missing or different in the Mac app, although nothing stops the conversion.
    var warningItems: [PreflightRequirement] {
        requirements.filter { !$0.blocking && $0.status != .ready && $0.status != .optional }
    }

    /// Requirements that are already satisfied, or that the conversion gets by itself.
    var readyItems: [PreflightRequirement] { requirements.filter { !$0.blocking && $0.status == .ready } }

    /// The rows to show: what blocks the conversion first, then warnings, then what is ready.
    var checklist: [PreflightRequirement] { blockingItems + warningItems + readyItems }

    /// What is only good to know. The rows after all others.
    var noteItems: [PreflightRequirement] { requirements.filter { !$0.blocking && $0.status == .optional } }

    /// `run` plays this game without converting it. It refuses one with a blocker that can't be overridden.
    var canPlay: Bool { game.canRun && blockers.isEmpty }
}

struct PreflightGame: Sendable, Equatable {
    /// supported: games of this engine are expected to work. experimental: the engine's converter is new.
    /// recognized: the engine is known, but there is no converter for it.
    enum Support: String, Sendable { case supported, experimental, recognized }

    var engineID: String  // "godot", "rpgmaker-mv", ...
    var product: String?  // the title
    var appName: String?  // the Mac app's name; also the name of the game's own folder for saves
    var engineName: String?
    var engineVersion: String?
    var backend: String?  // Unity only: "mono", "il2cpp" or "unknown"
    var support: Support?  // nil: a value this app doesn't know yet
    var canRun: Bool
    var saves: SavesInfo?

    init(_ json: JSON) {
        engineID = json["engine"].string ?? ""
        product = json["product"].string
        appName = json["app_name"].string
        engineName = json["engine_name"].string
        engineVersion = json["engine_version"].string
        backend = json["backend"].string
        support = json["support"].string.flatMap(Support.init)
        canRun = json["can_run"].bool ?? false
        saves = SavesInfo(json["saves"])
    }

    /// "Godot 4.6.1" or "Unity 2022.3.38f1 · Mono"; empty when the engine isn't known (the checklist says why).
    var engine: String {
        if ["unknown", "installer", "packed"].contains(engineID) { return "" }
        let name = [engineName, engineVersion].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " ")
        let backends = ["mono": "Mono", "il2cpp": "IL2CPP"]
        return [name, backend.flatMap { backends[$0] } ?? ""].filter { !$0.isEmpty }.joined(separator: " · ")
    }
}

struct PreflightRequirement: Sendable, Equatable, Identifiable {
    /// A status this app doesn't know yet is shown as a warning; `blocking` still says whether it blocks.
    enum Status: String, Sendable { case ready, missing, unsupported, warning, optional }

    var id: String
    var name: String
    var kind: String  // "engine", "tool", "package" or "plugin"
    var status: Status
    var blocking: Bool
    var summary: String
    var detail: String?
    var action: PreflightAction?  // what the user can do about it

    init?(_ json: JSON, number: Int) {
        guard json.isObject else { return nil }
        id = json["id"].string ?? "requirement-\(number)"
        summary = json["summary"].string ?? ""
        name = json["name"].string ?? ""
        kind = json["kind"].string ?? ""
        status = json["status"].string.flatMap(Status.init) ?? .warning
        blocking = json["blocking"].bool ?? false
        detail = json["detail"].string
        action = PreflightAction(json["action"])
    }

    init(blocker: String, number: Int) {
        (id, name, kind, status, blocking, summary) = ("blocker-\(number)", "", "engine", .unsupported, true, blocker)
    }
}

struct PreflightAction: Sendable, Equatable {
    var kind: String  // "tool", "unity", or a kind of package for --install-package
    var label: String
    var instructions: String
    var url: String?
    var acceptExtensions: [String]

    init?(_ json: JSON) {
        guard let kind = json["kind"].string, let label = json["label"].string else { return nil }
        self.kind = kind
        self.label = label
        instructions = json["instructions"].string ?? ""
        url = json["url"].string
        acceptExtensions = json["accept_extensions"].strings
    }

    /// The converter can add this package itself from a downloaded file (--install-package).
    var canImport: Bool { !acceptExtensions.isEmpty }
}
