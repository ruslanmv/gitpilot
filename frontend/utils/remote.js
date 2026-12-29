// Remote control and the session bridge: API calls and the pure logic behind
// the panel. A session followed from another device arrives as the same
// events the chat streams, replayed through the relay, so the view is built by
// folding events into a small state object (applyRemoteEvent).

import { authFetch, authFetchJSON } from "./api.js";

/** "abcd efgh" → "ABCD-EFGH"; anything that is not eight characters is returned trimmed. */
export function normalizePairCode(raw) {
  const code = String(raw || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
  return code.length === 8 ? `${code.slice(0, 4)}-${code.slice(4)}` : code;
}

/** The pairing code carried by a ``?pair=`` link, or "". */
export function pairCodeFromSearch(search) {
  try {
    return normalizePairCode(new URLSearchParams(search || "").get("pair"));
  } catch {
    return "";
  }
}

export function initialRemoteView() {
  return { messages: [], live: "", approvals: [], state: "idle", cursor: 0, activity: "" };
}

function flushLive(view, fallback = "") {
  const text = view.live || fallback;
  if (!text) return view;
  return {
    ...view,
    live: "",
    messages: [...view.messages, { role: "assistant", content: text }],
  };
}

/** Fold one relayed event into the view. Unknown events only move the cursor. */
export function applyRemoteEvent(view, event) {
  if (!event || typeof event !== "object") return view;
  let next = { ...view, cursor: Math.max(view.cursor, Number(event.seq) || 0) };
  switch (event.type) {
    case "snapshot":
      return {
        ...next,
        live: "",
        activity: "",
        state: event.state || "idle",
        approvals: Array.isArray(event.approvals) ? event.approvals : [],
        messages: (event.messages || []).map((m) => ({
          role: m.bridge ? (m.bridge.direction === "in" ? "peer-in" : "peer-out") : m.role,
          content: m.bridge && m.bridge.direction === "in" ? peerText(m) : m.content,
          origin: m.origin || null,
          peer: m.bridge ? m.bridge.peer_name : null,
        })),
      };
    case "user_message":
      next = flushLive(next);
      return {
        ...next,
        state: "running",
        messages: [
          ...next.messages,
          event.bridge
            ? { role: "peer-in", content: stripFrame(event.text), peer: event.bridge.peer_name }
            : { role: "user", content: event.text, origin: event.origin || null },
        ],
      };
    case "text_delta":
      return { ...next, state: "running", live: next.live + (event.text || "") };
    case "tool_start":
      return { ...next, state: "running", activity: `Running ${event.name || "a tool"}…` };
    case "tool_result":
      return { ...next, activity: "" };
    case "approval_needed":
      if (!event.request_id) return next;
      return {
        ...next,
        state: "awaiting_approval",
        approvals: [
          ...next.approvals.filter((a) => a.request_id !== event.request_id),
          {
            request_id: event.request_id,
            tool: event.tool,
            arguments: event.arguments,
            summary: event.summary || "",
            risk_level: event.risk_level || "",
          },
        ],
      };
    case "approval_resolved": {
      const approvals = next.approvals.filter((a) => a.request_id !== event.request_id);
      return { ...next, approvals, state: approvals.length ? "awaiting_approval" : "running" };
    }
    case "done":
      next = flushLive(next, event.summary || "");
      return { ...next, state: "idle", approvals: [], activity: "" };
    case "error":
      next = flushLive(next);
      return {
        ...next,
        state: "idle",
        approvals: [],
        activity: "",
        messages: [...next.messages, { role: "notice", level: "error", content: event.error || "The run failed." }],
      };
    case "peer_message":
      if (event.direction !== "out" || !event.message) return next;
      return {
        ...next,
        messages: [
          ...next.messages,
          { role: "peer-out", content: event.message.body, peer: event.message.to_session },
        ],
      };
    case "remote_notice":
      return {
        ...next,
        messages: [...next.messages, { role: "notice", level: event.level || "info", content: event.text || "" }],
      };
    default:
      return next;
  }
}

/** The body of a bridged message without the bracketed note written for the model. */
export function stripFrame(text) {
  const value = String(text || "");
  const end = value.indexOf("]\n\n");
  return value.startsWith("[Message from another GitPilot session") && end > 0
    ? value.slice(end + 3)
    : value;
}

function peerText(message) {
  return stripFrame(message.content);
}

export function reduceRemoteEvents(events, view = initialRemoteView()) {
  return (events || []).reduce(applyRemoteEvent, view);
}

// -- API ---------------------------------------------------------------------

const json = (body) => ({ method: "POST", body: JSON.stringify(body || {}) });

/**
 * What this backend offers. Older backends answer 404 for these routes; the
 * panel then hides itself instead of showing errors.
 */
export async function fetchRemoteSupport() {
  try {
    const response = await authFetch("/api/remote/local/status");
    if (!response.ok) return { supported: false, local: null };
    return { supported: true, local: await response.json() };
  } catch {
    return { supported: false, local: null };
  }
}

export const enableLocalRemote = (options) => authFetchJSON("/api/remote/local/enable", json(options));
export const disableLocalRemote = () => authFetchJSON("/api/remote/local/disable", json());
export const unpairLocalRemote = () => authFetchJSON("/api/remote/local/unpair", json());

export const lookupPairing = (code) =>
  authFetchJSON(`/api/remote/pair/lookup?user_code=${encodeURIComponent(normalizePairCode(code))}`);
export const decidePairing = (code, approve) =>
  authFetchJSON("/api/remote/pair/approve", json({ user_code: normalizePairCode(code), approve }));

export const fetchRemoteHosts = () => authFetchJSON("/api/remote/hosts");
export const removeRemoteHost = (id) =>
  authFetchJSON(`/api/remote/hosts/${encodeURIComponent(id)}`, { method: "DELETE" });
export const fetchRemoteEvents = (hostId, sessionId, after, wait = 20, signal) =>
  authFetchJSON(
    `/api/remote/hosts/${encodeURIComponent(hostId)}/events?session_id=${encodeURIComponent(
      sessionId,
    )}&after=${after}&wait=${wait}`,
    { signal },
  );
export const sendRemoteCommand = (hostId, command) =>
  authFetchJSON(`/api/remote/hosts/${encodeURIComponent(hostId)}/commands`, json(command));

export const fetchBridgePeers = (sessionId = "") =>
  authFetchJSON(`/api/bridge/peers?session_id=${encodeURIComponent(sessionId)}`);
export const fetchBridgeInbox = (sessionId) =>
  authFetchJSON(`/api/bridge/inbox?session_id=${encodeURIComponent(sessionId)}`);
export const sendBridgeMessage = (message) => authFetchJSON("/api/bridge/send", json(message));
