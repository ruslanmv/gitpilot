import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  applyRemoteEvent,
  decidePairing,
  disableLocalRemote,
  enableLocalRemote,
  fetchBridgeInbox,
  fetchBridgePeers,
  fetchRemoteEvents,
  fetchRemoteHosts,
  fetchRemoteSupport,
  initialRemoteView,
  lookupPairing,
  normalizePairCode,
  removeRemoteHost,
  sendBridgeMessage,
  sendRemoteCommand,
  unpairLocalRemote,
} from "../utils/remote.js";
import "./remote.css";

const STATE_LABEL = { idle: "Idle", running: "Working", awaiting_approval: "Needs approval" };

function Dot({ state }) {
  return <span className={`rc-dot rc-dot--${state || "idle"}`} aria-hidden="true" />;
}

/** This computer: switch remote control on, show the code to approve. */
function ThisComputer({ local, onChange }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async (action) => {
    setBusy(true);
    setError("");
    try {
      onChange(await action());
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const on = local.enabled && local.state !== "off";
  return (
    <section className="rc-card">
      <header className="rc-card-head">
        <div>
          <h3>This computer</h3>
          <p className="rc-muted">
            Let your other devices watch and continue the sessions running here. Only outgoing
            connections are made; your files and model calls stay on this computer.
          </p>
        </div>
        <button
          className={"rc-btn" + (on ? "" : " rc-btn--primary")}
          disabled={busy}
          onClick={() => run(on ? disableLocalRemote : () => enableLocalRemote({}))}
        >
          {on ? "Turn off" : "Turn on"}
        </button>
      </header>
      {local.state === "pairing" && local.pairing?.user_code && (
        <div className="rc-pair">
          <div className="rc-code">{local.pairing.user_code}</div>
          <p>
            Open{" "}
            <a href={local.pairing.verification_url} target="_blank" rel="noreferrer">
              {local.pairing.verification_url}
            </a>{" "}
            on your phone or another browser, sign in, and approve this code. Do not share it:
            whoever approves it can drive this computer's sessions.
          </p>
        </div>
      )}
      {local.state === "online" && (
        <p className="rc-ok">
          <Dot state="running" /> Connected as <b>{local.device_name}</b>
          {local.owner ? ` for ${local.owner}` : ""}
          {local.mode === "view" ? " (watch only)" : ""}.
        </p>
      )}
      {local.state === "connecting" && <p className="rc-muted">Connecting to {local.server}…</p>}
      {(error || local.error) && <p className="rc-error">{error || local.error}</p>}
      {local.paired && (
        <div className="rc-row">
          <label className="rc-muted">
            <input
              type="checkbox"
              checked={local.mode === "view"}
              disabled={busy}
              onChange={(e) => run(() => enableLocalRemote({ mode: e.target.checked ? "view" : "control" }))}
            />{" "}
            Watch only: other devices cannot send, approve or stop
          </label>
          <button className="rc-link" disabled={busy} onClick={() => run(unpairLocalRemote)}>
            Forget pairing
          </button>
        </div>
      )}
    </section>
  );
}

/** Approve the code a computer is showing. */
function ApproveCode({ initialCode, onApproved }) {
  const [code, setCode] = useState(initialCode || "");
  const [found, setFound] = useState(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  const look = useCallback(async (value) => {
    setError("");
    setMessage("");
    setFound(null);
    try {
      setFound(await lookupPairing(value));
    } catch (e) {
      setError(e.status === 401 ? "Sign in first, then approve the code." : e.message);
    }
  }, []);

  useEffect(() => {
    if (initialCode) look(initialCode);
  }, [initialCode, look]);

  const decide = async (approve) => {
    try {
      await decidePairing(code, approve);
      setFound(null);
      setCode("");
      setMessage(approve ? "Approved. The computer connects in a few seconds." : "Refused.");
      if (approve) onApproved();
    } catch (e) {
      setError(e.message);
    }
  };

  return (
    <section className="rc-card">
      <h3>Add a computer</h3>
      <p className="rc-muted">
        On the computer run <code>gitpilot remote-control</code> (or turn it on in its GitPilot
        window), then enter the code it shows.
      </p>
      <form
        className="rc-row"
        onSubmit={(e) => {
          e.preventDefault();
          look(code);
        }}
      >
        <input
          className="rc-input rc-input--code"
          value={code}
          placeholder="ABCD-EFGH"
          autoCapitalize="characters"
          autoComplete="off"
          onChange={(e) => setCode(normalizePairCode(e.target.value))}
        />
        <button className="rc-btn" type="submit" disabled={code.length < 8}>
          Check code
        </button>
      </form>
      {found && (
        <div className="rc-confirm">
          <p>
            Add <b>{found.device_name}</b> to your account? You will be able to see and continue
            its sessions from here. Approve only a code shown on your own computer.
          </p>
          <div className="rc-row">
            <button className="rc-btn rc-btn--primary" onClick={() => decide(true)}>
              Approve
            </button>
            <button className="rc-btn" onClick={() => decide(false)}>
              Refuse
            </button>
          </div>
        </div>
      )}
      {message && <p className="rc-ok">{message}</p>}
      {error && <p className="rc-error">{error}</p>}
    </section>
  );
}

/** One session on another computer, followed live. */
function RemoteSession({ host, session, onBack }) {
  const [view, setView] = useState(initialRemoteView);
  const [online, setOnline] = useState(true);
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const endRef = useRef(null);

  const command = useCallback(
    async (body) => {
      setError("");
      try {
        await sendRemoteCommand(host.id, { session_id: session.id, ...body });
      } catch (e) {
        setError(e.message);
      }
    },
    [host.id, session.id],
  );

  useEffect(() => {
    const abort = new AbortController();
    let cursor = 0;
    let stopped = false;
    (async () => {
      // Start from now: the snapshot the computer sends carries the history.
      try {
        const first = await fetchRemoteEvents(host.id, session.id, 0, 0, abort.signal);
        cursor = first.next;
      } catch {
        /* the loop below reports it */
      }
      await command({ type: "open" });
      while (!stopped) {
        try {
          const data = await fetchRemoteEvents(host.id, session.id, cursor, 20, abort.signal);
          if (stopped) return;
          cursor = data.next;
          setOnline(data.online);
          if (data.events.length) setView((v) => data.events.reduce(applyRemoteEvent, v));
        } catch (e) {
          if (stopped || e.name === "AbortError") return;
          setError(e.message);
          await new Promise((r) => setTimeout(r, 3000));
        }
      }
    })();
    return () => {
      stopped = true;
      abort.abort();
    };
  }, [host.id, session.id, command]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [view.messages.length, view.live]);

  const send = (e) => {
    e.preventDefault();
    const text = draft.trim();
    if (!text) return;
    setDraft("");
    command({ type: "message", text });
  };

  return (
    <section className="rc-card rc-session">
      <header className="rc-card-head">
        <div>
          <button className="rc-link" onClick={onBack}>
            ← {host.name}
          </button>
          <h3>{session.name}</h3>
        </div>
        <span className="rc-state">
          <Dot state={online ? view.state : "offline"} />
          {online ? STATE_LABEL[view.state] || view.state : "Computer offline"}
        </span>
      </header>
      <div className="rc-transcript">
        {view.messages.map((m, i) => (
          <div key={i} className={`rc-msg rc-msg--${m.role}`}>
            {m.role === "peer-in" && <div className="rc-tag">From session {m.peer}</div>}
            {m.role === "peer-out" && <div className="rc-tag">Sent to session {m.peer}</div>}
            {m.role === "user" && m.origin === "remote" && <div className="rc-tag">Sent remotely</div>}
            <div className="rc-text">{m.content}</div>
          </div>
        ))}
        {view.live && (
          <div className="rc-msg rc-msg--assistant">
            <div className="rc-text">{view.live}</div>
          </div>
        )}
        {view.activity && <div className="rc-muted">{view.activity}</div>}
        {view.approvals.map((a) => (
          <div key={a.request_id} className="rc-approval">
            <div>
              <b>{a.tool}</b> wants to run on {host.name}
              {a.summary ? `: ${a.summary}` : ""}
            </div>
            <pre>{JSON.stringify(a.arguments, null, 2)}</pre>
            <div className="rc-row">
              <button
                className="rc-btn rc-btn--primary"
                onClick={() => command({ type: "approve", request_id: a.request_id, approved: true })}
              >
                Allow once
              </button>
              <button
                className="rc-btn"
                onClick={() => command({ type: "approve", request_id: a.request_id, approved: false })}
              >
                Deny
              </button>
            </div>
          </div>
        ))}
        <div ref={endRef} />
      </div>
      {error && <p className="rc-error">{error}</p>}
      <form className="rc-row rc-composer" onSubmit={send}>
        <textarea
          className="rc-input"
          rows={2}
          value={draft}
          placeholder={online ? "Message this session…" : "The computer is offline"}
          disabled={!online}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) send(e);
          }}
        />
        {view.state === "idle" ? (
          <button className="rc-btn rc-btn--primary" type="submit" disabled={!online || !draft.trim()}>
            Send
          </button>
        ) : (
          <button className="rc-btn" type="button" onClick={() => command({ type: "stop" })}>
            Stop
          </button>
        )}
      </form>
    </section>
  );
}

