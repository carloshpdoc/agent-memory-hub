"""
agent-memory-hub — minimal S3 client (PUT, GET, LIST) signed with SigV4. Pure stdlib.

Used by the postgrest backend for the raw transcript archive and by server/blob_copy.py.
"""
import hashlib
import hmac
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

SAFE = "-_.~"


def _quote(s, safe=""):
    return urllib.parse.quote(s, safe=SAFE + safe)


class S3:
    def __init__(self, bucket, region, access_key, secret_key):
        self.bucket, self.region = bucket, region
        self.access_key, self.secret_key = access_key, secret_key

    @staticmethod
    def now():
        return datetime.now(timezone.utc)

    def _request(self, method, key="", query=None, data=b"", headers=None, timeout=120):
        missing = [n for n, v in (("S3_BUCKET", self.bucket), ("S3_REGION", self.region),
                                  ("S3_ACCESS_KEY", self.access_key), ("S3_SECRET_KEY", self.secret_key)) if not v]
        if missing:
            raise RuntimeError(f"faltam no .env: {', '.join(missing)}")
        host = f"{self.bucket}.s3.{self.region}.amazonaws.com"
        path = "/" + _quote(key, safe="/")
        qs = "&".join(f"{_quote(k)}={_quote(v)}" for k, v in sorted((query or {}).items()))
        stamp = self.now().strftime("%Y%m%dT%H%M%SZ")
        payload = hashlib.sha256(data).hexdigest()
        signed = {**{k.lower(): v for k, v in (headers or {}).items()},
                  "host": host, "x-amz-content-sha256": payload, "x-amz-date": stamp}
        names = ";".join(sorted(signed))
        canonical = "\n".join([method, path, qs, *(f"{k}:{signed[k]}" for k in sorted(signed)), "", names, payload])
        scope = f"{stamp[:8]}/{self.region}/s3/aws4_request"
        to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
        key_ = ("AWS4" + self.secret_key).encode()
        for part in (stamp[:8], self.region, "s3", "aws4_request"):
            key_ = hmac.new(key_, part.encode(), hashlib.sha256).digest()
        signature = hmac.new(key_, to_sign.encode(), hashlib.sha256).hexdigest()
        auth = f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, SignedHeaders={names}, Signature={signature}"
        req = urllib.request.Request(f"https://{host}{path}" + (f"?{qs}" if qs else ""), method=method,
                                     data=data if method == "PUT" else None,
                                     headers={**{k: v for k, v in signed.items() if k != "host"}, "Authorization": auth})
        return urllib.request.urlopen(req, timeout=timeout).read()

    def put(self, key, data, content_type, timeout=120):
        self._request("PUT", key, data=data, headers={"Content-Type": content_type}, timeout=timeout)

    def get(self, key):
        return self._request("GET", key)

    def list(self, prefix):
        """{chave: {"size", "updated"}} de tudo sob o prefixo."""
        out, token = {}, None
        while True:
            query = {"list-type": "2", "prefix": prefix, **({"continuation-token": token} if token else {})}
            root = ET.fromstring(self._request("GET", query=query))
            ns = root.tag[:root.tag.index("}") + 1] if root.tag.startswith("{") else ""
            for item in root.iter(f"{ns}Contents"):
                out[item.findtext(f"{ns}Key")] = {"size": int(item.findtext(f"{ns}Size")),
                                                  "updated": item.findtext(f"{ns}LastModified")}
            if root.findtext(f"{ns}IsTruncated") != "true":
                return out
            token = root.findtext(f"{ns}NextContinuationToken")
