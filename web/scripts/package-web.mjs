import { cpSync, rmSync } from "node:fs";
import { realpath } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = await realpath(fileURLToPath(new URL("../../", import.meta.url)));
const target = path.join(root, "src", "didwhat", "_web");

async function clearGenerated(directory) {
  let resolved = directory;
  try {
    resolved = await realpath(directory);
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }
  const relative = path.relative(root, resolved);
  if (!relative || path.isAbsolute(relative) || relative === ".." || relative.startsWith(".." + path.sep)) {
    throw new Error("Generated Web assets resolve outside their repository");
  }
  rmSync(directory, { recursive: true, force: true });
}

await clearGenerated(target);
// Setuptools reuses build/lib and otherwise carries removed asset versions into later wheels.
await clearGenerated(path.join(root, "build", "lib", "didwhat", "_web"));
cpSync(path.join(root, "web", "dist"), target, { recursive: true });
