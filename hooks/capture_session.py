#!/usr/bin/env python3
"""
agent-memory-hub — hook de captura de sessao.

Disparado pelo Claude Code no evento SessionEnd. Le o transcript .jsonl da sessao,
extrai a conversa (user/assistant) e faz UPSERT na tabela `sessions` do Supabase.

- Pure stdlib — nao precisa do .venv. Grava pelo store (scripts/store/).
- Idempotente: upsert por session_id (re-execucoes atualizam a mesma linha).
- Nunca derruba a sessao: qualquer erro vira log + exit 0.

Entrada (stdin, JSON do Claude Code):
  { session_id, transcript_path, cwd, hook_event_name, reason }
"""
import glob
import json
import os
import re
import socket
import sys
import urllib.error
from datetime import datetime, timezone

from project_key import project_key
from usage import claude_usage
from handoff import git_snapshot
import capture_state
import exclusions
import ops_snapshot

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
from store import config, get_store  # noqa: E402

LOG_PATH = os.path.join(HERE, "capture.log")
TOOL = "claude-code"
# Prefixo dos prompts que o proprio hub manda pras CLIs (extract/defrag/profile). Os
# adapters (codex) leem transcripts do disco e nao veem AMH_NO_CAPTURE: pulam por isto.
INTERNAL_PROMPT_MARKER = "[agent-memory-hub:internal]"
MAX_CONTENT_CHARS = 5_000_000  # teto do que vai para o banco
HEAD_CHARS = 1_000_000         # acima do teto: guarda este comeco e o resto do teto vai para o fim
SUBAGENT_CHARS = 500_000       # espaco garantido aos subagentes quando a conversa sozinha enche o teto
_OMITTED_RE = re.compile(r"\n\n\[\.\.\.(\d+) caracteres omitidos\.\.\.\]\n\n")


def log(msg):
    try:
        ts = datetime.now(timezone.utc).isoformat()
        with open(LOG_PATH, "a") as f:
            f.write(f"{ts} {msg}\n")
    except Exception:
        pass


# --- sanitizacao antes de persistir ------------------------------------------
# Transcript de sessao em plaintext vira honeypot de credenciais: qualquer
# segredo colado no chat iria parar no banco (e ja aconteceu). Mascaramos os
# formatos conhecidos e removemos blocos <private>...</private> que o usuario
# marcar de proposito. Sempre ligado — nao ha flag pra desligar de proposito.
PRIVATE_RE = re.compile(r"<private>.*?(?:</private>|\Z)", re.DOTALL | re.IGNORECASE)

