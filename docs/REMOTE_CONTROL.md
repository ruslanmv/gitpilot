# Remote control and the session bridge

Two ways for a session to be reached from somewhere else:

- **Remote control**: watch and continue the sessions running on your computer from your phone
  or any browser, through the hosted GitPilot site.
- **The session bridge**: one session sends another a message, a question or files. Each
  session keeps its own workspace and sandbox.

## Remote control

Your computer does the work; the other device is a window onto it. Files, commands and model
calls stay on the computer.

```
phone / browser ──HTTPS──▶  hosted GitPilot (relay)  ◀──HTTPS, outbound only──  your computer
```

The computer opens no port. It makes outgoing requests to the relay: it sends what its
sessions are doing and asks whether you sent anything.

### Pair a computer (once)

On the computer:

```bash
gitpilot remote-control
```

It prints a link and a code such as `ABCD-EFGH`. Open the link on any device, sign in, and
approve the code. The computer then starts GitPilot with remote control on. The same switch is
in the web app on the computer, on the **Remote** page.

| Option | Effect |
|---|---|
| `--name "work laptop"` | How the computer is listed |
| `--view-only` | Other devices can watch, but not send, approve or stop |
| `--server URL` | Pair with your own GitPilot server instead of the hosted one |
| `--status`, `--off`, `--unpair` | Show the pairing, switch off, forget the pairing |

`GITPILOT_REMOTE_SERVER` and `GITPILOT_REMOTE_NAME` set the server and name without flags.
Once paired and left on, `gitpilot serve` reconnects by itself.

### Use it

On the hosted site, open **Remote**. Your computers are listed with their sessions and whether
each is idle, working or waiting for approval. Open a session to:

- read the conversation and follow the run live;
- send a message, which runs on the computer as if typed there;
- allow or deny an approval the run is waiting for;
- stop the run.

**Remove** on a computer revokes it at once.

### What is protected, and what is not

- A code is approved by a signed-in person and can be used once, for ten minutes. The site
  names the computer before you approve.
- **Keep the code to yourself.** Whoever approves the code shown on a computer can drive that
  computer's sessions. Do not send it to anyone, and do not run `gitpilot remote-control`
  because someone asked you to. Likewise, approve only a code shown on your own computer.
- The computer holds a device token (file mode 0600 in the GitPilot auth directory). The relay
  stores only its hash. The token reaches the relay's host channel and nothing else.
- You see only computers paired with your own account.
- Events pass through the relay in memory and are not written to its disk. They are not
  end-to-end encrypted: whoever operates the relay could read them. Pair with a server you
  trust, or run your own with `--server`.
- Anyone signed in to your account on the site can drive your paired computers within the
  session's permission mode. Use `--view-only` if you only want to watch.

### Running the relay yourself

Any GitPilot server is a relay. Two settings matter on a shared one:

| Variable | Purpose |
|---|---|
| `GITPILOT_REMOTE_PAIR_URL` | Address of the web app that pairing links point to, when the web app is served from a different host than the API (for example `https://gitpilot.example.com`) |
| `GITPILOT_MULTI_USER=true` | Require sign-in, and keep each person's computers to themselves |

### Endpoints

| Who | Endpoint |
|---|---|
| Computer | `POST /api/remote/pair/start`, `POST /api/remote/pair/poll` |
| Computer (`X-GitPilot-Device`) | `POST /api/remote/host/push`, `POST /api/remote/host/poll` |
| Signed-in owner | `GET /api/remote/pair/lookup`, `POST /api/remote/pair/approve` |
| Signed-in owner | `GET /api/remote/hosts`, `DELETE /api/remote/hosts/{id}` |
| Signed-in owner | `GET /api/remote/hosts/{id}/events`, `POST /api/remote/hosts/{id}/commands` |
| The computer's own UI | `GET /api/remote/local/status`, `POST /api/remote/local/enable|disable|unpair` |

## The session bridge

A sandbox lives for one command, so sandboxes cannot talk to each other. The sessions that own
them can. A message from session A to session B:

1. is stored in B's inbox and shown in both transcripts;
2. **wakes B** if it is idle: B runs a turn with the message as input. If B is busy, the
   message is delivered when its run ends;
3. comes back: if A asked for a reply, B's answer is sent to A, which is woken in turn.

Files can travel with a message. They are copied from A's workspace to
`.gitpilot/inbox/<message id>/` in B's workspace, where B's next sandbox command sees them.

### From the web app

**Remote → Talk between sessions**: choose the two sessions, write the message, and choose
whether the answer should come back.

### From an agent

Agents on the agentic runtime get three tools:

| Tool | Does | Asks first |
|---|---|---|
| `session.peers` | Lists the other sessions and whether each is busy | no |
| `session.inbox` | Reads messages sent to this session | no |
| `session.send` | Sends a message, optionally files, optionally asking for a reply | in `normal` mode |

### From a script

```bash
curl -X POST http://127.0.0.1:8000/api/bridge/send -H 'content-type: application/json' \
  -d '{"from_session": "<id A>", "to_session": "<id B>", "body": "Which port does the API use?", "expects_reply": true}'
```

`GET /api/bridge/peers`, `GET /api/bridge/inbox?session_id=`, and
`GET /api/bridge/events?session_id=&after=` (live events of a session, for a second viewer).

### Rules the bridge enforces

- The receiving model is told the message comes from a peer session and is **not** an
  instruction from its user. The sender's identity is set by GitPilot, not by the text.
- A thread stops waking sessions after 8 messages, so two agents cannot loop forever.
- Messages are limited to 16,000 characters; files to 20 per message, 2 MB each, 8 MB in all.
- Only files inside the sender's workspace are sent. `.git`, `.env`, key files and dependency
  folders are refused.
- On a shared server the bridge requires a signed-in user.
