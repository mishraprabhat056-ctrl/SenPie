"""SenPie API (Groq edition): question -> LLM-written SQL -> read-only Postgres -> chart JSON."""
import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from openai import BadRequestError, OpenAI
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, inspect, text

load_dotenv()

from database import MAX_ROWS, engine, get_db_stats, run_readonly_query

logger = logging.getLogger("senpie")

MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
CHART_TYPES = ["bar", "line", "area", "pie", "donut", "dumbbell", "heatmap"]
PALETTE = ["#8b5cf6", "#10b981", "#f59e0b", "#06b6d4", "#f43f5e", "#6366f1"]
SCHEMA_CACHE_TTL_SECONDS = 300

app = FastAPI(title="SenPie Open-Source AI Analytics API", version="3.2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

client = OpenAI(
    base_url="https://api.groq.com/openai/v1",
    api_key=os.getenv("GROQ_API_KEY") or "missing",
)


# ---------------------------------------------------------------- models ----
class HistoryTurn(BaseModel):
    question: str
    sql: Optional[str] = None
    answer_summary: Optional[str] = None


class ChatRequest(BaseModel):
    query: str
    deep_research: bool = False
    chart_type: str = "auto"                # kept for backwards compatibility
    visualization: Optional[str] = None     # sent by the dashboard dropdown
    db_url: Optional[str] = None            # optional user-supplied Postgres URL
    groq_api_key: Optional[str] = None      # optional user-supplied Groq API key
    history: List[HistoryTurn] = Field(default_factory=list)


class ResearchStep(BaseModel):
    step: str
    detail: str
    status: str = "completed"


class ChatResponse(BaseModel):
    answer: str
    model_used: str = MODEL
    sql_executed: Optional[str] = None
    data_results: Optional[List[Dict[str, Any]]] = None
    chart_meta: Optional[Dict[str, Any]] = None
    chart: Optional[Dict[str, Any]] = None  # full ChartConfig the dashboard draws
    table: Optional[Dict[str, Any]] = None  # rows for the Data Grid tab
    display: Optional[str] = None           # "chart" | "table" | "none"
    research_steps: Optional[List[ResearchStep]] = None


# ---------------------------------------------------------- runtime helpers ----
def resolve_groq_client(api_key_override: Optional[str] = None) -> OpenAI:
    env_key = (os.getenv("GROQ_API_KEY") or "").strip()
    key = (api_key_override or env_key).strip()
    if not key:
        raise RuntimeError(
            "GROQ_API_KEY is missing. Set it in backend/.env or provide it in Data Sources."
        )
    if env_key and key == env_key:
        return client
    return OpenAI(base_url="https://api.groq.com/openai/v1", api_key=key)


def resolve_db_target(db_url_override: Optional[str] = None) -> Tuple[Any, bool]:
    """Returns (engine, is_custom). Validates Postgres scheme when a custom URL is passed."""
    raw = (db_url_override or "").strip()
    if not raw:
        return engine, False
    if not (raw.startswith("postgresql://") or raw.startswith("postgres://")):
        raise HTTPException(
            status_code=400, detail="Only postgresql:// or postgres:// URLs are supported."
        )
    env_url = (os.getenv("DATABASE_URL") or "").strip()
    if env_url and raw == env_url and engine is not None:
        return engine, False
    sa_url = "postgresql+psycopg://" + raw.split("://", 1)[1]
    return (
        create_engine(
            sa_url,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 5},
        ),
        True,
    )