/** The signed-in person's computers and their sessions. */
function Computers({ refreshKey, onOpen }) {
  const [hosts, setHosts] = useState(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setHosts((await fetchRemoteHosts()).hosts);
      setError("");
    } catch (e) {
      setHosts([]);
      setError(e.status === 401 ? "Sign in to see your computers." : e.message);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 8000);
    return () => clearInterval(timer);
  }, [load, refreshKey]);

  const remove = async (host) => {
    if (!window.confirm(`Remove ${host.name}? It will have to be paired again.`)) return;
    await removeRemoteHost(host.id).catch((e) => setError(e.message));
    load();
  };

  return (
    <section className="rc-card">
      <h3>Your computers</h3>
      {error && <p className="rc-error">{error}</p>}
      {hosts && hosts.length === 0 && !error && (
        <p className="rc-muted">No computer is paired with this account yet.</p>
      )}
      {(hosts || []).map((host) => (
        <div key={host.id} className="rc-host">
          <div className="rc-row rc-row--between">
            <span>
              <Dot state={host.online ? "running" : "offline"} /> <b>{host.name}</b>{" "}
              <span className="rc-muted">{host.online ? "online" : "offline"}</span>
            </span>
            <button className="rc-link" onClick={() => remove(host)}>
              Remove
            </button>
          </div>
          {host.online && host.sessions.length === 0 && (
            <p className="rc-muted">No sessions on this computer yet.</p>
          )}
          {host.sessions.map((s) => (
            <button key={s.id} className="rc-session-row" onClick={() => onOpen(host, s)}>
              <Dot state={s.state} />
              <span className="rc-session-name">{s.name}</span>
              <span className="rc-muted">{STATE_LABEL[s.state] || s.state}</span>
            </button>
          ))}
        </div>
      ))}
    </section>
  );
}

