#!/usr/bin/env node
/**
 * openclaw@2026.7.33 publishes an npm-shrinkwrap.json. Parent package.json
 * overrides are recorded by `npm explain` but do not replace the nested
 * shrinkwrapped copies under node_modules/openclaw/node_modules, so Dependabot
 * HIGH floors must be forced onto disk after install.
 *
 * Adopting Dependabot #3398 (openclaw 2026.10.10) removes the shrinkwrap and
 * clears most floors, but also removes openclaw/extension-api and changes
 * session storage — that needs a separate adapter migration, not a silent
 * security bump here.
 */
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const openclawDir = path.join(root, "node_modules", "openclaw");
const openclawAiDir = path.join(root, "node_modules", "@openclaw", "ai");

const openclawFloors = {
  "@hono/node-server": "2.1.6",
  "@modelcontextprotocol/sdk": "1.32.0",
  "body-parser": "2.4.0",
  "brace-expansion": "5.0.12",
  "cross-spawn": "7.1.1",
  "css-what": "8.1.0",
  "fast-uri": "3.1.9",
  glob: "14.0.6",
  hono: "4.13.16",
  "ip-address": "10.7.4",
  minimatch: "11.0.10",
  protobufjs: "7.6.6",
  qs: "6.16.1",
  tar: "8.0.2",
  undici: "8.12.2",
  ws: "8.23.0",
  zod: "4.6.6",
};

const openclawAiFloors = {
  protobufjs: "7.6.6",
  ws: "8.23.0",
  zod: "4.6.6",
};

function patchDir(label, targetDir, floors) {
  if (!fs.existsSync(targetDir)) {
    console.log(`force-patched-transitives: ${label} not installed; skipping`);
    return;
  }

  const specs = Object.entries(floors).map(([name, version]) => `${name}@${version}`);
  const result = spawnSync(
    "npm",
    [
      "install",
      ...specs,
      "--prefix",
      // Windows shell mode joins args; quote so spaces in the checkout path stay one token.
      process.platform === "win32" ? `"${targetDir}"` : targetDir,
      "--no-save",
      "--no-package-lock",
      "--no-fund",
      "--no-audit",
      "--ignore-scripts",
    ],
    { cwd: root, encoding: "utf8", shell: process.platform === "win32" },
  );

  if (result.error) {
    process.stderr.write(
      `force-patched-transitives: failed to run npm for ${label}: ${result.error.message}\n`,
    );
    process.exit(1);
  }
  if (result.status !== 0) {
    process.stderr.write(result.stdout || "");
    process.stderr.write(result.stderr || "");
    process.exit(result.status ?? 1);
  }

  for (const [name, version] of Object.entries(floors)) {
    const pkgPath = path.join(targetDir, "node_modules", ...name.split("/"), "package.json");
    if (!fs.existsSync(pkgPath)) {
      console.error(`force-patched-transitives: missing ${pkgPath}`);
      process.exit(1);
    }
    const actual = JSON.parse(fs.readFileSync(pkgPath, "utf8")).version;
    if (actual !== version) {
      console.error(
        `force-patched-transitives: ${label} ${name} expected ${version}, found ${actual}`,
      );
      process.exit(1);
    }
    console.log(`force-patched-transitives: ${label} ${name}@${actual}`);
  }
}

patchDir("openclaw", openclawDir, openclawFloors);
patchDir("@openclaw/ai", openclawAiDir, openclawAiFloors);
