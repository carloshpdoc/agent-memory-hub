"""
agent-memory-hub — o que falta salvar de cada sessão do Claude Code (por máquina).

A captura regrava a conversa inteira a cada turno. Nas muito longas isso custa segundos no banco e às
vezes estoura o tempo limite, então o Stop delas só grava de tempos em tempos (THROTTLE_S); o
SessionEnd grava sempre. Aqui fica o que o banco não sabe: se a versão que ele tem está atrasada
(gravação que falhou, foi morta no meio ou foi adiada). O backfill lê isto e regrava a que ficou para
trás; sem isto, "a sessão está no banco" escondia um final perdido.

Um JSON por sessão em .capture-state/, só enquanto importa: conversa curta já salva não deixa arquivo.
  {"pending", "saved_at", "chars", "omitted"}   (contagens e horário, nenhum conteúdo)

"pending" guarda quem anotou a pendência, e cada captura só limpa a própria: se chegou um turno novo
enquanto a anterior gravava, a pendência dele fica. `lock` põe em fila as capturas da mesma sessão,
senão um Stop lento terminaria depois do SessionEnd e gravaria por cima a versão antiga.

É melhor esforço: erro aqui vira linha de log e a captura segue.
"""
import contextlib
import fcntl
import json
import os
import time
import uuid
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(os.path.dirname(HERE), ".capture-state")   # gitignored
LONG_CHARS = 2_000_000    # abaixo disso a gravação quase nunca falha (medido: até 0,6%; acima, 10%)
THROTTLE_S = 600
LOCK_WAIT_S = 60          # quem não conseguir a vez não grava; a pendência fica para o backfill
SETTLED_S = 900           # pendente há menos que isso pode ser só uma gravação em andamento


def _path(account, sid):
    return os.path.join(DIR, f"{account}__{sid}.json".replace(os.sep, "_"))


def _lock_path(kind, account, sid):
    """64 travas fixas, e não uma por sessão, para a pasta não crescer sem limite."""
    return os.path.join(DIR, f"{kind}-{zlib.crc32(f'{account}/{sid}'.encode()) % 64:02d}")


def load(account, sid):
    """Estado da sessão, ou {} se não há nada anotado (ou está ilegível)."""
    try:
        with open(_path(account, sid)) as fh:
            st = json.load(fh)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(account, sid, st, log):
    p = _path(account, sid)
    tmp = f"{p}.{os.getpid()}.tmp"
    try:
        os.makedirs(DIR, mode=0o700, exist_ok=True)
        with open(tmp, "w") as fh:
            json.dump(st, fh)
        os.replace(tmp, p)
    except OSError as e:
        log(f"estado da captura nao gravado ({sid}): {type(e).__name__}")


@contextlib.contextmanager
def lock(account, sid, log):
    """Uma captura por vez para a mesma sessão. Entrega False se a vez não chegou em LOCK_WAIT_S."""
    try:
        os.makedirs(DIR, mode=0o700, exist_ok=True)
        fh = open(_lock_path("lock", account, sid), "w")
    except OSError as e:
        log(f"captura sem trava ({sid}): {type(e).__name__}")
        yield True
        return
    with fh:
        deadline = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(0.1)
        yield True


@contextlib.contextmanager
def _editing(account, sid):
    """Ler e regravar a anotação sem outra captura no meio. Curta: nunca cobre a gravação no banco."""
    try:
        os.makedirs(DIR, mode=0o700, exist_ok=True)
        fh = open(_lock_path("state", account, sid), "w")
    except OSError:                  # sem pasta não há anotação a proteger; _write registra o erro
        yield
        return
    with fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def mark_pending(account, sid, log):
    """Antes de gravar: se o processo morrer no meio, a pendência já está anotada. -> quem anotou"""
    token = uuid.uuid4().hex
    with _editing(account, sid):
        _write(account, sid, {**load(account, sid), "pending": token}, log)
    return token


def mark_saved(account, sid, token, chars, omitted, log, now=None):
    with _editing(account, sid):
        newer = load(account, sid).get("pending")
        newer = newer if newer != token else False       # outra captura anotou depois desta começar
        if chars >= LONG_CHARS or omitted or newer:
            _write(account, sid, {"pending": newer, "saved_at": now or time.time(), "chars": chars,
                                  "omitted": omitted}, log)
            return
        try:
            os.remove(_path(account, sid))
        except FileNotFoundError:
            pass
        except OSError as e:
            log(f"estado da captura nao removido ({sid}): {type(e).__name__}")


def should_wait(account, sid, now=None):
    """True se a sessão é longa e foi salva há menos de THROTTLE_S."""
    st = load(account, sid)
    age = (now or time.time()) - st.get("saved_at", 0)
    return st.get("chars", 0) >= LONG_CHARS and 0 <= age < THROTTLE_S


def is_outdated(account, sid, now=None):
    """True se o banco tem uma versão atrasada e ninguém mexe na sessão há SETTLED_S."""
    try:
        age = (now or time.time()) - os.path.getmtime(_path(account, sid))
    except OSError:
        return False
    return age >= SETTLED_S and bool(load(account, sid).get("pending"))
