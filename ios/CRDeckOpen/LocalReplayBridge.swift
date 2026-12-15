import Foundation
import Network

/// Loopback-only (127.0.0.1) tiny HTTP bridge between CRDeckOpenBroadcast (ReplayKit extension)
/// and the main CRDeckOpen app.
/// Why: free Apple ID sideloading (Sideloadly) strips App Groups and iOS often restricts LAN
/// access from broadcast extensions. Sending tiny ~8 KB HUD JPEGs over 127.0.0.1 to the main app
/// (which stays alive in background via PiP) works 100% reliably on BOTH free Apple IDs and paid certs!
final class LocalReplayBridge {
    static let port: UInt16 = 47821
    static let bridgeHeader = "X-CRDeck-Bridge"
    private let maxBodyBytes = 512 * 1024

    private let queue = DispatchQueue(label: "com.crdeckopen.localbridge", qos: .userInitiated)
    private var listener: NWListener?
    private let onHUDCrop: (Data) -> Void

    init(onHUDCrop: @escaping (Data) -> Void) {
        self.onHUDCrop = onHUDCrop
    }

    func start() {
        stop()
        guard let nwPort = NWEndpoint.Port(rawValue: Self.port) else { return }
        let params = NWParameters.tcp
        params.allowLocalEndpointReuse = true
        params.requiredLocalEndpoint = NWEndpoint.hostPort(
            host: .ipv4(.loopback),
            port: nwPort
        )

        do {
            let l = try NWListener(using: params)
            l.newConnectionHandler = { [weak self] conn in
                self?.handle(connection: conn)
            }
            l.stateUpdateHandler = { _ in }
            l.start(queue: queue)
            listener = l
        } catch {
            // Non-fatal: direct App Group path remains as fallback
        }
    }

    func stop() {
        listener?.cancel()
        listener = nil
    }

    private func handle(connection: NWConnection) {
        connection.start(queue: queue)
        receiveLoop(connection: connection, buffer: Data())
    }

    private func receiveLoop(connection: NWConnection, buffer: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { [weak self] data, _, isComplete, error in
            guard let self else {
                connection.cancel()
                return
            }
            var acc = buffer
            if let data, !data.isEmpty {
                acc.append(data)
            }
            if acc.count > self.maxBodyBytes + 8192 {
                self.sendResponse(connection: connection, status: "413 Payload Too Large", body: "TOO_LARGE")
                return
            }

            if let separatorRange = acc.range(of: Data("\r\n\r\n".utf8)) {
                let headerData = acc[..<separatorRange.lowerBound]
                let bodyStart = separatorRange.upperBound
                let headerStr = String(data: headerData, encoding: .utf8) ?? ""
                let lines = headerStr.components(separatedBy: "\r\n")
                let requestLine = lines.first ?? ""

                var contentLength = 0
                var hasBridgeHeader = false
                for line in lines.dropFirst() {
                    let lower = line.lowercased()
                    if lower.hasPrefix("content-length:") {
                        let val = line.dropFirst("content-length:".count).trimmingCharacters(in: .whitespaces)
                        contentLength = Int(val) ?? 0
                    } else if lower.hasPrefix("\(Self.bridgeHeader.lowercased()):") {
                        hasBridgeHeader = true
                    }
                }

                guard requestLine.hasPrefix("POST /hud "), hasBridgeHeader else {
                    self.sendResponse(connection: connection, status: "403 Forbidden", body: "NO")
                    return
                }
                guard contentLength > 0, contentLength <= self.maxBodyBytes else {
                    self.sendResponse(connection: connection, status: "400 Bad Request", body: "BAD_LEN")
                    return
                }

                let availableBody = acc.count - bodyStart
                if availableBody >= contentLength {
                    let jpeg = Data(acc[bodyStart..<(bodyStart + contentLength)])
                    self.sendResponse(connection: connection, status: "200 OK", body: "OK")
                    self.onHUDCrop(jpeg)
                    return
                }
            }

            if isComplete || error != nil {
                connection.cancel()
            } else {
                self.receiveLoop(connection: connection, buffer: acc)
            }
        }
    }

    private func sendResponse(connection: NWConnection, status: String, body: String) {
        let bodyData = Data(body.utf8)
        let resp = "HTTP/1.1 \(status)\r\nContent-Length: \(bodyData.count)\r\nConnection: close\r\n\r\n"
        var payload = Data(resp.utf8)
        payload.append(bodyData)
        connection.send(content: payload, completion: .contentProcessed { _ in
            connection.cancel()
        })
    }
}
