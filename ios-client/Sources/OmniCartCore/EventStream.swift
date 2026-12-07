import Foundation

struct EventStream {
    struct Frame: Equatable {
        let name: String
        let data: String
    }

    private var name = "message"
    private var data: [String] = []

    mutating func read(_ line: String) -> Frame? {
        if line.isEmpty { return finish() }
        if let colon = line.firstIndex(of: ":") {
            let field = line[..<colon]
            var value = line[line.index(after: colon)...]
            if value.first == " " { value.removeFirst() }
            if field == "event" { name = String(value) }
            if field == "data" { data.append(String(value)) }
        }
        return nil
    }

    mutating func finish() -> Frame? {
        defer {
            name = "message"
            data.removeAll(keepingCapacity: true)
        }
        guard !data.isEmpty else { return nil }
        return Frame(name: name, data: data.joined(separator: "\n"))
    }
}

public enum ChatEvent {
    case stage(String)
    case token(String)
    case result(ChatResult)
    case cartChanged
}
