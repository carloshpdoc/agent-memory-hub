import { describe, it, expect } from "vitest";
import { scrubEnv } from "../src/agents.js";

describe("scrubEnv", () => {
  it("remove os segredos do hub mas mantém o que o agente precisa", () => {
    const out = scrubEnv({
      PATH: "/usr/bin",
      HOME: "/home/x",
      ANTHROPIC_API_KEY: "sk-ant-keep", // chave do provedor do próprio agente: fica
      SUPABASE_SECRET_KEY: "service-role-strip",
      SUPABASE_PUBLISHABLE_KEY: "anon-strip",
      EMBED_KEY: "strip",
      DATABASE_URL: "postgres://user:pw@host/db",
      SSH_KEY: "strip",
      LLAMACPP_API_KEY: "strip",
    });
    expect(out.PATH).toBe("/usr/bin");
    expect(out.HOME).toBe("/home/x");
    expect(out.ANTHROPIC_API_KEY).toBe("sk-ant-keep");
    for (const k of [
      "SUPABASE_SECRET_KEY",
      "SUPABASE_PUBLISHABLE_KEY",
      "EMBED_KEY",
      "DATABASE_URL",
      "SSH_KEY",
      "LLAMACPP_API_KEY",
    ]) {
      expect(out[k], `${k} deveria ter sido removido`).toBeUndefined();
    }
  });

  it("remove qualquer *_SECRET_KEY futuro (rede de segurança)", () => {
    const out = scrubEnv({ FOO_SECRET_KEY: "x", BAR_API_KEY: "keep" });
    expect(out.FOO_SECRET_KEY).toBeUndefined();
    expect(out.BAR_API_KEY).toBe("keep"); // _API_KEY não é segredo do hub
  });
});
