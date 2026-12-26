import Foundation

/// JSON from the converter, read leniently: a field that is missing or has another type than expected is nil, and the
/// rest still counts. So a newer converter can't make a whole answer disappear.
struct JSON {
    private let value: Any?

    private init(_ value: Any?) { self.value = value }

    /// nil when `data` isn't one JSON object.
    init?(object data: Data) {
        guard let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return nil }
        value = object
    }

    subscript(key: String) -> JSON { JSON((value as? [String: Any])?[key]) }

    var isObject: Bool { value is [String: Any] }
    var string: String? { value as? String }
    var bool: Bool? { value as? Bool }
    var int: Int? { value as? Int }
    var double: Double? { value as? Double }
    var array: [JSON] { (value as? [Any] ?? []).map { JSON($0) } }
    var strings: [String] { array.compactMap(\.string) }
}
