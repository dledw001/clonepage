import os
import asyncio
import sqlite3
from contextlib import asynccontextmanager, contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from urllib.parse import unquote, urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Response, Query
from pydantic import BaseModel, Field, HttpUrl

from metadata import fetch_title
from nas_temps import NasTempsGateway, router as infrastructure_router
from wud import WudGateway, router as containers_router
from hacker_news import HackerNewsGateway, initialize_hacker_news, router as hacker_news_router
from availability import AvailabilityGateway, initialize_availability, router as availability_router
from feeds import initialize_feeds, router as feeds_router
from saved_copies import COPY_COLUMNS, initialize_saved_copies, remove_article_copies, router as saved_copies_router

from shortcuts import initialize_shortcuts, router as shortcuts_router
from dsm import DSMSessions, router as dsm_router
from dsm_services import initialize_services
from document_uploads import UPLOAD_COLUMNS, initialize_uploads, router as uploads_router
from pdf_progress import PROGRESS_COLUMNS, PROGRESS_NAMES, initialize_pdf_progress, progress_for, router as progress_router

from article_progress import HTML_PROGRESS_COLUMNS, HTML_PROGRESS_NAMES, initialize_article_progress, progress_for as html_progress_for, router as article_progress_router
from home import initialize_home, router as home_router
from weather import WeatherGateway, router as weather_router
from economy import EconomyGateway, initialize_economy, router as economy_router
from radarr import RadarrGateway, initialize_radarr, router as radarr_router

import re

DB_PATH = Path(
    os.getenv("READING_DB_PATH", Path(__file__).parent / "data" / "reading.sqlite3")
)

ARTICLE_COLUMNS = (
    "id, title, url, is_read, saved_at, archived_at, "
    "index_status, indexed_at, index_error, index_attempts, index_retry_at, hn_story_id, bookmark_only, " + COPY_COLUMNS + ", " + UPLOAD_COLUMNS + ", " + PROGRESS_COLUMNS + ", " + HTML_PROGRESS_COLUMNS
)


@contextmanager
def database():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def is_generic_pdf_title(title: str, url: str) -> bool:
    parsed = urlsplit(url)

    if not parsed.path.lower().endswith(".pdf"):
        return False

    filename = unquote(parsed.path.rsplit("/", 1)[-1])
    stem = filename[:-4]
    hostname = parsed.hostname or ""

    candidates = {
        hostname.casefold(),
        filename.casefold(),
        stem.casefold(),
        stem.replace("_", " ").casefold(),
    }

    return title.strip().casefold() in candidates


def initialize_search():
    with database() as db:
        db.execute("PRAGMA journal_mode=WAL")

        columns = {row["name"] for row in db.execute("PRAGMA table_info(articles)")}

        migrations = {
            "content": "TEXT",
            "bookmark_only": "INTEGER NOT NULL DEFAULT 0",
            "index_status": "TEXT NOT NULL DEFAULT 'pending'",
            "index_error": "TEXT",
            "indexed_at": "TEXT",
            "title_source": "TEXT NOT NULL DEFAULT 'manual'",
            "index_attempts": "INTEGER NOT NULL DEFAULT 0",
            "index_retry_at": "TEXT",
        }

        had_title_source = "title_source" in columns

        for name, definition in migrations.items():
            if name not in columns:
                db.execute(f"ALTER TABLE articles ADD COLUMN {name} {definition}")

        if not had_title_source:
            # language=SQL
            select_titles_sql = """
            SELECT id, title, url FROM articles
            """
            rows = db.execute(select_titles_sql).fetchall()

            for row in rows:
                if is_generic_pdf_title(row["title"], row["url"]):
                    # language=SQL
                    update_title_source_sql = """
                    UPDATE articles
                    SET title_source = 'auto'
                    WHERE id = ?
                    """
                    db.execute(
                        update_title_source_sql,
                        (row["id"],),
                    )

        # The FTS table indexes text without storing
        # another full copy of the articles.
        # language=SQL
        find_fts_table_sql = """
        SELECT 1 FROM sqlite_master
        WHERE type = 'table' AND name = 'article_fts'
        """
        exists = db.execute(find_fts_table_sql).fetchone()

        # language=SQL
        create_fts_table_sql = """
        CREATE VIRTUAL TABLE IF NOT EXISTS article_fts
        USING fts5(
            title,
            url,
            content,
            content='articles',
            content_rowid='rowid'
        )
        """
        db.execute(create_fts_table_sql)

        # language=SQL
        create_fts_triggers_sql = """
        CREATE TRIGGER IF NOT EXISTS articles_fts_insert
        AFTER INSERT ON articles BEGIN
            INSERT INTO article_fts(rowid, title, url, content)
            VALUES(new.rowid, new.title, new.url, new.content);
        END;

        CREATE TRIGGER IF NOT EXISTS articles_fts_delete
        AFTER DELETE ON articles BEGIN
            INSERT INTO article_fts(
                article_fts, rowid, title, url, content
            )
            VALUES(
                'delete', old.rowid,
                old.title, old.url, old.content
            );
        END;

        CREATE TRIGGER IF NOT EXISTS articles_fts_update
        AFTER UPDATE OF title, url, content ON articles BEGIN
            INSERT INTO article_fts(
                article_fts, rowid, title, url, content
            )
            VALUES(
                'delete', old.rowid,
                old.title, old.url, old.content
            );

            INSERT INTO article_fts(rowid, title, url, content)
            VALUES(
                new.rowid, new.title, new.url, new.content
            );
        END;
        """
        db.executescript(create_fts_triggers_sql)

        if not exists:
            # language=SQL
            rebuild_fts_sql = """
            INSERT INTO article_fts(article_fts)
            VALUES('rebuild')
            """
            db.execute(rebuild_fts_sql)


