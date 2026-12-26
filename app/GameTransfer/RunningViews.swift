// Parts of this file come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
// (engines/unity/LICENSE).
import SwiftUI

struct ConvertingView: View {
    @ObservedObject var model: AppModel

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Converting “\(model.title)”…").font(.title2.bold()).lineLimit(3)
            ProgressSteps(model: model)
            DetailsLog(model: model)
            Spacer(minLength: 0)
        }
        .padding(24)
    }
}

/// The progress bar, what is happening now, and the way to stop it.
struct ProgressSteps: View {
    @ObservedObject var model: AppModel

    var body: some View {
        ProgressView(value: model.progress)
        HStack(alignment: .firstTextBaseline) {
            Text(verbatim: model.status)
                .foregroundStyle(.secondary)
                .lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 12)
            Button("Cancel", action: model.stop)
                .keyboardShortcut(.cancelAction)
                .disabled(model.isStopping)
        }
    }
}

/// Play Now: first getting the engine's Mac version ready, then the game is running in its own window.
struct PlayingView: View {
    @ObservedObject var model: AppModel

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if model.gameIsRunning {
                running
            } else {
                Text("Getting “\(model.title)” ready…").font(.title2.bold()).lineLimit(3)
                ProgressSteps(model: model)
            }
            DetailsLog(model: model)
            Spacer(minLength: 0)
        }
        .padding(24)
    }

    private var running: some View {
        HStack(alignment: .top, spacing: 16) {
            Image(systemName: "gamecontroller.fill")
                .font(.system(size: 34))
                .foregroundStyle(.tint)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 8) {
                Text("“\(model.title)” is running").font(.title2.bold()).lineLimit(3)
                Text("It has its own window. You can close this one; the game keeps running.")
                    .foregroundStyle(.secondary)
                if let place = model.savesPlace {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text("Saves:").font(.caption).foregroundStyle(.secondary)
                        PathText(path: place.path)
                    }
                }
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    Button(action: model.stop) {
                        if model.isStopping { Text("Stopping…") } else { Text("Stop Game") }
                    }
                    .disabled(model.isStopping)
                    Text("Closes it right away, so save in the game first.").font(.caption).foregroundStyle(.secondary)
                }
                .padding(.top, 6)
            }
            .fixedSize(horizontal: false, vertical: true)
        }
        .padding(.bottom, 8)
    }
}

/// The converter's own messages, hidden until asked for.
struct DetailsLog: View {
    @ObservedObject var model: AppModel

    var body: some View {
        DisclosureGroup("Details", isExpanded: $model.showDetails) {
            ScrollViewReader { proxy in
                ScrollView {
                    Text(verbatim: model.log.joined(separator: "\n"))
                        .font(.system(.caption, design: .monospaced))
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(8)
                    Color.clear.frame(height: 1).id("end")
                }
                .frame(minHeight: 120, maxHeight: 260)
                .background(Color(nsColor: .textBackgroundColor))
                .clipShape(RoundedRectangle(cornerRadius: 6))
                .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(Color(nsColor: .separatorColor)))
                .onAppear { proxy.scrollTo("end", anchor: .bottom) }
                .onChange(of: model.log.count) { _ in proxy.scrollTo("end", anchor: .bottom) }
            }
            .padding(.top, 6)
        }
    }
}
