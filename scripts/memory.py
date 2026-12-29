#!/usr/bin/env python3
"""
agent-memory-hub — memory console (Phase 8).

A single terminal entry point to browse, search and inspect your shared memory.
Pure stdlib, no server, no key in a browser. Run a subcommand, or run with no
arguments for an interactive prompt.

  python3 scripts/memory.py                     # interactive
  python3 scripts/memory.py stats
  python3 scripts/memory.py recent [N]
  python3 scripts/memory.py search [--project P] "<query>"
  python3 scripts/memory.py ask [--project P] [--llm claude] "<pergunta>"  # resposta com fontes
  python3 scripts/memory.py cost [--days 30] [--by task|project|tool|model]  # custo por tarefa
  python3 scripts/memory.py facts [project]
  python3 scripts/memory.py show <session-id-prefix>
  python3 scripts/memory.py profile [approve|reject|reopen <id-prefix> | rejected]
  python3 scripts/memory.py health              # cobertura local↔Supabase + saúde da captura
  python3 scripts/memory.py log [N]             # últimas N linhas do log de captura
  python3 scripts/memory.py standup [today|yesterday|week]  # o que você tocou, por projeto
  python3 scripts/memory.py export [dir]        # dump Markdown versionável (default memory-export/)
  python3 scripts/memory.py skills [dir] [--write]  # procedures → SKILL.md (default ~/.claude/skills)
  python3 scripts/memory.py extract [--embed]   # extrai facts das sessões novas (incremental)
  python3 scripts/memory.py reprocess [how-to|all] [--embed]  # reseta + re-extrai TUDO (pesado)

Config (env or ../.env): SUPABASE_URL, SUPABASE_SECRET_KEY, EMBED_KEY (for search).
"""
import glob
import json
import os
import re
import subprocess
import sys
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from memory_client import ENV, URL, KEY, EK, embed, handoff  # noqa: E402  núcleo compartilhado
from store import get_store, missing_config  # noqa: E402
from store.embedder import EmbedUnavailable, warn_text_only  # noqa: E402
from store.timefmt import parse_ts  # noqa: E402

S = get_store()   # onde a memória mora (scripts/store/)

_TTY = sys.stdout.isatty()
def c(s, code):
    return f"\033[{code}m{s}\033[0m" if _TTY else s
def bold(s): return c(s, "1")
def dim(s): return c(s, "2")
def cyan(s): return c(s, "36")
def green(s): return c(s, "32")
def yellow(s): return c(s, "33")


def one_line(s, n=90):
    return " ".join((s or "").split())[:n]


def fmt_date(iso):
    return (iso or "")[:16].replace("T", " ")


# ---- commands -------------------------------------------------------------
def cmd_stats(_args):
    st = S.stats()
    by_tool = st["by_tool"]
    print(bold("agent-memory-hub"))
    print(f"  sessões: {green(sum(by_tool.values()))}  ({dim(', '.join(f'{k}:{v}' for k, v in by_tool.items()))})")
    print(f"  fatos:   {green(st['facts'])}")


def cmd_recent(args):
    n = int(args[0]) if args and args[0].isdigit() else 10
    rows = S.recent_sessions(n)
    for r in rows:
        print(f"{dim(fmt_date(r.get('started_at')))}  {cyan(r.get('tool', '?'))}  "
              f"{yellow(r.get('project', '?'))} {dim('· ' + (r.get('machine') or '?'))}")
        print(f"  {dim(r.get('session_id', '')[:8])} {one_line(r.get('summary') or '(sem resumo)')}")


def cmd_search(args):
    project = None
    if len(args) >= 2 and args[0] == "--project":
        project, args = args[1], args[2:]
    query = " ".join(args).strip()
    if not query:
        print("uso: search [--project P] <query>"); return
    rows = None
    if EK:
        try:
            rows = S.hybrid_search(query, embed(query), 8, project)
        except EmbedUnavailable as e:
            warn_text_only(e)
    if rows is not None:
        for r in rows:
            score = f"{r['score']:.3f}"
            print(f"{green(score)}  {yellow(r.get('project', '?'))} "
                  f"{dim('· ' + (r.get('machine') or '?'))}")
            print(f"  {dim(r.get('session_id', '')[:8])} {one_line(r.get('content'))}")
    else:  # sem embeddings: full-text only
        rows = S.fts_sessions(query, project, 8)
        for r in rows:
            print(f"{yellow(r.get('project', '?'))} {dim('· ' + (r.get('machine') or '?'))}")
            print(f"  {dim(r.get('session_id', '')[:8])} {one_line(r.get('summary') or r.get('content'))}")


def cmd_facts(args):
    scope = args[0] if args else None
    rows = S.facts_for_scope(scope, 60)
    for r in rows:
        tag = green("★") if scope and r.get("scope") == scope else " "
        kind = "(" + str(r.get("kind", "fact")) + ")"
        print(f"{tag} {dim(kind)} {yellow(r.get('scope') or 'global')}: "
              f"{one_line(r.get('fact'), 100)}")


def cmd_show(args):
    if not args:
        print("uso: show <session-id-prefix>"); return
    pref = args[0]
    r = S.find_session(pref)
    if not r:
        print("não encontrada"); return
    print(bold(f"{r.get('project')} · {r.get('tool')} · {r.get('machine')} · {fmt_date(r.get('started_at'))}"))
    print(dim(r.get("session_id"))); print()
    print(r.get("content", "")[:8000])


