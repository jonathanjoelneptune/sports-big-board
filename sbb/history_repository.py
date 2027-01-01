import json
import hashlib
import os
import re
import sqlite3
import threading
import time
from contextlib import closing

from sbb.catalog_contract import (
    CATALOG_SCHEMA_VERSION, MEDIA_CLASSIFIER_VERSION, EVENT_MATCHER_VERSION,
    RANKING_VERSION, VERIFICATION_VERSION, ASSIGNED, QUARANTINED, UNASSIGNED,
)
from sbb.event_matcher import match_event, team_name
from sbb.media_scope import (
    annotate as annotate_media_scope, GAME, COLLECTION_SCOPES, SILVER_SCOPES,
    silver_eligibility, strip_classifier_fields, source_authority,
)
from sbb.media_classifier import annotate as annotate_recap_tier


class HistoryRepository:
    """Sports Big Board v4 normalized historical catalog.

    v4 has three independent truths:
      * `history_source_media`: a media asset exists once.
      * `history_event_media`: evidence that an asset belongs to a canonical game.
      * `history_collection_media`: evidence that an asset belongs to Silver.

    Event quality/coverage is derived from assigned GAME relationships. The old
    `history_day` JSON row remains a hydration/cache compatibility layer for score
    inventory and day-level discovery bookkeeping, never playback authority.
    """

    def __init__(self, path):
        self.path = str(path)
        self._lock = threading.RLock()
        # Catalog-wide maintenance tasks share this lane. The live board,
        # playback and ordinary writers never wait on this lock.
        self.background_scan = threading.Lock()
        self._init_db()

    def _connect(self):
        """Open a read/write connection. WAL is configured once at initialization.

        Re-running ``PRAGMA journal_mode=WAL`` on every short-lived connection can
        serialize otherwise independent readers behind catalog writers.  The journal
        mode is persistent database state, so v4.2.2 configures it in ``_init_db``
        and keeps normal connections cheap.
        """
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def _read_connect(self):
        """Open an independent query-only connection for latency-sensitive reads.

        Every repository operation owns its SQLite connection, so readers do not need
        the process-wide Python RLock.  WAL allows these query-only connections to run
        concurrently with background discovery/backfill writes.
        """
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA query_only=ON")
        return conn

    @staticmethod
    def _dump(rows):
        return json.dumps(list(rows or []), ensure_ascii=False, separators=(",", ":"), default=str)

    @staticmethod
    def _dump_obj(value):
        return json.dumps(value if isinstance(value, dict) else {}, ensure_ascii=False, separators=(",", ":"), default=str)

    @staticmethod
    def _load(value):
        if not value: return []
        try:
            data = json.loads(value); return data if isinstance(data, list) else []
        except Exception: return []

    @staticmethod
    def _load_obj(value):
        if not value: return {}
        try:
            data = json.loads(value); return data if isinstance(data, dict) else {}
        except Exception: return {}

    def _init_db(self):
        now = time.time()
        try: fresh_catalog=(not os.path.exists(self.path)) or os.path.getsize(self.path)==0
        except OSError: fresh_catalog=True
        with self._lock, closing(self._connect()) as conn:
            # WAL is persistent database state. Configure it once here rather than
            # making every ribbon/read connection negotiate journal mode.
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            # Compatibility day cache. Media JSON is retained only so pre-v4
            # database imports can be reconciled; normalized tables own playback.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history_day (
                    date TEXT NOT NULL, league TEXT NOT NULL,
                    scores_json TEXT, media_json TEXT, discovery_json TEXT,
                    scores_saved_at REAL NOT NULL DEFAULT 0,
                    media_saved_at REAL NOT NULL DEFAULT 0,
                    discovery_saved_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(date, league)
                )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_history_day_date ON history_day(date)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history_catalog_meta (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL NOT NULL DEFAULT 0
                )""")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history_catalog_event (
                    canonical_event_key TEXT PRIMARY KEY,
                    league TEXT NOT NULL, event_id TEXT NOT NULL, event_date TEXT NOT NULL,
                    event_json TEXT NOT NULL DEFAULT '{}', final_at REAL NOT NULL DEFAULT 0,
                    discovery_state TEXT NOT NULL DEFAULT 'UNKNOWN',
                    discovery_json TEXT NOT NULL DEFAULT '{}',
                    last_discovery_at REAL NOT NULL DEFAULT 0,
                    last_success_at REAL NOT NULL DEFAULT 0,
                    next_retry_at REAL NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    claim_owner TEXT NOT NULL DEFAULT '',
                    claim_started_at REAL NOT NULL DEFAULT 0,
                    claim_expires_at REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0,
                    UNIQUE(league, event_id)
                )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_catalog_event_date ON history_catalog_event(event_date,league)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_catalog_event_retry ON history_catalog_event(next_retry_at,last_discovery_at)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history_source_media (
                    asset_key TEXT PRIMARY KEY,
                    provider TEXT NOT NULL DEFAULT '', provider_media_id TEXT NOT NULL DEFAULT '',
                    canonical_url TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '',
                    duration_seconds REAL NOT NULL DEFAULT 0, published_at TEXT NOT NULL DEFAULT '',
                    channel_id TEXT NOT NULL DEFAULT '', channel_name TEXT NOT NULL DEFAULT '',
                    scope TEXT NOT NULL DEFAULT 'OTHER', intent TEXT NOT NULL DEFAULT 'OTHER',
                    scope_confidence REAL NOT NULL DEFAULT 0, scope_reason TEXT NOT NULL DEFAULT '',
                    intent_confidence REAL NOT NULL DEFAULT 0, intent_reason TEXT NOT NULL DEFAULT '',
                    classifier_version INTEGER NOT NULL DEFAULT 0,
                    catalog_state TEXT NOT NULL DEFAULT 'UNASSIGNED', quarantine_reason TEXT NOT NULL DEFAULT '',
                    validation_state TEXT NOT NULL DEFAULT 'CANDIDATE', verified_at REAL NOT NULL DEFAULT 0,
                    runtime_state TEXT NOT NULL DEFAULT 'UNKNOWN', runtime_success_at REAL NOT NULL DEFAULT 0,
                    runtime_failure_at REAL NOT NULL DEFAULT 0, runtime_failure_reason TEXT NOT NULL DEFAULT '',
                    asset_json TEXT NOT NULL DEFAULT '{}',
                    first_seen_at REAL NOT NULL DEFAULT 0, last_seen_at REAL NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0
                )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_source_media_scope ON history_source_media(scope,intent)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_source_media_state ON history_source_media(catalog_state,validation_state,runtime_state)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_source_media_provider ON history_source_media(provider,provider_media_id)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history_event_media (
                    canonical_event_key TEXT NOT NULL,
                    asset_key TEXT NOT NULL,
                    association_state TEXT NOT NULL DEFAULT 'UNASSIGNED',
                    association_confidence REAL NOT NULL DEFAULT 0,
                    association_method TEXT NOT NULL DEFAULT '',
                    association_evidence TEXT NOT NULL DEFAULT '',
                    matcher_version INTEGER NOT NULL DEFAULT 0,
                    first_associated_at REAL NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(canonical_event_key,asset_key),
                    FOREIGN KEY(canonical_event_key) REFERENCES history_catalog_event(canonical_event_key) ON DELETE CASCADE,
                    FOREIGN KEY(asset_key) REFERENCES history_source_media(asset_key) ON DELETE CASCADE
                )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_event_media_asset ON history_event_media(asset_key,association_state)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_event_media_event ON history_event_media(canonical_event_key,association_state)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history_collection (
                    collection_key TEXT PRIMARY KEY,
                    scope TEXT NOT NULL, league TEXT NOT NULL, period_key TEXT NOT NULL,
                    collection_kind TEXT NOT NULL DEFAULT 'ROUNDUP', title TEXT NOT NULL DEFAULT '',
                    metadata_json TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0,
                    UNIQUE(scope,league,period_key,collection_kind)
                )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_collection_period ON history_collection(period_key,league,scope)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history_collection_media (
                    collection_key TEXT NOT NULL, asset_key TEXT NOT NULL,
                    association_confidence REAL NOT NULL DEFAULT 0, association_method TEXT NOT NULL DEFAULT '',
                    association_evidence TEXT NOT NULL DEFAULT '', classifier_version INTEGER NOT NULL DEFAULT 0,
                    rank_hint INTEGER NOT NULL DEFAULT 0,
                    first_associated_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(collection_key,asset_key),
                    FOREIGN KEY(collection_key) REFERENCES history_collection(collection_key) ON DELETE CASCADE,
                    FOREIGN KEY(asset_key) REFERENCES history_source_media(asset_key) ON DELETE CASCADE
                )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_collection_media_asset ON history_collection_media(asset_key)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history_media_segment (
                    segment_key TEXT PRIMARY KEY, asset_key TEXT NOT NULL,
                    canonical_event_key TEXT, collection_key TEXT,
                    start_seconds REAL NOT NULL DEFAULT 0, end_seconds REAL NOT NULL DEFAULT 0,
                    title TEXT NOT NULL DEFAULT '', confidence REAL NOT NULL DEFAULT 0,
                    evidence TEXT NOT NULL DEFAULT '', extractor_version INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL DEFAULT 0,
                    FOREIGN KEY(asset_key) REFERENCES history_source_media(asset_key) ON DELETE CASCADE
                )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_segment_event ON history_media_segment(canonical_event_key)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history_media_verification (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, asset_key TEXT NOT NULL,
                    verification_type TEXT NOT NULL, state TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '', details_json TEXT NOT NULL DEFAULT '{}',
                    verified_at REAL NOT NULL DEFAULT 0, verification_version INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(asset_key) REFERENCES history_source_media(asset_key) ON DELETE CASCADE
                )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_verification_asset ON history_media_verification(asset_key,verified_at)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history_discovery_attempt (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    canonical_event_key TEXT NOT NULL, source TEXT NOT NULL DEFAULT '',
                    attempted_at REAL NOT NULL DEFAULT 0, discovery_version INTEGER NOT NULL DEFAULT 0,
                    query_type TEXT NOT NULL DEFAULT '', query_text TEXT NOT NULL DEFAULT '',
                    result_count INTEGER NOT NULL DEFAULT 0, accepted_count INTEGER NOT NULL DEFAULT 0,
                    best_before TEXT NOT NULL DEFAULT '', best_after TEXT NOT NULL DEFAULT '',
                    quota_cost REAL NOT NULL DEFAULT 0, failure_reason TEXT NOT NULL DEFAULT '',
                    details_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(canonical_event_key) REFERENCES history_catalog_event(canonical_event_key) ON DELETE CASCADE
                )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_discovery_attempt_event ON history_discovery_attempt(canonical_event_key,attempted_at)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history_source_enrichment (
                    canonical_event_key TEXT NOT NULL, source_key TEXT NOT NULL,
                    source_version INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'PENDING',
                    attempted_at REAL NOT NULL DEFAULT 0, completed_at REAL NOT NULL DEFAULT 0,
                    next_retry_at REAL NOT NULL DEFAULT 0, accepted_count INTEGER NOT NULL DEFAULT 0,
                    best_before TEXT NOT NULL DEFAULT '', best_after TEXT NOT NULL DEFAULT '',
                    coverage_upgraded INTEGER NOT NULL DEFAULT 0, quality_upgraded INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '', details_json TEXT NOT NULL DEFAULT '{}',
                    updated_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(canonical_event_key,source_key),
                    FOREIGN KEY(canonical_event_key) REFERENCES history_catalog_event(canonical_event_key) ON DELETE CASCADE
                )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_source_enrichment_state ON history_source_enrichment(source_key,source_version,state,next_retry_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_source_enrichment_event ON history_source_enrichment(canonical_event_key,updated_at)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history_assignment_review (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, asset_key TEXT NOT NULL,
                    league TEXT NOT NULL DEFAULT '', event_date TEXT NOT NULL DEFAULT '',
                    proposed_event_key TEXT NOT NULL DEFAULT '', state TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '', evidence_json TEXT NOT NULL DEFAULT '{}',
                    classifier_version INTEGER NOT NULL DEFAULT 0, matcher_version INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL DEFAULT 0,
                    UNIQUE(asset_key, proposed_event_key, reason)
                )""")
            # v4 is a clean baseline, but development/pre-release databases may
            # have been initialized by an earlier v4 build. Additive guards keep
            # those files readable without ever treating v3 relationship tables as
            # authoritative or performing a destructive migration.
            def ensure_column(table, column, ddl):
                cols={str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}
                if column not in cols: conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            ensure_column("history_catalog_event","final_at","REAL NOT NULL DEFAULT 0")
            ensure_column("history_catalog_event","claim_owner","TEXT NOT NULL DEFAULT ''")
            ensure_column("history_catalog_event","claim_started_at","REAL NOT NULL DEFAULT 0")
            ensure_column("history_catalog_event","claim_expires_at","REAL NOT NULL DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_catalog_event_claim ON history_catalog_event(claim_expires_at,claim_owner)")
            ensure_column("history_source_media","intent_confidence","REAL NOT NULL DEFAULT 0")
            ensure_column("history_source_media","intent_reason","TEXT NOT NULL DEFAULT ''")
            ensure_column("history_collection_media","association_confidence","REAL NOT NULL DEFAULT 0")
            ensure_column("history_collection_media","association_method","TEXT NOT NULL DEFAULT ''")
            ensure_column("history_collection_media","association_evidence","TEXT NOT NULL DEFAULT ''")
            ensure_column("history_collection_media","classifier_version","INTEGER NOT NULL DEFAULT 0")

            for key, value in {
                "catalog_schema_version": CATALOG_SCHEMA_VERSION,
                "media_classifier_version": MEDIA_CLASSIFIER_VERSION,
                "event_matcher_version": EVENT_MATCHER_VERSION,
                "ranking_version": RANKING_VERSION,
                "verification_version": VERIFICATION_VERSION,
            }.items():
                conn.execute("INSERT INTO history_catalog_meta(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",(key,str(value),now))
            # A brand-new normalized catalog has no legacy relationships to
            # repair. Existing catalogs deliberately keep their historical repair
            # markers so future matcher/classifier upgrades can be detected.
            if fresh_catalog:
                conn.execute("INSERT INTO history_catalog_meta(key,value,updated_at) VALUES('event_association_repair_version',?,?) ON CONFLICT(key) DO NOTHING",(str(EVENT_MATCHER_VERSION),now))
                conn.execute("INSERT INTO history_catalog_meta(key,value,updated_at) VALUES('collection_association_repair_version',?,?) ON CONFLICT(key) DO NOTHING",(str(MEDIA_CLASSIFIER_VERSION),now))
            conn.commit()

    @staticmethod
    def event_id_for(item):
        if not isinstance(item, dict): return ""
        for key in ("scoreEventId","matchId","espnEventId","gamePk","canonicalEventId","eventId","id"):
            value=item.get(key)
            if value not in (None, ""): return str(value)
        return ""

    @staticmethod
    def canonical_event_key(league, event_id):
        return f"{str(league or '').upper()}:{str(event_id or '')}"

    @staticmethod
    def asset_key_for(item):
        """Return a provider-stable source-media identity.

        v4 intentionally does not use a game's event id as media identity. Direct
        media URLs and explicit provider media ids are preferred; generic ids are
        namespaced and title-fingerprinted so a provider game id cannot collapse
        several distinct clips into one source row.
        """
        if not isinstance(item, dict): return ""
        if item.get("assetKey"): return str(item.get("assetKey"))
        if item.get("youtubeId"): return "yt:"+str(item.get("youtubeId"))
        provider=str(item.get("provider") or item.get("sourceLabel") or item.get("source") or item.get("sourceType") or "source").lower()
        provider=re.sub(r"[^a-z0-9]+","-",provider).strip("-") or "source"
        for key in ("providerMediaId","videoId","assetId","contentId","clipId"):
            if item.get(key) not in (None,""):
                return f"{provider}:{key.lower()}:{item.get(key)}"
        direct=str(item.get("mediaUrl") or "").strip()
        if direct:
            digest=hashlib.sha256(direct.encode("utf-8")).hexdigest()[:32]
            return f"url:{digest}"
        generic=item.get("id")
        if generic not in (None,""):
            title=str(item.get("title") or "").strip().lower()
            suffix=hashlib.sha256(title.encode("utf-8")).hexdigest()[:12] if title else "untitled"
            return f"{provider}:id:{generic}:{suffix}"
        external=str(item.get("externalUrl") or "").strip()
        if external:
            material=external+"\n"+str(item.get("title") or "")
            return "ext:"+hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]
        return ""

    @staticmethod
    def provider_media_id_for(item):
        if not isinstance(item,dict): return ""
        if item.get("youtubeId"): return str(item.get("youtubeId"))
        for key in ("providerMediaId","videoId","assetId","contentId","clipId"):
            if item.get(key) not in (None,""): return str(item.get(key))
        return str(item.get("id") or "")

    @staticmethod
    def validation_state_for(item):
        value=str((item or {}).get("validationState") or "").upper()
        if value in {"VERIFIED","CANDIDATE","EXTERNAL","FAILED"}: return value
        if (item or {}).get("verifiedPlayable") and ((item or {}).get("youtubeId") or (item or {}).get("mediaUrl")): return "VERIFIED"
        if (item or {}).get("externalOnly"): return "EXTERNAL"
        return "CANDIDATE"

    @staticmethod
    def _provider_for(item):
        return str((item or {}).get("provider") or (item or {}).get("sourceLabel") or (item or {}).get("source") or "").strip()

    @staticmethod
    def _canonical_url(item):
        item=item or {}
        if item.get("youtubeId"): return f"https://www.youtube.com/watch?v={item.get('youtubeId')}"
        return str(item.get("mediaUrl") or item.get("videoUrl") or item.get("videoURL") or item.get("streamUrl") or item.get("playbackUrl") or item.get("externalUrl") or "")

    def _upsert_source_media_conn(self, conn, raw, *, league="", date="", away="", home="", catalog_state=None, quarantine_reason=""):
        if not isinstance(raw,dict): return ""
        item=annotate_media_scope(dict(raw),league=league,date=date,away=away,home=home)
        # GAME assets persist their authoritative playback tier at ingestion. This is
        # required for objective-aware scheduling/audit queries, which operate on the
        # normalized catalog rather than re-running server discovery classifiers.
        if str(item.get("mediaScope") or "").upper()==GAME and not item.get("recapTier"):
            item=annotate_recap_tier(item)
        asset_key=self.asset_key_for(item)
        if not asset_key: return ""
        now=time.time(); validation=self.validation_state_for(item)
        verified_at=float(item.get("historyVerifiedAt") or item.get("verifiedAt") or (now if validation=="VERIFIED" else 0) or 0)
        existing=conn.execute("SELECT * FROM history_source_media WHERE asset_key=?",(asset_key,)).fetchone()
        runtime="UNKNOWN"; success_at=failure_at=0.0; failure_reason=""; first_seen=now
        previous={}
        if existing:
            previous=self._load_obj(existing["asset_json"]); previous.update(item); item=previous
            runtime=str(existing["runtime_state"] or "UNKNOWN").upper(); success_at=float(existing["runtime_success_at"] or 0)
            failure_at=float(existing["runtime_failure_at"] or 0); failure_reason=str(existing["runtime_failure_reason"] or "")
            first_seen=float(existing["first_seen_at"] or now)
            if runtime=="FAILED" and verified_at>failure_at:
                runtime="UNKNOWN"; failure_at=0; failure_reason=""
            elif runtime=="FAILED":
                item["verifiedPlayable"]=False; item["runtimeState"]="failed"; item["runtimeFailureReason"]=failure_reason
        state=str(catalog_state or (existing["catalog_state"] if existing else "UNASSIGNED") or "UNASSIGNED").upper()
        if state not in {ASSIGNED,QUARANTINED,UNASSIGNED}: state=UNASSIGNED
        if state==ASSIGNED: quarantine_reason=""
        item["assetKey"]=asset_key; item["validationState"]=validation
        conn.execute("""
            INSERT INTO history_source_media(asset_key,provider,provider_media_id,canonical_url,title,duration_seconds,published_at,channel_id,channel_name,
              scope,intent,scope_confidence,scope_reason,intent_confidence,intent_reason,classifier_version,catalog_state,quarantine_reason,validation_state,verified_at,runtime_state,
              runtime_success_at,runtime_failure_at,runtime_failure_reason,asset_json,first_seen_at,last_seen_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(asset_key) DO UPDATE SET
              provider=CASE WHEN excluded.provider<>'' THEN excluded.provider ELSE history_source_media.provider END,
              provider_media_id=CASE WHEN excluded.provider_media_id<>'' THEN excluded.provider_media_id ELSE history_source_media.provider_media_id END,
              canonical_url=CASE WHEN excluded.canonical_url<>'' THEN excluded.canonical_url ELSE history_source_media.canonical_url END,
              title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE history_source_media.title END,
              duration_seconds=MAX(history_source_media.duration_seconds,excluded.duration_seconds),
              published_at=CASE WHEN excluded.published_at<>'' THEN excluded.published_at ELSE history_source_media.published_at END,
              channel_id=CASE WHEN excluded.channel_id<>'' THEN excluded.channel_id ELSE history_source_media.channel_id END,
              channel_name=CASE WHEN excluded.channel_name<>'' THEN excluded.channel_name ELSE history_source_media.channel_name END,
              scope=excluded.scope,intent=excluded.intent,scope_confidence=excluded.scope_confidence,scope_reason=excluded.scope_reason,intent_confidence=excluded.intent_confidence,intent_reason=excluded.intent_reason,classifier_version=excluded.classifier_version,
              catalog_state=CASE WHEN excluded.catalog_state='ASSIGNED' THEN 'ASSIGNED' WHEN history_source_media.catalog_state='ASSIGNED' THEN 'ASSIGNED' ELSE excluded.catalog_state END,
              quarantine_reason=CASE WHEN excluded.catalog_state='ASSIGNED' THEN '' ELSE excluded.quarantine_reason END,
              validation_state=CASE WHEN excluded.validation_state='VERIFIED' THEN 'VERIFIED' WHEN history_source_media.validation_state='VERIFIED' THEN 'VERIFIED' ELSE excluded.validation_state END,
              verified_at=MAX(history_source_media.verified_at,excluded.verified_at),runtime_state=excluded.runtime_state,
              runtime_success_at=excluded.runtime_success_at,runtime_failure_at=excluded.runtime_failure_at,runtime_failure_reason=excluded.runtime_failure_reason,
              asset_json=excluded.asset_json,last_seen_at=excluded.last_seen_at,updated_at=excluded.updated_at
        """,(
            asset_key,self._provider_for(item),self.provider_media_id_for(item),self._canonical_url(item),str(item.get("title") or ""),
            float(item.get("durationSeconds") or item.get("duration") or 0),str(item.get("publishedAt") or item.get("published") or ""),
            str(item.get("channelId") or ""),str(item.get("channelName") or item.get("channelTitle") or ""),str(item.get("mediaScope") or "OTHER"),
            str(item.get("mediaIntent") or "OTHER"),float(item.get("mediaScopeConfidence") or 0),str(item.get("mediaScopeReason") or ""),
            float(item.get("mediaIntentConfidence") or 0),str(item.get("mediaIntentReason") or ""),int(item.get("mediaClassifierVersion") or MEDIA_CLASSIFIER_VERSION),state,str(quarantine_reason or "")[:1000],validation,verified_at,runtime,
            success_at,failure_at,failure_reason,self._dump_obj(item),first_seen,now,now))
        return asset_key

    def put_source_media(self, rows, *, league="", date="", away="", home="", catalog_state=None):
        count=0
        with self._lock, closing(self._connect()) as conn:
            for row in rows or []:
                if self._upsert_source_media_conn(conn,row,league=str(league).upper(),date=str(date)[:10],away=away,home=home,catalog_state=catalog_state): count+=1
            conn.commit()
        return count

    def put_scores(self, date, league, rows):
        now=time.time(); date=str(date)[:10]; league=str(league).upper(); rows=list(rows or [])
        with self._lock, closing(self._connect()) as conn:
            conn.execute("INSERT INTO history_day(date,league,scores_json,scores_saved_at) VALUES(?,?,?,?) ON CONFLICT(date,league) DO UPDATE SET scores_json=excluded.scores_json,scores_saved_at=excluded.scores_saved_at",(date,league,self._dump(rows),now))
            for event in rows:
                event_id=self.event_id_for(event)
                if not event_id: continue
                key=self.canonical_event_key(league,event_id)
                final_at=self._event_final_at(event)
                conn.execute("""
                    INSERT INTO history_catalog_event(canonical_event_key,league,event_id,event_date,event_json,final_at,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(canonical_event_key) DO UPDATE SET
                      event_date=excluded.event_date,event_json=CASE WHEN excluded.event_json<>'{}' THEN excluded.event_json ELSE history_catalog_event.event_json END,
                      final_at=CASE WHEN excluded.final_at>0 THEN excluded.final_at ELSE history_catalog_event.final_at END,updated_at=excluded.updated_at
                """,(key,league,event_id,date,self._dump_obj(event),final_at,now,now))
            conn.commit()
        return now

    @staticmethod
    def _event_final_at(event):
        event=event if isinstance(event,dict) else {}
        candidates=[]
        for key in ("finalAt","completedAt","endedAt","endTime","statusTimestamp"):
            if event.get(key) not in (None,""): candidates.append(event.get(key))
        status=event.get("status") if isinstance(event.get("status"),dict) else {}
        for key in ("finalAt","completedAt","endedAt","timestamp"):
            if status.get(key) not in (None,""): candidates.append(status.get(key))
        for value in candidates:
            try:
                num=float(value)
                if num>10_000_000_000: num/=1000.0
                if num>0: return num
            except Exception: pass
            try:
                from datetime import datetime
                text=str(value).replace("Z","+00:00")
                return float(datetime.fromisoformat(text).timestamp())
            except Exception: pass
        return 0.0

    def upsert_event(self, date, league, event_id, event=None):
        date=str(date)[:10]; league=str(league).upper(); event_id=str(event_id or "")
        if not event_id: return 0
        now=time.time(); key=self.canonical_event_key(league,event_id)
        with self._lock, closing(self._connect()) as conn:
            final_at=self._event_final_at(event)
            conn.execute("""INSERT INTO history_catalog_event(canonical_event_key,league,event_id,event_date,event_json,final_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)
              ON CONFLICT(canonical_event_key) DO UPDATE SET event_date=excluded.event_date,event_json=CASE WHEN excluded.event_json<>'{}' THEN excluded.event_json ELSE history_catalog_event.event_json END,
              final_at=CASE WHEN excluded.final_at>0 THEN excluded.final_at ELSE history_catalog_event.final_at END,updated_at=excluded.updated_at""",
              (key,league,event_id,date,self._dump_obj(event),final_at,now,now)); conn.commit()
        return now

    def set_event_discovery(self, date, league, event_id, state, details=None, *, error="", retry_at=0, success=False):
        self.upsert_event(date,league,event_id)
        now=time.time(); key=self.canonical_event_key(league,event_id); state=str(state or "UNKNOWN").upper(); details=dict(details or {})
        with self._lock, closing(self._connect()) as conn:
            conn.execute("""UPDATE history_catalog_event SET discovery_state=?,discovery_json=?,last_discovery_at=?,last_success_at=CASE WHEN ?>0 THEN ? ELSE last_success_at END,
              next_retry_at=?,last_error=?,updated_at=? WHERE canonical_event_key=?""",
              (state,self._dump_obj(details),now,1 if success else 0,now,float(retry_at or 0),str(error or "")[:1000],now,key)); conn.commit()
        return now

    def reset_event_for_reindex(self, date, league, event_id, details=None, *, state="UNKNOWN"):
        """Reset catalog indexing state without recording a discovery attempt.

        Catalog reconstruction/import is bookkeeping, not provider discovery.  A
        migrated event must therefore begin with no discovery timestamp and no
        retry hold.  ``rebuildImportedAt``/other provenance belongs in ``details``
        instead of overloading ``last_discovery_at``.
        """
        self.upsert_event(date,league,event_id)
        now=time.time(); key=self.canonical_event_key(league,event_id); state=str(state or "UNKNOWN").upper(); details=dict(details or {})
        with self._lock, closing(self._connect()) as conn:
            conn.execute("""UPDATE history_catalog_event SET discovery_state=?,discovery_json=?,last_discovery_at=0,next_retry_at=0,last_error='',updated_at=?
              WHERE canonical_event_key=?""",(state,self._dump_obj(details),now,key)); conn.commit()
        return now

    def check_startup_schema(self):
        """Check the runtime schema without sweeping historical rows.

        Deployment separately runs the offline integrity and foreign key checks.
        Preparing these queries also catches incompatible columns on cold boot.
        """
        with closing(self._read_connect()) as conn:
            row = conn.execute("SELECT value FROM history_catalog_meta WHERE key='catalog_schema_version'").fetchone()
            if not row or str(row[0]) != str(CATALOG_SCHEMA_VERSION):
                raise RuntimeError("Unexpected history schema version")
            conn.execute("""SELECT e.canonical_event_key, e.discovery_json, em.association_state,
                s.asset_key, s.scope, s.runtime_state, cm.association_confidence, d.scores_json
                FROM history_catalog_event e, history_event_media em, history_source_media s,
                     history_collection_media cm, history_day d LIMIT 0""")

    def release_rebuild_pending_events(self, current_discovery_version):
        """Release artificial v4.2.2 migration cooldowns already persisted in production.

        This is intentionally narrow and idempotent: only events explicitly marked
        ``PENDING_CURRENT_DISCOVERY`` and still older than the current discovery
        generation are touched. Real current-version search timestamps are never
        changed.
        """
        current=max(0,int(current_discovery_version or 0))
        if not current: return 0
        condition = """(last_discovery_at>0 OR next_retry_at>0)
            AND json_extract(discovery_json,'$.rebuildState')='PENDING_CURRENT_DISCOVERY'
            AND COALESCE(CAST(json_extract(discovery_json,'$.discoveryVersion') AS INTEGER),0)<?"""
        # A normal startup has nothing to release. Avoid taking the SQLite
        # writer slot for a table scan, and recheck eligibility after each read
        # so a concurrent discovery can never lose its freshly earned cooldown.
        with closing(self._read_connect()) as conn:
            keys = [r[0] for r in conn.execute(
                'SELECT canonical_event_key FROM history_catalog_event WHERE ' + condition, (current,))]
        count = 0
        for start in range(0, len(keys), 50):
            with self._lock, closing(self._connect()) as conn:
                cur = conn.executemany("""UPDATE history_catalog_event
                    SET last_discovery_at=0,next_retry_at=0,last_error='',updated_at=?
                    WHERE canonical_event_key=? AND """ + condition,
                    [(time.time(), key, current) for key in keys[start:start + 50]])
                count += cur.rowcount
                conn.commit()
        return count

    def catalog_meta(self, key, default=""):
        with closing(self._read_connect()) as conn:
            row=conn.execute("SELECT value FROM history_catalog_meta WHERE key=?",(str(key),)).fetchone()
        return str(row[0]) if row else str(default)

    def set_catalog_meta(self, key, value):
        now=time.time()
        with self._lock, closing(self._connect()) as conn:
            conn.execute("INSERT INTO history_catalog_meta(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",(str(key),str(value),now)); conn.commit()
        return value

    def release_event_claims(self, league="", *, date_from="", date_to=""):
        """Release durable worker leases without changing media or discovery state."""
        league=str(league or "").upper(); date_from=str(date_from or "")[:10]; date_to=str(date_to or "")[:10]; now=time.time()
        clauses=["COALESCE(claim_owner,'')<>''"]; params=[]
        if league: clauses.append("league=?"); params.append(league)
        if date_from: clauses.append("event_date>=?"); params.append(date_from)
        if date_to: clauses.append("event_date<=?"); params.append(date_to)
        with self._lock, closing(self._connect()) as conn:
            cur=conn.execute(f"UPDATE history_catalog_event SET claim_owner='',claim_started_at=0,claim_expires_at=0,updated_at=? WHERE {' AND '.join(clauses)}",[now,*params])
            count=int(cur.rowcount or 0); conn.commit()
        return count

    def source_enrichment_reset_preview(self, source_versions, *, league="", source_key="", objective="", date_from="", date_to=""):
        """Preview source-ledger records that an operator reopen would remove.

        Media and event relationships are intentionally excluded: reopening a source
        audit only makes provider/objective checks eligible again.
        """
        league=str(league or "").upper(); source_key=str(source_key or "").strip(); objective=str(objective or "").strip().lower(); date_from=str(date_from or "")[:10]; date_to=str(date_to or "")[:10]
        selected=[]
        leagues=[league] if league else sorted((source_versions or {}).keys())
        for lg in leagues:
            for spec in self._source_specs_for_league(source_versions,lg):
                if source_key and spec['key']!=source_key: continue
                if objective and spec.get('objective')!=objective: continue
                selected.append((lg,spec['key'],int(spec['version'] or 0),spec.get('objective') or ''))
        if not selected: return {'records':0,'events':0,'sources':[]}
        clauses=[]; params=[]
        pair_sql=[]
        for lg,key,_ver,_obj in selected:
            pair_sql.append('(e.league=? AND se.source_key=?)'); params.extend([lg,key])
        clauses.append('('+ ' OR '.join(pair_sql) +')')
        if date_from: clauses.append('e.event_date>=?'); params.append(date_from)
        if date_to: clauses.append('e.event_date<=?'); params.append(date_to)
        where=' AND '.join(clauses)
        with self._lock, closing(self._connect()) as conn:
            row=conn.execute(f"SELECT COUNT(*) records,COUNT(DISTINCT se.canonical_event_key) events FROM history_source_enrichment se JOIN history_catalog_event e ON e.canonical_event_key=se.canonical_event_key WHERE {where}",params).fetchone()
        return {'records':int(row['records'] or 0),'events':int(row['events'] or 0),'sources':[{'league':lg,'key':key,'version':ver,'objective':obj} for lg,key,ver,obj in selected]}

    def reset_source_enrichment(self, source_versions, *, league="", source_key="", objective="", date_from="", date_to=""):
        """Reopen selected provider/objective checks while preserving all media."""
        preview=self.source_enrichment_reset_preview(source_versions,league=league,source_key=source_key,objective=objective,date_from=date_from,date_to=date_to)
        selected=preview.get('sources') or []
        if not selected: return {**preview,'deleted':0}
        clauses=[]; params=[]; pair_sql=[]
        for spec in selected:
            pair_sql.append('(e.league=? AND se.source_key=?)'); params.extend([spec['league'],spec['key']])
        clauses.append('('+ ' OR '.join(pair_sql) +')')
        date_from=str(date_from or "")[:10]; date_to=str(date_to or "")[:10]
        if date_from: clauses.append('e.event_date>=?'); params.append(date_from)
        if date_to: clauses.append('e.event_date<=?'); params.append(date_to)
        where=' AND '.join(clauses); now=time.time()
        with self._lock, closing(self._connect()) as conn:
            keys=[r[0] for r in conn.execute(f"SELECT se.canonical_event_key||'\n'||se.source_key FROM history_source_enrichment se JOIN history_catalog_event e ON e.canonical_event_key=se.canonical_event_key WHERE {where}",params).fetchall()]
            deleted=0
            for packed in keys:
                event_key,key=str(packed).split('\n',1)
                cur=conn.execute('DELETE FROM history_source_enrichment WHERE canonical_event_key=? AND source_key=?',(event_key,key)); deleted+=int(cur.rowcount or 0)
            conn.commit()
        return {**preview,'deleted':deleted,'resetAt':now}

    def catalog_event_count(self, *, league="", date_from="", date_to=""):
        league=str(league or "").upper(); date_from=str(date_from or "")[:10]; date_to=str(date_to or "")[:10]; clauses=[]; params=[]
        if league: clauses.append('league=?'); params.append(league)
        if date_from: clauses.append('event_date>=?'); params.append(date_from)
        if date_to: clauses.append('event_date<=?'); params.append(date_to)
        where=(' WHERE '+' AND '.join(clauses)) if clauses else ''
        with closing(self._read_connect()) as conn: row=conn.execute('SELECT COUNT(*) n FROM history_catalog_event'+where,params).fetchone()
        return int(row['n'] or 0)

    def catalog_events(self, *, league="", date_from="", date_to="", limit=10000):
        """Return canonical event rows for catalog-owned association work."""
        league=str(league or "").upper(); date_from=str(date_from or "")[:10]; date_to=str(date_to or "")[:10]; limit=max(1,min(50000,int(limit or 10000))); clauses=[]; params=[]
        if league: clauses.append('league=?'); params.append(league)
        if date_from: clauses.append('event_date>=?'); params.append(date_from)
        if date_to: clauses.append('event_date<=?'); params.append(date_to)
        where=(' WHERE '+' AND '.join(clauses)) if clauses else ''
        with closing(self._read_connect()) as conn:
            rows=conn.execute('SELECT canonical_event_key,league,event_id,event_date,event_json,final_at FROM history_catalog_event'+where+' ORDER BY event_date DESC,league,event_id LIMIT ?',[*params,limit]).fetchall()
        return [{"canonicalEventKey":r['canonical_event_key'],"league":r['league'],"eventId":r['event_id'],"date":r['event_date'],"event":self._load_obj(r['event_json']),"finalAt":float(r['final_at'] or 0)} for r in rows]

    def playlist_asset_stats(self, playlist_id):
        """Summarize normalized assets discovered from one YouTube playlist."""
        pid=str(playlist_id or "").strip()
        if not pid: return {"assets":0,"assigned":0,"orphaned":0,"quarantined":0}
        with closing(self._read_connect()) as conn:
            row=conn.execute("""SELECT COUNT(DISTINCT s.asset_key) assets,
              COUNT(DISTINCT CASE WHEN EXISTS(SELECT 1 FROM history_event_media em WHERE em.asset_key=s.asset_key AND em.association_state='ASSIGNED') THEN s.asset_key END) assigned,
              COUNT(DISTINCT CASE WHEN NOT EXISTS(SELECT 1 FROM history_event_media em WHERE em.asset_key=s.asset_key AND em.association_state='ASSIGNED') THEN s.asset_key END) orphaned,
              COUNT(DISTINCT CASE WHEN s.catalog_state='QUARANTINED' THEN s.asset_key END) quarantined
              FROM history_source_media s WHERE COALESCE(json_extract(s.asset_json,'$.officialPlaylistId'),'')=?""",(pid,)).fetchone()
        return {"assets":int(row['assets'] or 0),"assigned":int(row['assigned'] or 0),"orphaned":int(row['orphaned'] or 0),"quarantined":int(row['quarantined'] or 0)}

    def database_audit_batch(self, *, offset=0, limit=250, current_discovery_version=0):
        """Read-only local catalog scan used by the restartable database-audit cursor."""
        offset=max(0,int(offset or 0)); limit=max(1,min(1000,int(limit or 250))); current=int(current_discovery_version or 0)
        with closing(self._read_connect()) as conn:
            rows=conn.execute("""SELECT e.canonical_event_key,e.league,e.event_date,e.discovery_state,e.discovery_json,
              SUM(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' THEN 1 ELSE 0 END) verified_count,
              SUM(CASE WHEN em.association_state='QUARANTINED' THEN 1 ELSE 0 END) quarantined_links
              FROM history_catalog_event e LEFT JOIN history_event_media em ON em.canonical_event_key=e.canonical_event_key LEFT JOIN history_source_media s ON s.asset_key=em.asset_key
              GROUP BY e.canonical_event_key ORDER BY e.event_date DESC,e.league,e.event_id LIMIT ? OFFSET ?""",(limit,offset)).fetchall()
        stats={'rows':len(rows),'noVerifiedMedia':0,'staleDiscovery':0,'quarantinedLinks':0,'unknownDiscovery':0}
        for row in rows:
            disc=self._load_obj(row['discovery_json']); version=int(disc.get('discoveryVersion') or 0); state=str(row['discovery_state'] or 'UNKNOWN').upper()
            if int(row['verified_count'] or 0)==0: stats['noVerifiedMedia']+=1
            if version<current: stats['staleDiscovery']+=1
            if state in {'','UNKNOWN'}: stats['unknownDiscovery']+=1
            stats['quarantinedLinks']+=int(row['quarantined_links'] or 0)
        return stats

    def silver_identity_audit(self, *, league="EPL"):
        """Report whether Silver source identity obeys one provider video -> one asset."""
        league=str(league or "").upper()
        with closing(self._read_connect()) as conn:
            row=conn.execute("""SELECT COUNT(*) links,COUNT(DISTINCT cm.asset_key) unique_assets,COUNT(DISTINCT c.collection_key) collections,
              COUNT(DISTINCT CASE WHEN s.provider_media_id<>'' THEN s.provider_media_id END) provider_ids,
              COUNT(DISTINCT CASE WHEN json_extract(s.asset_json,'$.youtubeId') IS NOT NULL AND json_extract(s.asset_json,'$.youtubeId')<>'' THEN json_extract(s.asset_json,'$.youtubeId') END) youtube_ids
              FROM history_collection c JOIN history_collection_media cm ON cm.collection_key=c.collection_key JOIN history_source_media s ON s.asset_key=cm.asset_key
              WHERE c.league=? AND c.scope='ROUND_LEAGUE' AND c.collection_kind='SCORING_ROUNDUP'""",(league,)).fetchone()
            dup=conn.execute("""SELECT COUNT(*) n FROM (SELECT json_extract(s.asset_json,'$.youtubeId') y,COUNT(DISTINCT s.asset_key) c FROM history_collection c JOIN history_collection_media cm ON cm.collection_key=c.collection_key JOIN history_source_media s ON s.asset_key=cm.asset_key WHERE c.league=? AND c.scope='ROUND_LEAGUE' AND c.collection_kind='SCORING_ROUNDUP' AND COALESCE(json_extract(s.asset_json,'$.youtubeId'),'')<>'' GROUP BY y HAVING c>1)""",(league,)).fetchone()
        return {'league':league,'links':int(row['links'] or 0),'uniqueAssets':int(row['unique_assets'] or 0),'collections':int(row['collections'] or 0),'providerIds':int(row['provider_ids'] or 0),'youtubeIds':int(row['youtube_ids'] or 0),'duplicateYoutubeIdentities':int(dup['n'] or 0)}

    def get_event(self, date, league, event_id):
        league=str(league).upper(); event_id=str(event_id); key=self.canonical_event_key(league,event_id)
        with closing(self._read_connect()) as conn:
            row=conn.execute("SELECT * FROM history_catalog_event WHERE canonical_event_key=?",(key,)).fetchone()
        if not row: return None
        return {"date":row["event_date"],"league":row["league"],"eventId":row["event_id"],"canonicalEventKey":row["canonical_event_key"],"event":self._load_obj(row["event_json"]),
            "discoveryState":row["discovery_state"],"discovery":self._load_obj(row["discovery_json"]),"lastDiscoveryAt":float(row["last_discovery_at"] or 0),
            "finalAt":float(row["final_at"] or 0),"lastSuccessAt":float(row["last_success_at"] or 0),"nextRetryAt":float(row["next_retry_at"] or 0),"lastError":row["last_error"] or "","updatedAt":float(row["updated_at"] or 0)}

    def put_event_media(self, date, league, event_id, rows):
        date=str(date)[:10]; league=str(league).upper(); event_id=str(event_id or "")
        if not event_id: return 0
        self.upsert_event(date,league,event_id)
        key=self.canonical_event_key(league,event_id); now=time.time(); count=0
        with self._lock, closing(self._connect()) as conn:
            erow=conn.execute("SELECT event_json,event_date FROM history_catalog_event WHERE canonical_event_key=?",(key,)).fetchone()
            event=self._load_obj(erow["event_json"]) if erow else {}; event_date=str(erow["event_date"] if erow else date)[:10]
            away,home=team_name(event,"away"),team_name(event,"home")
            for raw in rows or []:
                if not isinstance(raw,dict): continue
                item=annotate_media_scope(dict(raw),league=league,date=event_date,away=away,home=home)
                if str(item.get("mediaScope") or "").upper()==GAME and not item.get("recapTier"):
                    item=annotate_recap_tier(item)
                evidence=match_event(item,event,league=league,date=event_date)
                state=str(evidence.get("associationState") or QUARANTINED)
                reason="" if state==ASSIGNED else str(evidence.get("associationMethod") or "UNPROVEN_GAME_ASSOCIATION")
                asset_key=self._upsert_source_media_conn(conn,item,league=league,date=event_date,away=away,home=home,catalog_state=(ASSIGNED if state==ASSIGNED else QUARANTINED),quarantine_reason=reason)
                if not asset_key: continue
                if state==ASSIGNED:
                    competing=conn.execute("SELECT canonical_event_key,association_confidence,association_method FROM history_event_media WHERE asset_key=? AND association_state='ASSIGNED' AND canonical_event_key<>?",(asset_key,key)).fetchall()
                    if competing:
                        # v4.2.2 distinguishes a broad candidate being encountered
                        # for another game from a genuine strong-identity conflict.
                        # Preserve a previously proven assignment for ordinary title/
                        # team matches and quarantine only the new candidate link.
                        original_method=str(item.get("associationMethod") or "")
                        original_conf=float(item.get("associationConfidence") or 0)
                        strong_identity=original_method in {"PROVIDER_EVENT_ID","PROVIDER_SOURCE_EVENT_ID","PROVIDER_GAME_PK"} and original_conf>=0.99
                        competing_strong=any(str(r["association_method"] or "") in {"PROVIDER_EVENT_ID","PROVIDER_SOURCE_EVENT_ID","PROVIDER_GAME_PK"} and float(r["association_confidence"] or 0)>=0.99 for r in competing)
                        state=QUARANTINED
                        if strong_identity and competing_strong:
                            reason="CROSS_EVENT_ASSET_CONFLICT"
                            evidence=dict(evidence); evidence.update(associationState=QUARANTINED,associationConfidence=0.0,associationMethod=reason,associationEvidence=f"strong provider identity conflicts with {[str(r['canonical_event_key']) for r in competing]}")
                            conn.execute("UPDATE history_event_media SET association_state='QUARANTINED',association_confidence=0,association_method=?,association_evidence=?,matcher_version=?,updated_at=? WHERE asset_key=? AND association_state='ASSIGNED'",(reason,f"strong identity conflict with {key}",EVENT_MATCHER_VERSION,now,asset_key))
                            conn.execute("UPDATE history_source_media SET catalog_state='QUARANTINED',quarantine_reason=? WHERE asset_key=?",(reason,asset_key))
                        else:
                            reason="MULTI_EVENT_CANDIDATE_ENCOUNTER"
                            evidence=dict(evidence); evidence.update(associationState=QUARANTINED,associationConfidence=0.0,associationMethod=reason,associationEvidence=f"asset already assigned to {[str(r['canonical_event_key']) for r in competing]}; existing assignment preserved")
                    else:
                        item["canonicalEventKey"]=key
                        conn.execute("UPDATE history_source_media SET catalog_state='ASSIGNED',quarantine_reason='',asset_json=? WHERE asset_key=?",(self._dump_obj(item),asset_key))
                        count+=1
                if state!=ASSIGNED:
                    conn.execute("INSERT INTO history_assignment_review(asset_key,league,event_date,proposed_event_key,state,reason,evidence_json,classifier_version,matcher_version,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(asset_key,proposed_event_key,reason) DO UPDATE SET state=excluded.state,evidence_json=excluded.evidence_json,updated_at=excluded.updated_at",
                        (asset_key,league,event_date,key,state,reason,self._dump_obj(evidence),MEDIA_CLASSIFIER_VERSION,EVENT_MATCHER_VERSION,now,now))
                conn.execute("""INSERT INTO history_event_media(canonical_event_key,asset_key,association_state,association_confidence,association_method,association_evidence,matcher_version,first_associated_at,updated_at)
                  VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(canonical_event_key,asset_key) DO UPDATE SET association_state=excluded.association_state,association_confidence=excluded.association_confidence,
                  association_method=excluded.association_method,association_evidence=excluded.association_evidence,matcher_version=excluded.matcher_version,updated_at=excluded.updated_at""",
                  (key,asset_key,state,float(evidence.get("associationConfidence") or 0),str(evidence.get("associationMethod") or ""),str(evidence.get("associationEvidence") or "")[:2000],int(evidence.get("matcherVersion") or EVENT_MATCHER_VERSION),now,now))
            conn.commit()
        return count

    def repair_event_associations(self, matcher_version=EVENT_MATCHER_VERSION, force=False):
        """Re-prove every GAME relationship under the current fail-closed matcher.

        Source assets are preserved. Bad/ambiguous links are quarantined and can
        be reconsidered by a future matcher without reacquiring media.
        """
        target=int(matcher_version or EVENT_MATCHER_VERSION)
        marker=int(self.catalog_meta("event_association_repair_version","0") or 0)
        if marker>=target and not force:
            return {"skipped":True,"matcherVersion":target,**self.association_integrity_summary()}
        now=time.time(); checked=kept=quarantined=0; reasons={}
        with self._lock, closing(self._connect()) as conn:
            # Scope leakage is repairable relationship state, never a reason to
            # reconstruct the normalized catalog. Quarantine any collection/non-
            # GAME asset that was historically attached to an event.
            leaks=conn.execute("""SELECT em.canonical_event_key,em.asset_key,e.league,e.event_date
              FROM history_event_media em JOIN history_catalog_event e ON e.canonical_event_key=em.canonical_event_key
              JOIN history_source_media s ON s.asset_key=em.asset_key
              WHERE em.association_state='ASSIGNED' AND s.scope<>'GAME'""").fetchall()
            for leak in leaks:
                checked+=1; quarantined+=1; reason='NON_GAME_SCOPE_EVENT_LINK'; reasons[reason]=reasons.get(reason,0)+1
                conn.execute("UPDATE history_event_media SET association_state='QUARANTINED',association_confidence=0,association_method=?,association_evidence='source scope is not GAME',matcher_version=?,updated_at=? WHERE canonical_event_key=? AND asset_key=?",(reason,target,now,leak["canonical_event_key"],leak["asset_key"]))
                conn.execute("INSERT INTO history_assignment_review(asset_key,league,event_date,proposed_event_key,state,reason,evidence_json,classifier_version,matcher_version,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(asset_key,proposed_event_key,reason) DO UPDATE SET state=excluded.state,matcher_version=excluded.matcher_version,updated_at=excluded.updated_at",(leak["asset_key"],leak["league"],leak["event_date"],leak["canonical_event_key"],QUARANTINED,reason,'{}',MEDIA_CLASSIFIER_VERSION,target,now,now))
            rows=conn.execute("""SELECT em.canonical_event_key,em.asset_key,e.league,e.event_date,e.event_json,s.asset_json,s.scope
              FROM history_event_media em JOIN history_catalog_event e ON e.canonical_event_key=em.canonical_event_key
              JOIN history_source_media s ON s.asset_key=em.asset_key WHERE s.scope='GAME'""").fetchall()
            for row in rows:
                checked+=1; event=self._load_obj(row["event_json"]); item=self._load_obj(row["asset_json"])
                away,home=team_name(event,"away"),team_name(event,"home")
                item=annotate_media_scope(strip_classifier_fields(item),league=row["league"],date=row["event_date"],away=away,home=home)
                ev=match_event(item,event,league=row["league"],date=row["event_date"]); state=str(ev.get("associationState") or QUARANTINED)
                # A source asset can have multiple stale candidate links. Do not let a
                # failed candidate reclassify the shared source as OTHER while another
                # canonical event still proves it is GAME media. This preserves the
                # one-asset/one-game repair invariant and still demotes true postgame
                # / reaction programs once no valid GAME association survives.
                other_assigned=conn.execute("SELECT 1 FROM history_event_media WHERE asset_key=? AND canonical_event_key<>? AND association_state='ASSIGNED' LIMIT 1",(row["asset_key"],row["canonical_event_key"])).fetchone()
                if state==ASSIGNED or not other_assigned:
                    conn.execute("UPDATE history_source_media SET scope=?,intent=?,scope_confidence=?,scope_reason=?,intent_confidence=?,intent_reason=?,classifier_version=?,asset_json=?,updated_at=? WHERE asset_key=?",(str(item.get("mediaScope") or "OTHER"),str(item.get("mediaIntent") or "OTHER"),float(item.get("mediaScopeConfidence") or 0),str(item.get("mediaScopeReason") or ""),float(item.get("mediaIntentConfidence") or 0),str(item.get("mediaIntentReason") or ""),MEDIA_CLASSIFIER_VERSION,self._dump_obj(item),now,row["asset_key"]))
                method=str(ev.get("associationMethod") or "UNPROVEN_GAME_ASSOCIATION"); reasons[method]=reasons.get(method,0)+1
                if state==ASSIGNED: kept+=1
                else:
                    quarantined+=1
                    conn.execute("INSERT INTO history_assignment_review(asset_key,league,event_date,proposed_event_key,state,reason,evidence_json,classifier_version,matcher_version,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(asset_key,proposed_event_key,reason) DO UPDATE SET state=excluded.state,evidence_json=excluded.evidence_json,matcher_version=excluded.matcher_version,updated_at=excluded.updated_at",(row["asset_key"],row["league"],row["event_date"],row["canonical_event_key"],QUARANTINED,method,self._dump_obj(ev),MEDIA_CLASSIFIER_VERSION,target,now,now))
                conn.execute("UPDATE history_event_media SET association_state=?,association_confidence=?,association_method=?,association_evidence=?,matcher_version=?,updated_at=? WHERE canonical_event_key=? AND asset_key=?",(state,float(ev.get("associationConfidence") or 0),method,str(ev.get("associationEvidence") or "")[:2000],target,now,row["canonical_event_key"],row["asset_key"]))
            # Enforce global one-asset/one-game invariant after revalidation.
            conflicts=conn.execute("SELECT asset_key,COUNT(DISTINCT canonical_event_key) n FROM history_event_media WHERE association_state='ASSIGNED' GROUP BY asset_key HAVING n>1").fetchall()
            conflict_assets=0
            for c in conflicts:
                conflict_assets+=1; asset=str(c["asset_key"]); quarantined_links=conn.execute("SELECT COUNT(*) FROM history_event_media WHERE asset_key=? AND association_state='ASSIGNED'",(asset,)).fetchone()[0]
                quarantined+=int(quarantined_links or 0); kept-=int(quarantined_links or 0)
                conn.execute("UPDATE history_event_media SET association_state='QUARANTINED',association_confidence=0,association_method='CROSS_EVENT_ASSET_CONFLICT',association_evidence='multiple canonical games survived revalidation',matcher_version=?,updated_at=? WHERE asset_key=? AND association_state='ASSIGNED'",(target,now,asset))
                conn.execute("UPDATE history_source_media SET catalog_state='QUARANTINED',quarantine_reason='CROSS_EVENT_ASSET_CONFLICT',updated_at=? WHERE asset_key=?",(now,asset))
            # Recompute source state from surviving relationships/collections.
            conn.execute("""UPDATE history_source_media SET catalog_state=CASE
                WHEN EXISTS(SELECT 1 FROM history_event_media em WHERE em.asset_key=history_source_media.asset_key AND em.association_state='ASSIGNED') THEN 'ASSIGNED'
                WHEN EXISTS(SELECT 1 FROM history_collection_media cm WHERE cm.asset_key=history_source_media.asset_key) THEN 'ASSIGNED'
                WHEN EXISTS(SELECT 1 FROM history_event_media em WHERE em.asset_key=history_source_media.asset_key AND em.association_state='QUARANTINED') THEN 'QUARANTINED'
                ELSE 'UNASSIGNED' END,
                quarantine_reason=CASE WHEN EXISTS(SELECT 1 FROM history_event_media em WHERE em.asset_key=history_source_media.asset_key AND em.association_state='ASSIGNED') THEN '' ELSE quarantine_reason END,updated_at=?""",(now,))
            conn.execute("INSERT INTO history_catalog_meta(key,value,updated_at) VALUES('event_association_repair_version',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",(str(target),now)); conn.commit()
        return {"skipped":False,"matcherVersion":target,"checkedLinks":checked,"keptLinks":max(0,kept),"quarantinedLinks":quarantined,"reasons":reasons,**self.association_integrity_summary()}

    def repair_collection_associations(self, classifier_version=MEDIA_CLASSIFIER_VERSION, force=False):
        """Rebuild Silver relationships from SOURCE_MEDIA under the strict classifier.

        v4.2.2 treats collection membership as fully derived state.  Classifier
        upgrades therefore re-evaluate source assets in place, re-key daily/weekly
        periods, and discard stale collection links without touching event discovery,
        backfill progress, verification history, or the source asset itself.
        """
        target=int(classifier_version or MEDIA_CLASSIFIER_VERSION)
        marker=int(self.catalog_meta("collection_association_repair_version","0") or 0)
        if marker>=target and not force:
            return {"skipped":True,"classifierVersion":target,"checkedAssets":0,"keptAssets":0,"removedLinks":0,"createdLinks":0,"reasons":{}}
        now=time.time(); checked=kept=created=0; reasons={}
        with self._lock, closing(self._connect()) as conn:
            old_links=conn.execute("""SELECT cm.collection_key,cm.asset_key,c.scope,c.league,c.period_key,c.collection_kind,
                s.provider,s.provider_media_id,s.canonical_url,s.title,s.duration_seconds,s.published_at,s.channel_id,s.channel_name,
                s.validation_state,s.runtime_state,s.asset_json
              FROM history_collection_media cm JOIN history_collection c ON c.collection_key=cm.collection_key
              JOIN history_source_media s ON s.asset_key=cm.asset_key""").fetchall()
            removed_links=len(old_links)
            # Keep one candidate per asset/league.  Multiple old periods are precisely
            # the smearing condition this repair is designed to collapse.
            candidates={}
            for row in old_links:
                candidates[(str(row["asset_key"]),str(row["league"] or "").upper())]=row
            # Also reconsider source rows previously classified as collection media even
            # if an earlier repair had already removed their stale relationship.
            extra=conn.execute("SELECT * FROM history_source_media WHERE scope IN ('DAY_LEAGUE','WEEK_LEAGUE','ROUND_LEAGUE','SEASON_LEAGUE')").fetchall()
            for row in extra:
                raw=self._load_obj(row["asset_json"]); league=str(raw.get("league") or raw.get("sourceLeague") or "").upper()
                if league and (str(row["asset_key"]),league) not in candidates:
                    candidates[(str(row["asset_key"]),league)]=row

            conn.execute("UPDATE history_media_segment SET collection_key=NULL WHERE collection_key IS NOT NULL")
            conn.execute("DELETE FROM history_collection_media")
            conn.execute("DELETE FROM history_collection")

            for (asset_key,league),row in candidates.items():
                checked+=1
                raw=self._load_obj(row["asset_json"])
                # Backfill normalized columns into the JSON candidate when older source
                # rows did not persist all provenance fields in asset_json.
                for key,col in (("provider","provider"),("providerMediaId","provider_media_id"),("title","title"),("publishedAt","published_at"),("channelId","channel_id"),("channelName","channel_name")):
                    try:
                        if not raw.get(key) and row[col] not in (None,""): raw[key]=row[col]
                    except Exception:
                        pass
                try:
                    if not raw.get("durationSeconds") and row["duration_seconds"]: raw["durationSeconds"]=float(row["duration_seconds"] or 0)
                except Exception:
                    pass
                raw["league"]=league
                source_date=str(raw.get("date") or raw.get("sourceDate") or raw.get("publishedAt") or "")[:10]
                decision=silver_eligibility(raw,league=league,date=source_date)
                annotated=annotate_media_scope(strip_classifier_fields(raw),league=league,date=source_date)
                # Update classifier/source-authority truth regardless of Silver eligibility.
                conn.execute("""UPDATE history_source_media SET scope=?,intent=?,scope_confidence=?,scope_reason=?,intent_confidence=?,intent_reason=?,
                    classifier_version=?,asset_json=?,updated_at=? WHERE asset_key=?""",(
                    str(annotated.get("mediaScope") or "OTHER"),str(annotated.get("mediaIntent") or "OTHER"),
                    float(annotated.get("mediaScopeConfidence") or 0),str(annotated.get("mediaScopeReason") or ""),
                    float(annotated.get("mediaIntentConfidence") or 0),str(annotated.get("mediaIntentReason") or ""),
                    target,self._dump_obj(annotated),now,asset_key))
                if not decision.get("eligible"):
                    reason=str(decision.get("reason") or "SILVER_PROMOTION_REJECTED"); reasons[reason]=reasons.get(reason,0)+1
                    continue
                scope=str(decision["scope"]); period=str(decision["periodKey"]); kind=str(decision["collectionKind"]); ckey=self._collection_key(scope,league,period,kind)
                authority=str(decision.get("sourceAuthority") or "UNKNOWN")
                rank=(450 if kind=="DAILY_RECAP" else 445 if kind in ("BEST_GOALS","BEST_SAVES") else 440 if kind=="SCORING_ROUNDUP" else 400 if kind=="TOP_PLAYS" else 350) + (100 if authority=="LEAGUE_OFFICIAL" else 25 if authority=="TRUSTED_BROADCAST" else 0)
                conn.execute("""INSERT INTO history_collection(collection_key,scope,league,period_key,collection_kind,title,metadata_json,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(collection_key) DO UPDATE SET title=excluded.title,metadata_json=excluded.metadata_json,updated_at=excluded.updated_at""",
                    (ckey,scope,league,period,kind,f"{league} {period} {kind.replace('_',' ').title()}",self._dump_obj({"classifierVersion":target,"sourceAuthorityPreferred":True}),now,now))
                confidence=min(float(decision.get("scopeConfidence") or 0),float(decision.get("sourceAuthorityConfidence") or 0))
                method=str(decision.get("scopeReason") or "STRICT_SILVER_CLASSIFIER")
                evidence=f"period={period}; authority={authority}; authorityReason={decision.get('sourceAuthorityReason')}; promotion={decision.get('reason')}"
                conn.execute("""INSERT INTO history_collection_media(collection_key,asset_key,association_confidence,association_method,association_evidence,classifier_version,rank_hint,first_associated_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?)""",(ckey,asset_key,confidence,method,evidence,target,rank,now,now))
                kept+=1; created+=1

            # Empty/no-longer-Silver assets stay in SOURCE_MEDIA.  Recompute catalog state
            # from surviving event/collection truth and preserve event quarantine where relevant.
            conn.execute("""UPDATE history_source_media SET catalog_state=CASE
                WHEN EXISTS(SELECT 1 FROM history_event_media em WHERE em.asset_key=history_source_media.asset_key AND em.association_state='ASSIGNED') THEN 'ASSIGNED'
                WHEN EXISTS(SELECT 1 FROM history_collection_media cm WHERE cm.asset_key=history_source_media.asset_key) THEN 'ASSIGNED'
                WHEN EXISTS(SELECT 1 FROM history_event_media em WHERE em.asset_key=history_source_media.asset_key AND em.association_state='QUARANTINED') THEN 'QUARANTINED'
                ELSE 'UNASSIGNED' END,
                quarantine_reason=CASE WHEN EXISTS(SELECT 1 FROM history_event_media em WHERE em.asset_key=history_source_media.asset_key AND em.association_state='QUARANTINED')
                    AND NOT EXISTS(SELECT 1 FROM history_event_media em WHERE em.asset_key=history_source_media.asset_key AND em.association_state='ASSIGNED')
                    AND NOT EXISTS(SELECT 1 FROM history_collection_media cm WHERE cm.asset_key=history_source_media.asset_key)
                    THEN quarantine_reason ELSE '' END,updated_at=?""",(now,))
            conn.execute("INSERT INTO history_catalog_meta(key,value,updated_at) VALUES('collection_association_repair_version',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",(str(target),now))
            conn.commit()
        return {"skipped":False,"classifierVersion":target,"checkedAssets":checked,"keptAssets":kept,"removedLinks":removed_links,"createdLinks":created,"reasons":reasons}

    def repair_relationships(self, force=False, force_event=False, force_collection=False):
        # Keep the historical ``force=True`` behavior for explicit maintenance,
        # but allow startup/deploy callers to repair only the relationship family
        # that actually drifted.  A collection-only leak must not force a full
        # event-link revalidation across tens of thousands of GAME associations.
        event=self.repair_event_associations(force=bool(force or force_event))
        collection=self.repair_collection_associations(force=bool(force or force_collection))
        integrity=self.catalog_integrity()
        relationship_keys=("silverGameLeaks","collectionGameLeaks","lowConfidenceAssigned","crossEventAssignedAssets","lowConfidenceCollectionLinks")
        issues={k:int(integrity.get(k) or 0) for k in relationship_keys if int(integrity.get(k) or 0)>0}
        return {"event":event,"collection":collection,"integrity":integrity,"issues":issues,"ok":not bool(issues)}

    def media_objective_summary(self):
        """Persisted v4.2.2 objective/category counts for operator audit."""
        out={"nflQuickGames":0,"nflExtendedGames":0,"nflBothGames":0,"nflGreenWithoutPurple":0,"nflMissingQuick":0,"nflMissingExtended":0,
             "mlsSnapshots":0,"mlsMatchHighlights":0,"mlsSnapshotGames":0,"mlsHighlightGames":0,"mlsBothGames":0,"mlsMissingSnapshot":0,"mlsMissingHighlights":0,
             "eplQuickGames":0,"eplExtendedGames":0,"eplBothGames":0,"eplMissingQuick":0,"eplMissingExtended":0,
             "bestGoalsCollections":0,"bestGoalsAssets":0,"bestSavesCollections":0,"bestSavesAssets":0}
        with closing(self._read_connect()) as conn:
            def event_flags(league,quick_sql,extended_sql):
                rows=conn.execute(f"""SELECT e.canonical_event_key,
                  MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND ({quick_sql}) THEN 1 ELSE 0 END) has_quick,
                  MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND ({extended_sql}) THEN 1 ELSE 0 END) has_extended
                  FROM history_catalog_event e LEFT JOIN history_event_media em ON em.canonical_event_key=e.canonical_event_key LEFT JOIN history_source_media s ON s.asset_key=em.asset_key
                  WHERE e.league=? GROUP BY e.canonical_event_key""",(league,)).fetchall()
                return rows
            flags=event_flags('NFL',"json_extract(s.asset_json,'$.recapTier')='green'","json_extract(s.asset_json,'$.recapTier')='extended'")
            out['nflQuickGames']=sum(1 for r in flags if r['has_quick']); out['nflExtendedGames']=sum(1 for r in flags if r['has_extended']); out['nflBothGames']=sum(1 for r in flags if r['has_quick'] and r['has_extended'])
            out['nflGreenWithoutPurple']=sum(1 for r in flags if r['has_quick'] and not r['has_extended']); out['nflMissingQuick']=sum(1 for r in flags if not r['has_quick']); out['nflMissingExtended']=sum(1 for r in flags if not r['has_extended'])
            src=conn.execute("""SELECT
              SUM(CASE WHEN json_extract(s.asset_json,'$.sourceType')='official-mls-match-snapshot' THEN 1 ELSE 0 END) snapshots,
              SUM(CASE WHEN json_extract(s.asset_json,'$.sourceType')='official-mls-match-highlights' THEN 1 ELSE 0 END) highlights
              FROM history_source_media s""").fetchone()
            out['mlsSnapshots']=int(src['snapshots'] or 0); out['mlsMatchHighlights']=int(src['highlights'] or 0)
            flags=event_flags('MLS',"json_extract(s.asset_json,'$.sourceType')='official-mls-match-snapshot'","json_extract(s.asset_json,'$.sourceType')='official-mls-match-highlights'")
            out['mlsSnapshotGames']=sum(1 for r in flags if r['has_quick']); out['mlsHighlightGames']=sum(1 for r in flags if r['has_extended']); out['mlsBothGames']=sum(1 for r in flags if r['has_quick'] and r['has_extended']); out['mlsMissingSnapshot']=sum(1 for r in flags if not r['has_quick']); out['mlsMissingHighlights']=sum(1 for r in flags if not r['has_extended'])
            flags=event_flags('EPL',"json_extract(s.asset_json,'$.recapTier')='green' AND json_extract(s.asset_json,'$.sourceType') IN ('official-premierleague-match-highlights','official-premierleague-youtube-highlights')","json_extract(s.asset_json,'$.recapTier')='extended' AND json_extract(s.asset_json,'$.sourceType') IN ('trusted-nbc-epl-extended','official-premierleague-youtube-highlights','trusted-nbc-epl-youtube-highlights')")
            out['eplQuickGames']=sum(1 for r in flags if r['has_quick']); out['eplExtendedGames']=sum(1 for r in flags if r['has_extended']); out['eplBothGames']=sum(1 for r in flags if r['has_quick'] and r['has_extended']); out['eplMissingQuick']=sum(1 for r in flags if not r['has_quick']); out['eplMissingExtended']=sum(1 for r in flags if not r['has_extended'])
            for kind,prefix in (("BEST_GOALS","bestGoals"),("BEST_SAVES","bestSaves")):
                r=conn.execute("""SELECT COUNT(DISTINCT c.collection_key) collections,COUNT(cm.asset_key) assets FROM history_collection c LEFT JOIN history_collection_media cm ON cm.collection_key=c.collection_key WHERE c.collection_kind=?""",(kind,)).fetchone()
                out[prefix+'Collections']=int(r['collections'] or 0); out[prefix+'Assets']=int(r['assets'] or 0)
        return out

    def association_integrity_summary(self):
        with closing(self._read_connect()) as conn:
            assigned=int(conn.execute("SELECT COUNT(*) FROM history_event_media WHERE association_state='ASSIGNED'").fetchone()[0] or 0)
            quarantined=int(conn.execute("SELECT COUNT(*) FROM history_event_media WHERE association_state='QUARANTINED'").fetchone()[0] or 0)
            cross=int(conn.execute("SELECT COUNT(*) FROM (SELECT asset_key FROM history_event_media WHERE association_state='ASSIGNED' GROUP BY asset_key HAVING COUNT(DISTINCT canonical_event_key)>1)").fetchone()[0] or 0)
            counts={r[0]:int(r[1] or 0) for r in conn.execute("SELECT association_method,COUNT(*) FROM history_event_media WHERE association_state='QUARANTINED' GROUP BY association_method").fetchall()}
        quarantine_reasons={k:v for k,v in sorted(counts.items(),key=lambda kv:(-int(kv[1]),str(kv[0]))) if k}
        return {"assignedLinks":assigned,"quarantinedLinks":quarantined,"crossEventAssets":cross,"activeCrossEventConflicts":cross,
                "multiEventCandidateEncounters":counts.get('MULTI_EVENT_CANDIDATE_ENCOUNTER',0),
                "teamMismatch":counts.get('TITLE_TEAM_PAIR_CONFLICT',0)+counts.get('TEAM_FIELD_CONFLICT',0),"dateMismatch":counts.get('DATE_MISMATCH',0),"seasonMismatch":counts.get('SEASON_MISMATCH',0),
                "crossEventQuarantined":counts.get('CROSS_EVENT_ASSET_CONFLICT',0),"quarantineReasons":quarantine_reasons}

    @staticmethod
    def _hydrate_asset(row):
        item=HistoryRepository._load_obj(row["asset_json"]); item["assetKey"]=row["asset_key"]
        item["mediaScope"]=row["scope"]; item["mediaIntent"]=row["intent"]; item["mediaScopeConfidence"]=float(row["scope_confidence"] or 0)
        item["mediaScopeReason"]=row["scope_reason"]; item["mediaIntentConfidence"]=float(row["intent_confidence"] or 0); item["mediaIntentReason"]=row["intent_reason"]; item["mediaClassifierVersion"]=int(row["classifier_version"] or 0)
        item["validationState"]=row["validation_state"]; item["historyVerifiedAt"]=float(row["verified_at"] or 0); runtime=str(row["runtime_state"] or "UNKNOWN").upper()
        item["runtimeCatalogState"]=runtime
        if runtime=="FAILED": item["runtimeState"]="failed"; item["verifiedPlayable"]=False; item["runtimeFailureReason"]=row["runtime_failure_reason"] or ""
        elif runtime=="PLAYED": item["runtimeState"]="playing-confirmed"; item["verifiedPlayable"]=True
        return item

    def event_media(self, date, league, event_id, include_failed=True):
        key=self.canonical_event_key(league,event_id)
        with closing(self._read_connect()) as conn:
            rows=conn.execute("""SELECT s.*,em.association_confidence,em.association_method,em.association_evidence,em.matcher_version
              FROM history_event_media em INDEXED BY idx_event_media_event CROSS JOIN history_source_media s ON s.asset_key=em.asset_key
              WHERE em.canonical_event_key=? AND em.association_state='ASSIGNED' AND s.scope='GAME'
              ORDER BY s.verified_at DESC,s.updated_at DESC""",(key,)).fetchall()
        out=[]
        for row in rows:
            item=self._hydrate_asset(row)
            if str(row["runtime_state"] or "").upper()=="FAILED" and not include_failed: continue
            item["associationConfidence"]=float(row["association_confidence"] or 0); item["associationMethod"]=row["association_method"]
            item["associationEvidence"]=row["association_evidence"]; item["eventMatcherVersion"]=int(row["matcher_version"] or 0); item["canonicalEventKey"]=key
            out.append(item)
        return out

    def ribbon_media_for_date(self, date, leagues=None, include_failed=False):
        """Bulk exact-event GAME media for one historical ribbon date.

        v4.2.2 performed one ``event_media`` query per score card (the classic
        N+1 pattern).  This v4.2.2 path resolves every assigned source asset for
        the requested day in a single SQLite read and groups the hydrated rows by
        canonical event key in memory.
        """
        date=str(date or "")[:10]
        selected=[str(x or "").upper() for x in (leagues or []) if str(x or "").strip()]
        clauses=["e.event_date=?", "em.association_state='ASSIGNED'", "s.scope='GAME'"]
        params=[date]
        if selected:
            placeholders=','.join('?' for _ in selected)
            clauses.append(f"e.league IN ({placeholders})"); params.extend(selected)
        if not include_failed:
            clauses.append("UPPER(COALESCE(s.runtime_state,''))<>'FAILED'")
        sql=f"""SELECT e.canonical_event_key,e.league,e.event_id,s.*,
              em.association_confidence,em.association_method,em.association_evidence,em.matcher_version
              FROM history_catalog_event e INDEXED BY idx_catalog_event_date
              CROSS JOIN history_event_media em INDEXED BY idx_event_media_event ON em.canonical_event_key=e.canonical_event_key
              CROSS JOIN history_source_media s ON s.asset_key=em.asset_key
              WHERE {' AND '.join(clauses)}
              ORDER BY e.canonical_event_key,s.verified_at DESC,s.updated_at DESC"""
        with closing(self._read_connect()) as conn:
            rows=conn.execute(sql,params).fetchall()
        out={}
        for row in rows:
            key=str(row["canonical_event_key"] or "")
            if not key: continue
            item=self._hydrate_asset(row)
            item["associationConfidence"]=float(row["association_confidence"] or 0)
            item["associationMethod"]=row["association_method"]
            item["associationEvidence"]=row["association_evidence"]
            item["eventMatcherVersion"]=int(row["matcher_version"] or 0)
            item["canonicalEventKey"]=key
            item.setdefault("matchId",str(row["event_id"] or ""))
            item.setdefault("scoreEventId",str(row["event_id"] or ""))
            out.setdefault(key,[]).append(item)
        return out

    def event_media_link_status(self, league, event_id, asset_key):
        """Return the persisted relationship state for one source asset/event pair."""
        key=self.canonical_event_key(league,event_id); asset_key=str(asset_key or "")
        if not key or not asset_key: return None
        with closing(self._read_connect()) as conn:
            row=conn.execute("""SELECT em.association_state,em.association_confidence,em.association_method,em.association_evidence,em.matcher_version,
                s.catalog_state,s.quarantine_reason,s.validation_state,s.runtime_state
              FROM history_event_media em JOIN history_source_media s ON s.asset_key=em.asset_key
              WHERE em.canonical_event_key=? AND em.asset_key=?""",(key,asset_key)).fetchone()
        if not row: return None
        return {"associationState":row["association_state"],"associationConfidence":float(row["association_confidence"] or 0),
                "associationMethod":row["association_method"] or "","associationEvidence":row["association_evidence"] or "",
                "matcherVersion":int(row["matcher_version"] or 0),"catalogState":row["catalog_state"] or "",
                "quarantineReason":row["quarantine_reason"] or "","validationState":row["validation_state"] or "",
                "runtimeState":row["runtime_state"] or ""}

    def record_runtime(self, date, league, event_id, asset_key, *, success=False, reason=""):
        asset_key=str(asset_key or ""); key=self.canonical_event_key(league,event_id)
        if not asset_key: return False
        now=time.time(); state="PLAYED" if success else "FAILED"
        with self._lock, closing(self._connect()) as conn:
            linked=conn.execute("SELECT 1 FROM history_event_media WHERE canonical_event_key=? AND asset_key=? AND association_state='ASSIGNED'",(key,asset_key)).fetchone()
            if not linked: return False
            row=conn.execute("SELECT asset_json FROM history_source_media WHERE asset_key=?",(asset_key,)).fetchone()
            if not row: return False
            item=self._load_obj(row["asset_json"])
            if success: item["runtimeState"]="playing-confirmed"; item["verifiedPlayable"]=True
            else: item["runtimeState"]="failed"; item["verifiedPlayable"]=False; item["runtimeFailureReason"]=str(reason or "")[:500]
            conn.execute("""UPDATE history_source_media SET asset_json=?,runtime_state=?,runtime_success_at=CASE WHEN ? THEN ? ELSE runtime_success_at END,
              runtime_failure_at=CASE WHEN ? THEN runtime_failure_at ELSE ? END,runtime_failure_reason=CASE WHEN ? THEN '' ELSE ? END,updated_at=? WHERE asset_key=?""",
              (self._dump_obj(item),state,1 if success else 0,now,1 if success else 0,now,1 if success else 0,str(reason or "")[:500],now,asset_key))
            conn.execute("INSERT INTO history_media_verification(asset_key,verification_type,state,reason,details_json,verified_at,verification_version) VALUES(?,?,?,?,?,?,?)",
              (asset_key,"RUNTIME",state,str(reason or "")[:1000],"{}",now,VERIFICATION_VERSION)); conn.commit()
        return True

    def record_verification(self, asset_key, verification_type, state, *, reason="", details=None, verified_at=None):
        now=float(verified_at or time.time())
        with self._lock, closing(self._connect()) as conn:
            if not conn.execute("SELECT 1 FROM history_source_media WHERE asset_key=?",(asset_key,)).fetchone(): return False
            conn.execute("INSERT INTO history_media_verification(asset_key,verification_type,state,reason,details_json,verified_at,verification_version) VALUES(?,?,?,?,?,?,?)",
              (asset_key,str(verification_type or "UNKNOWN"),str(state or "UNKNOWN"),str(reason or "")[:1000],self._dump_obj(details),now,VERIFICATION_VERSION)); conn.commit()
        return True

    def record_discovery_attempt(self, league, event_id, *, source="", discovery_version=0, query_type="", query_text="", result_count=0, accepted_count=0,
                                 best_before="", best_after="", quota_cost=0, failure_reason="", details=None, attempted_at=None):
        key=self.canonical_event_key(league,event_id); now=float(attempted_at or time.time())
        with self._lock, closing(self._connect()) as conn:
            if not conn.execute("SELECT 1 FROM history_catalog_event WHERE canonical_event_key=?",(key,)).fetchone(): return False
            conn.execute("""INSERT INTO history_discovery_attempt(canonical_event_key,source,attempted_at,discovery_version,query_type,query_text,result_count,accepted_count,best_before,best_after,quota_cost,failure_reason,details_json)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",(key,str(source or ""),now,int(discovery_version or 0),str(query_type or ""),str(query_text or "")[:2000],int(result_count or 0),int(accepted_count or 0),str(best_before or ""),str(best_after or ""),float(quota_cost or 0),str(failure_reason or "")[:1000],self._dump_obj(details))); conn.commit()
        return True

    def add_segment(self, asset_key, *, segment_key="", league="", event_id="", collection_key="", start_seconds=0, end_seconds=0, title="", confidence=0, evidence="", extractor_version=1):
        if not segment_key:
            suffix=f"{league}:{event_id}" if event_id else str(collection_key or "segment")
            segment_key=f"{asset_key}:{suffix}:{float(start_seconds or 0):.3f}"
        event_key=self.canonical_event_key(league,event_id) if league and event_id else None; now=time.time()
        with self._lock, closing(self._connect()) as conn:
            if not conn.execute("SELECT 1 FROM history_source_media WHERE asset_key=?",(asset_key,)).fetchone(): return ""
            conn.execute("""INSERT INTO history_media_segment(segment_key,asset_key,canonical_event_key,collection_key,start_seconds,end_seconds,title,confidence,evidence,extractor_version,created_at,updated_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(segment_key) DO UPDATE SET start_seconds=excluded.start_seconds,end_seconds=excluded.end_seconds,title=excluded.title,confidence=excluded.confidence,evidence=excluded.evidence,extractor_version=excluded.extractor_version,updated_at=excluded.updated_at""",
              (segment_key,asset_key,event_key,collection_key or None,float(start_seconds or 0),float(end_seconds or 0),str(title or ""),float(confidence or 0),str(evidence or "")[:2000],int(extractor_version or 1),now,now)); conn.commit()
        return segment_key

    @staticmethod
    def _collection_key(scope,league,period_key,kind):
        return f"{str(scope).upper()}:{str(league).upper()}:{str(period_key)}:{str(kind).upper()}"

    def put_collection_media(self, scope, league, period_key, rows, *, collection_kind="ROUNDUP", return_stats=False):
        """Promote only strictly proven league-wide roundup assets into Silver.

        v4.2.2 keeps the legacy integer return by default, but can return precise
        idempotent telemetry so rule catch-up reports *new* assets/links rather than
        repeatedly calling rediscovered rows "accepted".
        """
        league=str(league or "").upper(); hint_period=str(period_key or ""); now=time.time(); count=0
        stats={"candidatesExamined":0,"qualifying":0,"newUniqueAssets":0,"existingAssetsReused":0,
               "newCollectionLinks":0,"duplicateLinksSuppressed":0,"rejected":0}
        with self._lock, closing(self._connect()) as conn:
            for raw in rows or []:
                if not isinstance(raw,dict): continue
                stats["candidatesExamined"]+=1
                base=strip_classifier_fields(dict(raw)); base.setdefault("league",league)
                source_date=str(base.get("date") or base.get("sourceDate") or hint_period)[:10]
                decision=silver_eligibility(base,league=league,date=source_date)
                annotated=annotate_media_scope(base,league=league,date=source_date)
                if not decision.get("eligible"):
                    stats["rejected"]+=1
                    self._upsert_source_media_conn(conn,annotated,league=league,date=source_date,catalog_state=None)
                    continue
                stats["qualifying"]+=1
                resolved_scope=str(decision["scope"]); resolved_period=str(decision["periodKey"]); kind=str(decision["collectionKind"]); ckey=self._collection_key(resolved_scope,league,resolved_period,kind)
                annotated["collectionTier"]="silver"; annotated["displayTier"]="silver"; annotated["collectionPeriodKey"]=resolved_period; annotated["collectionKind"]=kind
                predicted=self.asset_key_for(annotated)
                existed_asset=bool(predicted and conn.execute("SELECT 1 FROM history_source_media WHERE asset_key=?",(predicted,)).fetchone())
                asset_key=self._upsert_source_media_conn(conn,annotated,league=league,date=source_date,catalog_state=ASSIGNED)
                if not asset_key: continue
                if existed_asset: stats["existingAssetsReused"]+=1
                else: stats["newUniqueAssets"]+=1
                authority=str(decision.get("sourceAuthority") or "UNKNOWN")
                rank=(450 if kind=="DAILY_RECAP" else 445 if kind in ("BEST_GOALS","BEST_SAVES") else 440 if kind=="SCORING_ROUNDUP" else 400 if kind=="TOP_PLAYS" else 350) + (100 if authority=="LEAGUE_OFFICIAL" else 25 if authority=="TRUSTED_BROADCAST" else 0)
                conn.execute("""INSERT INTO history_collection(collection_key,scope,league,period_key,collection_kind,title,metadata_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(collection_key) DO UPDATE SET title=excluded.title,metadata_json=excluded.metadata_json,updated_at=excluded.updated_at""",
                    (ckey,resolved_scope,league,resolved_period,kind,f"{league} {resolved_period} {kind.replace('_',' ').title()}",self._dump_obj({"classifierVersion":MEDIA_CLASSIFIER_VERSION,"sourceAuthorityPreferred":True}),now,now))
                existed_link=bool(conn.execute("SELECT 1 FROM history_collection_media WHERE collection_key=? AND asset_key=?",(ckey,asset_key)).fetchone())
                confidence=min(float(decision.get("scopeConfidence") or 0),float(decision.get("sourceAuthorityConfidence") or 0))
                method=str(decision.get("scopeReason") or "STRICT_SILVER_CLASSIFIER")
                evidence=f"scope={resolved_scope}; kind={kind}; period={resolved_period}; authority={authority}; authorityReason={decision.get('sourceAuthorityReason')}"
                conn.execute("""INSERT INTO history_collection_media(collection_key,asset_key,association_confidence,association_method,association_evidence,classifier_version,rank_hint,first_associated_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(collection_key,asset_key) DO UPDATE SET association_confidence=excluded.association_confidence,association_method=excluded.association_method,association_evidence=excluded.association_evidence,classifier_version=excluded.classifier_version,rank_hint=excluded.rank_hint,updated_at=excluded.updated_at""",
                    (ckey,asset_key,confidence,method,evidence,MEDIA_CLASSIFIER_VERSION,rank,now,now)); count+=1
                if existed_link: stats["duplicateLinksSuppressed"]+=1
                else: stats["newCollectionLinks"]+=1
            conn.commit()
        return stats if return_stats else count

    def roundup_media(self, date, league=None):
        date=str(date or "")[:10]; league=str(league or "").upper()
        # v4.2.2: Silver is a latency-sensitive read. WAL/query_only means this
        # lookup never queues behind discovery writers or a database audit.
        with closing(self._read_connect()) as conn:
            league_sql=""
            if league and league!="ALL": league_sql=" AND c.league=?"
            # Day ribbon playback is date-scoped. WEEK_LEAGUE collections use league-
            # season identity and must never appear on a current day merely because a
            # historical video was re-discovered or re-published today. A dedicated
            # season-week resolver can surface them in the future weekly UI.
            params=[date];
            if league and league!="ALL": params.append(league)
            rows=conn.execute("""SELECT c.*,cm.rank_hint,s.* FROM history_collection c JOIN history_collection_media cm ON cm.collection_key=c.collection_key
              JOIN history_source_media s ON s.asset_key=cm.asset_key WHERE c.scope='DAY_LEAGUE' AND c.period_key=?"""+league_sql+
              " ORDER BY cm.rank_hint DESC,s.verified_at DESC,s.duration_seconds DESC",params).fetchall()
        out=[]; seen=set()
        for row in rows:
            if row["asset_key"] in seen: continue
            seen.add(row["asset_key"]); item=self._hydrate_asset(row)
            item["mediaScope"]=row["scope"]; item["collectionTier"]="silver"; item["displayTier"]="silver"; item["collectionKind"]=row["collection_kind"]
            item["collectionPeriodKey"]=row["period_key"]; item["collectionKey"]=row["collection_key"]
            # Normalized SQLite state is authoritative. A stale asset_json copy must
            # not make a verified Silver recap look disconnected/unplayable.
            has_transport=bool(str(item.get("youtubeId") or "").strip() or str(item.get("mediaUrl") or item.get("externalUrl") or "").strip())
            item["verifiedPlayable"]=bool(str(row["validation_state"] or "").upper()=="VERIFIED" and str(row["runtime_state"] or "").upper()!="FAILED" and has_transport)
            item["validationState"]=str(row["validation_state"] or "CANDIDATE").upper(); item["runtimeCatalogState"]=str(row["runtime_state"] or "UNKNOWN").upper()
            out.append(item)
        return out

    def put_media(self, date, league, rows, merge=True, *, event_id=None):
        """Retain the raw day cache. Normalize only the incoming assets.

        Direct discovery already knows the event. One association call owns
        source upsert, matching and quarantine in that case. A generic import
        may replay only the incoming rows with explicit canonical evidence.
        """
        date=str(date)[:10]; league=str(league).upper(); incoming=list(rows or [])
        now=time.time()
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if merge:
                saved=conn.execute("SELECT media_json FROM history_day WHERE date=? AND league=?",(date,league)).fetchone()
                current=self._load(saved[0]) if saved else []
                items=[]; pos={}; touched={}
                for collection in (current, incoming):
                    for item in collection:
                        if not isinstance(item,dict): continue
                        key=self.asset_key_for(item) or self._dump_obj(item)
                        if key in pos: items[pos[key]].update(item)
                        else: pos[key]=len(items); items.append(dict(item))
                        if collection is incoming: touched[key]=None
                changed=[items[pos[key]] for key in touched]
            else:
                items=changed=incoming
            conn.execute("INSERT INTO history_day(date,league,media_json,media_saved_at) VALUES(?,?,?,?) ON CONFLICT(date,league) DO UPDATE SET media_json=excluded.media_json,media_saved_at=excluded.media_saved_at",(date,league,self._dump(items),now))
            if not event_id:
                for item in changed:
                    self._upsert_source_media_conn(conn,item,league=league,date=date)
            conn.commit()
        if event_id:
            # Never infer a direct assignment from the merged day cache.
            self.put_event_media(date,league,event_id,incoming)
            return now
        grouped={}
        for item in changed:
            ckey=str((item or {}).get("canonicalEventKey") or "")
            if ckey.startswith(league+":"):
                grouped.setdefault(ckey.split(":",1)[1],[]).append(item)
        for event_id,event_items in grouped.items(): self.put_event_media(date,league,event_id,event_items)
        return now

    def put_discovery(self, date, league, state, merge=True):
        date=str(date)[:10]; league=str(league).upper(); value=dict(state or {})
        now=time.time()
        with self._lock, closing(self._connect()) as conn:
            if merge:
                conn.execute("BEGIN IMMEDIATE")
                row=conn.execute("SELECT discovery_json FROM history_day WHERE date=? AND league=?",(date,league)).fetchone()
                current=self._load_obj(row[0]) if row else {}
                merged=dict(current); merged.update(value)
                for key in ("deepSearchedEventIds","noQuotaSearchedEventIds"):
                    if key in current or key in value: merged[key]=list(dict.fromkeys([*(current.get(key) or []),*(value.get(key) or [])]))
                value=merged
            conn.execute("INSERT INTO history_day(date,league,discovery_json,discovery_saved_at) VALUES(?,?,?,?) ON CONFLICT(date,league) DO UPDATE SET discovery_json=excluded.discovery_json,discovery_saved_at=excluded.discovery_saved_at",(date,league,self._dump_obj(value),now))
            conn.commit()
        return now

    def scoreboards(self, date, league=None):
        """One bounded day read. Never pull day-sized legacy media blobs into memory."""
        params=[str(date)[:10]]
        query="SELECT league,scores_json,scores_saved_at FROM history_day WHERE date=?"
        if league:
            query+=" AND league=?"
            params.append(str(league).upper())
        with closing(self._read_connect()) as conn:
            return {r["league"]: {"scores":self._load(r["scores_json"]),
                                  "scoresSavedAt":float(r["scores_saved_at"] or 0)}
                    for r in conn.execute(query,params)}

    def _catalog_media_for_league(self, date, league):
        date=str(date)[:10]; league=str(league).upper()
        with closing(self._read_connect()) as conn:
            rows=conn.execute("""SELECT DISTINCT s.*,em.association_confidence,em.association_method,em.association_evidence,em.matcher_version,e.canonical_event_key
              FROM history_catalog_event e INDEXED BY idx_catalog_event_date CROSS JOIN history_event_media em INDEXED BY idx_event_media_event ON em.canonical_event_key=e.canonical_event_key
              CROSS JOIN history_source_media s ON s.asset_key=em.asset_key
              WHERE e.event_date=? AND e.league=? AND em.association_state='ASSIGNED' AND s.scope='GAME' ORDER BY e.canonical_event_key,s.verified_at DESC""",(date,league)).fetchall()
        out=[]
        for row in rows:
            item=self._hydrate_asset(row); item["canonicalEventKey"]=row["canonical_event_key"]
            event_id=str(row["canonical_event_key"]).split(":",1)[1]; item.setdefault("matchId",event_id); item.setdefault("scoreEventId",event_id); out.append(item)
        return out

    def get_league(self, date, league, prefer_catalog=True):
        date=str(date)[:10]; league=str(league).upper()
        with closing(self._read_connect()) as conn:
            columns="date,league,scores_json,discovery_json,scores_saved_at,media_saved_at,discovery_saved_at"
            columns+=",NULL AS media_json" if prefer_catalog else ",media_json"
            row=conn.execute("SELECT "+columns+" FROM history_day WHERE date=? AND league=?",(date,league)).fetchone()
        if not row:
            base={"date":date,"league":league,"scores":[],"media":[],"discovery":{},"scoresSavedAt":0,"mediaSavedAt":0,"discoverySavedAt":0}
        else:
            base={"date":row["date"],"league":row["league"],"scores":self._load(row["scores_json"]),"media":self._load(row["media_json"]),"discovery":self._load_obj(row["discovery_json"]),
                "scoresSavedAt":float(row["scores_saved_at"] or 0),"mediaSavedAt":float(row["media_saved_at"] or 0),"discoverySavedAt":float(row["discovery_saved_at"] or 0)}
        if prefer_catalog:
            base["media"]=self._catalog_media_for_league(date,league)
        return base

    def get_day(self, date):
        date=str(date)[:10]
        with closing(self._read_connect()) as conn:
            names=[r[0] for r in conn.execute("SELECT league FROM history_day WHERE date=? UNION SELECT league FROM history_catalog_event WHERE event_date=? ORDER BY league",(date,date)).fetchall()]
        leagues={}
        for league in names:
            row=self.get_league(date,league,prefer_catalog=True); leagues[league]={k:v for k,v in row.items() if k not in ("date","league")}
        return {"date":date,"leagues":leagues,"roundups":self.roundup_media(date)}

    def has_scores(self, date, league): return bool(self.get_league(date,league,prefer_catalog=False).get("scoresSavedAt"))

    def event_state_map_for_date(self, date):
        """Bulk canonical event/discovery state for one calendar day.

        Historical discovery status used to perform one ``get_event`` SQLite query
        for every final game.  This date-scoped map removes that N+1 read pattern.
        """
        date=str(date or "")[:10]
        with closing(self._read_connect()) as conn:
            rows=conn.execute("""SELECT canonical_event_key,league,event_id,event_date,event_json,discovery_state,discovery_json,
              last_discovery_at,last_success_at,next_retry_at,last_error,updated_at,final_at
              FROM history_catalog_event WHERE event_date=?""",(date,)).fetchall()
        out={}
        for row in rows:
            out[str(row["canonical_event_key"])]={"date":row["event_date"],"league":row["league"],"eventId":row["event_id"],"canonicalEventKey":row["canonical_event_key"],"event":self._load_obj(row["event_json"]),"discoveryState":row["discovery_state"],"discovery":self._load_obj(row["discovery_json"]),"lastDiscoveryAt":float(row["last_discovery_at"] or 0),"finalAt":float(row["final_at"] or 0),"lastSuccessAt":float(row["last_success_at"] or 0),"nextRetryAt":float(row["next_retry_at"] or 0),"lastError":row["last_error"] or "","updatedAt":float(row["updated_at"] or 0)}
        return out

    def green_gap_events(self, *, current_discovery_version=0, now=None, limit=24, recent_cooldown=2*60*60, archive_cooldown=24*60*60, recent_cutoff=""):
        now=float(now or time.time()); current=int(current_discovery_version or 0); limit=max(1,min(200,int(limit or 24))); cutoff=str(recent_cutoff or time.strftime("%Y-%m-%d",time.gmtime(now-2*86400)))[:10]
        with closing(self._read_connect()) as conn:
            rows=conn.execute("""WITH flags AS (
                SELECT em.canonical_event_key,
                  SUM(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' THEN 1 ELSE 0 END) verified_count,
                  MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND json_extract(s.asset_json,'$.recapTier')='gold' THEN 1 ELSE 0 END) has_gold,
                  MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND json_extract(s.asset_json,'$.recapTier')='green' THEN 1 ELSE 0 END) has_green,
                  MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND json_extract(s.asset_json,'$.recapTier')='extended' THEN 1 ELSE 0 END) has_extended,
                  MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND COALESCE(json_extract(s.asset_json,'$.recapTier'),'blue')='blue' THEN 1 ELSE 0 END) has_blue
                FROM history_event_media em JOIN history_source_media s ON s.asset_key=em.asset_key GROUP BY em.canonical_event_key)
              SELECT e.*,COALESCE(f.verified_count,0) verified_count,COALESCE(f.has_gold,0) has_gold,COALESCE(f.has_green,0) has_green,COALESCE(f.has_extended,0) has_extended,COALESCE(f.has_blue,0) has_blue
              FROM history_catalog_event e LEFT JOIN flags f ON f.canonical_event_key=e.canonical_event_key
              WHERE COALESCE(f.has_gold,0)=0 AND COALESCE(f.has_green,0)=0
                AND (COALESCE(e.claim_expires_at,0)<=? OR COALESCE(e.claim_owner,'')='')
                AND (
                  COALESCE(CAST(json_extract(e.discovery_json,'$.discoveryVersion') AS INTEGER),0)<?
                  OR (e.next_retry_at<=? AND (e.last_discovery_at<=0 OR e.last_discovery_at <= ? - CASE WHEN e.event_date>=? THEN ? ELSE ? END))
                )
              ORDER BY CASE
                WHEN COALESCE(CAST(json_extract(e.discovery_json,'$.discoveryVersion') AS INTEGER),0)<? AND COALESCE(f.verified_count,0)=0 THEN -6
                WHEN COALESCE(CAST(json_extract(e.discovery_json,'$.discoveryVersion') AS INTEGER),0)<? AND COALESCE(f.has_blue,0)=1 THEN -5
                WHEN e.event_date>=? AND COALESCE(f.verified_count,0)=0 THEN -4
                WHEN e.event_date>=? AND COALESCE(f.has_blue,0)=1 THEN -3
                WHEN COALESCE(f.verified_count,0)=0 THEN -2 WHEN COALESCE(f.has_blue,0)=1 THEN -1
                WHEN e.event_date>=? AND COALESCE(f.has_extended,0)=1 THEN 0
                WHEN COALESCE(f.has_extended,0)=1 THEN 2 ELSE 3 END,
                e.event_date DESC,e.last_discovery_at ASC LIMIT ?""",(now,current,now,now,cutoff,float(recent_cooldown),float(archive_cooldown),current,current,cutoff,cutoff,cutoff,limit)).fetchall()
        out=[]
        for row in rows:
            best="blue" if row["has_blue"] else ("extended" if row["has_extended"] else "")
            out.append({"date":row["event_date"],"league":row["league"],"eventId":row["event_id"],"canonicalEventKey":row["canonical_event_key"],"event":self._load_obj(row["event_json"]),
                "discoveryState":row["discovery_state"],"discovery":self._load_obj(row["discovery_json"]),"nextRetryAt":float(row["next_retry_at"] or 0),"lastDiscoveryAt":float(row["last_discovery_at"] or 0),
                "verifiedCount":int(row["verified_count"] or 0),"hasBlue":bool(row["has_blue"]),"hasExtended":bool(row["has_extended"]),"bestTier":best or "none",
                "claimOwner":str(row["claim_owner"] or ""),"claimStartedAt":float(row["claim_started_at"] or 0),"claimExpiresAt":float(row["claim_expires_at"] or 0)})
        return out

    def green_gap_summary(self, *, current_discovery_version=0, now=None, recent_cooldown=2*60*60, archive_cooldown=24*60*60, recent_cutoff=""):
        """Summarize coverage gaps separately from optional Purple→Green work.

        Gold/Green/Purple (``extended``) are complete for *coverage*. Purple remains
        eligible for a later editorial quality upgrade, but it is not an open database
        coverage gap. Blue/None remain incomplete coverage.
        """
        now=float(now or time.time()); current=int(current_discovery_version or 0); cutoff=str(recent_cutoff or time.strftime("%Y-%m-%d",time.gmtime(now-2*86400)))[:10]
        with closing(self._read_connect()) as conn:
            rows=conn.execute("""SELECT e.canonical_event_key,e.event_date,e.discovery_state,e.discovery_json,e.last_discovery_at,e.next_retry_at,e.claim_owner,e.claim_started_at,e.claim_expires_at,
                SUM(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' THEN 1 ELSE 0 END) verified_count,
                MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND json_extract(s.asset_json,'$.recapTier')='gold' THEN 1 ELSE 0 END) has_gold,
                MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND json_extract(s.asset_json,'$.recapTier')='green' THEN 1 ELSE 0 END) has_green,
                MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND json_extract(s.asset_json,'$.recapTier')='extended' THEN 1 ELSE 0 END) has_extended,
                MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND COALESCE(json_extract(s.asset_json,'$.recapTier'),'blue')='blue' THEN 1 ELSE 0 END) has_blue
              FROM history_catalog_event e LEFT JOIN history_event_media em ON em.canonical_event_key=e.canonical_event_key LEFT JOIN history_source_media s ON s.asset_key=em.asset_key GROUP BY e.canonical_event_key""").fetchall()
        summary={"total":0,"due":0,"availableDue":0,"claimed":0,"recent":0,"recentNoMedia":0,"blueOnly":0,"purpleOnly":0,"qualityUpgradeDue":0,"workTotal":0,"workDue":0,
                 "unindexed":0,"searchedEmpty":0,"coverageComplete":0,"playablePartial":0,"candidateOnly":0,"staleVersion":0}
        for row in rows:
            disc=self._load_obj(row["discovery_json"]); version=int(disc.get("discoveryVersion") or 0); verified=int(row["verified_count"] or 0)
            has_green_or_gold=bool(row["has_gold"] or row["has_green"]); has_coverage=bool(has_green_or_gold or row["has_extended"]); recent=str(row["event_date"])>=cutoff
            coverage_gap=not has_coverage; quality_upgrade=bool(row["has_extended"] and not has_green_or_gold)
            if coverage_gap: summary["total"]+=1
            if not has_green_or_gold: summary["workTotal"]+=1
            if recent and coverage_gap: summary["recent"]+=1
            if recent and not verified: summary["recentNoMedia"]+=1
            if row["has_blue"] and not row["has_extended"] and not has_green_or_gold: summary["blueOnly"]+=1
            if quality_upgrade: summary["purpleOnly"]+=1
            if version<current: summary["staleVersion"]+=1
            state=str(row["discovery_state"] or "UNKNOWN").upper()
            # Index currency and coverage completeness are independent dimensions.
            # A verified Purple/Green/Gold package satisfies the watchability contract
            # even when the event still needs a current discovery-generation pass.
            if has_coverage: summary["coverageComplete"]+=1
            elif verified: summary["playablePartial"]+=1
            if version<current or state in {"","UNKNOWN"}: summary["unindexed"]+=1
            elif state=="SEARCHED_EMPTY" and not verified: summary["searchedEmpty"]+=1
            elif state=="CANDIDATE_ONLY" and not verified: summary["candidateOnly"]+=1
            cooldown=float(recent_cooldown if recent else archive_cooldown); stale=bool(version<current)
            due=stale or (float(row["next_retry_at"] or 0)<=now and (float(row["last_discovery_at"] or 0)<=0 or float(row["last_discovery_at"] or 0)<=now-cooldown))
            if not has_green_or_gold and due:
                summary["workDue"]+=1
                if quality_upgrade: summary["qualityUpgradeDue"]+=1
            if coverage_gap and due:
                summary["due"]+=1
                claimed=bool(str(row["claim_owner"] or "") and float(row["claim_expires_at"] or 0)>now)
                if claimed: summary["claimed"]+=1
                else: summary["availableDue"]+=1
        summary.update({
            "unindexedOrEmpty":summary["unindexed"]+summary["searchedEmpty"],"recentGaps":summary["recent"],
            "gaps":summary["total"],"due_now":summary["due"],"available_due":summary["availableDue"],
            "work_gaps":summary["workTotal"],"work_due":summary["workDue"],"quality_upgrade_due":summary["qualityUpgradeDue"],
            "recent_gaps":summary["recent"],"recent_no_media":summary["recentNoMedia"],"blue_only":summary["blueOnly"],"purple_only":summary["purpleOnly"],
            "stale_version":summary["staleVersion"],"searched_empty":summary["searchedEmpty"],"coverage_complete":summary["coverageComplete"],
            "playable_partial":summary["playablePartial"],"candidate_only":summary["candidateOnly"],"no_media":summary["unindexed"]+summary["searchedEmpty"],
        })
        return summary

    def mark_source_enrichment(self, league, event_id, source_key, source_version, state, *, accepted_count=0, best_before="", best_after="", coverage_upgraded=False, quality_upgraded=False, error="", retry_at=0, details=None, now=None):
        """Persist one provider-version enrichment result independently of Discovery vN.

        Source adapters evolve on their own cadence. Keeping this ledger separate from
        ``discovery_json`` lets a new NFL/NHL/EPL/MLS adapter revisit only the events
        that have not seen that provider version, without globally reindexing history.
        """
        key=self.canonical_event_key(league,event_id); source_key=str(source_key or "").strip(); version=max(0,int(source_version or 0)); now=float(now or time.time())
        state=str(state or "PENDING").upper()
        if state not in {"PENDING","COMPLETE","ERROR"}: state="PENDING"
        completed=now if state=="COMPLETE" else 0.0
        with self._lock, closing(self._connect()) as conn:
            conn.execute("""INSERT INTO history_source_enrichment(canonical_event_key,source_key,source_version,state,attempted_at,completed_at,next_retry_at,accepted_count,best_before,best_after,coverage_upgraded,quality_upgraded,last_error,details_json,updated_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(canonical_event_key,source_key) DO UPDATE SET
                source_version=excluded.source_version,state=excluded.state,attempted_at=excluded.attempted_at,completed_at=excluded.completed_at,next_retry_at=excluded.next_retry_at,
                accepted_count=excluded.accepted_count,best_before=excluded.best_before,best_after=excluded.best_after,coverage_upgraded=excluded.coverage_upgraded,
                quality_upgraded=excluded.quality_upgraded,last_error=excluded.last_error,details_json=excluded.details_json,updated_at=excluded.updated_at""",
              (key,source_key,version,state,now,completed,float(retry_at or 0),int(accepted_count or 0),str(best_before or ""),str(best_after or ""),1 if coverage_upgraded else 0,1 if quality_upgraded else 0,str(error or "")[:2000],self._dump_obj(details),now))
            conn.commit()
        return state

    @staticmethod
    def _source_specs_for_league(source_versions, league):
        raw=(source_versions or {}).get(str(league or "").upper()) or []; out=[]
        for item in raw:
            if isinstance(item,dict):
                key=str(item.get("key") or "").strip(); version=int(item.get("version") or 0); objective=str(item.get("objective") or "").strip().lower()
            elif isinstance(item,(list,tuple)) and len(item)>=2:
                key=str(item[0] or "").strip(); version=int(item[1] or 0); objective=""
            else: continue
            if key and version>0: out.append({"key":key,"version":version,"objective":objective})
        return out

    @staticmethod
    def _source_versions_for_league(source_versions, league):
        return [(x["key"],x["version"]) for x in HistoryRepository._source_specs_for_league(source_versions,league)]

    def source_enrichment_events(self, source_versions, *, floor_date="", today="", now=None, preferred_league="", strict_preferred=False, limit=96, newest_first=True):
        """Newest-first official-source objective queue.

        v4.2.2 gives NFL, MLS and EPL independent Quick/Green and Extended/Purple
        objectives. A previously completed generic source pass cannot hide an unmet
        objective, and the three rule-migration leagues are scheduled ahead of legacy
        NHL source catch-up until their new objective ledgers are satisfied.
        """
        now=float(now or time.time()); floor=str(floor_date or "")[:10]; today=str(today or time.strftime("%Y-%m-%d",time.gmtime(now)))[:10]; limit=max(1,min(500,int(limit or 96)))
        leagues=[lg for lg in sorted((source_versions or {}).keys()) if self._source_specs_for_league(source_versions,lg)]
        preferred=str(preferred_league or "").upper()
        if strict_preferred and preferred and preferred in leagues:
            # v4.2.2 strict rule-migration lane: query only the assigned league.
            # This avoids SQL LIMIT starvation where NFL/MLS rows can consume the
            # candidate window before an EPL-affinity worker ever sees EPL work.
            leagues=[preferred]
        if not leagues or not floor or not today: return []
        try:
            from datetime import datetime, timedelta
            td=datetime.strptime(today,"%Y-%m-%d").date(); cut7=(td-timedelta(days=7)).isoformat(); cut30=(td-timedelta(days=30)).isoformat(); cut90=(td-timedelta(days=90)).isoformat()
        except Exception: cut7=cut30=cut90=today
        marks=','.join('?' for _ in leagues)
        date_order='DESC' if bool(newest_first) else 'ASC'
        sql=f"""WITH flags AS (
            SELECT em.canonical_event_key,
              SUM(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' THEN 1 ELSE 0 END) verified_count,
              MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND json_extract(s.asset_json,'$.recapTier')='gold' THEN 1 ELSE 0 END) has_gold,
              MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND json_extract(s.asset_json,'$.recapTier')='green' THEN 1 ELSE 0 END) has_green,
              MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND json_extract(s.asset_json,'$.recapTier')='extended' THEN 1 ELSE 0 END) has_extended,
              MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND COALESCE(json_extract(s.asset_json,'$.recapTier'),'blue')='blue' THEN 1 ELSE 0 END) has_blue
            FROM history_catalog_event candidate
            JOIN history_event_media em ON em.canonical_event_key=candidate.canonical_event_key
            JOIN history_source_media s ON s.asset_key=em.asset_key
            WHERE candidate.league IN ({marks}) AND candidate.event_date>=? AND candidate.event_date<=?
            GROUP BY em.canonical_event_key)
          SELECT e.canonical_event_key,e.event_id,e.event_date,e.league,e.event_json,COALESCE(f.verified_count,0) verified_count,COALESCE(f.has_gold,0) has_gold,COALESCE(f.has_green,0) has_green,COALESCE(f.has_extended,0) has_extended,COALESCE(f.has_blue,0) has_blue
          FROM history_catalog_event e LEFT JOIN flags f ON f.canonical_event_key=e.canonical_event_key
          WHERE e.league IN ({marks}) AND e.event_date>=? AND e.event_date<=?
            AND (((e.league IN ('NFL','MLS','EPL')) AND (COALESCE(f.has_green,0)=0 OR COALESCE(f.has_extended,0)=0)) OR ((e.league NOT IN ('NFL','MLS','EPL')) AND COALESCE(f.has_gold,0)=0 AND COALESCE(f.has_green,0)=0))
            AND (COALESCE(e.claim_expires_at,0)<=? OR COALESCE(e.claim_owner,'')='')
          ORDER BY CASE e.league WHEN 'NFL' THEN 0 WHEN 'MLS' THEN 1 WHEN 'EPL' THEN 2 ELSE 3 END,
            CASE WHEN e.event_date>=? THEN 0 WHEN e.event_date>=? THEN 1 WHEN e.event_date>=? THEN 2 ELSE 3 END,
            CASE WHEN COALESCE(f.verified_count,0)=0 THEN 0 WHEN COALESCE(f.has_blue,0)=1 AND COALESCE(f.has_extended,0)=0 THEN 1 WHEN COALESCE(f.has_extended,0)=1 THEN 2 ELSE 3 END,
            e.event_date {date_order},e.updated_at ASC LIMIT ?"""
        params=[*leagues,floor,today,*leagues,floor,today,now,cut7,cut30,cut90,max(limit*5,limit)]
        with closing(self._read_connect()) as conn:
            conn.execute("BEGIN")  # The durable claim is still made separately by claim_event.
            rows=conn.execute(sql,params).fetchall()
            if preferred and not strict_preferred:
                # Stable sort preserves newest-first/source-quality ordering inside
                # each league while giving a non-strict worker a preference.
                rows=sorted(rows,key=lambda r:0 if str(r["league"] or "").upper()==preferred else 1)
            keys=[str(r["canonical_event_key"]) for r in rows]; enrich={}
            if keys:
                km=','.join('?' for _ in keys)
                for er in conn.execute(f"SELECT * FROM history_source_enrichment WHERE canonical_event_key IN ({km})",keys).fetchall(): enrich[(str(er["canonical_event_key"]),str(er["source_key"]))]=er
        out=[]
        for row in rows:
            pending=[]
            for spec in self._source_specs_for_league(source_versions,row["league"]):
                source_key=spec["key"]; version=spec["version"]; objective=spec["objective"]
                goal_met=(objective=='quick' and bool(row['has_green'])) or (objective=='extended' and bool(row['has_extended'])) or (not objective and bool(row['has_gold'] or row['has_green']))
                if goal_met: continue
                er=enrich.get((str(row["canonical_event_key"]),source_key))
                if er and int(er["source_version"] or 0)>=version and str(er["state"] or "").upper()=="COMPLETE": continue
                if er and int(er["source_version"] or 0)>=version and str(er["state"] or "").upper() in {"ERROR","PENDING"} and float(er["next_retry_at"] or 0)>now: continue
                pending.append({"key":source_key,"version":version,"objective":objective,"state":str(er["state"] or "PENDING") if er else "PENDING"})
            if not pending: continue
            best='gold' if row['has_gold'] else ('green' if row['has_green'] else ('extended' if row['has_extended'] else ('blue' if row['has_blue'] else 'none')))
            out.append({"date":row["event_date"],"league":row["league"],"eventId":row["event_id"],"canonicalEventKey":row["canonical_event_key"],"event":self._load_obj(row["event_json"]),"bestTier":best,"verifiedCount":int(row["verified_count"] or 0),"hasGreen":bool(row['has_green']),"hasExtended":bool(row['has_extended']),"pendingSources":pending})
            if len(out)>=limit: break
        return out

    def source_enrichment_summary(self, source_versions, *, floor_date="", today="", now=None):
        now=float(now or time.time()); floor=str(floor_date or "")[:10]; today=str(today or time.strftime("%Y-%m-%d",time.gmtime(now)))[:10]
        leagues=[lg for lg in sorted((source_versions or {}).keys()) if self._source_specs_for_league(source_versions,lg)]
        result={"floorDate":floor,"status":"COMPLETE","total":0,"attempted":0,"checked":0,"remaining":0,"coverageUpgrades":0,"qualityUpgrades":0,"accepted":0,"leagues":{}}
        if not leagues or not floor or not today: return result
        marks=','.join('?' for _ in leagues)
        with closing(self._read_connect()) as conn:
            rows=conn.execute(f"""SELECT e.canonical_event_key,e.league,e.event_date,
              MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND json_extract(s.asset_json,'$.recapTier')='gold' THEN 1 ELSE 0 END) has_gold,
              MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND json_extract(s.asset_json,'$.recapTier')='green' THEN 1 ELSE 0 END) has_green,
              MAX(CASE WHEN em.association_state='ASSIGNED' AND s.validation_state='VERIFIED' AND s.runtime_state<>'FAILED' AND s.scope='GAME' AND json_extract(s.asset_json,'$.recapTier')='extended' THEN 1 ELSE 0 END) has_extended
              FROM history_catalog_event e LEFT JOIN history_event_media em ON em.canonical_event_key=e.canonical_event_key LEFT JOIN history_source_media s ON s.asset_key=em.asset_key
              WHERE e.league IN ({marks}) AND e.event_date>=? AND e.event_date<=? GROUP BY e.canonical_event_key""",[*leagues,floor,today]).fetchall()
            enrich={}
            for r in conn.execute(f"""SELECT se.* FROM history_source_enrichment se JOIN history_catalog_event e ON e.canonical_event_key=se.canonical_event_key WHERE e.league IN ({marks}) AND e.event_date>=? AND e.event_date<=?""",[*leagues,floor,today]).fetchall(): enrich[(str(r["canonical_event_key"]),str(r["source_key"]))]=r
        by_league={lg:[] for lg in leagues}
        for r in rows: by_league.setdefault(str(r['league']).upper(),[]).append(r)
        for lg in leagues:
            specs=self._source_specs_for_league(source_versions,lg); stat={"total":0,"attempted":0,"checked":0,"remaining":0,"coverageUpgrades":0,"qualityUpgrades":0,"accepted":0,"sources":{x['key']:x['version'] for x in specs},"newestAttemptedDate":"","oldestAttemptedDate":""}
            for row in by_league.get(lg,[]):
                needs=[]; current=[]
                for spec in specs:
                    goal=(spec['objective']=='quick' and bool(row['has_green'])) or (spec['objective']=='extended' and bool(row['has_extended'])) or (not spec['objective'] and bool(row['has_gold'] or row['has_green']))
                    er=enrich.get((str(row['canonical_event_key']),spec['key']))
                    done=goal or bool(er and int(er['source_version'] or 0)>=spec['version'] and str(er['state'] or '').upper()=='COMPLETE')
                    needs.append(done)
                    if er and int(er['source_version'] or 0)>=spec['version']: current.append(er)
                # Do not make already-satisfied events inflate the catch-up denominator unless a v-current source was actually attempted.
                if all(needs) and not current: continue
                stat['total']+=1
                if current:
                    stat['attempted']+=1
                    d=str(row['event_date'] or '')[:10]
                    if d:
                        if not stat['newestAttemptedDate'] or d>stat['newestAttemptedDate']: stat['newestAttemptedDate']=d
                        if not stat['oldestAttemptedDate'] or d<stat['oldestAttemptedDate']: stat['oldestAttemptedDate']=d
                if all(needs): stat['checked']+=1
                else: stat['remaining']+=1
                stat['coverageUpgrades']+=1 if any(int(er['coverage_upgraded'] or 0) for er in current) else 0
                stat['qualityUpgrades']+=1 if any(int(er['quality_upgraded'] or 0) for er in current) else 0
                stat['accepted']+=sum(int(er['accepted_count'] or 0) for er in current)
            result['leagues'][lg]=stat
            for k in ('total','attempted','checked','remaining','coverageUpgrades','qualityUpgrades','accepted'): result[k]+=int(stat[k] or 0)
        result['status']='ACTIVE' if result['remaining'] else 'COMPLETE'
        return result

    def claim_event(self, canonical_event_key, owner, *, lease_seconds=300, now=None):
        """Atomically lease one canonical event to a worker.

        Claims survive thread crashes and process restarts only until their expiry;
        no discovery worker is allowed to own the same event concurrently.
        """
        key=str(canonical_event_key or ""); owner=str(owner or "")[:120]; now=float(now or time.time())
        if not key or not owner: return False
        expires=now+max(30,float(lease_seconds or 300))
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur=conn.execute("""UPDATE history_catalog_event SET claim_owner=?,claim_started_at=?,claim_expires_at=?,updated_at=?
              WHERE canonical_event_key=? AND (COALESCE(claim_expires_at,0)<=? OR COALESCE(claim_owner,'')='' OR claim_owner=?)""",
              (owner,now,expires,now,key,now,owner))
            ok=bool(cur.rowcount==1); conn.commit()
        return ok

    def renew_event_claim(self, canonical_event_key, owner, *, lease_seconds=300, now=None):
        key=str(canonical_event_key or ""); owner=str(owner or "")[:120]; now=float(now or time.time())
        if not key or not owner: return False
        expires=now+max(30,float(lease_seconds or 300))
        with self._lock, closing(self._connect()) as conn:
            cur=conn.execute("UPDATE history_catalog_event SET claim_expires_at=?,updated_at=? WHERE canonical_event_key=? AND claim_owner=?",(expires,now,key,owner)); conn.commit()
        return bool(cur.rowcount==1)

    def release_event_claim(self, canonical_event_key, owner="", *, force=False):
        key=str(canonical_event_key or ""); owner=str(owner or "")[:120]; now=time.time()
        if not key: return False
        with self._lock, closing(self._connect()) as conn:
            if force:
                cur=conn.execute("UPDATE history_catalog_event SET claim_owner='',claim_started_at=0,claim_expires_at=0,updated_at=? WHERE canonical_event_key=?",(now,key))
            else:
                cur=conn.execute("UPDATE history_catalog_event SET claim_owner='',claim_started_at=0,claim_expires_at=0,updated_at=? WHERE canonical_event_key=? AND claim_owner=?",(now,key,owner))
            conn.commit()
        return bool(cur.rowcount==1)

    def active_event_claims(self, *, now=None, limit=50):
        now=float(now or time.time()); limit=max(1,min(500,int(limit or 50)))
        with closing(self._read_connect()) as conn:
            rows=conn.execute("""SELECT canonical_event_key,league,event_id,event_date,claim_owner,claim_started_at,claim_expires_at
              FROM history_catalog_event WHERE claim_owner<>'' AND claim_expires_at>? ORDER BY claim_started_at ASC LIMIT ?""",(now,limit)).fetchall()
        return [{"canonicalEventKey":r["canonical_event_key"],"league":r["league"],"eventId":r["event_id"],"date":r["event_date"],
                 "owner":r["claim_owner"],"startedAt":float(r["claim_started_at"] or 0),"expiresAt":float(r["claim_expires_at"] or 0)} for r in rows]

    def silver_summary(self):
        """Compact day/week Silver inventory for the operator console.

        The detailed collection audit endpoint remains the future dedicated Silver
        screen; this summary makes daily/weekly roundup growth observable now.
        """
        with closing(self._read_connect()) as conn:
            day_col=int(conn.execute("SELECT COUNT(*) FROM history_collection WHERE scope='DAY_LEAGUE'").fetchone()[0] or 0)
            week_col=int(conn.execute("SELECT COUNT(*) FROM history_collection WHERE scope='WEEK_LEAGUE'").fetchone()[0] or 0)
            round_col=int(conn.execute("SELECT COUNT(*) FROM history_collection WHERE scope='ROUND_LEAGUE'").fetchone()[0] or 0)
            day_assets=int(conn.execute("SELECT COUNT(*) FROM history_collection_media cm JOIN history_collection c ON c.collection_key=cm.collection_key WHERE c.scope='DAY_LEAGUE'").fetchone()[0] or 0)
            week_assets=int(conn.execute("SELECT COUNT(*) FROM history_collection_media cm JOIN history_collection c ON c.collection_key=cm.collection_key WHERE c.scope='WEEK_LEAGUE'").fetchone()[0] or 0)
            round_assets=int(conn.execute("SELECT COUNT(*) FROM history_collection_media cm JOIN history_collection c ON c.collection_key=cm.collection_key WHERE c.scope='ROUND_LEAGUE'").fetchone()[0] or 0)
            periods=int(conn.execute("SELECT COUNT(DISTINCT scope||':'||league||':'||period_key) FROM history_collection").fetchone()[0] or 0)
        return {"dayCollections":day_col,"weekCollections":week_col,"roundCollections":round_col,"dayAssets":day_assets,"weekAssets":week_assets,"roundAssets":round_assets,"periods":periods,"totalAssets":day_assets+week_assets+round_assets}

    @staticmethod
    def _audit_effective_status(discovery_state, discovery, *, best_tier="", verified_count=0, current_discovery_version=0, quality_target="gold"):
        discovery=discovery if isinstance(discovery,dict) else {}; raw=str(discovery_state or "UNKNOWN").upper(); version=int(discovery.get("discoveryVersion") or 0); current=int(current_discovery_version or 0)
        current_ok=not current or version>=current; best=str(best_tier or "").lower(); priority={"gold":4,"green":3,"extended":2,"blue":1,"":0}
        quality_complete=bool(best==str(quality_target or "gold").lower() or (current_ok and discovery.get("qualityComplete") is True))
        # Coverage completeness is intentionally less strict than editorial quality:
        # a verified Purple/extended package already satisfies the core watch-the-game
        # intent even though Green/Gold remain desirable optional upgrades.
        coverage_complete=bool(priority.get(best,0)>=priority["extended"] or (current_ok and discovery.get("coverageComplete") is True and priority.get(best,0)>=priority["extended"]))
        catalog_complete=bool(current_ok and discovery.get("catalogComplete") is True); pending=bool(not current_ok or raw in {"","UNKNOWN"}); upgrade=bool((best and not quality_complete) or (current_ok and discovery.get("upgradeEligible") is True))
        if quality_complete: effective="QUALITY_COMPLETE"
        elif coverage_complete: effective="COVERAGE_COMPLETE"
        elif pending: effective="UNINDEXED"
        elif verified_count: effective="PARTIAL"
        elif raw=="SEARCHED_EMPTY": effective="SEARCHED_EMPTY"
        elif raw=="DEGRADED_PROVIDER": effective="PROVIDER_DEGRADED"
        elif raw=="CANDIDATE_ONLY": effective="CANDIDATE_ONLY"
        else: effective="UNINDEXED"
        return {"effectiveStatus":effective,"discoveryState":raw,"discoveryVersion":version,"currentDiscoveryVersion":current,"versionCurrent":current_ok,"discoveryPending":pending,"catalogComplete":catalog_complete,"coverageComplete":coverage_complete,"qualityComplete":quality_complete,"upgradeEligible":upgrade}

    def audit_catalog(self, *, date_from="", date_to="", league="", best_tier="", status="", search="", limit=100, offset=0, current_discovery_version=0, quality_target="gold", include_global_summary=True):
        """Paginate the common audit view in SQL instead of materializing the catalog.

        Advanced semantic filters retain the exhaustive compatibility path, but the
        normal audit-tab connection (date/league/page) now reads only the requested
        event page and the media linked to those events. This is the hot operator path.
        """
        if best_tier or status or search:
            return self._audit_catalog_fullscan(date_from=date_from,date_to=date_to,league=league,best_tier=best_tier,status=status,search=search,limit=limit,offset=offset,current_discovery_version=current_discovery_version,quality_target=quality_target)
        league=str(league or "").upper(); limit=max(1,min(500,int(limit or 100))); offset=max(0,int(offset or 0))
        clauses=[]; params=[]
        if date_from: clauses.append("e.event_date>=?"); params.append(str(date_from)[:10])
        if date_to: clauses.append("e.event_date<=?"); params.append(str(date_to)[:10])
        if league: clauses.append("e.league=?"); params.append(league)
        where=(" WHERE "+" AND ".join(clauses)) if clauses else ""
        verified_sql="s.validation_state='VERIFIED' AND s.runtime_state!='FAILED' AND (s.canonical_url!='' OR json_extract(s.asset_json,'$.youtubeId') IS NOT NULL OR json_extract(s.asset_json,'$.mediaUrl') IS NOT NULL)"
        with closing(self._read_connect()) as conn:
            total=int(conn.execute("SELECT COUNT(*) FROM history_catalog_event e"+where,params).fetchone()[0] or 0)
            events=conn.execute("SELECT e.* FROM history_catalog_event e"+where+" ORDER BY e.event_date DESC,e.league,e.event_id LIMIT ? OFFSET ?",[*params,limit,offset]).fetchall()
            keys=[str(r['canonical_event_key']) for r in events]
            assets=self._inspector_assets(conn, keys, True)
            # The background snapshot uses the header from its first page.
            # Repeating this full join for every page multiplies disk reads.
            join_where=(where.replace(' WHERE ',' AND ',1) if where else '')
            sums=conn.execute(f"""SELECT COUNT(DISTINCT e.canonical_event_key) games,
              SUM(CASE WHEN {verified_sql} THEN 1 ELSE 0 END) verifiedAssets,
              SUM(CASE WHEN NOT ({verified_sql}) THEN 1 ELSE 0 END) candidateAssets,
              SUM(CASE WHEN s.runtime_state='FAILED' THEN 1 ELSE 0 END) runtimeFailedAssets
              FROM history_catalog_event e LEFT JOIN history_event_media em ON em.canonical_event_key=e.canonical_event_key AND em.association_state='ASSIGNED'
              LEFT JOIN history_source_media s ON s.asset_key=em.asset_key AND s.scope='GAME' WHERE 1=1 {join_where}""",params).fetchone() if include_global_summary else None
        rows=self._project_audit_rows(events, assets, current_discovery_version, quality_target)
        summary=self._audit_summary(rows, total, sums) if include_global_summary else None
        return {'summary':summary if include_global_summary else None,'rows':rows,'total':total,'limit':limit,'offset':offset,'queryMode':'SQL_PAGE'}

    def _project_audit_rows(self, events, assets, current_discovery_version, quality_target):
        by_event={}
        for row in assets:
            item=self._hydrate_asset(row); item['associationConfidence']=float(row['association_confidence'] or 0); item['associationMethod']=row['association_method']; item['associationEvidence']=row['association_evidence']
            tier=str(item.get('recapTier') or 'blue').lower(); tier=tier if tier in {'gold','green','extended','blue'} else 'blue'; item['tier']=tier
            youtube_id=str(item.get('youtubeId') or ''); item['url']=str(item.get('externalUrl') or (f"https://www.youtube.com/watch?v={youtube_id}" if youtube_id else item.get('mediaUrl') or ''))
            item['verified']=bool(str(row['validation_state'] or '').upper()=='VERIFIED' and str(row['runtime_state'] or '').upper()!='FAILED' and (youtube_id or item.get('mediaUrl') or item.get('externalUrl')))
            by_event.setdefault(str(row['canonical_event_key']),[]).append(item)
        priority={'gold':4,'green':3,'extended':2,'blue':1,'':0}; rows=[]
        for erow in events:
            event=self._load_obj(erow['event_json']); disc=self._load_obj(erow['discovery_json']); event_assets=by_event.get(str(erow['canonical_event_key']),[]); tiers={'gold':[],'green':[],'extended':[],'blue':[]}
            for asset in event_assets: tiers[asset['tier']].append(asset)
            verified=[a for a in event_assets if a.get('verified')]; best=max((a['tier'] for a in verified),key=lambda t:priority.get(t,0),default='')
            away,home=team_name(event,'away'),team_name(event,'home'); game=f"{away} @ {home}".strip(' @') or erow['event_id']
            projected=self._audit_effective_status(erow['discovery_state'],disc,best_tier=best,verified_count=len(verified),current_discovery_version=current_discovery_version,quality_target=quality_target); eff=projected['effectiveStatus']
            catalog_coverage=('COVERAGE_COMPLETE' if projected.get('coverageComplete') else ('UNINDEXED' if projected['discoveryPending'] else ('SEARCHED_EMPTY' if eff=='SEARCHED_EMPTY' else ('CANDIDATE_ONLY' if eff=='CANDIDATE_ONLY' else ('PLAYABLE_PARTIAL' if verified else 'PROVIDER_DEGRADED')))))
            quality_gap='QUALITY_COMPLETE' if projected['qualityComplete'] else ('OPTIONAL_QUALITY_UPGRADE' if projected.get('coverageComplete') else ('REQUIRED_COVERAGE_UPGRADE' if verified else 'NO_PLAYABLE_MEDIA'))
            rows.append({'date':erow['event_date'],'league':erow['league'],'eventId':erow['event_id'],'canonicalEventKey':erow['canonical_event_key'],'away':away,'home':home,'game':game,'discoveryState':projected['discoveryState'],'effectiveStatus':eff,'catalogCoverageStatus':catalog_coverage,'qualityGapStatus':quality_gap,'bestTier':best or 'none','coverageComplete':projected.get('coverageComplete',False),'qualityComplete':projected['qualityComplete'],'upgradeEligible':projected['upgradeEligible'],'catalogComplete':projected['catalogComplete'],'discoveryPending':projected['discoveryPending'],'discoveryVersion':projected['discoveryVersion'],'currentDiscoveryVersion':projected['currentDiscoveryVersion'],'versionCurrent':projected['versionCurrent'],'nextRetryAt':float(erow['next_retry_at'] or 0),'lastDiscoveryAt':float(erow['last_discovery_at'] or 0),'lastError':str(erow['last_error'] or ''),'tiers':tiers,'verifiedAssetCount':len(verified),'assetCount':len(event_assets)})
        return rows

    @staticmethod
    def _audit_summary(rows, total, sums=None):
        """Direct pages retain SQL totals. The snapshot counts every projected row once."""
        summary={'games':total,'verifiedAssets':int((sums['verifiedAssets'] if sums else 0) or 0),'candidateAssets':int((sums['candidateAssets'] if sums else 0) or 0),'runtimeFailedAssets':int((sums['runtimeFailedAssets'] if sums else 0) or 0),'tiers':{'gold':0,'green':0,'extended':0,'blue':0},'best':{'gold':0,'green':0,'extended':0,'blue':0,'none':0},'effectiveStatuses':{},'upgradePendingGames':0,'qualityCompleteGames':0,'discoveryPendingGames':0,'noVerifiedMediaGames':0,'greenCoverageGames':0,'greenCoverageByLeague':{},'coverageCompleteGames':0,'coverageCompleteByLeague':{},'summaryMode':'SQL_FAST'}
        for row in rows:
            best=row['bestTier']
            eff=row['effectiveStatus']
            tiers=row['tiers']
            verified=row['verifiedAssetCount']
            if sums is None:
                summary['verifiedAssets']+=verified
                summary['candidateAssets']+=row['assetCount']-verified
                summary['runtimeFailedAssets']+=sum(a.get('runtimeCatalogState')=='FAILED' for group in tiers.values() for a in group)
            for tier_name in summary['tiers']: summary['tiers'][tier_name]+=sum(1 for a in tiers[tier_name] if a.get('verified'))
            summary['best'][best or 'none']=summary['best'].get(best or 'none',0)+1
            summary['effectiveStatuses'][eff]=summary['effectiveStatuses'].get(eff,0)+1
            if row['upgradeEligible']: summary['upgradePendingGames']+=1
            if row['qualityComplete']: summary['qualityCompleteGames']+=1
            if row['discoveryPending']: summary['discoveryPendingGames']+=1
            if not verified: summary['noVerifiedMediaGames']+=1
            cov=summary['greenCoverageByLeague'].setdefault(row['league'],{'games':0,'greenGames':0,'greenOrGoldGames':0}); cov['games']+=1
            if any(a.get('verified') for a in tiers['green']): summary['greenCoverageGames']+=1; cov['greenGames']+=1
            if any(a.get('verified') for a in tiers['green']+tiers['gold']): cov['greenOrGoldGames']+=1
            cc=summary['coverageCompleteByLeague'].setdefault(row['league'],{'games':0,'coverageCompleteGames':0}); cc['games']+=1
            if row.get('coverageComplete'): summary['coverageCompleteGames']+=1; cc['coverageCompleteGames']+=1
        return summary

    @staticmethod
    def _inspector_assets(conn, keys, hydrate):
        if not keys:
            return []
        fields = ("s.*,em.association_confidence,em.association_method,em.association_evidence,em.matcher_version"
                  if hydrate else "s.asset_key,s.updated_at,s.validation_state,s.runtime_state,s.verified_at")
        marks = ','.join('?' for _ in keys)
        # SQLite may scan every GAME asset for each IN-list page on a cold
        # database. Force the small set of indexed event links to be the outer
        # loop before looking up each matching source by primary key.
        return conn.execute(f"""SELECT em.canonical_event_key,em.updated_at AS link_updated,{fields}
            FROM history_event_media em INDEXED BY idx_event_media_event
            CROSS JOIN history_source_media s ON s.asset_key=em.asset_key
            WHERE em.canonical_event_key IN ({marks}) AND em.association_state='ASSIGNED' AND s.scope='GAME'
            ORDER BY em.canonical_event_key,em.asset_key""", keys).fetchall()

    def inspector_revisions(self):
        """Watch both catalog writers without polling large asset payloads.

        One small row per affected game, including deletions. Reading it *before*
        hydrating the batch ensures a concurrent commit is seen again next cycle.
        Install on the background reader only. A busy/older catalog can always
        use the existing stamp scan instead, without delaying HTTP startup.
        """
        table='history_inspector_revision'
        sources={
            'history_catalog_event': 'event',
            'history_event_media': 'link',
            'history_source_media': 'source',
        }
        operations={'insert': ('NEW',), 'delete': ('OLD',), 'update': ('NEW','OLD')}
        triggers={f'sbb_inspect_{kind}_{op}':(name,kind,op)
                  for name,kind in sources.items() for op in operations}
        with closing(sqlite3.connect(self.path, timeout=0.05)) as db:
            present={r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE name=? OR (type='trigger' AND name GLOB 'sbb_inspect_*')",
                (table,))}
            if not present.issuperset({table, *triggers}):
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    db.execute(f"""CREATE TABLE IF NOT EXISTS {table}(
                        event_key TEXT PRIMARY KEY, revision TEXT NOT NULL) WITHOUT ROWID""")
                    # Invalidate a prior revision map after restore or a missing
                    # trigger. Canonical game keys always include a league.
                    db.execute(f"INSERT OR REPLACE INTO {table} VALUES('',hex(randomblob(8)))")
                    for trigger,(name,kind,op) in triggers.items():
                        statements=[]
                        for side in operations[op]:
                            key='asset_key' if kind=='source' else 'canonical_event_key'
                            condition=(f'OLD.{key} IS NOT NEW.{key}' if op=='update' and side=='OLD' else '1')
                            # idx_event_media_asset bounds source invalidation to
                            # linked games. Include the old key on reassignment.
                            if kind=='source':
                                select=(f"SELECT canonical_event_key,hex(randomblob(8)) FROM history_event_media "
                                        f"WHERE asset_key={side}.asset_key AND association_state='ASSIGNED' AND {condition}")
                            else:
                                select=f"SELECT {side}.canonical_event_key,hex(randomblob(8)) WHERE {condition}"
                            statements.append(f"INSERT INTO {table} {select} ON CONFLICT(event_key) "
                                              "DO UPDATE SET revision=excluded.revision;")
                        db.execute(f"CREATE TRIGGER IF NOT EXISTS {trigger} AFTER {op} ON {name} "
                                   f"BEGIN {' '.join(statements)} END")
            return dict(db.execute(f'SELECT event_key,revision FROM {table}'))

    def inspector_batch(self, after, upper, prior, *, current_discovery_version, quality_target,
                        limit=96, event_keys=None):
        """Read one keyset page and hydrate only changed games.

        All writers, including the separate audit service, update event, link or
        source timestamps. Include explicit failure/validation states and exact
        asset identities so deletion and replacement also invalidate a game.
        The page owns a short read-only transaction. No schema migration, writer
        lock, full-catalog join, deep OFFSET, or cross-page SQLite snapshot.
        """
        if event_keys is not None and not event_keys:
            return 0, 0, {}, []
        size=max(1,min(128,int(limit)))
        full=not prior
        fields = ("e.*" if full else "e.canonical_event_key,e.league,e.event_id,e.event_date,e.updated_at,"
                  "e.last_discovery_at,e.next_retry_at,e.discovery_state,e.last_error")
        with closing(self._read_connect()) as conn:
            conn.execute("BEGIN")
            if event_keys is not None:
                if len(event_keys)>size:
                    raise ValueError('Oversized Inspector change batch')
                marks=','.join('?' for _ in event_keys)
                events=conn.execute(f"""SELECT e.rowid AS rid,{fields} FROM history_catalog_event e
                    WHERE e.canonical_event_key IN ({marks})""",event_keys).fetchall()
            else:
                if upper is None:
                    upper=conn.execute("SELECT MAX(rowid) FROM history_catalog_event").fetchone()[0] or 0
                events=conn.execute(f"""SELECT e.rowid AS rid,{fields} FROM history_catalog_event e
                    WHERE e.rowid>? AND e.rowid<=? ORDER BY e.rowid LIMIT ?""",(after,upper,size)).fetchall()
            if not events:
                return upper, upper, {}, []
            keys=[e['canonical_event_key'] for e in events]
            assets=self._inspector_assets(conn, keys, full)
            links={key:[] for key in keys}
            for item in assets:
                links[item['canonical_event_key']].append((item['asset_key'],item['link_updated'],item['updated_at'],
                    item['validation_state'],item['runtime_state'],item['verified_at']))
            stamps={}
            changed=[]
            for e in events:
                key=e['canonical_event_key']
                fields=(current_discovery_version,quality_target,e['event_date'],e['league'],e['event_id'],
                        e['updated_at'],e['last_discovery_at'],e['next_retry_at'],e['discovery_state'],
                        e['last_error'],links[key])
                stamp=hashlib.sha256(self._dump(fields).encode('utf-8')).hexdigest()
                stamps[key]=stamp
                if stamp!=prior.get(key):
                    changed.append(key)
            cursor=events[-1]['rid']
            if not full and changed:
                marks=','.join('?' for _ in changed)
                events=conn.execute(f"SELECT * FROM history_catalog_event WHERE canonical_event_key IN ({marks})",changed).fetchall()
                assets=self._inspector_assets(conn, changed, True)
        rows=self._project_audit_rows(events, assets, current_discovery_version, quality_target) if changed else []
        return cursor, upper, stamps, rows

    def _audit_catalog_fullscan(self, *, date_from="", date_to="", league="", best_tier="", status="", search="", limit=100, offset=0, current_discovery_version=0, quality_target="gold", export=False):
        league=str(league or "").upper(); search=str(search or "").lower(); status=str(status or "").lower(); best_tier=str(best_tier or "").lower(); limit=max(1,min(500,int(limit or 100))); offset=max(0,int(offset or 0))
        clauses=[]; params=[]
        if date_from: clauses.append("event_date>=?"); params.append(str(date_from)[:10])
        if date_to: clauses.append("event_date<=?"); params.append(str(date_to)[:10])
        if league: clauses.append("league=?"); params.append(league)
        where=(" WHERE "+" AND ".join(clauses)) if clauses else ""
        with closing(self._read_connect()) as conn:
            events=conn.execute("SELECT * FROM history_catalog_event"+where+" ORDER BY event_date DESC,league,event_id",params).fetchall()
            assets=conn.execute("""SELECT e.canonical_event_key,s.*,em.association_confidence,em.association_method,em.association_evidence,em.matcher_version
              FROM history_catalog_event e JOIN history_event_media em ON em.canonical_event_key=e.canonical_event_key JOIN history_source_media s ON s.asset_key=em.asset_key
              WHERE em.association_state='ASSIGNED' AND s.scope='GAME'""").fetchall()
        by_event={}
        for row in assets:
            item=self._hydrate_asset(row); item["associationConfidence"]=float(row["association_confidence"] or 0); item["associationMethod"]=row["association_method"]; item["associationEvidence"]=row["association_evidence"]
            tier=str(item.get("recapTier") or "blue"); tier=tier if tier in {"gold","green","extended","blue"} else "blue"; item["tier"]=tier
            youtube_id=str(item.get("youtubeId") or ""); item["url"]=str(item.get("externalUrl") or (f"https://www.youtube.com/watch?v={youtube_id}" if youtube_id else item.get("mediaUrl") or ""))
            item["verified"]=bool(str(row["validation_state"] or "").upper()=="VERIFIED" and str(row["runtime_state"] or "").upper()!="FAILED" and (youtube_id or item.get("mediaUrl")))
            by_event.setdefault(row["canonical_event_key"],[]).append(item)
        priority={"gold":4,"green":3,"extended":2,"blue":1,"":0}; rows=[]
        summary={"games":0,"verifiedAssets":0,"candidateAssets":0,"runtimeFailedAssets":0,"tiers":{"gold":0,"green":0,"extended":0,"blue":0},"best":{"gold":0,"green":0,"extended":0,"blue":0,"none":0},
                 "effectiveStatuses":{},"upgradePendingGames":0,"qualityCompleteGames":0,"discoveryPendingGames":0,"noVerifiedMediaGames":0,
                 "greenCoverageGames":0,"greenCoverageByLeague":{},"coverageCompleteGames":0,"coverageCompleteByLeague":{}}
        for erow in events:
            event=self._load_obj(erow["event_json"]); disc=self._load_obj(erow["discovery_json"]); event_assets=by_event.get(erow["canonical_event_key"],[]); tiers={"gold":[],"green":[],"extended":[],"blue":[]}
            for asset in event_assets: tiers[asset["tier"]].append(asset)
            verified=[a for a in event_assets if a.get("verified")]; best=max((a["tier"] for a in verified),key=lambda t:priority.get(t,0),default="")
            away,home=team_name(event,"away"),team_name(event,"home"); game=f"{away} @ {home}".strip(" @") or erow["event_id"]
            projected=self._audit_effective_status(erow["discovery_state"],disc,best_tier=best,verified_count=len(verified),current_discovery_version=current_discovery_version,quality_target=quality_target)
            hay=f"{erow['event_date']} {erow['league']} {game} {erow['event_id']} "+" ".join(str(a.get("title") or "") for a in event_assets)
            if search and search not in hay.lower(): continue
            if best_tier and (best or "none")!=best_tier: continue
            eff=projected["effectiveStatus"]
            if status:
                runtime_failed=any(a.get("runtimeCatalogState")=="FAILED" for a in event_assets)
                status_ok={eff.lower(),eff.lower().replace("_","-")}
                if eff=="UNINDEXED": status_ok.update({"pending","unindexed"})
                if eff=="SEARCHED_EMPTY": status_ok.update({"searched-empty","empty"})
                if eff=="COVERAGE_COMPLETE": status_ok.update({"coverage","coverage-complete"})
                if projected["upgradeEligible"]: status_ok.add("upgrade")
                if eff=="PARTIAL": status_ok.add("partial")
                if projected["qualityComplete"]: status_ok.update({"complete","quality-complete"})
                if eff=="PROVIDER_DEGRADED": status_ok.add("degraded")
                if eff=="CANDIDATE_ONLY": status_ok.add("candidate")
                if runtime_failed: status_ok.add("failed")
                if not verified: status_ok.add("no-media")
                if status not in status_ok: continue
            summary["games"]+=1; summary["verifiedAssets"]+=len(verified); summary["candidateAssets"]+=sum(1 for a in event_assets if not a.get("verified")); summary["runtimeFailedAssets"]+=sum(1 for a in event_assets if a.get("runtimeCatalogState")=="FAILED")
            for tier in summary["tiers"]: summary["tiers"][tier]+=sum(1 for a in tiers[tier] if a.get("verified"))
            summary["best"][best or "none"]+=1; summary["effectiveStatuses"][eff]=summary["effectiveStatuses"].get(eff,0)+1
            if projected["upgradeEligible"]: summary["upgradePendingGames"]+=1
            if projected["qualityComplete"]: summary["qualityCompleteGames"]+=1
            if projected["discoveryPending"]: summary["discoveryPendingGames"]+=1
            if not verified: summary["noVerifiedMediaGames"]+=1
            cov=summary["greenCoverageByLeague"].setdefault(erow["league"],{"games":0,"greenGames":0,"greenOrGoldGames":0}); cov["games"]+=1
            if any(a.get("verified") for a in tiers["green"]): summary["greenCoverageGames"]+=1; cov["greenGames"]+=1
            if any(a.get("verified") for a in tiers["green"]+tiers["gold"]): cov["greenOrGoldGames"]+=1
            complete_cov=summary["coverageCompleteByLeague"].setdefault(erow["league"],{"games":0,"coverageCompleteGames":0}); complete_cov["games"]+=1
            if projected.get("coverageComplete"):
                summary["coverageCompleteGames"]+=1; complete_cov["coverageCompleteGames"]+=1
            catalog_coverage=("COVERAGE_COMPLETE" if projected.get("coverageComplete") else ("UNINDEXED" if projected["discoveryPending"] else ("SEARCHED_EMPTY" if eff=="SEARCHED_EMPTY" else ("CANDIDATE_ONLY" if eff=="CANDIDATE_ONLY" else ("PLAYABLE_PARTIAL" if verified else "PROVIDER_DEGRADED")))))
            if projected["qualityComplete"]: quality_gap="QUALITY_COMPLETE"
            elif projected.get("coverageComplete"): quality_gap="OPTIONAL_QUALITY_UPGRADE"
            elif verified: quality_gap="REQUIRED_COVERAGE_UPGRADE"
            else: quality_gap="NO_PLAYABLE_MEDIA"
            rows.append({"date":erow["event_date"],"league":erow["league"],"eventId":erow["event_id"],"canonicalEventKey":erow["canonical_event_key"],"away":away,"home":home,"game":game,
              "discoveryState":projected["discoveryState"],"effectiveStatus":eff,"catalogCoverageStatus":catalog_coverage,"qualityGapStatus":quality_gap,"bestTier":best or "none","coverageComplete":projected.get("coverageComplete",False),"qualityComplete":projected["qualityComplete"],"upgradeEligible":projected["upgradeEligible"],"catalogComplete":projected["catalogComplete"],
              "discoveryPending":projected["discoveryPending"],"discoveryVersion":projected["discoveryVersion"],"currentDiscoveryVersion":projected["currentDiscoveryVersion"],"versionCurrent":projected["versionCurrent"],
              "nextRetryAt":float(erow["next_retry_at"] or 0),"lastDiscoveryAt":float(erow["last_discovery_at"] or 0),"lastError":str(erow["last_error"] or ""),"tiers":tiers,"verifiedAssetCount":len(verified),"assetCount":len(event_assets)})
        total=len(rows); return {"summary":summary,"rows":rows if export else rows[offset:offset+limit],"total":total,"limit":limit,"offset":offset}

    def audit_export_rows(self, **filters):
        # The export consumes only rows. Skip redundant global aggregate
        # joins, and never repeat a semantic full scan to slice its next page.
        filters=dict(filters, limit=500, offset=0)
        if any(filters.get(k) for k in ("best_tier", "status", "search")):
            games=self._audit_catalog_fullscan(**filters, export=True)["rows"]
        else:
            games=[]
            while True:
                page=self.audit_catalog(**filters, include_global_summary=False)
                games.extend(page["rows"])
                if not page["rows"] or len(games)>=page["total"]:
                    break
                filters["offset"]=len(games)
        out=[]
        for game in games:
            common={"Best Tier":"purple" if game["bestTier"]=="extended" else game["bestTier"],"Audit Status":game["effectiveStatus"].replace("_"," "),"Catalog Coverage Status":game.get("catalogCoverageStatus") or "","Coverage Complete":game.get("coverageComplete",False),"Quality Gap Status":game.get("qualityGapStatus") or "","Discovery Pending":game["discoveryPending"],"Upgrade Pending":game["upgradeEligible"],"Catalog Complete":game["catalogComplete"],"Quality Complete":game["qualityComplete"],"Discovery Version":game["discoveryVersion"],"Current Discovery Version":game["currentDiscoveryVersion"],"Discovery State":game["discoveryState"]}
            emitted=False
            for tier in ("gold","green","extended","blue"):
                for asset in game["tiers"][tier]:
                    emitted=True; row={"Date":game["date"],"League":game["league"],"Game":game["game"],"Event ID":game["eventId"],"Tier":"purple" if tier=="extended" else tier,"Title":asset.get("title") or "","Duration Seconds":asset.get("durationSeconds") or asset.get("duration") or 0,"Provider":self._provider_for(asset),"URL":asset.get("url") or "","Validation":asset.get("validationState") or "","Runtime":asset.get("runtimeCatalogState") or "","Verified":bool(asset.get("verified")),"Last Verified":asset.get("historyVerifiedAt") or 0,"Association Confidence":asset.get("associationConfidence") or 0,"Association Method":asset.get("associationMethod") or "","Scope":asset.get("mediaScope") or "","Intent":asset.get("mediaIntent") or ""}; row.update(common); out.append(row)
            if not emitted:
                row={"Date":game["date"],"League":game["league"],"Game":game["game"],"Event ID":game["eventId"],"Tier":"","Title":"","Duration Seconds":0,"Provider":"","URL":"","Validation":"","Runtime":"","Verified":False,"Last Verified":0,"Association Confidence":0,"Association Method":"","Scope":"","Intent":""}; row.update(common); out.append(row)
        return out

    def assignment_reviews(self, *, state="", reason="", league="", limit=200, offset=0):
        state=str(state or "").upper(); reason=str(reason or "").upper(); league=str(league or "").upper(); limit=max(1,min(1000,int(limit or 200))); offset=max(0,int(offset or 0))
        clauses=[]; params=[]
        if state: clauses.append("ar.state=?"); params.append(state)
        if reason: clauses.append("ar.reason=?"); params.append(reason)
        if league: clauses.append("ar.league=?"); params.append(league)
        where=(" WHERE "+" AND ".join(clauses)) if clauses else ""
        with closing(self._read_connect()) as conn:
            conn.execute("BEGIN")  # Keep the page and counts on one WAL snapshot.
            total=int(conn.execute("SELECT COUNT(*) FROM history_assignment_review ar"+where,params).fetchone()[0] or 0)
            rows=conn.execute("""SELECT ar.*,s.title,s.provider,s.canonical_url,s.scope,s.intent,s.scope_confidence,s.scope_reason,s.intent_confidence,s.intent_reason,s.catalog_state
              FROM history_assignment_review ar JOIN history_source_media s ON s.asset_key=ar.asset_key"""+where+" ORDER BY ar.updated_at DESC,ar.id DESC LIMIT ? OFFSET ?",params+[limit,offset]).fetchall()
        out=[]
        for row in rows:
            out.append({"id":int(row["id"]),"assetKey":row["asset_key"],"league":row["league"],"date":row["event_date"],"proposedEventKey":row["proposed_event_key"],
                "state":row["state"],"reason":row["reason"],"evidence":self._load_obj(row["evidence_json"]),"classifierVersion":int(row["classifier_version"] or 0),"matcherVersion":int(row["matcher_version"] or 0),
                "title":row["title"],"provider":row["provider"],"url":row["canonical_url"],"scope":row["scope"],"intent":row["intent"],"scopeConfidence":float(row["scope_confidence"] or 0),
                "scopeReason":row["scope_reason"],"intentConfidence":float(row["intent_confidence"] or 0),"intentReason":row["intent_reason"],"catalogState":row["catalog_state"],"updatedAt":float(row["updated_at"] or 0)})
        return {"rows":out,"total":total,"limit":limit,"offset":offset}

    def discovery_attempts(self, *, league="", event_id="", source="", limit=200, offset=0):
        league=str(league or "").upper(); event_id=str(event_id or ""); source=str(source or ""); limit=max(1,min(1000,int(limit or 200))); offset=max(0,int(offset or 0))
        clauses=[]; params=[]
        if league: clauses.append("e.league=?"); params.append(league)
        if event_id: clauses.append("e.event_id=?"); params.append(event_id)
        if source: clauses.append("a.source=?"); params.append(source)
        where=(" WHERE "+" AND ".join(clauses)) if clauses else ""
        base=" FROM history_discovery_attempt a JOIN history_catalog_event e ON e.canonical_event_key=a.canonical_event_key"
        with closing(self._read_connect()) as conn:
            conn.execute("BEGIN")  # Keep the page and counts on one WAL snapshot.
            total=int(conn.execute("SELECT COUNT(*)"+base+where,params).fetchone()[0] or 0)
            rows=conn.execute("SELECT a.*,e.league,e.event_id,e.event_date"+base+where+" ORDER BY a.attempted_at DESC,a.id DESC LIMIT ? OFFSET ?",params+[limit,offset]).fetchall()
        out=[]
        for row in rows:
            out.append({"id":int(row["id"]),"canonicalEventKey":row["canonical_event_key"],"league":row["league"],"eventId":row["event_id"],"date":row["event_date"],"source":row["source"],
                "attemptedAt":float(row["attempted_at"] or 0),"discoveryVersion":int(row["discovery_version"] or 0),"queryType":row["query_type"],"query":row["query_text"],"resultCount":int(row["result_count"] or 0),
                "acceptedCount":int(row["accepted_count"] or 0),"bestBefore":row["best_before"],"bestAfter":row["best_after"],"quotaCost":float(row["quota_cost"] or 0),"failureReason":row["failure_reason"],"details":self._load_obj(row["details_json"])})
        return {"rows":out,"total":total,"limit":limit,"offset":offset}

    def collection_audit(self, *, scope="", league="", period_key="", collection_kind="", flag="", search="", limit=200, offset=0):
        """Read-only Silver collection audit with collection and asset integrity flags.

        Silver is intentionally audited independently from GAME media.  A collection
        link can therefore be suspicious without ever affecting an event tier or
        playback plan.  The query is SQL-paged so the operator UI can safely inspect
        thousands of roundup assets while the background workers continue running.
        """
        scope=str(scope or "").upper(); league=str(league or "").upper(); period_key=str(period_key or "")[:32]
        collection_kind=str(collection_kind or "").upper(); flag=str(flag or "").upper(); search=str(search or "").strip()[:160]
        limit=max(1,min(1000,int(limit or 200))); offset=max(0,int(offset or 0)); large_threshold=20
        clauses=[]; params=[]
        if scope: clauses.append("c.scope=?"); params.append(scope)
        if league: clauses.append("c.league=?"); params.append(league)
        if period_key: clauses.append("c.period_key LIKE ?"); params.append(f"%{period_key}%")
        if collection_kind: clauses.append("c.collection_kind=?"); params.append(collection_kind)
        if search:
            token=f"%{search}%"
            clauses.append("(s.title LIKE ? OR s.provider LIKE ? OR s.canonical_url LIKE ? OR s.asset_key LIKE ? OR c.period_key LIKE ? OR c.collection_kind LIKE ?)")
            params.extend([token]*6)

        stats_cte="""WITH collection_stats AS (
              SELECT collection_key,COUNT(*) AS collection_asset_count
              FROM history_collection_media GROUP BY collection_key
            ), asset_stats AS (
              SELECT cm2.asset_key,COUNT(*) AS asset_link_count,
                     COUNT(DISTINCT c2.scope||':'||c2.league||':'||c2.period_key) AS asset_period_count,
                     COUNT(DISTINCT c2.scope) AS asset_scope_count
              FROM history_collection_media cm2 JOIN history_collection c2 ON c2.collection_key=cm2.collection_key
              GROUP BY cm2.asset_key
            )"""
        base=""" FROM history_collection c
              JOIN history_collection_media cm ON cm.collection_key=c.collection_key
              JOIN history_source_media s ON s.asset_key=cm.asset_key
              JOIN collection_stats cs ON cs.collection_key=c.collection_key
              JOIN asset_stats ast ON ast.asset_key=cm.asset_key"""
        source_date="substr(COALESCE(json_extract(s.asset_json,'$.date'),''),1,10)"
        resolved_period="COALESCE(json_extract(s.asset_json,'$.collectionPeriodKey'),'')"
        source_league="upper(COALESCE(json_extract(s.asset_json,'$.league'),''))"
        period_mismatch=f"({resolved_period}<>'' AND {resolved_period}<>c.period_key)"
        league_mismatch=f"({source_league}<>'' AND {source_league}<>c.league)"
        suspicious=f"(cs.collection_asset_count>{large_threshold} OR ast.asset_link_count>1 OR ast.asset_period_count>1 OR ast.asset_scope_count>1 OR s.scope='GAME' OR cm.association_confidence<0.80 OR {period_mismatch} OR {league_mismatch} OR s.runtime_state='FAILED')"
        flag_map={
            'SUSPICIOUS':suspicious,
            'LARGE_COLLECTION':f"cs.collection_asset_count>{large_threshold}",
            'MULTI_COLLECTION_ASSET':"ast.asset_link_count>1",
            'DUPLICATE_ACROSS_PERIODS':"ast.asset_period_count>1",
            'CROSS_SCOPE_DUPLICATE':"ast.asset_scope_count>1",
            'GAME_SCOPE_ASSET':"s.scope='GAME'",
            'LOW_CONFIDENCE':"cm.association_confidence<0.80",
            'PERIOD_DATE_MISMATCH':period_mismatch,
            'LEAGUE_MISMATCH':league_mismatch,
            'RUNTIME_FAILED':"s.runtime_state='FAILED'",
        }
        if flag in flag_map: clauses.append(flag_map[flag])
        where=(" WHERE "+" AND ".join(clauses)) if clauses else ""
        select=f"""SELECT c.collection_key,c.scope,c.league,c.period_key,c.collection_kind,c.title AS collection_title,
              cm.association_confidence,cm.association_method,cm.association_evidence,
              cm.classifier_version AS collection_classifier_version,cm.rank_hint,
              s.asset_key,s.title,s.provider,s.canonical_url,s.duration_seconds,s.published_at,
              s.validation_state,s.runtime_state,s.scope AS media_scope,s.intent,s.scope_confidence,s.scope_reason,
              s.intent_confidence,s.intent_reason,s.catalog_state,s.quarantine_reason,s.asset_json,
              cs.collection_asset_count,ast.asset_link_count,ast.asset_period_count,ast.asset_scope_count,
              {source_date} AS source_date,{resolved_period} AS resolved_period,{source_league} AS source_league,
              COALESCE(json_extract(s.asset_json,'$.sourceAuthority'),'') AS source_authority,
              COALESCE(json_extract(s.asset_json,'$.sourceAuthorityReason'),'') AS source_authority_reason,
              COALESCE(json_extract(s.asset_json,'$.collectionSeasonId'),'') AS collection_season_id,
              COALESCE(json_extract(s.asset_json,'$.collectionSeasonWeek'),0) AS collection_season_week,
              COALESCE(json_extract(s.asset_json,'$.collectionRoundNumber'),0) AS collection_round_number,
              COALESCE(json_extract(s.asset_json,'$.collectionRoundType'),'') AS collection_round_type"""

        with closing(self._read_connect()) as conn:
            conn.execute("BEGIN")  # Keep the page and counts on one WAL snapshot.
            total=int(conn.execute(stats_cte+" SELECT COUNT(*)"+base+where,params).fetchone()[0] or 0)
            rows=conn.execute(stats_cte+" "+select+base+where+" ORDER BY c.period_key DESC,c.league,c.collection_kind,cm.rank_hint DESC,s.duration_seconds DESC LIMIT ? OFFSET ?",params+[limit,offset]).fetchall()
            summary_row=conn.execute(stats_cte+" SELECT COUNT(*) AS links,COUNT(DISTINCT c.collection_key) AS collections,COUNT(DISTINCT s.asset_key) AS unique_assets,"
                "COUNT(DISTINCT CASE WHEN c.scope='DAY_LEAGUE' THEN c.collection_key END) AS day_collections,COUNT(CASE WHEN c.scope='DAY_LEAGUE' THEN 1 END) AS day_links,"
                "COUNT(DISTINCT CASE WHEN c.scope='WEEK_LEAGUE' THEN c.collection_key END) AS week_collections,COUNT(CASE WHEN c.scope='WEEK_LEAGUE' THEN 1 END) AS week_links,"
                "COUNT(DISTINCT CASE WHEN c.scope='ROUND_LEAGUE' THEN c.collection_key END) AS round_collections,COUNT(CASE WHEN c.scope='ROUND_LEAGUE' THEN 1 END) AS round_links,"
                f"COUNT(CASE WHEN {suspicious} THEN 1 END) AS suspicious_links,COUNT(DISTINCT CASE WHEN cs.collection_asset_count>{large_threshold} THEN c.collection_key END) AS large_collections,"
                "COUNT(DISTINCT CASE WHEN ast.asset_link_count>1 THEN s.asset_key END) AS multi_collection_assets,COUNT(DISTINCT CASE WHEN ast.asset_period_count>1 THEN s.asset_key END) AS duplicate_assets,"
                "COUNT(CASE WHEN s.scope='GAME' THEN 1 END) AS game_scope_links,COUNT(CASE WHEN cm.association_confidence<0.80 THEN 1 END) AS low_confidence_links,"
                f"COUNT(CASE WHEN {period_mismatch} THEN 1 END) AS period_mismatch_links,COUNT(CASE WHEN {league_mismatch} THEN 1 END) AS league_mismatch_links,"
                "MAX(cs.collection_asset_count) AS max_collection_assets"+base+where,params).fetchone()
            kinds=[r[0] for r in conn.execute("SELECT DISTINCT collection_kind FROM history_collection ORDER BY collection_kind").fetchall() if r[0]]

        def row_flags(row):
            flags=[]
            if int(row["collection_asset_count"] or 0)>large_threshold: flags.append("LARGE_COLLECTION")
            if int(row["asset_link_count"] or 0)>1: flags.append("MULTI_COLLECTION_ASSET")
            if int(row["asset_period_count"] or 0)>1: flags.append("DUPLICATE_ACROSS_PERIODS")
            if int(row["asset_scope_count"] or 0)>1: flags.append("CROSS_SCOPE_DUPLICATE")
            if str(row["media_scope"] or "").upper()=="GAME": flags.append("GAME_SCOPE_ASSET")
            if float(row["association_confidence"] or 0)<0.80: flags.append("LOW_CONFIDENCE")
            if str(row["resolved_period"] or "") and str(row["resolved_period"] or "")!=str(row["period_key"] or ""): flags.append("PERIOD_DATE_MISMATCH")
            if str(row["source_league"] or "") and str(row["source_league"] or "")!=str(row["league"] or ""): flags.append("LEAGUE_MISMATCH")
            if str(row["runtime_state"] or "").upper()=="FAILED": flags.append("RUNTIME_FAILED")
            return flags

        out=[]
        for row in rows:
            out.append({
                "collectionKey":row["collection_key"],"scope":row["scope"],"league":row["league"],"periodKey":row["period_key"],
                "collectionKind":row["collection_kind"],"collectionTitle":row["collection_title"],"collectionAssetCount":int(row["collection_asset_count"] or 0),
                "assetKey":row["asset_key"],"title":row["title"],"provider":row["provider"],"url":row["canonical_url"],
                "durationSeconds":float(row["duration_seconds"] or 0),"publishedAt":row["published_at"],"mediaScope":row["media_scope"],"intent":row["intent"],
                "scopeConfidence":float(row["scope_confidence"] or 0),"scopeReason":row["scope_reason"],"intentConfidence":float(row["intent_confidence"] or 0),"intentReason":row["intent_reason"],
                "validation":row["validation_state"],"runtime":row["runtime_state"],"catalogState":row["catalog_state"],"quarantineReason":row["quarantine_reason"],
                "associationConfidence":float(row["association_confidence"] or 0),"associationMethod":row["association_method"],"associationEvidence":row["association_evidence"],
                "classifierVersion":int(row["collection_classifier_version"] or 0),"rank":int(row["rank_hint"] or 0),
                "assetLinkCount":int(row["asset_link_count"] or 0),"assetPeriodCount":int(row["asset_period_count"] or 0),"assetScopeCount":int(row["asset_scope_count"] or 0),
                "sourceDate":row["source_date"] or "","resolvedPeriod":row["resolved_period"] or "","sourceLeague":row["source_league"] or "",
                "sourceAuthority":row["source_authority"] or "","sourceAuthorityReason":row["source_authority_reason"] or "",
                "seasonId":row["collection_season_id"] or "","seasonWeek":int(row["collection_season_week"] or 0),"roundNumber":int(row["collection_round_number"] or 0),"roundType":row["collection_round_type"] or "","flags":row_flags(row),
            })
        sr=summary_row
        summary={
            "links":int(sr["links"] or 0),"collections":int(sr["collections"] or 0),"uniqueAssets":int(sr["unique_assets"] or 0),
            "dayCollections":int(sr["day_collections"] or 0),"dayAssets":int(sr["day_links"] or 0),"weekCollections":int(sr["week_collections"] or 0),"weekAssets":int(sr["week_links"] or 0),"roundCollections":int(sr["round_collections"] or 0),"roundAssets":int(sr["round_links"] or 0),
            "suspiciousLinks":int(sr["suspicious_links"] or 0),"largeCollections":int(sr["large_collections"] or 0),"multiCollectionAssets":int(sr["multi_collection_assets"] or 0),"duplicateAssets":int(sr["duplicate_assets"] or 0),
            "gameScopeLinks":int(sr["game_scope_links"] or 0),"lowConfidenceLinks":int(sr["low_confidence_links"] or 0),
            "periodMismatchLinks":int(sr["period_mismatch_links"] or 0),"leagueMismatchLinks":int(sr["league_mismatch_links"] or 0),
            "maxCollectionAssets":int(sr["max_collection_assets"] or 0),"largeCollectionThreshold":large_threshold,
        }
        return {"rows":out,"total":total,"limit":limit,"offset":offset,"summary":summary,"facets":{"collectionKinds":kinds}}

    def catalog_integrity(self):
        with closing(self._read_connect()) as conn:
            scalar=lambda sql: int((conn.execute(sql).fetchone()[0] or 0))
            return {
                "schemaVersion":CATALOG_SCHEMA_VERSION,
                "sourceAssets":scalar("SELECT COUNT(*) FROM history_source_media"),
                "assignedEventLinks":scalar("SELECT COUNT(*) FROM history_event_media WHERE association_state='ASSIGNED'"),
                "quarantinedEventLinks":scalar("SELECT COUNT(*) FROM history_event_media WHERE association_state='QUARANTINED'"),
                "unassignedAssets":scalar("SELECT COUNT(*) FROM history_source_media WHERE catalog_state='UNASSIGNED'"),
                "quarantinedAssets":scalar("SELECT COUNT(*) FROM history_source_media WHERE catalog_state='QUARANTINED'"),
                "silverLinks":scalar("SELECT COUNT(*) FROM history_collection_media"),
                "silverGameLeaks":scalar("SELECT COUNT(*) FROM history_event_media em JOIN history_source_media s ON s.asset_key=em.asset_key WHERE em.association_state='ASSIGNED' AND s.scope<>'GAME'"),
                "collectionGameLeaks":scalar("SELECT COUNT(*) FROM history_collection_media cm JOIN history_source_media s ON s.asset_key=cm.asset_key WHERE s.scope='GAME'"),
                "lowConfidenceCollectionLinks":scalar("SELECT COUNT(*) FROM history_collection_media WHERE association_confidence<0.80"),
                "crossEventAssignedAssets":scalar("SELECT COUNT(*) FROM (SELECT asset_key FROM history_event_media WHERE association_state='ASSIGNED' GROUP BY asset_key HAVING COUNT(DISTINCT canonical_event_key)>1)"),
                "lowConfidenceAssigned":scalar("SELECT COUNT(*) FROM history_event_media WHERE association_state='ASSIGNED' AND association_confidence<0.90"),
                "segments":scalar("SELECT COUNT(*) FROM history_media_segment"),
                "discoveryAttempts":scalar("SELECT COUNT(*) FROM history_discovery_attempt"),
                "verificationRecords":scalar("SELECT COUNT(*) FROM history_media_verification"),
                "sourceEnrichmentRecords":scalar("SELECT COUNT(*) FROM history_source_enrichment"),
            }

    def summary(self, *, include_integrity=True):
        """Return compact catalog counters without taking the writer lock.

        The operator/milestone surfaces call this frequently.  v4.2.2 keeps the
        default integrity payload for compatibility, but lets hot read paths request
        only cheap counters so a diagnostic poll can never trigger a full integrity
        sweep.  Deep-complete counting is performed in SQLite instead of hydrating
        every day-level discovery JSON row in Python.
        """
        with closing(self._read_connect()) as conn:
            day=conn.execute("""SELECT COUNT(DISTINCT date) days,COUNT(*) league_days,
              MAX(scores_saved_at) last_scores,MAX(media_saved_at) last_media,
              MAX(discovery_saved_at) last_discovery,
              SUM(CASE WHEN COALESCE(json_extract(discovery_json,'$.deepComplete'),0)=1 THEN 1 ELSE 0 END) deep_complete
              FROM history_day""").fetchone()
            events=conn.execute("SELECT COUNT(*) events FROM history_catalog_event").fetchone()
            media=conn.execute("""SELECT COUNT(*) assets,
              SUM(CASE WHEN validation_state='VERIFIED' AND runtime_state<>'FAILED' THEN 1 ELSE 0 END) verified,
              SUM(CASE WHEN runtime_state='PLAYED' THEN 1 ELSE 0 END) played,
              SUM(CASE WHEN runtime_state='FAILED' THEN 1 ELSE 0 END) failed
              FROM history_source_media""").fetchone()
            collections=conn.execute("SELECT COUNT(*) collections FROM history_collection").fetchone()
        out={"catalogSchemaVersion":CATALOG_SCHEMA_VERSION,"days":int(day["days"] or 0),"leagueDays":int(day["league_days"] or 0),"events":int(events["events"] or 0),"assets":int(media["assets"] or 0),"verifiedAssets":int(media["verified"] or 0),"runtimePlayedAssets":int(media["played"] or 0),"runtimeFailedAssets":int(media["failed"] or 0),"collections":int(collections["collections"] or 0),"deepCompleteLeagueDays":int(day["deep_complete"] or 0),"lastScoresSavedAt":float(day["last_scores"] or 0),"lastMediaSavedAt":float(day["last_media"] or 0),"lastDiscoverySavedAt":float(day["last_discovery"] or 0)}
        if include_integrity:
            out["integrity"]=self.catalog_integrity()
        return out

    # v3.x compatibility hook. v4 never mutates legacy event/media tables in place.
    def reclassify_media_scopes(self):
        return {"baseline":"v4-normalized","catalogSchemaVersion":CATALOG_SCHEMA_VERSION,"movedToCollections":0,"updatedScopes":0}
