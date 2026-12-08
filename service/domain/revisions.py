"""Incremental, single-notice source revisions that never mint a new feed release.

Cooperative editors send one notice revision at a time.  A revision patches the
working copy of a published feed row while leaving the staged base feed, the
publication history and every already saved plan untouched.  An edition that is
not carried by a content-changing revision stays readable in the library but is
flagged as superseded, so later planning can account for the business
consequence instead of silently dropping or rewriting it.
"""
import json
import sqlite3

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import feeds

MAX_STOPS = 8
MAX_STOP_TEXT = 120


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS notice_revisions (
            feed TEXT NOT NULL, notice TEXT NOT NULL, revision TEXT NOT NULL,
            sequence INTEGER NOT NULL, recorded_at INTEGER NOT NULL,
            deadline INTEGER NOT NULL, reroute_stops TEXT NOT NULL,
            editions TEXT NOT NULL, digest TEXT NOT NULL,
            PRIMARY KEY(feed, notice, revision),
            UNIQUE(feed, notice, sequence)
        )
    """)


def revision_editions(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 5:
        raise ValueError("Revision must carry 1–5 written language editions")
    editions = {}
    for entry in value:
        feeds.fields(entry, ("language", "words", "cleared", "reference"))
        language = feeds.token(entry["language"], "language").lower()
        if language in editions:
            raise ValueError("Duplicate language after case normalization")
        editions[language] = {"words": feeds.number(entry["words"], "words", 5, 700),
                              "cleared": feeds.boolean(entry["cleared"], "cleared"),
                              "reference": feeds.token(entry["reference"], "reference")}
    return editions


def stops(value):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_STOPS:
        raise ValueError(f"reroute_stops must list 1–{MAX_STOPS} stop descriptions")
    normalized = []
    for entry in value:
        if not isinstance(entry, str) or not 1 <= len(entry) <= MAX_STOP_TEXT or not entry.strip():
            raise ValueError(f"Each reroute stop requires 1–{MAX_STOP_TEXT} characters")
        normalized.append(entry.strip())
    if len(set(normalized)) != len(normalized):
        raise ValueError("reroute_stops cannot repeat a stop")
    return normalized


def parse(data):
    feeds.fields(data, ("feed", "notice", "revision", "recorded_at", "deadline", "editions"),
                 ("reroute_stops",))
    label = feeds.token(data["feed"], "feed")
    notice = feeds.token(data["notice"], "notice")
    revision = feeds.token(data["revision"], "revision")
    recorded = feeds.timestamp(data["recorded_at"], "recorded_at")
    deadline = feeds.timestamp(data["deadline"], "deadline")
    editions = revision_editions(data["editions"])
    reroute = stops(data["reroute_stops"]) if "reroute_stops" in data else []
    return label, notice, revision, recorded, deadline, reroute, editions


def submit(db, data):
    label, notice, revision, recorded, deadline, reroute, editions = parse(data)
    digest = payload_hash(data)
    if not db.execute("SELECT 1 FROM source_feeds WHERE label=?", (label,)).fetchone():
        raise ServiceError(404, "feed_unknown", "Import this feed before sending revisions")
    if not db.execute("SELECT 1 FROM feed_rows WHERE label=? AND identity=?",
                      (label, notice)).fetchone():
        raise ServiceError(404, "notice_unknown", "Revision target is not part of the staged feed")
    existing = db.execute(
        "SELECT * FROM notice_revisions WHERE feed=? AND notice=? AND revision=?",
        (label, notice, revision),
    ).fetchone()
    if existing:
        if existing["digest"] != digest:
            raise ServiceError(409, "revision_conflict",
                               "Revision identifier already names different content")
        return present(db, label, notice, existing)
    last = db.execute(
        "SELECT sequence, recorded_at FROM notice_revisions WHERE feed=? AND notice=? "
        "ORDER BY sequence DESC LIMIT 1", (label, notice),
    ).fetchone()
    sequence = (last["sequence"] + 1) if last else 1
    if last and last["recorded_at"] > recorded:
        raise ServiceError(409, "revision_clock", "Revision capture time cannot move backwards")
    try:
        cursor = db.execute("""
            INSERT INTO notice_revisions(feed, notice, revision, sequence, recorded_at, deadline,
                                         reroute_stops, editions, digest)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (label, notice, revision, sequence, recorded, deadline, encode(reroute),
              encode(editions), digest))
    except sqlite3.IntegrityError as exc:
        # A concurrent writer committed the same revision identifier first.  Re-read it:
        # identical content is an idempotent replay, different content is a real conflict.
        winner = db.execute(
            "SELECT * FROM notice_revisions WHERE feed=? AND notice=? AND revision=?",
            (label, notice, revision),
        ).fetchone()
        if winner is None or winner["digest"] != digest:
            raise ServiceError(409, "revision_conflict",
                               "Revision identifier already names different content") from exc
        return present(db, label, notice, winner)
    row = db.execute("SELECT * FROM notice_revisions WHERE rowid=?", (cursor.lastrowid,)).fetchone()
    return present(db, label, notice, row)


