/**
 * Enforcement de `pode_editar` no nível do SO (macOS sandbox-exec).
 *
 * O escopo de escrita de um worker era só texto do prompt — sem enforçamento. Aqui ele vira
 * uma regra do SO: negar escrita DENTRO da árvore do workspace, reabrindo só os caminhos do
 * `pode_editar`. Não enjaulamos o processo inteiro de propósito — o agente ainda escreve nos
 * próprios caches/config fora do workspace e continua funcionando; a ameaça que fechamos é o
 * worker escopado mexer no resto do projeto. `canEdit` vazio => workspace inteiro read-only.
 *
 * Falha fechada: sem darwin ou sem sandbox-exec, lança — não roda sem sandbox (igual ao
 * work_snapshot.py do hub). A última regra casada vence no SBPL, por isso allow-default,
 * depois deny-no-workspace, depois allow-nos-escopos.
 */
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

import type { LaunchSpec } from "./agents.js";

/** Escapa uma string para um literal SBPL ("..."): barra invertida e aspas. */
function sbplString(s: string): string {
  return `"${s.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;
}

/**
 * Resolve uma entrada de pode_editar (relativa ao cwd, pode ter glob) para um subpath absoluto
 * DENTRO do cwd. Corta no primeiro metachar de glob e descarta o que escapar do cwd.
 */
export function scopeSubpath(cwd: string, entry: string): string | null {
  const cleaned = entry.trim();
  if (!cleaned) return null;
  const firstGlob = cleaned.search(/[*?[\]{}]/);
  let rel = firstGlob >= 0 ? cleaned.slice(0, firstGlob) : cleaned;
  rel = rel.replace(/\/+$/, "");               // tira barra final
  if (!rel) return cwd;                         // "**" sozinho => o cwd inteiro
  const abs = path.resolve(cwd, rel);
  const within = abs === cwd || abs.startsWith(cwd + path.sep);
  return within ? abs : null;                   // fora do cwd: descarta (allow-default cobre)
}

/** Gera o perfil SBPL. Puro e testável. */
export function buildWriteScopeProfile(cwd: string, canEdit: string[]): string {
  const absCwd = path.resolve(cwd);
  const scopes = Array.from(
    new Set(canEdit.map((e) => scopeSubpath(absCwd, e)).filter((s): s is string => s !== null)),
  );
  const lines = [
    "(version 1)",
    "(allow default)",
    `(deny file-write* (subpath ${sbplString(absCwd)}))`,
  ];
  if (scopes.length) {
    lines.push(`(allow file-write* ${scopes.map((s) => `(subpath ${sbplString(s)})`).join(" ")})`);
  }
  return lines.join("\n") + "\n";
}

function sandboxExecPath(): string | null {
  for (const p of ["/usr/bin/sandbox-exec", "/bin/sandbox-exec"]) {
    if (fs.existsSync(p)) return p;
  }
  const which = spawnSync("sh", ["-c", "command -v sandbox-exec"], { encoding: "utf8" });
  const found = which.stdout.trim();
  return found || null;
}

/**
 * Envolve um LaunchSpec no sandbox com o escopo de escrita do worker. Falha fechada:
 * lança se não for macOS ou não houver sandbox-exec — não existe caminho "roda sem sandbox".
 */
export function wrapWithSandbox(
  spec: LaunchSpec,
  opts: { cwd: string; canEdit: string[] },
): LaunchSpec {
  if (process.platform !== "darwin") {
    throw new Error("pode_editar só é enforçável via sandbox no macOS; recusando delegação sem sandbox");
  }
  const sx = sandboxExecPath();
  if (!sx) {
    throw new Error("sandbox-exec não encontrado; recusando delegação sem enforçar pode_editar");
  }
  const profile = buildWriteScopeProfile(opts.cwd, opts.canEdit);
  return { command: sx, args: ["-p", profile, spec.command, ...spec.args], env: spec.env };
}
