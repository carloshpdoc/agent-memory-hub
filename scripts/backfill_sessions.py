#!/usr/bin/env python3
"""
agent-memory-hub — backfill local Claude Code sessions into Supabase.

Finds this machine's transcripts across every config dir (~/.claude/projects,
~/.claude-work/projects, ~/.claude-personal/projects, ...), skips the ones already
in Supabase, and captures the rest by reusing capture_session.py (so they get the
same parsing + summary). Idempotent (upsert by session_id).

Every transcript lands in exactly one group (`survey`, also used by `amh health`):
  saved         already in the store
  outdated      in the store, but its last save failed or was postponed (hooks/capture_state.py)
  excluded      left out on purpose: opened with AMH_NO_CAPTURE=1 (hooks/exclusions.py)
  internal      the hub's own LLM calls
  empty         no text
  eligible      should be in the store and is not
  failed        a previous run tried and could not save it (tried MAX_ATTEMPTS times, then parked)
  unknown       cannot tell (unreadable transcript, or an exclusion that could not be recorded);
                never imported

Only top-level session transcripts are picked up (projects/<dir>/<session>.jsonl);
subagent transcripts (projects/<dir>/<session>/subagents/*.jsonl) are part of the
main session and intentionally skipped.

Useful when adopting agent-memory-hub on a machine that already has Claude Code
history from before the hooks were installed.

Usage:
  python3 scripts/backfill_sessions.py --dry-run       # preview, no upload
  python3 scripts/backfill_sessions.py                 # upload
  python3 scripts/backfill_sessions.py --retry-failed  # upload, parked failures included
  python3 scripts/backfill_sessions.py --exclude-from reviewed.json [--apply]
      # record reviewed sessions as excluded; preview without --apply.
      # reviewed.json: [{"session_id", "account_id", "reason"}, ...]

Config (env or ../.env): SUPABASE_URL, SUPABASE_SECRET_KEY.
"""
import argparse
import fcntl
import glob
import json
import os
import re
import subprocess
import sys
from collections import namedtuple
from datetime import datetime, timezone

HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "hooks"))
from store import get_store, missing_config  # noqa: E402
from capture_session import LOG_PATH, is_internal, parse_transcript  # noqa: E402
import capture_state  # noqa: E402
import exclusions  # noqa: E402
CAPTURE = os.path.join(HERE, "..", "hooks", "capture_session.py")
STATE_PATH = os.path.join(REPO, ".backfill-state.json")   # gitignored, por máquina
RUN_LOCK = os.path.join(REPO, ".backfill.lock")
MAX_ATTEMPTS = 3
CAPTURE_TIMEOUT_S = 120
GROUPS = ("saved", "outdated", "excluded", "internal", "empty", "eligible", "failed", "unknown")
LABELS = {"saved": "já no banco", "outdated": "desatualizadas", "excluded": "fora de propósito", "internal": "internas do hub",
          "empty": "vazias", "eligible": "elegíveis", "failed": "com falha", "unknown": "sem classificação"}

Transcript = namedtuple("Transcript", "account sid path")


class StateError(Exception):
    """Registro de tentativas ilegível: sem ele não dá para limitar a repetição."""


def project_dirs():
    """Todos os ~/.claude*/projects (claude pessoal + claude-work + claude-personal)."""
    return sorted(d for d in glob.glob(os.path.join(HOME, ".claude*", "projects"))
                  if os.path.isdir(d))


def sid_of(path):
    return os.path.splitext(os.path.basename(path))[0]


def transcripts():
    return [Transcript(os.path.basename(os.path.dirname(d)), sid_of(f), f)
            for d in project_dirs() for f in sorted(glob.glob(os.path.join(d, "*", "*.jsonl")))]


def cwd_of(path):
    try:
        with open(path) as fh:
            for line in fh:
                e = json.loads(line)
                if e.get("cwd"):
                    return e["cwd"]
    except Exception:
        pass
    return None


def key_of(t):
    return f"{t.account}/{t.sid}"


def load_state(path=None):
    """{"<conta>/<session_id>": {"attempts", "last_error", "last_attempt"}}"""
    path = path or STATE_PATH
    try:
        with open(path) as fh:
            state = json.load(fh)
        if not all(isinstance(v["attempts"], int) and isinstance(v["last_error"], str) for v in state.values()):
            raise ValueError("tipo inesperado")
        return state
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise StateError(f"{path} ilegível ({type(e).__name__})") from e