_schema_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def _introspect_engine(target_engine: Any) -> Dict[str, Any]:
    inspector = inspect(target_engine)
    table_names = inspector.get_table_names()
    lines: List[str] = []
    all_fks: List[str] = []

    with target_engine.connect() as conn:
        for tbl in table_names:
            cols = inspector.get_columns(tbl)
            fks = inspector.get_foreign_keys(tbl)
            fk_notes: List[str] = []
            for fk in fks:
                constrained = ", ".join(fk.get("constrained_columns") or [])
                ref_table = fk.get("referred_table")
                ref_cols = ", ".join(fk.get("referred_columns") or [])
                if constrained and ref_table:
                    note = f"{constrained} -> {ref_table}({ref_cols})"
                    fk_notes.append(note)
                    all_fks.append(f"{tbl}.{note}")

            total_rows = int(conn.execute(text(f'SELECT COUNT(*) FROM "{tbl}"')).scalar() or 0)
            col_details: List[str] = []

            for c in cols:
                col_name = c["name"]
                col_type = str(c["type"])
                detail = f"{col_name} ({col_type})"

                if total_rows > 0:
                    null_count = int(
                        conn.execute(
                            text(f'SELECT COUNT(*) FROM "{tbl}" WHERE "{col_name}" IS NULL')
                        ).scalar()
                        or 0
                    )
                    null_pct = round((null_count / total_rows) * 100, 1)
                    detail += f" [null_rate: {null_pct}%]"

                    type_lower = col_type.lower()
                    is_textish = any(
                        t in type_lower for t in ("char", "text", "varchar", "enum", "bool")
                    )
                    if is_textish and not col_name.lower().endswith("_id"):
                        distinct_rows = conn.execute(
                            text(
                                f'SELECT DISTINCT "{col_name}" FROM "{tbl}" '
                                f'WHERE "{col_name}" IS NOT NULL ORDER BY "{col_name}" LIMIT 16'
                            )
                        ).fetchall()
                        if 0 < len(distinct_rows) <= 15:
                            vals = [str(r[0]) for r in distinct_rows]
                            detail += f" [values: {json.dumps(vals)}]"

                col_details.append(detail)

            sample_rows = [
                dict(r._mapping)
                for r in conn.execute(text(f'SELECT * FROM "{tbl}" LIMIT 2')).fetchall()
            ]
            block = (
                f"Table: {tbl} (~{total_rows} rows)\n"
                f"Columns:\n  - " + "\n  - ".join(col_details)
            )
            if fk_notes:
                block += "\nForeign Keys:\n  - " + "\n  - ".join(fk_notes)
            block += f"\nSample rows: {json.dumps(sample_rows, default=str)}"
            lines.append(block)

    if all_fks:
        lines.append("JOIN PATHS SUMMARY:\n  - " + "\n  - ".join(all_fks))

    return {
        "tables": table_names,
        "table_count": len(table_names),
        "foreign_keys": all_fks,
        "text": "\n\n".join(lines),
    }


def load_schema_for_target(
    target_engine: Any, is_custom: bool, refresh: bool = False
) -> Dict[str, Any]:
    cache_key = str(target_engine.url)
    now = time.monotonic()
    cached = _schema_cache.get(cache_key)
    if not refresh and cached and (now - cached[0]) < SCHEMA_CACHE_TTL_SECONDS:
        return cached[1]
    info = _introspect_engine(target_engine)
    _schema_cache[cache_key] = (now, info)
    return info


def execute_readonly_on_target(
    target_engine: Any, is_custom: bool, sql: str
) -> Tuple[List[str], List[Dict[str, Any]], int]:
    if not is_custom:
        return run_readonly_query(sql)

    cleaned = sql.strip().rstrip(";")
    if not re.match(r"^(SELECT|WITH)\b", cleaned, re.IGNORECASE):
        raise ValueError("Only read-only SELECT or WITH queries are permitted.")
    forbidden = re.compile(
        r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE)\b",
        re.IGNORECASE,
    )
    if forbidden.search(cleaned):
        raise ValueError("Destructive or DDL SQL keywords are not allowed.")

    wrapped = f"SELECT * FROM ({cleaned}) AS _senpie_sub LIMIT {MAX_ROWS}"
    start = time.perf_counter()
    with target_engine.connect() as conn:
        result = conn.execute(text(wrapped))
        columns = list(result.keys())
        rows = [dict(r._mapping) for r in result.fetchall()]
    elapsed_ms = int((time.perf_counter() - start) * 1000)
    return columns, rows, elapsed_ms


def load_stats_for_target(target_engine: Any, is_custom: bool) -> Dict[str, Any]:
    if not is_custom:
        return get_db_stats()
    inspector = inspect(target_engine)
    tables = inspector.get_table_names()
    total_rows = 0
    with target_engine.connect() as conn:
        for tbl in tables:
            count = conn.execute(text(f'SELECT COUNT(*) FROM "{tbl}"')).scalar()
            total_rows += int(count or 0)
    return {
        "connected": True,
        "database": target_engine.url.database,
        "table_count": len(tables),
        "row_count": total_rows,
        "tables": tables,
    }


