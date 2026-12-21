"""
agent-memory-hub — registro local das sessões excluídas da memória de propósito.

Uma sessão aberta com AMH_NO_CAPTURE=1 (extração, benchmark, automação diária) nunca é salva. Antes
deste registro isso só existia como variável de ambiente, que não fica na transcrição: o backfill via
a transcrição no disco, não achava a sessão no banco e a contava como falha (ou a importaria como
memória). Aqui fica o fato, por máquina, para o backfill e o `amh health` respeitarem.

Formato: JSON Lines, uma exclusão por linha, chave (account_id, session_id):
  {"session_id", "account_id", "runtime", "reason", "source", "excluded_at"}
Nada de prompt, transcrição, caminho de projeto ou credencial.

- Idempotente: gravar de novo a mesma chave não acrescenta linha.
- Escritas concorrentes: flock exclusivo no próprio arquivo; a checagem de existência e o append
  acontecem sob a mesma trava; cada registro é um único write + fsync.
- Falha explícita: leitura com linha inválida levanta ExclusionsError (quem chama decide; o backfill
  recusa importar, porque uma exclusão ilegível poderia virar memória).

Stdlib pura (roda nos hooks, sem .venv).
"""
import fcntl
import json
import os
import re
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
DEFAULT_PATH = os.path.join(REPO, ".capture-exclusions.jsonl")   # gitignored, por máquina
PATH_ENV = "AMH_EXCLUSIONS_PATH"
RUNTIME = "claude-code"
REASON = "AMH_NO_CAPTURE"
# marca no capture.log de exclusão que NÃO pôde ser gravada: o backfill não importa esses ids
FAILED_MARK = "ERRO registro de exclusoes"
_SID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_TAG_RE = re.compile(r"[^A-Za-z0-9 _.:/@=+-]")
_ACCOUNT_RE = re.compile(r"/([^/]+)/projects/[^/]+/[^/]+\.jsonl$")
_ACCOUNT_OK = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class ExclusionsError(Exception):
    """Registro ilegível ou impossível de gravar: nunca tratar como 'sem exclusões'."""


def path(env=None):
    env = os.environ if env is None else env
    return env.get(PATH_ENV) or DEFAULT_PATH


def account_of(transcript_path, env=None):
    """Conta = nome do config dir do Claude Code (.claude, .claude-work, ...), o mesmo que o
    backfill enumera. Pela transcrição quando dá; senão pelo CLAUDE_CONFIG_DIR; senão .claude."""
    env = os.environ if env is None else env
    m = _ACCOUNT_RE.search(transcript_path or "")
    if m:
        return m.group(1)
    cfg = env.get("CLAUDE_CONFIG_DIR")
    if cfg:
        return os.path.basename(os.path.normpath(os.path.expanduser(cfg)))
    return ".claude"


def _tag(value, default):
    """Motivo/origem curtos e sem quebra de linha: só identificadores, nunca texto livre de sessão."""
    v = _TAG_RE.sub("", str(value or ""))[:80].strip()
    return v or default


def _parse(lines, where):
    out = {}
    for n, raw in enumerate(lines, 1):
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
            key = (rec["account_id"], rec["session_id"])
        except (ValueError, KeyError, TypeError) as e:
            raise ExclusionsError(f"{where}: linha {n} inválida ({type(e).__name__}); "
                                  "corrija a linha antes de rodar o backfill") from e
        out.setdefault(key, rec)            # a primeira gravação vale; repetição não muda nada
    return out


def load(p=None):
    """{(account_id, session_id): registro}. Arquivo ausente = vazio. Qualquer outra falha levanta."""
    p = p or path()
    try:
        with open(p, encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_SH)
            try:
                return _parse(fh.read().splitlines(), p)
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
    except FileNotFoundError:
        return {}
    except ExclusionsError:
        raise
    except (OSError, UnicodeDecodeError) as e:
        raise ExclusionsError(f"{p}: não foi possível ler ({type(e).__name__}: {e})") from e


def record(session_id, account_id, reason, source, runtime=RUNTIME, p=None, now=None):
    """Grava a exclusão se ainda não existir. -> True se acrescentou, False se já estava lá.
    Levanta ExclusionsError em id inválido, registro corrompido ou falha de escrita."""
    if not session_id or not _SID_RE.match(str(session_id)):
        raise ExclusionsError(f"session_id inválido: {str(session_id)[:40]!r}")
    if not _ACCOUNT_OK.match(str(account_id or "")):
        raise ExclusionsError(f"conta inválida: {str(account_id)[:40]!r}")
    p = p or path()
    rec = {"session_id": str(session_id), "account_id": str(account_id), "runtime": _tag(runtime, RUNTIME),
           "reason": _tag(reason, REASON), "source": _tag(source, "desconhecida"),
           "excluded_at": (now or datetime.now(timezone.utc)).isoformat()}
    line = json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n"
    try:
        os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
        fd = os.open(p, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    except OSError as e:
        raise ExclusionsError(f"{p}: não foi possível abrir para gravar ({type(e).__name__}: {e})") from e
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with os.fdopen(os.dup(fd), "r", encoding="utf-8") as fh:
            fh.seek(0)
            text = fh.read()
        if (rec["account_id"], rec["session_id"]) in _parse(text.splitlines(), p):
            return False
        data = ("" if not text or text.endswith("\n") else "\n").encode() + line.encode("utf-8")
        size = os.fstat(fd).st_size
        try:
            if os.write(fd, data) != len(data):
                raise OSError("escrita incompleta")
            os.fsync(fd)
        except OSError:
            os.ftruncate(fd, size)      # sem linha pela metade: ela travaria toda leitura seguinte
            raise
        return True
    except (OSError, UnicodeDecodeError) as e:
        raise ExclusionsError(f"{p}: falha ao gravar ({type(e).__name__}: {e})") from e
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def record_from_hook(payload, log):
    """Chamado pelos hooks quando AMH_NO_CAPTURE=1. Nunca levanta (hook não derruba sessão): falha
    vira linha no capture.log, que o backfill lê como "não importar". Loga só a primeira gravação."""
    if os.environ.get("AMH_CAPTURE_SOURCE") == "backfill":
        return                          # é o backfill recuperando a sessão, não a sessão se excluindo
    sid, transcript = payload.get("session_id"), payload.get("transcript_path") or ""
    if not sid or "/.cursor/" in transcript:   # o Cursor CLI dispara estes hooks; tem adapter próprio
        return
    account = account_of(transcript)
    event = _tag(payload.get("hook_event_name"), "?")
    try:
        if record(sid, account, REASON, f"hook:{event}"):
            log(f"sessao {sid} fora da memoria de proposito ({REASON}, hook:{event}, conta {account})")
    except ExclusionsError as e:
        log(f"{FAILED_MARK} {account}/{_tag(sid, '?')}: {e}")