@asynccontextmanager
async def lifespan(app: FastAPI):
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    with database() as db:
        # language=SQL
        create_articles_table_sql = """
        CREATE TABLE IF NOT EXISTS articles (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            url TEXT NOT NULL UNIQUE,
            is_read INTEGER NOT NULL DEFAULT 0,
            saved_at TEXT NOT NULL,
            archived_at TEXT DEFAULT NULL
        )
        """
        db.execute(create_articles_table_sql)

        # Migrate existing databases without deleting articles.
        columns = {row["name"] for row in db.execute("PRAGMA table_info(articles)")}

        if "archived_at" not in columns:
            # language=SQL
            add_archived_at_sql = """
            ALTER TABLE articles
                ADD COLUMN archived_at TEXT DEFAULT NULL
            """
            db.execute(add_archived_at_sql)

    initialize_search()
    initialize_feeds()
    initialize_saved_copies()
    initialize_uploads()
    initialize_pdf_progress()
    initialize_hacker_news()
    initialize_article_progress()
    initialize_shortcuts()
    initialize_services()
    initialize_availability()
    initialize_home()
    initialize_economy()
    initialize_radarr()
    app.state.dsm_sessions = DSMSessions()

    nas_url = os.getenv("NAS_TEMPS_URL", "http://10.0.0.149:8888").rstrip("/") + "/"
    async with httpx.AsyncClient(
        base_url=nas_url,
        timeout=httpx.Timeout(5.0, connect=2.0),
        follow_redirects=False,
        trust_env=False,
    ) as client, httpx.AsyncClient(
        timeout=httpx.Timeout(5.0, connect=2.0),
        follow_redirects=False,
        trust_env=False,
    ) as wud_client, httpx.AsyncClient(
        timeout=httpx.Timeout(4.0, connect=2.0),
        limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
        follow_redirects=False, trust_env=False, verify=True,
    ) as availability_client, httpx.AsyncClient(
        timeout=httpx.Timeout(8.0, connect=3.0), follow_redirects=False, trust_env=False,
        headers={"User-Agent": "Clonepage/0.4 (personal HN reader)"},
    ) as hn_client, httpx.AsyncClient(
        timeout=httpx.Timeout(10.0, connect=3.0), follow_redirects=False, trust_env=False,
        headers={"User-Agent": "Clonepage/0.4 (personal weather dashboard)", "Accept": "application/json"},
    ) as weather_client, httpx.AsyncClient(
        timeout=httpx.Timeout(20.0, connect=5.0), follow_redirects=False, trust_env=False,
        headers={"User-Agent": "Mozilla/5.0 (compatible; Clonepage/1.0; personal dashboard)"},
    ) as economy_client, httpx.AsyncClient(
        timeout=httpx.Timeout(20.0, connect=4.0), follow_redirects=False, trust_env=False,
    ) as radarr_client:
        app.state.radarr = RadarrGateway(radarr_client, os.getenv("RADARR_URL", ""), os.getenv("RADARR_API_KEY", ""))
        app.state.economy = EconomyGateway(economy_client)
        economy_poll = asyncio.create_task(app.state.economy.run())
        app.state.weather = WeatherGateway(weather_client)
        app.state.hacker_news = HackerNewsGateway(hn_client)
        app.state.nas_temps = NasTempsGateway(client)
        app.state.wud = WudGateway(wud_client, os.getenv("WUD_URL", "http://10.0.0.149:3000"),
                                   os.getenv("WUD_API_TOKEN", ""), os.getenv("WUD_PUBLIC_URL", ""))
        config = app.state.dsm_sessions.config
        app.state.availability = AvailabilityGateway(availability_client, config.domain, config.proxy_ip)
        availability_poll = asyncio.create_task(app.state.availability.run())
        async def reap_dsm_sessions():
            while True:
                await asyncio.sleep(15)
                await app.state.dsm_sessions.cleanup()

        reaper = asyncio.create_task(reap_dsm_sessions())
        try:
            yield
        finally:
            economy_poll.cancel()
            with suppress(asyncio.CancelledError):
                await economy_poll
            await app.state.economy.close()
            availability_poll.cancel()
            with suppress(asyncio.CancelledError):
                await availability_poll
            reaper.cancel()
            with suppress(asyncio.CancelledError):
                await reaper
            await app.state.dsm_sessions.shutdown()


