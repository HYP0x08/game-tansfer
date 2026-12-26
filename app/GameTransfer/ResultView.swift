// Parts of this file come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
// (engines/unity/LICENSE).
import SwiftUI

struct ResultView: View {
    @ObservedObject var model: AppModel
    let result: ConversionResult

    /// Built and seen running in the test start: a green check. Built but never started: a plain one, because nobody
    /// knows yet whether it runs. Built but a check failed (`attention`), or unsupported: an orange warning. Failed: red.
    static func icon(for result: ConversionResult) -> (symbol: String, tint: Color) {
        switch result.outcome {
        case .built where result.attention: return ("exclamationmark.triangle.fill", .orange)
        case .built where result.evidence != "boot-tested": return ("checkmark.circle", .accentColor)
        case .built, .played: return ("checkmark.circle.fill", .green)
        case .unsupported: return ("exclamationmark.triangle.fill", .orange)
        case .failed, .cancelled: return ("xmark.octagon.fill", .red)
        }
    }

    private var tint: Color { Self.icon(for: result).tint }

    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    header
                    if result.outcome != .built && !result.message.isEmpty {
                        Text(verbatim: result.message)
                            .textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(12)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(tint.opacity(0.12), in: RoundedRectangle(cornerRadius: 8))
                    }
                    if let saves = result.saves {
                        SavesRow(place: SavesPlace(kind: saves.custom ? .chosen : .normal, path: saves.location,
                                                   files: saves.files, reachable: saves.reachable),
                                 message: model.savesMessage ?? saves.message, error: model.savesError,
                                 isBusy: model.isChangingSaves, open: { model.openSavesFolder(saves.location) },
                                 choose: ("Move Saves…", model.moveSaves), useNormal: model.bringSavesBack)
                            .padding(12)
                            .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 8))
                    }
                    BulletList(title: "What was done", items: result.whatWasDone)
                    CheckList(checks: result.checks)
                    BulletList(title: "What to know", items: result.whatToKnow)
                    BulletList(title: "Next steps", items: result.nextSteps)
                    DetailsLog(model: model)
                }
                .padding(24)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            Divider()
            HStack(spacing: 10) {
                Button(action: model.startOver) {
                    if result.outcome == .built { Text("Convert Another Game") } else { Text("Back") }
                }
                Spacer()
                if result.app != nil {
                    Button("Open Game", action: model.openGame).keyboardShortcut(.defaultAction)
                }
            }
            .controlSize(.large)
            .padding(16)
        }
    }

    private var header: some View {
        HStack(alignment: .top, spacing: 14) {
            Image(systemName: Self.icon(for: result).symbol)
                .font(.system(size: 34))
                .foregroundStyle(tint)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 8) {
                Text(verbatim: result.headline).font(.title2.bold()).textSelection(.enabled)
                if result.outcome == .built && !result.message.isEmpty {
                    Text(verbatim: result.message).foregroundStyle(.secondary).textSelection(.enabled)
                }
                if result.app != nil || result.reportMD != nil {
                    HStack(spacing: 8) {
                        if result.app != nil { Button("Show in Finder", action: model.showInFinder) }
                        if result.testMode != nil {
                            Button("Play in Test Mode", action: model.playInTestMode)
                                .help("Plays with separate, empty saves. Your own saves stay as they are.")
                        }
                        if result.reportMD != nil { Button("Report", action: model.showReport) }
                    }
                }
            }
            .fixedSize(horizontal: false, vertical: true)
        }
    }
}

struct BulletList: View {
    let title: LocalizedStringKey
    let items: [String]

    var body: some View {
        if !items.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                Text(title).font(.headline)
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(verbatim: "•").foregroundStyle(.secondary)
                        Text(verbatim: item).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .textSelection(.enabled)
        }
    }
}

/// What the converter checked after building (or could not check, or was told to skip).
struct CheckList: View {
    let checks: [ConverterCheck]

    var body: some View {
        if !checks.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                Text("Checks on this Mac").font(.headline)
                ForEach(Array(checks.enumerated()), id: \.offset) { _, check in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        mark(check.state)
                        Text(verbatim: check.message.isEmpty ? "\(check.name): \(check.state.rawValue)" : check.message)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .textSelection(.enabled)
        }
    }

    private func mark(_ state: ConverterCheck.State) -> some View {
        let (symbol, tint, label): (String, Color, LocalizedStringKey) = switch state {
        case .passed: ("checkmark.circle.fill", .green, "Passed")
        case .failed: ("exclamationmark.triangle.fill", .orange, "Failed")
        case .unavailable: ("minus.circle", .secondary, "Not available")
        case .skipped: ("minus.circle", .secondary, "Skipped")
        }
        return Image(systemName: symbol).foregroundStyle(tint).accessibilityLabel(Text(label))
    }
}
