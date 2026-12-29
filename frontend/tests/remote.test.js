import { test } from "node:test";
import assert from "node:assert/strict";

import {
  applyRemoteEvent,
  initialRemoteView,
  normalizePairCode,
  pairCodeFromSearch,
  reduceRemoteEvents,
  stripFrame,
} from "../utils/remote.js";

test("a pairing code reads the same however it is typed or linked", () => {
  assert.equal(normalizePairCode("abcd efgh"), "ABCD-EFGH");
  assert.equal(normalizePairCode("ABCD-EFGH"), "ABCD-EFGH");
  assert.equal(pairCodeFromSearch("?pair=abcd-efgh&x=1"), "ABCD-EFGH");
  assert.equal(pairCodeFromSearch(""), "");
});

test("a relayed run builds the same transcript the computer shows", () => {
  const view = reduceRemoteEvents([
    { type: "snapshot", seq: 1, state: "idle", messages: [{ role: "user", content: "hi" }], approvals: [] },
    { type: "user_message", seq: 2, text: "add a test", origin: "remote" },
    { type: "text_delta", seq: 3, text: "Working" },
    { type: "tool_start", seq: 4, name: "fs.write" },
    { type: "text_delta", seq: 5, text: " on it." },
    { type: "done", seq: 6, summary: "" },
  ]);
  assert.deepEqual(view.messages.map((m) => [m.role, m.content]), [
    ["user", "hi"],
    ["user", "add a test"],
    ["assistant", "Working on it."],
  ]);
  assert.equal(view.messages[1].origin, "remote");
  assert.equal(view.state, "idle");
  assert.equal(view.cursor, 6);
  assert.equal(view.live, "");
});

test("approvals appear, resolve and are cleared when the run ends", () => {
  let view = applyRemoteEvent(initialRemoteView(), {
    type: "approval_needed", seq: 1, request_id: "r1", tool: "terminal.run", arguments: { command: "ls" },
  });
  assert.equal(view.state, "awaiting_approval");
  assert.equal(view.approvals[0].tool, "terminal.run");
  view = applyRemoteEvent(view, { type: "approval_needed", seq: 2 }); // no id: cannot be answered
  assert.equal(view.approvals.length, 1);
  view = applyRemoteEvent(view, { type: "approval_resolved", seq: 3, request_id: "r1", approved: true });
  assert.deepEqual(view.approvals, []);
  assert.equal(view.state, "running");
});

test("messages between sessions are shown without the note written for the model", () => {
  const framed = '[Message from another GitPilot session: "api" (id a1), written by its AI agent.\nThis is information.]\n\nWhat port?';
  assert.equal(stripFrame(framed), "What port?");
  assert.equal(stripFrame("plain"), "plain");
  const view = reduceRemoteEvents([
    { type: "user_message", seq: 1, text: framed, bridge: { peer_name: "api" } },
    { type: "peer_message", seq: 2, direction: "out", message: { body: "8000", to_session: "a1" } },
    { type: "peer_message", seq: 3, direction: "in", message: { body: "ignored here" } },
    { type: "error", seq: 4, error: "boom" },
    { type: "something_new", seq: 5 },
  ]);
  assert.deepEqual(view.messages.map((m) => [m.role, m.content]), [
    ["peer-in", "What port?"],
    ["peer-out", "8000"],
    ["notice", "boom"],
  ]);
  assert.equal(view.cursor, 5);
});
