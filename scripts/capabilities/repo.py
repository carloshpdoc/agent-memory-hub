"""
Agent Capabilities — persistence. Reuses config_items (sql/11) through the store, no new table:
  cap-project    "<project>@<account>"  files {"project.json": document (model.py)}
  cap-profile    "<profile>"            files {"profile.json": {description, include, exclude}}
  cap-inventory  "<target>"             files {"inventory.json": [capabilities, no secrets]}
                 "<target>|<project>"   the project's own items (repo skills, .mcp.json, local scope)
  cap-observed   "<target>|<project>"   last `amh project verify`: what a real session loaded
config_sync only ever reads its own kinds, so cap-* items are never installed by the sync, and
the dashboard Sync tab leaves them out.

Local-first: every document read from the store is cached in <home>/cache with the hash of its
content. When the store is unreachable the cache is used and reported as stale; a cache whose
hash does not match its content is ignored (never trusted, never "fixed"). Writes need the
store: an offline edit fails loudly instead of being silently queued.
"""
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone

from capabilities import identity, model

KIND_PROJECT, KIND_PROFILE, KIND_INVENTORY = "cap-project", "cap-profile", "cap-inventory"
KIND_OBSERVED = "cap-observed"
FILE = {KIND_PROJECT: "project.json", KIND_PROFILE: "profile.json", KIND_INVENTORY: "inventory.json",
        KIND_OBSERVED: "observed.json"}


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
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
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


class Repo:
    def __init__(self, store=None, store_factory=None, home=None, machine=None):
        self._st, self._factory = store, store_factory
        self.home = home or caps_home()
        self.machine = machine or identity.machine()
        self.offline_reason = None
        self.invalid_profiles = {}

    # ---- store ------------------------------------------------------------------------
    def store(self):
        if self._st is None and self._factory is not None:
            try:
                self._st = self._factory()
            except Exception as e:   # sem .env, sem rede: segue pelo cache, com o motivo
                self.offline_reason = f"{type(e).__name__}: {e}"
                self._factory = None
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
    def _cache_path(self, kind, name):
        return os.path.join(self.home, "cache", kind, identity.safe_name(name) + ".json")

    def _cache_put(self, kind, name, doc, item_hash):
        body = {"name": name, "doc": doc, "doc_hash": files_hash(doc), "item_hash": item_hash,
                "fetched_at": now_iso()}
        atomic_write(self._cache_path(kind, name), model.canonical(body))

    def _cache_get(self, kind, name):
        try:
            with open(self._cache_path(kind, name), encoding="utf-8") as f:
                body = json.load(f)
        except FileNotFoundError:
            return None, None
        except (OSError, ValueError) as e:
            return None, f"cache ilegível ({type(e).__name__})"
        if body.get("name") != name or body.get("doc_hash") != files_hash(body.get("doc")):
            return None, "cache inválido (conteúdo não confere com o hash): ignorado"
        return body, None

    # ---- documentos -------------------------------------------------------------------
    def _get(self, kind, name):
        """(doc, meta). meta: source remote|cache|none, stale, item_hash, reason."""
        try:
            rows = self._items(kind, name)
        except OfflineError as e:
            body, bad = self._cache_get(kind, name)
            if body:
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(body["fetched_at"])).total_seconds() / 3600
                return body["doc"], {"source": "cache", "stale": True, "age_hours": round(age, 1),
                                     "item_hash": body.get("item_hash"), "reason": str(e)}
            return None, {"source": "none", "stale": True, "reason": bad or str(e)}
        if not rows:
            return None, {"source": "remote", "stale": False, "item_hash": None}
        row = rows[0]
        doc = json.loads(row["files"][FILE[kind]])
        self._cache_put(kind, name, doc, row.get("hash"))
        return doc, {"source": "remote", "stale": False, "item_hash": row.get("hash"), "item_id": row.get("id")}

    def _put(self, kind, name, doc, base_hash=None, check_base=True):
        files = {FILE[kind]: model.canonical(doc)}
        h = files_hash(files)
        rows = self._items(kind, name)
        st = self.store()
        if rows:
            if check_base and rows[0].get("hash") != base_hash:
                raise ConflictError(f"{name} mudou desde a sua leitura (outra máquina/aba salvou): recarregue")
            st.update_config_item(rows[0]["id"], {"files": files, "hash": h, "source_machine": self.machine,
                                                  "updated_at": now_iso()})
        else:
            if check_base and base_hash:
                raise ConflictError(f"{name} foi removido desde a sua leitura")
            st.create_config_item({"kind": kind, "name": name, "files": files, "hash": h,
                                   "source_machine": self.machine})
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
        """Embutidos + os do usuário (o do usuário vence no mesmo nome). Offline: só embutidos + cache."""
        out = dict(model.BUILTIN_PROFILES)
        try:
            for r in self._items(KIND_PROFILE):
                try:
                    out[r["name"]] = model.validate_profile(r["name"], json.loads(r["files"][FILE[KIND_PROFILE]]))
                    self._cache_put(KIND_PROFILE, r["name"], out[r["name"]], r.get("hash"))
                except (model.ModelError, ValueError, KeyError) as e:
                    self.invalid_profiles[r.get("name")] = f"{type(e).__name__}: {e}"   # fica de fora, com motivo
        except OfflineError:
            for p in sorted(glob_cache(self.home, KIND_PROFILE)):
                body, _ = self._cache_get(KIND_PROFILE, p)
                if body:
                    out[p] = body["doc"]
        return out

    def save_profile(self, name, prof):
        prof = model.validate_profile(name, prof)
        return self._put(KIND_PROFILE, name, prof, check_base=False)

    def inventory(self, target):
        doc, meta = self._get(KIND_INVENTORY, target)
        return doc, meta

    def inventories(self):
        return sorted(r["name"] for r in self._items(KIND_INVENTORY))

    def publish_inventory(self, target, items):
        return self._put(KIND_INVENTORY, target, items, check_base=False)

    def observed(self, key):
        return self._get(KIND_OBSERVED, key)

    def publish_observed(self, key, report):
        return self._put(KIND_OBSERVED, key, report, check_base=False)


def glob_cache(home, kind):
    d = os.path.join(home, "cache", kind)
    out = []
    for f in os.listdir(d) if os.path.isdir(d) else []:
        try:
            with open(os.path.join(d, f), encoding="utf-8") as fh:
                out.append(json.load(fh)["name"])
        except (OSError, ValueError, KeyError):
            out.append(f"<cache ilegível: {f}>")   # visível; _cache_get recusa e diz por quê
    return out
