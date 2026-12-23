import AVFoundation
import CoreAudio
import Foundation

/// Converts any PCM buffer to 24 kHz mono 16-bit little-endian samples.
public final class PCMConverter {
    public static let outputFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 24_000, channels: 1, interleaved: true)!
    let converter: AVAudioConverter

    public init?(from input: AVAudioFormat) {
        guard let c = AVAudioConverter(from: input, to: Self.outputFormat) else { return nil }
        converter = c
    }

    public func convert(_ buffer: AVAudioPCMBuffer) -> [Int16] {
        let ratio = Self.outputFormat.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio + 32)
        guard let out = AVAudioPCMBuffer(pcmFormat: Self.outputFormat, frameCapacity: capacity) else { return [] }
        var fed = false
        var err: NSError?
        converter.convert(to: out, error: &err) { _, status in
            if fed {
                status.pointee = .noDataNow
                return nil
            }
            fed = true
            status.pointee = .haveData
            return buffer
        }
        guard err == nil, let p = out.int16ChannelData else { return [] }
        return Array(UnsafeBufferPointer(start: p[0], count: Int(out.frameLength)))
    }
}

/// Collects samples and emits fixed-size chunks (default 40 ms at 24 kHz).
public struct PCMChunker {
    public let samplesPerChunk: Int
    var pending: [Int16] = []

    public init(chunkMs: Int = 40, sampleRate: Int = 24_000) {
        precondition((20...40).contains(chunkMs), "chunks are 20-40 ms")
        samplesPerChunk = sampleRate * chunkMs / 1000
    }

    /// Little-endian PCM16 chunks ready to send.
    public mutating func push(_ samples: [Int16]) -> [Data] {
        pending += samples
        var out: [Data] = []
        while pending.count >= samplesPerChunk {
            let chunk = pending.prefix(samplesPerChunk)
            pending.removeFirst(samplesPerChunk)
            out.append(Self.littleEndian(Array(chunk)))
        }
        return out
    }

    public mutating func flush() -> Data? {
        guard !pending.isEmpty else { return nil }
        defer { pending.removeAll() }
        return Self.littleEndian(pending)
    }

    public static func littleEndian(_ s: [Int16]) -> Data {
        var d = Data(capacity: s.count * 2)
        for v in s {
            let u = UInt16(bitPattern: v)
            d.append(UInt8(u & 0xFF))
            d.append(UInt8(u >> 8))
        }
        return d
    }
}

/// RMS level in 0...1 (dBFS -50...0 mapped linearly), drives the listening rings.
public enum AudioLevel {
    public static func rms(_ s: [Int16]) -> Double {
        guard !s.isEmpty else { return 0 }
        var sum = 0.0
        for v in s { let f = Double(v) / 32768; sum += f * f }
        return (sum / Double(s.count)).squareRoot()
    }

    public static func level(_ s: [Int16]) -> Double {
        let r = rms(s)
        guard r > 0 else { return 0 }
        let db = 20 * log10(r)
        return min(1, max(0, (db + 50) / 50))
    }
}

/// An input device, as Core Audio lists it.
public struct MicDevice: Identifiable, Equatable, Sendable {
    public let uid: String
    public let name: String
    public var id: String { uid }
    let device: AudioDeviceID

