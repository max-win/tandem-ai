// lookout-stt: keeps Cohere Transcribe 2.0 loaded and warm, and transcribes speech streamed over a WebSocket.
//
// Protocol (one utterance at a time per connection; the connection is reused for the next one):
//   client -> {"type":"start","rate":24000,"language":"auto","partials":false}
//   client -> binary frames: PCM16 little-endian mono at `rate`
//   client -> {"type":"end"}      server -> {"type":"final","text":...,"audio_s":...,"timing_ms":{...}}
//   client -> {"type":"cancel"}   drops the audio
//   client -> {"type":"ping"}     server -> {"type":"pong"}
//   server -> {"type":"partial","text":...} every ~0.5 s while audio arrives, if partials were asked for
//   server -> {"type":"error","message":...}
// The same model also answers OpenAI's POST /v1/audio/transcriptions, on the next port (HTTP.swift).
//
// Settings (environment):
//   COHERE_METAL_DIR       the exported model
//   LOOKOUT_STT_HOST       default 127.0.0.1; another address needs a key
//   LOOKOUT_STT_PORT       default 8093 (WebSocket); HTTP is on the port after it
//   LOOKOUT_STT_KEY_FILE   a file with a key: clients then send "Authorization: Bearer <key>"
import CohereMetal
import Foundation
import Network

setvbuf(stdout, nil, _IOLBF, 0)
func log(_ s: String) { print("\(ISO8601DateFormatter().string(from: Date())) \(s)") }

let env = ProcessInfo.processInfo.environment
let host = env["LOOKOUT_STT_HOST"] ?? "127.0.0.1"
let port = UInt16(env["LOOKOUT_STT_PORT"] ?? "8093")!
let modelDir = env["COHERE_METAL_DIR"] ?? NSString(string: "~/.cache/cohere-metal/nano").expandingTildeInPath
let key: String? = {
    guard let file = env["LOOKOUT_STT_KEY_FILE"], !file.isEmpty else { return nil }
    let path = NSString(string: file).expandingTildeInPath
    let k = (try? String(contentsOfFile: path, encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines)
    return (k?.isEmpty ?? true) ? nil : k
}()
let maxSeconds = 120.0
if key == nil, !["127.0.0.1", "::1", "localhost"].contains(host) {
    log("refusing to listen on \(host) without a key: set LOOKOUT_STT_KEY_FILE to a file that holds one")
    exit(2)
}

// MARK: engine: one serial queue owns it
let engineQueue = DispatchQueue(label: "engine", qos: .userInteractive)
let t0 = Date()
let engine = try Engine(folder: URL(fileURLWithPath: modelDir, isDirectory: true))
log(String(format: "model %@ loaded in %.2f s", modelDir, Date().timeIntervalSince(t0)))
_ = try engine.transcribe([Float](repeating: 0.01, count: 16000), mode: .clean, language: "en")
try engine.keepWarm()

/// When audio last arrived from any client. Guarded by `lastAudioLock`.
let lastAudioLock = NSLock()
nonisolated(unsafe) var lastAudioAt = Date.distantPast
func touchAudio() { lastAudioLock.lock(); lastAudioAt = Date(); lastAudioLock.unlock() }
func secondsSinceAudio() -> Double {
    lastAudioLock.lock(); defer { lastAudioLock.unlock() }
    return Date().timeIntervalSince(lastAudioAt)
}

// The GPU lowers its clocks after a few idle seconds, and the first clip after that is several times slower. While
// someone speaks the model runs on silence every 200 ms, so the final transcription is fast; when idle, every 20 s
// keeps the model's memory resident.
let warmTimer = DispatchSource.makeTimerSource(queue: engineQueue)
nonisolated(unsafe) var lastWarm = Date()
warmTimer.schedule(deadline: .now() + 0.2, repeating: 0.2, leeway: .milliseconds(20))
warmTimer.setEventHandler {
    let speaking = secondsSinceAudio() < 0.6
    guard speaking || Date().timeIntervalSince(lastWarm) > 20 else { return }
    lastWarm = Date()
    do { try engine.keepWarm() } catch { log("keepWarm failed: \(error)") }
}
warmTimer.resume()

// MARK: audio
func resampled(_ x: [Float], from rate: Int) -> [Float] {
    guard rate != 16000, x.count > 1 else { return x }
    var src = x
    if rate > 16000 {  // a short box filter before decimating, so the speech band does not alias
        let w = max(1, Int((Double(rate) / 16000).rounded()))
        if w > 1 {
            var acc: Float = 0
            src = [Float](repeating: 0, count: x.count)
            for i in 0..<x.count {
                acc += x[i]
                if i >= w { acc -= x[i - w] }
                src[i] = acc / Float(min(i + 1, w))
            }
        }
    }
    let step = Double(rate) / 16000
    let n = Int(Double(src.count) / step)
    var out = [Float](repeating: 0, count: n)
    for i in 0..<n {
        let p = Double(i) * step
        let j = Int(p), f = Float(p - Double(j))
        out[i] = j + 1 < src.count ? src[j] * (1 - f) + src[j + 1] * f : src[j]
    }
    return out
}

// MARK: connections
final class Session {
    let conn: NWConnection
    let queue: DispatchQueue
    var rate = 16000
    var language = "auto"
    var partials = false
    var samples: [Float] = []
    var generation = 0          // bumps on start/cancel so stale partials are dropped
    var partialPending = false
    var lastPartialAt = Date.distantPast
    var lastPartialCount = 0

    init(_ conn: NWConnection, id: Int) {
        self.conn = conn
        queue = DispatchQueue(label: "conn\(id)")
    }

    func start() {
        conn.stateUpdateHandler = { [weak self] state in
            switch state {
            case .failed(let e): log("connection failed: \(e)"); self?.conn.cancel()
            default: break
            }
        }
        conn.start(queue: queue)
        receive()
    }

    func receive() {
        conn.receiveMessage { [weak self] data, context, _, error in
            guard let self else { return }
            if let error { log("receive: \(error)"); self.conn.cancel(); return }
            let md = context?.protocolMetadata(definition: NWProtocolWebSocket.definition) as? NWProtocolWebSocket.Metadata
            switch md?.opcode {
            case .binary?: if let data { self.audio(data) }
            case .text?: if let data { self.control(data) }
            case .close?: self.conn.cancel(); return
            default: break
            }
            self.receive()
        }
    }

    func audio(_ data: Data) {
        touchAudio()
        guard Double(samples.count) / Double(rate) < maxSeconds else { return }
        data.withUnsafeBytes { raw in
            let s = raw.bindMemory(to: Int16.self)
            samples.reserveCapacity(samples.count + s.count)
            for v in s { samples.append(Float(Int16(littleEndian: v)) / 32768) }
        }
        if partials, !partialPending, Date().timeIntervalSince(lastPartialAt) > 0.5,
           samples.count - lastPartialCount > rate / 4 {
            partialPending = true
            lastPartialAt = Date()
            lastPartialCount = samples.count
            let snap = samples, r = rate, lang = language, gen = generation
            engineQueue.async {
                let text = (try? engine.transcribe(resampled(snap, from: r), mode: .clean, language: lang).text) ?? ""
                self.queue.async {
                    self.partialPending = false
                    if gen == self.generation, !text.isEmpty { self.send(["type": "partial", "text": text]) }
                }
            }
        }
    }

    func control(_ data: Data) {
        guard let msg = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let type = msg["type"] as? String else { return send(["type": "error", "message": "bad message"]) }
        switch type {
        case "start":
            generation += 1
            samples.removeAll(keepingCapacity: true)
            lastPartialCount = 0
            rate = (msg["rate"] as? Int).map { min(max($0, 8000), 96000) } ?? 16000
            language = (msg["language"] as? String)?.lowercased() ?? "auto"
            partials = msg["partials"] as? Bool ?? false
            touchAudio()
        case "end":
            generation += 1
            let snap = samples, r = rate, lang = language
            samples.removeAll(keepingCapacity: true)
            let tq = Date()
            engineQueue.async {
                let waited = Date().timeIntervalSince(tq)
                do {
                    let audio = resampled(snap, from: r)
                    let (text, t) = try engine.transcribe(audio, mode: .clean, language: lang)
                    let out: [String: Any] = [
                        "type": "final", "text": text, "audio_s": Double(audio.count) / 16000,
                        "timing_ms": ["total": t.total * 1000, "encoder": t.encoder * 1000,
                                      "decoder": t.decoder * 1000, "queued": waited * 1000],
                    ]
                    log(String(format: "final %.2f s audio in %.1f ms (+%.1f queued): %@", Double(audio.count) / 16000,
                               t.total * 1000, waited * 1000, String(text.prefix(60))))
                    self.queue.async { self.send(out) }
                } catch {
                    self.queue.async { self.send(["type": "error", "message": "\(error)"]) }
                }
            }
        case "cancel":
            generation += 1
            samples.removeAll(keepingCapacity: true)
        case "ping":
            send(["type": "pong"])
        default:
            send(["type": "error", "message": "unknown type \(type)"])
        }
    }

    func send(_ obj: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: obj) else { return }
        let md = NWProtocolWebSocket.Metadata(opcode: .text)
        let ctx = NWConnection.ContentContext(identifier: "msg", metadata: [md])
        conn.send(content: data, contentContext: ctx, isComplete: true, completion: .contentProcessed { _ in })
    }
}

