/**
 * Persistência das delegações num append-log JSONL (mesmo padrão do spool do app), em
 * ~/.agent-console/delegations.jsonl. Sem dependência nova.
 *
 * Recovery tem um limite físico: os processos dos workers são mortos quando o app fecha, então
 * não há como "resumir" um agente vivo. O que isto garante: (a) os registros e resultados
 * sobrevivem ao fim do app e ao abort da chamada MCP; (b) no próximo start, qualquer delegação
 * que ficou "trabalhando"/"perguntou" é marcada como interrompida — visível, não perdida em
 * silêncio. Nunca fingimos exactly-once nem resume.
 */
import fs from "node:fs";

/** O que gravamos por evento. Snapshot pequeno — nada de segredo, task já vem clipada. */
export interface DelegationRecord {
  ts: string;
  id: string;
  from: string;
  to?: string;
  agent: string;
  state: string;
  canEdit?: string[];
}

const ACTIVE = new Set(["trabalhando", "perguntou"]);

/** Append de um evento. Best-effort: uma falha de disco não derruba a delegação, mas não é
 *  engolida em silêncio — vai pro stderr. */
export function appendDelegation(path: string, rec: DelegationRecord): void {
  try {
    fs.appendFileSync(path, JSON.stringify(rec) + "\n");
  } catch (err) {
    process.stderr.write(`[delegationLog] falha ao gravar ${rec.id}: ${String(err)}\n`);
  }
}

/** Último estado conhecido por id, na ordem em que apareceram. */
export function loadDelegations(path: string): Map<string, DelegationRecord> {
  const last = new Map<string, DelegationRecord>();
  let text: string;
  try {
    text = fs.readFileSync(path, "utf8");
  } catch {
    return last;   // sem arquivo ainda
  }
  let bad = 0;
  for (const line of text.split("\n")) {
    const s = line.trim();
    if (!s) continue;
    try {
      const rec = JSON.parse(s) as DelegationRecord;
      if (rec && typeof rec.id === "string") last.set(rec.id, rec);
    } catch {
      bad += 1;   // linha corrompida contada, não engolida
    }
  }
  if (bad) process.stderr.write(`[delegationLog] ${bad} linha(s) ilegível(is) em ${path}\n`);
  return last;
}

/**
 * No start: marca como "interrompida" toda delegação cujo último estado ficou ativo (o worker
 * já não existe). Grava o marcador e devolve os ids afetados, para o app avisar.
 */
export function reconcile(path: string, now = () => new Date().toISOString()): string[] {
  const last = loadDelegations(path);
  const interrupted: string[] = [];
  for (const rec of last.values()) {
    if (ACTIVE.has(rec.state)) {
      appendDelegation(path, { ...rec, ts: now(), state: "interrompida" });
      interrupted.push(rec.id);
    }
  }
  return interrupted;
}