    static func property(_ id: AudioObjectID, _ selector: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> String? {
        var a = AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
        var out: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        guard AudioObjectGetPropertyData(id, &a, 0, nil, &size, &out) == noErr else { return nil }
        return out?.takeRetainedValue() as String?
    }

    /// Every connected device with an input, without the private aggregates macOS
    /// makes for voice processing.
    public static func all() -> [MicDevice] {
        var a = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDevices, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        let system = AudioObjectID(kAudioObjectSystemObject)
        guard AudioObjectGetPropertyDataSize(system, &a, 0, nil, &size) == noErr else { return [] }
        var ids = [AudioDeviceID](repeating: 0, count: Int(size) / MemoryLayout<AudioDeviceID>.size)
        guard AudioObjectGetPropertyData(system, &a, 0, nil, &size, &ids) == noErr else { return [] }
        return ids.compactMap { id in
            var s = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreams, mScope: kAudioObjectPropertyScopeInput, mElement: kAudioObjectPropertyElementMain)
            var n: UInt32 = 0
            guard AudioObjectGetPropertyDataSize(id, &s, 0, nil, &n) == noErr, n > 0,
                  let uid = property(id, kAudioDevicePropertyDeviceUID), let name = property(id, kAudioObjectPropertyName),
                  !uid.hasPrefix("CADefaultDeviceAggregate"), !uid.hasPrefix("VPAUAggregate") else { return nil }
            return MicDevice(uid: uid, name: name, device: id)
        }
    }
}

/// The microphone's audio engine. It runs with macOS voice processing, which
/// cancels what the Mac itself plays (a video, a spoken commentary) out of what
/// the mic hears, so it is not taken for you talking.
public final class MicEngine: @unchecked Sendable {
    public static let shared = MicEngine()

    let engine = AVAudioEngine()
    let lock = NSLock()
    var micOpen = false
    var processing = false   // voice processing is on
    /// The input device to use; nil, or one that is not connected, means the system default.
    public var deviceUID: String?
    /// Called on main when macOS changes the audio setup under the engine (device
    /// plugged or unplugged, default device changed, sample rate changed).
    public var onConfigChange: (() -> Void)?

    init() {
        NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main) { [weak self] _ in
            self?.onConfigChange?()
        }
    }

    /// Close and reopen the mic from scratch, voice processing included: the way
    /// out of a stalled tap or a device that changed under the engine.
    public func restartMic(_ tap: @escaping (AVAudioPCMBuffer) -> Void) throws {
        lock.withLock {
            if micOpen { engine.inputNode.removeTap(onBus: 0) }
            micOpen = false
            engine.stop()
            if processing { try? engine.inputNode.setVoiceProcessingEnabled(false) }
            processing = false
        }
        try startMic(tap)
    }

    /// Opens the mic with echo cancellation; `tap` gets mono buffers on an audio thread.
    public func startMic(_ tap: @escaping (AVAudioPCMBuffer) -> Void) throws {
        try lock.withLock {
            guard !micOpen else { return }
            try configure()
            let input = engine.inputNode
            let rate = input.outputFormat(forBus: 0).sampleRate
            // Voice processing can expose a multichannel aggregate: ask for its mono voice stream.
            guard rate > 0, let mono = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: rate, channels: 1, interleaved: false)
            else { throw AudioError("no usable microphone") }
            input.installTap(onBus: 0, bufferSize: 1024, format: mono) { buf, _ in tap(buf) }
            micOpen = true
            do { try startEngine() } catch {
                input.removeTap(onBus: 0)
                micOpen = false
                throw error
            }
        }
    }

    public func stopMic() {
        lock.withLock {
            guard micOpen else { return }
            engine.inputNode.removeTap(onBus: 0)
            micOpen = false
            engine.stop()
        }
    }

    // Callers hold `lock`.
    func configure() throws {
        if engine.isRunning { engine.stop() }
        if !processing {
            try engine.inputNode.setVoiceProcessingEnabled(true)
            processing = true
            try pickDevice()
        }
        engine.inputNode.voiceProcessingOtherAudioDuckingConfiguration =
            AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: true, duckingLevel: .min)
        let rate = engine.outputNode.inputFormat(forBus: 0).sampleRate
        if rate > 0, let mono = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: rate, channels: 1, interleaved: false) {
            engine.connect(engine.mainMixerNode, to: engine.outputNode, format: mono)
        }
    }

    /// Point the voice-processing unit's input (element 1) at the chosen device.
    func pickDevice() throws {
        guard let uid = deviceUID, let mic = MicDevice.all().first(where: { $0.uid == uid }), let unit = engine.inputNode.audioUnit else { return }
        var id = mic.device
        let err = AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 1, &id, UInt32(MemoryLayout<AudioDeviceID>.size))
        if err != noErr { throw AudioError("could not switch to \(mic.name) (\(err))") }
    }

    func startEngine() throws {
        engine.prepare()
        try engine.start()
    }
}

