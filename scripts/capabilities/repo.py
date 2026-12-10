"""
Agent Capabilities — persistence. Reuses config_items (sql/11) through the store, no new table:
  cap-project    "<project>@<account>"  files {"project.json": document (model.py)}
  cap-profile    "<profile>"            files {"profile.json": {description, include, exclude}}
  cap-inventory  "<target>"             files {"inventory.json": [capabilities, no secrets]}
                 "<target>|<project>"   the project's own items (repo skills, .mcp.json, local scope)
  cap-observed   "<target>|<project>"   last `amh project verify`: what a real session loaded
config_sync only ever reads its own kinds, so cap-* items are never installed by the sync, and
the dashboard Sync tab leaves them out.

Local-first. Every document read from the store is cached in <home>/cache with an HMAC (local
random key, claude_adapter.digest_key) of its content and of its name, so a cache edited by hand,
copied from another project or another account, or half-written is refused — never trusted,
never "fixed". Offline, the cache is used and reported as stale, up to a maximum age
(AMH_CAPS_CACHE_MAX_AGE_H, default 720 h); older than that it is not used. A document that
disappeared from the store or was revoked leaves a revocation marker in the cache, so an
offline start afterwards does not bring it back. A document that the store returns but that
does not validate is an error, not "offline". Writes need the store and are conditional on the
hash that was read (optimistic concurrency): a concurrent save fails with ConflictError.
"""
import hashlib
import hmac
import json
import os
import tempfile
from datetime import datetime, timezone

from capabilities import claude_adapter, identity, model

KIND_PROJECT, KIND_PROFILE, KIND_INVENTORY = "cap-project", "cap-profile", "cap-inventory"
KIND_OBSERVED, KIND_APPROVALS = "cap-observed", "cap-approvals"     # approvals: só cache local
FILE = {KIND_PROJECT: "project.json", KIND_PROFILE: "profile.json", KIND_INVENTORY: "inventory.json",
        KIND_OBSERVED: "observed.json"}
DEFAULT_CACHE_MAX_AGE_H = 720


class OfflineError(RuntimeError):
    pass


class ConflictError(RuntimeError):
    pass


def caps_home(env=os.environ):
    return os.path.expanduser(env.get("AMH_CAPS_HOME") or "~/.config/amh/capabilities")


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def files_hash(files):
    return hashlib.sha256(model.canonical(files).encode()).hexdigest()


def atomic_write(path, text, mode=0o600):
    """Escreve em temp + rename e LÊ DE VOLTA: o que ficou no disco é o que foi pedido."""
    d = os.path.dirname(path)
    claude_adapter._private_dirs(d)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    with open(path, encoding="utf-8") as f:
        if f.read() != text:
            raise OSError(f"{path}: conteúdo gravado não confere com o pedido")


