// Runs the Python poller tests under `npm test`, so CI covers scripts/poll.py too. Standard library only.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

test("scripts/poll.py (python unittest)", () => {
  const r = spawnSync("python3", ["-B", fileURLToPath(new URL("./test_poll.py", import.meta.url))], { encoding: "utf8" });
  assert.equal(r.status, 0, r.error?.message ?? r.stderr);
  assert.match(r.stderr, /Ran [1-9]\d* tests/);
});
