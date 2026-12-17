import Foundation
import FoundationModels

@Generable
struct MudAction {
    @Guide(description: "One short sentence: where you are, what exits or targets exist, and how to increase XP/gold.")
    var thought: String

    @Guide(description: "Single valid MUD command (no explanation), e.g. 'look', 'north', 'east', 'south', 'west', 'up', 'down', 'read sign', 'consider rat', 'kill rat', 'get all corpse', 'score', 'inventory'.")
    var command: String
}

struct TurnRecord {
    let turn: Int
    let command: String
    let output: String
}

/// Runs a sliding-window FoundationModels agent loop against a connected MUD client.
final class GameAgent {
    private let client: TelnetClient
    private let maxWindowTurns: Int
    private let turnDelaySeconds: Double
    private var history: [TurnRecord] = []
    private var latestScore: String = "Not checked yet (run 'score' early to see your level, XP, and gold)."

    private let instructions = """
    You are an autonomous player in a classic text MUD (tbaMUD).
    Your goal: explore the world, gain XP, collect gold coins, and level up.
    Rules:
    - Output exactly one valid MUD command per turn.
    - Good starter commands: 'look', 'read sign', 'score', 'inventory', 'north', 'south', 'east', 'west', 'up', 'down'.
    - Before fighting an unfamiliar NPC/monster, use 'consider <target>' or fight clearly weak ones (e.g. 'kill rat', 'kill blob').
    - After defeating a monster, use 'get all corpse' to loot gold/items.
    - If an exit is closed, try 'open <direction>' or pick another exit.
    - Avoid repeating the exact same failed command.
    """

    init(client: TelnetClient, maxWindowTurns: Int = 8, turnDelaySeconds: Double = 1.5) {
        self.client = client
        self.maxWindowTurns = maxWindowTurns
        self.turnDelaySeconds = turnDelaySeconds
    }

    func run(initialOutput: String, maxTurns: Int) async throws {
        recordTurn(turn: 0, command: "<enter game>", output: initialOutput)

        var turn = 1
        while maxTurns == 0 || turn <= maxTurns {
            let prompt = buildPrompt(nextTurn: turn)
            let session = LanguageModelSession(instructions: instructions)

            let action: MudAction
            do {
                let response = try await session.respond(to: prompt, generating: MudAction.self)
                action = response.content
            } catch {
                print("[AI ERROR turn \(turn)] \(error). Falling back to 'look'.")
                action = MudAction(thought: "Model error fallback", command: "look")
            }

            let command = sanitizeCommand(action.command)
            print("[TURN \(turn)] thought: \(action.thought)")
            print("[TURN \(turn) ->] \(command)")

            try await client.send(command)
            let serverOutput = await client.readTurn(debounceMs: 450, maxWaitMs: 3500)
            let trimmed = serverOutput.trimmingCharacters(in: .whitespacesAndNewlines)

            if !trimmed.isEmpty {
                print("[SERVER]\n\(trimmed)\n")
                if command.lowercased().hasPrefix("sc") {
                    latestScore = Self.truncate(trimmed, maxChars: 450)
                }
            }

            recordTurn(turn: turn, command: command, output: trimmed.isEmpty ? "(no output)" : trimmed)

            if turnDelaySeconds > 0 {
                try? await Task.sleep(nanoseconds: UInt64(turnDelaySeconds * 1_000_000_000))
            }
            turn += 1
        }

        print("[AGENT] Reached maxTurns (\(maxTurns)). Saving and quitting...")
        try? await client.send("save")
        _ = await client.readTurn(debounceMs: 300, maxWaitMs: 1000)
        try? await client.send("quit")
        _ = await client.readTurn(debounceMs: 300, maxWaitMs: 1000)
    }

    private func recordTurn(turn: Int, command: String, output: String) {
        history.append(TurnRecord(
            turn: turn,
            command: command,
            output: Self.truncate(output, maxChars: 450)
        ))
        if history.count > maxWindowTurns {
            history.removeFirst(history.count - maxWindowTurns)
        }
    }

    private func buildPrompt(nextTurn: Int) -> String {
        var lines: [String] = []
        lines.append("=== PINNED STATE (Turn \(nextTurn)) ===")
        lines.append("Goal: Explore, earn XP, collect gold coins, and level up.")
        lines.append("Latest Score Snapshot:\n\(latestScore)")
        lines.append("")
        lines.append("=== RECENT HISTORY (Last \(history.count) turns) ===")
        for item in history {
            lines.append("[Turn \(item.turn)] Command: \(item.command)")
            lines.append("Output:\n\(item.output)")
            lines.append("---")
        }
        lines.append("Choose your next single MUD command.")
        return lines.joined(separator: "\n")
    }

    private func sanitizeCommand(_ raw: String) -> String {
        let firstLine = raw
            .split(whereSeparator: \.isNewline)
            .first
            .map(String.init)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return firstLine.isEmpty ? "look" : firstLine
    }

    private static func truncate(_ text: String, maxChars: Int) -> String {
        guard text.count > maxChars else { return text }
        let idx = text.index(text.startIndex, offsetBy: maxChars)
        return String(text[..<idx]) + "\n...(truncated)"
    }
}