/** Send a message from one local session to another, and see what arrived. */
function SessionBridge() {
  const [peers, setPeers] = useState([]);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [body, setBody] = useState("");
  const [reply, setReply] = useState(true);
  const [inbox, setInbox] = useState([]);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setPeers((await fetchBridgePeers()).peers);
    } catch (e) {
      setError(e.message);
    }
  }, []);
  useEffect(() => {
    load();
  }, [load]);
  useEffect(() => {
    if (!from) return setInbox([]);
    let live = true;
    const read = () =>
      fetchBridgeInbox(from)
        .then((d) => live && setInbox(d.messages))
        .catch(() => {});
    read();
    const timer = setInterval(read, 5000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [from]);

  const send = async (e) => {
    e.preventDefault();
    setError("");
    setNote("");
    try {
      const result = await sendBridgeMessage({
        from_session: from,
        to_session: to,
        body,
        expects_reply: reply,
      });
      setBody("");
      setNote(
        {
          woken: "Delivered: the other session started working on it.",
          queued: "The other session is busy; it gets the message when its run ends.",
          stored: "Left in the other session's inbox.",
        }[result.delivery],
      );
      load();
    } catch (err) {
      setError(err.message);
    }
  };

  if (peers.length < 2) {
    return (
      <section className="rc-card">
        <h3>Talk between sessions</h3>
        <p className="rc-muted">
          With two or more sessions open, one can send the other a message or a question and get
          the answer back. Agents can do the same on their own with the session tools.
        </p>
      </section>
    );
  }
  const options = (skip) =>
    peers
      .filter((p) => p.id !== skip)
      .map((p) => (
        <option key={p.id} value={p.id}>
          {p.name} · {STATE_LABEL[p.state] || p.state}
        </option>
      ));
  return (
    <section className="rc-card">
      <h3>Talk between sessions</h3>
      <p className="rc-muted">
        Each session works in its own workspace and sandbox. A message wakes the other session; it
        treats it as information from a peer, not as an order from you.
      </p>
      <form onSubmit={send}>
        <div className="rc-row">
          <select className="rc-input" value={from} onChange={(e) => setFrom(e.target.value)}>
            <option value="">From session…</option>
            {options(to)}
          </select>
          <select className="rc-input" value={to} onChange={(e) => setTo(e.target.value)}>
            <option value="">To session…</option>
            {options(from)}
          </select>
        </div>
        <textarea
          className="rc-input"
          rows={3}
          value={body}
          placeholder="What should the other session know or do?"
          onChange={(e) => setBody(e.target.value)}
        />
        <div className="rc-row rc-row--between">
          <label className="rc-muted">
            <input type="checkbox" checked={reply} onChange={(e) => setReply(e.target.checked)} /> Send
            its answer back
          </label>
          <button className="rc-btn rc-btn--primary" disabled={!from || !to || !body.trim()}>
            Send
          </button>
        </div>
      </form>
      {note && <p className="rc-ok">{note}</p>}
      {error && <p className="rc-error">{error}</p>}
      {inbox.length > 0 && (
        <div className="rc-inbox">
          <div className="rc-tag">Received by the "from" session</div>
          {inbox.slice(-5).map((m) => (
            <div key={m.id} className="rc-msg rc-msg--peer-in">
              <div className="rc-tag">From {m.from_name}</div>
              <div className="rc-text">{m.body}</div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

/**
 * The Remote page. On the user's own computer it offers to switch remote
 * control on and to bridge local sessions; on the hosted site it lists the
 * signed-in person's computers and lets them follow a session.
 */
export default function RemotePanel({ pairCode = "", onPairHandled }) {
  const [support, setSupport] = useState(null);
  const [open, setOpen] = useState(null);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    let live = true;
    const load = () => fetchRemoteSupport().then((s) => live && setSupport(s));
    load();
    const timer = setInterval(load, 4000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, []);

  if (support === null) return <div className="rc-page rc-muted">Loading…</div>;
  if (!support.supported) {
    return (
      <div className="rc-page">
        <section className="rc-card">
          <h3>Remote control</h3>
          <p className="rc-muted">This server does not offer remote control yet. Update GitPilot to use it.</p>
        </section>
      </div>
    );
  }
  if (open) {
    return (
      <div className="rc-page">
        <RemoteSession host={open.host} session={open.session} onBack={() => setOpen(null)} />
      </div>
    );
  }
  const local = support.local?.available ? support.local : null;
  return (
    <div className="rc-page">
      <h2>Remote</h2>
      {local && <ThisComputer local={local} onChange={(next) => setSupport({ supported: true, local: next })} />}
      <ApproveCode
        initialCode={pairCode}
        onApproved={() => {
          setRefreshKey((k) => k + 1);
          onPairHandled?.();
        }}
      />
      <Computers refreshKey={refreshKey} onOpen={(host, session) => setOpen({ host, session })} />
      {local && <SessionBridge />}
    </div>
  );
}
