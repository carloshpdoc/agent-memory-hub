import { describe, it, expect } from "vitest";
import { scopeSubpath, buildWriteScopeProfile, wrapWithSandbox } from "../src/sandbox.js";

const WS = "/ws/proj";

describe("scopeSubpath", () => {
  it("resolve relativo ao cwd e corta o glob", () => {
    expect(scopeSubpath(WS, "Sources/Auth/**")).toBe("/ws/proj/Sources/Auth");
    expect(scopeSubpath(WS, "src/a.py")).toBe("/ws/proj/src/a.py");
  });
  it("'**' sozinho é o cwd inteiro; vazio é nulo", () => {
    expect(scopeSubpath(WS, "**")).toBe(WS);
    expect(scopeSubpath(WS, "   ")).toBeNull();
  });
  it("descarta caminho que escapa do cwd", () => {
    expect(scopeSubpath(WS, "../outro/x")).toBeNull();
    expect(scopeSubpath(WS, "/etc/passwd")).toBeNull();
  });
});

describe("buildWriteScopeProfile", () => {
  it("vazio => workspace read-only (deny, sem allow file-write)", () => {
    const p = buildWriteScopeProfile(WS, []);
    expect(p).toContain("(version 1)");
    expect(p).toContain("(allow default)");
    expect(p).toContain(`(deny file-write* (subpath "/ws/proj"))`);
    expect(p).not.toContain("(allow file-write*");
  });
  it("com escopo => reabre só os subpaths pedidos", () => {
    const p = buildWriteScopeProfile(WS, ["Sources/Auth/**", "docs/x.md"]);
    expect(p).toContain(`(allow file-write* (subpath "/ws/proj/Sources/Auth") (subpath "/ws/proj/docs/x.md"))`);
  });
  it("ignora escopo fora do cwd", () => {
    const p = buildWriteScopeProfile(WS, ["../fora"]);
    expect(p).not.toContain("(allow file-write*");
  });
});

describe("wrapWithSandbox", () => {
  const spec = { command: "/bin/agent", args: ["acp"], env: { PATH: "/usr/bin" } };
  if (process.platform === "darwin") {
    it("envolve em sandbox-exec -p <perfil> no macOS", () => {
      const w = wrapWithSandbox(spec, { cwd: WS, canEdit: ["src/**"] });
      expect(w.command).toMatch(/sandbox-exec$/);
      expect(w.args[0]).toBe("-p");
      expect(w.args[1]).toContain("(deny file-write*");
      expect(w.args.slice(2)).toEqual(["/bin/agent", "acp"]);  // comando original preservado
      expect(w.env).toBe(spec.env);
    });
  } else {
    it("falha fechada fora do macOS", () => {
      expect(() => wrapWithSandbox(spec, { cwd: WS, canEdit: [] })).toThrow(/macOS/);
    });
  }
});
