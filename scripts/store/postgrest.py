"""
agent-memory-hub — backend for a self-hosted Postgres behind PostgREST (server/).

Same schema, same HTTP API and same queries as the Supabase backend; only the URL prefix and
the credentials differ (AMH_API_URL, AMH_API_KEY: a JWT with role=service_role). Pure stdlib.
"""
from . import config
from .supabase import SupabaseStore


class PostgrestStore(SupabaseStore):
    name = "postgrest"
    rest_prefix = "/"

    def __init__(self, url=None, key=None):
        url = url if url is not None else config.get("AMH_API_URL")
        super().__init__(url=(url or "").rstrip("/"),
                         key=(key if key is not None else config.get("AMH_API_KEY")) or "", embed_key="")