def cmd_profile(args):
    """List / approve / reject synthesized developer-profile patterns (Phase 9)."""
    action = args[0] if args else "list"
    if action in ("approve", "reject"):
        if len(args) < 2:
            print(f"uso: profile {action} <id-prefix>"); return
        pref = args[1]
        ids = [i for i in S.pattern_ids() if i.startswith(pref)]   # prefixo resolvido aqui
        if len(ids) != 1:
            print(yellow(f"prefixo '{pref}' casou {len(ids)} padrão(ões); seja mais específico")); return
        status = "approved" if action == "approve" else "rejected"
        S.update_pattern(ids[0], {"status": status, "reviewed_at": datetime.now(timezone.utc).isoformat()})
        print(f"{dim(ids[0][:8])} → {green(status) if status == 'approved' else yellow(status)}")
        return
    if action == "reopen":                       # tira da "geladeira": rejeitado -> proposto
        if len(args) < 2:
            print("uso: profile reopen <id-prefix>"); return
        ids = [i for i in S.pattern_ids() if i.startswith(args[1])]
        if len(ids) != 1:
            print(yellow(f"prefixo '{args[1]}' casou {len(ids)} padrão(ões)")); return
        S.update_pattern(ids[0], {"status": "proposed", "reviewed_at": None})
        print(f"{dim(ids[0][:8])} → {cyan('proposed (reaberto)')}")
        return
    statuses = ["rejected"] if action == "rejected" else ["proposed", "approved"]
    rows = sorted(S.profile_patterns(statuses, limit=100), key=lambda r: (r.get("status") or "", -(r.get("confidence") or 0)))
    if not rows:
        print(dim("nenhum padrão ainda — rode: python3 scripts/synthesize_profile.py")); return
    for r in rows:
        st = r.get("status")
        mark = green("★") if st == "approved" else (dim("✗") if st == "rejected" else yellow("?"))
        projs = ", ".join((r.get("evidence") or {}).get("projects", [])) or "?"
        conf = r.get("confidence") or 0
        print(f"{mark} {dim(r.get('id', '')[:8])} {dim('(' + str(r.get('category')) + ')')} "
              f"{green(f'{conf:.2f}')}  {one_line(r.get('pattern'), 100)}")
        print(f"     {dim('· ' + projs)}")
        if r.get("proposed_rule"):
            print(f"     {cyan('→ ' + one_line(r['proposed_rule'], 100))}")
    print(dim("\naprovar/rejeitar: profile approve <id> | profile reject <id>"
              "  ·  geladeira: profile rejected | profile reopen <id>"))


def _hm_local(iso):
    """HH:MM no fuso local a partir de um timestamp ISO (armazenado em UTC)."""
    try:
        return parse_ts(iso).astimezone().strftime("%H:%M")
    except Exception:
        return (iso or "")[11:16]


def cmd_standup(args):
    """O que você tocou hoje/ontem/semana, agrupado por projeto (cross-tool)."""
    period = args[0].lower() if args else "today"
    day0 = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    until = None
    if period in ("today", "hoje"):
        since, label = day0, "hoje"
    elif period in ("yesterday", "ontem"):
        since, until, label = day0 - timedelta(days=1), day0, "ontem"
    elif period in ("week", "semana", "7d"):
        since, label = day0 - timedelta(days=6), "últimos 7 dias"
    else:
        print("uso: standup [today|yesterday|week]"); return

    # filtra por ended_at (última atividade) — captura sessões longas que cruzam dias
    utc = lambda dt: dt.astimezone(timezone.utc).isoformat()   # noqa: E731
    rows = S.sessions_active_between(utc(since), utc(until) if until else None)
    if not rows:
        print(dim(f"nada registrado ({label})")); return

    by_proj = {}
    for r in rows:
        by_proj.setdefault(r.get("project") or "?", []).append(r)
    ns, np = len(rows), len(by_proj)
    print(bold(f"standup · {label}")
          + dim(f"  ({ns} sess{'ão' if ns == 1 else 'ões'} · "
                f"{np} projeto{'' if np == 1 else 's'})") + "\n")
    for proj in sorted(by_proj, key=lambda p: -len(by_proj[p])):
        rs = by_proj[proj]
        print(f"{yellow(proj)} {dim('· ' + str(len(rs)) + (' sessão' if len(rs) == 1 else ' sessões'))}")
        for r in rs:
            print(f"  {dim(_hm_local(r.get('ended_at')))} "
                  f"{dim(r.get('session_id', '')[:8])} "
                  f"{one_line(r.get('summary') or '(sem resumo)', 96)}")
        print()


def cmd_log(args):
    """Ultimas N linhas do log de captura (default 20), colorizadas por status."""
    n = int(args[0]) if args and args[0].isdigit() else 20
    sys.path.insert(0, os.path.join(REPO, "hooks"))
    from ops_snapshot import is_error_line
    log = os.path.join(REPO, "hooks", "capture.log")
    try:
        with open(log) as f:
            tail = f.readlines()[-n:]
    except FileNotFoundError:
        print(dim("sem capture.log ainda")); return
    for ln in tail:
        ln = ln.rstrip()
        if "OK sessao" in ln:
            print(green(ln))
        elif is_error_line(ln):
            print(yellow(ln))
        else:
            print(dim(ln))


