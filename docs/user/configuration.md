---
title: Configuration Guide
created: 2026-01-17
updated: 2026-11-30
status: active
tags: [user, configuration, customization]
---

# Configuration Guide

CADE uses TOML configuration files for customizing appearance, keybindings, and behavior. Configuration is split across three files for clarity and modularity.

## Configuration Files

| File | Purpose |
|------|---------|
| `appearance.toml` | Colors, fonts, terminal settings |
| `keybindings.toml` | Keyboard shortcuts and prefix key |
| `behavior.toml` | Session, file tree, and layout defaults |

## Configuration Locations

Configuration files are loaded in order, with later sources overriding earlier ones:

1. **Hardcoded defaults** - Built into CADE
2. **User config** - Personal settings that apply everywhere
3. **Project config** - Project-specific overrides

### User Config Directory

| Platform | Location |
|----------|----------|
| Linux/macOS | `~/.config/cade/` |
| Windows | `%APPDATA%\cade\` |

### Project Config Directory

Place a `.cade/` folder in your project root for project-specific settings. These override your user config.

```
my-project/
├── .cade/
│   ├── appearance.toml
│   ├── keybindings.toml
│   └── behavior.toml
└── src/
```

## appearance.toml

Customize the visual appearance of CADE.

### Colors

Override any CSS color variable. Uses the badwolf color scheme by default.

```toml
[colors]
# Background colors
bg-primary = "#1c1b1a"
bg-secondary = "#242321"
bg-tertiary = "#35322d"
bg-hover = "#45413b"
bg-selected = "#45413b"

# Text colors
text-primary = "#f8f6f2"
text-secondary = "#d9cec3"
text-muted = "#857f78"

# Accent colors
accent-blue = "#0a9dff"
accent-green = "#aeee00"
accent-orange = "#ffa724"
accent-yellow = "#fade3e"
accent-purple = "#ff9eb8"
accent-red = "#ff2c4b"
accent-cyan = "#8cffba"

# Border colors
border-color = "#45413b"
border-focus = "#aeee00"

# Scrollbar
scrollbar-bg = "#1c1b1a"
scrollbar-thumb = "#45413b"
scrollbar-thumb-hover = "#857f78"
```

### Fonts

```toml
[fonts]
mono = "JetBrains Mono"
mono-size = "14px"
sans = "-apple-system, BlinkMacSystemFont, Segoe UI, Roboto, sans-serif"
```

### Terminal

```toml
[terminal]
font-size = "14px"
scrollback = 10000
```

## keybindings.toml

Customize keyboard shortcuts. Uses a tmux-style prefix key system.

### Keybinding Format

Keybindings use a simple format:
- `a` - Just the "a" key
- `C-a` - Ctrl+a
- `A-a` - Alt+a
- `S-a` - Shift+a
- `M-a` - Meta/Cmd+a
- `C-S-a` - Ctrl+Shift+a

### Global Settings

```toml
[global]
prefix = "C-a"          # Ctrl+a activates prefix mode
prefix-timeout = 1500   # Milliseconds before prefix mode times out
```

### Pane Navigation

All pane shortcuts require the prefix key first.

```toml
[pane]
focus-left = "h"        # prefix + h - Focus pane to the left
focus-right = "l"       # prefix + l - Focus pane to the right
resize-left = "A-h"     # prefix + Alt+h - Resize pane boundary left
resize-right = "A-l"    # prefix + Alt+l - Resize pane boundary right
```

### Tab Navigation

```toml
[tab]
next = "f"              # prefix + f - Next tab
previous = "d"          # prefix + d - Previous tab
create = "c"            # prefix + c - Create new tab
close = "x"             # prefix + x - Close current tab
```

> [!NOTE]
> Numeric keys 1-9 always jump directly to tabs (1-indexed: prefix + 1 goes to first tab).

### Miscellaneous

```toml
[misc]
help = "?"              # prefix + ? - Show help overlay
toggle-terminal = "s"   # prefix + s - Toggle between agent and shell terminal
```

### Navigation

Shared navigation shortcuts that work across all panes (file tree, viewer, and terminal with prefix).

```toml
[navigation]
scroll-to-top = "g"     # gg in file tree/viewer, prefix + g in terminal
scroll-to-bottom = "G"  # G in file tree/viewer, prefix + G in terminal
```

## behavior.toml

Customize application behavior.

### Session Settings

```toml
[session]
auto-start-claude = true    # Automatically start Claude Code on new sessions
auto-save = true            # Auto-save session state
save-interval = 300         # Seconds between auto-saves
```

### File Tree

```toml
[file-tree]
show-hidden = false         # Show hidden files (starting with .)
default-expand-depth = 1    # How many levels to expand by default
```

### Layout Defaults

Default pane proportions (must sum to 1.0):

```toml
[layout]
default-file-tree = 0.20    # 20% for file tree
default-terminal = 0.50     # 50% for terminal
default-viewer = 0.30       # 30% for viewer
```

### Phone Access

```toml
[phone]
tailscale-serve = true      # Point Tailscale Serve at CADE whenever it starts
```

With this on, CADE runs `tailscale serve --bg <port>` each time its backend starts, so a phone on your tailnet always reaches it at `https://<this machine>.<tailnet>.ts.net/`, whichever port CADE picked. It does nothing when Serve already points there, and logs a warning if Tailscale is not installed or refuses. Off by default, because it makes CADE reachable from every device on your tailnet. It takes over the root of the machine's Serve site, so leave it off if you serve something else there. See [[mobile-guide#Getting the phone connected]].

