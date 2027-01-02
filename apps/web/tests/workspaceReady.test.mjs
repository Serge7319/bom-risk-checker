import test from "node:test";
import assert from "node:assert/strict";
import { afterWorkspaceReady, isPriorityWorkspace, markWorkspaceReady, resetWorkspaceReady } from "../src/lib/workspaceReady.ts";

test("only priority workspaces defer optional shell work", () => {
  assert.equal(isPriorityWorkspace("/procurement"), true);
  assert.equal(isPriorityWorkspace("/reports"), true);
  assert.equal(isPriorityWorkspace("/reports/123"), true);
  assert.equal(isPriorityWorkspace("/reports-other"), false);
  assert.equal(isPriorityWorkspace("/"), false);
});

test("readiness is scoped to the current path and can be cancelled", () => {
  const target = new EventTarget();
  const timers = new Map();
  let id = 0;
  globalThis.window = {
    location: { pathname: "/procurement" },
    setTimeout: callback => { timers.set(++id, callback); return id; },
    clearTimeout: key => timers.delete(key),
    addEventListener: target.addEventListener.bind(target),
    removeEventListener: target.removeEventListener.bind(target),
    dispatchEvent: target.dispatchEvent.bind(target),
  };
  try {
    let calls = 0;
    resetWorkspaceReady();
    const cancel = afterWorkspaceReady("/procurement", () => calls++);
    markWorkspaceReady("/reports");
    assert.equal(calls, 0);
    markWorkspaceReady("/procurement");
    assert.equal(calls, 1);
    assert.equal(timers.size, 0);
    cancel();
    afterWorkspaceReady("/procurement", () => calls++);
    assert.equal(calls, 2);
    resetWorkspaceReady();
    const stop = afterWorkspaceReady("/procurement", () => calls++);
    stop();
    markWorkspaceReady("/procurement");
    assert.equal(calls, 2);
    resetWorkspaceReady();
    afterWorkspaceReady("/procurement", () => calls++);
    [...timers.values()][0]();
    assert.equal(calls, 3);
    assert.equal(timers.size, 0);
  } finally {
    resetWorkspaceReady();
    delete globalThis.window;
  }
});
