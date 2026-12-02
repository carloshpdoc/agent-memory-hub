import { describe, it, expect } from "vitest";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { appendDelegation, loadDelegations, reconcile } from "../src/delegationLog.js";

function tmpLog(): string {
  return join(mkdtempSync(join(tmpdir(), "amh-dlg-")), "delegations.jsonl");
}

describe("delegationLog", () => {
  it("append + load devolve o último estado por id", () => {
    const p = tmpLog();
    appendDelegation(p, { ts: "t1", id: "d1", from: "s1", agent: "codex", state: "trabalhando" });
    appendDelegation(p, { ts: "t2", id: "d1", from: "s1", agent: "codex", state: "concluida" });
    appendDelegation(p, { ts: "t3", id: "d2", from: "s1", agent: "claude", state: "trabalhando" });
    const last = loadDelegations(p);
    expect(last.get("d1")?.state).toBe("concluida");   // último vence
    expect(last.get("d2")?.state).toBe("trabalhando");
  });

  it("reconcile marca as ativas como interrompidas e devolve os ids", () => {
    const p = tmpLog();
    appendDelegation(p, { ts: "t1", id: "d1", from: "s1", agent: "codex", state: "concluida" });
    appendDelegation(p, { ts: "t2", id: "d2", from: "s1", agent: "claude", state: "trabalhando" });
    appendDelegation(p, { ts: "t3", id: "d3", from: "s1", agent: "cursor", state: "perguntou" });
    const got = reconcile(p, () => "tX");
    expect(got.sort()).toEqual(["d2", "d3"]);           // só as ativas
    const after = loadDelegations(p);
    expect(after.get("d2")?.state).toBe("interrompida");
    expect(after.get("d3")?.state).toBe("interrompida");
    expect(after.get("d1")?.state).toBe("concluida");   // terminal fica
  });

  it("reconcile é idempotente (interrompida não é mais ativa)", () => {
    const p = tmpLog();
    appendDelegation(p, { ts: "t1", id: "d1", from: "s1", agent: "codex", state: "trabalhando" });
    expect(reconcile(p, () => "tX")).toEqual(["d1"]);
    expect(reconcile(p, () => "tY")).toEqual([]);        // segunda vez: nada ativo
  });

  it("linha corrompida não derruba o load", () => {
    const p = tmpLog();
    appendDelegation(p, { ts: "t1", id: "d1", from: "s1", agent: "codex", state: "trabalhando" });
    require("node:fs").appendFileSync(p, "{lixo não-json\n");
    expect(loadDelegations(p).get("d1")?.state).toBe("trabalhando");
    expect(readFileSync(p, "utf8")).toContain("lixo");  // o arquivo não foi reescrito
  });
});
