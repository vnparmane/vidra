import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit

import httpx

from ..common import fingerprint, relative_path
from ..domain.models import DiscoveryInput
from .contracts import identifier
from .database import sqlite_connection


class StacBackfill:
    def __init__(self, root, endpoint, *, transport=None, allowed_collections=("sentinel-2-l2a",), max_bytes=4 * 1024 * 1024):
        address = urlsplit(endpoint)
        if address.scheme != "https" or not address.hostname or address.username or address.password or address.fragment:
            raise ValueError("Configure an HTTPS STAC search endpoint without credentials")
        self.endpoint = endpoint
        self.origin = (address.scheme, address.netloc)
        self.transport = transport
        self.collections = tuple(allowed_collections)
        self.max_bytes = max_bytes
        self.root = relative_path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "subscriptions.sqlite3"
        with self.connect() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS subscriptions (
                subscription_id TEXT PRIMARY KEY, spec TEXT NOT NULL, cursor TEXT,
                generation INTEGER NOT NULL DEFAULT 0, completed_until TEXT)""")

    def connect(self):
        return sqlite_connection(self.path)

    def create(self, subscription_id, query, collection="sentinel-2-l2a"):
        identifier(subscription_id)
        query = DiscoveryInput.model_validate(query)
        if collection not in self.collections:
            raise ValueError("Collection not allowed")
        spec = {"query": query.model_dump(mode="json"), "collection": collection, "endpoint": self.endpoint}
        encoded = json.dumps(spec, sort_keys=True)
        with self.connect() as connection:
            existing = connection.execute("SELECT spec FROM subscriptions WHERE subscription_id=?", (subscription_id,)).fetchone()
            if existing and existing["spec"] != encoded:
                raise ValueError("Subscription identifier already has a different specification")
            connection.execute("INSERT OR IGNORE INTO subscriptions(subscription_id,spec) VALUES (?,?)", (subscription_id, encoded))
        return spec

    def status(self, subscription_id):
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM subscriptions WHERE subscription_id=?", (subscription_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown subscription")
        return dict(row)

    def _page(self, cursor):
        address = urlsplit(cursor["url"])
        if (address.scheme, address.netloc) != self.origin or address.username or address.password or address.fragment:
            raise ValueError("Cross-origin STAC pagination refused")
        if cursor["method"] not in {"GET", "POST"}:
            raise ValueError("Unsupported STAC pagination method")
        with httpx.Client(transport=self.transport, timeout=30, follow_redirects=False) as client:
            options = {"json": cursor["body"]} if cursor["method"] == "POST" else {}
            with client.stream(cursor["method"], cursor["url"], **options) as response:
                response.raise_for_status()
                content = bytearray()
                for chunk in response.iter_bytes():
                    content.extend(chunk)
                    if len(content) > self.max_bytes:
                        raise ValueError("STAC response exceeds metadata budget")
        page = json.loads(content)
        if not isinstance(page, dict) or page.get("type") != "FeatureCollection" or not isinstance(page.get("features"), list) or len(page["features"]) > 100:
            raise ValueError("Invalid or oversized STAC page")
        return page

    def run(self, subscription_id, consume, *, max_pages=10, until=None, overlap_days=7):
        if not 1 <= max_pages <= 1000 or not 0 <= overlap_days <= 365:
            raise ValueError("Invalid backfill budget")
        state = self.status(subscription_id)
        spec = json.loads(state["spec"])
        if spec["endpoint"] != self.endpoint:
            raise ValueError("Subscription provider endpoint changed")
        query = spec["query"]
        end = datetime.fromisoformat(query["end"])
        start = datetime.fromisoformat(query["start"])
        if until is not None:
            if until.tzinfo is None or until > datetime.now(timezone.utc):
                raise ValueError("Polling watermark must be a past timezone-aware time")
            end = until
            if state["completed_until"]:
                start = max(start, datetime.fromisoformat(state["completed_until"]) - timedelta(days=overlap_days))
        elif state["completed_until"] and state["cursor"] is None:
            return {"pages": 0, "items": 0, "complete": True}
        if end <= start:
            raise ValueError("Polling end must follow start")
        initial = {"url": self.endpoint, "method": "POST", "body": {
            "collections": [spec["collection"]], "bbox": query["bbox"],
            "datetime": f"{start.isoformat()}/{end.isoformat()}", "limit": 100}, "until": end.isoformat()}
        cursor = json.loads(state["cursor"]) if state["cursor"] else initial
        seen = set(cursor.get("visited", []))
        total = 0
        generation = state["generation"]
        for page_number in range(max_pages):
            key = fingerprint({key: value for key, value in cursor.items() if key != "visited"})
            if len(seen) >= 10000:
                raise ValueError("Subscription window page budget reached; split the backfill")
            if key in seen:
                raise ValueError("STAC pagination loop detected")
            seen.add(key)
            page = self._page(cursor)
            for item in page["features"]:
                if item.get("collection") != spec["collection"] or not item.get("id"):
                    raise ValueError("Unexpected STAC item identity")
                cloud = item.get("properties", {}).get("eo:cloud_cover")
                if type(cloud) in {int, float} and 0 <= cloud <= query["max_cloud"]:
                    consume(item)
                    total += 1
            links = [link for link in page.get("links", []) if link.get("rel") == "next"]
            if len(links) > 1:
                raise ValueError("Ambiguous STAC pagination")
            following = None
            if links:
                link = links[0]
                body = link.get("body", {})
                if not isinstance(body, dict):
                    raise ValueError("Invalid pagination body")
                if link.get("merge"):
                    body = {**cursor["body"], **body}
                following = {"url": urljoin(cursor["url"], link["href"]),
                             "method": link.get("method", "GET").upper(), "body": body, "until": cursor["until"], "visited": sorted(seen)}
            with self.connect() as connection:
                result = connection.execute("""UPDATE subscriptions SET cursor=?,generation=generation+1,
                    completed_until=CASE WHEN ? IS NULL THEN ? ELSE completed_until END
                    WHERE subscription_id=? AND generation=?""",
                    (json.dumps(following) if following else None, json.dumps(following) if following else None,
                     cursor["until"], subscription_id, generation))
                if result.rowcount != 1:
                    raise RuntimeError("Another backfill advanced this checkpoint; consumer must be idempotent")
            generation += 1
            if following is None:
                return {"pages": page_number + 1, "items": total, "complete": True}
            cursor = following
        return {"pages": max_pages, "items": total, "complete": False}