def history_rows(db, label, notice):
    return [{"revision": row["revision"], "sequence": row["sequence"],
             "recorded_at": row["recorded_at"], "deadline": row["deadline"],
             "reroute_stops": json.loads(row["reroute_stops"]),
             "editions": json.loads(row["editions"]), "digest": row["digest"]}
            for row in db.execute(
                "SELECT revision, sequence, recorded_at, deadline, reroute_stops, editions, digest "
                "FROM notice_revisions WHERE feed=? AND notice=? ORDER BY sequence", (label, notice))]


def present(db, label, notice, row=None):
    if row is None:
        row = db.execute(
            "SELECT * FROM notice_revisions WHERE feed=? AND notice=? ORDER BY sequence DESC LIMIT 1",
            (label, notice),
        ).fetchone()
    if row is None:
        return None
    return {"feed": label, "notice": notice, "revision": row["revision"], "sequence": row["sequence"],
            "recorded_at": row["recorded_at"], "deadline": row["deadline"],
            "reroute_stops": json.loads(row["reroute_stops"]),
            "editions": json.loads(row["editions"]), "digest": row["digest"]}


def materialize(db, label, base_rows):
    """Overlay committed revisions on immutable staged rows for live planning."""
    if not base_rows:
        return []
    revisions = {}
    for entry in db.execute(
        "SELECT * FROM notice_revisions WHERE feed=? ORDER BY notice, sequence", (label,),
    ):
        revisions.setdefault(entry["notice"], []).append(dict(entry))
    merged = []
    for base in base_rows:
        chain = revisions.get(base["id"])
        if not chain:
            merged.append(base | {"sources": {"base_feed": label, "base_notice": base["id"],
                                              "revision": None, "revision_sequence": 0,
                                              "superseded_editions": []}})
            continue
        latest = chain[-1]
        revised_editions = json.loads(latest["editions"])
        current = {"id": base["id"], "topic": base["topic"], "priority": base["priority"],
                   "urgent": base["urgent"], "deadline": latest["deadline"], "editions": {}}
        stale = []
        for language, edition in base["editions"].items():
            replacement = revised_editions.get(language)
            if replacement is None:
                # Content moved on without this language: keep it readable but mark it stale.
                current["editions"][language] = edition
                stale.append(language)
            else:
                current["editions"][language] = replacement
        for language, edition in revised_editions.items():
            if language not in base["editions"]:
                current["editions"][language] = edition
        current["sources"] = {
            "base_feed": label, "base_notice": base["id"], "revision": latest["revision"],
            "revision_sequence": latest["sequence"],
            "reroute_stops": json.loads(latest["reroute_stops"]), "superseded_editions": stale,
        }
        merged.append(current)
    return merged


def inspect(db, data):
    feeds.fields(data, ("feed", "notice"))
    label = feeds.token(data["feed"], "feed")
    notice = feeds.token(data["notice"], "notice")
    if not db.execute("SELECT 1 FROM feed_rows WHERE label=? AND identity=?",
                      (label, notice)).fetchone():
        raise ServiceError(404, "notice_unknown", "Notice is not part of the staged feed")
    base = next((row for row in feeds.rows(db, label) if row["id"] == notice), None)
    entries = history_rows(db, label, notice)
    return {"feed": label, "notice": notice, "base": base, "revisions": entries,
            "current": present(db, label, notice)}
