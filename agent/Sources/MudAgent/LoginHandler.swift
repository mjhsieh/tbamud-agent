import Foundation

/// Deterministically handles tbaMUD's login and first-time character creation prompts.
struct LoginHandler {
    let characterName: String
    let password: String
    let characterClass: String

    init(characterName: String, password: String, characterClass: String = "w") {
        self.characterName = characterName
        self.password = password
        self.characterClass = characterClass
    }

    /// Runs the login handshake until the character enters the game world.
    /// Returns the initial room/welcome text once in-game.
    func login(using client: TelnetClient) async throws -> String {
        var sentEnterGame = false

        for _ in 0..<25 {
            let chunk = await client.readTurn(debounceMs: 500, maxWaitMs: 4000)
            let trimmed = chunk.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty { continue }

            print("[SERVER]\n\(trimmed)\n")

            if sentEnterGame {
                return trimmed
            }

            if let reply = nextReply(for: trimmed) {
                if reply == "1" && trimmed.contains("Make your choice:") {
                    sentEnterGame = true
                }
                let shown = (trimmed.contains("password") || trimmed.contains("Password:")) ? "********" : reply
                print("[LOGIN ->] \(shown)")
                try await client.send(reply)
            }
        }

        throw NSError(domain: "LoginHandler", code: 1, userInfo: [
            NSLocalizedDescriptionKey: "Exceeded maximum login steps without entering the game."
        ])
    }

    private func nextReply(for text: String) -> String? {
        if text.contains("By what name do you wish to be known?") {
            return characterName
        }
        if text.contains("Did I get that right") {
            return "y"
        }
        if text.contains("Give me a password for") || text.contains("Password:") {
            return password
        }
        if text.contains("Please retype password:") {
            return password
        }
        if text.contains("What is your sex") || text.contains("What IS your sex") {
            return "m"
        }
        if text.contains("Class:") {
            return characterClass
        }
        if text.contains("*** PRESS RETURN:") {
            return ""
        }
        if text.contains("Make your choice:") {
            return "1"
        }
        return nil
    }
}