public struct AudioError: Error, CustomStringConvertible {
    public let description: String
    public init(_ d: String) { description = d }
}

/// Microphone -> 24 kHz mono PCM16 chunks. Nothing starts it but the user.
/// Once started it stays on until `stop()`: if the tap goes quiet (no buffers for
/// `stallAfter` seconds), the audio device changes, or the Mac wakes from sleep
/// (`recover`), it reopens the mic by itself, retrying until it works.
public final class MicStreamer {
    var converter: PCMConverter?
    var chunker = PCMChunker()
    public var onChunk: ((Data) -> Void)?
    public var onLevel: ((Double) -> Void)?
    /// Told about each recovery, for the log: (why, ok).
    public var onRecover: ((String, Bool) -> Void)?
    public private(set) var running = false
    public var stallAfter: TimeInterval = 3
    let clock = NSLock()
    var lastAudio = Date()
    var openedAt = Date()
    var watchdog: Timer?

    public init() {}

    public static var permission: AVAuthorizationStatus { AVCaptureDevice.authorizationStatus(for: .audio) }

    public func start() throws {
        guard !running else { return }
        converter = nil   // the input format may change with voice processing
        try MicEngine.shared.startMic { [weak self] buf in self?.handle(buf) }
        running = true
        stamp(opened: true)
        MicEngine.shared.onConfigChange = { [weak self] in
            guard let self, self.running else { return }
            // Turning voice processing on can itself announce a change: ignore that one.
            guard Date().timeIntervalSince(self.openedAt) > 1.5 else { return }
            self.recover("audio device changed")
        }
        watchdog?.invalidate()
        let t = Timer(timeInterval: 1, repeats: true) { [weak self] _ in self?.tick() }
        RunLoop.main.add(t, forMode: .common)
        watchdog = t
    }

    public func stop() {
        guard running else { return }
        watchdog?.invalidate()
        watchdog = nil
        MicEngine.shared.onConfigChange = nil
        MicEngine.shared.stopMic()
        running = false
        if let tail = chunker.flush() { onChunk?(tail) }
    }

    /// Reopen the mic if it is meant to be on. Safe to call any time.
    public func recover(_ why: String) {
        guard running else { return }
        // No converter reset here: the tap thread may still be in handle(); it
        // rebuilds the converter itself when the input format changes.
        stamp(opened: true)  // spaces out retries: the next try is `stallAfter` away
        do {
            try MicEngine.shared.restartMic { [weak self] buf in self?.handle(buf) }
            onRecover?(why, true)
        } catch {
            onRecover?("\(why): \(error)", false)
        }
    }

    func tick() {
        guard running else { return }
        let quiet = clock.withLock { Date().timeIntervalSince(lastAudio) }
        if quiet > stallAfter { recover("no audio for \(Int(quiet)) s") }
    }

    func stamp(opened: Bool = false) {
        clock.withLock {
            lastAudio = Date()
            if opened { openedAt = lastAudio }
        }
    }

    /// Public so tests can feed generated buffers without a microphone.
    public func handle(_ buf: AVAudioPCMBuffer) {
        stamp()
        if converter == nil || converter?.converter.inputFormat != buf.format { converter = PCMConverter(from: buf.format) }
        guard let samples = converter?.convert(buf), !samples.isEmpty else { return }
        onLevel?(AudioLevel.level(samples))
        for c in chunker.push(samples) { onChunk?(c) }
    }
}
