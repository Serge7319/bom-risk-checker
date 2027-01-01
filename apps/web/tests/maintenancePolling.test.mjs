import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

test("shell polls public maintenance status and derives the display role from the session", () => {
  const shell = readFileSync(new URL("../src/components/Shell.tsx", import.meta.url), "utf8");
  assert.match(shell, /fetchPublicServiceStatus\(\)\.then\(status => \(\{ \.\.\.status, is_admin: isAdmin \}\)\)/);
  assert.match(shell, /loadMaintenance\(maintenanceCacheKey, session\.platform_role === "admin"\)/);
  assert.doesNotMatch(shell, /fetchRuntimeMaintenance/);
});
