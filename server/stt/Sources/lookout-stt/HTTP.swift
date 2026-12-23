// OpenAI's speech-to-text API, for anything that is not Tandem:
//   POST /v1/audio/transcriptions   multipart: file, language (optional), response_format json | text
//   GET  /v1/models
// One request per connection.
import CohereMetal
import Foundation
import Network

private let maxBody = 64 << 20
private let modelName = "cohere-transcribe-2.0"
private let httpQueue = DispatchQueue(label: "http", attributes: .concurrent)
nonisolated(unsafe) private var httpListener: NWListener?

func startHTTP(host: String, port: UInt16) throws {
    let params = NWParameters.tcp
    params.allowLocalEndpointReuse = true
    params.requiredLocalEndpoint = .hostPort(host: NWEndpoint.Host(host), port: NWEndpoint.Port(rawValue: port)!)
    let l = try NWListener(using: params)
    l.newConnectionHandler = { HTTPRequest($0).start() }
    l.stateUpdateHandler = { state in
        switch state {
        case .ready: log("listening on http://\(host):\(port)/v1")
        case .failed(let e): log("http listener failed: \(e)"); exit(1)
        default: break
        }
    }
    l.start(queue: httpQueue)
    httpListener = l
}

private final class HTTPRequest: @unchecked Sendable {
    let conn: NWConnection
    let queue = DispatchQueue(label: "http-request")
    var data = Data()
    var bodyStart: Int?
    var length = 0
    var method = "", path = ""
    var headers: [String: String] = [:]
    var done = false

    init(_ conn: NWConnection) { self.conn = conn }

    func start() {
        conn.start(queue: queue)
        queue.asyncAfter(deadline: .now() + 60) { [self] in if !done { done = true; conn.cancel() } }
        read()
    }

    func read() {
        conn.receive(minimumIncompleteLength: 1, maximumLength: 1 << 18) { [self] chunk, _, ended, error in
            guard !done else { return }
            if let chunk { data.append(chunk) }
            if bodyStart == nil, let end = data.range(of: Data("\r\n\r\n".utf8)) {
                parseHead(data[..<end.lowerBound])
                bodyStart = end.upperBound
                if let refused = refusal() { return refuse(refused.0, refused.1) }
                if headers["expect"]?.lowercased() == "100-continue" {
                    conn.send(content: Data("HTTP/1.1 100 Continue\r\n\r\n".utf8), completion: .contentProcessed { _ in })
                }
            }
            if let at = bodyStart, data.count - at >= length { return answer(data.subdata(in: at..<(at + length))) }
            if bodyStart == nil, data.count > 65536 { return refuse(431, "headers too large") }
            if ended || error != nil { done = true; return conn.cancel() }
            read()
        }
    }

