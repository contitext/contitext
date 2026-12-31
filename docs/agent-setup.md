# Connect your agents

For Contitext Cloud, the [guides](https://contitext.com/guides/) show the same steps
app by app. This page also covers your own server, SSH and the terminal.

Add Contitext to each agent once on each computer. The agent opens your browser;
you sign in with GitHub or Google and allow it. You install nothing and copy no
token, and Contitext never sees your agent's account, model or API keys.

## Which server

The commands on this page use `https://api.contitext.com`. That is
[Contitext Cloud](https://app.contitext.com), the server we host. It is a free
beta; signing in with GitHub or Google creates your account.

If you run your own server, two things differ:

- **Address:** use your server's instead, for example
  `https://contitext.example.com/mcp`.
- **Sign-in:** your server has no browser sign-in unless you add one, so agents
  and the terminal use a token. The commands are in
  [Self-hosting](self-hosting.md#connect-agents-and-terminals).

Any agent that can add a remote MCP server over HTTP and sign in with OAuth
should work. We have tested Claude Code, Codex, Hermes, Grok Build and Grok Bot, and
the chat apps Muse, Claude, ChatGPT and Grok.

## Add an agent

### Claude Code

```sh
claude mcp add --transport http --scope user contitext https://api.contitext.com/mcp
claude mcp login contitext
```

`--scope user` makes it available in every folder.

### Codex

```sh
codex mcp add contitext --url https://api.contitext.com/mcp
```

Sign-in starts right away.

### Hermes

```sh
hermes mcp add contitext --url https://api.contitext.com/mcp --auth oauth
```

After you allow it, Hermes asks which tools to enable. Press Enter for all of
them; until you answer, the connection is not saved.

### Grok Build

```sh
grok mcp add --transport http contitext https://api.contitext.com/mcp
grok mcp login contitext
```

The first time Grok uses Contitext in a conversation, it asks for permission.

### Grok Bot

If you already connected [Grok on the web](#claude-chatgpt-and-grok-on-the-web), open
**Connect apps** first. If Contitext is listed there as connected, you are done: adding
it again gives Grok Bot every tool twice.

1. In the desktop app, open the sidebar and click **Connect apps**. Searching for
   Contitext there finds nothing; you add it yourself.
2. Scroll to the bottom and click **Add a custom connector**.
3. Enter the name `contitext`, choose **Remote HTTPS**, and enter the server URL
   `https://api.contitext.com/mcp`. Leave the rest empty.
4. Click **Add plugin**, then **Connect**, and finish signing in in the browser.
   Until you do, the app shows **Reconnect**; click it to start again.

The page you allow it on may call it "Cursor"; name the connection "Grok Bot" so
you recognize it later.

### Muse

In the phone app, send Muse this message, then sign in when it asks:

> Create a Custom Connector named Contitext for this remote MCP server:
> https://api.contitext.com/mcp. Use Streamable HTTP with OAuth authentication.
> Start the secure sign-in flow so I can authorize the connection. After sign-in,
> list the tools exposed by the server.

Muse blocks tools that write until you allow them. To allow them all:

> Enable all the Contitext tools in the connector, including context_record,
> project_create and project_archive. Use the ones that write only when I ask, or
> when Contitext's own instructions say to.

### Claude, ChatGPT and Grok on the web

These need a server they can reach from the internet. In each one, name the
connection `Contitext`: with another name, Grok did not recognize `contitext:`
messages. Use the address `https://api.contitext.com/mcp`.

| App | Where to add it |
| --- | --- |
| Claude | In a browser, open `claude.ai/plugins`, then **Add**, **Add custom connector**. The settings window of the Claude app has no **Add** button. |
| ChatGPT | Open `chatgpt.com/plugins`, then **Add**, **Add custom MCP server**. Choose **OAuth**, tick **I understand and want to continue**, then **Create as a plugin** and **Continue to Contitext**. Tested with a Pro account; other plans may not offer it. |
| Grok | Open `grok.com/connectors`, then **Connect Apps**. Scroll to the very bottom for **Add a custom connector**; the search does not find it. Leave **Headers** empty. |

### Any other agent

Ask it:

> Add the remote MCP server https://api.contitext.com/mcp, named contitext (HTTP
> transport, sign in with OAuth).

### The page you allow it on

The page shows which agent is asking and what it may do. Name the connection
after the agent and the computer, such as "Codex on my laptop", so you can find
it later under [Tokens](https://app.contitext.com/tokens). Only allow a request
you just started yourself.

Agents can read and write the context of your projects, and create and archive
projects. They cannot rename, delete or share projects, or manage tokens.

## Start using it

Agents that were already running do not see the new connection. Start a new
session, or in Hermes run `/reload mcp`. Then, in a conversation:

```text
contitext: list
contitext: create my-project
contitext: use my-project
```

If `contitext: list` answers with your projects, or says you have none, the
agent is connected.

`use` applies to the folder you are in. Every agent and terminal in that folder
then works on the same project, and new conversations there continue from its
latest handoff without another `use`. The folder is known by its full path, so
the same path on another of your computers has the same project.

A web or phone app has no folder. There, `use` applies to the conversation you are
in, and other conversations keep their own project. A new conversation starts with
the project you selected last.

## Reminders for Claude Code and Codex

Agents do not always read a project's context at the start, or record what they did.
The Contitext plugin reminds them. It is optional, comes on top of the connection
above, and works with any Contitext server.

**Claude Code**

```sh
claude plugin marketplace add contitext/contitext
claude plugin install contitext@contitext
```

**Codex**

```sh
codex plugin marketplace add contitext/contitext
codex plugin add contitext@contitext
```

Codex runs a plugin's hooks only after you trust them. The next time you start it, it says
that 3 hooks need review: choose **Review hooks** to read them first, or **Trust all and
continue**. It asks again when an update changes them. `/hooks` shows them at any time.

What it does, from the next session on:

- **At the start**, it tells the agent to read the latest handoff of the folder's
  project, to record decisions and open questions when they come up, and to tell you
  if Contitext cannot be reached.
- **When the agent stops**, it asks once for a handoff, but only if a project is
  selected, the agent ran commands or changed files, and nothing was recorded for 15
  minutes. The agent may answer that nothing needed to be saved.

The plugin sends nothing anywhere and does not read your conversation. It is one
[shell script](../plugins/contitext/hooks/contitext.sh), so on Windows it needs a
shell such as Git Bash. We have used it with both agents on macOS, not yet on Windows.

Set the environment variable `CONTITEXT_REMIND_MINUTES` to wait longer or shorter, or
to `0` for no reminder when the agent stops. Do that for scripts that run `codex exec`
for a long time and use its last message, because a reminder adds one. Scripts that
run `claude -p` never get it.

## On a remote computer

Over SSH, the agent runs on one computer and your browser on another. After you
click **Allow**, the browser goes to an address starting with `http://127.0.0.1`
or `http://localhost` and cannot open it. That is expected: copy the whole
address from the address bar and paste it into the terminal where the agent is
waiting.

| Agent | Sign in over SSH |
| --- | --- |
| Claude Code | `claude mcp login contitext --no-browser` |
| Codex | `codex mcp login contitext --no-browser` (if `codex mcp add` is already waiting, press Ctrl-C first) |
| Hermes | `hermes mcp add` as above; it notices SSH and asks for the address |
| Grok Build | Not tested over SSH. Run `grok mcp login contitext` at that computer's own screen |

The address works once and only for a short time, so paste it right away.

## The terminal (optional)

Agents do not need the `contitext` command. It is for you, for the same commands
and for what agents may not do, such as sharing and deleting:

### Install

Install it on each computer where you want to use it in a terminal. It needs
Python 3.11 to 3.15, and either [pipx](https://pipx.pypa.io) or
[uv](https://docs.astral.sh/uv/):

```sh
pipx install contitext      # or: uv tool install contitext
contitext --version
```

Both normally put the command in `~/.local/bin`; `command -v contitext` shows
where it is. If the shell cannot find it, run `pipx ensurepath` or
`uv tool update-shell` and open a new terminal.

### Sign in

The terminal signs in separately from your agents, once per computer.

| Server | Sign in |
| --- | --- |
| Contitext Cloud | `contitext login` |
| Your own | `contitext login https://contitext.example.com --token-file manage.token` |

For Contitext Cloud it shows a code. Open the address it prints in any browser,
on any computer, sign in, and enter the code within ten minutes. Over SSH it
works the same, with nothing to paste back.

For your own server, the file holds a token
[created on that server](self-hosting.md#with-docker-compose).

The sign-in is kept in `~/.config/contitext`, readable only by you.
`contitext connections` lists the servers you are signed in to.

### Upgrade

Run `pipx upgrade contitext` or `uv tool upgrade contitext`,
whichever you installed it with. You stay signed in, and agents need no upgrade.

## Disconnect

Revoke the connection under [Tokens](https://app.contitext.com/tokens). It stops
working at once; your projects and their entries stay. Then remove it from the
agent:

| Agent | Remove it |
| --- | --- |
| Claude Code | `claude mcp remove contitext -s user` |
| Codex | `codex mcp remove contitext` |
| Hermes | `hermes mcp remove contitext` |
| Grok Build | `grok mcp remove contitext` |
| Grok Bot | Remove contitext under **Connect apps**. If its source is Grok, remove it on `grok.com/connectors`. |
| Muse, Claude, ChatGPT, Grok on the web | Remove Contitext in the app's connector or plugin settings |
| Terminal | `contitext logout` (this also revokes its token) |

Connections do not expire. If a computer is lost, revoke every connection named
after it.

## If something goes wrong

| What you see | What to do |
| --- | --- |
| The agent does not know `contitext:` commands | It started before you added Contitext. Start a new session, or `/reload mcp` in Hermes. An app that runs agents for you may need a restart too. |
| The browser cannot open `127.0.0.1` after **Allow** | The agent is on another computer. See [On a remote computer](#on-a-remote-computer). |
| "this token was revoked" or "unknown token" | Sign in again: `claude mcp logout contitext` then `claude mcp login contitext`, `codex mcp login contitext`, `hermes mcp login contitext`, `grok mcp login contitext`, or **Reconnect** in Grok Bot. |
| A chat app does not know `contitext:` commands | Check that the connection is named `Contitext`, and start a new conversation. |
| Muse says a tool is not enabled | Send the second message under [Muse](#muse) again. |
| "say which project" in a chat app | The conversation has no project yet. Send `contitext: use PROJECT`. |
| "No project is selected in this folder" | Run `contitext: use PROJECT` there. A subfolder counts as a different folder. |
| "already has a Contitext account" | You signed in before with the other provider. Sign in that way, then add this one on the [Account](https://app.contitext.com/account) page. |
| "That code is not valid or has expired" | A code works once, for ten minutes. Run `contitext login` again. |

Still stuck? [Open an issue](https://github.com/contitext/contitext/issues) with
the agent, its version and the message. Leave out tokens and sign-in addresses.
