"""Submit reviewed magnet releases through Radarr; never call a torrent client."""
import asyncio
import base64
import hashlib
import ipaddress
import json
import os
import re
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

router = APIRouter(prefix="/api/radarr", tags=["Manual Radarr submissions"])
MAX_RESPONSE = 16 * 1024 * 1024


def database():
    from main import database as connect
    return connect()


def initialize_radarr():
    # Magnets, tracker passkeys, and API keys are never persisted.
    # language=SQL
    schema = """
    CREATE TABLE IF NOT EXISTS radarr_submissions (
        id TEXT PRIMARY KEY, info_hash TEXT NOT NULL, fingerprint TEXT NOT NULL,
        movie_id INTEGER NOT NULL, title TEXT NOT NULL, created_at TEXT NOT NULL,
        state TEXT NOT NULL, message TEXT NOT NULL, reasons TEXT NOT NULL DEFAULT '[]'
    );
    CREATE INDEX IF NOT EXISTS radarr_submissions_hash ON radarr_submissions(info_hash);
    """
    with database() as db:
        db.executescript(schema)


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    magnet: str = Field(min_length=10, max_length=16384)
    title: str = Field(default="", max_length=250)
    movie_id: StrictInt | None = Field(default=None, ge=1)
    indexer_id: StrictInt = Field(default=0, ge=0)
    size_bytes: StrictInt | None = Field(default=None, gt=0, le=10**15)

    @field_validator("title")
    @classmethod
    def single_line(cls, value):
        if any(ord(char) < 32 for char in value):
            raise ValueError("Use a single-line release name.")
        return value


class Submission(Draft):
    request_id: UUID


def magnet_details(value):
    if any(ord(char) < 32 for char in value):
        raise HTTPException(422, "Paste a magnet link on a single line.")
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise HTTPException(422, "Paste a valid BitTorrent magnet link.") from None
    if parsed.scheme.lower() != "magnet" or parsed.netloc or parsed.path or parsed.fragment:
        raise HTTPException(422, "Paste a valid BitTorrent magnet link.")
    try:
        params = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=150)
    except ValueError:
        raise HTTPException(422, "The magnet contains too many parameters.") from None
    hashes = set()
    for key, item in params:
        if key == "xt" and item.lower().startswith("urn:btih:"):
            raw = item[9:]
            if re.fullmatch(r"[a-fA-F0-9]{40}", raw):
                hashes.add(raw.lower())
            elif re.fullmatch(r"[a-zA-Z2-7]{32}", raw):
                hashes.add(base64.b32decode(raw.upper()).hex())
            else:
                raise HTTPException(422, "The magnet has an invalid BitTorrent infohash.")
    if len(hashes) != 1:
        raise HTTPException(422, "Use a magnet with one BitTorrent v1 infohash (v1 or hybrid).")
    info_hash = hashes.pop()
    rest = [(key, item) for key, item in params if key != "xt" or not item.lower().startswith("urn:btih:")]
    # Radarr's MonoTorrent parser requires the xt URN's colons to remain literal.
    normalized = "magnet:?xt=urn:btih:" + info_hash
    if rest:
        normalized += "&" + urlencode(rest)
    display = next((item for key, item in params if key == "dn"), "")
    exact_size = next((int(item) for key, item in params if key == "xl" and re.fullmatch(r"[0-9]{1,16}", item) and 0 < int(item) <= 10**15), None)
    return info_hash, normalized, display, exact_size


def protect(request, mutate=False):
    configured = os.getenv("CLONEPAGE_ORIGIN", "https://clonepage.dledwith.com").rstrip("/")
    host = request.headers.get("host", "").lower()
    expected = configured if host == urlsplit(configured).netloc.lower() else None
    # Permit local development only for a loopback connection AND a loopback Host.
    if expected is None and request.client:
        try:
            loopback = ipaddress.ip_address(request.client.host).is_loopback
        except ValueError:
            loopback = False
        if loopback and urlsplit("http://" + host).hostname in ("localhost", "127.0.0.1", "::1"):
            expected = request.url.scheme + "://" + host
    origin = request.headers.get("origin")
    if expected is None or (origin and origin != expected) or request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Use this tool from Clonepage.")
    if mutate and (origin != expected or request.headers.get("content-type", "").split(";")[0].strip() != "application/json"):
        raise HTTPException(403, "Submissions require a protected request from Clonepage.")