    func parseHead(_ head: Data) {
        let lines = String(decoding: head, as: UTF8.self).components(separatedBy: "\r\n")
        let first = lines[0].split(separator: " ")
        if first.count >= 2 {
            method = String(first[0])
            path = String(first[1].split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)[0])
        }
        for line in lines.dropFirst() {
            guard let colon = line.firstIndex(of: ":") else { continue }
            headers[line[..<colon].lowercased()] = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
        }
        length = headers["content-length"].flatMap { Int($0) } ?? 0
    }

    /// Checked before the body is read. Any web page open in a browser can reach a local port: it sends Origin.
    func refusal() -> (Int, String)? {
        if headers["origin"] != nil { return (403, "requests from web pages are not accepted") }
        if let key, headers["authorization"] != "Bearer \(key)" { return (401, "wrong or missing API key") }
        if key == nil, let h = headers["host"], !["127.0.0.1", "localhost", "[::1]"].contains(where: { h == $0 || h.hasPrefix($0 + ":") }) {
            return (403, "unknown host")
        }
        if headers["transfer-encoding"] != nil { return (411, "send Content-Length") }
        return length < 0 || length > maxBody ? (413, "the file is larger than \(maxBody >> 20) MB") : nil
    }

    func answer(_ body: Data) {
        switch (method, path) {
        case ("GET", "/v1/models"):
            send(200, ["object": "list", "data": [["id": modelName, "object": "model", "owned_by": "local"]]])
        case ("POST", "/v1/audio/transcriptions"):
            transcribe(body)
        default:
            refuse(404, "unknown endpoint \(method) \(path)")
        }
    }

    func transcribe(_ body: Data) {
        guard let boundary = headers["content-type"]?.components(separatedBy: "boundary=").dropFirst().first?
            .components(separatedBy: ";")[0].trimmingCharacters(in: CharacterSet(charactersIn: "\" ")), !boundary.isEmpty
        else { return refuse(400, "send multipart/form-data") }
        let form = multipart(body, boundary)
        guard let file = form["file"], !file.data.isEmpty else { return refuse(400, "no file") }
        func field(_ name: String) -> String? {
            form[name].map { String(decoding: $0.data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines) }.flatMap { $0.isEmpty ? nil : $0 }
        }
        let format = field("response_format") ?? "json"
        guard ["json", "text"].contains(format) else { return refuse(400, "response_format must be json or text") }
        // Letters and digits only: it becomes part of a file name.
        let kind = String((file.name as NSString).pathExtension.filter { $0.isASCII && ($0.isLetter || $0.isNumber) }.prefix(8))
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("stt-\(UUID().uuidString).\(kind.isEmpty ? "wav" : kind)")
        defer { try? FileManager.default.removeItem(at: tmp) }
        let samples: [Float]
        do {
            try file.data.write(to: tmp)
            samples = try AudioLoader.load16kMono(url: tmp)
        } catch { return refuse(400, "could not read the audio: \(error.localizedDescription)") }
        let language = field("language")?.lowercased() ?? "auto"
        engineQueue.async { [self] in
            do {
                let (text, t) = try engine.transcribe(samples, mode: .clean, language: language)
                log(String(format: "http %.2f s audio in %.1f ms", Double(samples.count) / 16000, t.total * 1000))
                queue.async { format == "text" ? self.send(200, text: text + "\n") : self.send(200, ["text": text]) }
            } catch {
                queue.async { self.refuse(422, "\(error)") }
            }
        }
    }

    func refuse(_ status: Int, _ message: String) {
        send(status, ["error": ["message": message, "type": "invalid_request_error"]])
    }

    func send(_ status: Int, _ json: [String: Any]) {
        send(status, (try? JSONSerialization.data(withJSONObject: json)) ?? Data(), "application/json")
    }

    func send(_ status: Int, text: String) { send(status, Data(text.utf8), "text/plain; charset=utf-8") }

    func send(_ status: Int, _ body: Data, _ type: String) {
        guard !done else { return }
        done = true
        let head = "HTTP/1.1 \(status) \(status == 200 ? "OK" : "Error")\r\nContent-Type: \(type)\r\nContent-Length: \(body.count)\r\nConnection: close\r\n\r\n"
        conn.send(content: Data(head.utf8) + body, contentContext: .finalMessage, isComplete: true,
                  completion: .contentProcessed { [conn, queue] _ in queue.asyncAfter(deadline: .now() + 1) { conn.cancel() } })
    }
}

/// The fields of a multipart body. A boundary counts only at the start of a line, so audio bytes cannot end a part early.
func multipart(_ body: Data, _ boundary: String) -> [String: (name: String, data: Data)] {
    var out: [String: (name: String, data: Data)] = [:]
    let mark = Data("\r\n--\(boundary)".utf8), blank = Data("\r\n\r\n".utf8)
    let all = Data("\r\n".utf8) + body
    var at = all.range(of: mark)
    while let here = at, let next = all.range(of: mark, in: here.upperBound..<all.endIndex) {
        if let head = all.range(of: blank, in: here.upperBound..<next.lowerBound) {
            let text = String(decoding: all[here.upperBound..<head.lowerBound], as: UTF8.self)
            func value(_ key: String) -> String? {
                text.range(of: "[; ]\(key)=\"[^\"]*\"", options: .regularExpression).map { String(text[$0].dropFirst(key.count + 3).dropLast()) }
            }
            if let name = value("name") { out[name] = (value("filename") ?? "", all.subdata(in: head.upperBound..<next.lowerBound)) }
        }
        at = next
    }
    return out
}