SECRET_PATTERNS = (
    # blocos PEM inteiros (qualquer tipo de private key)
    ("private-key", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
        re.DOTALL)),
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(
        r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("openai-key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("google-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("supabase-key", re.compile(r"\bsb(?:p|_secret|_publishable)_[A-Za-z0-9_-]{20,}\b")),
    ("jwt", re.compile(
        r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
)

# atribuicao generica NOME_SENSIVEL=valor-longo: mascara so o valor, mantem o nome
ASSIGNMENT_RE = re.compile(
    r"\b([A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|APIKEY|ACCESS_KEY|PRIVATE_KEY)"
    r"[A-Z0-9_]*)(\s*[=:]\s*)['\"]?([A-Za-z0-9+/_.\-]{16,})['\"]?", re.IGNORECASE)


def sanitize_text(t):
    """Remove blocos <private> e mascara segredos conhecidos. Idempotente."""
    if not t:
        return t
    t = PRIVATE_RE.sub("[private: removido]", t)
    for label, rx in SECRET_PATTERNS:
        t = rx.sub(f"[REDACTED:{label}]", t)
    t = ASSIGNMENT_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED:assignment]", t)
    return t


def extract_text(content):
    """content pode ser string ou lista de blocks; retorna so o texto."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
        return "\n".join(p for p in parts if p).strip()
    return ""


NOISE_PREFIXES = (
    "<local-command-caveat>", "<command-name>", "<command-message>",
    "<command-args>", "<system-reminder>", "caveat:", "<bash-",
)


# Anexo de imagem do Codex: <image name=[Image #1] path="x.png"> </image>. O caminho e o
# que distingue pedidos-template (capas, sprites); a marcacao em volta e ruido.
IMAGE_TAG_RE = re.compile(r"<image\b([^>]*)>\s*(?:</image>)?", re.IGNORECASE)
IMAGE_PATH_RE = re.compile(r'\bpath="([^"]*)"')


def _image_ref(m):
    path = IMAGE_PATH_RE.search(m.group(1))
    return f"[imagem: {path.group(1)}] " if path else " "


def clean_user_text(t):
    """Remove ruido (caveats, command/system tags) e colapsa espacos."""
    out = []
    t = IMAGE_TAG_RE.sub(_image_ref, t or "")
    for ln in t.splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.lower().startswith(NOISE_PREFIXES) or (s.startswith("<") and s.endswith(">")):
            continue
        out.append(s)
    return " ".join(" ".join(out).split())


INJECTED_PREFIXES = (
    "# agents.md", "<permissions", "# codex", "<system-reminder", "<command-name",
)


def build_summary(user_texts, n_user, n_assistant):
    """Resumo extrativo: 1a pergunta substantiva (tema) + arco + contadores."""
    cleaned = [c for c in (clean_user_text(t) for t in user_texts) if len(c) > 15]
    # pula contexto injetado (AGENTS.md, permissions, reminders) ao escolher o tema
    real = [c for c in cleaned if not c.lower().startswith(INJECTED_PREFIXES)]
    cleaned = real or cleaned
    if not cleaned:
        return None
    parts = [cleaned[0][:240]]
    if len(cleaned) > 1 and cleaned[-1] != cleaned[0]:
        parts.append("[...] " + cleaned[-1][:120])
    return f"{' '.join(parts)}  ({n_user}q/{n_assistant}r)"


def _parse_entries(path):
    """Parseia um .jsonl, devolve (lines, user_texts, n_user, n_assistant, first_ts, last_ts)."""
    lines_out = []
    user_texts = []
    n_user = n_assistant = 0
    first_ts = last_ts = None
    try:
        with open(path) as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    entry = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                etype = entry.get("type")
                if etype not in ("user", "assistant"):
                    continue
                ts = entry.get("timestamp")
                if ts:
                    first_ts = first_ts or ts
                    last_ts = ts
                msg = entry.get("message") or {}
                text = extract_text(msg.get("content"))
                if not text:
                    continue  # pula tool_result/tool_use sem texto
                text = sanitize_text(text)
                if etype == "user":
                    n_user += 1
                    user_texts.append(text)
                    lines_out.append(f"[user]\n{text}")
                else:
                    n_assistant += 1
                    lines_out.append(f"[assistant]\n{text}")
    except FileNotFoundError:
        log(f"transcript nao encontrado: {path}")
    return lines_out, user_texts, n_user, n_assistant, first_ts, last_ts


def cut_middle(text, budget, head):
    """text em ~budget caracteres: o comeco e o FIM, que e a parte recente. O fim comeca num turno;
    por isso o tamanho varia de uma captura para outra, e e pelo tamanho que os embeddings sabem que
    precisam ser refeitos."""
    if len(text) <= budget:
        return text
    start = len(text) - (budget - head)
    turn = text.find("\n\n[", start, start + (budget - head) // 4)
    start = turn + 2 if turn != -1 else start
    return f"{text[:head]}\n\n[...{start - head} caracteres omitidos...]\n\n{text[start:]}"


def fit_content(main, subagents=""):
    """Conversa + subagentes dentro do teto. Quem perde espaco primeiro sao os subagentes."""
    if len(main) + len(subagents) > MAX_CONTENT_CHARS:
        main = cut_middle(main, MAX_CONTENT_CHARS - min(len(subagents), SUBAGENT_CHARS), HEAD_CHARS)
        room = max(MAX_CONTENT_CHARS - len(main), SUBAGENT_CHARS)
        subagents = cut_middle(subagents, room, room // 2)
    return main + subagents


def omitted_chars(content):
    """Quantos caracteres fit_content deixou de fora (0 se coube)."""
    if len(content) < MAX_CONTENT_CHARS // 2:
        return 0
    return sum(int(n) for n in _OMITTED_RE.findall(content))


def parse_transcript(path):
    """Le o JSONL principal + transcripts de subagentes (<session>/subagents/*.jsonl)
    e devolve (texto, n_user, n_assistant, first_ts, last_ts, user_texts).

    As contagens n_user/n_assistant refletem so a conversa principal; o conteudo
    dos subagentes e anexado ao texto para ficar disponivel no recall."""
    lines_out, user_texts, n_user, n_assistant, first_ts, last_ts = _parse_entries(path)

    # Subagentes ficam em projects/<dir>/<session>/subagents/agent-*.jsonl
    sub_lines = []
    subdir = os.path.join(os.path.splitext(path)[0], "subagents")
    for sub in sorted(glob.glob(os.path.join(subdir, "*.jsonl"))):
        s_lines, _, _, _, s_first, s_last = _parse_entries(sub)
        if not s_lines:
            continue
        agent_id = os.path.splitext(os.path.basename(sub))[0]
        sub_lines.append(f"--- subagent {agent_id} ---")
        sub_lines.extend(s_lines)
        # ISO-8601 do mesmo formato ordena como texto: a sessão vai do 1o ao ÚLTIMO evento de
        # qualquer transcript (antes, o último subagente em ordem alfabética definia o fim)
        first_ts = min(t for t in (first_ts, s_first) if t) if (first_ts or s_first) else None
        last_ts = max(t for t in (last_ts, s_last) if t) if (last_ts or s_last) else None

    main = "\n\n".join(lines_out)
    subagents = "\n\n".join(sub_lines)
    if main and subagents:
        subagents = "\n\n" + subagents
    return fit_content(main, subagents), n_user, n_assistant, first_ts, last_ts, user_texts


# Sessões gravadas antes do INTERNAL_PROMPT_MARKER existir: reconhece pelo inicio dos
# prompts do hub (extract, supersede, consolidate, defrag, profile, enforce, rerank).
# Sem isto, apagar o lixo do banco faria o adapter do Codex reimportar tudo de ~/.codex/sessions.
LEGACY_INTERNAL_PREFIXES = (
    "You extract durable, reusable memory from a coding-assistant session transcript.",
    "Two facts about the same project scope. Does the NEW fact make the OLD one obsolete?",
    "Compare two facts about the same project.",
    "You judge whether a stored memory fact is still worth recalling.",
    "You are profiling ONE developer from durable facts",
    "You turn a human code-workflow rule into a mechanical guard",
    "Rank the snippets by relevance to the QUERY",
)


def is_internal(user_texts):
    """Sessão aberta pelo próprio hub (extração, avaliação, amh ask). O AMH_NO_CAPTURE barra o
    hook; isto barra o backfill, o adapter do Codex e o `amh health`."""
    return any(t.lstrip().startswith((INTERNAL_PROMPT_MARKER, *LEGACY_INTERNAL_PREFIXES))
               for t in user_texts)


def strip_nul(obj):
    """Remove NUL bytes (\\u0000) — Postgres text nao aceita e rejeita o upsert."""
    if isinstance(obj, str):
        return obj.replace("\x00", "")
    if isinstance(obj, dict):
        return {k: strip_nul(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [strip_nul(v) for v in obj]
    return obj


def is_cursor_cli(transcript_path):
    """O Cursor CLI (`agent`) também roda os hooks do ~/.claude/settings.json, com o
    transcript dele (outro formato): esse turno é do adapter do Cursor CLI."""
    p = (transcript_path or "").replace(os.sep, "/")
    return "/.cursor/projects/" in p and "/agent-transcripts/" in p


def capture_cursor_cli(store, payload, env, cwd):
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts", "adapters"))
    import cursor_cli   # import tardio: só o Cursor CLI passa por aqui
    from handoff import git_snapshot
    try:
        row = cursor_cli.capture_from_hook(store, payload, env, git_snapshot(cwd) if cwd else None)
        if row:
            log(f"OK cursor-cli sessao {row['session_id']} salva ({len(row['content'])} chars)")
    except Exception as e:
        log(f"cursor-cli: erro ao salvar {payload.get('session_id')}: {type(e).__name__}: {e}")
    return 0


JSON_ESCAPES = set('"\\/bfnrtu')
_BACKSLASH_PAIR = re.compile(r"\\(.)", re.S)


def read_payload(stream, label=""):
    """JSON do hook. Há agente que manda barra invertida sem escape (um caminho ou regex no
    prompt: `Invalid \\escape`), e o turno inteiro se perdia. Só esse erro é reparado, dobrando
    a barra que não começa um escape válido; o reparo fica no log. Outro erro sobe."""
    raw = stream.read()
    try:
        return json.loads(raw, strict=False)
    except json.JSONDecodeError as e:
        if not e.msg.startswith("Invalid \\escape"):
            raise
    fixes = 0

    def fix(m):
        nonlocal fixes
        if m.group(1) in JSON_ESCAPES:
            return m.group(0)
        fixes += 1
        return "\\\\" + m.group(1)
    payload = json.loads(_BACKSLASH_PAIR.sub(fix, raw), strict=False)
    log(f"{label}stdin com {fixes} barra(s) invertida(s) sem escape; lido após reparo")
    return payload


def report(status, detail=""):
    """Resultado para o backfill (uma linha JSON no stdout). Na captura ao vivo não imprime nada."""
    if os.environ.get("AMH_CAPTURE_SOURCE") == "backfill":
        print(json.dumps({"amh_capture": status, "detail": detail}))


def http_error_label(code, body):
    """"HTTP 500 (57014)": status e código do Postgres, sem o corpo da resposta."""
    m = re.search(rb'"code"\s*:\s*"(\w{1,12})"', body)
    return f"HTTP {code}" + (f" ({m.group(1).decode()})" if m else "")


def main():
    # Guard anti-recursao: o provider CLI de extract_facts.py (claude -p / codex /
    # cursor-agent) dispara Stop/SessionEnd. Sem isso, cada extracao viraria uma
    # sessao capturada, que geraria facts, que rodaria outra sessao... loop.
    # A sessao fica no registro de exclusoes: o backfill so ve a transcricao, nao a variavel.
    no_capture = os.environ.get("AMH_NO_CAPTURE") == "1"
    try:
        payload = read_payload(sys.stdin)
    except Exception as e:
        log(f"stdin invalido: {e}")
        report("erro", "stdin invalido")
        return 0
    if not isinstance(payload, dict):
        log(f"stdin invalido: {type(payload).__name__} em vez de objeto")
        report("erro", "stdin invalido")
        return 0
    if no_capture:
        exclusions.record_from_hook(payload, log)
        report("pulada", "AMH_NO_CAPTURE")
        return 0

    session_id = payload.get("session_id")
    transcript_path = payload.get("transcript_path")
    cwd = payload.get("cwd") or os.getcwd()
    reason = payload.get("reason")

    if not session_id or not transcript_path:
        log(f"payload incompleto: {payload}")
        return 0

    env = config.ENV
    store = get_store()
    if not store.configured:
        log("store sem configuração (SUPABASE_URL/SECRET_KEY ausentes no .env)")
        report("erro", "store sem configuração")
        return 0

    if is_cursor_cli(transcript_path):
        return capture_cursor_cli(store, payload, env, cwd)

    account = exclusions.account_of(transcript_path)
    # so o Stop espera: o SessionEnd e o backfill gravam sempre. Antes de ler a transcricao, que
    # nessas sessoes tem centenas de MB
    token = capture_state.mark_pending(account, session_id, log)
    if payload.get("hook_event_name") == "Stop" and capture_state.should_wait(account, session_id):
        return 0
    with capture_state.lock(account, session_id, log) as mine:   # le a transcricao ja na sua vez
        if not mine:
            log(f"erro ao salvar {session_id}: outra captura desta sessao nao terminou")
            report("erro", "outra captura em andamento")
            return 0
        try:
            return save(store, env, payload, account, token)
        except Exception as e:   # hook nao derruba sessao; a pendencia fica para o backfill
            log(f"erro ao salvar {session_id}: {type(e).__name__} {e}")
            report("erro", type(e).__name__)
            return 0


def save(store, env, payload, account, token):
    session_id, transcript_path = payload["session_id"], payload["transcript_path"]
    cwd, reason = payload.get("cwd") or os.getcwd(), payload.get("reason")
    content, n_user, n_assistant, first_ts, last_ts, user_texts = parse_transcript(transcript_path)
    if not content:
        log(f"sessao {session_id} sem conteudo textual; nada a salvar")
        capture_state.mark_saved(account, session_id, token, 0, 0, log)
        report("pulada", "vazia")
        return 0
    if is_internal(user_texts):
        log(f"sessao {session_id} interna do hub; nada a salvar")
        capture_state.mark_saved(account, session_id, token, 0, 0, log)
        report("pulada", "interna")
        return 0
    summary = build_summary(user_texts, n_user, n_assistant)

    now = datetime.now(timezone.utc).isoformat()
    row = {
        "session_id": session_id,
        "tool": TOOL,
        "machine": socket.gethostname(),
        "project": project_key(cwd, {**env, **os.environ}),
        "started_at": first_ts or now,
        "ended_at": last_ts or now,
        "content": content,
        "summary": summary,
        "metadata": {
            "cwd": cwd,
            "transcript_path": transcript_path,
            "n_user": n_user,
            "n_assistant": n_assistant,
            "hook_reason": reason,
            "git": git_snapshot(cwd),   # estado do repo pra passagem de contexto (handoff.py)
        },
    }
    usage = claude_usage(transcript_path)   # tokens por modelo (custo por tarefa: amh cost)
    if usage:
        row["usage"] = usage

    try:
        status = store.upsert_session(strip_nul(row))
        capture_state.mark_saved(account, session_id, token, len(content), omitted_chars(content), log)
        log(f"OK sessao {session_id} salva ({n_user}u/{n_assistant}a, "
            f"{len(content)} chars) HTTP {status}")
        report("salva")
    except urllib.error.HTTPError as e:
        # so status e codigo: o corpo de um erro do Postgres pode trazer a linha recusada (conteudo)
        label = http_error_label(e.code, e.read())
        log(f"HTTPError {e.code} ao salvar {session_id}: {label}")
        report("erro", label)
    except Exception as e:
        log(f"erro ao salvar {session_id}: {type(e).__name__} {e}")
        report("erro", type(e).__name__)
    ops_snapshot.push({**env, **os.environ})
    return 0

if __name__ == "__main__":
    sys.exit(main())