def _local_sessions_with_subagents():
    """session_ids que possuem pasta subagents/ localmente."""
    home, out = os.path.expanduser("~"), set()
    for sd in glob.glob(os.path.join(home, ".claude*", "projects", "*", "*", "subagents")):
        main = os.path.dirname(sd) + ".jsonl"
        if os.path.isfile(main):
            out.add(os.path.splitext(os.path.basename(main))[0])
    return out


def _bar(frac, width=22):
    n = max(0, min(width, int(round(frac * width))))
    return "█" * n + "░" * (width - n)


def _slugify(text, max_words=6):
    """Nome de diretório de skill a partir do texto do procedimento (ASCII, kebab)."""
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    words = re.findall(r"[a-zA-Z0-9]+", t.lower())
    # pula preâmbulos genéricos ("para", "to", "how") pro slug começar no verbo/tema
    while words and words[0] in ("para", "pra", "to", "how", "como", "the", "o", "a"):
        words.pop(0)
    return "-".join(words[:max_words]) or "procedure"


def _skill_md(row):
    """Renderiza um fato 'procedure' como SKILL.md (frontmatter + corpo + proveniência)."""
    fact = " ".join((row.get("fact") or "").split())
    # aspas no YAML: description costuma ter ':' (quebraria o frontmatter sem elas)
    desc = json.dumps(fact[:150] + ("…" if len(fact) > 150 else ""), ensure_ascii=False)
    scope = row.get("scope")
    sid = (row.get("source_session_id") or "")[:8]
    vf = (row.get("valid_from") or "")[:10]
    title = fact.split(":")[0][:80] if ":" in fact[:100] else fact[:80]
    prov = " · ".join(x for x in (
        f"projeto {scope}" if scope else "escopo global",
        f"sessão {sid}" if sid else "", f"desde {vf}" if vf else "") if x)
    return (
        "---\n"
        f"name: {_slugify(fact)}\n"
        f"description: {desc}\n"
        "---\n\n"
        f"# {title}\n\n"
        f"{fact}\n\n"
        "---\n"
        f"_Fonte: agent-memory-hub ({prov}). Gerado por `amh skills --write` a partir de um\n"
        "procedimento que funcionou numa sessão real. Este arquivo é seu: edite à vontade —\n"
        "`amh skills` nunca sobrescreve uma skill existente._\n"
    )


def cmd_extract(args):
    """Extrai facts das sessões NOVAS (incremental — só as ainda não processadas).

    O comando do dia a dia: rode quando quiser e ele processa só o que acumulou
    (facts_extracted_at IS NULL), sem resetar nada. Precisa do LLM em FACTS_LLM
    (ex: llama.cpp local). Com --embed, roda embed_pending no fim."""
    also_embed = "--embed" in args
    print(bold("extract") +
          dim("  — processa só as sessões novas (as ainda não extraídas). Precisa de FACTS_LLM.\n"))
    rc = subprocess.call([sys.executable, os.path.join(HERE, "extract_facts.py"), "--loop"])
    if rc != 0:
        print(yellow(f"extract_facts saiu com código {rc} — confira FACTS_LLM/llama.cpp"), file=sys.stderr)
        return
    if also_embed:
        print(bold("\nembeddings pendentes das sessões..."))
        subprocess.call([sys.executable, os.path.join(HERE, "embed_pending.py")])
    print(dim("\npronto."))


def cmd_reprocess(args):
    """Reseta sessões e re-extrai facts em um comando (colapsa reset + loop manual).

    Precisa do LLM configurado em FACTS_LLM (ex: llama.cpp local com o T7 conectado).
    Modos: 'how-to' (só candidatas a procedimento, default) | 'all' (tudo).
    Com --embed, roda embed_pending no fim (sessões novas ficam semânticas)."""
    mode = "all" if "all" in args else "how-to"
    also_embed = "--embed" in args
    print(bold(f"reprocess ({mode})") +
          dim("  — precisa do LLM em FACTS_LLM (ex: llama.cpp/T7). O dedup descarta o que já existe.\n"))
    rc = subprocess.call([sys.executable, os.path.join(HERE, "extract_facts.py"),
                          "--reprocess", mode, "--loop"])
    if rc != 0:
        print(yellow(f"extract_facts saiu com código {rc} — confira FACTS_LLM/llama.cpp"), file=sys.stderr)
        return
    if also_embed:
        print(bold("\nembeddings pendentes das sessões..."))
        subprocess.call([sys.executable, os.path.join(HERE, "embed_pending.py")])
    print(dim("\npronto. veja o que virou skill: amh skills"))


