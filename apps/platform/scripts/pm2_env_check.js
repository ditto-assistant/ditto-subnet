// Prove that a running pm2 app has the settings that are on disk now.
//
// WHY THIS EXISTS: `pm2 reload <ecosystem.config.js> --only <app> --update-env`
// keeps the OLD environment of an online app (reproduced with pm2 7.0.3; see
// scripts/update.sh). Two deploys passed the health and commit gates while the
// API still ran with a setting that had been replaced in .env. A process that
// answers 200 on the right commit can still be running on old settings, so this
// asks the process itself.
//
// Usage (the caller must have sourced the env files into its own environment):
//   pm2 jlist | node scripts/pm2_env_check.js <ecosystem.config.js> <app> <env-file>...
//
// Compares every setting assigned in the env files, with the app's own
// ecosystem `env` block taking precedence, exactly as pm2 applies it. Values are
// compared as one SHA-256 digest. Neither a value nor a digest is ever printed:
// deploy logs are public and a digest of a short setting can be guessed. On a
// mismatch only setting NAMES are printed.
//
// Exit: 0 current, 1 stale, 2 could not tell (the caller must treat as failure).

"use strict";

const crypto = require("crypto");
const fs = require("fs");
const path = require("path");

function cannotTell(why) {
  console.error(`pm2_env_check: ${why}`);
  process.exit(2);
}

const [configArg, name, ...envFiles] = process.argv.slice(2);
if (!configArg || !name || envFiles.length === 0) {
  cannotTell("usage: pm2 jlist | node pm2_env_check.js <ecosystem> <app> <env-file>...");
}

// Fixed messages only: a parser's own error can quote the text it failed on.
let app;
try {
  app = require(path.resolve(configArg)).apps.find((entry) => entry.name === name);
} catch {
  cannotTell("cannot load the ecosystem file");
}
if (!app) cannotTell(`${name} is not in the ecosystem file`);
const appEnv = app.env || {};

const keys = new Set(Object.keys(appEnv));
for (const file of envFiles) {
  let text;
  try {
    text = fs.readFileSync(file, "utf8");
  } catch {
    cannotTell(`cannot read ${path.basename(file)}`);
  }
  for (const match of text.matchAll(/^[ \t]*(?:export[ \t]+)?([A-Za-z_]\w*)=/gm)) {
    keys.add(match[1]);
  }
}

let proc;
try {
  const raw = fs.readFileSync(0, "utf8");
  // pm2 can print a banner before the JSON.
  proc = JSON.parse(raw.slice(raw.indexOf("["))).find((entry) => entry.name === name);
} catch {
  cannotTell("cannot read the pm2 process list");
}
if (!proc || !proc.pid) cannotTell(`${name} has no running process`);

// What the kernel gave the process at exec is the real answer. pm2's own record
// is only what pm2 meant to pass, so it is used only where /proc does not exist
// (a developer's macOS).
let running;
if (process.platform === "linux") {
  try {
    running = Object.fromEntries(
      fs
        .readFileSync(`/proc/${proc.pid}/environ`, "utf8")
        .split("\0")
        .filter((entry) => entry.includes("="))
        .map((entry) => [
          entry.slice(0, entry.indexOf("=")),
          entry.slice(entry.indexOf("=") + 1),
        ]),
    );
  } catch {
    cannotTell(`cannot read the environment of ${name}`);
  }
} else {
  running = proc.pm2_env || {};
}

const has = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
const read = (object, key) => (has(object, key) ? String(object[key]) : null);
const names = [...keys].sort();
const want = names.map((key) => [key, has(appEnv, key) ? String(appEnv[key]) : read(process.env, key)]);
const have = names.map((key) => [key, read(running, key)]);
const digest = (rows) =>
  crypto.createHash("sha256").update(JSON.stringify(rows)).digest("hex");

if (digest(want) !== digest(have)) {
  const stale = names.filter((_, index) => want[index][1] !== have[index][1]);
  console.error(`${name} is running with old settings: ${stale.join(", ")}`);
  process.exit(1);
}
console.log(`${name} is running with the current settings (${names.length} checked)`);
