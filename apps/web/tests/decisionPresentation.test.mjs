import test from "node:test";
import assert from "node:assert/strict";
import { decisionAppearance } from "../src/lib/decisionPresentation.ts";

test("decision colors follow recorded decisions", () => {
  assert.equal(decisionAppearance("approve_alternate", "").tone, "approved");
  assert.equal(decisionAppearance("accept_residual_risk", "").tone, "override");
  assert.equal(decisionAppearance("hold_for_review", "").tone, "hold");
  assert.equal(decisionAppearance("retain_current_part", "Retain current part").tone, "neutral");
});
