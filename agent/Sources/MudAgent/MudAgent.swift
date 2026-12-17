import Foundation
import FoundationModels

@main
struct MudAgent {
    static func main() async {
        let config = Config.fromArguments(CommandLine.arguments)

        guard SystemLanguageModel.default.availability == .available else {
            fputs("Error: Apple FoundationModels is not available on this system (\(SystemLanguageModel.default.availability)).\n", stderr)
            exit(1)
        }

        print("Connecting to \(config.host):\(config.port) as \(config.name) (maxTurns=\(config.maxTurns))...")
        let client = TelnetClient(host: config.host, port: config.port)

        do {
            try await client.connect()
            let loginHandler = LoginHandler(
                characterName: config.name,
                password: config.password,
                characterClass: config.characterClass
            )
            let initialOutput = try await loginHandler.login(using: client)
            let agent = GameAgent(
                client: client,
                maxWindowTurns: config.windowSize,
                turnDelaySeconds: config.delaySeconds
            )
            try await agent.run(initialOutput: initialOutput, maxTurns: config.maxTurns)
        } catch {
            fputs("Agent exited with error: \(error)\n", stderr)
            client.close()
            exit(1)
        }

        client.close()
    }
}

private struct Config {
    var host = "127.0.0.1"
    var port: UInt16 = 4000
    var name = "AppleBot"
    var password = "botpass1"
    var characterClass = "w"
    var maxTurns = 15
    var windowSize = 8
    var delaySeconds = 1.5

    static func fromArguments(_ args: [String]) -> Config {
        var cfg = Config()
        var i = 1
        while i < args.count {
            let arg = args[i]
            let next = i + 1 < args.count ? args[i + 1] : nil
            switch arg {
            case "--host":
                if let next { cfg.host = next; i += 1 }
            case "--port":
                if let next, let p = UInt16(next) { cfg.port = p; i += 1 }
            case "--name":
                if let next { cfg.name = next; i += 1 }
            case "--password":
                if let next { cfg.password = next; i += 1 }
            case "--class":
                if let next { cfg.characterClass = next; i += 1 }
            case "--turns":
                if let next, let t = Int(next) { cfg.maxTurns = t; i += 1 }
            case "--window":
                if let next, let w = Int(next) { cfg.windowSize = w; i += 1 }
            case "--delay":
                if let next, let d = Double(next) { cfg.delaySeconds = d; i += 1 }
            default:
                break
            }
            i += 1
        }
        return cfg
    }
}
