#!/usr/bin/env node
// Structural verification for the staged Windows PC sensor runtime.
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { computeSourceSha } from "./lib/pc-sensor-runtime.mjs";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const desktopRoot = path.resolve(scriptDir, "..");
const outputRoot = path.join(desktopRoot, "resources", "pc-sensor");
const runtimeDir = path.join(outputRoot, "runtime");
const appDir = path.join(outputRoot, "app");
const sitePackages = path.join(runtimeDir, "Lib", "site-packages");

function fail(message) {
  throw new Error(message);
}

function check(condition, message) {
  if (!condition) fail(message);
}

function walkFiles(dir) {
  if (!fs.existsSync(dir)) return [];
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const abs = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walkFiles(abs));
    else if (entry.isFile()) out.push(abs);
  }
  return out;
}

function treeSize(dir) {
  return walkFiles(dir).reduce((total, file) => total + fs.statSync(file).size, 0);
}

function rel(file) {
  return path.relative(outputRoot, file).split(path.sep).join("/");
}

function main() {
  check(fs.existsSync(outputRoot), `Missing staged output: ${outputRoot}`);

  const manifestPath = path.join(outputRoot, "manifest.json");
  check(fs.existsSync(manifestPath), "Missing staged manifest.json");
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  const actualSourceSha = computeSourceSha(appDir);
  check(
    actualSourceSha === manifest.sourceSha256,
    `Staged app source hash mismatch: manifest ${manifest.sourceSha256}, actual ${actualSourceSha}`,
  );
  for (const moduleName of ["pairing.py", "transport.py", "ipc.py"]) {
    check(
      fs.existsSync(path.join(appDir, "pc_sensor", moduleName)),
      `Missing staged PC sensor module: pc_sensor/${moduleName}`,
    );
  }
  // stdio 引擎已退役网页与托盘：这两类资源不得再出现在 staged 产物里
  for (const legacyDir of ["static", "assets"]) {
    check(
      !fs.existsSync(path.join(appDir, legacyDir)),
      `Legacy staged directory must be gone: app/${legacyDir}`,
    );
  }

  const pythonExe = path.join(runtimeDir, "python.exe");
  check(fs.existsSync(pythonExe), "Missing runtime/python.exe");
  const fileResult = spawnSync("file", ["-b", pythonExe], { encoding: "utf8" });
  check(!fileResult.error && fileResult.status === 0, `file command failed for runtime/python.exe`);
  const fileDescription = fileResult.stdout.trim();
  check(/PE32\+/.test(fileDescription), `runtime/python.exe is not PE32+: ${fileDescription}`);

  const requiredPyds = [
    "PIL/_imaging.cp311-win_amd64.pyd",
    "psutil/_psutil_windows.pyd",
  ];
  for (const relative of requiredPyds) {
    const target = path.join(sitePackages, ...relative.split("/"));
    check(fs.existsSync(target), `Missing required extension module: ${relative}`);
  }

  // HTTP / 托盘依赖已从 requirements 删除，staged 运行时不得再带上它们
  for (const retired of ["fastapi", "uvicorn", "pydantic", "starlette", "pystray"]) {
    check(
      !fs.existsSync(path.join(sitePackages, retired)),
      `Retired dependency still staged: site-packages/${retired}`,
    );
  }

  const allFiles = walkFiles(outputRoot);
  const soFiles = allFiles.filter((file) => file.endsWith(".so"));
  check(soFiles.length === 0, `Found Linux shared objects: ${soFiles.map(rel).join(", ")}`);

  const forbidden = new Set([
    "config.json",
    "pc_sensor_config.json",
    "pc-sensor.log",
    "Kinship-PCSensor.exe",
    "Axeuh-PCSensor.exe",
  ]);
  for (const file of allFiles) {
    const name = path.basename(file);
    check(!forbidden.has(name), `Forbidden staged file: ${rel(file)}`);
    check(!name.includes(".bak-"), `Forbidden backup file: ${rel(file)}`);
  }

  const runtimeBytes = treeSize(runtimeDir);
  const appBytes = treeSize(appDir);
  const mib = 1024 * 1024;
  // 体积基线（stdio 引擎，2026-11-18 调整）：
  // 删除 fastapi/starlette/uvicorn/pydantic/pystray 后运行时只保留 Python 3.11
  // embed + Pillow + psutil + mss + winsdk；winsdk（Windows.Media.Ocr，
  // 单文件 _winrt.pyd 约 42 MiB）仍是唯一的大体积依赖，因此上限保持 110 MiB，
  // 下限从 35 MiB 下调到 30 MiB（HTTP 栈不再占位）；app 源码只剩 Python 文件，
  // 上限从 5 MiB 收紧到 2 MiB。
  check(runtimeBytes >= 30 * mib, `Runtime is too small: ${(runtimeBytes / mib).toFixed(1)} MiB`);
  check(runtimeBytes <= 110 * mib, `Runtime is too large: ${(runtimeBytes / mib).toFixed(1)} MiB`);
  check(appBytes < 2 * mib, `App source is too large: ${(appBytes / mib).toFixed(1)} MiB`);

  const pthPath = path.join(runtimeDir, "python311._pth");
  check(fs.existsSync(pthPath), "Missing runtime/python311._pth");
  const pthLines = fs.readFileSync(pthPath, "utf8").split(/\r?\n/).map((line) => line.trim());
  check(pthLines.includes("..\\app"), "python311._pth is missing the ..\\app entry");

  console.log(
    `runtime ${(runtimeBytes / mib).toFixed(1)} MiB (limits 30-110, HTTP/tray deps removed), ` +
      `app ${(appBytes / mib).toFixed(1)} MiB (limit 2, source-only), ${allFiles.length} files`,
  );
  console.log("RUNTIME_OK");
}

try {
  main();
} catch (error) {
  console.error(`RUNTIME_FAILED: ${error.message}`);
  process.exit(1);
}
