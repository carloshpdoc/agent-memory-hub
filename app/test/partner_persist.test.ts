import { describe, it, expect } from "vitest";
import { Partner, type PartnerDeps, type Delegation } from "../src/partner.js";

function depsStub(): PartnerDeps {
  let n = 0;
  return {
    open: async () => `w${++n}`,
    label: (k) => k,
    cwd: () => "/r",
    busy: () => false,
    prompt: () => {},
    notice: () => {},
  };
}

const TASK = { agente: "codex", tarefa: "fazer X", pronto_quando: "testes passam" };

describe("Partner persiste cada transição", () => {
  it("grava trabalhando na criação e concluida no fim", async () => {
    const seen: { id: string; state: string }[] = [];
    const p = new Partner(depsStub(), (d: Delegation) => seen.push({ id: d.id, state: d.state }));
    await p.call("c1", "delegar", TASK);
    await p.call("w1", "concluir", { status: "feito", resumo: "ok", evidencias: ["saída"] });
    expect(seen).toEqual([
      { id: "d1", state: "trabalhando" },   // criação
      { id: "d1", state: "concluida" },     // fim
    ]);
  });

  it("grava perguntou quando o worker pergunta", async () => {
    const seen: string[] = [];
    const p = new Partner(depsStub(), (d: Delegation) => seen.push(d.state));
    await p.call("c1", "delegar", TASK);
    await p.call("w1", "perguntar", { pergunta: "qual?" });
    expect(seen).toEqual(["trabalhando", "perguntou"]);
  });
});