def save_state(state, path=None):
    path = path or STATE_PATH
    tmp = f"{path}.tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh, indent=1, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def unrecorded_exclusions(log_path=None):
    """{"<conta>/<session_id>"} cuja exclusão o hook não conseguiu gravar (só há a linha no capture.log)."""
    try:
        with open(log_path or LOG_PATH, errors="replace") as fh:
            return {m.group(1) for ln in fh if exclusions.FAILED_MARK in ln
                    for m in [re.search(re.escape(exclusions.FAILED_MARK) + r" (\S+?):", ln)] if m}
    except FileNotFoundError:
        return set()


def has_broken_lines(path):
    with open(path, errors="replace") as fh:
        for raw in fh:
            if raw.strip():
                try:
                    json.loads(raw)
                except ValueError:
                    return True
    return False


def group_of(t, saved, excluded, state, unrecorded):
    """(grupo, detalhe) de uma transcrição."""
    tried = state.get(key_of(t))
    if t.sid in saved:
        if (t.account, t.sid) in excluded or not capture_state.is_outdated(t.account, t.sid):
            return "saved", ""
        return ("failed", tried["last_error"]) if tried else ("outdated", "")
    if (t.account, t.sid) in excluded:
        return "excluded", excluded[(t.account, t.sid)].get("reason", "")
    if key_of(t) in unrecorded:
        return "unknown", "exclusão não gravada (capture.log)"
    try:
        content, *_, user_texts = parse_transcript(t.path)
        if not content:
            return ("unknown", "transcrição corrompida") if has_broken_lines(t.path) else ("empty", "")
        if is_internal(user_texts):
            return "internal", ""
    except Exception as e:   # vira grupo com contagem, não some
        return "unknown", type(e).__name__
    return ("failed", tried["last_error"]) if tried else ("eligible", "")


def survey(saved):
    """({grupo: [(Transcript, detalhe)]}, state). Levanta ExclusionsError/StateError: sem esses
    registros não dá para saber o que é para importar."""
    excluded, state, unrecorded = exclusions.load(), load_state(), unrecorded_exclusions()
    groups = {g: [] for g in GROUPS}
    for t in transcripts():
        g, detail = group_of(t, saved, excluded, state, unrecorded)
        groups[g].append((t, detail))
    return groups, state


def summary(groups):
    total = sum(len(v) for v in groups.values())
    return f"{total} transcripts locais: " + "; ".join(f"{len(groups[g])} {LABELS[g]}" for g in GROUPS)


