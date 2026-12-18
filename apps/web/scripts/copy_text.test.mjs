import assert from "node:assert/strict";
import test from "node:test";
import { copyText } from "../src/lib/copyText.ts";

async function withClipboard({ writeText, execCommand }, run) {
  const originals = new Map(
    ["navigator", "document", "HTMLElement"].map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]),
  );
  const events = [];
  class Element {
    style = {};
    value = "";
    setAttribute() {}
    focus() { events.push("focus"); }
    select() { events.push("select"); }
    setSelectionRange(start, end) { events.push(["range", start, end]); }
    remove() { events.push("remove"); }
  }
  const doc = {
    activeElement: new Element(),
    body: { appendChild() { events.push("append"); } },
    createElement() { return new Element(); },
    execCommand: execCommand && ((command) => {
      events.push(command);
      return execCommand(command);
    }),
  };
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { clipboard: writeText && { writeText } } });
  Object.defineProperty(globalThis, "document", { configurable: true, value: doc });
  Object.defineProperty(globalThis, "HTMLElement", { configurable: true, value: Element });
  try {
    await run(events);
  } finally {
    for (const [key, descriptor] of originals) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  }
}

test("uses the Clipboard API when it succeeds", async () => {
  let copied;
  await withClipboard({ writeText: async (text) => { copied = text; } }, async (events) => {
    assert.equal(await copyText("https://example.com/link"), true);
    assert.equal(copied, "https://example.com/link");
    assert.deepEqual(events, []);
  });
});

test("falls back to a selected textarea after permission is denied", async () => {
  await withClipboard({
    writeText: async () => { throw new Error("browser denied clipboard"); },
    execCommand: () => true,
  }, async (events) => {
    assert.equal(await copyText("link"), true);
    assert.deepEqual(events, ["append", "focus", "select", ["range", 0, 4], "copy", "remove", "focus"]);
  });
});

test("returns false when both methods fail and removes the temporary field", async () => {
  for (const execCommand of [() => false, () => { throw new Error("copy denied"); }, undefined]) {
    await withClipboard({ writeText: async () => { throw new Error("denied"); }, execCommand }, async (events) => {
      assert.equal(await copyText("link"), false);
      assert.ok(events.includes("remove"));
    });
  }
});

test("uses the fallback when the Clipboard API is absent", async () => {
  await withClipboard({ execCommand: () => true }, async () => {
    assert.equal(await copyText("link"), true);
  });
});
