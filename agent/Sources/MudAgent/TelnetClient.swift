import Foundation
import Network

/// Minimal TCP/Telnet client that strips Telnet IAC negotiation bytes and ANSI escape codes,
/// and batches incoming server output using a short silence debounce.
final class TelnetClient: @unchecked Sendable {
    private let connection: NWConnection
    private let queue = DispatchQueue(label: "mud.telnet.client")
    private let lock = NSLock()
    private var buffer = Data()
    private var isClosed = false
    private var inSubnegotiation = false

    init(host: String, port: UInt16) {
        let nwHost = NWEndpoint.Host(host)
        let nwPort = NWEndpoint.Port(rawValue: port)!
        self.connection = NWConnection(host: nwHost, port: nwPort, using: .tcp)
    }

    func connect() async throws {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            let resumed = LockedFlag()
            connection.stateUpdateHandler = { state in
                switch state {
                case .ready:
                    if resumed.setIfFalse() {
                        continuation.resume()
                    }
                case .failed(let error):
                    if resumed.setIfFalse() {
                        continuation.resume(throwing: error)
                    }
                case .cancelled:
                    if resumed.setIfFalse() {
                        continuation.resume(throwing: CancellationError())
                    }
                default:
                    break
                }
            }
            connection.start(queue: queue)
        }
        startReceiving()
    }

    func close() {
        lock.lock()
        isClosed = true
        lock.unlock()
        connection.cancel()
    }

    func send(_ line: String) async throws {
        let payload = Data((line + "\r\n").utf8)
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            connection.send(content: payload, completion: .contentProcessed { error in
                if let error {
                    continuation.resume(throwing: error)
                } else {
                    continuation.resume()
                }
            })
        }
    }

    /// Reads buffered server text, waiting until `debounceMs` of quiet after the last byte
    /// (up to `maxWaitMs` total if the stream stays busy).
    func readTurn(debounceMs: UInt64 = 450, maxWaitMs: UInt64 = 4000) async -> String {
        let start = DispatchTime.now().uptimeNanoseconds
        var lastDataTime: UInt64?
        var lastLen = 0

        while true {
            let currentLen = bufferedCount()
            let now = DispatchTime.now().uptimeNanoseconds

            if currentLen > 0 {
                if currentLen != lastLen {
                    lastLen = currentLen
                    lastDataTime = now
                } else if let last = lastDataTime, (now - last) >= debounceMs * 1_000_000 {
                    break
                }
            }

            if (now - start) >= maxWaitMs * 1_000_000 {
                break
            }
            if checkClosed() && currentLen == 0 {
                break
            }

            try? await Task.sleep(nanoseconds: 50_000_000) // 50ms poll
        }

        let raw = drainBuffer()
        let text = String(data: raw, encoding: .utf8) ?? String(decoding: raw, as: UTF8.self)
        return Self.stripANSI(text).replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "")
    }

    private func startReceiving() {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 8192) { [weak self] data, _, isComplete, error in
            guard let self else { return }
            if let data, !data.isEmpty {
                let cleaned = self.stripTelnetIAC(data)
                self.lock.lock()
                self.buffer.append(cleaned)
                self.lock.unlock()
            }
            if isComplete || error != nil {
                self.lock.lock()
                self.isClosed = true
                self.lock.unlock()
                return
            }
            self.startReceiving()
        }
    }

    private func bufferedCount() -> Int {
        lock.lock()
        defer { lock.unlock() }
        return buffer.count
    }

    private func checkClosed() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return isClosed
    }

    private func drainBuffer() -> Data {
        lock.lock()
        defer { lock.unlock() }
        let out = buffer
        buffer.removeAll(keepingCapacity: true)
        return out
    }

    /// Strips Telnet IAC (0xFF) command/option sequences from incoming bytes.
    private func stripTelnetIAC(_ data: Data) -> Data {
        var out = Data()
        out.reserveCapacity(data.count)
        var i = data.startIndex
        while i < data.endIndex {
            let b = data[i]
            if inSubnegotiation {
                if b == 0xFF, i + 1 < data.endIndex, data[i + 1] == 0xF0 {
                    inSubnegotiation = false
                    i += 2
                } else {
                    i += 1
                }
                continue
            }
            if b == 0xFF {
                guard i + 1 < data.endIndex else { break }
                let cmd = data[i + 1]
                if cmd == 0xFA { // SB (subnegotiation begin)
                    inSubnegotiation = true
                    i += 2
                } else if cmd >= 0xFB && cmd <= 0xFE { // WILL/WONT/DO/DONT + 1 option byte
                    i += min(3, data.endIndex - i)
                } else if cmd == 0xFF { // Escaped 0xFF literal
                    out.append(0xFF)
                    i += 2
                } else {
                    i += 2
                }
            } else {
                out.append(b)
                i += 1
            }
        }
        return out
    }

    private static func stripANSI(_ text: String) -> String {
        text.replacingOccurrences(
            of: #"\x1B\[[0-9;?]*[ -/]*[@-~]"#,
            with: "",
            options: .regularExpression
        )
    }
}

private final class LockedFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var value = false

    func setIfFalse() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        if value { return false }
        value = true
        return true
    }
}