def capture(t):
    """Roda o hook de captura numa sessão. -> "" se ele disse que salvou, senão o motivo."""
    payload = json.dumps({"session_id": t.sid, "transcript_path": t.path,
                          "cwd": cwd_of(t.path) or os.getcwd(),
                          "hook_event_name": "SessionEnd", "reason": "backfill"})
    # AMH_NO_CAPTURE do nightly vale para as sessões que os passos abrem, não para a que está sendo
    # recuperada: esta já passou pelo registro de exclusões.
    env = {k: v for k, v in os.environ.items() if k != "AMH_NO_CAPTURE"}
    env["AMH_CAPTURE_SOURCE"] = "backfill"
    try:
        r = subprocess.run([sys.executable, CAPTURE], input=payload, text=True, capture_output=True,
                           env=env, timeout=CAPTURE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return f"captura passou de {CAPTURE_TIMEOUT_S}s"
    for line in reversed(r.stdout.splitlines()):
        try:
            res = json.loads(line)
            status, detail = res["amh_capture"], res.get("detail", "")
        except (ValueError, KeyError, TypeError):
            continue
        return "" if status == "salva" else f"{status}: {detail}"
    return f"captura saiu com {r.returncode} sem dizer o resultado"


def import_sessions(store, todo, state):
    """Captura cada uma e prova pelo banco. -> (enviadas, [(Transcript, motivo)] das que não entraram)."""
    said = {}
    for i, t in enumerate(todo, 1):
        # relê a cada sessão: um hook pode ter excluído esta depois do levantamento
        if (t.account, t.sid) in exclusions.load() or key_of(t) in unrecorded_exclusions():
            continue
        # conta a tentativa antes: se a captura travar o job, ela não se repete para sempre
        n = state.get(key_of(t), {}).get("attempts", 0) + 1
        state[key_of(t)] = {"attempts": n, "last_error": "interrompida",
                            "last_attempt": datetime.now(timezone.utc).isoformat()}
        save_state(state)
        said[t] = capture(t)
        state[key_of(t)]["last_error"] = said[t] or "capture disse que salvou, mas não está no banco"
        if i % 20 == 0:
            print(f"  {i}/{len(todo)}")
    now = store.session_ids() if said else set()   # a prova de que salvou é a sessão estar no banco
    failed = []
    for t in said:
        # numa desatualizada, estar no banco não prova nada: a pendência tem que ter sumido
        if t.sid in now and not (said[t] and capture_state.load(t.account, t.sid).get("pending")):
            del state[key_of(t)]
        else:
            failed.append((t, state[key_of(t)]["last_error"]))
    save_state(state)
    return len(said) - len(failed), failed


def exclude_reviewed(path, saved, apply):
    """Grava no registro uma lista revisada. Qualquer linha inválida = nada é gravado."""
    with open(path) as fh:
        rows = json.load(fh)
    local = {(t.account, t.sid) for t in transcripts()}
    current = exclusions.load()
    problems, new = [], []
    for r in rows:
        key = (r.get("account_id"), r.get("session_id"))
        if key not in local:
            problems.append(f"{key}: sem transcrição local nessa conta")
        elif key[1] in saved:
            problems.append(f"{key}: já está no banco")
        elif not r.get("reason"):
            problems.append(f"{key}: sem motivo")
        elif key not in current:
            new.append(r)
    for p in problems:
        print(f"  {p}", file=sys.stderr)
    print(f"{len(rows)} na lista; {len(new)} novas; {len(rows) - len(new) - len(problems)} já registradas; "
          f"{len(problems)} com problema")
    if problems:
        return 1
    if not apply:
        print("nada gravado (use --apply)")
        return 0
    for r in new:
        exclusions.record(r["session_id"], r["account_id"], r["reason"], "revisao")
    missing = [r for r in rows if (r["account_id"], r["session_id"]) not in exclusions.load()]
    print(f"{len(rows) - len(missing)} de {len(rows)} no registro")
    return 1 if missing else 0


def run(a):
    store = get_store()
    if not store.configured:
        print(f"ERRO: faltam no .env: {', '.join(missing_config())}", file=sys.stderr)
        return 1
    saved = store.session_ids()   # sempre consulta, p/ preview e dedup corretos
    if a.exclude_from:
        return exclude_reviewed(a.exclude_from, saved, a.apply)

    print("config dirs:", ", ".join(os.path.basename(os.path.dirname(d)) for d in project_dirs()))
    groups, state = survey(saved)
    parked = [t for t, _ in groups["failed"] if state[key_of(t)]["attempts"] >= MAX_ATTEMPTS]
    todo = [t for t, _ in groups["eligible"] + groups["outdated"] + groups["failed"] if a.retry_failed or t not in parked]
    print(summary(groups))

    if a.dry_run or a.report_only:
        if a.dry_run:
            for t in todo:
                print(f"  [dry] {t.account} {t.sid} cwd={cwd_of(t.path)}")
            for t, why in groups["unknown"]:
                print(f"  [sem classificação] {t.account} {t.sid}: {why}")
        print(f"nada enviado; {len(todo)} a enviar; {len(parked)} suspensas após {MAX_ATTEMPTS} tentativas; "
              f"{len(groups['unknown'])} sem classificação")
        return 0

    local = {key_of(t) for v in groups.values() for t, _ in v}
    done = {key_of(t) for t, _ in groups["saved"]}
    state = {k: v for k, v in state.items() if k in local - done}
    sent, failed = import_sessions(store, todo, state)
    for t, why in failed:
        n = state[key_of(t)]["attempts"]
        print(f"  FALHOU {t.account}/{t.sid} (tentativa {n}/{MAX_ATTEMPTS}): {why}"
              + ("; suspensa, repita com --retry-failed" if n >= MAX_ATTEMPTS else ""), file=sys.stderr)
    parked = sum(v["attempts"] >= MAX_ATTEMPTS for v in state.values())
    print(f"enviadas {sent} sessões; {len(failed)} falharam; "
          f"{parked} suspensas; {len(groups['excluded'])} fora de propósito; "
          f"{len(groups['unknown'])} sem classificação")
    return 1 if failed else 0


def main(argv):
    ap = argparse.ArgumentParser(description="Backfill local Claude Code sessions.")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--report-only", action="store_true", help="só as contagens (nightly sem NIGHTLY_BACKFILL=1)")
    ap.add_argument("--retry-failed", action="store_true")
    ap.add_argument("--exclude-from", metavar="FILE")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    try:
        with open(RUN_LOCK, "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("outro backfill está rodando; saindo", file=sys.stderr)
                return 1
            return run(a)
    except (exclusions.ExclusionsError, StateError) as e:
        print(f"ERRO: importação parada, sem este registro não dá para saber o que importar: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
