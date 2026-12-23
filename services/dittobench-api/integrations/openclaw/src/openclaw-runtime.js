import { createRequire } from "node:module";
import path from "node:path";
import { pathToFileURL } from "node:url";

const require = createRequire(import.meta.url);
const entry = require.resolve("openclaw");
export const openclawRoot = path.dirname(path.dirname(entry));

let memoryRuntimePromise;
export async function loadMemoryRuntime() {
  memoryRuntimePromise ??= import(
    pathToFileURL(path.join(openclawRoot, "dist/extensions/memory-core/runtime-api.js")).href
  );
  return memoryRuntimePromise;
}

export async function loadAgentRuntime() {
  // 2026.8 removed extension-api. These distribution entry points are
  // coupled to the exact integrity-pinned npm release and exercised by the adapter tests.
  const load = (file) => import(pathToFileURL(path.join(openclawRoot, "dist", file)).href);
  const { runEmbeddedAgent } = await load("run-embedded.runtime.js");
  const { createOperationalRunInstanceRef, prepareAgentRunAdmission } =
    await load("admitted-run-context-BpXYDyIq.js");
  return {
    async runEmbeddedAgent(params) {
      const { runId, agentId, config } = params;
      const admission = prepareAgentRunAdmission({
        cfg: config,
        operationalRunInstance: createOperationalRunInstanceRef(runId),
        facts: {
          runId,
          agentId,
          ingress: { kind: "api", boundary: "dittobench.run", state: "present" },
        },
      });
      try {
        return await runEmbeddedAgent({ ...params, preparedRunAdmission: admission });
      } finally {
        admission.close();
      }
    },
  };
}