let listenQueue = DispatchQueue(label: "listener")
let ws = NWProtocolWebSocket.Options()
ws.autoReplyPing = true
ws.maximumMessageSize = 8 << 20
ws.setClientRequestHandler(listenQueue) { _, headers in
    let auth = headers.first { $0.name.lowercased() == "authorization" }?.value
    let ok = key == nil || auth == "Bearer \(key!)"
    if !ok { log("rejected a client without the key") }
    return NWProtocolWebSocket.Response(status: ok ? .accept : .reject, subprotocol: nil, additionalHeaders: nil)
}
let params = NWParameters.tcp
(params.defaultProtocolStack.transportProtocol as? NWProtocolTCP.Options)?.noDelay = true
params.defaultProtocolStack.applicationProtocols.insert(ws, at: 0)
params.allowLocalEndpointReuse = true
params.requiredLocalEndpoint = .hostPort(host: NWEndpoint.Host(host), port: NWEndpoint.Port(rawValue: port)!)
let listener = try NWListener(using: params)
nonisolated(unsafe) var sessions: [ObjectIdentifier: Session] = [:]
nonisolated(unsafe) var nextId = 0
listener.newConnectionHandler = { conn in
    nextId += 1
    let s = Session(conn, id: nextId)
    sessions[ObjectIdentifier(conn)] = s
    s.start()
    let handler = conn.stateUpdateHandler
    conn.stateUpdateHandler = { state in
        handler?(state)
        if case .cancelled = state { listenQueue.async { sessions[ObjectIdentifier(conn)] = nil } }
    }
}
listener.stateUpdateHandler = { state in
    switch state {
    case .ready: log("listening on ws://\(host):\(port)")
    case .failed(let e): log("listener failed: \(e)"); exit(1)
    default: break
    }
}
listener.start(queue: listenQueue)
try startHTTP(host: host, port: port + 1)
dispatchMain()