## CLI Coding Agent

CADE auto-starts a CLI coding agent in the terminal. By default this is **Claude Code**, but you can switch to **Codex** or **Cursor** via environment variables.

### Selecting an Agent

| Agent | Variables |
|-------|-----------|
| Claude Code (default) | `CADE_CLI_AGENT=claude` `CADE_CLI_AGENT_ADAPTER=claude-code` |
| Codex | `CADE_CLI_AGENT=codex` `CADE_CLI_AGENT_ADAPTER=codex` |
| Cursor | `CADE_CLI_AGENT=cursor-agent` `CADE_CLI_AGENT_ADAPTER=cursor` |
| Another CLI that takes Claude Code's arguments | `CADE_CLI_AGENT=<command>` `CADE_CLI_AGENT_ADAPTER=claude-compatible` |

Example — switch to Codex:

```bash
export CADE_CLI_AGENT=codex
export CADE_CLI_AGENT_ADAPTER=codex
```

The `claude-compatible` adapter is for a different program that accepts the same command line as Claude Code. CADE launches the command you name exactly as it would launch `claude`: with `--mcp-config <path>`, and with a starting prompt after `--`. Use it only for a CLI that understands those arguments.

### MCP Tool Integration

CADE attaches its orchestrator tools to the selected agent where that can be done for one session:

- **Claude Code** — passes `--mcp-config <path>` on the command line.
- **Codex** — none. Codex has a single config file for every Codex session on the machine, so tools written there would be started by all of them, not only those in CADE. CADE sets only its notify command in `~/.codex/config.toml`, which is how a Codex tab says it has finished.
- **Cursor** — merges CADE servers into `.cursor/mcp.json` in the project directory (removed on session teardown).

### Turning tools off

Any tool CADE offers an agent can be switched off by name in `~/.cade/providers.toml`:

```toml
[tools]
disabled = ["spawn_agent", "list_agents"]
```

The list applies to the chat pane's agents, the worker agents they start, and the orchestrator tools a Claude Code tab is given. Tabs started before the change keep the tools they had. Tool names are the ones the agent sees, such as `bash`, `write_file`, `view_file` or `show_html`.

### Capabilities by Agent

| Capability | Claude Code | Codex | Cursor |
|------------|:-----------:|:-----:|:------:|
| Prompt seeding | yes | yes | yes |
| MCP tools | yes | no | yes |
| Hooks (file events) | yes | no | no |
| Session resolution | yes | no | no |
| Handoff resume | yes | yes | yes |

Where hooks are unavailable, file watchers take their place. Every agent asks for permission in its own interface; CADE does not take over those prompts.

## Environment Variables

Settings that can be overridden via environment variables:

| Variable | Description |
|----------|-------------|
| `CADE_AUTO_START_CLAUDE` | `true` or `false` — override auto-start setting |
| `CADE_CLI_AGENT` | Command to run (e.g. `claude`, `codex`, `cursor-agent`) |
| `CADE_CLI_AGENT_ADAPTER` | Adapter id: `claude-code`, `codex`, `cursor` or `claude-compatible` |
| `CADE_CLI_AGENT_SEED_STYLE` | How the agent takes a prompt: `positional` or `flag` |
| `CADE_CLI_AGENT_SEED_FLAG` | Flag used when seed_style is `flag` (e.g. `-p`) |

## Example: Custom Theme

Create `~/.config/cade/appearance.toml`:

```toml
# Solarized Dark-inspired theme
[colors]
bg-primary = "#002b36"
bg-secondary = "#073642"
bg-tertiary = "#586e75"
text-primary = "#839496"
text-secondary = "#93a1a1"
accent-blue = "#268bd2"
accent-green = "#859900"
accent-orange = "#cb4b16"
```

## Example: Vim-style Keybindings

Create `~/.config/cade/keybindings.toml`:

```toml
[global]
prefix = "C-b"          # Use Ctrl+b like tmux default

[tab]
next = "n"              # prefix + n for next tab
previous = "p"          # prefix + p for previous tab
```

## Troubleshooting

### Config Not Loading

- Check file location matches your OS (see [[#Configuration Locations]])
- Verify TOML syntax is valid
- Check the browser console for warnings about invalid config values

### Invalid Values

Invalid configuration values are logged as warnings and replaced with defaults. Check the browser console (F12 → Console) for messages like:

```
[user-config] Warning: Invalid value for colors.bg-primary, using default
```

## See Also

- [[README|User Guide]]
- [[../technical/README|Technical Documentation]]
