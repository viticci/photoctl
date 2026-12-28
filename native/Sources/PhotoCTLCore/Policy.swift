/// Which commands run in the caller and which touch Photos and run in the
/// signed host. The Python client holds the same lists; a test keeps them
/// equal.
public enum CapabilityPolicy {
    public static let localCommands: Set<String> = [
        "capabilities",
        "completion",
        "doctor",
        "edit",
        "export",
        "help",
        "mark",
        "match",
        "mcp",
        "onboard",
        "permissions",
        "preview",
        "splash",
        "version",
    ]

    public static let hostedCommands: Set<String> = [
        "albums",
        "duplicates",
        "favorites",
        "folders",
        "info",
        "lookup",
        "recent",
        "resources",
        "search",
        "selection",
        "show",
        "stats",
    ]

    public static let writeCommands: Set<String> = [
        "add",
        "add-to-album",
        "create-album",
        "delete",
        "favorite",
        "import",
        "remove",
        "trash",
        "unfavorite",
        "write",
    ]

    public static func commandScopePayload() -> [String: [String]] {
        [
            "local": localCommands.sorted(),
            "hosted": hostedCommands.sorted(),
        ]
    }
}