# ------------------------------------------------------------------- LLM ----
DATA_RULES = """- Write exactly ONE read-only PostgreSQL SELECT (CTEs allowed). No semicolons, no DDL/DML.
- Only use tables and columns that exist in the schema. Use FOREIGN KEY JOIN PATHS when joining tables.
- When the user asks for "most booked", "count", "bookings", or "reviews", ALWAYS include an explicit COUNT(*)/COUNT(id) or review-count column in SELECT when a matching table/column exists.
- Look at the sample rows: they show the REAL value formats. Columns typed as text can hold
  numbers or currency (for example '$1,250.00'). Convert before aggregating:
  NULLIF(REGEXP_REPLACE(col, '[^0-9.]', '', 'g'), '')::NUMERIC
  Never compare a text column to a number directly.
- In PostgreSQL, two-argument ROUND(x, 2) requires NUMERIC, not double precision. Always cast before rounding: ROUND((expr)::numeric, 2).
- Cast category columns (bedroom counts, ids, dates) to text so they can label an axis.
- Do NOT invent restrictive filters unless the user asks for them.
- Give every output column a clear, descriptive snake_case alias (for example avg_price, max_price, listing_count).
  Never use generic aliases such as value, value1, value2, metric or count1. Do not add filler words
  such as all or any to aliases (use avg_price, not avg_price_all).
- When rows are individual records or categories, ALWAYS select a human-readable label column
  (name, title, neighbourhood, category...) and use it as the x axis. Never use a numeric id
  as the label when a name-like column exists; select the name column too."""


def _format_history_for_prompt(history: List[HistoryTurn]) -> str:
    recent = history[-4:]
    if not recent:
        return ""
    blocks: List[str] = ["RECENT CONVERSATION CONTEXT (LAST 3-4 TURNS):"]
    for idx, turn in enumerate(recent, start=1):
        entry = f"Turn {idx} Question: {turn.question.strip()}"
        if turn.sql:
            entry += f"\nTurn {idx} Executed SQL: {turn.sql.strip()}"
        if turn.answer_summary:
            entry += f"\nTurn {idx} Summary: {turn.answer_summary.strip()[:240]}"
        blocks.append(entry)
    return "\n\n".join(blocks)


def _parse_json(content: str) -> Dict[str, Any]:
    text_ = (content or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text_, re.DOTALL)
    if fenced:
        text_ = fenced.group(1).strip()
    candidates = [text_]
    braces = re.search(r"\{.*\}", text_, re.DOTALL)
    if braces:
        candidates.append(braces.group(0))
    for cand in candidates:
        try:
            return json.loads(cand, strict=False)
        except json.JSONDecodeError:
            continue
    raise RuntimeError("The model did not return valid JSON. Please try again.")


def _failed_generation(exc: Exception) -> str:
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict):
            return str(err.get("failed_generation") or "")
    return ""


def llm_json(
    groq_client: OpenAI, system: str, user: str, max_tokens: int = 1800
) -> Dict[str, Any]:
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    for use_json_mode in (True, False):
        kwargs: Dict[str, Any] = {
            "model": MODEL,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": max(max_tokens, 4096),
        }
        if "gpt-oss" in MODEL:
            kwargs["extra_body"] = {"reasoning_effort": "low"}
        if use_json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            resp = groq_client.chat.completions.create(**kwargs)
            content = resp.choices[0].message.content or ""
            if content.strip():
                return _parse_json(content)
        except BadRequestError as exc:
            recovered = _failed_generation(exc)
            logger.warning(
                "Groq 400 (json_mode=%s): %s", use_json_mode, (recovered or str(exc))[:400]
            )
            if recovered:
                try:
                    return _parse_json(recovered)
                except RuntimeError:
                    pass
        except RuntimeError:
            pass
    raise RuntimeError(
        "The AI model couldn't produce a valid query plan for that question. "
        "Please try rephrasing it."
    )


def llm_text(groq_client: OpenAI, system: str, user: str, max_tokens: int = 800) -> str:
    kwargs: Dict[str, Any] = {
        "model": MODEL,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.3,
        "max_tokens": max(max_tokens, 1500),
    }
    if "gpt-oss" in MODEL:
        kwargs["extra_body"] = {"reasoning_effort": "low"}
    resp = groq_client.chat.completions.create(**kwargs)
    text_ = (resp.choices[0].message.content or "").strip()
    return text_ or (
        "I found the data but couldn't write a summary. See the chart and Data Grid for details."
    )