def cmd_skills(args):
    """Promove fatos 'procedure' a skills do Claude Code (roadmap item 8, fecho do ciclo).

    sessão → fato procedural (extract_facts) → SKILL.md carregável sob demanda.
    Human-gated: dry-run por default; --write grava só skills NOVAS (nunca sobrescreve
    — depois de criada, a skill é do humano).

    Filtros (curadoria — evita despejar centenas de skills e inchar o contexto):
      --scope <nome>   só procedures daquele projeto (ou 'global')
      --only <ids>     só os facts com esses ids (csv) — casado com a UI de seleção
      --approved       só os aprovados na aba Procedimentos do painel (skill_promotions)
      --top <N>        no máximo os N mais recentes (após os outros filtros)"""
    write_flag = "--write" in args
    args = [a for a in args if a != "--write"]

    def take(flag):
        if flag in args:
            i = args.index(flag)
            val = args[i + 1] if i + 1 < len(args) else None
            del args[i:i + 2]
            return val
        return None
    approved_only = "--approved" in args
    args = [a for a in args if a != "--approved"]
    scope = take("--scope")
    only = take("--only")
    top = take("--top")
    only_ids = set(x.strip() for x in only.split(",") if x.strip()) if only else None
    out_disp = args[0] if args else (os.environ.get("SKILLS_DIR") or ENV.get("SKILLS_DIR")
                                     or "~/.claude/skills")
    out_dir = os.path.expanduser(out_disp)

    rows = S.procedure_facts()
    total_all = len(rows)
    if scope is not None:
        want = None if scope == "global" else scope
        rows = [r for r in rows if (r.get("scope") or None) == want]
    if only_ids is not None:
        rows = [r for r in rows if r.get("id") in only_ids]
    if approved_only:
        promo = S.procedure_promotions()
        rows = [r for r in rows if promo.get(r.get("id")) == "approved"]
    if top:
        rows = rows[:int(top)]
    if not rows:
        if total_all == 0:
            print("nenhum fato 'procedure' válido ainda — eles nascem da extração de facts")
            print(dim("(sessões novas que mostram um how-to funcionando geram kind=procedure)"))
        else:
            print(f"{total_all} procedures no banco, mas 0 casaram os filtros (scope/only/top)")
        return
    if scope or only_ids or top:
        print(dim(f"filtro: {len(rows)} de {total_all} procedures\n"))

    plan, seen = [], set()
    for r in rows:
        slug = _slugify(r.get("fact") or "")
        while slug in seen:
            slug += "-2"
        seen.add(slug)
        path = os.path.join(out_dir, slug, "SKILL.md")
        plan.append((slug, path, os.path.exists(path), r))

    novas = [p for p in plan if not p[2]]
    print(bold(f"{len(rows)} procedimento(s) válido(s) → {out_disp}/"))
    for slug, _path, exists, r in plan:
        mark = dim("(já existe, não toco)") if exists else green("(nova)")
        print(f"  {slug:<40} {mark}  {one_line(r.get('fact'), 70)}")

    if not write_flag:
        if novas:
            print(f"\n(dry-run) para gravar {len(novas)} skill(s): amh skills --write")
        else:
            print("\nnada novo a gravar")
        return
    n = 0
    for slug, path, exists, r in plan:
        if exists:
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(_skill_md(r))
        n += 1
    print(green(f"\n{n} skill(s) gravada(s) em {out_dir}/"))
    if n:
        print(dim("o Claude Code carrega skills pessoais de ~/.claude/skills automaticamente"))


