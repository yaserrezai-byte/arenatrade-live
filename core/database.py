import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.config import DATA_DIR

DB_PATH = DATA_DIR / "futures_intelligence.db"


class Database:
    """SQLite persistence layer for Signals, Copy-Traders, 2-Strike Rotations, and Telegram Logs."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS signals (
                    signal_id TEXT PRIMARY KEY,
                    created_at INTEGER NOT NULL,
                    timestamp_iso TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    actionable INTEGER NOT NULL,
                    confidence REAL NOT NULL,
                    composite_score REAL NOT NULL,
                    current_price REAL NOT NULL,
                    stop_loss REAL NOT NULL,
                    tp1 REAL NOT NULL,
                    tp2 REAL NOT NULL,
                    tp3 REAL NOT NULL,
                    recommended_leverage INTEGER NOT NULL,
                    signal_source TEXT NOT NULL,
                    telegram_sent INTEGER DEFAULT 0,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS copy_traders (
                    address TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    rank_order INTEGER NOT NULL,
                    status TEXT NOT NULL, -- ACTIVE | STANDBY | ROTATED_OUT
                    account_value_usd REAL DEFAULT 0,
                    pnl_day_usd REAL DEFAULT 0,
                    pnl_week_usd REAL DEFAULT 0,
                    pnl_month_usd REAL DEFAULT 0,
                    roi_month_pct REAL DEFAULT 0,
                    win_rate_pct REAL DEFAULT 0,
                    smart_score REAL DEFAULT 0,
                    consecutive_losses INTEGER DEFAULT 0,
                    copied_wins INTEGER DEFAULT 0,
                    copied_losses INTEGER DEFAULT 0,
                    last_fill_tid INTEGER DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    extra_json TEXT DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS copy_rotation_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at INTEGER NOT NULL,
                    timestamp_iso TEXT NOT NULL,
                    old_trader_address TEXT NOT NULL,
                    old_trader_label TEXT NOT NULL,
                    reason_fa TEXT NOT NULL,
                    consecutive_losses INTEGER NOT NULL,
                    new_trader_address TEXT,
                    new_trader_label TEXT,
                    details_json TEXT DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS telegram_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at INTEGER NOT NULL,
                    timestamp_iso TEXT NOT NULL,
                    msg_type TEXT NOT NULL,
                    symbol TEXT,
                    chat_id TEXT,
                    delivered INTEGER NOT NULL,
                    delivery_note TEXT,
                    message_text TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS telegram_delivery_targets (
                    chat_id TEXT PRIMARY KEY,
                    title TEXT,
                    mode TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS copy_signaled_positions (
                    pos_key TEXT PRIMARY KEY,
                    trader_address TEXT NOT NULL,
                    coin TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS watchdog_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at INTEGER NOT NULL,
                    timestamp_iso TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    auto_healed INTEGER NOT NULL DEFAULT 0,
                    summary_fa TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS signal_outcomes (
                    signal_id TEXT PRIMARY KEY,
                    event_key TEXT UNIQUE,
                    strategy_version TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    signal_created_at INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    entry_price REAL,
                    entry_at INTEGER,
                    exit_price REAL,
                    exit_at INTEGER,
                    result TEXT,
                    gross_r REAL,
                    net_r REAL,
                    mae_r REAL DEFAULT 0,
                    mfe_r REAL DEFAULT 0,
                    bars_observed INTEGER DEFAULT 0,
                    ambiguous_bar INTEGER DEFAULT 0,
                    estimated_cost_pct REAL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    snapshot_json TEXT NOT NULL DEFAULT '{}',
                    details_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_signal_outcomes_status
                    ON signal_outcomes(status, signal_created_at);
                CREATE INDEX IF NOT EXISTS idx_signal_outcomes_version
                    ON signal_outcomes(strategy_version, status);
                """
            )
            # Backward-compatible migration for databases created before event-level
            # de-duplication. NULL legacy keys remain valid; new V2 events are unique.
            outcome_cols = {
                row[1] for row in conn.execute("PRAGMA table_info(signal_outcomes)").fetchall()
            }
            if "event_key" not in outcome_cols:
                conn.execute("ALTER TABLE signal_outcomes ADD COLUMN event_key TEXT")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_signal_outcomes_event_key ON signal_outcomes(event_key)"
            )
            conn.commit()

    def save_signal(self, signal_dict: Dict[str, Any]) -> None:
        now_ts = int(time.time())
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO signals (
                    signal_id, created_at, timestamp_iso, symbol, timeframe,
                    direction, actionable, confidence, composite_score,
                    current_price, stop_loss, tp1, tp2, tp3,
                    recommended_leverage, signal_source, telegram_sent, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    signal_dict["signal_id"],
                    now_ts,
                    signal_dict["timestamp_iso"],
                    signal_dict["symbol"],
                    signal_dict["timeframe"],
                    signal_dict["direction"],
                    1 if signal_dict.get("actionable") else 0,
                    float(signal_dict["confidence"]),
                    float(signal_dict["composite_score"]),
                    float(signal_dict["current_price"]),
                    float(signal_dict["stop_loss"]),
                    float(signal_dict["tp1"]),
                    float(signal_dict["tp2"]),
                    float(signal_dict["tp3"]),
                    int(signal_dict["recommended_leverage"]),
                    signal_dict.get("signal_source", "MULTI_AGENT_CONFLUENCE"),
                    1 if signal_dict.get("telegram_sent") else 0,
                    json.dumps(signal_dict, ensure_ascii=False),
                ),
            )
            if (
                signal_dict.get("signal_source") == "MARKET_ANALYSIS"
                and signal_dict.get("direction") in ("LONG", "SHORT")
            ):
                snapshot = dict(signal_dict.get("research_snapshot") or {})
                snapshot.update(
                    {
                        "actionable_at_creation": bool(signal_dict.get("actionable")),
                        "confidence": float(signal_dict.get("confidence", 0.0)),
                        "composite_score": float(signal_dict.get("composite_score", 0.0)),
                        "risk_reward_tp2": float(signal_dict.get("risk_reward_tp2", 0.0)),
                    }
                )
                strategy_version = str(signal_dict.get("strategy_version") or "UNVERSIONED")
                primary_ts = snapshot.get("primary_candle_timestamp_ms")
                event_key = (
                    f"{strategy_version}:{signal_dict['symbol']}:{signal_dict['direction']}:{primary_ts}"
                    if primary_ts is not None
                    else f"{strategy_version}:{signal_dict['signal_id']}"
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO signal_outcomes (
                        signal_id, event_key, strategy_version, symbol, direction,
                        signal_created_at, status, estimated_cost_pct,
                        updated_at, snapshot_json, details_json
                    ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING_ENTRY', ?, ?, ?, '{}')
                    """,
                    (
                        signal_dict["signal_id"],
                        event_key,
                        strategy_version,
                        signal_dict["symbol"],
                        signal_dict["direction"],
                        now_ts,
                        float(
                            (signal_dict.get("previous_comparison") or {}).get(
                                "estimated_round_trip_cost_pct", 0.18
                            )
                        ),
                        now_ts,
                        json.dumps(snapshot, ensure_ascii=False),
                    ),
                )
            conn.commit()

    def mark_signal_telegram_sent(self, signal_id: str) -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM signals WHERE signal_id = ?", (signal_id,)
            ).fetchone()
            if row:
                data = json.loads(row["payload_json"])
                data["telegram_sent"] = True
                conn.execute(
                    "UPDATE signals SET telegram_sent = 1, payload_json = ? WHERE signal_id = ?",
                    (json.dumps(data, ensure_ascii=False), signal_id),
                )
                snapshot = data.get("research_snapshot") or {}
                primary_ts = snapshot.get("primary_candle_timestamp_ms")
                version = data.get("strategy_version")
                if primary_ts is not None and version:
                    event_key = f"{version}:{data.get('symbol')}:{data.get('direction')}:{primary_ts}"
                    conn.execute(
                        "UPDATE signal_outcomes SET signal_id = ? WHERE event_key = ?",
                        (signal_id, event_key),
                    )
                conn.commit()

    def get_last_sent_market_signal(
        self, symbol: str, direction: str, exclude_signal_id: str = ""
    ) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT created_at, current_price, confidence
                FROM signals
                WHERE symbol = ?
                  AND direction = ?
                  AND signal_source = 'MARKET_ANALYSIS'
                  AND telegram_sent = 1
                  AND signal_id != ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (symbol.upper(), direction.upper(), exclude_signal_id),
            ).fetchone()
            return dict(row) if row else None

    def has_active_sent_market_signal(self, symbol: str, strategy_version: str) -> bool:
        """True while a delivered signal for this symbol is pending entry or open.

        This enforces one live thesis per instrument and prevents the 45-minute alert
        stacking found in the two-week audit.
        """
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM signal_outcomes o
                JOIN signals s ON s.signal_id = o.signal_id
                WHERE o.symbol = ?
                  AND o.strategy_version = ?
                  AND o.status IN ('PENDING_ENTRY', 'OPEN')
                  AND s.telegram_sent = 1
                LIMIT 1
                """,
                (symbol.upper(), strategy_version),
            ).fetchone()
            return row is not None

    def list_signals(
        self,
        limit: int = 30,
        actionable_only: bool = False,
        signal_source: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if actionable_only:
            clauses.append("actionable = 1")
        if signal_source:
            clauses.append("signal_source = ?")
            params.append(signal_source)

        query = "SELECT payload_json FROM signals"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)

        with self._lock, self._connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]

    def is_copy_position_signaled(self, pos_key: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM copy_signaled_positions WHERE pos_key = ?", (pos_key,)
            ).fetchone()
            return row is not None

    def get_copy_signaled_position(self, pos_key: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM copy_signaled_positions WHERE pos_key = ?", (pos_key,)
            ).fetchone()
            return dict(row) if row else None

    def get_pending_copy_signal(
        self, trader_address: str, coin: str, direction: str, max_age_sec: int = 21600
    ) -> Optional[Dict[str, Any]]:
        """Return one undelivered signal for this exact whale position, preventing duplicate rows/messages."""
        cutoff = int(time.time()) - max_age_sec
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json FROM signals
                WHERE signal_source = 'COPY_TRADER'
                  AND symbol = ? AND direction = ?
                  AND telegram_sent = 0 AND created_at >= ?
                ORDER BY created_at DESC LIMIT 20
                """,
                (coin.upper(), direction.upper(), cutoff),
            ).fetchall()
            for row in rows:
                try:
                    payload = json.loads(row["payload_json"])
                    if payload.get("copied_trader_address") == trader_address:
                        return payload
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
        return None

    def get_copy_signaled_positions_for_trader(self, trader_address: str) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM copy_signaled_positions WHERE trader_address = ?", (trader_address,)
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_copy_signaled_position(self, pos_key: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM copy_signaled_positions WHERE pos_key = ?", (pos_key,))
            conn.commit()

    def mark_copy_position_signaled(
        self, pos_key: str, trader_address: str, coin: str, direction: str, entry_price: float
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO copy_signaled_positions (
                    pos_key, trader_address, coin, direction, entry_price, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (pos_key, trader_address, coin, direction, float(entry_price), int(time.time())),
            )
            conn.commit()

    def get_previous_signals_for_symbol(
        self, symbol: str, timeframe: Optional[str] = None, limit: int = 5
    ) -> List[Dict[str, Any]]:
        coin = symbol.upper().replace("USDT", "").strip()
        with self._lock, self._connect() as conn:
            if timeframe:
                rows = conn.execute(
                    "SELECT payload_json FROM signals WHERE symbol = ? AND timeframe = ? AND signal_source != 'COPY_TRADER' ORDER BY created_at DESC LIMIT ?",
                    (coin, timeframe, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT payload_json FROM signals WHERE symbol = ? AND signal_source != 'COPY_TRADER' ORDER BY created_at DESC LIMIT ?",
                    (coin, limit),
                ).fetchall()
            return [json.loads(r["payload_json"]) for r in rows]

    def upsert_trader(self, trader: Dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT status, consecutive_losses, copied_wins, copied_losses, last_fill_tid FROM copy_traders WHERE address = ?",
                (trader["address"],),
            ).fetchone()

            status = trader.get("status")
            consec_losses = trader.get("consecutive_losses", 0)
            copied_wins = trader.get("copied_wins", 0)
            copied_losses = trader.get("copied_losses", 0)
            last_fill_tid = trader.get("last_fill_tid", 0)

            if existing and not trader.get("_force_state", False):
                status = existing["status"]
                consec_losses = existing["consecutive_losses"]
                copied_wins = existing["copied_wins"]
                copied_losses = existing["copied_losses"]
                last_fill_tid = existing["last_fill_tid"] or last_fill_tid

            extra = {
                "open_positions": trader.get("open_positions", []),
                "recent_closed_trades": trader.get("recent_closed_trades", []),
                "last_close_time_ms": int(trader.get("last_close_time_ms", 0) or 0),
            }
            conn.execute(
                """
                INSERT INTO copy_traders (
                    address, label, rank_order, status, account_value_usd,
                    pnl_day_usd, pnl_week_usd, pnl_month_usd, roi_month_pct,
                    win_rate_pct, smart_score, consecutive_losses, copied_wins,
                    copied_losses, last_fill_tid, updated_at, extra_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(address) DO UPDATE SET
                    label=excluded.label,
                    rank_order=excluded.rank_order,
                    status=excluded.status,
                    account_value_usd=excluded.account_value_usd,
                    pnl_day_usd=excluded.pnl_day_usd,
                    pnl_week_usd=excluded.pnl_week_usd,
                    pnl_month_usd=excluded.pnl_month_usd,
                    roi_month_pct=excluded.roi_month_pct,
                    win_rate_pct=excluded.win_rate_pct,
                    smart_score=excluded.smart_score,
                    consecutive_losses=excluded.consecutive_losses,
                    copied_wins=excluded.copied_wins,
                    copied_losses=excluded.copied_losses,
                    last_fill_tid=excluded.last_fill_tid,
                    updated_at=excluded.updated_at,
                    extra_json=excluded.extra_json
                """,
                (
                    trader["address"],
                    trader["label"],
                    int(trader.get("rank", 99)),
                    status or "STANDBY",
                    float(trader.get("account_value_usd", 0)),
                    float(trader.get("pnl_day_usd", 0)),
                    float(trader.get("pnl_week_usd", 0)),
                    float(trader.get("pnl_month_usd", 0)),
                    float(trader.get("roi_month_pct", 0)),
                    float(trader.get("win_rate_pct", 0)),
                    float(trader.get("smart_score", 0)),
                    int(consec_losses),
                    int(copied_wins),
                    int(copied_losses),
                    int(last_fill_tid),
                    int(time.time()),
                    json.dumps(extra, ensure_ascii=False),
                ),
            )
            conn.commit()

    def get_traders(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM copy_traders
                ORDER BY
                    CASE status
                        WHEN 'ACTIVE' THEN 0
                        WHEN 'STANDBY' THEN 1
                        ELSE 2
                    END,
                    rank_order ASC,
                    smart_score DESC
                """
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                extra = json.loads(d.pop("extra_json", "{}") or "{}")
                d["rank"] = d.pop("rank_order", 1)
                d["open_positions"] = extra.get("open_positions", [])
                d["recent_closed_trades"] = extra.get("recent_closed_trades", [])
                d["last_close_time_ms"] = int(extra.get("last_close_time_ms", 0) or 0)
                out.append(d)
            return out

    def get_active_trader(self) -> Optional[Dict[str, Any]]:
        traders = self.get_traders()
        for t in traders:
            if t["status"] == "ACTIVE":
                return t
        return None

    def update_trader_state(
        self,
        address: str,
        *,
        status: Optional[str] = None,
        consecutive_losses: Optional[int] = None,
        copied_wins: Optional[int] = None,
        copied_losses: Optional[int] = None,
        last_fill_tid: Optional[int] = None,
        last_close_time_ms: Optional[int] = None,
        open_positions: Optional[List[Dict[str, Any]]] = None,
        recent_closed_trades: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM copy_traders WHERE address = ?", (address,)
            ).fetchone()
            if not row:
                return
            extra = json.loads(row["extra_json"] or "{}")
            if open_positions is not None:
                extra["open_positions"] = open_positions
            if recent_closed_trades is not None:
                extra["recent_closed_trades"] = recent_closed_trades
            if last_close_time_ms is not None:
                extra["last_close_time_ms"] = int(last_close_time_ms)

            conn.execute(
                """
                UPDATE copy_traders SET
                    status = COALESCE(?, status),
                    consecutive_losses = COALESCE(?, consecutive_losses),
                    copied_wins = COALESCE(?, copied_wins),
                    copied_losses = COALESCE(?, copied_losses),
                    last_fill_tid = COALESCE(?, last_fill_tid),
                    extra_json = ?,
                    updated_at = ?
                WHERE address = ?
                """,
                (
                    status,
                    consecutive_losses,
                    copied_wins,
                    copied_losses,
                    last_fill_tid,
                    json.dumps(extra, ensure_ascii=False),
                    int(time.time()),
                    address,
                ),
            )
            conn.commit()

    def log_rotation(
        self,
        timestamp_iso: str,
        old_address: str,
        old_label: str,
        reason_fa: str,
        consecutive_losses: int,
        new_address: Optional[str],
        new_label: Optional[str],
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO copy_rotation_logs (
                    created_at, timestamp_iso, old_trader_address, old_trader_label,
                    reason_fa, consecutive_losses, new_trader_address, new_trader_label, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(time.time()),
                    timestamp_iso,
                    old_address,
                    old_label,
                    reason_fa,
                    consecutive_losses,
                    new_address,
                    new_label,
                    json.dumps(details or {}, ensure_ascii=False),
                ),
            )
            conn.commit()

    def list_rotations(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM copy_rotation_logs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["details"] = json.loads(d.pop("details_json", "{}") or "{}")
                out.append(d)
            return out

    def upsert_telegram_delivery_target(
        self, chat_id: str, *, mode: str = "SIGNAL_ONLY", title: str = ""
    ) -> None:
        now = int(time.time())
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO telegram_delivery_targets
                    (chat_id, title, mode, active, created_at, updated_at)
                VALUES (?, ?, ?, 1, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title=excluded.title, mode=excluded.mode, active=1,
                    updated_at=excluded.updated_at
                """,
                (str(chat_id), title, mode, now, now),
            )
            conn.commit()

    def disable_telegram_delivery_target(self, chat_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE telegram_delivery_targets SET active=0, updated_at=? WHERE chat_id=?",
                (int(time.time()), str(chat_id)),
            )
            conn.commit()

    def list_telegram_delivery_targets(self, mode: str = "SIGNAL_ONLY") -> List[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT chat_id FROM telegram_delivery_targets
                WHERE mode=? AND active=1 ORDER BY created_at
                """,
                (mode,),
            ).fetchall()
            return [str(r["chat_id"]) for r in rows]

    def log_telegram(
        self,
        timestamp_iso: str,
        msg_type: str,
        symbol: Optional[str],
        chat_id: str,
        delivered: bool,
        delivery_note: str,
        message_text: str,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO telegram_logs (
                    created_at, timestamp_iso, msg_type, symbol, chat_id,
                    delivered, delivery_note, message_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(time.time()),
                    timestamp_iso,
                    msg_type,
                    symbol,
                    chat_id,
                    1 if delivered else 0,
                    delivery_note,
                    message_text,
                ),
            )
            conn.commit()

    def list_telegram_logs(self, limit: int = 25) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM telegram_logs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def log_watchdog_event(
        self,
        timestamp_iso: str,
        event_type: str,
        severity: str,
        auto_healed: bool,
        summary_fa: str,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO watchdog_logs (
                    created_at, timestamp_iso, event_type, severity, auto_healed, summary_fa
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    int(time.time()),
                    timestamp_iso,
                    event_type,
                    severity,
                    1 if auto_healed else 0,
                    summary_fa,
                ),
            )
            conn.commit()

    def list_watchdog_logs(self, limit: int = 15) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM watchdog_logs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_open_signal_outcomes(self, limit: int = 250) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT o.*, s.payload_json
                FROM signal_outcomes o
                JOIN signals s ON s.signal_id = o.signal_id
                WHERE o.status IN ('PENDING_ENTRY', 'OPEN')
                ORDER BY o.signal_created_at ASC LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["signal"] = json.loads(item.pop("payload_json"))
                item["snapshot"] = json.loads(item.get("snapshot_json") or "{}")
                item["details"] = json.loads(item.get("details_json") or "{}")
                out.append(item)
            return out

    def update_signal_outcome(self, signal_id: str, **fields: Any) -> None:
        allowed = {
            "status", "entry_price", "entry_at", "exit_price", "exit_at", "result",
            "gross_r", "net_r", "mae_r", "mfe_r", "bars_observed",
            "ambiguous_bar", "details_json",
        }
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return
        if isinstance(clean.get("details_json"), dict):
            clean["details_json"] = json.dumps(clean["details_json"], ensure_ascii=False)
        clean["updated_at"] = int(time.time())
        set_sql = ", ".join(f"{k} = ?" for k in clean)
        with self._lock, self._connect() as conn:
            conn.execute(
                f"UPDATE signal_outcomes SET {set_sql} WHERE signal_id = ?",
                (*clean.values(), signal_id),
            )
            conn.commit()

    def get_market_signal_safety_state(
        self,
        strategy_version: str,
        *,
        lookback: int = 30,
        min_closed: int = 20,
        max_stop_rate: float = 0.65,
        min_expectancy_r: float = -0.10,
    ) -> Dict[str, Any]:
        """Fail closed when recently delivered signals show demonstrable harm.

        Only delivered, closed outcomes from the same frozen strategy version are
        considered. Watch-only observations and previous versions cannot trip it.
        """
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT o.result, o.net_r
                FROM signal_outcomes o
                JOIN signals s ON s.signal_id = o.signal_id
                WHERE o.strategy_version = ?
                  AND s.telegram_sent = 1
                  AND o.status IN ('CLOSED', 'TIMEOUT')
                ORDER BY o.exit_at DESC, o.signal_created_at DESC
                LIMIT ?
                """,
                (strategy_version, max(1, int(lookback))),
            ).fetchall()
        n = len(rows)
        stops = sum(1 for r in rows if r["result"] == "SL")
        net_rs = [float(r["net_r"] or 0.0) for r in rows]
        stop_rate = stops / n if n else 0.0
        expectancy = sum(net_rs) / n if n else None
        tripped = n >= min_closed and (
            stop_rate >= max_stop_rate
            or (expectancy is not None and expectancy <= min_expectancy_r)
        )
        return {
            "tripped": tripped,
            "strategy_version": strategy_version,
            "sample": n,
            "stops": stops,
            "stop_rate_pct": round(stop_rate * 100.0, 2) if n else None,
            "expectancy_r": round(expectancy, 4) if expectancy is not None else None,
            "lookback": lookback,
            "min_closed": min_closed,
        }

    def get_signal_silence_diagnostics(
        self, hours: int = 24, min_confidence: float = 60.0
    ) -> Dict[str, Any]:
        """Explain signal silence from stored production decisions, not guesswork."""
        now = int(time.time())
        cutoff = now - max(1, int(hours)) * 3600
        with self._lock, self._connect() as conn:
            last_sent = conn.execute(
                """
                SELECT MAX(created_at) AS ts FROM signals
                WHERE signal_source='MARKET_ANALYSIS' AND telegram_sent=1
                """
            ).fetchone()
            rows = conn.execute(
                """
                SELECT created_at, symbol, direction, actionable, confidence,
                       payload_json
                FROM signals
                WHERE signal_source='MARKET_ANALYSIS' AND created_at >= ?
                ORDER BY created_at DESC
                """,
                (cutoff,),
            ).fetchall()
            last_report = conn.execute(
                """
                SELECT MAX(created_at) AS ts FROM telegram_logs
                WHERE msg_type='SELF_EVALUATION_24H' AND delivered=1
                """
            ).fetchone()

        reasons: Dict[str, int] = {
            "performance_breaker": 0,
            "ma20_60": 0,
            "htf_4h": 0,
            "structural_rr": 0,
            "chase": 0,
            "neutral": 0,
            "low_raw_score": 0,
            "agent_or_other": 0,
        }
        batches = set()
        complete = 0
        candidates: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            payload = json.loads(item.pop("payload_json") or "{}")
            batches.add(str(payload.get("timestamp_iso") or item["created_at"])[:16])
            reports = payload.get("agent_reports") or []
            if len(reports) >= 8:
                complete += 1
            vetoes = (payload.get("previous_comparison") or {}).get("safety_veto_reasons") or []
            if payload.get("direction") == "NEUTRAL":
                reasons["neutral"] += 1
            if float(payload.get("confidence") or 0) < float(min_confidence):
                reasons["low_raw_score"] += 1
            for reason in vetoes:
                text = str(reason)
                if "مدارشکن ایمنی" in text:
                    reasons["performance_breaker"] += 1
                elif "MA20/MA60" in text:
                    reasons["ma20_60"] += 1
                elif "۴ساعته" in text or "4H" in text:
                    reasons["htf_4h"] += 1
                elif "R:R" in text:
                    reasons["structural_rr"] += 1
                elif "فاصله گرفته" in text:
                    reasons["chase"] += 1
                else:
                    reasons["agent_or_other"] += 1
            if payload.get("direction") in ("LONG", "SHORT"):
                candidates.append({
                    "symbol": payload.get("symbol"),
                    "direction": payload.get("direction"),
                    "confidence": float(payload.get("confidence") or 0),
                    "rr": float(payload.get("risk_reward_tp2") or 0),
                    "blockers": len(vetoes),
                })

        candidates.sort(key=lambda x: (x["blockers"], -x["confidence"]))
        last_sent_ts = int(last_sent["ts"] or 0) if last_sent else 0
        last_report_ts = int(last_report["ts"] or 0) if last_report else 0
        return {
            "now": now,
            "hours": hours,
            "last_sent_ts": last_sent_ts,
            "silence_sec": now - last_sent_ts if last_sent_ts else None,
            "last_report_ts": last_report_ts,
            "observations": len(rows),
            "scan_batches": len(batches),
            "complete_agent_observations": complete,
            "reasons": reasons,
            "top_candidates": candidates[:5],
        }

    def get_validation_stats(self, strategy_version: Optional[str] = None) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            if strategy_version:
                rows = conn.execute(
                    "SELECT * FROM signal_outcomes WHERE strategy_version = ? ORDER BY signal_created_at",
                    (strategy_version,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM signal_outcomes ORDER BY signal_created_at"
                ).fetchall()

        data = [dict(r) for r in rows]
        closed = [r for r in data if r["status"] in ("CLOSED", "TIMEOUT")]
        entered = [r for r in data if r["status"] in ("OPEN", "CLOSED", "TIMEOUT")]
        no_entry = [r for r in data if r["status"] == "NO_ENTRY"]
        wins = [r for r in closed if float(r.get("net_r") or 0.0) > 0]
        stops = [r for r in closed if r.get("result") == "SL"]
        net_rs = [float(r.get("net_r") or 0.0) for r in closed]

        streak = max_streak = 0
        for row in closed:
            if float(row.get("net_r") or 0.0) <= 0:
                streak += 1
                max_streak = max(max_streak, streak)
            else:
                streak = 0

        by_filter: Dict[str, Dict[str, Any]] = {}
        predicates = {
            "actionable_at_creation": lambda s: bool(s.get("actionable_at_creation")),
            "htf_aligned": lambda s: bool(s.get("htf_aligned")),
            "structural_rr_pass": lambda s: bool(s.get("structural_rr_pass")),
            "chase_filter_pass": lambda s: bool(s.get("chase_filter_pass")),
            "fib_confirmed": lambda s: s.get("fib_confluence") in ("BULLISH_CONFIRMED", "BEARISH_CONFIRMED"),
        }
        for filter_name, predicate in predicates.items():
            subset = []
            for row in closed:
                snap = json.loads(row.get("snapshot_json") or "{}")
                if predicate(snap):
                    subset.append(float(row.get("net_r") or 0.0))
            by_filter[filter_name] = {
                "n": len(subset),
                "expectancy_r": round(sum(subset) / len(subset), 3) if subset else None,
                "win_rate_pct": round(sum(1 for x in subset if x > 0) / len(subset) * 100.0, 1) if subset else None,
            }

        versions = sorted({str(r["strategy_version"]) for r in data})
        return {
            "strategy_version": strategy_version,
            "versions": versions,
            "total_registered": len(data),
            "pending_entry": sum(1 for r in data if r["status"] == "PENDING_ENTRY"),
            "open": sum(1 for r in data if r["status"] == "OPEN"),
            "no_entry": len(no_entry),
            "closed": len(closed),
            "entered": len(entered),
            "wins": len(wins),
            "stops": len(stops),
            "win_rate_pct": round(len(wins) / len(closed) * 100.0, 1) if closed else None,
            "stop_rate_pct": round(len(stops) / len(closed) * 100.0, 1) if closed else None,
            "expectancy_r": round(sum(net_rs) / len(net_rs), 3) if net_rs else None,
            "avg_mae_r": round(sum(float(r.get("mae_r") or 0.0) for r in closed) / len(closed), 3) if closed else None,
            "avg_mfe_r": round(sum(float(r.get("mfe_r") or 0.0) for r in closed) / len(closed), 3) if closed else None,
            "max_consecutive_losses": max_streak,
            "ambiguous_bars": sum(int(r.get("ambiguous_bar") or 0) for r in closed),
            "by_filter": by_filter,
        }

    def get_watchdog_audit_stats(self) -> Dict[str, Any]:
        now = int(time.time())
        with self._lock, self._connect() as conn:
            last_ma_row = conn.execute(
                "SELECT MAX(created_at) AS ts, COUNT(*) AS total FROM signals WHERE signal_source = 'MARKET_ANALYSIS'"
            ).fetchone()
            last_copy_row = conn.execute(
                "SELECT MAX(updated_at) AS ts FROM copy_traders"
            ).fetchone()
            batches_1h = conn.execute(
                """
                SELECT COUNT(DISTINCT substr(timestamp_iso, 1, 16)) AS c
                FROM signals
                WHERE signal_source = 'MARKET_ANALYSIS' AND created_at >= ?
                """,
                (now - 3900,),
            ).fetchone()
            batches_6h = conn.execute(
                """
                SELECT COUNT(DISTINCT substr(timestamp_iso, 1, 16)) AS c
                FROM signals
                WHERE signal_source = 'MARKET_ANALYSIS' AND created_at >= ?
                """,
                (now - 21600,),
            ).fetchone()
            tg_stats = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN delivered = 1 THEN 1 ELSE 0 END) AS ok_cnt,
                    SUM(CASE WHEN delivered = 0 THEN 1 ELSE 0 END) AS fail_cnt,
                    MAX(CASE WHEN delivered = 1 THEN created_at ELSE NULL END) AS last_ok_ts
                FROM telegram_logs
                WHERE created_at >= ?
                """,
                (now - 21600,),
            ).fetchone()
            heal_cnt = conn.execute(
                "SELECT COUNT(*) AS c FROM watchdog_logs WHERE auto_healed = 1 AND created_at >= ?",
                (now - 86400,),
            ).fetchone()

            # Check any actionable COPY_TRADER signal in last 30m with telegram_sent = 0
            unsent_copy = conn.execute(
                """
                SELECT payload_json FROM signals
                WHERE signal_source = 'COPY_TRADER' AND actionable = 1 AND telegram_sent = 0 AND created_at >= ?
                ORDER BY created_at DESC LIMIT 30
                """,
                (now - 21600,),
            ).fetchall()
            pending_unique = []
            pending_keys = set()
            for row in unsent_copy:
                try:
                    payload = json.loads(row["payload_json"])
                    key = (
                        payload.get("copied_trader_address"),
                        payload.get("symbol"),
                        payload.get("direction"),
                    )
                    if key not in pending_keys:
                        pending_keys.add(key)
                        pending_unique.append(payload)
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue

            return {
                "now_ts": now,
                "last_market_scan_ts": int(last_ma_row["ts"] or 0),
                "total_market_signals": int(last_ma_row["total"] or 0),
                "last_copy_check_ts": int(last_copy_row["ts"] or 0),
                "scan_batches_last_1h": int(batches_1h["c"] or 0),
                "scan_batches_last_6h": int(batches_6h["c"] or 0),
                "tg_delivered_6h": int(tg_stats["ok_cnt"] or 0),
                "tg_failed_6h": int(tg_stats["fail_cnt"] or 0),
                "last_tg_delivered_ts": int(tg_stats["last_ok_ts"] or 0),
                "auto_heals_24h": int(heal_cnt["c"] or 0),
                "unsent_copy_signals": pending_unique,
            }


db = Database()
