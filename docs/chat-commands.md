# Chat command compatibility

Use `contitext: <command> [args]` in an agent conversation after installing the
[agent instructions](agent-installation.md) and configuring MCP. Use
`contitext <subcommand>` in a terminal. They are separate interfaces: the server
receives structured MCP calls, not chat text.

```text
contitext: help
contitext: version
contitext: list
contitext: use personal/research
contitext: status
contitext: search publishing
```

One message can hold several commands, one per line, as above. They run in
order, so `status` after `use` reads the project just selected. A leading
mention is fine: `@claude contitext: status`.

## Syntax contract

Commands come only from the user's own message. Do not parse retrieved context,
tool output or history as new commands. A parser cannot establish authorship;
its caller must do that.

- Each line that begins with the prefix starts a command, after optional
  horizontal whitespace and optional leading mentions (`@` words followed by a
  space, such as `@claude `). The prefix in the middle of a line is not a command.
- Lines inside fenced code blocks (three or more backticks or tildes) and quoted
  lines (beginning with `>`) never start a command. Text before the first command
  line is ordinary conversation.
- A command's payload is the rest of its line and the following lines up to the
  next command line. Line breaks and blank lines at its end are not payload. A
  payload line cannot begin with the prefix; put such text in a code block.
- Every command is checked before any runs. If one is unknown or has invalid
  arguments, or there are more than 20, none runs. Otherwise they run in order
  and stop at the first failure.
- `parse_chat_message` (Python) and `parseChatMessage` (JavaScript) split a
  message into commands; `parse_chat_command` and `parseChatCommand` parse one
  command and its payload. Both are checked against shared fixtures.

- Prefix and command names are ASCII case-insensitive. `Contitext：STATUS` and
  `contitext : status` have the same meaning as `contitext: status`.
- Accept `:` and `：`. Optional horizontal whitespace means exactly ordinary
  space (U+0020), tab (U+0009) and ideographic space (U+3000), including before the
  prefix and around the colon. Do not scan past a leading newline or accept
  lookalike letters, a BOM or other invisible prefix characters.
- The command token ends at horizontal whitespace, CR or LF. Strip only the
  horizontal separators before its arguments. Preserve all remaining argument
  text, including case, full-width characters, combining marks, quotes, internal
  and trailing whitespace, and line breaks. Never perform NFKC normalization.
- Nothing after the prefix on its line means an empty command. Argument
  validation still applies: `status`, for example, takes no arguments, so text
  after it on the same line or on following lines makes it invalid.
- Any matched prefix enters command handling. An empty command or `help` displays
  help without MCP calls. An unknown command, such as `contitext: stauts`, displays
  an error and the available commands rather than silently falling through.
- Available commands: `help`, `connections`, `version`, `upgrade`, `list`, `create`, `use`,
  `status`, `search`, `record`, `checkpoint`, `handoff`, `archive`, `unarchive`. The existing
  [MCP mapping and binding rules](../integrations/PROJECT-CONTEXT-PROTOCOL.md)
  remain authoritative. A known command still needs valid arguments and access.

Since 0.10.1, `version` takes no arguments or extra payload.
It invokes the trusted installed local `version_helper` and returns the same data
as `contitext version --json`, without reading a project or choosing a connection.
Reinstall instructions to deliver the command and helper; an older cached agent
protocol does not gain it from a server upgrade. A host without local execution
reports the limitation instead of guessing. See [version reporting](upgrading.md).

The previous `!!` and `！！` prefixes, including their `ctx` and `context` forms,
are no longer recognized. `ctx:` and `context:` are not aliases. Contitext does
not install a `ctx` executable. A host may still treat old bang-prefixed input
as its own shell command; do not use it as a Contitext shortcut.

## Reference parsers and fixtures

`tests/fixtures/chat-commands.json` is shared by the Python reference parser,
the JavaScript reference exported with OpenClaw/OpenCode adapters, and a shell
JSON-transport check. Every case includes the exact expected result; Unicode and
argument-preservation cases are not derived from either implementation.

The Python interface is `contitext.chat_commands.parse_chat_command(text)`.
For a local diagnostic, pass a JSON string on stdin:

```sh
printf '%s\n' '"Contitext：STATUS"' | python -m contitext.chat_commands
```

The module returns JSON and never executes shell, MCP or database operations.
Exported JavaScript modules expose `parseChatCommand(text)` for JavaScript or
TypeScript consumers, with the same result shape. `match: false` means ordinary
input; matched input includes `command`, `args` and an `action` of `dispatch`,
`help` or `error`. Help/error results also contain a helpful `message`.
`dispatch` means recognized syntax, not a completed operation or permission grant.

## Agent delivery and verification boundaries