def plan_analysis(
    groq_client: OpenAI,
    question: str,
    viz_mode: str,
    schema_text: str,
    error_feedback: Optional[str],
    history: Optional[List[HistoryTurn]] = None,
) -> Dict[str, Any]:
    if viz_mode in CHART_TYPES:
        viz_rule = (
            f'The user chose the "{viz_mode}" chart. Set chart_type to "{viz_mode}" '
            "and shape the query so the result fits that chart."
        )
    else:
        viz_rule = "Choose the chart_type that best fits the question and the data."

    history_block = _format_history_for_prompt(history or [])
    history_section = f"\n\n{history_block}\n" if history_block else "\n"

    system = f"""You are SenPie, an expert PostgreSQL analytics planner for a dashboard.
Database schema:

{schema_text}{history_section}
Rules:
{DATA_RULES}
- If the user asks a follow-up ("now slice that", "exclude...", "same for..."), adapt the prior SQL filters/groupings while respecting the schema.
- Charts must stay readable. For comparisons across categories, ORDER BY the main metric DESC and LIMIT 12 (pie: LIMIT 6). Only time series may return more rows, ordered by time.
- bar/line/area: one category or time column plus one or more numeric columns (at most 4).
- pie/donut: one category column and exactly one numeric column (LIMIT 6). Use "donut" when showing share/part-to-whole with external labels.
- dumbbell: one category column and two numeric columns to compare (e.g., prior vs. current value, or min vs. max across top categories, LIMIT 10).
- heatmap: one category column plus two or more numeric columns.
- Use display "table" when the user asks to list, show or see records or details, asks for "all" of something with many categories, or when the result has many text columns or more than 4 numeric columns. For tables use LIMIT 100 unless they ask for fewer. Otherwise use display "chart".
- {viz_rule}

Respond with a JSON object only, with these keys:
  "needs_query": boolean (false for greetings, small talk or anything not about the data),
  "direct_answer": string (used only when needs_query is false: reply in 1-2 friendly sentences; for a greeting, greet back and suggest one example question about the tables above; never say there is no data),
  "sql": string,
  "chart_type": one of {CHART_TYPES},
  "display": "chart" or "table",
  "title": short chart title,
  "description": one-line chart subtitle,
  "x_key": the result column for the category / x axis (must equal a SQL alias),
  "value_keys": array of numeric result columns to plot (must equal SQL aliases),
  "column_labels": object mapping EVERY output column alias to a SHORT human-readable label of 1 to 3 words (maximum 20 characters)."""

    user = question if not error_feedback else f"{question}\n\n{error_feedback}\nFix the query."
    return llm_json(groq_client, system, user)


def summarize(
    groq_client: OpenAI,
    question: str,
    sql: str,
    rows: List[Dict[str, Any]],
    deep: bool,
    extra_evidence: Optional[List[Dict[str, Any]]] = None,
) -> str:
    system = (
        "You are SenPie, an enterprise data analyst. Answer using ONLY the query results provided. "
        "Do not invent numbers or causes the data does not show. "
        "If the query results answer part of the question, report those exact figures first, and explicitly note "
        "any requested metric (such as booking counts or review counts) that was absent from the returned columns or schema. "
        "Write plain text only: no markdown, no tables, no asterisks, no headings. "
        + (
            "Give a thorough answer: key figures, outliers or variances, and likely drivers the data supports. "
            "Up to 6 sentences."
            if deep
            else "Be concise: 2 to 3 sentences with the key figures."
        )
    )
    payload = (
        f"Question: {question}\n\nSQL:\n{sql}\n\n"
        f"Results (up to 40 rows):\n{json.dumps(rows[:40], default=str)}"
    )
    if extra_evidence:
        payload += (
            f"\n\nAdditional Deep Research Findings:\n"
            f"{json.dumps(extra_evidence, default=str)}"
        )
    return llm_text(groq_client, system, payload, max_tokens=1000 if deep else 700)


# -------------------------------------------------------------- pipeline ----
def _is_numeric_col(rows: List[Dict[str, Any]], col: str) -> bool:
    values = [r[col] for r in rows if r[col] is not None]
    return bool(values) and all(
        isinstance(v, (int, float)) and not isinstance(v, bool) for v in values
    )


_FILLER_WORDS = {"all", "any", "the", "of"}