def cmd_export(args):
    """Dump da memória em Markdown legível e versionável (roadmap item 9).

    A memória continua morando no Postgres; o export é a cópia auditável — dá pra
    ler, commitar no git e diffar o que o agente sabe. Ordenação estável para
    diffs limpos entre exports."""
    out_dir = args[0] if args else "memory-export"
    os.makedirs(out_dir, exist_ok=True)

    # facts.md — fatos válidos agrupados por scope
    facts = sorted(S.valid_fact_details(),
                   key=lambda f: (f.get("kind") or "", f.get("valid_from") or "", f.get("fact") or ""))
    by_scope = {}
    for f in facts:
        by_scope.setdefault(f.get("scope") or "global", []).append(f)
    lines = ["# Fatos e preferências (memória durável)", "",
             "_Gerado por `amh export`. Fonte de verdade: tabela `facts` no Supabase;",
             "isto é a cópia legível/versionável._", ""]
    for scope in sorted(by_scope):
        lines += [f"## {scope}", ""]
        for f in by_scope[scope]:
            meta = f.get("kind", "fact")
            if f.get("confidence") is not None:
                meta += f" · conf {f['confidence']:.2f}"
            vf = (f.get("valid_from") or "")[:10]
            if vf:
                meta += f" · desde {vf}"
            sid = (f.get("source_session_id") or "")[:8]
            if sid:
                meta += f" · sessão {sid}"
            lines.append(f"- ({meta}) {one_line(f.get('fact'), 500)}")
        lines.append("")
    with open(os.path.join(out_dir, "facts.md"), "w") as fh:
        fh.write("\n".join(lines))

    # sessions.md — uma linha por sessão, agrupado por projeto
    sessions = S.recent_sessions(2000)
    by_proj = {}
    for s in sessions:
        by_proj.setdefault(s.get("project") or "?", []).append(s)
    lines = ["# Sessões capturadas", "",
             "_Uma linha por sessão (resumo extrativo). Transcript completo: `amh show <id>`._", ""]
    for proj in sorted(by_proj):
        lines += [f"## {proj}", ""]
        for s in by_proj[proj]:
            sid = (s.get("session_id") or "")[:8]
            lines.append(f"- [{fmt_date(s.get('started_at'))} · {s.get('tool','?')} · {sid}] "
                         f"{one_line(s.get('summary'), 300)}")
        lines.append("")
    with open(os.path.join(out_dir, "sessions.md"), "w") as fh:
        fh.write("\n".join(lines))

    # profile-rules.md — padrões aprovados que viraram regra
    rules = S.profile_patterns(["approved"], limit=1000)
    lines = ["# Regras de perfil aprovadas", "",
             "_Padrões cross-projeto aprovados por revisão humana (`amh profile`)._", ""]
    for r in rules:
        rule = (r.get("proposed_rule") or r.get("pattern") or "").strip()
        if rule:
            conf = r.get("confidence")
            meta = f" (conf {conf:.2f})" if conf is not None else ""
            lines.append(f"- {one_line(rule, 500)}{meta}")
    with open(os.path.join(out_dir, "profile-rules.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")

    print(green(f"exportado para {out_dir}/"))
    print(f"  facts.md          {len(facts)} fato(s) válidos, {len(by_scope)} scope(s)")
    print(f"  sessions.md       {len(sessions)} sessão(ões), {len(by_proj)} projeto(s)")
    print(f"  profile-rules.md  {len(rules)} regra(s) aprovadas")
    print(dim("legível, diffável, commitável — a memória continua no Postgres"))


def cmd_health(_args):
    """Reconcilia transcripts locais vs Supabase e vigia a saude da captura."""
    print(bold("agent-memory-hub · health") + "\n")

    sys.path.insert(0, os.path.join(REPO, "hooks"))
    import backfill_sessions as B   # a mesma classificação do backfill: os números têm que bater
    from ops_snapshot import is_error_line
    from exclusions import ExclusionsError
    try:
        groups, state = B.survey(S.session_ids())
    except (ExclusionsError, B.StateError) as e:
        print(f"{yellow('⚠')} cobertura   não dá para medir: {e}")
    else:
        _health_coverage(B, {g: len(v) for g, v in groups.items()}, groups, state)

    log = os.path.join(REPO, "hooks", "capture.log")
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    try:
        with open(log) as f:
            recent = [ln for ln in f if ln[:32] >= cutoff]  # ISO ordena lexicograficamente
        ok = sum("OK sessao" in ln for ln in recent)
        err = sum(is_error_line(ln) for ln in recent)
        mark = green("✓") if err == 0 else yellow("⚠")
        print(f"{mark} captura     últimas 24h: {green(ok)} ok, {yellow(err) if err else err} erros")
        if err:
            print(dim("    veja: amh log"))
    except FileNotFoundError:
        print(dim("· captura     sem capture.log ainda"))

    subs = _local_sessions_with_subagents()
    if subs:
        with_block = S.session_ids_with_subagents()
        sub_missing = [s for s in subs if s not in with_block]
        mark = green("✓") if not sub_missing else yellow("⚠")
        print(f"{mark} subagentes  {len(subs) - len(sub_missing)}/{len(subs)} "
              f"sessões com subagentes anexados")
        if sub_missing:
            print(dim(f"    {len(sub_missing)} sem o bloco → re-capture via backfill"))

    _health_nightly()
    _health_backup()

    print(dim("\natalhos: search <termo> · recent · stats · profile · `DIGEST.md` (resumo)"))


BACKUP_MAX_HOURS = 26


def _health_backup():
    """O backup diário do servidor (só no backend postgrest: no Supabase ele é gerenciado)."""
    if S.name != "postgrest":
        return
    row = S.server_backup()
    if not row:
        print(f"{yellow('⚠')} backup      nenhum backup registrado pelo servidor")
        return
    p = row.get("payload") or {}
    hours = (datetime.now(timezone.utc) - parse_ts(row["updated_at"])).total_seconds() / 3600
    if not p.get("ok"):
        print(f"{yellow('⚠')} backup      falhou há {hours:.0f} h: {p.get('error') or 'sem detalhe'}")
    elif hours > BACKUP_MAX_HOURS:
        print(f"{yellow('⚠')} backup      o último é de {hours:.0f} h atrás")
    else:
        print(f"{green('✓')} backup      há {hours:.0f} h, {p.get('bytes', 0) / 1e6:.0f} MB no S3")


def _health_coverage(B, n, groups, state):
    """So entra na conta o que a captura gravaria: exclusoes de proposito, sessoes vazias e as
    internas do hub (extracao, avaliacao, amh ask) aparecem, mas nao sao falha."""
    pending = n["eligible"] + n["outdated"] + n["failed"] + n["unknown"]
    total = n["saved"] + pending
    mark = yellow("⚠") if pending else green("✓")
    print(f"{mark} cobertura   {_bar(n['saved'] / total if total else 1.0)} {n['saved']}/{total} sessões locais salvas")
    aside = [f"{n[g]} {B.LABELS[g]}" for g in ("excluded", "internal", "empty") if n[g]]
    if aside:
        print(dim(f"    não contam: {', '.join(aside)}"))
    if n["eligible"]:
        print(dim(f"    {n['eligible']} elegíveis ainda não capturadas → python3 scripts/backfill_sessions.py --dry-run"))
    if n["outdated"]:
        print(dim(f"    {n['outdated']} com o final ainda não salvo → o nightly regrava, ou python3 scripts/backfill_sessions.py"))
    if n["failed"]:
        parked = sum(state[B.key_of(t)]["attempts"] >= B.MAX_ATTEMPTS for t, _ in groups["failed"])
        why = ", ".join(f"{c}x {w}" for w, c in Counter(w for _, w in groups["failed"]).most_common(3))
        print(dim(f"    {n['failed']} com falha de captura, {parked} suspensas ({why})"))
    if n["unknown"]:
        why = ", ".join(f"{c}x {w}" for w, c in Counter(w for _, w in groups["unknown"]).most_common(3))
        print(dim(f"    {n['unknown']} sem classificação, não importadas ({why})"))
    long = [o for g in groups.values() for t, _ in g if (o := B.capture_state.load(t.account, t.sid).get("omitted"))]
    if long:
        print(dim(f"    {len(long)} maiores que o teto: o banco tem o começo e o fim; o meio "
                  f"({sum(long):,} caracteres) só na transcrição local".replace(",", ".")))


def _health_nightly():
    """O ciclo sessao -> fatos parou em silencio por meses; isto torna a parada visivel."""
    pending = S.pending_fact_count()
    try:
        with open(os.path.join(REPO, "nightly-status.json")) as f:
            st = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        print(f"{yellow('⚠')} nightly     nunca rodou nesta máquina · {pending} sessões sem extração")
        print(dim("    instale numa máquina só: scripts/install_nightly.sh"))
        return
    finished = datetime.fromisoformat(st["finished_at"])
    age_h = (datetime.now(timezone.utc) - finished).total_seconds() / 3600
    failed = [r["step"] for r in st.get("steps", []) if not r.get("ok")]
    fresh = age_h <= 36
    mark = green("✓") if fresh and not failed else yellow("⚠")
    when = f"há {age_h:.0f}h" if age_h < 48 else f"há {age_h / 24:.0f} dias"
    print(f"{mark} nightly     última execução {when}"
          + (f", falhou: {', '.join(failed)}" if failed else ", ok")
          + f" · {pending} sessões sem extração")
    if failed or not fresh:
        print(dim("    veja: nightly.log · rodar agora: amh nightly"))


def cmd_nightly(args):
    """Roda o job noturno agora (o mesmo que o launchd agenda)."""
    subprocess.call([sys.executable, os.path.join(HERE, "nightly.py"), *args])


def cmd_handoff(args):
    """Onde a última sessão parou (do projeto dado, ou do projeto do diretório atual)."""
    from project_key import project_key
    project = args[0] if args else project_key(os.getcwd(), {**ENV, **os.environ})
    text = handoff(project)
    print(text or f"nenhuma sessão em {project or 'nenhum projeto'}")
    return 0 if text else 1


def cmd_continuar(args):
    """Abre outro agente com o contexto da última sessão desta pasta (scripts/continuar.py)."""
    from continuar import main
    return main(args)


def cmd_app(args):
    """Controla o Agent Console aberto pelo terminal (scripts/app_control.py)."""
    from app_control import main
    return main(args)


def cmd_ask(args):
    """Pergunta → resposta citando as sessões de origem (scripts/ask.py)."""
    return subprocess.call([sys.executable, os.path.join(HERE, "ask.py"), *args])


def cmd_cost(args):
    """Custo por tarefa, equivalente de API, somando as ferramentas (scripts/cost.py)."""
    return subprocess.call([sys.executable, os.path.join(HERE, "cost.py"), *args])


def cmd_sync(args):
    """Skills entre máquinas: publica as daqui, instala as aprovadas no dashboard."""
    return subprocess.call([sys.executable, os.path.join(HERE, "config_sync.py"), *args])


IMPORT_ADAPTERS = ("codex.py", "cursor.py", "cursor_cli.py")


def cmd_import(_args):
    """Importa as sessões de Codex, Cursor e Cursor CLI DESTA máquina (os adaptadores do nightly), sob
    demanda: pra máquinas onde o nightly não roda. Idempotente; sem LLM. Um adaptador que
    falha não impede o outro; o código de saída reflete qualquer falha."""
    failed = []
    for name in IMPORT_ADAPTERS:
        print(bold(f"\n{name[:-3]}"), flush=True)
        rc = subprocess.call([sys.executable, os.path.join(HERE, "adapters", name)])
        if rc != 0:
            failed.append(name[:-3])
    print(bold("\nuso de tokens (sessões antigas)"), flush=True)   # custo por tarefa: amh cost
    if subprocess.call([sys.executable, os.path.join(HERE, "backfill_usage.py")]) != 0:
        failed.append("usage")
    print(bold("\nskills (sync)"), flush=True)
    if subprocess.call([sys.executable, os.path.join(HERE, "config_sync.py")]) != 0:
        failed.append("sync")
    if ENV.get("ARCHIVE_RAW") == "1":   # máquina sem nightly que optou por arquivar o bruto
        print(bold("\narquivo de transcripts"), flush=True)
        if subprocess.call([sys.executable, os.path.join(HERE, "archive_transcripts.py")]) != 0:
            failed.append("archive")
    if failed:
        print(yellow(f"\nfalhou: {', '.join(failed)} (veja o erro acima)"))
        return 1
    return 0


def cmd_snapshot(args):
    """Snapshot cifrado do SQLite local -> arquivo .age, para levar à outra máquina à mão."""
    return subprocess.call([sys.executable, os.path.join(HERE, "snapshot.py"), "export"] + list(args))


def cmd_merge(args):
    """Decifra um snapshot .age e junta ao backend atual, sem duplicar nem apagar."""
    return subprocess.call([sys.executable, os.path.join(HERE, "snapshot.py"), "merge"] + list(args))


def cmd_work_export(args):
    """Máquina do trabalho num comando: captura local + snapshot cifrado, tudo sob sandbox sem rede."""
    return subprocess.call([sys.executable, os.path.join(HERE, "work_snapshot.py")] + list(args))


def cmd_doctor(args):
    """Diagnóstico do ambiente: runtimes, build, env, handshake MCP real e Supabase."""
    return subprocess.call([sys.executable, os.path.join(HERE, "doctor.py")] + list(args))


# (comando, args, descrição) — fonte única do help; agrupado por intenção de uso
HELP_SECTIONS = (
    ("consulta", (
        ("stats", "", "visão geral: sessões, fatos, por ferramenta"),
        ("recent", "[N]", "últimas N sessões, cross-projeto (default 10)"),
        ("search", "[--project P] [--rerank] <query>", "busca híbrida (keyword + semântica) em todo o histórico"),
        ("ask", "[--project P] [-k N] [--llm L] [--context] <pergunta>", "responde a partir da memória, citando as sessões (LLM do FACTS_LLM)"),
        ("show", "<id-prefixo>", "transcript completo de uma sessão (o id de 8 chars serve)"),
        ("facts", "[projeto]", "fatos duráveis válidos (globais + do projeto)"),
        ("cost", "[--days 30] [--by task|project|tool|model]", "custo por tarefa (projeto + branch), somando Claude Code e Codex"),
        ("standup", "[today|yesterday|week]", "o que você tocou, por projeto (default today)"),
    )),
    ("curadoria — portões humanos (dry-run por default)", (
        ("profile", "[approve|reject|reopen <id> | rejected]", "revisa padrões detectados → regras pro CLAUDE.md (apply_profile_rules.py --write grava)"),
        ("skills", "[dir] [--scope S|--only ids|--approved|--top N] [--write]", "procedures → SKILL.md; filtre pra curar (--approved usa a aba do painel)"),
        ("nightly", "[--weekly|--dry-run]", "roda agora o job noturno: extract + embed (e defrag/profile/digest no dia semanal)"),
        ("export", "[dir]", "dump Markdown versionável: fatos, sessões, regras (default memory-export/)"),
    )),
    ("operação", (
        ("health", "", "reconcilia transcripts locais ↔ Supabase e vigia erro de captura"),
        ("doctor", "[--json] [--verbose]", "diagnóstico do ambiente: runtimes, build, env, handshake MCP real e Supabase"),
        ("import", "", "importa agora as sessões de Codex, Cursor e Cursor CLI desta máquina (onde o nightly não roda) e o uso de tokens das antigas"),
        ("snapshot", "--to <arq.age> [--recipient R]", "máquina sem envio: snapshot cifrado (age) do SQLite local pra levar à mão"),
        ("work-export", "[--to <arq.age>]", "máquina do trabalho num comando: captura local + snapshot cifrado, tudo sob sandbox sem rede"),
        ("merge", "<arq.age> [--dry-run]", "junta um snapshot cifrado ao hub, sem duplicar nem apagar"),
        ("sync", "[--dry-run]", "skills entre máquinas: publica as daqui, instala as aprovadas na aba Sincronização"),
        ("handoff", "[projeto]", "onde a última sessão do projeto parou (qualquer ferramenta/máquina) — pra retomar"),
        ("continuar", "<claude|codex|cursor> [\"próximo passo\"] [--print]", "abre outro agente com o contexto da última sessão desta pasta"),
        ("app", "[ver <sessão> [N] | permissoes | permitir|negar <sessão> [pedido]]", "controla o Agent Console aberto: sessões, o que fizeram, permissões"),
        ("log", "[N]", "últimas N linhas do log de captura (default 15)"),
        ("extract", "[--embed]", "extrai facts só das sessões novas (incremental) — o comando do dia a dia"),
        ("reprocess", "[how-to|all] [--embed]", "reseta e re-extrai TUDO (pesado; só pra troca de modelo)"),
    )),
    ("capacidades por projeto (funciona offline)", (
        ("capabilities", "list|inspect <id>|publish", "o que esta máquina/conta tem: MCPs, skills, hooks, plugins (sem iniciar nada)"),
        ("profiles", "list|inspect <p>|create <p> --include …", "perfis composáveis (base, mobile-core, web, …)"),
        ("project", "inspect|set|enable|disable|diff|approve|rollback|verify", "o que cada projeto recebe; só o aprovado vale"),
        ("resolve", "[--json] [--draft]", "configuração efetiva deste projeto, com o motivo de cada decisão (não grava nada)"),
        ("launch", "claude [args…]", "inicia o agente só com o que o projeto selecionou (--resume etc. passam intactos)"),
    )),
)

# jobs que não são subcomandos (rodam direto, feitos pra cron) — listados no help
HELP_SCRIPTS = (
    ("extract_facts.py", "extrai fatos duráveis das sessões novas (FACTS_LLM: llamacpp/ollama/CLI/API)"),
    ("defrag_facts.py [--dry-run]", "manutenção: superseda duplicatas, invalida fatos stale (não-destrutivo)"),
    ("archive_transcripts.py [--dry-run]", "transcripts brutos → Supabase Storage privado (ARCHIVE_RAW=1; exclui projetos de trabalho)"),
    ("verify_facts.py [--dry-run]", "confere os arquivos citados nos fatos contra o clone local; sinaliza os que sumiram"),
    ("embed_pending.py", "gera embeddings das sessões que faltam (cron)"),
    ("enforce_rules.py [--write]", "regras aprovadas mecanizáveis → guard PreToolUse que bloqueia violação"),
    ("apply_profile_rules.py [--write]", "regras aprovadas → ~/.claude/profile-rules.md (importado pelo CLAUDE.md)"),
    ("eval_recall.py --auto 30", "mede a qualidade do recall (hit@k / MRR); --spread = amostra representativa"),
    ("eval_answers.py --cases 30 --llm claude", "eval de resultado: a resposta com o hub vs. sem, julgada contra a referência"),
    ("weekly_digest.py", "resumo de 7 dias cross-projeto (sem LLM)"),
    ("backup.py", "pg_dump diário pra .sql portável"),
)


def cmd_help(_args):
    print(bold("agent-memory-hub · amh") + " — memória compartilhada dos teus agentes\n")
    print("uso: amh <comando> [args]        (sem argumentos: modo interativo)\n")
    for section, cmds in HELP_SECTIONS:
        print(bold(section))
        for name, args, desc in cmds:
            left = f"{name} {args}".strip()
            print(f"  {cyan(f'{left:<44}')} {desc}")
        print()
    print(bold("jobs (python3 scripts/<nome>) — semi-automáticos, feitos pra cron"))
    for name, desc in HELP_SCRIPTS:
        print(f"  {dim(f'{name:<44}')} {desc}")
    print()
    print(dim("automático via hooks (você nunca chama): captura com redação de secrets a cada"))
    print(dim("Stop/SessionEnd; recall com orçamento de tokens a cada SessionStart."))
    print(dim("detalhes: README.md · o que é automático vs. manual"))


COMMANDS = {"stats": cmd_stats, "recent": cmd_recent, "search": cmd_search, "ask": cmd_ask, "cost": cmd_cost,
            "facts": cmd_facts, "show": cmd_show, "profile": cmd_profile,
            "health": cmd_health, "log": cmd_log, "standup": cmd_standup,
            "export": cmd_export, "skills": cmd_skills, "nightly": cmd_nightly,
            "extract": cmd_extract, "reprocess": cmd_reprocess, "import": cmd_import, "handoff": cmd_handoff, "sync": cmd_sync,
            "continuar": cmd_continuar, "app": cmd_app, "snapshot": cmd_snapshot, "merge": cmd_merge,
            "work-export": cmd_work_export, "doctor": cmd_doctor, "help": cmd_help}
# Agent Capabilities: pela linha de comando o main() faz exec antes (offline, sem processo extra);
# aqui só para o modo interativo e o help.
CAPS_COMMANDS = ("capabilities", "profiles", "project", "resolve", "launch")
COMMANDS.update({n: (lambda args, n=n: subprocess.call(
    [sys.executable, os.path.join(HERE, "capabilities", "cli.py"), n, *args])) for n in CAPS_COMMANDS})


def repl():
    print(bold("memory console") + dim("  (stats | recent [N] | search <q> | facts [proj] | show <id> | profile | health | log [N] | standup [period] | quit)"))
    while True:
        try:
            line = input(cyan("memory> ")).strip()
        except (EOFError, KeyboardInterrupt):
            print(); return
        if not line:
            continue
        if line in ("quit", "exit", "q"):
            return
        parts = line.split()
        fn = COMMANDS.get(parts[0])
        if not fn:
            print(dim("comandos: " + ", ".join(COMMANDS) + "  (help explica cada um)")); continue
        try:
            fn(parts[1:])
        except Exception as e:
            print(f"erro: {type(e).__name__}: {e}", file=sys.stderr)


def main(argv):
    if argv and argv[0] in CAPS_COMMANDS:
        # Agent Capabilities: funciona sem Supabase (cache local) e o launch faz exec do agente —
        # exec aqui também, para não sobrar um processo Python vivo durante a sessão.
        cli = os.path.join(HERE, "capabilities", "cli.py")
        os.execv(sys.executable, [sys.executable, cli, *argv])
    if not (URL and KEY):
        print(f"ERRO: faltam no .env: {', '.join(missing_config())}", file=sys.stderr)
        return 1
    if not argv:
        repl(); return 0
    if argv[0] in ("--help", "-h"):
        cmd_help([]); return 0
    fn = COMMANDS.get(argv[0])
    if not fn:
        print(f"comando desconhecido: {argv[0]}\n", file=sys.stderr)
        cmd_help([]); return 2
    rc = fn(argv[1:])
    return rc if isinstance(rc, int) else 0  # comandos que retornam código (ex.: import) propagam falha


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