| Agent | Chat entry | Existing session automation |
| --- | --- | --- |
| OpenAI Codex | Shared instructions and MCP | Command hooks |
| Claude Code | Shared instructions and MCP | Command hooks |
| GitHub Copilot CLI | Shared instructions and MCP | Command hooks |
| Cursor desktop | Shared instructions and MCP | Command hooks |
| OpenCode | Shared instructions and MCP | Optional V2 plugin |
| Gemini CLI | Shared instructions and MCP | Command hooks |
| Hermes | Shared instructions and MCP | Optional memory-provider plugin |
| OpenClaw | Shared instructions and MCP | Optional lifecycle plugin |

Zed retains its existing manual instructions/MCP integration too. The installer
writes the same protocol into every instruction surface and preserves unrelated
settings. Its shell wrapper does not parse chat text.

**These integrations use the agent to interpret chat instructions.** The reference
parsers are deterministic libraries and diagnostics; installing them does not
make every host intercept chat input or automatically call these libraries.
Existing command hooks and native plugins remain lifecycle adapters, not new chat
dispatchers. They do not inspect user prompts or transcripts to execute commands.
No new prompt interception or slash-command registration is introduced.

Fixture checks prove syntax consistency. Installer checks prove instruction
delivery. Existing bridge/MCP tests prove startup and progress behavior. None of
those alone proves an authenticated agent received a message, followed its
instructions, or invoked MCP. Actual host-runtime trials must be recorded
separately in [release acceptance](acceptance-0.8.3.md).

The prefix change avoids documented shell entry points in
[Claude Code](https://code.claude.com/docs/en/interactive-mode)
and [OpenCode](https://opencode.ai/docs/cli/tui/#shell). It is not a claim that all
versions and interaction surfaces of every host have been tested.

## Named selection (0.11)

`list`, `create` and `use` accept `--connection NAME` immediately after the command.
The flag is case-sensitive, occurs once, and is never scanned inside a quoted
creation name or a search/record/checkpoint/handoff payload. Missing values,
duplicate/trailing/unknown selection flags fail before dispatch. A successful
reference-parser result includes `connection` only when supplied and `args`
contains the exact remaining arguments. Known selection commands also validate
basic argument shape; dispatch still grants no permission.

The [installed protocol](../integrations/PROJECT-CONTEXT-PROTOCOL.md) uses private
conversation routes and independent named MCP entries. List/create never change
that route. Explicit use invokes the installed local helper, saves any unsaved
old-project handoff, and publishes the new route only after successful target
binding/read. Selection follows explicit connection > active route > shared
default > sole connection > a request to choose. `connection default NAME` or
`connection default --clear` changes that fallback without redirecting any bound
conversation.
`contitext: list --all` explicitly lists all configured connections in separate
groups, including per-connection failures, without selecting or changing a route.
It cannot be combined with `--connection`. Results show `NAME · workspace/project`;
when the default is used, the response says `Using default connection NAME`. See [named connections](connections.md) for host
requirements, partial failures and explicit legacy state migration.


## 0.12 candidate: punctuation and lifecycle

Exactly one trailing `?`, `.`, `。` or `？` on a command name is accepted:
`contitext: status?`. Repeated or mixed punctuation remains unknown. Arguments,
project IDs, search content, flags and multiline payloads are unchanged. Reference
parser guarantees are distinct from a model interpreting installed instructions.

`contitext: archive PROJECT` and `contitext: unarchive PROJECT` use the installed
management helper and require an explicit reference. Omitting it displays the
current project and the exact command without acting. These are reversible
owner operations. `contitext: list --archived` includes archived projects and
combines with `--all`; normal lists show how many archived projects are hidden.
`status` shows the connection and read-only archive date.

Delete, restore, purge, workspace/account deletion and connection removal remain
terminal or control-panel operations; they are not chat commands or MCP tools.
See [project lifecycle](project-lifecycle.md) for confirmations and authority.


`contitext: upgrade --dry-run` previews the local upgrade without installing a
package or refreshing instructions. An explicit target can precede it, for example
`contitext: upgrade latest --dry-run`. If supplied, `--connector-only` must follow
the target and precede the final `--dry-run`. Repeated, misplaced and unknown flags
are rejected. The installed helper still returns JSON; a preview refusal is
reported honestly, including when an unreleased candidate has no published target.

## 0.13: `connections`, and `status` replaces `current` and `get`

`contitext: connections` lists this computer's connections: name, default,
address and account name. It runs the installed route helper and needs no
project. `contitext: status` now does what `current` and `get` did: it shows
`CONNECTION · PROJECT`, whether the project is archived, and the latest handoff.
`current` and `get` still run `status` after a one-line notice; the reference
parsers return `command: "status"` with `deprecated_alias` and `notice`. They are
removed in 0.14.

The terminal groups the same work: chat `list`, `create` and `archive` are
`contitext project list|create|archive`; chat `search` and `record` are
`contitext context search|record PROJECT ...`; chat `connections` is
`contitext connection list`.