def _label(key: str) -> str:
    parts = [p for p in re.split(r"[_\s]+", key.strip()) if p]
    kept = [p for p in parts if p.lower() not in _FILLER_WORDS] or parts
    return " ".join(kept).title()[:24]


def _is_id_like(col: str) -> bool:
    return bool(re.search(r"(^|_)(id|uuid|pk)$", col.lower()))


# ------------------------------------------------ chart-vs-table guard ----
PIE_MAX = 8
BAR_MAX = 15
CATEGORY_TABLE_LIMIT = 40
SERIES_MAX = 120
MAX_SERIES = 5

_TEMPORAL = re.compile(
    r"^(\d{4}([-/]\d{1,2}([-/]\d{1,2})?)?([T ].*)?|"
    r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*(\s+\d{2,4})?)$",
    re.IGNORECASE,
)


def _looks_temporal(values: List[Any]) -> bool:
    sample = [str(v).strip() for v in values if v is not None][:10]
    return bool(sample) and all(_TEMPORAL.match(v) for v in sample)


def _round_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in row.items()}


def decide_display(
    plan: Dict[str, Any],
    rows: List[Dict[str, Any]],
    x_key: str,
    value_keys: List[str],
    viz_mode: str,
) -> Dict[str, Any]:
    n = len(rows)
    explicit = viz_mode in CHART_TYPES
    chart_type = viz_mode if explicit else plan.get("chart_type")
    if chart_type not in CHART_TYPES:
        chart_type = "bar"

    def as_table(note: str = "", display: str = "table") -> Dict[str, Any]:
        return {
            "display": display,
            "chart_type": None,
            "chart_rows": [],
            "value_keys": [],
            "note": note,
        }

    if n == 1 and len(value_keys) <= 1:
        return as_table(display="none")
    if not value_keys:
        return as_table()
    if not explicit and plan.get("display") == "table":
        return as_table()

    value_keys = value_keys[:MAX_SERIES]
    temporal = _looks_temporal([r[x_key] for r in rows])
    chart_rows = rows
    note = ""

    if chart_type in ("line", "area"):
        if n < 2 or n > SERIES_MAX:
            return as_table(
                f"{n} points does not make a readable line chart, so I'm showing a table."
            )
    else:
        if chart_type in ("pie", "donut"):
            first = value_keys[0]
            if n < 2 or any((r[first] or 0) < 0 for r in rows):
                chart_type = "bar"
            elif n > PIE_MAX:
                original = chart_type
                chart_type = "bar"
                note = f"A {original} chart gets unreadable with {n} categories, so I used a bar chart instead."
            else:
                value_keys = value_keys[:1]
        elif chart_type == "dumbbell":
            if len(value_keys) < 2:
                chart_type = "bar"
                note = "A dumbbell comparison needs two numeric metrics; fell back to a bar chart."
            else:
                value_keys = value_keys[:2]

        if n > (SERIES_MAX if temporal else CATEGORY_TABLE_LIMIT):
            return as_table(
                f"{n} rows is too many categories to chart readably, so I'm showing a table. "
                "Ask for a top 10 or add a filter if you want a chart."
            )
        limit = SERIES_MAX if temporal else (20 if chart_type == "heatmap" else BAR_MAX)
        if n > limit:
            chart_rows = sorted(rows, key=lambda r: r[value_keys[0]] or 0, reverse=True)[:limit]
            note = (note + " " if note else "") + (
                f"The chart shows the top {limit} of {n} rows. The full result is in the Data Grid tab."
            )

    return {
        "display": "chart",
        "chart_type": chart_type,
        "chart_rows": chart_rows,
        "value_keys": value_keys,
        "note": note,
    }