class Repo:
    def __init__(self, store=None, store_factory=None, home=None, machine=None, env=os.environ):
        self._st, self._factory = store, store_factory
        self.home = home or caps_home(env)
        self.machine = machine or identity.machine()
        self.offline_reason = None
        self.invalid_profiles = {}
        self.max_age_h = float(env.get("AMH_CAPS_CACHE_MAX_AGE_H") or DEFAULT_CACHE_MAX_AGE_H)
        self._closed = False
        self._key = None

    # ---- store ------------------------------------------------------------------------
    def close(self, reason):
        """Daqui em diante só cache — e uma thread atrasada não reabre o store (fábrica descartada)."""
        self._closed, self._st, self._factory = True, None, None
        self.offline_reason = reason

    def store(self):
        if self._closed:
            return None
        if self._st is None and self._factory is not None:
            factory, self._factory = self._factory, None
            try:
                st = factory()
            except Exception as e:   # sem .env, sem rede: segue pelo cache, com o motivo
                self.offline_reason = f"{type(e).__name__}: {e}"
                return None
            if not self._closed:
                self._st = st
        return self._st

    def _items(self, kind, name=None):
        st = self.store()
        if st is None:
            raise OfflineError(self.offline_reason or "sem store configurado")
        try:
            rows = st.config_items([kind], name_prefix=name) if name else st.config_items([kind])
        except Exception as e:
            self.offline_reason = f"{type(e).__name__}: {e}"
            raise OfflineError(self.offline_reason) from e
        return [r for r in rows if r.get("kind") == kind and (name is None or r.get("name") == name)]

    # ---- cache ------------------------------------------------------------------------
    def _mac(self, kind, name, payload):
        if self._key is None:
            self._key = claude_adapter.digest_key(self.home)
        return hmac.new(self._key, model.canonical([kind, name, payload]).encode(), hashlib.sha256).hexdigest()

    def _cache_path(self, kind, name):
        return os.path.join(self.home, "cache", kind, identity.safe_name(name) + ".json")

    def _cache_put(self, kind, name, doc, item_hash, revoked=False):
        payload = {"doc": doc, "item_hash": item_hash, "fetched_at": now_iso(), "revoked": revoked}
        atomic_write(self._cache_path(kind, name),
                     model.canonical({"name": name, "kind": kind, **payload, "mac": self._mac(kind, name, payload)}))

    def _cache_get(self, kind, name):
        """(body|None, motivo). Recusa cache ilegível, de outro nome/tipo, adulterado ou velho demais."""
        try:
            with open(self._cache_path(kind, name), encoding="utf-8") as f:
                body = json.load(f)
        except FileNotFoundError:
            return None, None
        except (OSError, ValueError) as e:
            return None, f"cache ilegível ({type(e).__name__}): ignorado"
        payload = {k: body.get(k) for k in ("doc", "item_hash", "fetched_at", "revoked")}
        if body.get("name") != name or body.get("kind") != kind:
            return None, "cache de outro projeto/conta: ignorado"
        if not hmac.compare_digest(str(body.get("mac")), self._mac(kind, name, payload)):
            return None, "cache inválido (não confere com a assinatura local): ignorado"
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(body["fetched_at"])).total_seconds() / 3600
        except (TypeError, ValueError):
            return None, "cache sem data válida: ignorado"
        if age > self.max_age_h:
            return None, f"cache expirado ({age:.0f} h > {self.max_age_h:.0f} h): ignorado"
        body["age_hours"] = round(age, 1)
        return body, None

    # ---- documentos -------------------------------------------------------------------
    def _get(self, kind, name):
        """(doc, meta). meta: source remote|cache|none, stale, item_hash, reason."""
        try:
            rows = self._items(kind, name)
        except OfflineError as e:
            body, bad = self._cache_get(kind, name)
            if body and body.get("revoked"):
                return None, {"source": "cache", "stale": True, "revoked": True, "age_hours": body["age_hours"],
                              "reason": f"{e}; revogado/removido no store (marcador local)"}
            if body:
                return body["doc"], {"source": "cache", "stale": True, "age_hours": body["age_hours"],
                                     "item_hash": body.get("item_hash"), "reason": str(e)}
            return None, {"source": "none", "stale": True, "reason": f"{e}; {bad}" if bad else str(e)}
        if not rows:
            if os.path.exists(self._cache_path(kind, name)):        # sumiu do store: não volta offline
                self._cache_put(kind, name, None, None, revoked=True)
            return None, {"source": "remote", "stale": False, "item_hash": None}
        row = rows[0]
        try:
            doc = json.loads(row["files"][FILE[kind]])
        except (KeyError, TypeError, ValueError) as e:
            raise model.ModelError(f"{kind} {name}: documento ilegível no store ({type(e).__name__})") from e
        self._cache_put(kind, name, doc, row.get("hash"))
        return doc, {"source": "remote", "stale": False, "item_hash": row.get("hash"), "item_id": row.get("id")}

    def _put(self, kind, name, doc, base_hash=None, check_base=True):
        files = {FILE[kind]: model.canonical(doc)}
        h = files_hash(files)
        rows = self._items(kind, name)
        st = self.store()
        fields = {"files": files, "hash": h, "source_machine": self.machine, "updated_at": now_iso()}
        if rows:
            if check_base and rows[0].get("hash") != base_hash:
                raise ConflictError(f"{name} mudou desde a sua leitura (outra máquina/aba salvou): recarregue")
            if check_base:
                if st.update_config_item_if(rows[0]["id"], base_hash, fields) != 1:   # corrida entre ler e gravar
                    raise ConflictError(f"{name} mudou enquanto você salvava: recarregue")
            else:
                st.update_config_item(rows[0]["id"], fields)
        else:
            if check_base and base_hash:
                raise ConflictError(f"{name} foi removido desde a sua leitura")
            try:
                st.create_config_item({"kind": kind, "name": name, "files": files, "hash": h,
                                       "source_machine": self.machine})
            except Exception as e:                     # unique(kind, name): outro criou ao mesmo tempo
                if self._items(kind, name):
                    raise ConflictError(f"{name} foi criado por outra máquina/aba ao mesmo tempo: recarregue") from e
                raise
        self._cache_put(kind, name, doc, h)
        return h

    def project(self, name):
        doc, meta = self._get(KIND_PROJECT, name)
        return (model.validate_doc(doc) if doc else None), meta

    def save_project(self, name, doc, base_hash):
        model.validate_doc(doc)
        return self._put(KIND_PROJECT, name, doc, base_hash)

    def projects(self):
        return sorted(r["name"] for r in self._items(KIND_PROJECT))

    def profiles(self):
        """Embutidos + os do usuário (o do usuário vence no mesmo nome). Offline: embutidos + cache."""
        out = dict(model.BUILTIN_PROFILES)
        try:
            rows = self._items(KIND_PROFILE)
        except OfflineError:
            for p in sorted(glob_cache(self.home, KIND_PROFILE)):
                body, _ = self._cache_get(KIND_PROFILE, p)
                if body and body.get("doc"):
                    out[p] = body["doc"]
            return out
        for r in rows:
            try:
                out[r["name"]] = model.validate_profile(r["name"], json.loads(r["files"][FILE[KIND_PROFILE]]))
                self._cache_put(KIND_PROFILE, r["name"], out[r["name"]], r.get("hash"))
            except (model.ModelError, ValueError, KeyError, TypeError) as e:
                self.invalid_profiles[r.get("name")] = f"{type(e).__name__}: {e}"   # fica de fora, com motivo
        return out

    def save_profile(self, name, prof):
        prof = model.validate_profile(name, prof)
        return self._put(KIND_PROFILE, name, prof, check_base=False)

    def approvals(self, target):
        """({capability id: "rejected"}, meta): o que a Sincronização rejeitou para este alvo (é o único
        status que a resolução usa). Só itens do Claude Code ('claude:'). Consulta enxuta (sem files).
        Offline: o último conjunto obtido (cache); sem cache, None — nunca um vazio silencioso."""
        try:
            st = self.store()
            if st is None:
                raise OfflineError(self.offline_reason or "sem store")
            rows = st.rejected_config_items(target, ["skill", "mcp", "plugin"])
        except Exception as e:
            body, bad = self._cache_get(KIND_APPROVALS, target)
            reason = str(e) if isinstance(e, OfflineError) else f"{type(e).__name__}: {e}"
            if body:
                return body["doc"], {"source": "cache", "stale": True, "age_hours": body["age_hours"], "reason": reason}
            return None, {"source": "none", "reason": f"{reason}; {bad}" if bad else reason}
        out = {}
        for it in rows:
            if it["kind"] == "skill":
                out[f"skill:user:{it['name']}"] = "rejected"
            elif it["name"].startswith("claude:"):            # codex:/cursor: são de outra ferramenta
                rest = it["name"].split(":", 1)[1]
                out[f"mcp:user:{rest}" if it["kind"] == "mcp" else f"plugin:{rest}"] = "rejected"
        self._cache_put(KIND_APPROVALS, target, out, None)
        return out, {"source": "remote", "stale": False}

    def inventory(self, target):
        return self._get(KIND_INVENTORY, target)

    def inventories(self):
        return sorted(r["name"] for r in self._items(KIND_INVENTORY))

    def publish_inventory(self, target, items):
        return self._put(KIND_INVENTORY, target, items, check_base=False)

    def observed(self, key):
        return self._get(KIND_OBSERVED, key)

    def publish_observed(self, key, report):
        h = self._put(KIND_OBSERVED, key, report, check_base=False)
        got, meta = self._get(KIND_OBSERVED, key)            # lê de volta
        if meta.get("item_hash") != h:
            raise OSError(f"observado {key}: o store não devolveu o que foi gravado")
        return h


def glob_cache(home, kind):
    """Nomes dos documentos em cache (lidos de dentro de cada arquivo; ilegível = marcador visível)."""
    d = os.path.join(home, "cache", kind)
    out = []
    for f in os.listdir(d) if os.path.isdir(d) else []:
        try:
            with open(os.path.join(d, f), encoding="utf-8") as fh:
                out.append(json.load(fh)["name"])
        except (OSError, ValueError, KeyError):
            out.append(f"<cache ilegível: {f}>")
    return out