def saved_result(row):
    return {"id": row["id"], "info_hash": row["info_hash"], "movie_id": row["movie_id"],
            "title": row["title"], "state": row["state"], "message": row["message"],
            "reasons": json.loads(row["reasons"])}


class RadarrGateway:
    def __init__(self, client, url="", api_key=""):
        self.client, self.url, self.api_key = client, url.rstrip("/"), api_key
        try:
            parsed = urlsplit(self.url)
        except ValueError:
            parsed = urlsplit("")
        self.configured = bool(api_key and parsed.scheme in ("http", "https") and parsed.hostname
                               and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment)
        self.lock = asyncio.Lock()

    def clean(self, value):
        text = str(value).replace(self.api_key, "[redacted]") if self.api_key else str(value)
        return re.sub(r"(?:magnet:\?[^\s]+|https?://[^\s]+)", "[link]", text)[:500]

    async def call(self, method, path, **kwargs):
        if not self.configured:
            raise HTTPException(503, "Radarr is not connected yet.")
        try:
            async with self.client.stream(method, self.url + "/api/v3/" + path,
                                          headers={"X-Api-Key": self.api_key, "Accept": "application/json"}, **kwargs) as response:
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > MAX_RESPONSE:
                        raise HTTPException(502, "Radarr returned too much data.")
                if response.status_code in (401, 403):
                    raise HTTPException(502, "Radarr did not accept its configured API key.")
                if response.status_code != 200:
                    if response.status_code == 400:
                        try:
                            errors = json.loads(content)
                            messages = [self.clean(item.get("errorMessage", "Invalid release.")) for item in errors if isinstance(item, dict)] if isinstance(errors, list) else []
                        except (ValueError, TypeError):
                            messages = []
                        raise HTTPException(422, " ".join(messages[:5]) or "Radarr rejected the release details.")
                    raise HTTPException(502, "Radarr could not complete the request.")
                data = json.loads(content)
                expected = dict if path in ("system/status", "parse") or re.fullmatch(r"movie/[0-9]+", path) else list
                if not isinstance(data, expected) or isinstance(data, list) and any(not isinstance(item, dict) for item in data):
                    raise HTTPException(502, "Radarr returned an unexpected response.")
                return data
        except httpx.TimeoutException:
            raise HTTPException(504, "Radarr did not respond in time.") from None
        except (httpx.HTTPError, ValueError):
            raise HTTPException(502, "Could not reach Radarr or read its response.") from None

    async def catalog(self):
        if not self.configured:
            return {"configured": False, "movies": [], "indexers": [], "url": None, "version": None}
        status, movies, indexers, profiles = await asyncio.gather(
            self.call("GET", "system/status"), self.call("GET", "movie"),
            self.call("GET", "indexer"), self.call("GET", "qualityprofile"))
        names = {item["id"]: item["name"] for item in profiles}
        return {"configured": True, "url": self.url, "version": status.get("version"),
                "movies": sorted([{"id": item["id"], "title": item["title"], "year": item["year"],
                                   "profile": names.get(item.get("qualityProfileId"), "Existing profile"),
                                   "monitored": item.get("monitored", False)} for item in movies], key=lambda item: item["title"].casefold()),
                "indexers": [{"id": item["id"], "name": item["name"],
                              "seed_ratio": next((field.get("value") for field in item.get("fields", []) if field["name"] == "seedCriteria.seedRatio"), None),
                              "seed_time": next((field.get("value") for field in item.get("fields", []) if field["name"] == "seedCriteria.seedTime"), None)}
                             for item in indexers if item.get("protocol") == "torrent"]}

    async def preview(self, draft):
        info_hash, magnet, display, exact_size = magnet_details(draft.magnet)
        title = draft.title or display
        if not title or len(title) > 250 or any(ord(char) < 32 for char in title):
            raise HTTPException(422, "Enter the full release name, including its year and quality.")
        parsed = await self.call("GET", "parse", params={"title": title})
        details = parsed.get("parsedMovieInfo")
        if not details:
            raise HTTPException(422, "Radarr could not parse that release name. Include the movie title, year, and release quality.")
        movie = await self.call("GET", "movie/" + str(draft.movie_id)) if draft.movie_id else parsed.get("movie")
        if not movie or not movie.get("id"):
            raise HTTPException(422, "Choose a movie already added to Radarr, or add it in Radarr first.")
        indexer = None
        if draft.indexer_id:
            choices = await self.call("GET", "indexer")
            indexer = next((item for item in choices if item["id"] == draft.indexer_id and item.get("protocol") == "torrent"), None)
            if not indexer:
                raise HTTPException(422, "Choose a currently configured torrent indexer.")
        size = draft.size_bytes or exact_size
        warnings = []
        if not size:
            warnings.append("No file size was supplied. Radarr will skip its size checks; enter the size from the release page if available.")
        if not indexer:
            warnings.append("No source indexer selected. Seeding uses your download-client defaults; automatic removal needs a supported seeding goal and a stopped torrent.")
        if not movie.get("monitored"):
            warnings.append("This movie is unmonitored. Radarr may reject the release; its monitoring setting will be preserved.")
        profiles = await self.call("GET", "qualityprofile")
        profile = next((item["name"] for item in profiles if item["id"] == movie.get("qualityProfileId")), "Existing profile")
        return {"title": title, "info_hash": info_hash, "movie_id": movie["id"], "movie_title": movie["title"],
                "year": movie["year"], "profile": profile, "quality": details.get("quality", {}).get("quality", {}).get("name", "Unknown"),
                "indexer": indexer["name"] if indexer else None, "indexer_id": draft.indexer_id,
                "size_bytes": size, "warnings": warnings, "url": self.url}, magnet, movie

    async def history(self, movie_id, info_hash):
        items = await self.call("GET", "history/movie", params={"movieId": movie_id})
        return [item for item in items if str(item.get("downloadId", "")).lower() == info_hash]

    def finish(self, request_id, state, message, reasons=()):
        with database() as db:
            db.execute("UPDATE radarr_submissions SET state=?,message=?,reasons=? WHERE id=?",
                       (state, message, json.dumps(list(reasons)), request_id))
            return saved_result(db.execute("SELECT * FROM radarr_submissions WHERE id=?", (request_id,)).fetchone())

    async def check(self, request_id):
        with database() as db:
            row = db.execute("SELECT * FROM radarr_submissions WHERE id=?", (request_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "This submission was not found.")
        if row["state"] in ("sending", "unconfirmed", "grabbed"):
            try:
                events = await self.history(row["movie_id"], row["info_hash"])
            except HTTPException:
                # Keep the stored outcome, but let the caller see that refresh failed.
                raise
            if any(item.get("eventType") == "downloadFolderImported" for item in events):
                return self.finish(request_id, "imported", "Imported by Radarr. Torrent removal follows your existing seeding and cleanup settings.")
            if any(item.get("eventType") == "grabbed" for item in events):
                return self.finish(request_id, "grabbed", "Radarr started this download. It will handle import and cleanup using its existing settings.")
        return saved_result(row)

    async def submit(self, draft):
        review, magnet, movie = await self.preview(draft)
        request_id = str(draft.request_id)
        # The stored digest allows safe replay without saving a magnet or tracker passkey.
        fingerprint = hashlib.sha256(json.dumps({"magnet": magnet, "title": review["title"], "movie": review["movie_id"],
                                                "indexer": draft.indexer_id, "size": review["size_bytes"]}, sort_keys=True).encode()).hexdigest()
        async with self.lock:
            with database() as db:
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute("SELECT * FROM radarr_submissions WHERE id=?", (request_id,)).fetchone()
                if existing:
                    if existing["fingerprint"] != fingerprint:
                        raise HTTPException(409, "This request ID already belongs to different release details.")
                    return saved_result(existing)
                active = db.execute("SELECT * FROM radarr_submissions WHERE info_hash=? AND state IN ('sending','unconfirmed','grabbed','imported') ORDER BY created_at DESC LIMIT 1", (review["info_hash"],)).fetchone()
                if active:
                    return saved_result(active)
                db.execute("INSERT INTO radarr_submissions(id,info_hash,fingerprint,movie_id,title,created_at,state,message) VALUES (?,?,?,?,?,?,?,?)",
                           (request_id, review["info_hash"], fingerprint, movie["id"], review["title"], datetime.now(timezone.utc).isoformat(), "sending", "Waiting for Radarr to confirm the grab."))
            try:
                prior = await self.history(movie["id"], review["info_hash"])
                if any(item.get("eventType") == "grabbed" for item in prior):
                    return self.finish(request_id, "grabbed", "Radarr already grabbed this torrent. It was not submitted twice.")
                payload = {"title": review["title"], "downloadUrl": magnet, "magnetUrl": magnet, "infoHash": review["info_hash"],
                           "protocol": "torrent", "publishDate": datetime.now(timezone.utc).isoformat(), "size": review["size_bytes"] or 0,
                           "tmdbId": movie["tmdbId"], "movieId": movie["id"], "indexerId": draft.indexer_id}
                if review["indexer"]:
                    payload["indexer"] = review["indexer"]
                result = await self.call("POST", "release/push", json=payload)
                decisions = result if isinstance(result, list) else []
                reasons = [self.clean(reason) for item in decisions for reason in item.get("rejections", []) if isinstance(reason, str)][:8]
                if not decisions or any(item.get("rejected") or item.get("temporarilyRejected") for item in decisions) or not any(item.get("approved") for item in decisions):
                    return self.finish(request_id, "rejected", "Radarr did not grab this release.", reasons or ["Radarr did not approve the release."])
            except HTTPException as exc:
                if exc.status_code == 422:
                    return self.finish(request_id, "rejected", "Radarr rejected the submission.", [self.clean(exc.detail)])
                return self.finish(request_id, "unconfirmed", "The result is unconfirmed. Check its status or Radarr history before trying again; this form will not automatically resubmit it.")
            try:
                for attempt in range(4):
                    events = await self.history(movie["id"], review["info_hash"])
                    if any(item.get("eventType") == "grabbed" for item in events):
                        return self.finish(request_id, "grabbed", "Radarr started this download. Import and cleanup remain managed by Radarr.")
                    if attempt < 3:
                        await asyncio.sleep(.5)
            except HTTPException:
                pass
            return self.finish(request_id, "unconfirmed", "Radarr evaluated the release, but a grab has not been confirmed. Check status or open Radarr before trying again.")


def gateway(request):
    return request.app.state.radarr


@router.get("/catalog")
async def catalog(request: Request, response: Response):
    protect(request)
    response.headers["Cache-Control"] = "no-store"
    return await gateway(request).catalog()


@router.post("/preview")
async def preview(draft: Draft, request: Request, response: Response):
    protect(request, True)
    response.headers["Cache-Control"] = "no-store"
    review, _, _ = await gateway(request).preview(draft)
    return review


@router.post("/submissions")
async def submit(draft: Submission, request: Request, response: Response):
    protect(request, True)
    response.headers["Cache-Control"] = "no-store"
    return await gateway(request).submit(draft)


@router.get("/submissions/{request_id}")
async def check(request_id: UUID, request: Request, response: Response):
    protect(request)
    response.headers["Cache-Control"] = "no-store"
    return await gateway(request).check(str(request_id))
