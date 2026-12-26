import AppKit
import SwiftUI

/// What the app speaks. The raw value is the name of the .lproj folder, and what the converter gets as GAMETRANSFER_LANG.
enum Language: String, CaseIterable {
    case english = "en", chinese = "zh-Hans"

    /// Each language by its own name: it has to be found in a window that is in the other one.
    var name: String {
        switch self {
        case .english: return "English"
        case .chinese: return "简体中文"
        }
    }

    /// The app's texts in this language, whatever the window speaks.
    var texts: Bundle { Bundle.main.url(forResource: rawValue, withExtension: "lproj").flatMap(Bundle.init(url:)) ?? .main }

    /// The one macOS takes for these preferences: "zh-Hans-US", as System Settings writes it, is Chinese too.
    static func best(for preferences: [String]) -> Language {
        Bundle.preferredLocalizations(from: allCases.map(\.rawValue), forPreferences: preferences).first
            .flatMap(Language.init) ?? .english
    }
}

/// The language the user chose for this app. It is the entry "AppleLanguages" in the app's own settings, the same one that
/// System Settings > General > Language & Region > Applications changes. macOS reads it only when the app starts.
struct LanguageSetting {
    private static let key = "AppleLanguages"

    let defaults: UserDefaults
    let domain: String  // the name of `defaults`: the app's identifier, or the path of a settings file

    /// nil: the system's language.
    var choice: Language? {
        get { Self.preferences(in: domain).map(Language.best) }
        nonmutating set {
            if let newValue { defaults.set([newValue.rawValue], forKey: Self.key) } else { defaults.removeObject(forKey: Self.key) }
        }
    }

    /// What the window speaks after the next start.
    var next: Language { choice ?? .best(for: Self.preferences(in: UserDefaults.globalDomain) ?? []) }

    /// The entry of these settings only: a normal lookup goes on to the system's languages, and never finds nothing.
    private static func preferences(in domain: String) -> [String]? {
        let list = UserDefaults.standard.persistentDomain(forName: domain)?[key] as? [String]
        return list?.isEmpty == true ? nil : list
    }
}

/// Game Transfer > Language.
struct LanguageMenu: View {
    @ObservedObject var model: AppModel

    var body: some View {
        Picker("Language", selection: Binding(get: { model.language }, set: { model.chooseLanguage($0) })) {
            Text("System Default").tag(Language?.none)
            Divider()
            ForEach(Language.allCases, id: \.self) { Text(verbatim: $0.name).tag(Language?.some($0)) }
        }
    }
}