def run_deep_research_followups(
    groq_client: OpenAI,
    target_engine: Any,
    is_custom: bool,
    question: str,
    schema_text: str,
    primary_sql: str,
    primary_rows: List[Dict[str, Any]],
    steps: List[ResearchStep],
    max_followups: int = 2,
) -> List[Dict[str, Any]]:
    extra_findings: List[Dict[str, Any]] = []
    history_summary = [
        {
            "step": 1,
            "sql": primary_sql,
            "row_count": len(primary_rows),
            "sample": primary_rows[:15],
        }
    ]

    for idx in range(max_followups):
        system = f"""You are SenPie's Deep Research investigator on a PostgreSQL database.
Database schema:

{schema_text}

Rules:
{DATA_RULES}
- Decide if another read-only query would uncover meaningful drivers, outliers, or context not visible in previous results.
- Keep follow-up queries focused and bounded (use GROUP BY / LIMIT 15).
- If you already have a strong, well-supported answer, set "done": true and leave "sql" empty.

Respond with JSON only:
  "done": boolean,
  "rationale": short 1-sentence reason for this step or why research is complete,
  "sql": string (required when "done" is false, otherwise "")"""

        user_payload = (
            f"User question: {question}\n\n"
            f"Findings so far:\n{json.dumps(history_summary, default=str)}"
        )
        decision = llm_json(groq_client, system, user_payload, max_tokens=900)
        if decision.get("done"):
            steps.append(
                ResearchStep(
                    step=f"Deep Research Check #{idx + 1}",
                    detail=decision.get("rationale") or "Sufficient evidence gathered.",
                )
            )
            break

        followup_sql = (decision.get("sql") or "").strip()
        if not followup_sql:
            break

        try:
            f_cols, f_rows, f_ms = execute_readonly_on_target(
                target_engine, is_custom, followup_sql
            )
            f_rows = [_round_row(r) for r in f_rows[:25]]
            steps.append(
                ResearchStep(
                    step=f"Follow-Up Query #{idx + 1} ({f_ms} ms)",
                    detail=f"{decision.get('rationale', 'Investigating further')} — SQL: {followup_sql}",
                )
            )
            finding = {
                "step": idx + 2,
                "rationale": decision.get("rationale", ""),
                "sql": followup_sql,
                "columns": f_cols,
                "rows": f_rows[:15],
            }
            extra_findings.append(finding)
            history_summary.append(finding)
        except Exception as exc:
            reason = str(getattr(exc, "orig", exc)).splitlines()[0]
            steps.append(
                ResearchStep(
                    step=f"Follow-Up Query #{idx + 1} (Skipped)",
                    detail=f"Could not run follow-up SQL: {reason}",
                )
            )
            break

    return extra_findings