app = FastAPI(
    title="Clonepage API",
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
)
app.include_router(infrastructure_router)
app.include_router(containers_router)
app.include_router(hacker_news_router)
app.include_router(feeds_router)
app.include_router(saved_copies_router)
app.include_router(uploads_router)
app.include_router(progress_router)
app.include_router(article_progress_router)
app.include_router(home_router)
app.include_router(weather_router)
app.include_router(economy_router)
app.include_router(radarr_router)
app.include_router(availability_router)
app.include_router(shortcuts_router)
app.include_router(dsm_router)


@app.middleware("http")
async def protect_dsm_responses(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith(("/api/dsm/", "/api/radarr/")):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


class ArticleCreate(BaseModel):
    url: HttpUrl
    title: str = Field(default="", max_length=200)


class ArticleUpdate(BaseModel):
    bookmark_only: bool | None = None
    is_read: bool | None = None
    archived: bool | None = None
    title: str | None = Field(default=None, max_length=200)


def serialize(row):
    article = dict(row)
    article["hn_discussion_url"] = f"https://news.ycombinator.com/item?id={article['hn_story_id']}" if article.get("hn_story_id") else None
    article["reading_progress"] = progress_for(article)
    article["html_reading_progress"] = html_progress_for(article)
    for name in (*PROGRESS_NAMES, *HTML_PROGRESS_NAMES):
        article.pop(name, None)
    article["bookmark_only"] = bool(article.get("bookmark_only"))
    article["is_read"] = bool(article["is_read"])
    article["copy_available"] = bool(article.get("copy_saved_at"))
    article["copy_is_legacy"] = bool(article.get("copy_is_legacy"))
    return article


@app.get("/api/reading")
def list_articles():
    with database() as db:
        # language=SQL
        list_articles_sql = f"""
        SELECT {ARTICLE_COLUMNS} FROM articles
        ORDER BY saved_at DESC
        """
        rows = db.execute(list_articles_sql).fetchall()
        return [serialize(row) for row in rows]


@app.post("/api/reading", status_code=201)
def create_article(article: ArticleCreate):
    return save_article(article)


def save_article(article: ArticleCreate, return_existing=False):
    url = str(article.url)
    provided_title = article.title.strip()
    title = (
        provided_title
        or (None if urlsplit(url).path.lower().endswith(".pdf") else fetch_title(url))
        or urlsplit(url).hostname
        or url
    )
    title_source = (
        "auto"
        if not provided_title or is_generic_pdf_title(provided_title, url)
        else "manual"
    )
    article_id = str(uuid4())
    saved_at = datetime.now(timezone.utc).isoformat()

    with database() as db:
        try:
            # language=SQL
            insert_article_sql = """
            INSERT INTO articles
                (id, title, url, is_read, saved_at, title_source)
            VALUES (?, ?, ?, 0, ?, ?)
            """
            db.execute(
                insert_article_sql,
                (article_id, title, url, saved_at, title_source),
            )
        except sqlite3.IntegrityError:
            if return_existing:
                existing = db.execute(f"SELECT {ARTICLE_COLUMNS} FROM articles WHERE url=?", (url,)).fetchone()
                if existing is not None:
                    return serialize(existing)
            raise HTTPException(status_code=409, detail="Article already saved")

        row = db.execute(
            f"SELECT {ARTICLE_COLUMNS} FROM articles WHERE id = ?", (article_id,)
        ).fetchone()

        return serialize(row)


@app.patch("/api/reading/{article_id}")
def update_article(article_id: str, update: ArticleUpdate):
    changes = update.model_dump(exclude_unset=True)

    if not changes:
        raise HTTPException(400, "No changes provided")

    assignments = []
    values = []

    if "is_read" in changes:
        if update.is_read is None:
            raise HTTPException(422, "is_read cannot be null")

        assignments.append("is_read = ?")
        values.append(int(update.is_read))

    if "archived" in changes:
        if update.archived is None:
            raise HTTPException(422, "archived cannot be null")

        archived_at = (
            datetime.now(timezone.utc).isoformat() if update.archived else None
        )

        assignments.append("archived_at = ?")
        values.append(archived_at)

    if "title" in changes:
        if not update.title or not update.title.strip():
            raise HTTPException(422, "Title cannot be empty")

        assignments.append("title = ?")
        values.append(update.title.strip())
        assignments.append("title_source = 'manual'")

    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT bookmark_only,source_kind FROM articles WHERE id=?", (article_id,)).fetchone()
        if current is None:
            raise HTTPException(404, "Article not found")
        if "bookmark_only" in changes:
            if update.bookmark_only is None:
                raise HTTPException(422, "bookmark_only cannot be null")
            if current["source_kind"] == "upload":
                raise HTTPException(409, "Uploaded PDFs cannot be kept as website bookmarks.")
            if bool(current["bookmark_only"]) != update.bookmark_only:
                # Invalidate both job tokens so an in-flight worker cannot publish
                # over this choice. Retain any existing snapshot and search text.
                assignments.extend([
                    "bookmark_only=?", "index_status=?", "copy_status=?",
                    "index_error=NULL", "copy_error=NULL", "index_retry_at=NULL", "copy_retry_at=NULL",
                    "index_attempts=0", "copy_attempts=0", "article_job=NULL", "copy_job=NULL",
                ])
                status = "skipped" if update.bookmark_only else "pending"
                values.extend([int(update.bookmark_only), status, status])
        if not assignments:
            return serialize(db.execute(f"SELECT {ARTICLE_COLUMNS} FROM articles WHERE id=?", (article_id,)).fetchone())
        values.append(article_id)
        # language=SQL
        update_article_sql = f"""
        UPDATE articles
        SET {', '.join(assignments)}
        WHERE id = ?
        """
        db.execute(
            update_article_sql,
            values,
        )

        row = db.execute(
            f"SELECT {ARTICLE_COLUMNS} FROM articles WHERE id = ?", (article_id,)
        ).fetchone()

        if row is None:
            raise HTTPException(404, "Article not found")

        return serialize(row)


@app.post("/api/reading/{article_id}/retry")
def retry_article(article_id: str):
    with database() as db:
        # language=SQL
        retry_article_sql = """
        UPDATE articles
        SET index_status = 'pending',
            index_error = NULL,
            index_attempts = 0,
            index_retry_at = NULL
        WHERE id = ? AND index_status = 'failed' AND bookmark_only=0
        """
        result = db.execute(retry_article_sql, (article_id,))
        row = db.execute(
            f"SELECT {ARTICLE_COLUMNS} FROM articles WHERE id = ?", (article_id,)
        ).fetchone()

        if row is None:
            raise HTTPException(404, "Article not found")
        if row["bookmark_only"]:
            raise HTTPException(409, "Enable saved copy before retrying a bookmark.")
        if result.rowcount == 0:
            raise HTTPException(409, "Article is not waiting for a retry")

        return serialize(row)


@app.delete("/api/reading/{article_id}", status_code=204)
def delete_article(article_id: str):
    with database() as db:
        result = db.execute("DELETE FROM articles WHERE id = ?", (article_id,))

        if result.rowcount == 0:
            raise HTTPException(404, "Article not found")

    remove_article_copies(article_id)
    return Response(status_code=204)


@app.get("/api/reading/search")
def search_articles(
    q: str = Query(..., min_length=1, max_length=160),
    archived: bool | None = None,
    limit: int = Query(50, ge=1, le=100),
):
    # Convert user input into safe FTS5 search terms.
    # Every term must match, regardless of word order.
    terms = re.findall(r"[^\W_]+", q.lower())[:10]

    if not terms:
        return []

    # Quoted prefix terms avoid exposing FTS5 operators
    # directly to the client.
    match_query = " AND ".join(f'"{term}"*' for term in terms)

    archived_filter = None if archived is None else int(archived)

    columns = ", ".join(f"a.{column.strip()}" for column in ARTICLE_COLUMNS.split(","))

    with database() as db:
        # language=SQL
        search_articles_sql = f"""
        SELECT
            {columns},
            snippet(
                article_fts,
                2,
                '',
                '',
                ' … ',
                24
            ) AS snippet
        FROM article_fts
        JOIN articles a
            ON a.rowid = article_fts.rowid
        WHERE article_fts MATCH ?
          AND (
              ? IS NULL
              OR (a.archived_at IS NOT NULL) = ?
          )
        ORDER BY bm25(article_fts, 8.0, 3.0, 1.0)
        LIMIT ?
        """
        rows = db.execute(
            search_articles_sql,
            (
                match_query,
                archived_filter,
                archived_filter,
                limit,
            ),
        ).fetchall()

        return [serialize(row) for row in rows]