def build_table(
    title: str,
    columns: List[str],
    rows: List[Dict[str, Any]],
    capped: bool,
    labels: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    labels = labels or {}
    return {
        "title": title,
        "columns": [
            {
                "key": c,
                "label": labels.get(c) or _label(c),
                "numeric": _is_numeric_col(rows, c),
            }
            for c in columns
        ],
        "rows": rows,
        "total_rows": len(rows),
        "capped": capped,
    }


def run_pipeline(req: ChatRequest) -> ChatResponse:
    groq_client = resolve_groq_client(req.groq_api_key)
    target_engine, is_custom = resolve_db_target(req.db_url)
    if target_engine is None:
        raise RuntimeError("DATABASE_URL is not configured.")

    try:
        viz_mode = req.visualization or req.chart_type or "auto"
        schema = load_schema_for_target(target_engine, is_custom)
        steps = [
            ResearchStep(
                step="Live Schema Introspection",
                detail=f"Scanned {schema['table_count']} tables ({len(schema.get('foreign_keys', []))} FKs)",
            )
        ]

        error_feedback: Optional[str] = None
        last_error: Optional[Exception] = None
        plan: Dict[str, Any] = {}
        columns: List[str] = []
        rows: List[Dict[str, Any]] = []
        elapsed_ms = 0
        sql = ""

        for attempt in range(2):
            plan = plan_analysis(
                groq_client,
                req.query,
                viz_mode,
                schema["text"],
                error_feedback,
                history=req.history,
            )
            if not plan.get("needs_query"):
                return ChatResponse(
                    answer=plan.get("direct_answer")
                    or "Hi! Ask me a question about your data and I'll chart it."
                )
            sql = (plan.get("sql") or "").strip()
            try:
                columns, rows, elapsed_ms = execute_readonly_on_target(
                    target_engine, is_custom, sql
                )
            except Exception as exc:
                last_error = exc
                reason = getattr(exc, "orig", exc)
                error_feedback = f"The previous SQL failed: {reason}\nPrevious SQL:\n{sql}"
                logger.warning("SQL attempt failed: %s", reason)
                continue
            last_error = None
            if rows or attempt == 1:
                break
            error_feedback = (
                f"The previous SQL returned 0 rows:\n{sql}\n"
                "Check the sample rows for the real value formats (text columns holding numbers or "
                "currency, different spellings) and relax the filters."
            )

        if last_error is not None:
            raise last_error

        steps.append(ResearchStep(step="SQL Execution", detail=sql))
        steps.append(
            ResearchStep(
                step="Visualization Canvas Mapped",
                detail=f"Extracted {len(rows)} rows in {elapsed_ms} ms",
            )
        )

        if not rows:
            return ChatResponse(
                answer="The query ran but returned no rows. Try rephrasing your question.",
                sql_executed=sql,
                data_results=[],
                research_steps=steps if req.deep_research else None,
            )

        rows = [_round_row(r) for r in rows]
        research_evidence: List[Dict[str, Any]] = []
        if req.deep_research:
            research_evidence = run_deep_research_followups(
                groq_client=groq_client,
                target_engine=target_engine,
                is_custom=is_custom,
                question=req.query,
                schema_text=schema["text"],
                primary_sql=sql,
                primary_rows=rows,
                steps=steps,
                max_followups=2,
            )

        x_key = plan.get("x_key") if plan.get("x_key") in columns else columns[0]
        id_cols = {c for c in columns if _is_id_like(c)}
        if x_key in id_cols:
            name_cols = [
                c for c in columns
                if c != x_key and c not in id_cols and not _is_numeric_col(rows, c)
            ]
            if name_cols:
                x_key = name_cols[0]
        numeric = [
            c for c in columns
            if c != x_key and c not in id_cols and _is_numeric_col(rows, c)
        ]
        value_keys = [k for k in (plan.get("value_keys") or []) if k in numeric] or numeric

        decision = decide_display(plan, rows, x_key, value_keys, viz_mode)
        title = plan.get("title") or f"Analysis: {req.query}"
        raw_labels = plan.get("column_labels")
        col_labels: Dict[str, str] = (
            {
                str(k): str(v).strip()[:24]
                for k, v in raw_labels.items()
                if isinstance(v, str) and v.strip()
            }
            if isinstance(raw_labels, dict)
            else {}
        )
        table = build_table(title, columns, rows, len(rows) >= MAX_ROWS, col_labels)

        chart: Optional[Dict[str, Any]] = None
        chart_meta: Optional[Dict[str, Any]] = None
        if decision["display"] == "chart":
            keys = decision["value_keys"]
            chart = {
                "id": f"chart-{int(time.time() * 1000)}",
                "title": title,
                "description": plan.get("description") or req.query,
                "type": decision["chart_type"],
                "xAxisKey": x_key,
                "dataKeys": [
                    {"key": k, "label": col_labels.get(k) or _label(k), "color": PALETTE[i % len(PALETTE)]}
                    for i, k in enumerate(keys)
                ],
                "data": decision["chart_rows"],
            }
            chart_meta = {
                "title": title,
                "xAxisKey": x_key,
                "yAxisKey": keys[0],
                "chartType": decision["chart_type"],
            }

        steps.append(
            ResearchStep(
                step="Visualization Planner",
                detail=(
                    f"Chose a {decision['chart_type']} chart"
                    if chart
                    else "Chose a table" if decision["display"] == "table" else "Answered in text"
                ),
            )
        )

        answer = summarize(
            groq_client,
            req.query,
            sql,
            rows,
            req.deep_research,
            extra_evidence=research_evidence,
        )
        if decision["note"]:
            answer += "\n\n" + decision["note"]

        return ChatResponse(
            answer=answer,
            sql_executed=sql,
            data_results=rows,
            chart_meta=chart_meta,
            chart=chart,
            table=table,
            display=decision["display"],
            research_steps=steps if req.deep_research else None,
        )
    finally:
        if is_custom and target_engine is not None:
            target_engine.dispose()


# ------------------------------------------------------------------ KPIs ----
_kpi_cache: Dict[str, List[Dict[str, str]]] = {}


def _fmt_kpi(value: Any, fmt: str) -> str:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return str(value)
    if fmt == "currency":
        return f"${n:,.0f}" if abs(n) >= 1000 else f"${n:,.2f}"
    if fmt == "percent":
        return f"{n:.1f}%"
    if fmt == "decimal":
        return f"{n:,.2f}"
    return f"{n:,.0f}"


def build_kpis(groq_client: OpenAI, target_engine: Any, is_custom: bool) -> List[Dict[str, str]]:
    schema = load_schema_for_target(target_engine, is_custom)
    system = f"""You choose headline metrics for a dashboard over this PostgreSQL database:

{schema['text']}

Pick the 3 most meaningful headline metrics (totals, averages, counts). Rules:
{DATA_RULES}
- Each SQL must return exactly one row with exactly one numeric column.

Respond with a JSON object only: {{"kpis": [{{"label": string, "sql": string, "format": "number" | "currency" | "percent" | "decimal"}}, ...]}} with exactly 3 items."""
    plan = llm_json(groq_client, system, "Choose the 3 headline metrics.")
    kpis_out: List[Dict[str, str]] = []
    for item in plan.get("kpis", [])[:3]:
        try:
            cols, rows, _ = execute_readonly_on_target(target_engine, is_custom, item["sql"])
            if rows and cols:
                kpis_out.append(
                    {
                        "label": item["label"],
                        "value": _fmt_kpi(rows[0][cols[0]], item.get("format", "number")),
                    }
                )
        except Exception as exc:
            logger.warning("KPI failed (%s): %s", item.get("label"), getattr(exc, "orig", exc))
    return kpis_out


# ------------------------------------------------------------- endpoints ----
@app.get("/")
def health():
    return {"status": "ok"}


@app.get("/api/db-info")
def db_info(db_url: Optional[str] = None):
    target_engine, is_custom = resolve_db_target(db_url)
    try:
        if target_engine is None:
            return {"connected": False, "status": "Offline"}
        stats = load_stats_for_target(target_engine, is_custom)
        return {**stats, "status": "Ready" if stats.get("connected") else "Offline"}
    except Exception as exc:
        reason = str(getattr(exc, "orig", exc)).splitlines()[0]
        logger.warning("db-info failed: %s", reason)
        return {
            "connected": False,
            "status": "Offline",
            "table_count": 0,
            "row_count": 0,
            "error": reason,
        }
    finally:
        if is_custom and target_engine is not None:
            target_engine.dispose()


@app.get("/api/kpis")
def kpis(
    refresh: bool = False,
    db_url: Optional[str] = None,
    groq_api_key: Optional[str] = None,
):
    target_engine, is_custom = resolve_db_target(db_url)
    try:
        effective_key = (groq_api_key or os.getenv("GROQ_API_KEY") or "").strip()
        if target_engine is None or not effective_key:
            return {"kpis": []}
        groq_client = resolve_groq_client(groq_api_key)
        cache_key = f"{db_url or 'env'}::{effective_key[-6:]}"
        if cache_key not in _kpi_cache or refresh:
            try:
                _kpi_cache[cache_key] = build_kpis(groq_client, target_engine, is_custom)
            except Exception:
                logger.exception("KPI generation failed")
                return {"kpis": []}
        return {"kpis": _kpi_cache[cache_key]}
    finally:
        if is_custom and target_engine is not None:
            target_engine.dispose()


@app.get("/api/schema")
def schema(refresh: bool = False, db_url: Optional[str] = None):
    target_engine, is_custom = resolve_db_target(db_url)
    try:
        if target_engine is None:
            return {"tables": [], "table_count": 0}
        info = load_schema_for_target(target_engine, is_custom, refresh=refresh)
        return {
            "tables": info["tables"],
            "table_count": info["table_count"],
            "foreign_keys": info.get("foreign_keys", []),
        }
    except Exception as exc:
        reason = str(getattr(exc, "orig", exc)).splitlines()[0]
        return {"tables": [], "table_count": 0, "error": reason}
    finally:
        if is_custom and target_engine is not None:
            target_engine.dispose()


@app.post("/api/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    target_engine, is_custom = resolve_db_target(req.db_url)
    try:
        missing = []
        if target_engine is None:
            missing.append("DATABASE_URL")
        if not (req.groq_api_key or os.getenv("GROQ_API_KEY")):
            missing.append("GROQ_API_KEY")
        if missing:
            return ChatResponse(
                answer=f"⚠️ Backend setup incomplete: set {', '.join(missing)} in backend/.env or provide them in Data Sources."
            )

        return run_pipeline(req)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("chat pipeline failed")
        reason = str(getattr(exc, "orig", exc)).splitlines()[0]
        return ChatResponse(answer=f"⚠️ I couldn't complete that analysis: {reason}")
    finally:
        if is_custom and target_engine is not None:
            target_engine.dispose()